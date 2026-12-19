"""Logic xem live YOLO (không phụ thuộc Tkinter để test được)."""
import glob
import json
import os
import threading
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

RESOLUTIONS = ["640x480", "1280x720", "1920x1080"]
IMG_EXTS = ("*.jpg", "*.jpeg", "*.png")
DEFAULT_SETTINGS = {
    "source": ["cam", 0], "resolution": "1280x720", "model": "models/best.pt", "conf": 0.25,
    "show_qr": True, "show_fps": True, "mirror": False,
}


# ---- cài đặt ----
def load_settings(path):
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(path, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in s})
    except (OSError, ValueError):
        pass
    return s


def save_settings(path, settings):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)


# ---- tiện ích thuần ----
def parse_resolution(text):
    w, h = text.split("x")
    return int(w), int(h)


def clamp_conf(c):
    return min(max(round(float(c), 2), 0.05), 0.95)


def conf_color(conf):
    """BGR: xanh lá (conf cao), vàng (trung bình), cam (thấp)."""
    return (0, 200, 0) if conf >= 0.7 else (0, 215, 255) if conf >= 0.45 else (0, 140, 255)


def zone_text(qr_text, origin_to_zone):
    """'P001|HN' -> ('P001', 'HN', 'A'); sai định dạng -> None; nơi gửi lạ -> zone None."""
    from qr.decoder import parse_payload, zone_for_origin
    p = parse_payload(qr_text) if qr_text else None
    return None if p is None else (p[0], p[1], zone_for_origin(p[1], origin_to_zone))


def padded_crop(frame, det, pad=0.15):
    """Cắt vùng box nới thêm pad (tỉ lệ), kẹp trong khung hình."""
    h, w = frame.shape[:2]
    px, py = det.w * pad, det.h * pad
    x1, y1 = max(int(det.cx - det.w / 2 - px), 0), max(int(det.cy - det.h / 2 - py), 0)
    x2, y2 = min(int(det.cx + det.w / 2 + px), w), min(int(det.cy + det.h / 2 + py), h)
    return frame[y1:y2, x1:x2]


def save_raw(frame, root, now=None):
    """Lưu ảnh gốc root/box/live_<ms>.jpg, trả về đường dẫn."""
    d = os.path.join(root, "box")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "live_%d.jpg" % round((now if now is not None else time.time()) * 1000))
    cv2.imwrite(path, frame)
    return path


def probe_cameras(max_index=6, skip_indices=()):
    """[(index, 'WxH')] của các camera mở được (CAP_DSHOW trên Windows)."""
    skip = set(skip_indices)
    found = []
    logging_mod = getattr(getattr(cv2, "utils", None), "logging", None)
    prev_level = None
    if logging_mod is not None and hasattr(logging_mod, "getLogLevel") and hasattr(logging_mod, "setLogLevel"):
        prev_level = logging_mod.getLogLevel()
        logging_mod.setLogLevel(logging_mod.LOG_LEVEL_ERROR)
    try:
        for i in range(max_index):
            if i in skip:
                continue
            cap = cv2.VideoCapture(i, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(i)
            if cap.isOpened():
                found.append((i, "%dx%d" % (cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT))))
            cap.release()
    finally:
        if prev_level is not None:
            logging_mod.setLogLevel(prev_level)
    return found


# ---- vẽ ----
def _rounded_rect(img, p1, p2, color, r, thickness=-1):
    (x1, y1), (x2, y2) = p1, p2
    r = max(0, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
    if thickness < 0:
        cv2.rectangle(img, (x1 + r, y1), (x2 - r, y2), color, -1)
        cv2.rectangle(img, (x1, y1 + r), (x2, y2 - r), color, -1)
    else:
        cv2.line(img, (x1 + r, y1), (x2 - r, y1), color, thickness)
        cv2.line(img, (x1 + r, y2), (x2 - r, y2), color, thickness)
        cv2.line(img, (x1, y1 + r), (x1, y2 - r), color, thickness)
        cv2.line(img, (x2, y1 + r), (x2, y2 - r), color, thickness)
    for cx, cy, a in ((x1 + r, y1 + r, 180), (x2 - r, y1 + r, 270), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90)):
        cv2.ellipse(img, (cx, cy), (r, r), 0, a, a + 90, color, thickness)


