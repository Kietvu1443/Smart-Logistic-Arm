"""Camera giả cho HMI 2.0: chạy đúng camera_worker.run với hình vẽ sẵn.

hmi2_fake_camera.py --theo FILE: hiện nhãn ghi ở "label" trong file JSON, cho luồng tự động.
hmi2_fake_camera.py [none|busy|freeze|crash|dark] hoặc các nhãn, mỗi nhãn hiện 0,6 giây, giữa hai nhãn trống 1,4 giây.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))

import camera_worker
import cv2
import numpy as np


def picture(text="", level=170):
    frame = np.full((720, 1280, 3), level, np.uint8)
    if text:
        code = cv2.QRCodeEncoder_create().encode(text)
        code = cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
        size = 330
        code = cv2.resize(code, (size, size), interpolation=cv2.INTER_NEAREST)
        turn = cv2.getRotationMatrix2D((size / 2, size / 2), 12, 1)
        turn[:, 2] += (640 - size / 2, 360 - size / 2)
        cv2.warpAffine(cv2.cvtColor(code, cv2.COLOR_GRAY2BGR), turn, (1280, 720), frame, borderMode=cv2.BORDER_TRANSPARENT)
        frame = cv2.GaussianBlur(frame, (5, 5), 0)
    return frame


def follow(out, path):
    shown, frame = None, None

    def read():
        nonlocal shown, frame
        time.sleep(0.05)
        try:
            label = json.loads(path.read_text(encoding="utf-8")).get("label", "")
        except (OSError, ValueError):
            label = shown or ""  # file đang được ghi
        if label != shown:
            shown, frame = label, picture(label)
        return frame.copy()
    camera_worker.run(read, out, "kiloarm.qd.je")


def main(args):
    if "--xem" in args:  # xem thử webcam: vẫn hiện các nhãn đó
        args = args[:args.index("--xem")]
    out = sys.stdout.buffer
    if args[:1] == ["--theo"]:
        return follow(out, Path(args[1]))
    if args[:1] in (["none"], ["busy"]):
        return camera_worker.send(out, {"error": args[0]})
    shows = [picture(level=3)] if args == ["dark"] else [picture()] + [f for t in args for f in (picture(t), picture())]
    began = time.monotonic()

    def read():
        time.sleep(0.05)
        now = time.monotonic() - began
        if now > 1 and args == ["freeze"]:
            time.sleep(600)
        if now > 1 and args == ["crash"]:
            sys.exit(3)
        place, inside = divmod(now, 2)
        index = int(place) * 2 + (1 if inside > 1.4 else 0)
        return shows[min(index, len(shows) - 1)].copy()
    camera_worker.run(read, out, "kiloarm.qd.je")


if __name__ == "__main__":
    main(sys.argv[1:])
