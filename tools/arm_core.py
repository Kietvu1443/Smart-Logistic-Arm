"""Logic cho Robot Arm Control GUI (không phụ thuộc Tkinter để test được).

Giao thức firmware firmware/arm_control (115200, mỗi dòng 1 thông điệp, chi tiết trong README của firmware):
  BOOT ... / PCA cfg=OK|FAIL ...      lúc khởi động
  ST state=.. reason=.. sel=.. active=.. out=OFF|ON|UNCONFIRMED hb_age=.. fault=..   định kỳ 1 s + sau mỗi đổi trạng thái
  J <j> ch=.. lim=0|1 min_us=.. max_us=.. min_deg=.. max_deg=.. init=0|1 us=..|- deg=..|-
  OK <CMD> ... / ERR <CMD|?> <CODE> ...
  EVT SAFE state=.. reason=.. out=OFF / EVT FAULT op=.. out=OFF|UNCONFIRMED
Góc trong GUI là góc LỆNH (firmware tính từ xung đã gửi). Servo không có phản hồi: vị trí thực KHÔNG đo được.
"""
import json
import queue
import threading
import time
from dataclasses import dataclass, field

from tools.scale_core import BAUD, list_ports  # noqa: F401 - dùng lại từ Scale Monitor
from tools.scale_core import SerialLink as _ScaleLink

NJ = 6
CHANNELS = (0, 1, 8, 3, 4, 5)
JOINT_NAMES = ("Base", "Vai", "Khuỷu", "Cổ tay", "Xoay cổ tay", "Kẹp")
STEPS = (-5, -2, -1, 1, 2, 5)
US_MIN, US_MAX = 1000, 2000      # ánh xạ tham chiếu 0-180° (firmware gốc); cũng là giới hạn LIM (KHÔNG phải vùng an toàn)
# Giá trị tham chiếu từ firmware gốc tay kẹp trắng: CHƯA kiểm chứng trên cơ khí này, không bao giờ tự áp dụng.
REF_HOME_DEG = (95, 90, 180, 54, 82, 50)
REF_HOME_US = (1527, 1500, 2000, 1300, 1455, 1277)
DEG_MIN, DEG_MAX = 0, 180
HB_PERIOD_MS = 200               # firmware watchdog 1000 ms
LINK_STALE_S = 2.5               # không nhận ST quá lâu -> báo mất liên lạc
PLAYBACK_ENABLED = False         # Phase 3


def deg_from_us(us):
    return (us - US_MIN) * 180.0 / (US_MAX - US_MIN)


@dataclass
class Msg:
    kind: str          # boot | pca | st | j | ok | err | evt | help | sim | text | error (mất cổng)
    text: str = ""
    cmd: str = ""      # ok/err: lệnh; evt: SAFE | FAULT
    code: str = ""     # err: mã lỗi
    joint: int = None  # j
    kv: dict = field(default_factory=dict)


def parse_line(line):
    line = line.strip()
    toks = line.split()
    if not toks:
        return Msg("text", text=line)
    kv = {k: v for k, sep, v in (t.partition("=") for t in toks[1:]) if sep}
    head = toks[0]
    if head == "ST":
        return Msg("st", text=line, kv=kv)
    if head == "J" and len(toks) > 1 and toks[1].isdigit():
        return Msg("j", text=line, joint=int(toks[1]), kv=kv)
    if head == "OK" and len(toks) > 1:
        return Msg("ok", text=line, cmd=toks[1], kv=kv)
    if head == "ERR" and len(toks) > 2:
        return Msg("err", text=line, cmd=toks[1], code=toks[2], kv=kv)
    if head == "EVT" and len(toks) > 1:
        return Msg("evt", text=line, cmd=toks[1], kv=kv)
    if head == "POS" and "j" in kv:
        return Msg("pos", text=line, joint=int(kv["j"]), kv=kv)
    kind = {"BOOT": "boot", "PCA": "pca", "HELP": "help", "SIM": "sim"}.get(head, "text")
    return Msg(kind, text=line, kv=kv)


# ---- lệnh (kiểm tra trước khi gửi; firmware vẫn kiểm tra lại) ----
def _int(text, what):
    try:
        return int(str(text).strip())
    except ValueError:
        raise ValueError("%s phải là số nguyên" % what) from None


def _joint(j):
    if not isinstance(j, int) or not 0 <= j < NJ:
        raise ValueError("Khớp không hợp lệ")
    return j


def cmd_sel(j):
    return "SEL %d" % _joint(j)


def cmd_lim(j, min_us, max_us, min_deg, max_deg):
    _joint(j)
    a, b = _int(min_us, "min µs"), _int(max_us, "max µs")
    c, d = _int(min_deg, "min °"), _int(max_deg, "max °")
    if not (US_MIN <= a < b <= US_MAX):
        raise ValueError("Cần %d ≤ min µs < max µs ≤ %d" % (US_MIN, US_MAX))
    if not (DEG_MIN <= c < d <= DEG_MAX):
        raise ValueError("Cần %d ≤ min ° < max ° ≤ %d" % (DEG_MIN, DEG_MAX))
    if deg_from_us(a) > d or deg_from_us(b) < c:
        raise ValueError("Khoảng µs và khoảng ° không giao nhau")
    return "LIM %d %d %d %d %d" % (j, a, b, c, d)


