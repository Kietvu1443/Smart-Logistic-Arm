"""YOLO phát hiện bưu kiện (ultralytics thật, không có bản giả)."""
import time
from dataclasses import dataclass


@dataclass
class Detection:
    cls: str     # box | bag | damaged | no_code
    conf: float
    cx: float    # tâm bbox (pixel)
    cy: float
    w: float = 0.0   # kích thước bbox (pixel), chỉ dùng để vẽ
    h: float = 0.0


class YoloDetector:
    def __init__(self, weights, device="auto", half=True):
        import logging
        import numpy as np
        import torch
        from ultralytics import YOLO
        if device == "auto":
            device = "cuda:0" if torch.cuda.is_available() else "cpu"
        self.device = device
        self.half = bool(half) and device.startswith("cuda")
        self.model = YOLO(weights)
        self.infer_ms = 0.0
        name = torch.cuda.get_device_name(device) if device.startswith("cuda") else "CPU"
        self.label = "%s (%s), %s" % (device, name, "fp16" if self.half else "fp32")
        logging.getLogger(__name__).info("YOLO on %s", self.label)
        self.detect(np.zeros((640, 640, 3), np.uint8))   # warm-up

    def detect_all(self, frame, conf=None):
        """Trả về list Detection (mọi box trên ngưỡng conf; None = mặc định ultralytics 0.25)."""
        t0 = time.perf_counter()
        kw = {} if conf is None else {"conf": conf}
        r = self.model.predict(frame, device=self.device, quantize=16 if self.half else None, verbose=False, **kw)[0]
        self.infer_ms = (time.perf_counter() - t0) * 1000
        out = []
        for i in range(len(r.boxes)):
            cx, cy, w, h = r.boxes.xywh[i].tolist()
            out.append(Detection(r.names[int(r.boxes.cls[i])], float(r.boxes.conf[i]), cx, cy, w, h))
        return out

    def detect(self, frame):
        """Trả về Detection có conf cao nhất, hoặc None."""
        dets = self.detect_all(frame)
        return max(dets, key=lambda d: d.conf) if dets else None
