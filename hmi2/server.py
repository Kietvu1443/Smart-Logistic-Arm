"""HMI 2.0: máy chủ web nhỏ (thư viện chuẩn + pyserial) cho tay máy kẹp trắng.

Giao thức: mỗi lệnh là một dòng "@<id> LỆNH", board trả đúng một dòng
"@<id> OK", "@<id> ERR:<MÃ>[:chi tiết]" hoặc "@<id> STATUS:/CAL:/HELLO:...".
"""
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import scan
from eye import Eye
from flow import Flow
from serial_link import SerialLink, list_serial_ports, open_serial

HERE = Path(__file__).resolve().parent
JOINTS = ["Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay", "Kẹp"]
JOINTS_2 = JOINTS  # tay 2 cùng loại với tay 1
PIO = Path.home() / ".platformio" / "penv" / "Scripts" / "pio.exe"
MAX_STEPS = 30       # firmware nhận tối đa 30 bước mỗi lần chạy
MAX_SEQUENCES = 30
POLL_S = 0.25
JOINT_GAP_S = 0.4    # nghỉ giữa hai khớp khi bật lần lượt
LEASE_S = 3.0        # quá chừng này không trang nào hỏi trạng thái thì coi như mất người điều khiển
UI = HERE / "pqc"    # giao diện mới ở /pqc/
KINDS = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".woff2": "font/woff2"}

# Cài đặt lần đầu
SLOW = 25            # % tốc độ khi cài đặt và khi về tư thế nghỉ
MARGIN = 3           # giới hạn lưu cách điểm chạm chừng này độ
SMALL_FIRST = 5      # phải nhích 1 độ mấy lần rồi mới được nhích 3 độ
HOLD_S = 8           # giữ gần cuối hành trình lâu hơn thì tự lùi lại
BACK_OFF = 5
MAX_ANGLE = 270  # người dùng được đặt tới góc này cho mọi khớp; phải khớp kMaxAngle trong arm_logic.h
PULSE_LOW, PULSE_HIGH = 500, 2500  # µs, bo mạch không phát ngoài khoảng này
CAL_NAMES = {"map": "Kênh", "min": "Nhỏ nhất", "max": "Lớn nhất", "home": "Tư thế nghỉ (Home)", "pmin": "Xung min", "pmax": "Xung max", "inv": "Đảo chiều", "done": "Đã cài đặt"}
ARM2_KIND = "hmi2-tay2"  # nhận ra file Xuất tay 2
GRIP_RANGE = (70, 105)  # khoảng khởi điểm của kẹp, chưa kiểm chứng trên tay máy

# Khớp có servo chưa rõ loại (goi_y1.json, "unknown_servo"): dò theo xung, mỗi đơn vị khoảng 7,4 µs, phủ 500-2500 µs.
WIDE_MIN, WIDE_MAX = 500, 1833
DEG_PER_UNIT = 0.5     # một đơn vị góc của các khớp khác quay chừng này độ thật (MG996R 0,09 độ mỗi µs; ước lượng, chưa đo)
US_PER_DEG = (5, 15)   # ngoài khoảng này thì số đo góc quay chắc chắn sai

LOST = "Mất kết nối với bo mạch. Kiểm tra cáp USB. Nếu tay máy còn cứng, ngắt công tắc nguồn servo."
ALONE = ("Không còn trang điều khiển nào đang mở nên băng tải và tay máy đã tự dừng. "
         "Kiện có thể còn trên băng hoặc trong kẹp: kiểm tra cả hai chỗ rồi mới bấm Bắt đầu.")
OFF_FAILED = "Chưa tắt được servo. Ngắt công tắc nguồn servo ngay."
WRONG_FW = "Bo mạch chưa có phần mềm phù hợp."
ERRORS = {
    "OFF": "Tay máy đang tắt. Bật lại trước.",
    "BUSY": "Tay máy đang di chuyển. Chờ xong rồi thử lại.",
    "LIMIT": "Vị trí này nằm ngoài giới hạn của khớp.",
    "NOT_ON": "Khớp này đang tắt. Bật lại tay máy trước.",
    "NOT_ALL": "Chưa bật đủ các khớp. Bật lại tay máy trước.",
    "DUP": "Hai khớp trùng kênh. Chọn kênh còn trống.",
    "BADNUM": "Giá trị không hợp lệ. Kiểm tra rồi thử lại.",
    "BADCMD": "Bo mạch không hiểu lệnh. Cài lại phần mềm bo mạch.",
    "SAVE": "Bo mạch không lưu được cài đặt. Thử lại; nếu vẫn lỗi, rút cáp USB rồi cắm lại.",
    "PCA": "Không liên lạc được với mạch servo. Kiểm tra dây và nguồn của mạch.",
    "BELT_RUN": "Dừng băng tải trước khi đổi chiều.",
    "SCALE_FAULT": "Chưa đọc được cân. Kiểm tra dây của cân.",
    "SCALE_ZERO": "Cân chưa được đặt về 0. Mở màn Cân và đặt về 0 trước.",
    "SCALE_MOVE": "Số trên cân chưa đứng yên. Chờ khoảng 5 giây rồi thử lại.",
    "SCALE_LIGHT": "Vật trên cân quá nhẹ. Dùng vật nặng từ 100 g trở lên.",
    "SCALE_WEIGHT": "Số gam này không khớp với vật trên cân. Kiểm tra lại số đã nhập.",
    "PCA2": "Không liên lạc được với mạch servo của tay 2. Kiểm tra dây SDA (GPIO10), SCL (GPIO11).",
    "ON": "Tay này đang bật. Tắt tay này trước, hoặc đưa nó về Home.",
    "OBJ": "Đang có vật ở cảm biến IR. Lấy vật ra trước.",
    "BELT_ON": "Băng tải đang chạy hoặc còn trôi. Dừng băng tải, chờ một giây rồi thử lại.",
}
EVENTS = {
    "PCA": "Mất liên lạc với mạch servo khi đang chạy. Ngắt công tắc nguồn servo, rồi kiểm tra dây.",
    "PCA2": "Mất liên lạc với mạch servo của tay 2. Ngắt nguồn servo của tay 2, rồi kiểm tra dây.",
    "BOOT": "Bo mạch vừa khởi động lại nên tay máy đã tắt. Kiểm tra nguồn và cáp USB.",
    "SILENT": "Bo mạch không nhận được tín hiệu từ máy tính nên đã dừng. Kiểm tra cáp USB.",
    "STALL": "Băng tải bị kẹt nên đã dừng. Gỡ vật kẹt rồi chạy lại.",
}


class Refused(Exception):
    """Lỗi hiện thẳng cho người dùng. fix là nút sửa: start, flash, off hoặc rỗng."""

    def __init__(self, text, fix="", code=""):
        super().__init__(text)
        self.fix, self.code = fix, code


class Cancelled(Refused):
    """Người dùng vừa cắt xung, nên lệnh đang chờ bị bỏ. Không phải lỗi."""


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise Refused(f"{name} phải là số nguyên từ {low} đến {high}.")
    return value


