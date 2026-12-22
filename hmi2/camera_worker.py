"""Tiến trình riêng cho camera: đọc hình, tìm mã QR, gửi ra stdout. scan.py mở và tắt tiến trình này.

Tách riêng để camera bị treo thì chỉ cần tắt tiến trình, không ảnh hưởng tới điều khiển tay máy.
Mỗi khung hình là một dòng JSON {"seen", "text", "jpeg": số byte} rồi tới ảnh JPEG. Lỗi là {"error": mã}.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

from config import load_config
from qr.staged_decoder import STATUS_INVALID_PAYLOAD, STATUS_VALID, StagedQRDecoder


def find_camera():
    """Số thứ tự camera USB đầu tiên. Bỏ camera ảo (OBS, điện thoại): chúng có hình cả khi không quay gì."""
    from tools.unified_hmi.camera_registry import enumerate_windows_video_devices
    for device in enumerate_windows_video_devices():
        if device["backend"] == "dshow" and "usb#" in (device["device_path"] or "").lower():
            return device["index"]
    return None


def send(out, info, jpeg=b""):
    out.write(json.dumps(info).encode() + b"\n" + jpeg)
    out.flush()


def run(read, out, hostname):
    decoder = StagedQRDecoder(hostname=hostname)
    missed = 0
    while missed < 40:
        frame = read()
        if frame is None:
            missed += 1
            time.sleep(0.05)
            continue
        missed = 0
        result = decoder.decode(frame)
        seen = {STATUS_VALID: "valid", STATUS_INVALID_PAYLOAD: "foreign"}.get(result.status, "none")
        if seen == "none" and frame.mean() < 12:
            seen = "dark"
        if result.bounds is not None and result.method == "zxing_cpp":  # cách đọc khác trả góc theo ảnh đã cắt
            color = (94, 197, 34) if seen == "valid" else (11, 158, 245)
            cv2.polylines(frame, [result.bounds.reshape(-1, 2).astype(np.int32)], True, color, 6)
        small = cv2.resize(frame, (960, 960 * frame.shape[0] // frame.shape[1]), interpolation=cv2.INTER_AREA)
        jpeg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
        send(out, {"seen": seen, "text": result.raw_text, "jpeg": len(jpeg)}, jpeg)
    send(out, {"error": "lost"})


def main():
    out = sys.stdout.buffer
    hostname = load_config(Path(__file__).resolve().parents[1] / "config.yaml")["inspection"]["qr_hostname"]
    index = find_camera()
    if index is None:
        return send(out, {"error": "none"})
    capture = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    if not capture.isOpened() or not any(capture.read()[0] for _ in range(20)):
        return send(out, {"error": "busy"})

    def read():
        ok, frame = capture.read()
        return frame if ok else None
    run(read, out, hostname)


if __name__ == "__main__":
    try:
        main()
    except OSError:
        pass  # scan.py đã đóng ống dẫn