def cmd_init(j, us_text, joint=None):
    """joint = dict khớp từ ArmModel để kiểm tra giới hạn đã xác nhận (nếu có)."""
    _joint(j)
    us = _int(us_text, "Xung ban đầu (µs)")
    if joint is not None:
        if not joint["lim"]:
            raise ValueError("Giới hạn khớp chưa được xác nhận")
        deg = deg_from_us(us)
        if not (joint["min_us"] <= us <= joint["max_us"] and joint["min_deg"] <= deg <= joint["max_deg"]):
            raise ValueError("%d µs (%.1f°) nằm ngoài giới hạn %d-%d µs, %d-%d°" % (
                us, deg, joint["min_us"], joint["max_us"], joint["min_deg"], joint["max_deg"]))
    return "INIT %d %d CONFIRM" % (j, us)


SPD_MIN, SPD_MAX, SPD_DEFAULT = 5, 30, 5   # độ/giây, giống firmware


def cmd_spd(v):
    v = int(round(float(v)))
    if not SPD_MIN <= v <= SPD_MAX:
        raise ValueError("Tốc độ %d-%d °/s" % (SPD_MIN, SPD_MAX))
    return "SPD %d" % v


def cmd_step(j, d):
    _joint(j)
    if d not in STEPS:
        raise ValueError("Bước chỉ được ±1, ±2, ±5 độ")
    return "STEP %d %d" % (j, d)


# ---- mô hình trạng thái phía GUI (chỉ phản chiếu firmware) ----
def _new_joint(j):
    return {"ch": CHANNELS[j], "lim": False, "min_us": None, "max_us": None, "min_deg": None, "max_deg": None,
            "init": False, "us": None, "deg": None, "tgt": None}


class ArmModel:
    def __init__(self):
        self.reset()

    def reset(self):
        self.state = None          # None = chưa nhận ST
        self.reason = self.out = self.fault = ""
        self.sel = self.active = -1
        self.hb_age = None
        self.last_rx = None
        self.last_err = None
        self.boots = 0
        self.spd = None
        self.joints = [_new_joint(j) for j in range(NJ)]

    def _invalidate(self):
        self.active = -1
        for J in self.joints:
            J["init"], J["us"], J["deg"], J["tgt"] = False, None, None, None

    def apply(self, m, t=None):
        if m.kind == "error":
            return
        self.last_rx = time.time() if t is None else t
        kv = m.kv
        if m.kind == "boot":     # board vừa reset: firmware mất hết giới hạn / khởi tạo
            self.reset()
            self.boots += 1
            self.last_rx = time.time() if t is None else t
        elif m.kind == "st":
            self.state, self.reason, self.out = kv.get("state"), kv.get("reason", ""), kv.get("out", "")
            self.fault = kv.get("fault", "")
            self.sel, self.active = int(kv.get("sel", -1)), int(kv.get("active", -1))
            self.hb_age = int(kv.get("hb_age", -1))
            if "spd" in kv:
                self.spd = int(kv["spd"])
            if self.active < 0:
                for J in self.joints:
                    J["init"], J["us"], J["deg"], J["tgt"] = False, None, None, None
        elif m.kind == "j" and 0 <= m.joint < NJ:
            J = self.joints[m.joint]
            J["lim"] = kv.get("lim") == "1"
            for k in ("min_us", "max_us", "min_deg", "max_deg"):
                J[k] = int(kv[k]) if k in kv else None
            J["init"] = kv.get("init") == "1"
            J["us"] = int(kv["us"]) if J["init"] else None
            J["deg"] = float(kv["deg"]) if J["init"] else None
            J["tgt"] = float(kv["tgt"]) if J["init"] and "tgt" in kv else J["deg"]
        elif m.kind == "ok" and m.cmd == "INIT":      # INIT = nhảy tới xung, không nội suy
            j = int(kv["j"])
            J = self.joints[j]
            J["init"], J["us"], J["deg"], J["tgt"] = True, int(kv["us"]), float(kv["deg"]), float(kv["deg"])
            self.active = j
        elif m.kind == "ok" and m.cmd == "STEP":      # STEP chỉ đổi đích; POS báo góc lệnh đang xuất
            self.joints[int(kv["j"])]["tgt"] = float(kv["deg"])
        elif m.kind == "ok" and m.cmd == "SPD":
            self.spd = int(kv["dps"])
        elif m.kind == "pos" and 0 <= m.joint < NJ:
            J = self.joints[m.joint]
            J["us"], J["deg"], J["tgt"] = int(kv["us"]), float(kv["deg"]), float(kv["tgt"])
        elif m.kind == "ok" and m.cmd == "REL" and "j" in kv:
            J = self.joints[int(kv["j"])]
            J["init"], J["us"], J["deg"], J["tgt"] = False, None, None, None
            self.active = -1
        elif m.kind == "ok" and m.cmd == "SEL":
            self.sel = int(kv["j"])
        elif m.kind == "evt":
            self._invalidate()
        elif m.kind == "err":
            self.last_err = m

    def link_stale(self, now=None):
        now = time.time() if now is None else now
        return self.last_rx is None or now - self.last_rx > LINK_STALE_S


