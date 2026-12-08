"""Điểm chạy chính: đọc config, nối các module, chạy vòng lặp."""
import argparse
import logging
import os
import sys
import time

from config import load_config


def main():
    ap = argparse.ArgumentParser(description="Smart-Logistic-Arm brain")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--sim", action="store_true", help="mock camera, scale and ESP32 (no hardware)")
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

    detector = YoloDetector(weights)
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
    brain = Brain(cfg, camera, detector, MockScale(), esp32, backend)

    try:
        while True:
            brain.step()
            time.sleep(0.05)
    except KeyboardInterrupt:
        logging.info("stopped")


if __name__ == "__main__":
    main()
