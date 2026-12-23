"""Tiến trình riêng cho camera: đọc hình, tìm mã QR, gửi ra stdout. scan.py mở và tắt tiến trình này.

Tách riêng để camera bị treo thì chỉ cần tắt tiến trình, không ảnh hưởng tới điều khiển tay máy.
Mỗi khung hình là một dòng JSON {"seen", "text", "size", "jpeg": số byte} rồi tới ảnh JPEG. Lỗi là {"error": mã}.
stdin đóng lại là lệnh dừng: phải thoát êm để trả camera về phơi sáng tự động.
Tham số --luu THƯ_MỤC: lưu khung hình gốc, chỉ dùng khi đo tỉ lệ đọc.
"""
import json
import sys
import threading
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

import qr_blur
import qr_reader
from config import load_config

MODES = ((2560, 1440), (1920, 1080), (1280, 720))
SAVE_EVERY_S = 0.7
CAMERA_ID = "usb#vid_4a54&pid_5233"  # camera quét QR. Windows đặt tên hai webcam giống nhau nên phải nhận theo mã USB


def find_camera():
    """Số thứ tự hiện tại của camera quét QR. Không thấy thì trả None, không bao giờ dùng webcam khác thay."""
    from tools.unified_hmi.camera_registry import enumerate_windows_video_devices
    for device in enumerate_windows_video_devices():
        if device["backend"] == "dshow" and CAMERA_ID in (device["device_path"] or "").lower():
            return device["index"]
    return None


def send(out, info, jpeg=b""):
    out.write(json.dumps(info).encode() + b"\n" + jpeg)
    out.flush()


class Decoder:
    """Luồng nền đọc mã. Trong các khung hình đang chờ chỉ lấy hình nét nhất, bỏ hình cũ."""

    def __init__(self, hostname):
        self.hostname = hostname
        self.waiting, self.wake = deque(maxlen=3), threading.Event()
        self.seen, self.text, self.corners = "none", "", None
        threading.Thread(target=self._work, daemon=True).start()

    def offer(self, frame):
        self.waiting.append(frame)
        self.wake.set()

    def _work(self):
        agreement = qr_reader.Agreement()
        while True:
            self.wake.wait()
            self.wake.clear()
            grays = []
            while self.waiting:
                grays.append(cv2.cvtColor(self.waiting.popleft(), cv2.COLOR_BGR2GRAY))
            if not grays:
                continue
            gray = max(grays, key=qr_reader.sharpness)
            text, corners, _ = qr_reader.read(gray, self.hostname)
            if not text and gray.mean() >= 12:
                text, found, *_ = qr_blur.read(gray)
                corners = found if text else corners
            agreed = agreement.add(text)
            seen = "none" if not agreed else "valid" if qr_reader.ours(text, self.hostname) else "foreign"
            if seen == "none" and gray.mean() < 12:
                seen = "dark"
            self.seen, self.text, self.corners = seen, text if agreed else "", corners


def stdin_closed():
    closed = threading.Event()

    def wait():
        sys.stdin.buffer.read()
        closed.set()
    threading.Thread(target=wait, daemon=True).start()
    return closed


def save_frames(folder, latest):
    """latest() trả về khung hình gốc mới nhất. Tên tệp là giờ chụp."""
    while True:
        time.sleep(SAVE_EVERY_S)
        frame = latest()
        if frame is not None:
            cv2.imwrite(str(Path(folder) / f"{time.time():.2f}.png"), frame, [cv2.IMWRITE_PNG_COMPRESSION, 1])


