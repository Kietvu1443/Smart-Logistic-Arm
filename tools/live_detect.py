"""Xem live YOLO (models/best.pt) trên webcam / video / thư mục ảnh, không cần FSM hay ESP32.

Phím: q thoát | s lưu ảnh gốc | +/- đổi conf (0.05) | p tạm dừng
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402

SAVE_DIR = os.path.join("dataset", "raw", "box")


def parse_cam(s):
    """'0' -> 0 (webcam); thư mục -> ('folder', path); còn lại -> ('file', path)."""
    if s.isdigit():
        return ("cam", int(s))
    return ("folder", s) if os.path.isdir(s) else ("file", s)


def padded_crop(frame, det, pad=0.15):
    """Cắt vùng box nới thêm pad (tỉ lệ), kẹp trong khung hình."""
    h, w = frame.shape[:2]
    px, py = det.w * pad, det.h * pad
    x1, y1 = max(int(det.cx - det.w / 2 - px), 0), max(int(det.cy - det.h / 2 - py), 0)
    x2, y2 = min(int(det.cx + det.w / 2 + px), w), min(int(det.cy + det.h / 2 + py), h)
    return frame[y1:y2, x1:x2]


def _text(img, t, org, color, scale=0.6):
    cv2.putText(img, t, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4)
    cv2.putText(img, t, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1)


def draw(frame, dets, qrs, hud):
    img = frame.copy()
    for d, q in zip(dets, qrs):
        p1, p2 = (int(d.cx - d.w / 2), int(d.cy - d.h / 2)), (int(d.cx + d.w / 2), int(d.cy + d.h / 2))
        cv2.rectangle(img, p1, p2, (0, 255, 0), 2)
        _text(img, "%s %.2f" % (d.cls, d.conf), (p1[0], max(p1[1] - 6, 12)), (0, 255, 0))
        if q:
            _text(img, "QR: " + q, (p1[0], max(p1[1] - 28, 12)), (255, 200, 0))
    _text(img, hud, (10, 24), (0, 255, 255))
    return img


def main():
    ap = argparse.ArgumentParser(description="Live YOLO viewer (q quit, s save, +/- conf, p pause)")
    ap.add_argument("--model", default="models/best.pt")
    ap.add_argument("--cam", default="0", help="webcam index, video path, or image folder")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--width", type=int, default=0, help="webcam width (0 = default)")
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    if not os.path.exists(args.model):
        sys.exit("Missing YOLO weights: %s. Run `python train.py` first." % args.model)

    device, half = "auto", True
    if os.path.exists(args.config):
        from config import load_config
        y = load_config(args.config).get("yolo", {})
        device, half = y.get("device", "auto"), y.get("half", True)

    from qr.decoder import decode_qr
    from vision.camera import ImageFolderCamera, WebcamCamera
    from vision.detector import YoloDetector

    kind, src = parse_cam(args.cam)
    if kind == "folder":
        cam = ImageFolderCamera(src)
    else:
        cam = WebcamCamera(src)
        if kind == "cam":
            if args.width:
                cam.cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
            if args.height:
                cam.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    detector = YoloDetector(args.model, device, half)

    conf, paused, fps, last, raw, shown = args.conf, False, 0.0, time.perf_counter(), None, None
    while True:
        if not paused:
            raw = cam.read()
            if raw is None:
                print("Hết nguồn ảnh / không đọc được camera.")
                break
            dets = detector.detect_all(raw, conf)
            qrs = [decode_qr(c) if c.size else "" for c in (padded_crop(raw, d) for d in dets)]
            now = time.perf_counter()
            fps = 0.9 * fps + 0.1 / max(now - last, 1e-6) if fps else 1 / max(now - last, 1e-6)
            last = now
            hud = "%s | %.1f ms | %.1f FPS | boxes %d | conf>=%.2f" % (detector.label, detector.infer_ms, fps, len(dets), conf)
            shown = draw(raw, dets, qrs, hud)
        if shown is not None:
            cv2.imshow("live_detect", shown)
        k = cv2.waitKey(1) & 0xFF
        if k == ord("q"):
            break
        elif k == ord("p"):
            paused = not paused
            if shown is not None and paused:
                _text(shown, "PAUSED", (10, 48), (0, 0, 255))
        elif k in (ord("+"), ord("=")):
            conf = min(round(conf + 0.05, 2), 0.95)
        elif k in (ord("-"), ord("_")):
            conf = max(round(conf - 0.05, 2), 0.05)
        elif k == ord("s") and raw is not None:
            os.makedirs(SAVE_DIR, exist_ok=True)
            path = os.path.join(SAVE_DIR, "live_%d.jpg" % int(time.time() * 1000))
            cv2.imwrite(path, raw)
            print("saved", path)
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
