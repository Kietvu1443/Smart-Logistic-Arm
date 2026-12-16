"""Logic cho Scale Monitor HX711 (không phụ thuộc Tkinter để test được).

Giao thức firmware firmware/hx711_test (115200, mỗi dòng 1 thông điệp):
  "raw: <n>  grams: <g>"        dòng đo định kỳ (~1/s ở 10 SPS)
  "raw: <n>"                    trả lời lệnh r
  "Tared" / "Tared, offset: <n>"  sau tare (lúc khởi động hoặc lệnh t)
  "Calibration factor: <f>  (...)"  sau lệnh c <grams>
  "WARNING: calibrationFactor <f> ..."  lúc khởi động, hệ số cần hiệu chuẩn lại
  "Factor: <f> provisional|validated"   lệnh f, lúc khởi động và sau c hợp lệ (firmware có guard)
  "Calibration rejected: <lý do>. Factor unchanged: <f>"   c bị guard từ chối
  "HX711 not found, check wiring"
Lệnh gửi: "t", "c <grams>", "r", "f" (firmware cũ không hiểu f, chỉ in help).
"""
import csv
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass

BAUD = 115200
WINDOW_S = 60.0
# Cùng ngưỡng với guard trong firmware (MIN_CAL_DELTA_COUNTS, STABLE_TOL_COUNTS).
MIN_CAL_DELTA = 2000   # đếm raw tối thiểu giữa tải và offset để hiệu chuẩn có nghĩa (~20x nhiễu đo được)
STABLE_TOL = 200       # các mẫu gần nhất phải nằm trong max(STABLE_TOL, 1% delta)
STABLE_N = 3           # số mẫu (mỗi mẫu = trung bình 10 lần đọc, ~1/s) để xét ổn định

_RAW = re.compile(r"^raw:\s*(-?\d+)(?:\s+grams:\s*(-?[\d.]+|nan|inf|-inf))?")
_TARE = re.compile(r"^Tared(?:, offset:\s*(-?\d+))?")
_CAL = re.compile(r"^Calibration factor:\s*(-?[\d.]+|nan|inf|-inf)")
_WARN = re.compile(r"^WARNING: calibrationFactor\s*(-?[\d.]+)")
_FACTOR = re.compile(r"^Factor:\s*(-?[\d.]+|nan|inf|-inf)\s+(provisional|validated)")
_REJECT = re.compile(r"^Calibration rejected:\s*(.*?)\.\s*Factor unchanged:\s*(-?[\d.]+|nan|inf|-inf)")


@dataclass
class Msg:
    kind: str            # raw | tare | cal | cal_warn | factor | rejected | not_found | text | error (mất cổng)
    raw: int = None
    grams: float = None
    value: float = None  # offset (tare) hoặc hệ số (cal / cal_warn / factor / rejected)
    text: str = ""
    state: str = ""      # factor: provisional | validated; rejected: lý do


def parse_line(line):
    line = line.strip()
    m = _RAW.match(line)
    if m:
        return Msg("raw", raw=int(m.group(1)), grams=float(m.group(2)) if m.group(2) else None, text=line)
    m = _TARE.match(line)
    if m:
        return Msg("tare", value=int(m.group(1)) if m.group(1) else None, text=line)
    m = _CAL.match(line)
    if m:
        return Msg("cal", value=float(m.group(1)), text=line)
    m = _WARN.match(line)
    if m:
        return Msg("cal_warn", value=float(m.group(1)), text=line)
    m = _FACTOR.match(line)
    if m:
        return Msg("factor", value=float(m.group(1)), state=m.group(2), text=line)
    m = _REJECT.match(line)
    if m:
        return Msg("rejected", value=float(m.group(2)), state=m.group(1), text=line)
    if line.startswith("HX711 not found"):
        return Msg("not_found", text=line)
    return Msg("text", text=line)


def cal_command(grams_text):
    """'223' -> 'c 223'; giá trị không hợp lệ hoặc <= 0 -> ValueError."""
    g = float(grams_text)
    if not g > 0 or g == float("inf"):
        raise ValueError("Khối lượng phải > 0")
    return "c %g" % g