def run(read, out, hostname, save=""):
    decoder, closed = Decoder(hostname), stdin_closed()
    missed, frame = 0, None
    if save:
        threading.Thread(target=save_frames, args=(save, lambda: frame), daemon=True).start()
    while missed < 40 and not closed.is_set():
        got = read()
        if got is None:
            missed += 1
            time.sleep(0.05)
            continue
        missed, frame = 0, got
        decoder.offer(frame)
        seen, text, corners = decoder.seen, decoder.text, decoder.corners
        height, width = frame.shape[:2]
        small = cv2.resize(frame, (960, 960 * height // width), interpolation=cv2.INTER_AREA)
        level = small[::8, ::8].mean()
        if 12 <= level < 90:  # phơi sáng ngắn làm hình tối: chỉ làm sáng hình cho người xem
            small = cv2.convertScaleAbs(small, alpha=90 / level)
        if corners is not None and seen in ("valid", "foreign"):
            color = (94, 197, 34) if seen == "valid" else (11, 158, 245)
            cv2.polylines(small, [(corners * 960 / width).astype(np.int32)], True, color, 5)
        jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
        send(out, {"seen": seen, "text": text, "size": f"{width}x{height}", "jpeg": len(jpeg)}, jpeg)
    if not closed.is_set():
        send(out, {"error": "lost"})


class Exposure:
    """Chọn thời gian phơi sáng ngắn nhất mà hình còn đủ sáng, để bớt nhòe khi nhãn di chuyển và bớt lóa.

    Mỗi nấc là gấp đôi. Nấc -3 trở lên dài hơn cả chế độ tự động của camera này nên không dùng.
    Camera nhớ nấc đã đặt kể cả sau khi đóng, nên luôn phải gọi auto() khi thoát.
    """
    LONGEST, SHORTEST, DARK, BRIGHT, WAIT = -4, -8, 40, 85, 6
    PATIENCE = 5      # tối liền chừng này lần xem mới về tự động: tay che ống kính một lúc thì không tính
    RETRY = 200       # về tự động rồi thì sau chừng này khung hình lại thử phơi sáng ngắn

    def __init__(self, capture):
        self.capture, self.frames, self.dark = capture, 0, 0
        self.auto()
        self.short()

    def short(self):
        self.step, self.dark = -5, 0
        self.manual = self.supported = bool(self.capture.set(cv2.CAP_PROP_EXPOSURE, self.step))

    def auto(self):
        self.manual = False
        self.capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)

    def look(self, level):
        self.frames += 1
        if self.frames < (self.WAIT if self.manual else self.RETRY):
            return
        self.frames = 0
        if not self.manual:
            if self.supported:
                self.short()
            return
        step = self.step + (1 if level < self.DARK else -1 if level > self.BRIGHT else 0)
        self.dark = self.dark + 1 if step > self.LONGEST else 0
        if self.dark >= self.PATIENCE:
            self.auto()
        elif self.dark:
            return
        elif step != self.step and step >= self.SHORTEST:
            self.step = step
            self.capture.set(cv2.CAP_PROP_EXPOSURE, step)


def open_camera(index):
    """Mở ở độ phân giải thật cao nhất. Đặt MJPG sau kích thước: đặt trước thì camera quay về YUY2, chỉ còn 5 hình/giây."""
    capture = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    for width, height in MODES:
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        for _ in range(20):
            ok, frame = capture.read()
            if ok and frame.shape[:2] == (height, width):
                return capture
            if ok:
                break
    return capture


def main():
    out = sys.stdout.buffer
    save = sys.argv[2] if sys.argv[1:2] == ["--luu"] else ""
    hostname = load_config(Path(__file__).resolve().parents[1] / "config.yaml")["inspection"]["qr_hostname"]
    index = find_camera()
    if index is None:
        return send(out, {"error": "none"})
    capture = open_camera(index)
    if not capture.isOpened() or not any(capture.read()[0] for _ in range(20)):
        return send(out, {"error": "busy"})
    exposure = Exposure(capture)

    def read():
        ok, frame = capture.read()
        if not ok:
            return None
        exposure.look(frame[::16, ::16].mean())
        return frame
    try:
        run(read, out, hostname, save)
    finally:
        exposure.auto()
        capture.release()


if __name__ == "__main__":
    try:
        main()
    except OSError:
        pass  # scan.py đã đóng ống dẫn
