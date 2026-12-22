"""HMI 2.0: máy chủ web nhỏ (thư viện chuẩn + pyserial) cho tay máy kẹp trắng.

Giao thức: mỗi lệnh là một dòng "@<id> LỆNH", board trả đúng một dòng
"@<id> OK", "@<id> ERR:<MÃ>[:chi tiết]" hoặc "@<id> STATUS:/CAL:/HELLO:...".
"""
import json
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

from serial_link import SerialLink, list_serial_ports, open_serial

HERE = Path(__file__).resolve().parent
JOINTS = ["J0 Đế", "J1 Vai", "J2 Khuỷu", "J3 Cổ tay", "J4 Xoay", "J5 Kẹp"]
PIO = Path.home() / ".platformio" / "penv" / "Scripts" / "pio.exe"
MAX_POSES = 30
POLL_S = 0.25

LOST = "Mất kết nối với board. Kiểm tra cáp USB rồi bấm Kết nối. Nếu servo còn giữ, ngắt công tắc V+."
OFF_FAILED = "Board KHÔNG xác nhận đã cắt xung. Ngắt công tắc V+ ngay."
WRONG_FW = "Board chưa chạy firmware HMI 2.0. Mở mục Nạp firmware."
ERRORS = {
    "OFF": "Servo đang tắt. Bấm BẬT SERVO trước.",
    "BUSY": "Tay máy đang di chuyển. Chờ xong hoặc bấm Dừng tay rồi thử lại.",
    "LIMIT": "Góc nằm ngoài giới hạn của khớp. Kiểm tra mục Cài đặt khớp.",
    "NOT_ON": "Khớp này chưa bật. Kéo thanh trượt hoặc bấm Thử và xác nhận trước.",
    "NOT_ALL": "Chưa bật đủ 6 khớp. Bật từng khớp bằng thanh trượt hoặc nút Thử.",
    "DUP": "Hai khớp trùng kênh. Chọn kênh còn trống.",
    "BADNUM": "Board từ chối vì số không hợp lệ. Kiểm tra giá trị rồi thử lại.",
    "BADCMD": "Board không hiểu lệnh. Nạp lại firmware HMI 2.0.",
    "SAVE": "Board không lưu được cài đặt. Thử lại; nếu vẫn lỗi, khởi động lại board.",
    "PCA": "Không thấy mạch PCA9685. Kiểm tra dây SDA 10, SCL 11 và nguồn mạch.",
    "BELT_RUN": "Dừng băng tải trước khi đổi chiều.",
}
EVENTS = {
    "PCA": "Mất liên lạc với mạch PCA9685 khi đang chạy. Ngắt công tắc V+, rồi kiểm tra dây SDA 10, SCL 11.",
    "BOOT": "Board vừa khởi động lại nên servo đã tắt. Kiểm tra nguồn và cáp USB trước khi bật lại.",
    "SILENT": "Board không nhận được tín hiệu từ máy tính nên đã dừng giữa chừng. Kiểm tra cáp USB.",
    "STALL": "Băng tải bị kẹt nên đã dừng. Gỡ vật kẹt rồi chạy lại.",
}


class Refused(Exception):
    """Lỗi hiện thẳng cho người dùng, kèm việc cần làm tiếp."""


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise Refused(f"{name} phải là số nguyên từ {low} đến {high}.")
    return value


