"""YOLO phát hiện bưu kiện (ultralytics thật, không có bản giả)."""
from dataclasses import dataclass


@dataclass
class Detection:
    cls: str     # box | bag | damaged | no_code
    conf: float
    cx: float    # tâm bbox (pixel)
    cy: float


class YoloDetector:
    def __init__(self, weights):
        from ultralytics import YOLO
        self.model = YOLO(weights)

    def detect(self, frame):
        """Trả về Detection có conf cao nhất, hoặc None."""
        r = self.model(frame, verbose=False)[0]
        if len(r.boxes) == 0:
            return None
        i = int(r.boxes.conf.argmax())
        cx, cy = r.boxes.xywh[i][:2].tolist()
        return Detection(r.names[int(r.boxes.cls[i])], float(r.boxes.conf[i]), cx, cy)