def cal_readiness(offset, recent, grams_text):
    """Kiểm tra trước khi cho gửi c. recent = các raw gần nhất (cũ -> mới).

    Trả (ok, delta, spread, lý do). Cùng luật với guard firmware: đã biết offset (đã tare),
    |delta| >= MIN_CAL_DELTA, STABLE_N mẫu gần nhất lệch nhau <= max(STABLE_TOL, 1% |delta|).
    """
    try:
        cal_command(grams_text)
    except ValueError:
        return False, None, None, "Nhập khối lượng vật chuẩn > 0"
    if offset is None:
        return False, None, None, "Chưa tare trong phiên này: bỏ trống cân, bấm Tare"
    if len(recent) < STABLE_N:
        return False, None, None, "Chờ đủ %d mẫu raw..." % STABLE_N
    last = recent[-STABLE_N:]
    delta = sum(last) / len(last) - offset
    spread = max(last) - min(last)
    if abs(delta) < MIN_CAL_DELTA:
        return False, delta, spread, "Tín hiệu tải quá nhỏ (%+.0f < %d đếm): vật có đè lên load cell?" % (
            delta, MIN_CAL_DELTA)
    tol = max(STABLE_TOL, abs(delta) / 100)
    if spread > tol:
        return False, delta, spread, "Chưa ổn định (dao động %d > %.0f đếm): chờ, không chạm cân" % (spread, tol)
    return True, delta, spread, "Sẵn sàng hiệu chuẩn"


class RollingWindow:
    """Giữ (t, raw) trong WINDOW_S giây gần nhất."""

    def __init__(self, window_s=WINDOW_S):
        self.window_s = window_s
        self.data = deque()

    def add(self, t, raw):
        self.data.append((t, raw))
        while self.data and self.data[0][0] < t - self.window_s:
            self.data.popleft()

    def stats(self):
        """dict min/max/mean/p2p/n, hoặc None khi rỗng."""
        if not self.data:
            return None
        v = [r for _, r in self.data]
        lo, hi = min(v), max(v)
        return {"n": len(v), "min": lo, "max": hi, "mean": sum(v) / len(v), "p2p": hi - lo}

    def last_values(self, n):
        return [r for _, r in list(self.data)[-n:]]

    def clear(self):
        self.data.clear()


class Recorder:
    """Ghi các dòng raw để xuất CSV."""
    HEADER = ["timestamp", "t_s", "raw", "grams"]

    def __init__(self):
        self.rows = []
        self.active = False
        self._t0 = None

    def start(self):
        self.rows, self.active, self._t0 = [], True, None

    def stop(self):
        self.active = False

    def add(self, wall, raw, grams):
        if not self.active:
            return
        if self._t0 is None:
            self._t0 = wall
        self.rows.append([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall)) + ".%03d" % (wall % 1 * 1000),
                          round(wall - self._t0, 3), raw, "" if grams is None else grams])

    def export(self, path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(self.HEADER)
            w.writerows(self.rows)
        return len(self.rows)


def list_ports():
    """[(device, mô tả)] các cổng serial hiện có."""
    from serial.tools import list_ports as lp
    return [(p.device, p.description) for p in sorted(lp.comports(), key=lambda p: p.device)]


class SerialLink:
    """Mở cổng độc quyền, đọc dòng ở luồng nền, đẩy (time, Msg) vào queue.

    DTR/RTS được hạ trước khi mở nên board không bị reset (board tự tare khi khởi động).
    """

    def __init__(self):
        self.q = queue.Queue()
        self.ser = None
        self._thread = None
        self._stop = threading.Event()
        self._wlock = threading.Lock()

    def is_open(self):
        return self.ser is not None

    def open(self, port, baud=BAUD):
        import serial
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = port, baud, 0.2
        s.dtr = False
        s.rts = False
        s.exclusive = True   # POSIX: khóa độc quyền; Windows luôn mở độc quyền
        s.open()             # SerialException nếu cổng đang bị chương trình khác giữ
        self.ser = s
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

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

    def send(self, cmd):
        with self._wlock:
            self.ser.write((cmd + "\n").encode())

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self.ser:
            try:
                self.ser.close()
            finally:
                self.ser = None