class Hmi:
    def __init__(self, poses_path, opener=open_serial, list_ports=list_serial_ports, flash_cmd=None):
        self.poses_path = Path(poses_path)
        self.opener, self.list_ports, self.flash_cmd = opener, list_ports, flash_cmd
        self.lock = threading.Lock()       # trạng thái
        self.send_lock = threading.Lock()  # thứ tự gửi, để OFF luôn thắng lệnh đang chờ
        self.cmd_lock = threading.Lock()   # mỗi lúc một lệnh thường; OFF và STOP không chờ
        self.off_gen = 0
        self.seq = 0
        self.version = 0
        self.waiters = {}
        self.link = None
        self.port = ""
        self.fw = ""
        self.status = None
        self.cal = None
        self.error = ""
        self.off_failed = False
        self.flash = {"running": False, "pct": 0, "line": "", "result": ""}
        self.log = deque(maxlen=200)
        self.poses, self.poses_broken = self._load_poses()
        self.closed = threading.Event()
        threading.Thread(target=self._poll_loop, daemon=True).start()

    # ---------- board ----------
    def _on_line(self, line):
        match = re.fullmatch(r"@(\d+) (.*)", line)
        body = match[2] if match else line
        if body.startswith("STATUS:"):
            try:
                status = json.loads(body[7:])
            except ValueError:
                return
            with self.lock:
                self.status = status
        else:
            self.log.append("< " + line)
            if body.startswith("EVT:") and body[4:] in EVENTS:
                self.error = EVENTS[body[4:]]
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
                raise Refused("Đã cắt xung nên lệnh đang chờ bị hủy. Bật servo lại nếu cần.")
            link = self.link
            if link is None:
                raise Refused("Chưa kết nối. Chọn cổng rồi bấm Kết nối.")
            with self.lock:
                self.seq += 1
                number = self.seq
                self.waiters[number] = waiter
            if command != "STATUS":
                self.log.append(f"> @{number} {command}")
            sent = link.send(f"@{number} {command}")
        try:
            if not sent:
                raise Refused(LOST)
            reply = waiter.get(timeout=timeout)
        except queue.Empty:
            raise Refused("Board không trả lời. Kiểm tra cáp USB rồi thử lại.") from None
        finally:
            with self.lock:
                self.waiters.pop(number, None)
        if reply.startswith("ERR:"):
            code = reply.split(":")[1]
            raise Refused(ERRORS.get(code, f"Board báo lỗi {code}. Xem Nhật ký."))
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
                    self.call("STATUS", 0.5)
                    misses = 0
                except Refused:
                    misses += 1
            if not link.is_open or misses >= 3:
                self._drop(link)
                self.error = LOST
                misses = 0

    def _drop(self, link):
        with self.send_lock:
            if self.link is not link:
                return
            self.link, self.fw, self.status, self.cal = None, "", None, None
        if link:
            link.close()

    def _connect(self, port):
        try:
            link = SerialLink(port, self._on_line, self.opener)
        except Exception as exc:
            self.log.append(f"! {exc}")
            raise Refused(f"Không mở được {port}. Đóng chương trình khác đang dùng cổng này "
                          "(Serial Monitor, HMI cũ) rồi thử lại.") from None
        self.link, self.port = link, port
        for _ in range(3):  # board có thể đang khởi động
            try:
                reply = self.call("HELLO", 0.7)
            except Refused:
                continue
            if reply.startswith("HELLO:HMI2:"):
                self._read_cal()
                self.call("STATUS")
                self.fw = reply[11:]
                if not self.status["on"]:
                    self.off_failed = False
            break
        if not self.fw:
            raise Refused(WRONG_FW)

    def _read_cal(self):
        self.cal = json.loads(self.call("GETCAL")[4:])
        return self.cal

    # ---------- hành động từ trang web ----------
    def act(self, name, body):
        """Chạy một hành động. Trả về True nếu thành công; nếu không, self.error có lý do."""
        gen = self.off_gen
        try:
            action = getattr(self, "do_" + name, None)
            if action is None:
                raise Refused("Hành động không hợp lệ. Tải lại trang.")
            if self.flash["running"]:
                raise Refused("Đang nạp firmware, chưa kết nối. Giữ V+ tắt và chờ nạp xong.")
            if name in ("off", "stop"):
                action(body, gen)
            else:
                with self.cmd_lock:
                    action(body, gen)
            if self.link and self.fw and not self.flash["running"]:
                self.call("STATUS")
        except Refused as exc:
            self.error = str(exc)
            return False
        self.error = OFF_FAILED if self.off_failed else ""
        return True

    def _ready(self):
        if self.link is None:
            raise Refused("Chưa kết nối. Chọn cổng rồi bấm Kết nối.")
        if not self.fw:
            raise Refused(WRONG_FW)

    def _joint(self, body):
        self._ready()
        return integer(body.get("joint"), 0, 5, "Khớp")

    def do_connect(self, body, gen):
        port = body.get("port")
        if port not in [p["device"] for p in self.list_ports()]:
            raise Refused("Không còn thấy cổng này. Cắm cáp rồi bấm Quét.")
        if self.link:
            raise Refused("Đang kết nối rồi. Bấm Ngắt trước.")
        self._connect(port)

    def do_disconnect(self, body, gen):
        # Cắt lỗi thì lần bấm đầu báo lỗi, lần sau vẫn nhả cổng để không bị kẹt.
        if self.link and self.fw and not self.off_failed:
            self.do_off(body, gen)
        self._drop(self.link)

    def do_off(self, body, gen):
        try:
            self.call("OFF", 1.5, is_off=True)
        except Refused:
            if self.link is None:
                raise
            self.off_failed = True
            raise Refused(OFF_FAILED) from None
        self.off_failed = False

    def do_stop(self, body, gen):
        self._ready()
        self.call("STOP")

    def do_enable(self, body, gen):
        self._ready()
        self.call("ENABLE", gen=gen)

    def do_servo(self, body, gen):
        joint = self._joint(body)
        angle = integer(body.get("angle"), self.cal["min"][joint], self.cal["max"][joint], f"Góc {JOINTS[joint]}")
        self.call(f"SERVO:{joint}:{angle}" + (":ON" if body.get("confirm") is True else ""), gen=gen)

    def do_test(self, body, gen):
        self.call(f"TEST:{self._joint(body)}" + (":ON" if body.get("confirm") is True else ""), gen=gen)

    def do_home(self, body, gen):
        self._ready()
        self.call("HOME", gen=gen)

    def do_gripper(self, body, gen):
        self._ready()
        self.call(f"SERVO:5:{self.cal['min' if body.get('open') is True else 'max'][5]}", gen=gen)

    def do_map(self, body, gen):
        joint = self._joint(body)
        channel = integer(body.get("channel"), 0, 15, "Kênh")
        channels = list(self.cal["map"])
        channels[joint] = channel
        for other in range(6):
            if other != joint and channels[other] == channel:
                raise Refused(f"CH{channel} đang dùng cho {JOINTS[other]}. "
                              f"Chuyển {JOINTS[other]} sang kênh trống trước.")
        self.call("SETMAP:" + ",".join(map(str, channels)), 2.0, gen)
        if self._read_cal()["map"] != channels:
            raise Refused("Board đọc lại kênh không khớp. Giữ servo tắt và thử lưu lại.")

    def do_cal(self, body, gen):
        joint = self._joint(body)
        low = integer(body.get("min"), 0, 180, "Góc nhỏ nhất")
        high = integer(body.get("max"), 0, 180, "Góc lớn nhất")
        if low >= high:
            raise Refused("Góc nhỏ nhất phải nhỏ hơn góc lớn nhất.")
        values = [low, high, integer(body.get("home"), low, high, "Home"),
                  integer(body.get("pmin"), 500, 2500, "Xung nhỏ nhất"),
                  integer(body.get("pmax"), 500, 2500, "Xung lớn nhất"), int(body.get("inv") is True)]
        if values[3] >= values[4]:
            raise Refused("Xung nhỏ nhất phải nhỏ hơn xung lớn nhất.")
        self.call(f"SETCAL:{joint}:" + ":".join(map(str, values)), 2.0, gen)
        cal = self._read_cal()
        if [cal[k][joint] for k in ("min", "max", "home", "pmin", "pmax", "inv")] != values:
            raise Refused("Board đọc lại cài đặt không khớp. Giữ servo tắt và thử lưu lại.")

    def do_belt(self, body, gen):
        self._ready()
        op = body.get("op")
        if op == "speed":
            self.call(f"BELT:SPEED:{integer(body.get('value'), 0, 100, 'Tốc độ băng tải')}", gen=gen)
        elif op in ("START", "STOP", "DIR:FWD", "DIR:REV"):
            self.call(f"BELT:{op}", gen=None if op == "STOP" else gen)
        else:
            raise Refused("Lệnh băng tải không hợp lệ. Tải lại trang.")

    # ---------- tư thế ----------
    def _load_poses(self):
        """poses.json: [{"name": str, "angles": [6 góc]}]. File hỏng thì giữ nguyên, không ghi đè."""
        if not self.poses_path.exists():
            return [], False
        try:
            poses = json.loads(self.poses_path.read_text(encoding="utf-8"))
            for pose in poses:
                if not isinstance(pose["name"], str) or len(pose["angles"]) != 6:
                    raise ValueError
                for angle in pose["angles"]:
                    integer(angle, 0, 180, "Góc")
            return poses, False
        except (OSError, ValueError, TypeError, KeyError, Refused):
            self.error = "File poses.json bị hỏng. Sửa hoặc đổi tên file rồi chạy lại HMI."
            return [], True

    def _store_poses(self, poses):
        if self.poses_broken:
            raise Refused("File poses.json bị hỏng. Sửa hoặc đổi tên file rồi chạy lại HMI.")
        temp = self.poses_path.with_name(self.poses_path.name + ".tmp")
        temp.write_text(json.dumps(poses, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, self.poses_path)
        self.poses = poses

    def do_pose_save(self, body, gen):
        self._ready()
        name = body.get("name")
        name = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(name) <= 30:
            raise Refused("Nhập tên tư thế, tối đa 30 ký tự.")
        self.call("STATUS")
        status = self.status
        if 0 in status["j"]:
            raise Refused(ERRORS["NOT_ALL"])
        if 2 in status["j"]:
            raise Refused(ERRORS["BUSY"])
        pose = {"name": name, "angles": status["a"]}
        names = [p["name"] for p in self.poses]
        if name in names:
            poses = [pose if p["name"] == name else p for p in self.poses]
        elif len(names) >= MAX_POSES:
            raise Refused(f"Đã đủ {MAX_POSES} tư thế. Xóa bớt rồi lưu lại.")
        else:
            poses = self.poses + [pose]
        self._store_poses(poses)

    def do_pose_delete(self, body, gen):
        self._store_poses([p for p in self.poses if p["name"] != body.get("name")])

    def do_pose_run(self, body, gen):
        """Chạy một tư thế theo tên, hoặc tất cả theo thứ tự nếu không có tên."""
        self._ready()
        poses = [p for p in self.poses if body.get("name") in (None, p["name"])]
        if not poses:
            raise Refused("Chưa có tư thế để chạy. Lưu một tư thế trước.")
        for pose in poses:
            for joint, angle in enumerate(pose["angles"]):
                if not self.cal["min"][joint] <= angle <= self.cal["max"][joint]:
                    raise Refused(f"Tư thế \"{pose['name']}\" vượt giới hạn {JOINTS[joint]}. Lưu lại tư thế này.")
        self.call("RUN:" + "|".join(",".join(map(str, p["angles"])) for p in poses), gen=gen)

    # ---------- nạp firmware ----------
    def do_flash(self, body, gen):
        if self.flash_cmd is None:
            raise Refused("Chưa cài PlatformIO nên không nạp được. Xem HUONG_DAN.md.")
        if body.get("vplus_off") is not True:
            raise Refused("Tắt công tắc V+ và đánh dấu xác nhận trước khi nạp.")
        port = self.port if self.link else body.get("port")
        if port not in [p["device"] for p in self.list_ports()]:
            raise Refused("Chọn cổng của board trước khi nạp.")
        if self.link and self.fw:
            try:
                self.do_off({}, gen)
            except Refused as exc:  # V+ đã tắt nên vẫn nạp được
                self.log.append(f"! {exc}")
        self.flash = {"running": True, "pct": 0, "line": "Đang chuẩn bị", "result": ""}
        self._drop(self.link)
        threading.Thread(target=self._flash_job, args=(port,), daemon=True).start()

    def _flash_job(self, port):
        ok, why = False, "Xem Nhật ký rồi thử lại."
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
                # Chỉ tính phần chương trình (từ 0x10000); các phần nhỏ trước đó cũng chạy tới 100%.
                percent = re.search(r"Writing at 0x0*[1-9a-f][0-9a-f]{4,}\.* \((\d+) ?%\)", line)
                self.flash = {**self.flash, "line": line, "pct": int(percent[1]) if percent else self.flash["pct"]}
            ok = process.wait() == 0
        except OSError as exc:
            self.log.append(f"! {exc}")
        with self.cmd_lock:
            self.off_failed = False
            self.error = "" if ok else "Nạp firmware thất bại. Giữ V+ tắt. " + why
            if ok:
                try:
                    self._connect(port)
                    self.error = ""  # bỏ báo "vừa khởi động lại", vì chính lần nạp gây ra
                except Refused as exc:
                    self.error = str(exc)
            self.flash = {**self.flash, "running": False, "pct": 100 if ok else self.flash["pct"],
                          "result": "ok" if ok else "fail"}

    # ---------- ảnh chụp trạng thái cho trang ----------
    def snapshot(self, with_log=False):
        with self.lock:
            self.version += 1
            state = {
                "version": self.version, "connected": self.link is not None, "port": self.port, "fw": self.fw,
                "status": self.status, "cal": self.cal, "poses": self.poses, "error": self.error,
                "flash": self.flash, "can_flash": self.flash_cmd is not None,
            }
        if with_log:
            state["log"] = list(self.log)
        return state

    def close(self):
        self.closed.set()
        self._drop(self.link)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _allowed(self):
        """Chỉ nhận yêu cầu từ chính trang này: trang web khác không được điều khiển tay máy."""
        port = self.server.server_address[1]
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or origin in [f"http://{h}" for h in hosts])

    def _reply(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._allowed():
            return self._reply(403, {"error": "forbidden"})
        hmi = self.server.hmi
        if self.path == "/":
            return self._reply(200, (HERE / "index.html").read_bytes(), "text/html")
        if self.path in ("/api/state", "/api/state?log=1"):
            return self._reply(200, hmi.snapshot(self.path.endswith("log=1")))
        if self.path == "/api/ports":
            return self._reply(200, hmi.list_ports())
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 <= size <= 10_000:
                raise ValueError
        except ValueError:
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
        ok = self.server.hmi.act(self.path[5:], body)
        self._reply(200, {"ok": ok, "state": self.server.hmi.snapshot()})


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # trên Windows, bật cờ này cho phép hai HMI cùng giữ một cổng


def make_server(hmi, port=8020):
    server = Server(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.hmi = hmi
    return server


def serve(hmi, port=8020):
    import webbrowser
    try:
        server = make_server(hmi, port)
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
        hmi.close()


def pio_upload(port):
    return [str(PIO), "run", "-d", str(HERE / "firmware"), "-t", "upload", "--upload-port", port]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    serve(Hmi(HERE / "poses.json", flash_cmd=pio_upload if PIO.exists() else None))
