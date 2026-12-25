"""Camera nào dùng để quét QR (qr_camera) và để nhìn chỗ gắp (yolo_camera): một chỗ duy nhất là camera.json.

Camera QR đổi trong Nâng cao; camera YOLO sửa trong file.

Windows đặt tên hai webcam giống nhau nên phải nhận theo mã USB, không theo tên hay số thứ tự.
"""
import json
import os
import re
from pathlib import Path

FILE = Path(__file__).with_name("camera.json")
USB_ID = re.compile(r"vid_[0-9a-f]{4}&pid_[0-9a-f]{4}")


def load(file=FILE, key="qr_camera"):
    """Mã USB đã chọn, hoặc rỗng khi chưa chọn hay file hỏng."""
    try:
        camera = json.loads(file.read_text(encoding="utf-8"))[key]
        return camera if USB_ID.fullmatch(camera) else ""
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def save(camera, file=FILE):
    """Đổi camera QR, giữ nguyên camera YOLO."""
    other = load(file, "yolo_camera")
    temp = file.with_name(file.name + ".tmp")
    temp.write_text(json.dumps({"qr_camera": camera, **({"yolo_camera": other} if other else {})}, indent=1) + "\n", encoding="utf-8")
    os.replace(temp, file)


def plugged():
    """{mã USB: số thứ tự hiện tại} của các webcam USB đang cắm. Chỉ đọc danh sách, không mở camera."""
    from tools.unified_hmi.camera_registry import enumerate_windows_video_devices
    found = {}
    for device in enumerate_windows_video_devices():
        path = (device["device_path"] or "").lower()
        usb = USB_ID.search(path)
        if device["backend"] == "dshow" and "usb#" in path and usb:
            found.setdefault(usb[0], device["index"])
    return found


def label(camera):
    return camera.upper().replace("&", " ")