def top_angle(joint, pmin, pmax, inv):
    """Góc lớn nhất khớp này tới được mà xung vẫn trong 500-2500 µs. pmin..pmax ứng với góc 0..180."""
    room = pmin - PULSE_LOW if inv else PULSE_HIGH - pmax
    return min(MAX_ANGLE, 180 + room * 180 // (pmax - pmin))


def wide_us(unit):
    """Xung (µs) của một đơn vị khi đang dò khớp chưa rõ servo."""
    return WIDE_MIN + unit * (WIDE_MAX - WIDE_MIN) / 180


def scale_joint(low, high, home, touch, degrees, want, flip):
    """Đổi khoảng đã dò (đơn vị dò) và góc quay đo bằng thước thành cài đặt của khớp, cùng đơn vị với các khớp khác.

    Home nhận đúng góc `want` của tay trắng để bài nháp ra cùng tư thế; không được thì dời và báo home khác want.
    """
    per = (wide_us(touch[1]) - wide_us(touch[0])) / degrees
    if not US_PER_DEG[0] <= per <= US_PER_DEG[1]:
        raise Refused(f"{degrees}° không hợp với khoảng xung đã dò. Đo lại góc giữa hai vạch đánh dấu.")
    span = round(180 * DEG_PER_UNIT * per)
    pmin = round(wide_us(home) - (180 - want if flip else want) * span / 180)
    pmin = max(PULSE_LOW, min(PULSE_HIGH - span, pmin))

    def angle(unit):
        a = (wide_us(unit) - pmin) * 180 / span
        return 180 - a if flip else a
    ends, rest = sorted((angle(low), angle(high))), round(angle(home))  # Home đặt ngay ở giới hạn thì giữ Home, còn cách chỗ chạm gần 3 đơn vị
    found = {"min": max(0, min(rest, math.ceil(ends[0]))), "max": min(top_angle(0, pmin, pmin + span, flip), max(rest, math.floor(ends[1]))),
             "pmin": pmin, "pmax": pmin + span, "inv": int(flip), "done": 1}
    if found["max"] - found["min"] < 10:
        raise Refused("Khoảng chạy còn lại quá hẹp. Làm lại khớp này.")
    found["home"] = max(found["min"], min(found["max"], rest))
    return found, per


class Hmi:
    """Tay 1 cùng bo mạch, cân và băng tải. Tay 2 là self.second, dùng chung đường truyền."""
    number, names, tail = 1, JOINTS, ""

    def __init__(self, folder, opener=open_serial, list_ports=list_serial_ports, flash_cmd=None, scanner=None, eye=None, allow_real=False):
        self.main = self
        self.opener, self.list_ports, self.flash_cmd = opener, list_ports, flash_cmd
        self.lock = threading.Lock()       # trạng thái
        self.send_lock = threading.Lock()  # thứ tự gửi, để OFF luôn thắng lệnh đang chờ
        self.cmd_lock = threading.Lock()   # mỗi lúc một lệnh thường cho cả hai tay; OFF và STOP không chờ
        self.off_gen = 0
        self.seq = 0
        self.version = 0
        self.waiters = {}
        self.link = None
        self.port = ""
        self.fw = ""
        self.scale, self.scale_until = None, 0.0  # số của cân, chỉ hỏi khi trang đang cần
        self.flash = {"running": False, "pct": 0, "line": "", "result": "", "board": ""}
        self.log = deque(maxlen=200)
        self._init_arm(folder)
        self.second = SecondArm(self, folder)
        self.changes = []  # [[mục, đang có, trong file], ...] của lần xem trước Nhập tay 2
        self.scanner, self.eye = scanner or scan.Scanner(), eye or Eye()
        self.flow = Flow(self, folder, Refused, Cancelled, self.scanner, self.eye, allow_real)
        self.seen_at, self.alone, self.alone_gen = 0.0, "", -1  # xem watch_pages
        self.closed = threading.Event()
        threading.Thread(target=self._poll_loop, daemon=True).start()

    def _init_arm(self, folder):
        """Phần riêng của từng tay."""
        self.n, self.grip = len(self.names), len(self.names) - 1  # kẹp là khớp cuối
        self.seq_path = Path(folder) / f"bai{self.tail}.json"
        self.rest_path = Path(folder) / f"rest{self.tail}.json"  # có file: lần tắt trước tay máy nằm đúng tư thế nghỉ
        self.safe_path = Path(folder) / f"nghi{self.tail}.json"  # Home mà người dùng đã xác nhận là tư thế nghỉ an toàn
        self.status = None
        self.cal = None
        self.error = self.fix = self.event = ""
        self.off_failed = False
        self.step = ""          # việc đang làm khi bấm Bắt đầu
        self.cut = ""           # "" | "cut" | "parked": vì sao tay máy đang tắt
        self.parking = False    # đang về tư thế nghỉ để tắt
        self.setup = None       # {"joint", "stage", ...} khi đang cài đặt lần đầu
        self.sent_speed = self.sent_smooth = None
        self.smooth = [1] * self.n  # 1: chạy mượt, nút Dừng dừng kịp; 0: chạy thẳng tới góc
        self.speed, self.pause, self.sequences, self.seq_broken = 60, 500, [], False
        self.tried = set()      # (tên bài nháp, bước) đã đi thử từ lúc mở chương trình
        path = Path(folder) / f"goi_y{self.number}.json"  # số của tay khác, chỉ để gợi ý khi cài đặt
        self.guide = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        self._load_sequences()

    @property
    def arms(self):
        """Các tay đang dùng được. Không thấy mạch của tay 2 thì chỉ có tay 1."""
        return [self.main, self.main.second] if self.main.status and self.main.status.get("two") else [self.main]

    # ---------- board ----------
    def _on_line(self, line):
        match = re.fullmatch(r"@(\d+) (.*)", line)
        body = match[2] if match else line
        if body.startswith(("STATUS:", "A2:STATUS:")):
            try:
                status = json.loads(body.split("STATUS:", 1)[1])
            except ValueError:
                return
            with self.lock:
                (self.second if body.startswith("A2:") else self).status = status
        elif body.startswith("SCALE:{"):
            try:
                self.scale = json.loads(body[6:])
            except ValueError:
                pass
        else:
            self.log.append("< " + line)
            if body.startswith("EVT:") and body[4:] in EVENTS:
                arm = self.second if body == "EVT:PCA2" else self
                arm.error = arm.event = EVENTS[body[4:]]
                arm.fix = ""
                if body == "EVT:BOOT":  # bo mạch đã quên tốc độ và chạy mượt
                    for arm in (self, self.second):
                        arm.sent_speed = arm.sent_smooth = None
        if match:
            with self.lock:
                waiter = self.waiters.get(int(match[1]))
            if waiter:
                waiter.put(body)

    def call(self, command, timeout=1.0, gen=None, is_off=False):
        """Gửi một lệnh và chờ đúng câu trả lời của nó."""
        waiter = queue.Queue()
        with self.send_lock:
            if is_off:
                self.off_gen += 1
            elif gen is not None and gen != self.off_gen:
                raise Cancelled("Đã cắt xung nên lệnh đang chờ bị hủy.")
            link = self.link
            if link is None:
                raise Refused("Chưa kết nối với bo mạch.", "start")
            if command.endswith(":ON") and not command.startswith("A2:"):  # sắp phát xung: từ đây tay máy có thể rời tư thế nghỉ
                self.rest_path.unlink(missing_ok=True)
            with self.lock:
                self.seq += 1
                number = self.seq
                self.waiters[number] = waiter
            if command not in ("STATUS", "A2:STATUS", "SCALE"):
                self.log.append(f"> @{number} {command}")
            sent = link.send(f"@{number} {command}")
        try:
            if not sent:
                raise Refused(LOST, "start")
            reply = waiter.get(timeout=timeout)
        except queue.Empty:
            raise Refused("Bo mạch không trả lời. Kiểm tra cáp USB.", "start") from None
        finally:
            with self.lock:
                self.waiters.pop(number, None)
        reply = reply.removeprefix("A2:")
        if reply.startswith("ERR:"):
            code = reply.split(":")[1]
            if code == "OTHER":
                other = 1 if command.startswith("A2:") else 2
                raise Refused(f"Tay {other} chưa nằm ở tư thế nghỉ an toàn nên tay này không được chạy. "
                              f"Sang Tay {other} bấm Về Home (nếu chưa xác nhận tư thế nghỉ thì bấm Đặt làm Home ở màn Dạy), "
                              "hoặc tắt nó rồi xác nhận nó nằm ở chỗ an toàn.", "safe", code)
            raise Refused(ERRORS.get(code, f"Bo mạch báo lỗi {code}. Xem Nhật ký trong Nâng cao."), code=code)
        return reply

    def _poll_loop(self):
        misses = 0
        while not self.closed.wait(POLL_S):
            link = self.link
            if link is None or self.flash["running"]:
                misses = 0
                continue
            if link.is_open and self.fw:
                try:
                    self._refresh(0.5)
                    if time.monotonic() < self.scale_until:
                        self.call("SCALE", 0.5)
                    else:
                        self.scale = None
                    misses = 0
                except Refused:
                    misses += 1
            if not link.is_open or misses >= 3:
                self._drop(link)
                self.error, self.fix = LOST, "start"
                misses = 0
            elif (self.setup or self.second.setup) and self.cmd_lock.acquire(blocking=False):
                try:
                    for arm in self.arms:
                        arm._relieve()
                except Refused as exc:
                    self.log.append(f"! {exc}")
                finally:
                    self.cmd_lock.release()

    # ---------- mất trang điều khiển ----------
    def seen(self):
        """Một trang vừa hỏi trạng thái."""
        self.seen_at = time.monotonic()

    def _active(self):
        s = self.status
        return bool(self.link and self.fw and s and (s["busy"] or s["belt"]["run"] or self.flow.running or self.cmd_lock.locked()
                                                     or self.second.status and self.second.status["busy"]))

    def watch_pages(self, lease=LEASE_S):
        """Không còn trang nào mở mà máy đang làm việc thì gửi STOP: băng dừng, tay giữ tại chỗ, không cắt xung.

        Chỉ dừng một lần cho mỗi lần mất trang, để khớp đang cài đặt vẫn tự lùi khỏi cuối hành trình được.
        """
        self.seen()
        threading.Thread(target=self._pages_loop, args=(lease,), daemon=True).start()

    def _pages_loop(self, lease):
        done = None  # đã dừng cho lần mất trang này
        while not self.closed.wait(min(POLL_S, lease / 4)):
            last = self.seen_at
            if time.monotonic() - last <= lease or done == last or self.flash["running"] or not self._active():
                continue
            self.alone_gen = self.off_gen + 1  # trước khi gửi, để luồng tự động biết vì sao bị dừng
            try:
                self.call("STOP", is_off=True)
            except Refused as exc:  # thử lại ở vòng sau; mất cáp thì bo mạch tự dừng
                self.log.append(f"! {exc}")
                continue
            done, self.alone = last, ALONE
            self.log.append("! " + ALONE)

    def _refresh(self, timeout=1.0):
        """Hỏi trạng thái của mọi tay đang có."""
        self.main.call("STATUS", timeout)
        for arm in self.arms[1:]:
            if arm.cal is None:  # vừa thấy tay 2
                arm._read_cal()
                self.main._tell_rest()
            arm.call("STATUS", timeout)
        self.main.flow.sync()

    def _drop(self, link):
        with self.send_lock:
            if self.link is not link:
                return
            self.link, self.fw, self.scale = None, "", None
            for arm in (self, self.second):
                arm.status = arm.cal = arm.setup = arm.sent_speed = arm.sent_smooth = None
                arm.parking, arm.cut = False, ""
        if link:
            link.close()

    def _connect(self, port):
        try:
            link = SerialLink(port, self._on_line, self.opener)
        except Exception as exc:
            self.log.append(f"! {exc}")
            raise Refused("Chương trình khác đang dùng bo mạch. Hãy đóng nó.", "start") from None
        self.link, self.port = link, port
        for _ in range(3):  # board có thể đang khởi động
            try:
                reply = self.call("HELLO", 0.7)
            except Refused:
                continue
            if re.match(r"HELLO:HMI2:2\.[4-8]\.", reply):
                self._read_cal()
                self._refresh()
                self.fw = reply[11:]
                for arm in self.arms:
                    if not arm.status["on"]:
                        arm.off_failed = False
            break
        if not self.fw:
            raise Refused(WRONG_FW, "flash")
        self.event = ""  # bỏ báo "vừa khởi động lại" do cắm cáp hoặc nạp

    def _read_cal(self):
        self.cal = json.loads(self.call("GETCAL")[4:])
        self._tell_rest()
        return self.cal

    def _tell_rest(self, gen=None):
        """Báo bo mạch rằng Home là tư thế nghỉ đã được xác nhận. Bo mạch quên khi Home đổi hoặc khi khởi động lại."""
        try:
            taught = json.loads(self.safe_path.read_text(encoding="utf-8")) == self.cal["home"]
        except (OSError, ValueError):
            taught = False
        if taught and len(self.arms) == 2:  # một tay thì không có gì phải khóa
            self.call("REST:1", gen=gen)

    # ---------- hành động từ trang web ----------
    def act(self, name, body):
        """Chạy một hành động. Trả về True nếu thành công; nếu không, self.error có lý do."""
        gen = self.off_gen
        self.event = ""
        try:
            flow = self.main.flow
            action = getattr(flow, "do_" + name[5:], None) if name.startswith("flow_") else getattr(self, "do_" + name, None)
            if action is None:
                raise Refused("Hành động không hợp lệ. Tải lại trang.")
            if self.flash["running"]:
                raise Refused("Đang cài phần mềm cho bo mạch. Chờ xong rồi thử lại.")
            if flow.running and name not in ("off", "stop", "clear", "flow_answer", "flow_damaged", "flow_step", "flow_sim"):
                raise Refused("Luồng tự động đang chạy. Bấm DỪNG hoặc Kết thúc trước.")
            if name in ("off", "stop", "clear", "flow_damaged"):
                action(body, gen)
            else:
                with self.cmd_lock:
                    action(body, gen)
            if self.link and self.fw and not self.flash["running"]:
                self._refresh()
        except Cancelled:
            return False
        except Refused as exc:
            self.error, self.fix = (self.event, "") if self.event else (str(exc), exc.fix)
            return False
        finally:
            self.step = ""
        self.error, self.fix = (self._off_text(), "off") if self.off_failed else (self.event, "")
        return True

    def _ready(self):
        if self.link is None:
            raise Refused("Chưa kết nối với bo mạch.", "start")
        if not self.fw:
            raise Refused(WRONG_FW, "flash")

    def _joint(self, body):
        self._ready()
        return integer(body.get("joint"), 0, self.grip, "Khớp")

    def do_clear(self, body, gen):
        """Đóng thông báo lỗi, hoặc xác nhận đã xem lời nhắc sau khi máy tự dừng."""
        if body.get("alone") is True:
            self.main.alone = ""

    def _find_ports(self):
        ports = [p["device"] for p in self.list_ports() if p["arm"]]
        if not ports:
            raise Refused("Chưa thấy bo mạch. Cắm cáp USB vào máy tính.", "start")
        return ports

    def do_start(self, body, gen):
        """Tìm bo mạch, kết nối, đọc cài đặt. Không làm tay máy động đậy."""
        if self.link and self.fw:
            return
        self._drop(self.link)
        self.step = "find"
        ports = self._find_ports()
        problem = None
        for port in ports:
            self.step = "connect"
            try:
                self._connect(port)
                return
            except Refused as exc:
                problem = exc
                self._drop(self.link)
        raise problem

    def do_disconnect(self, body, gen):
        # Cắt lỗi thì lần bấm đầu báo lỗi, lần sau vẫn nhả cổng để không bị kẹt.
        if self.link and self.fw and not self.off_failed:
            self.do_off(body, gen)
        self._drop(self.link)

    def _off_text(self):
        return OFF_FAILED if len(self.arms) == 1 else f"Chưa tắt được tay {self.number}. Ngắt công tắc nguồn servo của tay {self.number} ngay."

    def do_off(self, body, gen):
        """Cắt xung mọi tay. Bo mạch luôn thử cả hai: mạch này hỏng thì tay kia vẫn được cắt."""
        self.main._cut("OFF", self.arms)

    def _off_own(self):
        """Chỉ tắt tay này."""
        self.main._cut("OFF" if len(self.arms) == 1 else f"A{self.number}:OFF", [self])

    def _cut(self, command, arms):
        failed = None
        try:
            self.call(command, 1.5, is_off=True)
        except Refused as exc:
            if self.link is None:
                raise
            failed = self.second if exc.code == "PCA2" else arms[0]
        for arm in arms:
            arm.off_failed = arm is failed
            if arm is not failed and (failed is None or failed is self.second):  # tay này chắc chắn đã tắt
                arm.cut, arm.parking = "cut", False
                if arm.setup:
                    arm.setup = {"joint": arm.setup["joint"], "stage": "on"}
        if failed:
            raise Refused(failed._off_text(), "off")

    def do_safe(self, body, gen):
        """Người dùng xác nhận một tay đã tắt và nằm ở chỗ an toàn, nên tay kia được chạy."""
        self._ready()
        if body.get("sure") is not True:
            raise Refused("Phải nhìn tận nơi rồi xác nhận.")
        arm = self.main if integer(body.get("which"), 1, 2, "Tay") == 1 else self.main.second
        arm.call("SAFE", gen=gen)
        arm.off_failed, arm.parking = False, False
        for each in self.arms:  # thông báo "chưa tắt được" có thể nằm ở trang của tay kia
            each.error = each.fix = ""
        arm.cut = arm.cut or "cut"

    def do_find(self, body, gen):
        """Tìm lại mạch của tay 2: lệnh cắt thành công nghĩa là mạch đã trả lời."""
        self._ready()
        self.main.second.call("OFF", gen=gen)
        self.main.call("STATUS", gen=gen)
        if len(self.arms) == 1:
            raise Refused(ERRORS["PCA2"])

    def do_stop(self, body, gen):
        """Dừng băng tải, giữ cả hai tay tại chỗ và bỏ mọi lệnh đang chờ."""
        self.main._ready()
        self.main.call("STOP", is_off=True)

    # ---------- cân ----------
    def watch_scale(self):
        self.scale_until = time.monotonic() + 2

    def do_scale_zero(self, body, gen):
        self._ready()
        self.call("SCALE:ZERO", gen=gen)
        self.call("SCALE")

    def do_scale_cal(self, body, gen):
        self._ready()
        self.call(f"SCALE:CAL:{integer(body.get('grams'), 1, 9999, 'Khối lượng')}", gen=gen)
        self.call("SCALE")

    # ---------- chuyển động ----------
    def _speed(self, percent, gen, smooth=None):
        smooth = smooth or [1] * self.n  # cài đặt và tắt máy luôn chạy mượt
        if self.sent_smooth != smooth:
            self.call("SMOOTH:" + ",".join(map(str, smooth)), gen=gen)
            self.sent_smooth = list(smooth)
        if self.sent_speed != percent:
            self.call(f"SPEED:{percent}", gen=gen)
            self.sent_speed = percent

    def _settle(self, gen, timeout=60):
        """Chờ tay máy đứng yên."""
        deadline = time.monotonic() + timeout
        while True:
            self.call("STATUS", gen=gen)
            if not self.status["busy"]:
                return self.status
            if time.monotonic() > deadline:
                raise Refused("Tay máy chạy quá lâu. Kiểm tra rồi thử lại.")
            time.sleep(0.03)

    def _move(self, joint, angle, gen):
        """Đưa một khớp tới góc và chờ tới nơi."""
        self.call(f"SERVO:{joint}:{angle}", gen=gen)
        status = self._settle(gen)
        if status["a"][joint] != angle or not status["j"][joint]:
            raise Refused("Khớp chưa tới nơi. Thử lại.")

    def _switch_on(self, joints, gen):
        """Bật lần lượt từng khớp tại Home. Khớp đang bật thì bỏ qua."""
        self.call("ENABLE", gen=gen)
        self.cut = ""
        self._tell_rest(gen)
        for joint in joints:
            if not self.status["j"][joint]:
                self.call(f"SERVO:{joint}:{self.cal['home'][joint]}:ON", gen=gen)
                self.call("STATUS", gen=gen)
                time.sleep(JOINT_GAP_S)

    def do_power(self, body, gen):
        """Câu trả lời "Đúng" cho câu hỏi an toàn."""
        self._set_up()
        self._switch_on(range(self.n), gen)

    def _set_up(self):
        """Ngoài màn cài đặt từng khớp, không khớp nào được bật hay chạy khi tay này chưa cài đặt xong."""
        self._ready()
        count = sum(map(bool, self.cal["done"]))
        if not count:
            raise Refused("Bo mạch chưa có cài đặt của tay này, tay máy chưa cài đặt xong nên đang bị khóa. Làm Cài đặt lần đầu, từng khớp một.")
        if count < self.n:
            raise Refused(f"Tay máy chưa cài đặt xong ({count}/{self.n} khớp) nên đang bị khóa. Làm tiếp phần cài đặt.")

    def do_park(self, body, gen):
        """Tắt tay máy, phần 1: về chậm tư thế nghỉ. Phần 2 là do_park_off."""
        self._set_up()
        self._speed(SLOW, gen)
        self.call("HOME", gen=gen)
        self.parking = True

    def do_park_cancel(self, body, gen):
        if self.status and self.status["busy"]:
            self.call("STOP")
        self.parking = False

    def do_park_off(self, body, gen):
        self._ready()
        self.call("STATUS", gen=gen)
        if self.status["busy"] or not self._at_home():
            self.parking = False
            raise Refused("Tay máy chưa về tới tư thế nghỉ. Bấm Tắt tay máy lại.")
        self._off_own()
        self.cut = "parked"
        self.rest_path.write_text(json.dumps(self.cal["home"]), encoding="utf-8")

    def _at_home(self):
        return bool(self.status and self.cal and all(self.status["j"]) and self.status["a"] == self.cal["home"])

    def _may_jump(self):
        try:
            return self.cal is None or json.loads(self.rest_path.read_text(encoding="utf-8")) != self.cal["home"]
        except (OSError, ValueError):
            return True

    def do_servo(self, body, gen):
        self._set_up()
        joint = self._joint(body)
        angle = integer(body.get("angle"), self.cal["min"][joint], self.cal["max"][joint], f"Góc {self.names[joint]}")
        self._speed(self.speed, gen, self.smooth)
        self.call(f"SERVO:{joint}:{angle}", gen=gen)

    def do_nudge(self, body, gen):
        """Nhích một khớp rồi chờ xong, để giữ nút thì các lần nhích nối tiếp nhau."""
        self._set_up()
        joint = self._joint(body)
        delta = integer(body.get("delta"), -5, 5, "Bước nhích")
        self._speed(self.speed, gen, self.smooth)
        now = self._settle(gen)["a"][joint]
        goal = min(self.cal["max"][joint], max(self.cal["min"][joint], now + delta))
        if goal != now:
            self._move(joint, goal, gen)

    def do_home(self, body, gen):
        self._set_up()
        self._speed(self.speed, gen, self.smooth)
        self.call("HOME", gen=gen)

    def do_set_home(self, body, gen):
        """Lấy tư thế hiện tại làm Home của mọi khớp và là tư thế nghỉ an toàn. Không làm tay máy chạy."""
        self._ready()
        status = self._settle(gen)
        if not all(status["j"]):
            raise Refused(ERRORS["NOT_ALL"])
        for joint, angle in enumerate(status["a"]):
            if angle != self.cal["home"][joint]:
                self._save_cal(joint, gen, home=angle)
        self.safe_path.write_text(json.dumps(self.cal["home"]), encoding="utf-8")
        self._tell_rest(gen)

    def do_gripper(self, body, gen):
        self._set_up()
        self._speed(self.speed, gen, self.smooth)
        opens_at = "max" if self.cal["done"][self.grip] == 2 else "min"
        closes_at = "min" if opens_at == "max" else "max"
        self.call(f"SERVO:{self.grip}:{self.cal[opens_at if body.get('open') is True else closes_at][self.grip]}", gen=gen)

    def do_grip_range(self, body, gen):
        """Đặt góc mở và góc đóng của kẹp. Đây cũng là giới hạn của kẹp, nên thanh trượt đi giữa hai góc này."""
        self._set_up()
        opened, closed = integer(body.get("open"), 0, MAX_ANGLE, "Góc mở"), integer(body.get("close"), 0, MAX_ANGLE, "Góc đóng")
        low, high = min(opened, closed), max(opened, closed)
        if high - low < 5:
            raise Refused("Góc mở và góc đóng phải cách nhau ít nhất 5°.")
        now = self._settle(gen)["a"][self.grip]
        goal = min(high, max(low, now))
        if self.status["j"][self.grip] and goal != now:  # đang nằm ngoài khoảng mới: nới ra, đi vào trong, rồi mới lưu
            self._save_cal(self.grip, gen, min=min(low, self.cal["min"][self.grip]), max=max(high, self.cal["max"][self.grip]))
            self._speed(SLOW, gen)
            self._move(self.grip, goal, gen)
        self._save_cal(self.grip, gen, min=low, max=high, home=min(high, max(low, self.cal["home"][self.grip])), done=2 if opened > closed else 1)

    # ---------- cài đặt lần đầu ----------
    # Mỗi khớp: on -> low -> high -> home -> done. Với kẹp, low là "mở hết", high là "đóng hết".
    def _save_cal(self, joint, gen, **change):
        """Lưu giới hạn, Home, đã cài của một khớp. Không đổi xung nên bo mạch không cắt."""
        self.call(f"SETCAL:{joint}:" + ":".join(
            str(change.get(k, self.cal[k][joint])) for k in ("min", "max", "home", "pmin", "pmax", "inv", "done")), 2.0, gen)
        cal = self._read_cal()
        if any(cal[k][joint] != v for k, v in change.items()):
            raise Refused("Bo mạch đọc lại cài đặt không khớp. Thử lại.")

    def _setup(self, *stages):
        self._ready()
        if self.setup is None or self.setup["stage"] not in stages:
            raise Refused("Bước này đã qua. Làm theo nút chính trên màn hình.")
        return self.setup

    def do_setup_begin(self, body, gen):
        """Vào màn cài đặt ở khớp đầu tiên chưa xong, hoặc làm lại một khớp đã chọn."""
        self._ready()
        if body.get("joint") is not None:
            joint = self._joint(body)
        else:
            joint = next((i for i in range(self.n) if not self.cal["done"][i]), None)
            if joint is None:
                raise Refused(f"Cả {self.n} khớp đã cài đặt xong.")
        self.setup = {"joint": joint, "stage": "on"}

    def do_setup_on(self, body, gen):
        setup = self._setup("on")
        joint = setup["joint"]
        if self.guide:
            return self._setup_on_guided(joint, body, gen)
        self._speed(SLOW, gen)
        self.call("STATUS", gen=gen)
        if joint == self.grip:  # giữ khoảng người dùng đã đặt, để kẹp không giật khỏi Home đã lưu
            low, high = min(GRIP_RANGE[0], self.cal["min"][joint]), max(GRIP_RANGE[1], self.cal["max"][joint])
        else:
            low, high = (0, top_angle(joint, *(self.cal[k][joint] for k in ("pmin", "pmax", "inv"))))
        if self.status["j"][joint]:  # làm lại một khớp đang bật
            low, high = min(low, self.status["a"][joint]), max(high, self.status["a"][joint])
        self._save_cal(joint, gen, min=low, max=high, home=min(high, max(low, self.cal["home"][joint])), done=0)
        self._setup_live(joint, "low", gen)

    def _setup_live(self, joint, stage, gen, wide=False):
        """Bật lại các khớp đã xong ở Home, rồi mới bật khớp đang cài."""
        self._switch_on([i for i in range(self.n) if self.cal["done"][i] and i != joint] + [joint], gen)
        angle = self.status["a"][joint]
        self.setup = {"joint": joint, "stage": stage, "start": angle, "seen": [angle, angle], "small": 0,
                      "since": time.monotonic(), "relieved": False, "extended": False, "wide": wide}

    def _setup_on_guided(self, joint, body, gen):
        """Tay có số gợi ý từ tay khác: người dùng chọn chỗ bắt đầu, gợi ý không bao giờ tự thành cài đặt."""
        self._speed(SLOW, gen)
        self.call("STATUS", gen=gen)
        wide = joint in self.guide["unknown_servo"]
        if wide:
            pulse = integer(body.get("start"), PULSE_LOW, PULSE_HIGH, "Xung bắt đầu")
            start = round((pulse - WIDE_MIN) * 180 / (WIDE_MAX - WIDE_MIN))
            change = {"pmin": WIDE_MIN, "pmax": WIDE_MAX, "inv": 0, "min": 0, "max": top_angle(joint, WIDE_MIN, WIDE_MAX, 0)}
        else:
            top = top_angle(joint, *(self.cal[k][joint] for k in ("pmin", "pmax", "inv")))
            start = integer(body.get("start"), 0, top, "Góc bắt đầu")
            if joint == self.grip:  # khoảng khởi điểm hẹp, muốn đi xa hơn phải nới từng độ
                change = {"min": min(start, self.guide["min"][joint]), "max": max(start, self.guide["max"][joint])}
            else:
                change = {"min": 0, "max": top}
        if self.status["j"][joint]:  # làm lại một khớp đang bật: tắt trước, để nó bắt đầu ở chỗ người dùng chọn
            self._off_own()
            gen = self.off_gen
        self._save_cal(joint, gen, **change, home=start, done=0)
        self.call("STATUS", gen=gen)  # đổi xung thì bo mạch đã tắt mọi khớp
        self._setup_live(joint, "low" if joint == self.grip else "dir", gen, wide)

    def do_setup_dir(self, body, gen):
        """Người dùng đã nhích và so chiều quay với tay trắng."""
        setup = self._setup("dir")
        joint, same = setup["joint"], body.get("same")
        if type(same) is not bool:
            raise Refused("Chọn cùng chiều hay ngược chiều.")
        if setup["seen"][1] - setup["seen"][0] < 2:
            raise Refused("Nhích thử vài bước để thấy khớp quay chiều nào đã.")
        now = self._settle(gen)["a"][joint]
        if same or setup["wide"]:  # khớp dò theo xung: đảo khi lưu, lúc này không phải tắt
            setup.update(stage="low", start=now, seen=[now, now], flip=not same, since=time.monotonic(), relieved=False)
            return
        inv = 1 - self.cal["inv"][joint]
        mirrored = 180 - now
        if not 0 <= mirrored <= top_angle(joint, self.cal["pmin"][joint], self.cal["pmax"][joint], inv):
            raise Refused("Nhích khớp về dưới 180° rồi bấm lại.")
        self._save_cal(joint, gen, min=0, max=top_angle(joint, self.cal["pmin"][joint], self.cal["pmax"][joint], inv), home=mirrored, inv=inv, done=0)
        self.cut = "cut"
        self.setup = {"joint": joint, "stage": "on", "start": mirrored}

    def do_setup_travel(self, body, gen):
        """Góc quay thật giữa hai chỗ chạm, đo bằng thước. Đổi thang nên bo mạch cắt xung trước khi lưu."""
        setup = self._setup("travel")
        joint, degrees = setup["joint"], integer(body.get("degrees"), 10, 330, "Góc quay đo được")
        low, high, home = (self.cal[k][joint] for k in ("min", "max", "home"))
        want = self.guide["home"][joint]
        found, per = scale_joint(low, high, home, setup["touch"], degrees, want, setup["flip"])
        row = {"joint": self.names[joint], "time": time.strftime("%Y-%m-%d %H:%M:%S"), "touch_us": [round(wide_us(u)) for u in setup["touch"]],
               "home_us": round(wide_us(home)), "degrees": degrees, "us_per_degree": round(per, 2), "same_home": found["home"] == want}
        self.cut = "cut"
        self._save_cal(joint, gen, **found)
        with self.seq_path.with_name(f"do_khop{self.number}.json").open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.setup = {"joint": joint, "stage": "done", "measured": row}

    def do_setup_wiggle(self, body, gen):
        """Nhích thử 5 độ rồi về, để xem khớp nào động."""
        setup = self._setup("dir", "low", "high", "home")
        self._speed(SLOW, gen)
        self.call(f"TEST:{setup['joint']}", gen=gen)
        self._settle(gen)
        setup["since"] = time.monotonic()

    def do_setup_nudge(self, body, gen):
        setup = self._setup("dir", "low", "high", "home")
        joint, delta = setup["joint"], body.get("delta")
        if delta not in (-1, 1, -3, 3) or type(delta) is not int:
            raise Refused("Bước nhích không hợp lệ. Tải lại trang.")
        if abs(delta) > 1 and setup["wide"]:
            raise Refused("Khớp này chưa rõ loại servo nên chỉ đi từng bước nhỏ.")
        if abs(delta) > 1 and setup["small"] < SMALL_FIRST:
            raise Refused("Nhích bước nhỏ vài lần trước đã.")
        self._speed(SLOW, gen)
        now = self._settle(gen)["a"][joint]
        goal = min(self.cal["max"][joint], max(self.cal["min"][joint], now + delta))
        if goal != now:
            self._move(joint, goal, gen)
        setup["small"] += abs(delta) == 1
        self._touched(setup, goal)

    def _touched(self, setup, angle):
        setup["seen"] = [min(setup["seen"][0], angle), max(setup["seen"][1], angle)]
        setup["since"], setup["relieved"] = time.monotonic(), False

    def do_setup_extend(self, body, gen):
        """Nới khoảng của kẹp đúng 1 độ rồi đi tới đó."""
        setup = self._setup("low", "high")
        if setup["joint"] != self.grip:
            raise Refused("Chỉ nới được khoảng của kẹp.")
        now = self._settle(gen)["a"][self.grip]
        if now == self.cal["min"][self.grip] and now > 0:
            goal = now - 1
            self._save_cal(self.grip, gen, min=goal)
        elif now == self.cal["max"][self.grip] and now < MAX_ANGLE:
            goal = now + 1
            self._save_cal(self.grip, gen, max=goal)
        else:
            raise Refused("Chưa tới cuối khoảng cho phép nên chưa cần nới.")
        setup["extended"] = True
        self._speed(SLOW, gen)
        self._move(self.grip, goal, gen)
        self._touched(setup, goal)

    def do_setup_mark(self, body, gen):
        """Nút chính: Đặt làm giới hạn (hai lần), rồi Đặt làm Home."""
        setup = self._setup("low", "high", "home")
        joint, stage = setup["joint"], setup["stage"]
        now = self._settle(gen)["a"][joint]
        self._speed(SLOW, gen)
        home = self.cal["home"][joint]
        if stage == "home" and setup["wide"]:
            self._save_cal(joint, gen, home=now)
            setup["stage"] = "travel"
            return
        if stage == "home":
            self._save_cal(joint, gen, home=now, done=2 if setup.get("opens_high") else 1)
            setup["stage"] = "done"
            return
        if joint == self.grip:
            if stage == "low":
                inside = now + MARGIN if now < setup["start"] else now - MARGIN if now > setup["start"] else now
                if inside != now:
                    self._move(self.grip, inside, gen)
                setup["open"] = now
            else:
                opened = setup["open"]
                low, high = min(opened, now) + MARGIN, max(opened, now) - MARGIN
                if high - low < 5:
                    raise Refused("Vị trí mở và đóng gần nhau quá. Đóng kẹp thêm rồi đặt lại.")
                self._move(self.grip, low if now < opened else high, gen)
                self._save_cal(self.grip, gen, min=low, max=high, home=min(high, max(low, home)))
                setup["opens_high"] = opened > now
        elif stage == "low":
            if now + MARGIN > self.cal["max"][joint] - 10:
                raise Refused("Hãy đi về phía nút bên trái trước, rồi đặt giới hạn.")
            setup["touch"] = [now]
            self._move(joint, now + MARGIN, gen)
            self._save_cal(joint, gen, min=now + MARGIN, home=max(home, now + MARGIN))
        else:
            if now - MARGIN < self.cal["min"][joint] + 10:
                raise Refused("Hai giới hạn gần nhau quá. Đi tiếp về phía nút bên phải rồi đặt lại.")
            setup["touch"] = [setup["touch"][0], now]
            self._move(joint, now - MARGIN, gen)
            self._save_cal(joint, gen, max=now - MARGIN, home=min(home, now - MARGIN))
        angle = self.status["a"][joint]
        setup.update(stage="high" if stage == "low" else "home", start=angle, seen=[angle, angle], small=0,
                     since=time.monotonic(), relieved=False)

    def do_setup_next(self, body, gen):
        self._setup("done")
        joint = next((i for i in range(self.n) if not self.cal["done"][i]), None)
        self.setup = None if joint is None else {"joint": joint, "stage": "on"}

    def do_setup_leave(self, body, gen):
        """Để sau: tắt tay máy (trang đã nhắc đỡ), giữ các khớp đã xong."""
        self._ready()
        if self.status["on"]:
            self._off_own()
        self.setup = None

    def do_setup_skip(self, body, gen):
        """Bỏ qua cài đặt: khớp chưa xong dùng số chưa kiểm tra. Tắt tay trước, không làm khớp nào chạy."""
        self._ready()
        if self.number == 2 and not self.guide:
            raise Refused("Không thấy số của tay 2 (goi_y2.json). Cài đặt từng khớp.")
        if body.get("sure") is not True:
            raise Refused("Phải đọc cảnh báo rồi xác nhận.")
        self._off_own()
        gen = self.off_gen  # lần tắt vừa rồi là của chính nút này, không phải người dùng cắt xung
        for joint in range(self.n):
            if self.cal["done"][joint]:
                continue
            change = {}
            if self.guide:
                low, high, home = (self.guide[k][joint] for k in ("min", "max", "home"))
                if self.cal["pmin"][joint] == WIDE_MIN and self.cal["pmax"][joint] == WIDE_MAX:  # giới hạn đã dò được thì giữ lại
                    unit = lambda a: (wide_us(a) - 1000) * 180 / 1000
                    if self.cal["min"][joint] > 0:
                        low = max(low, math.ceil(unit(self.cal["min"][joint])))
                    if self.cal["max"][joint] < top_angle(joint, WIDE_MIN, WIDE_MAX, 0):
                        high = min(high, math.floor(unit(self.cal["max"][joint])))
                if high - low < 10:
                    raise Refused(f"Giới hạn đã dò của {self.names[joint]} không khớp với số gợi ý. Cài đặt khớp này trước.")
                change = {"min": low, "max": high, "home": min(high, max(low, home)), "pmin": 1000, "pmax": 2000}
            self._save_cal(joint, gen, **change, done=1)
        self.setup = None

    def do_setup_swap(self, body, gen):
        """Sai khớp: đổi kênh của khớp đang cài với khớp vừa động. Bo mạch cắt xung trước khi lưu."""
        setup = self._setup("on", "dir", "low", "high", "home")
        joint, moved = setup["joint"], integer(body.get("moved"), 0, self.grip, "Khớp")
        if moved == joint:
            raise Refused("Đó đúng là khớp đang cài. Bấm Tiếp tục để làm tiếp.")
        channels = list(self.cal["map"])
        channels[joint], channels[moved] = channels[moved], channels[joint]
        self._save_map(channels, gen)

    def do_setup_socket(self, body, gen):
        """Không có gì chuyển động: thử ổ cắm trống kế tiếp trên mạch servo."""
        setup = self._setup("on", "dir", "low", "high", "home")
        channels = list(self.cal["map"])
        old = channels[setup["joint"]]
        channels[setup["joint"]] = next(c % 16 for c in range(old + 1, old + 16) if c % 16 not in channels)
        self._save_map(channels, gen)

    def _save_map(self, channels, gen):
        self.call("SETMAP:" + ",".join(map(str, channels)), 2.0, gen)
        self.cut = "cut"
        if self.setup:
            self.setup = {"joint": self.setup["joint"], "stage": "on"}
        if self._read_cal()["map"] != channels:
            raise Refused("Bo mạch đọc lại kênh không khớp. Thử lưu lại.")

    def _relieve(self):
        """Khớp đứng quá lâu ở gần cuối hành trình thì lùi lại, để servo khỏi gồng và nóng."""
        setup = self.setup
        if not setup or setup["stage"] not in ("dir", "low", "high", "home", "travel"):
            return
        joint = setup["joint"]
        if not self.status["j"][joint]:  # bo mạch tự tắt (mất mạch servo, khởi động lại)
            self.setup = {"joint": joint, "stage": "on"}
            return
        if setup["stage"] in ("dir", "home", "travel") or setup["relieved"] or self.status["busy"] or time.monotonic() - setup["since"] < HOLD_S:
            return
        now, (low, high) = self.status["a"][joint], setup["seen"]
        travelled = high - low >= BACK_OFF
        at_low = now <= self.cal["min"][joint] + 2 or travelled and now <= low + 2
        at_high = now >= self.cal["max"][joint] - 2 or travelled and now >= high - 2
        if at_low == at_high:
            return
        gen = self.off_gen
        self._speed(SLOW, gen)
        self._move(joint, now + BACK_OFF if at_low else now - BACK_OFF, gen)
        setup["since"], setup["relieved"] = time.monotonic(), True

    # ---------- Nâng cao ----------
    def do_map(self, body, gen):
        joint = self._joint(body)
        channel = integer(body.get("channel"), 0, 15, "Kênh")
        channels = list(self.cal["map"])
        channels[joint] = channel
        for other in range(self.n):
            if other != joint and channels[other] == channel:
                raise Refused(f"CH{channel} đang dùng cho {self.names[other]}. "
                              f"Chuyển {self.names[other]} sang kênh trống trước.")
        self._save_map(channels, gen)

    def do_cal(self, body, gen):
        joint = self._joint(body)
        low = integer(body.get("min"), 0, MAX_ANGLE, "Góc nhỏ nhất")
        high = integer(body.get("max"), 0, MAX_ANGLE, "Góc lớn nhất")
        if low >= high:
            raise Refused("Góc nhỏ nhất phải nhỏ hơn góc lớn nhất.")
        values = [low, high, integer(body.get("home"), low, high, "Home"),
                  integer(body.get("pmin"), 500, 2500, "Xung nhỏ nhất"),
                  integer(body.get("pmax"), 500, 2500, "Xung lớn nhất"), int(body.get("inv") is True)]
        if values[3] >= values[4]:
            raise Refused("Xung nhỏ nhất phải nhỏ hơn xung lớn nhất.")
        top = top_angle(joint, *values[3:])
        if high > top:
            raise Refused(f"Với xung và chiều này, góc lớn nhất chỉ được tới {top}, để xung không vượt {PULSE_LOW}-{PULSE_HIGH} µs.")
        change = dict(zip(("min", "max", "home", "pmin", "pmax", "inv"), values))
        if any(change[k] != self.cal[k][joint] for k in ("pmin", "pmax", "inv")):
            change["done"] = 0  # cùng một góc nay là vị trí khác, nên phải tìm lại giới hạn
            self.cut = "cut"
        self._save_cal(joint, gen, **change)

    def do_prefs(self, body, gen):
        """Tốc độ và thời gian nghỉ giữa các bước."""
        speed = integer(body.get("speed"), 25, 100, "Tốc độ")
        self._store(self.sequences, speed, integer(body.get("pause"), 0, 3000, "Thời gian nghỉ"))

    def do_smooth(self, body, gen):
        """Chọn một khớp chạy mượt hay chạy thẳng tới góc. Áp dụng từ lần di chuyển sau."""
        smooth = list(self.smooth)
        smooth[integer(body.get("joint"), 0, self.grip, "Khớp")] = int(body.get("on") is not False)
        self._store(self.sequences, smooth=smooth)

    def do_belt(self, body, gen):
        self._ready()
        op = body.get("op")
        if op == "speed":
            self.call(f"BELT:SPEED:{integer(body.get('value'), 0, 100, 'Tốc độ băng tải')}", gen=gen)
        elif op in ("START", "STOP", "DIR:FWD", "DIR:REV"):
            self.call(f"BELT:{op}", gen=None if op == "STOP" else gen)
        elif op == "IR2":  # bấm tay: chạy tới IR 2 rồi bo mạch tự dừng, dùng tốc độ và thời hạn đã lưu ở luồng
            cfg = self.main.flow.config
            self.call(f"BELT:SPEED:{cfg['belt_speed']}", gen=gen)
            self.call(f"BELT:TO:2:{cfg['belt_limit_s']}", gen=gen)
        else:
            raise Refused("Lệnh băng tải không hợp lệ. Tải lại trang.")

    # ---------- bài (chuỗi bước) ----------
    def _load_sequences(self):
        """bai.json: {"speed", "pause", "smooth", "items": [{"name", "steps": [[6 góc], ...]}]}. File hỏng thì không ghi đè."""
        if not self.seq_path.exists():
            return
        try:
            data = json.loads(self.seq_path.read_text(encoding="utf-8"))
            if self.number == 2 and any(len(step) == 4 for item in data["items"] for step in item["steps"]):
                old = self.seq_path.with_name("bai2_tay_cu_4_khop.json")  # bài của tay cũ: giữ lại, không dùng được
                if not old.exists():
                    old.write_bytes(self.seq_path.read_bytes())
                return
            for item in data["items"]:
                if not isinstance(item["name"], str) or not all(len(step) == self.n for step in item["steps"]):
                    raise ValueError
                for step in item["steps"]:
                    for joint, angle in enumerate(step):
                        integer(angle, 0, MAX_ANGLE, "Góc")
            self.speed = integer(data["speed"], 25, 100, "Tốc độ")
            self.pause = integer(data["pause"], 0, 3000, "Thời gian nghỉ")
            smooth = [integer(v, 0, 1, "Chạy mượt") for v in data.get("smooth", self.smooth)]  # file cũ chưa có mục này
            if len(smooth) != self.n:
                raise ValueError
            self.smooth = smooth
            self.sequences = data["items"]
        except (OSError, ValueError, TypeError, KeyError, Refused):
            self.seq_broken = True
            self.error = f"File {self.seq_path.name} bị hỏng. Sửa hoặc đổi tên file rồi mở lại chương trình."

    def _store(self, items, speed=None, pause=None, smooth=None):
        if self.seq_broken:
            raise Refused(f"File {self.seq_path.name} bị hỏng. Sửa hoặc đổi tên file rồi mở lại chương trình.")
        speed, pause = self.speed if speed is None else speed, self.pause if pause is None else pause
        smooth = self.smooth if smooth is None else smooth
        temp = self.seq_path.with_name(self.seq_path.name + ".tmp")
        temp.write_text(json.dumps({"speed": speed, "pause": pause, "smooth": smooth, "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(temp, self.seq_path)
        self.sequences, self.speed, self.pause, self.smooth = items, speed, pause, smooth

    def _find(self, body):
        for item in self.sequences:
            if item["name"] == body.get("name"):
                return item
        raise Refused("Không tìm thấy bài này. Chọn bài khác.")

    def _steps(self, body, change):
        """Ghi lại danh sách bước của một bài sau khi change(steps) sửa bản sao."""
        target = self._find(body)
        steps = list(target["steps"])
        change(steps)
        self._store([{**item, "steps": steps} if item is target else item for item in self.sequences])

    def do_seq_new(self, body, gen):
        names = [item["name"] for item in self.sequences]
        if len(names) >= MAX_SEQUENCES:
            raise Refused(f"Đã đủ {MAX_SEQUENCES} bài. Xóa bớt rồi tạo lại.")
        name = next(f"Bài {n}" for n in range(1, MAX_SEQUENCES + 2) if f"Bài {n}" not in names)
        self._store(self.sequences + [{"name": name, "steps": []}])

    def do_seq_import(self, body, gen):
        """Nạp kịch bản từ file: thêm thành bài mới, không làm tay máy chạy. Giới hạn khớp được kiểm tra lúc chạy."""
        names = [item["name"] for item in self.sequences]
        if len(names) >= MAX_SEQUENCES:
            raise Refused(f"Đã đủ {MAX_SEQUENCES} bài. Xóa bớt rồi nạp lại.")
        steps, name = body.get("steps"), body.get("name")
        if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS or \
                not all(isinstance(step, list) and len(step) == self.n for step in steps):
            raise Refused(f"File không đúng định dạng. Cần \"steps\" gồm 1 đến {MAX_STEPS} bước, mỗi bước {self.n} góc.")
        for number, step in enumerate(steps, 1):
            for joint, angle in enumerate(step):
                integer(angle, 0, MAX_ANGLE, f"Bước {number}, góc {self.names[joint]}")
        base = (name.strip() if isinstance(name, str) else "")[:30].strip() or "Kịch bản"
        name = next(n for n in [base] + [f"{base[:26]} {k}" for k in range(2, MAX_SEQUENCES + 2)] if n not in names)
        draft = {"draft": True} if self.guide else {}  # file có thể dạy trên tay khác
        self._store(self.sequences + [{"name": name, "steps": steps, **draft}])

    def do_seq_rename(self, body, gen):
        target, new = self._find(body), body.get("new")
        new = new.strip() if isinstance(new, str) else ""
        if not 1 <= len(new) <= 30:
            raise Refused("Nhập tên bài, tối đa 30 ký tự.")
        if new != target["name"] and new in [item["name"] for item in self.sequences]:
            raise Refused("Đã có bài tên này. Chọn tên khác.")
        self._store([{**item, "name": new} if item is target else item for item in self.sequences])

    def do_seq_delete(self, body, gen):
        target = self._find(body)
        self._store([item for item in self.sequences if item is not target])

    def do_step_save(self, body, gen):
        """Lưu vị trí hiện tại thành bước cuối, chèn ngay sau bước after, hoặc thay bước index."""
        self._ready()
        status = self._settle(gen)
        if not all(status["j"]):
            raise Refused(ERRORS["NOT_ALL"])
        index, after = body.get("index"), body.get("after")

        def change(steps):
            if index is not None:
                steps[integer(index, 0, len(steps) - 1, "Bước")] = status["a"]
            elif len(steps) >= MAX_STEPS:
                raise Refused(f"Bài đã đủ {MAX_STEPS} bước.")
            elif after is not None:
                steps.insert(integer(after, 0, len(steps) - 1, "Bước") + 1, status["a"])
            else:
                steps.append(status["a"])
        self._steps(body, change)

    def do_step_set(self, body, gen):
        """Sửa tay 6 góc của một bước. Không làm tay máy chạy."""
        angles = body.get("angles")
        if not isinstance(angles, list) or len(angles) != self.n:
            raise Refused(f"Cần đủ {self.n} góc.")
        low, high = (self.cal["min"], self.cal["max"]) if self.cal else ([0] * self.n, [MAX_ANGLE] * self.n)
        angles = [integer(a, low[j], high[j], f"Góc {self.names[j]}") for j, a in enumerate(angles)]

        def change(steps):
            steps[integer(body.get("index"), 0, len(steps) - 1, "Bước")] = angles
        self._steps(body, change)

    def do_step_copy(self, body, gen):
        """Nhân đôi một bước, bản sao nằm ngay sau nó."""
        def change(steps):
            index = integer(body.get("index"), 0, len(steps) - 1, "Bước")
            if len(steps) >= MAX_STEPS:
                raise Refused(f"Bài đã đủ {MAX_STEPS} bước.")
            steps.insert(index + 1, list(steps[index]))
        self._steps(body, change)

    def do_step_move(self, body, gen):
        """Đưa một bước tới vị trí khác trong bài. Không làm tay máy chạy."""
        def change(steps):
            index, to = (integer(body.get(k), 0, len(steps) - 1, "Bước") for k in ("index", "to"))
            steps.insert(to, steps.pop(index))
        self._steps(body, change)

    def do_step_go(self, body, gen):
        """Đưa tay máy tới đúng một bước."""
        self._ready()
        item = self._find(body)
        steps = item["steps"]
        index = integer(body.get("index"), 0, len(steps) - 1, "Bước")
        if not item.get("draft"):
            return self._run([steps[index]], gen, index + 1)
        if body.get("empty") is not True:
            raise Refused("Bài nháp: lấy hết hộp ra rồi xác nhận ở giao diện kỹ thuật, mỗi lần chỉ đi một bước.")
        self._run([steps[index]], gen, index + 1, slow=True)
        if self._settle(gen)["a"] == steps[index]:
            self.tried.add((item["name"], tuple(steps[index])))

    def do_seq_approve(self, body, gen):
        """Bỏ nhãn nháp, chỉ khi mọi bước đã đi thử đúng như đang lưu."""
        self._set_up()
        target = self._find(body)
        left = [str(n) for n, step in enumerate(target["steps"], 1) if (target["name"], tuple(step)) not in self.tried]
        if left or not target["steps"]:
            raise Refused(f"Chưa đi thử bước {', '.join(left)}." if left else "Bài này chưa có bước nào.")
        if body.get("sure") is not True:
            raise Refused("Phải nhìn tận nơi rồi xác nhận.")
        self._store([{k: v for k, v in item.items() if k != "draft"} if item is target else item for item in self.sequences])

    def do_step_delete(self, body, gen):
        self._steps(body, lambda steps: steps.pop(integer(body.get("index"), 0, len(steps) - 1, "Bước")))

    def do_seq_run(self, body, gen):
        self._ready()
        item = self._find(body)
        steps = item["steps"]
        if item.get("draft"):
            raise Refused("Đây là bài nháp từ tay trắng, chưa kiểm tra trên tay này. Chỉ được đi thử từng bước, không có hộp.")
        if not steps:
            raise Refused("Bài này chưa có bước nào. Dạy tay máy trước.")
        self._run(steps, gen)

    def _run(self, steps, gen, first=1, slow=False):
        self._set_up()
        for number, step in enumerate(steps, first):
            for joint, angle in enumerate(step):
                if not self.cal["min"][joint] <= angle <= self.cal["max"][joint]:
                    raise Refused(f"Bước {number} vượt giới hạn của {self.names[joint]}. Bấm Sửa ở bước này.")
        self._speed(*(SLOW, gen) if slow else (self.speed, gen, self.smooth))
        self.call(f"PAUSE:{self.pause}", gen=gen)
        self.call("RUN:" + "|".join(",".join(map(str, step)) for step in steps), gen=gen)

    # ---------- chuyển tay 2 giữa hai máy tính ----------
    def arm2_export(self):
        """Mọi cài đặt và bài của tay 2. Chỉ đọc."""
        arm = self.main.second
        arm._ready()
        if arm.seq_broken:
            raise Refused(f"File {arm.seq_path.name} bị hỏng nên chưa xuất được.")
        return {"kind": ARM2_KIND, "fw": self.main.fw, "cal": arm.cal, "speed": arm.speed, "pause": arm.pause, "smooth": arm.smooth, "items": arm.sequences}

    def do_arm2_import(self, body, gen):
        """Nhập file Xuất tay 2. Không có sure: chỉ so và ghi vào changes. Có sure: ghi đúng những gì đã xem.

        Không gửi lệnh chuyển động nào. Tay 2 phải tắt sẵn, vì đổi kênh, xung hay chiều làm bo mạch cắt xung.
        """
        main, arm = self.main, self.main.second
        seen, main.changes = main.changes, []
        arm._ready()
        for each in self.arms:
            if each._settle(gen)["on"] and each is arm:
                raise Refused("Tắt tay 2 trước khi nhập.")
        if arm.setup:
            raise Refused("Tay 2 đang cài đặt dở. Bấm Để sau ở màn cài đặt rồi nhập lại.")
        old, new = self.arm2_export(), arm._checked(body.get("data"))
        names = dict.fromkeys(item["name"] for item in old["items"] + new["items"])
        sides = [{item["name"]: item for item in side["items"]} for side in (old, new)]
        shown = [[f"{arm.names[j]}, {title}", old["cal"][k][j], new["cal"][k][j]] for j in range(arm.n) for k, title in CAL_NAMES.items()]
        shown += [["Tốc độ (%)", old["speed"], new["speed"]], ["Nghỉ giữa các bước (ms)", old["pause"], new["pause"]]]
        shown += [[f"{arm.names[j]}, Chạy mượt", old["smooth"][j], new["smooth"][j]] for j in range(arm.n)]
        for name in names:
            one, two = ((" | ".join(",".join(map(str, step)) for step in side[name]["steps"]) or "chưa có bước") + (" (nháp)" if side[name].get("draft") else "")
                        if name in side else "không có" for side in sides)
            shown.append([f"Bài: {name}", one, two])
        changes = [row for row in shown if row[1] != row[2]]
        if old["fw"].removesuffix("-gia") != new["fw"].removesuffix("-gia"):
            changes.append(["Phần mềm bo mạch (chỉ để biết, không đổi)", old["fw"], new["fw"]])
        if body.get("sure") is not True:
            main.changes = changes
            return
        if changes != seen:
            raise Refused("Cài đặt đã thay đổi sau khi xem. Chọn lại file rồi xem lại.")
        backup = arm.seq_path.with_name(time.strftime("tay2_truoc_nhap_%Y%m%d_%H%M%S.json"))
        backup.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
        if any(old["cal"][k] != new["cal"][k] for k in ("map", "home", "pmin", "pmax", "inv")):  # tư thế nghỉ khác: phải nhìn tận nơi rồi xác nhận lại
            arm.safe_path.unlink(missing_ok=True)
            arm.rest_path.unlink(missing_ok=True)
            arm.call("REST:0", gen=gen)
        try:
            arm._write_cal(new["cal"], gen)
            arm._store(new["items"], new["speed"], new["pause"], new["smooth"])
        except (Refused, OSError) as exc:
            try:
                arm._write_cal(old["cal"], None)
            except Refused:
                raise Refused(f"Nhập lỗi và chưa trả lại được cài đặt cũ. Đừng bật tay 2. Nhập lại file {backup.name}. ({exc})") from None
            raise Refused(f"Chưa nhập được, đã giữ cài đặt cũ. {exc}") from None

    def _checked(self, data):
        """Kiểm tra hết file trước khi ghi bất cứ gì. Trả về bản chỉ có các mục đã biết."""
        try:
            if data["kind"] != ARM2_KIND or not re.fullmatch(r"\d+\.\d+\.\d+(-gia)?", data["fw"]):
                raise ValueError
            cal = {k: list(data["cal"][k]) for k in CAL_NAMES}
            speed, pause = integer(data["speed"], 25, 100, "Tốc độ"), integer(data["pause"], 0, 3000, "Thời gian nghỉ")
            smooth = [integer(v, 0, 1, "Chạy mượt") for v in data["smooth"]]
            items = [{"name": item["name"], "steps": [list(step) for step in item["steps"]], **({"draft": True} if item.get("draft") else {})} for item in data["items"]]
            names = [item["name"] for item in items]
            if any(len(row) != self.n for row in [smooth, *cal.values(), *(step for item in items for step in item["steps"])]) or \
                    len(set(names)) != len(names) or len(names) > MAX_SEQUENCES or \
                    any(not isinstance(name, str) or not 1 <= len(name) <= 40 for name in names) or any(len(item["steps"]) > MAX_STEPS for item in items):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise Refused("File này không phải file Xuất tay 2, hoặc đã hỏng. Chưa đổi gì.") from None
        for item in items:
            for step in item["steps"]:
                for joint, angle in enumerate(step):
                    integer(angle, 0, MAX_ANGLE, f"{item['name']}, góc {self.names[joint]}")
        for j, name in enumerate(self.names):
            low, high = (integer(cal[k][j], 0, MAX_ANGLE, f"{name}, {CAL_NAMES[k]}") for k in ("min", "max"))
            integer(cal["map"][j], 0, 15, f"{name}, Kênh")
            integer(cal["home"][j], low, high, f"{name}, Home")
            pmin, pmax = (integer(cal[k][j], PULSE_LOW, PULSE_HIGH, f"{name}, {CAL_NAMES[k]}") for k in ("pmin", "pmax"))
            integer(cal["inv"][j], 0, 1, f"{name}, Đảo chiều")
            integer(cal["done"][j], 0, 2, f"{name}, Đã cài đặt")
            if low >= high or pmin >= pmax or high > top_angle(j, pmin, pmax, cal["inv"][j]):
                raise Refused(f"Giới hạn hoặc xung của {name} trong file không hợp lệ. Chưa đổi gì.")
        if len(set(cal["map"])) != self.n:
            raise Refused("Hai khớp trong file trùng kênh. Chưa đổi gì.")
        return {"fw": data["fw"], "cal": cal, "speed": speed, "pause": pause, "smooth": smooth, "items": items}

    def _write_cal(self, cal, gen):
        """Ghi cả bộ cài đặt rồi đọc lại. Kênh trước, vì đổi kênh làm bo mạch bỏ dấu đã cài."""
        if self._read_cal()["map"] != cal["map"]:
            self._save_map(cal["map"], gen)
        for joint in range(self.n):
            if any(self.cal[k][joint] != cal[k][joint] for k in CAL_NAMES):
                self._save_cal(joint, gen, **{k: cal[k][joint] for k in CAL_NAMES if k != "map"})
        if self._read_cal() != cal:
            raise Refused("Bo mạch đọc lại cài đặt không khớp.")

    # ---------- nạp firmware ----------
    def do_flash(self, body, gen):
        if self.flash_cmd is None:
            raise Refused("Máy tính chưa có công cụ cài phần mềm. Xem HUONG_DAN.md.")
        if body.get("vplus_off") is not True:
            raise Refused("Tắt công tắc nguồn servo trước khi cài.")
        ports = self._find_ports()
        port = self.port if self.link and self.fw else ports[0]
        if port not in ports or len(ports) > 1 and not (self.link and self.fw):
            raise Refused("Có nhiều bo mạch đang cắm. Chỉ để lại bo mạch của tay máy.")  # tránh nạp nhầm bo mạch khác
        if self.link and self.fw:
            try:
                self.do_off({}, gen)
            except Refused as exc:  # nguồn servo đã tắt nên vẫn nạp được
                self.log.append(f"! {exc}")
        self.flash = {"running": True, "pct": 0, "line": "Đang chuẩn bị", "result": "", "board": ""}
        self._drop(self.link)
        threading.Thread(target=self._flash_job, args=(port,), daemon=True).start()

    def _flash_job(self, port):
        ok, why = False, "Thử lại; nếu vẫn lỗi, xem Nhật ký trong Nâng cao."
        try:
            process = subprocess.Popen(self.flash_cmd(port), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", errors="replace",
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
            for line in process.stdout:
                line = line.strip()
                if not line:
                    continue
                self.log.append("# " + line)
                if line.startswith("LỖI: "):
                    why = line[5:]
                elif re.search(r"could not open port|Access is denied|port is busy", line, re.I):
                    why = "Cổng đang bận. Đóng Serial Monitor hoặc chương trình khác rồi thử lại."
                elif re.search(r"Failed to connect|No serial data received", line):
                    why = "Giữ nút BOOT, bấm RESET, thả BOOT rồi nạp lại."
                board = re.match(r"(Bo \d+ MB), nạp bản", line)
                if board:
                    self.flash = {**self.flash, "board": board[1]}
                # Chỉ tính phần chương trình (từ 0x10000); các phần nhỏ trước đó cũng chạy tới 100%.
                percent = re.search(r"Writing at 0x0*[1-9a-f][0-9a-f]{4,}\.* \((\d+) ?%\)", line)
                self.flash = {**self.flash, "line": line, "pct": int(percent[1]) if percent else self.flash["pct"]}
            ok = process.wait() == 0
        except OSError as exc:
            self.log.append(f"! {exc}")
        with self.cmd_lock:
            self.off_failed = False
            self.error, self.fix = ("", "") if ok else ("Chưa cài được phần mềm. " + why, "flash")
            if ok:
                try:
                    self._connect(port)
                    self.error = ""  # bỏ báo "vừa khởi động lại", vì chính lần nạp gây ra
                except Refused as exc:
                    self.error, self.fix = str(exc), exc.fix
            self.flash = {**self.flash, "running": False, "pct": 100 if ok else self.flash["pct"],
                          "result": "ok" if ok else "fail"}

    # ---------- ảnh chụp trạng thái cho trang ----------
    def snapshot(self, with_log=False):
        main, arms = self.main, self.arms
        with main.lock:
            main.version += 1
            status = self.status
            if status and self is not main:  # băng tải và cảm biến nằm ở bo mạch chung
                status = {**status, "belt": main.status["belt"]} if main.status else None
            failed = next((arm for arm in arms if arm.off_failed), None)
            shown = self if self.error else main
            state = {
                "version": main.version, "connected": main.link is not None, "port": main.port, "fw": main.fw,
                "status": status, "cal": self.cal, "scale": main.scale, "error": shown.error, "fix": shown.fix,
                "step": main.step, "cut": self.cut, "parking": self.parking, "at_home": self._at_home(),
                "may_jump": self._may_jump(), "setup": dict(self.setup) if self.setup else None, "guide": self.guide,
                "sequences": self.sequences, "speed": self.speed, "pause": self.pause, "smooth": self.smooth,
                "changes": main.changes, "alone": main.alone, "flash": main.flash, "can_flash": main.flash_cmd is not None,
                "arm": self.number, "two": len(arms) == 2, "flash2": main.second.old_joints, "old_fw": bool(main.status) and "two" not in main.status, "failed": failed.number if failed else 0,
                "other_on": any(arm is not self and arm.status and arm.status["on"] for arm in arms),
                "other_busy": any(arm is not self and arm.status and arm.status["busy"] for arm in arms),
            }
            if failed:
                state["error"], state["fix"] = failed._off_text(), "off"
        if self is main:
            state["flow"] = main.flow.snapshot()
        if with_log:
            state["log"] = list(main.log)
        return state

    def close(self):
        self.closed.set()
        self.eye.stop()
        self.scanner.stop()
        self._drop(self.link)


class SecondArm(Hmi):
    """Tay 2: 4 khớp, mạch servo trên bus I2C riêng. Mọi lệnh đi qua bo mạch của tay 1 với tiền tố "A2:"."""
    number, names, tail = 2, JOINTS_2, "2"
    SHARED = ("start", "disconnect", "off", "flash", "belt", "scale_zero", "scale_cal")  # việc của cả bo mạch

    link = property(lambda self: self.main.link)
    old_joints = property(lambda self: bool(self.cal) and len(self.cal["map"]) != self.n)  # bo mạch còn phần mềm cho tay 4 khớp
    fw = property(lambda self: self.main.fw)
    flash = property(lambda self: self.main.flash)
    off_gen = property(lambda self: self.main.off_gen)
    log = property(lambda self: self.main.log)

    def __init__(self, main, folder):
        self.main, self.cmd_lock = main, main.cmd_lock
        self._init_arm(folder)

    def call(self, command, timeout=1.0, gen=None, is_off=False):
        if command.endswith(":ON"):
            self.rest_path.unlink(missing_ok=True)
        return self.main.call("A2:" + command, timeout, gen, is_off)

    def _ready(self):
        super()._ready()
        if len(self.arms) == 1 or self.status is None or self.cal is None:
            raise Refused(ERRORS["PCA2"])
        if self.old_joints:
            raise Refused("Bo mạch còn phần mềm cho tay 2 loại 4 khớp. Cài phần mềm 2.8 rồi mới dùng tay 2.", "flash")

    def do_find(self, body, gen):
        self.main.do_find(body, gen)

    def act(self, name, body):
        if name in self.SHARED:
            self.error = self.fix = ""
            return self.main.act(name, body)
        if name == "clear":
            self.main.act(name, body)
        return super().act(name, body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # giữ kết nối: mỗi hình một kết nối mới thì Windows hết chỗ (ERR_NO_BUFFER_SPACE) và trang mở ra trắng
    disable_nagle_algorithm = True  # giữ kết nối mà gộp gói thì trả lời có thể chậm

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # trình duyệt đóng trang khi kết nối còn giữ

    def _allowed(self):
        """Chỉ nhận yêu cầu từ chính trang này: trang web khác không được điều khiển tay máy."""
        port = self.server.server_address[1]
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or origin in [f"http://{h}" for h in hosts])

    def _file(self, path):
        """File của giao diện /pqc/. Danh sách lập một lần khi mở máy chủ nên không đi ra ngoài thư mục được."""
        file = self.server.files.get(path)
        return self._reply(200, file.read_bytes(), KINDS[file.suffix]) if file else self._reply(404, {"error": "not found"})

    def _reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._allowed():
            return self._reply(403, {"error": "forbidden"})
        hmi = self.server.hmi
        if self.path.startswith("/api/state"):  # tính từ lúc yêu cầu tới, trước mọi khóa
            hmi.seen()
        if self.path == "/pqc":
            self.send_response(302)
            self.send_header("Location", "/pqc/")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if self.path.startswith("/pqc/") or self.path == "/nhip.js":
            return self._file(self.path.split("?")[0])
        if self.path == "/api/arm2_export":
            try:
                return self._reply(200, hmi.arm2_export())
            except Refused as exc:
                return self._reply(409, {"error": str(exc)})
        if self.path == "/api/results":
            return self._reply(200, hmi.flow.history())
        if self.path in ("/", "/?arm=1", "/?arm=2"):
            return self._reply(200, (HERE / "index.html").read_bytes(), "text/html")
        match = re.fullmatch(r"/api/state(\?arm=[12])?(?:[?&](log|scale)=1)?", self.path)
        if match:
            if match[2]:  # Nâng cao và màn Cân
                hmi.watch_scale()
            arm = hmi.second if match[1] == "?arm=2" else hmi
            return self._reply(200, arm.snapshot(match[2] == "log") | self.server.scan.snapshot())
        if self.path.startswith("/api/frame.jpg"):
            frame = self.server.scan.picture()
            return self._reply(200 if frame else 204, frame, "image/jpeg")
        if self.path.startswith("/api/yolo.jpg"):  # trang đang xem hình thì camera YOLO chạy; ?xem chỉ xem ké, không mở camera
            if not hmi.eye.error and not self.path.startswith("/api/yolo.jpg?xem"):
                hmi.eye.start()
            hmi.eye.latest()
            frame = hmi.eye.jpeg  # đọc một lần: camera có thể ra hình đầu tiên giữa hai lần đọc
            return self._reply(200 if frame else 204, frame, "image/jpeg")
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 <= size <= (200_000 if self.path == "/api/arm2_import" else 10_000):  # 30 bài, mỗi bài 30 bước
                raise ValueError
        except ValueError:
            self.close_connection = True  # chưa đọc nội dung nên không dùng tiếp kết nối này được
            return self._reply(400, {"error": "bad request"})
        raw = self.rfile.read(size)  # đọc hết trước khi từ chối, nếu không Windows ngắt kết nối đột ngột
        # Content-Type JSON buộc trình duyệt hỏi trước (CORS) nếu yêu cầu đến từ trang khác.
        if not self._allowed() or self.headers.get("Content-Type") != "application/json":
            return self._reply(403, {"error": "forbidden"})
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._reply(400, {"error": "bad request"})
        if not self.path.startswith("/api/"):
            return self._reply(404, {"error": "not found"})
        name, scanner = self.path[5:], self.server.scan
        arm = self.server.hmi.second if body.get("arm") == 2 else self.server.hmi
        if name == "eye_retry":
            self.server.hmi.eye.start()
            ok = True
        elif name in scan.ACTIONS and self.server.hmi.flow.running and name != "order_login":
            ok = False  # luồng tự động đang giữ camera QR
        else:
            ok = scanner.act(name, body) if name in scan.ACTIONS else arm.act(name, body)
        self._reply(200, {"ok": ok, "state": arm.snapshot() | scanner.snapshot()})


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # trên Windows, bật cờ này cho phép hai HMI cùng giữ một cổng


def make_server(hmi, port=8020, scanner=None, lease=None):
    """lease: số giây không có trang nào mở thì tự dừng. None là không kiểm tra."""
    server = Server(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.hmi = hmi
    server.scan = scanner or hmi.scanner
    server.files = {"/pqc/" + f.relative_to(UI).as_posix(): f for f in UI.rglob("*") if f.is_file() and f.suffix in KINDS}
    server.files |= {"/pqc/": UI / "index.html", "/nhip.js": HERE / "nhip.js"}
    if lease:
        hmi.watch_pages(lease)
    return server


def serve(hmi, port=8020):
    import webbrowser
    try:
        server = make_server(hmi, port, lease=LEASE_S)
    except OSError:
        hmi.close()
        print(f"HMI 2.0 đang chạy rồi: http://127.0.0.1:{port}")
        return
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"HMI 2.0: {url}  (Ctrl+C để thoát)")
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.scan.stop()
        hmi.close()


def prebuilt_upload(port):
    return [sys.executable, "-u", str(HERE / "nap_san.py"), port]


def pio_upload(port):
    return [str(PIO), "run", "-d", str(HERE / "firmware"), "-t", "upload", "--upload-port", port]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    # --cho-phep-that chỉ cho phép mở khóa; người dùng còn phải xác nhận trên trang sau mỗi lần kết nối.
    # Có bản dựng sẵn (gói cho máy khác) thì nạp đúng bản đó, không build lại.
    flash_cmd = prebuilt_upload if (HERE / "firmware" / "nap_san").exists() else pio_upload if PIO.exists() else None
    serve(Hmi(HERE, flash_cmd=flash_cmd, allow_real="--cho-phep-that" in sys.argv[1:]))