def gates(model, connected):
    """Nút nào được bật. Chỉ để tránh bấm nhầm; firmware mới là nơi chặn thật."""
    s = model.state if connected else None
    sel = model.sel
    J = model.joints[sel] if 0 <= sel < NJ else None
    safe = s in ("DISARMED", "STOPPED")
    return {
        "stop": connected,
        "disarm": connected,
        "arm": safe,
        "clear": s == "FAULT",
        "sel": connected and s is not None and s != "FAULT" and model.active < 0,
        "lim": safe and J is not None,
        "init": s == "ARMED" and J is not None and J["lim"] and model.active < 0,
        "step": s == "ARMED" and J is not None and J["init"],
        "rel": connected and model.active >= 0,
        "record": False,     # Phase 3
        "playback": PLAYBACK_ENABLED and False,
    }


# ---- pose (chuẩn bị cho Phase 3; phát lại CHƯA bật) ----
@dataclass
class Pose:
    name: str
    joints: dict          # {khớp: góc LỆNH (°)} - chỉ các khớp đã khởi tạo lúc ghi
    note: str = "commanded"


def capture_pose(model, name):
    j = {i: J["deg"] for i, J in enumerate(model.joints) if J["init"]}
    if not j:
        raise ValueError("Chưa có khớp nào được khởi tạo")
    return Pose(name, j)


class PoseLibrary:
    def __init__(self):
        self.poses = []

    def add(self, pose):
        self.poses.append(pose)

    def save(self, path):
        data = [{"name": p.name, "joints": {str(k): v for k, v in p.joints.items()}, "note": p.note}
                for p in self.poses]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "poses": data}, f, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        lib = cls()
        for p in data["poses"]:
            lib.add(Pose(p["name"], {int(k): float(v) for k, v in p["joints"].items()}, p.get("note", "commanded")))
        return lib


def start_playback(*_a, **_k):
    raise RuntimeError("Phát lại pick-and-place chưa được bật (Phase 3)")


class SerialLink(_ScaleLink):
    """SerialLink của Scale Monitor (mở độc quyền, DTR/RTS hạ = không reset board) nhưng dùng parser của arm."""

    def _reader(self):
        buf = b""
        while not self._stop.is_set():
            try:
                chunk = self.ser.read(self.ser.in_waiting or 1)
            except Exception as e:  # noqa: BLE001 - rút cáp: báo lên UI rồi dừng
                self.q.put((time.time(), Msg("error", text=str(e))))
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self.q.put((time.time(), parse_line(text)))


# ---- link mô phỏng (không cần phần cứng) ----
class SimLink:
    """Cùng giao diện SerialLink nhưng nối vào tools/arm_sim.MockFirmware, đồng hồ chạy theo thời gian thực.

    fw = board mô phỏng đã có (nối lại như cắm lại cáp: board vẫn chạy trong lúc ngắt, không reset).
    inject('#i2c fail' | '#i2c ok' | '#i2c failnext 1' | '#pca reset' | '#reset') để thử lỗi.
    """
    PORT = "MOCK"

    def __init__(self, fw=None):
        self.q = queue.Queue()
        self.fw = fw
        self._open = False
        self._cmds = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self.sent = []     # mọi lệnh đã gửi (để test)

    def is_open(self):
        return self._open

    def open(self, port=PORT, baud=BAUD):
        from tools.arm_sim import MockFirmware
        if self.fw is None:
            self.fw = MockFirmware()
            self._push(self.fw.boot_lines)
        else:   # board vẫn chạy khi không có host: cho đồng hồ đuổi kịp thời gian đã ngắt (watchdog xảy ra ở đây)
            gap = int((time.monotonic() - getattr(self.fw, "detached_at", time.monotonic())) * 1000)
            if gap > 0:
                self.fw.feed("#t %d" % gap)   # những gì board in lúc không có host thì host không nhận được
        self._open = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _push(self, lines):
        for ln in lines:
            self.q.put((time.time(), parse_line(ln)))

    def _run(self):
        last = time.monotonic()
        while not self._stop.is_set():
            time.sleep(0.01)
            while True:
                try:
                    line = self._cmds.get_nowait()
                except queue.Empty:
                    break
                self._push(self.fw.feed(line))
            now = time.monotonic()
            ms = int((now - last) * 1000)
            if ms > 0:
                last += ms / 1000
                self._push(self.fw.feed("#t %d" % ms))

    def send(self, cmd):
        self.sent.append(cmd)
        self._cmds.put(cmd)

    def inject(self, line):
        self._cmds.put(line)

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self.fw is not None:
            while not self._cmds.empty():   # như serial: lệnh đã gửi (vd DISARM trước khi ngắt) vẫn tới board
                self.fw.feed(self._cmds.get_nowait())
            self.fw.detached_at = time.monotonic()
        self._open = False
