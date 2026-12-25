"""Camera YOLO giả cho HMI 2.0: chạy đúng yolo_worker.run, hình vẽ theo trạng thái ghi trong một file JSON.

File: {"boxes": [[tâm x, tâm y, rộng, cao], ...]} theo hình 1280x720, hoặc {"mode": "none|busy|crash|freeze"}.
Bộ dò giả tìm khối màu hộp trong hình, nên đường đi từ hình tới zone giống thật; chỉ mạng YOLO là không dùng.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))

import cv2
import numpy as np
import yolo_worker

CARTON = (96, 150, 196)


def picture(boxes):
    frame = np.full((720, 1280, 3), (70, 62, 58), np.uint8)
    cv2.rectangle(frame, (0, 130), (1280, 590), (45, 42, 40), -1)  # băng tải chạy ngang hình
    for x in range(0, 1280, 80):
        cv2.line(frame, (x, 130), (x, 590), (54, 50, 48), 2)
    for cx, cy, w, h in boxes:
        cv2.rectangle(frame, (int(cx - w / 2), int(cy - h / 2)), (int(cx + w / 2) - 1, int(cy + h / 2) - 1), CARTON, -1)
    return frame


def detect(frame):
    mask = cv2.inRange(frame, np.array(CARTON) - 8, np.array(CARTON) + 8)
    found = [cv2.boundingRect(c) for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]]
    return [[x + w / 2, y + h / 2, w, h, 0.9] for x, y, w, h in found if w * h > 400]


def main(path):
    out = sys.stdout.buffer
    last = {"boxes": []}

    def world():
        nonlocal last
        try:
            last = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass  # file đang được ghi: dùng trạng thái trước
        return last

    def read():
        time.sleep(0.04)
        now = world()
        if now.get("mode") == "crash":
            sys.stdout.flush()
            import os
            os._exit(3)
        if now.get("mode") == "freeze":
            time.sleep(600)
        return picture(now.get("boxes", []))
    if world().get("mode") in ("none", "busy", "model"):
        return yolo_worker.send(out, {"error": last["mode"]})
    yolo_worker.run(read, detect, out)


if __name__ == "__main__":
    main(sys.argv[1])