def _label(img, text, x, y, color, scale):
    """Nhãn nền bo góc, đáy nhãn nằm tại y."""
    (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
    x1, y1, x2, y2 = x, y - th - base - 6, x + tw + 10, y
    if y1 < 0:
        y1, y2 = 0, th + base + 6
    _rounded_rect(img, (x1, y1), (x2, y2), color, 6)
    cv2.putText(img, text, (x1 + 5, y2 - base - 3), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 1, cv2.LINE_AA)


def draw(frame, dets, qrs, mirror=False, show_qr=True, hud=None):
    """Trả về ảnh đã vẽ box (+QR, +HUD). Mirror lật ảnh và toạ độ box (chữ không bị ngược)."""
    img = cv2.flip(frame, 1) if mirror else frame.copy()
    w = img.shape[1]
    scale = max(0.5, w / 1600)
    for d, q in zip(dets, qrs):
        cx = w - d.cx if mirror else d.cx
        p1, p2 = (int(cx - d.w / 2), int(d.cy - d.h / 2)), (int(cx + d.w / 2), int(d.cy + d.h / 2))
        c = conf_color(d.conf)
        _rounded_rect(img, p1, p2, c, 8, max(2, w // 400))
        _label(img, "%s %.2f" % (d.cls, d.conf), p1[0], p1[1], c, scale)
        if show_qr and q:
            _label(img, "QR: " + q, p1[0], p2[1] + int(26 * scale) + 8, (255, 200, 80), scale)
    if hud:
        _label(img, hud, 8, int(30 * scale) + 8, (0, 255, 255), scale)
    return img


# ---- luồng nền ----
class FrameSource:
    """Nguồn ảnh ở luồng nền: webcam, video (lặp vòng) hoặc thư mục ảnh. latest() -> (seq, frame)."""

    def __init__(self):
        self.size = (0, 0)
        self.fps = 0.0
        self.error = ""
        self._cap = None
        self._files = []
        self._frame, self._seq = None, 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self, kind, value, width=0, height=0):
        self.stop()
        self.error = ""
        if kind == "folder":
            self._files = sorted(f for e in IMG_EXTS for f in glob.glob(os.path.join(value, e)))
            if not self._files:
                self.error = "Thư mục không có ảnh"
                return False
        else:
            cap = (cv2.VideoCapture(value, cv2.CAP_DSHOW) if kind == "cam" and os.name == "nt"
                   else cv2.VideoCapture(value))
            if kind == "cam":
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            if not cap.isOpened():
                cap.release()
                self.error = "Không mở được nguồn"
                return False
            self._cap = cap
            self.size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        self._kind = kind
        self._frame = None   # _seq tăng liên tục để InferThread không nhầm khung cũ
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def _put(self, f):
        with self._lock:
            self._frame, self._seq = f, self._seq + 1
        self.size = (f.shape[1], f.shape[0])

    def _run(self):
        i, n, t0 = 0, 0, time.monotonic()
        while not self._stop.is_set():
            if self._kind == "folder":
                f = cv2.imread(self._files[i % len(self._files)])
                i += 1
                if f is not None:
                    self._put(f)
                self._stop.wait(0.5)
                continue
            ok, f = self._cap.read()
            if not ok:
                if self._kind == "video":           # hết video -> lặp lại
                    self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                self._stop.wait(0.05)
                continue
            self._put(f)
            n += 1
            if self._kind == "video":
                self._stop.wait(1 / (self._cap.get(cv2.CAP_PROP_FPS) or 30))
            if time.monotonic() - t0 >= 1:
                self.fps, n, t0 = n / (time.monotonic() - t0), 0, time.monotonic()

    def latest(self):
        with self._lock:
            return self._seq, (None if self._frame is None else self._frame.copy())

    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._cap:
            self._cap.release()
        self._cap = self._thread = self._frame = None
        self.fps = 0.0


@dataclass
class Result:
    frame: np.ndarray
    dets: list = field(default_factory=list)
    qrs: list = field(default_factory=list)
    ms: float = 0.0
    fps: float = 0.0


class InferThread:
    """Chạy YOLO + QR ở luồng nền trên khung mới nhất; UI chỉ đọc .result.

    Cấu hình (conf, show_qr, paused) đọc trực tiếp từ thuộc tính; đổi conf khi đang tạm dừng
    sẽ suy luận lại trên khung đang giữ.
    """

    def __init__(self, source, decode_qr):
        self.source, self.decode_qr = source, decode_qr
        self.detector = None            # gán sau khi tải xong model
        self.conf, self.show_qr, self.paused = 0.25, True, False
        self.result = None
        self.last_qr = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        cur, key, fps, last = None, None, 0.0, time.perf_counter()
        while not self._stop.is_set():
            det = self.detector
            if not self.paused or cur is None:
                seq, f = self.source.latest()
                if f is not None:
                    cur = (seq, f)
            if det is None or cur is None:
                self._stop.wait(0.02)
                continue
            k = (cur[0], self.conf, self.show_qr)
            if k == key:
                self._stop.wait(0.005)
                continue
            key = k
            frame = cur[1]
            dets = det.detect_all(frame, self.conf)
            qrs = [self.decode_qr(c) if self.show_qr and c.size else ""
                   for c in (padded_crop(frame, d) for d in dets)]
            now = time.perf_counter()
            inst = 1 / max(now - last, 1e-6)
            fps, last = (0.9 * fps + 0.1 * inst) if fps else inst, now
            self.last_qr = next((q for q in qrs if q), self.last_qr)
            self.result = Result(frame, dets, qrs, det.infer_ms, fps)

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)
