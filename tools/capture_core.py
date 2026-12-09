"""Logic thu thập ảnh (không phụ thuộc UI/camera để test được)."""
import json
import logging
import os
import threading
import time
from datetime import datetime

import cv2
import numpy as np

log = logging.getLogger(__name__)

LABELS = ["box", "bag", "damaged", "no_code"]
CROP = 640  # kích thước khung cắt giữa (YOLO train ở 640)
DEFAULT_SETTINGS = {
    "camera": 0, "resolution": "1280x720", "label": "box", "auto": False,
    "interval": 2.0, "motion_only": False, "motion_thr": 4.0,
    "blur_filter": True, "blur_thr": 100.0,
    "square_crop": False, "manual_skip_blur": False, "target": 50,
}


def blur_score(frame):
    """Phương sai Laplacian: càng thấp càng mờ."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def motion_score(prev, cur):
    """Độ lệch xám trung bình giữa 2 khung (ảnh thu nhỏ cho nhanh)."""
    def small(f):
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) if f.ndim == 3 else f
        return cv2.resize(g, (160, 120)).astype(np.int16)
    return float(np.abs(small(prev) - small(cur)).mean())


def has_motion(prev, cur, thr):
    return prev is not None and motion_score(prev, cur) >= thr


def crop_box(w, h, size=CROP):
    """Toạ độ (x0, y0, x1, y1) của khung vuông giữa ảnh; nhỏ hơn size thì lấy cạnh ngắn."""
    s = min(size, w, h)
    x0, y0 = (w - s) // 2, (h - s) // 2
    return x0, y0, x0 + s, y0 + s


def center_crop(frame, size=CROP):
    x0, y0, x1, y1 = crop_box(frame.shape[1], frame.shape[0], size)
    return frame[y0:y1, x0:x1]


def make_path(root, label, now=None):
    """Đường dẫn <root>/<label>/<label>_YYYYmmdd_HHMMSS_mmm.jpg, không bao giờ trùng file có sẵn."""
    now = now or datetime.now()
    folder = os.path.join(root, label)
    os.makedirs(folder, exist_ok=True)
    base = "%s_%s_%03d" % (label, now.strftime("%Y%m%d_%H%M%S"), now.microsecond // 1000)
    path, n = os.path.join(folder, base + ".jpg"), 1
    while os.path.exists(path):
        path = os.path.join(folder, "%s_%d.jpg" % (base, n))
        n += 1
    return path


def parse_target(text):
    """Đọc số ảnh mục tiêu từ ô nhập; sai/âm -> 0 (không giới hạn)."""
    try:
        return max(0, int(float(text)))
    except (TypeError, ValueError):
        return 0


def target_reached(count, target):
    """target = 0 nghĩa là không giới hạn."""
    return target > 0 and count >= target


def count_images(root):
    """Đếm ảnh theo nhãn từ đĩa."""
    exts = (".jpg", ".jpeg", ".png")
    return {l: sum(f.lower().endswith(exts) for f in os.listdir(os.path.join(root, l)))
            if os.path.isdir(os.path.join(root, l)) else 0 for l in LABELS}


class Saver:
    """Lưu ảnh (mặc định cả khung hình, tuỳ chọn cắt vuông giữa) và nhớ danh sách để hoàn tác."""

    def __init__(self, root):
        self.root = root
        self.history = []

    def save(self, frame, label, now=None, crop=False):
        path = make_path(self.root, label, now)
        ok, buf = cv2.imencode(".jpg", center_crop(frame) if crop else frame)
        if not ok:
            raise RuntimeError("encode failed")
        buf.tofile(path)  # tofile an toàn với đường dẫn Unicode trên Windows
        self.history.append(path)
        log.info("saved %s", path)
        return path

    def undo_last(self):
        """Xoá ảnh vừa chụp trong phiên này; trả về đường dẫn đã xoá hoặc None."""
        while self.history:
            path = self.history.pop()
            if os.path.exists(path):
                os.remove(path)
                log.info("deleted %s", path)
                return path
        return None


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


class CameraThread:
    """Đọc camera ở luồng nền; UI chỉ lấy khung mới nhất qua latest()."""

    def __init__(self):
        self.cap = None
        self.frame = None
        self.fps = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self, index, width, height):
        self.stop()
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(index)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if not cap.isOpened():
            cap.release()
            return False
        self.cap, self.frame = cap, None
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def _run(self):
        n, t0 = 0, time.monotonic()
        while not self._stop.is_set():
            ok, f = self.cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            with self._lock:
                self.frame = f
            n += 1
            if time.monotonic() - t0 >= 1:
                self.fps, n, t0 = n / (time.monotonic() - t0), 0, time.monotonic()

    def latest(self):
        with self._lock:
            return None if self.frame is None else self.frame.copy()

    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def stop(self):
        """Dừng luồng rồi mới release camera (tránh race)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self.cap:
            self.cap.release()
        self.cap = self._thread = self.frame = None
        self.fps = 0.0
