"""Tiến trình riêng cho camera YOLO nhìn xuống chỗ gắp: tìm kiện trong từng khung hình, gửi ra stdout cho eye.py.

Cùng kiểu với camera_worker.py: mỗi khung hình là một dòng JSON {"boxes", "size", "ms", "jpeg": số byte} rồi tới ảnh JPEG.
boxes: [[tâm x, tâm y, rộng, cao, độ tin]] theo pixel. Lỗi là {"error": mã}. stdin đóng lại là lệnh dừng.
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2

import camera_setting
from camera_worker import open_camera, send, stdin_closed

WEIGHTS = ROOT / "models" / "best_v2.pt"
MODES = ((1280, 720), (640, 480))


def run(read, detect, out):
    """read() trả về khung hình hoặc None; detect(frame) trả về danh sách boxes."""
    closed, missed = stdin_closed(), 0
    while missed < 40 and not closed.is_set():
        frame = read()
        if frame is None:
            missed += 1
            time.sleep(0.05)
            continue
        missed, began = 0, time.perf_counter()
        boxes = [[round(float(v), 3) for v in box] for box in detect(frame)]
        took = (time.perf_counter() - began) * 1000
        height, width = frame.shape[:2]
        small = cv2.resize(frame, (960, 960 * height // width), interpolation=cv2.INTER_AREA)
        jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
        send(out, {"boxes": boxes, "size": [width, height], "ms": round(took), "jpeg": len(jpeg)}, jpeg)
    if not closed.is_set():
        send(out, {"error": "lost"})


def detector(weights=WEIGHTS):
    from vision.detector import YoloDetector
    model = YoloDetector(str(weights))
    return lambda frame: [[d.cx, d.cy, d.w, d.h, d.conf] for d in model.detect_all(frame)]


def main():
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # thư viện YOLO có thể in chữ ra stdout, làm hỏng dữ liệu
    index = camera_setting.plugged().get(camera_setting.load(key="yolo_camera"))
    if index is None:
        return send(out, {"error": "none"})
    if not WEIGHTS.exists():
        return send(out, {"error": "model"})
    detect = detector()
    capture = open_camera(index, MODES)
    if not capture.isOpened() or not any(capture.read()[0] for _ in range(20)):
        return send(out, {"error": "busy"})

    def read():
        ok, frame = capture.read()
        return frame if ok else None
    try:
        run(read, detect, out)
    finally:
        capture.release()


if __name__ == "__main__":
    try:
        main()
    except OSError:
        pass  # eye.py đã đóng ống dẫn
