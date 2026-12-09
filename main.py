"""Điểm chạy chính: đọc config, nối các module, chạy vòng lặp."""
import argparse
import logging
import os
import sys
import time

from config import load_config


def _show(brain, fps=0.0):
    """Vẽ khung hình + trạng thái lên cửa sổ cv2; trả về False khi bấm q."""
    import cv2
    if brain.frame is not None:
        img = brain.frame.copy()
        d = brain.det
        if d:
            p1, p2 = (int(d.cx - d.w / 2), int(d.cy - d.h / 2)), (int(d.cx + d.w / 2), int(d.cy + d.h / 2))
            cv2.rectangle(img, p1, p2, (0, 255, 0), 2)
            cv2.putText(img, "%s %.2f" % (d.cls, d.conf), (p1[0], max(p1[1] - 6, 12)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        lines = ["state: %s" % brain.state.name,
                 "QR: %s" % (brain.qr_text or "-"),
                 "weight: %.2f kg  risk: %s" % (brain.weight, "-" if brain.risk is None else "%.0f" % brain.risk),
                 "grip/speed: %.0f/%.0f  zone: %s" % (brain.grip, brain.speed, brain.zone or "-"),
                 "%s | %.1f ms | %.1f FPS" % (getattr(brain.detector, "label", "?"), getattr(brain.detector, "infer_ms", 0.0), fps)]
        for i, t in enumerate(lines):
            cv2.putText(img, t, (10, 24 + 24 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 4)
            cv2.putText(img, t, (10, 24 + 24 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1)
        cv2.imshow("Smart-Logistic-Arm", img)
    return (cv2.waitKey(1) & 0xFF) != ord("q")


def main():
    ap = argparse.ArgumentParser(description="Smart-Logistic-Arm brain")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--sim", action="store_true", help="mock camera, scale and ESP32 (no hardware)")
    ap.add_argument("--show", action="store_true", help="debug window: frame, YOLO box, QR, state, decision (q quits)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg = load_config(args.config)

    weights = cfg["yolo"]["weights"]
    if not os.path.exists(weights):
        sys.exit("Missing YOLO weights: %s. Run `python train.py` first (see docs/roboflow_labeling.md)." % weights)

    from comms.scale import MockScale
    from fsm.machine import Brain
    from vision.camera import ImageFolderCamera, WebcamCamera
    from vision.detector import YoloDetector

    y = cfg["yolo"]
    detector = YoloDetector(weights, y.get("device", "auto"), y.get("half", True))
    src = cfg["camera"]["source"]
    if args.sim:
        from sim.mocks import MockESP32
        camera, esp32, backend = ImageFolderCamera(str(src)), MockESP32(), None
    else:
        from comms.backend import HttpBackend
        from comms.esp32 import SerialESP32
        camera = WebcamCamera(int(src))
        esp32 = SerialESP32(cfg["serial"]["port"], cfg["serial"]["baud"], cfg["thresholds"]["esp32_timeout_s"])
        backend = HttpBackend(cfg["backend"]["url"])
    if args.sim and not getattr(camera, "files", True):
        sys.exit("No images in camera.source %r (sim camera would stay IDLE forever)." % src)
    brain = Brain(cfg, camera, detector, MockScale(), esp32, backend)

    fps, last = 0.0, time.perf_counter()
    try:
        while True:
            brain.step()
            now = time.perf_counter()
            fps = 0.9 * fps + 0.1 / max(now - last, 1e-6)
            last = now
            if args.show and not _show(brain, fps):
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        logging.info("stopped")


if __name__ == "__main__":
    main()
