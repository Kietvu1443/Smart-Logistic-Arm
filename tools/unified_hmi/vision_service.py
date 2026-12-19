"""Vision & QR service wrapping tools/live_core.py, vision/, and qr/ with lazy YOLO loading."""

from pathlib import Path
from threading import Event, RLock, Thread
import time

import cv2
import numpy as np

from comms.mentor_session import ProtocolError
from config import load_config
from qr.decoder import decode_qr_with_bounds, parse_payload, zone_for_origin
from qr.dynamic import classify_payload
from tools.live_core import FrameSource, clamp_conf, draw, padded_crop, probe_cameras
from tools.unified_hmi.arbiter import Provenance


def _make_synthetic_parcel_frame(qr_payload="P001|HN"):
    """Build a deterministic BGR test image with a scannable QR code."""
    img = np.full((480, 640, 3), (38, 42, 46), dtype=np.uint8)
    cv2.rectangle(img, (150, 90), (490, 390), (195, 165, 120), -1)
    cv2.rectangle(img, (150, 90), (490, 390), (31, 157, 143), 3)
    cv2.putText(img, "KILO-ARM SIM PARCEL", (175, 125), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (25, 25, 25), 2, cv2.LINE_AA)
    try:
        encoder = cv2.QRCodeEncoder_create()
        qr = encoder.encode(qr_payload)
        if qr is not None and qr.size:
            qr_bgr = cv2.cvtColor(qr, cv2.COLOR_GRAY2BGR)
            qr_big = cv2.resize(qr_bgr, (180, 180), interpolation=cv2.INTER_NEAREST)
            img[165:345, 230:410] = qr_big
    except Exception:
        cv2.putText(img, qr_payload, (220, 260), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (15, 15, 15), 2, cv2.LINE_AA)
    return img


class VisionService:
    """Provides live or simulated Vision + QR decoding with explicit provenance and lazy YOLO."""

    def __init__(self, arbiter, root_dir=None, cfg=None, detector_factory=None):
        self.arbiter = arbiter
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parents[2]
        self.cfg = cfg or load_config(self.root_dir / "config.yaml")
        self._detector_factory = detector_factory
        self._lock = RLock()
        self._scan_lock = RLock()

        self.running = False
        self.source_kind = None   # "folder" | "synthetic" | "cam"
        self.source_value = None
        self.conf = 0.25
        self.show_qr = True
        self.mirror = False
        self.use_yolo = False
        self.model_path = self.cfg.get("yolo", {}).get("weights", "models/best.pt")
        self.model_label = "QR-only (YOLO not loaded)"

        self._frame_source = FrameSource()
        self._detector = None
        self._thread = None
        self._stop_event = Event()

        self.fps = 0.0
        self.infer_ms = 0.0
        self.resolution = None
        self.detections = []
        self.qr_results = []
        self.last_qr = ""
        self.error = ""
        self._latest_jpeg = None
        self._sim_qr_payload = "P001|HN"

    def scan_cameras(self):
        with self._scan_lock:
            active_cam = None
            with self._lock:
                if self.running and self.source_kind == "cam" and isinstance(self.source_value, int):
                    active_cam = (self.source_value, self.resolution or "active")
            probed = list(probe_cameras(skip_indices=(active_cam[0],) if active_cam is not None else ()))
            if active_cam is not None:
                probed.append(active_cam)
                probed.sort(key=lambda item: item[0])
            return [{"index": idx, "resolution": res} for idx, res in probed]

    def list_models(self):
        models_dir = self.root_dir / "models"
        if models_dir.is_dir():
            found = sorted(f"models/{p.name}" for p in models_dir.glob("*.pt") if p.is_file())
            if found:
                return found
        return [self.model_path]

    def apply_saved_prefs(self, prefs):
        """Restore non-actuating vision parameters without opening a camera or loading YOLO."""
        if not isinstance(prefs, dict):
            return
        with self._lock:
            if "conf" in prefs and prefs["conf"] is not None:
                self.conf = clamp_conf(prefs["conf"])
            if "show_qr" in prefs and prefs["show_qr"] is not None:
                self.show_qr = bool(prefs["show_qr"])
            if "mirror" in prefs and prefs["mirror"] is not None:
                self.mirror = bool(prefs["mirror"])
            if "sim_qr_payload" in prefs and prefs["sim_qr_payload"] is not None:
                self._sim_qr_payload = str(prefs["sim_qr_payload"])
            if "model_path" in prefs and prefs["model_path"]:
                next_model = str(prefs["model_path"])
                if next_model != self.model_path:
                    self.model_path = next_model
                    self._detector = None

    def _ensure_detector(self):
        if not self.use_yolo:
            return None
        if self._detector is not None:
            return self._detector
        if self._detector_factory is not None:
            self._detector = self._detector_factory(self.model_path)
            self.model_label = getattr(self._detector, "label", "StubDetector")
            return self._detector
        weights = Path(self.model_path)
        if not weights.is_absolute():
            weights = self.root_dir / weights
        if not weights.exists():
            raise ProtocolError(f"YOLO weights not found: {weights}")
        from vision.detector import YoloDetector  # Lazy import so startup/tests avoid ultralytics

        yolo_cfg = self.cfg.get("yolo", {})
        self._detector = YoloDetector(
            str(weights),
            device=yolo_cfg.get("device", "auto"),
            half=yolo_cfg.get("half", True),
        )
        self.model_label = self._detector.label
        return self._detector

    def configure(self, *, conf=None, show_qr=None, mirror=None, use_yolo=None, model_path=None, sim_qr_payload=None):
        with self._lock:
            if conf is not None:
                self.conf = clamp_conf(conf)
            if show_qr is not None:
                self.show_qr = bool(show_qr)
            if mirror is not None:
                self.mirror = bool(mirror)
            if sim_qr_payload is not None:
                self._sim_qr_payload = str(sim_qr_payload)
            if model_path is not None and model_path != self.model_path:
                self.model_path = str(model_path)
                self._detector = None
            if use_yolo is not None:
                self.use_yolo = bool(use_yolo)
                if self.use_yolo:
                    self._ensure_detector()
                else:
                    self.model_label = "QR-only (YOLO disabled)"
            return self.status()

    def start(self, kind="synthetic", value=None, width=1280, height=720):
        if kind not in ("synthetic", "folder", "cam"):
            raise ProtocolError("Vision source must be 'synthetic', 'folder', or 'cam'.")
        with self._lock:
            self.stop()
            self.error = ""
            if kind == "folder":
                folder = Path(value) if value else (self.root_dir / "dataset" / "raw" / "box")
                if not folder.is_absolute():
                    folder = self.root_dir / folder
                ok = self._frame_source.start("folder", str(folder))
                if not ok:
                    raise ProtocolError(self._frame_source.error or "No images found in folder.")
                self.source_value = str(folder)
                self.arbiter.set_provenance("vision", Provenance.SIMULATED)
            elif kind == "cam":
                try:
                    idx = int(value if value is not None else 0)
                except (TypeError, ValueError) as exc:
                    raise ProtocolError("Camera index must be an integer.") from exc
                ok = self._frame_source.start("cam", idx, width=int(width), height=int(height))
                if not ok:
                    raise ProtocolError(self._frame_source.error or f"Could not open camera {idx}.")
                self.source_value = idx
                self.arbiter.set_provenance("vision", Provenance.REAL)
            else:
                self.source_value = self._sim_qr_payload
                self.arbiter.set_provenance("vision", Provenance.SIMULATED)

            self.source_kind = kind
            self.running = True
            self._stop_event.clear()
            self.step_frame()
            self._thread = Thread(target=self._loop, daemon=True)
            self._thread.start()
            return self.status()

    def stop(self):
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self.running = False
        if thread is not None:
            thread.join(timeout=1.5)
        with self._lock:
            self._frame_source.stop()
            self.source_kind = None
            self.source_value = None
            self.fps = 0.0
            self.arbiter.set_provenance("vision", Provenance.DISCONNECTED)
            return self.status()

    def _loop(self):
        while not self._stop_event.wait(0.15):
            try:
                self.step_frame()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.error = str(exc)

    def _read_raw_frame(self):
        if self.source_kind == "synthetic":
            return _make_synthetic_parcel_frame(self._sim_qr_payload)
        if self.source_kind in ("folder", "cam"):
            for _ in range(15):
                _, frame = self._frame_source.latest()
                if frame is not None:
                    return frame
                time.sleep(0.02)
            return None
        return _make_synthetic_parcel_frame(self._sim_qr_payload)

    def step_frame(self):
        with self._lock:
            t0 = time.perf_counter()
            if self.source_kind is None:
                self.source_kind = "synthetic"
                self.source_value = self._sim_qr_payload
                self.arbiter.set_provenance("vision", Provenance.SIMULATED)
            frame = self._read_raw_frame()
            if frame is None:
                return self.status()

            dets = []
            qrs = []
            if self.use_yolo:
                det = self._ensure_detector()
                dets = det.detect_all(frame, self.conf)
                for d in dets:
                    crop = padded_crop(frame, d)
                    txt = decode_qr_with_bounds(crop)[0] if (self.show_qr and crop.size) else ""
                    qrs.append(txt)
                self.infer_ms = round(float(getattr(det, "infer_ms", (time.perf_counter() - t0) * 1000)), 2)
            else:
                if self.show_qr:
                    txt, _ = decode_qr_with_bounds(frame)
                    if txt:
                        qrs.append(txt)
                self.infer_ms = round((time.perf_counter() - t0) * 1000, 2)

            if not qrs and self.show_qr:
                whole_txt, _ = decode_qr_with_bounds(frame)
                if whole_txt:
                    qrs.append(whole_txt)

            origin_map = self.cfg.get("origin_to_zone", {})
            qr_host = self.cfg.get("inspection", {}).get("qr_hostname", "kiloarm.qd.je")
            parsed_qrs = []
            for raw_qr in qrs:
                if not raw_qr:
                    continue
                legacy = parse_payload(raw_qr)
                dyn = classify_payload(raw_qr, qr_host)
                parsed_qrs.append({
                    "raw": raw_qr,
                    "legacy": (
                        {"parcel_id": legacy[0], "origin": legacy[1], "zone": zone_for_origin(legacy[1], origin_map)}
                        if legacy else None
                    ),
                    "dynamic": {"status": dyn.status, "public_id": dyn.public_id},
                })
                self.last_qr = raw_qr

            hud = f"{self.arbiter.provenance['vision']} | {self.infer_ms:.1f} ms"
            annotated = draw(frame, dets, qrs[:len(dets)] if dets else [], mirror=self.mirror, show_qr=self.show_qr, hud=hud)
            ok_jpg, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if ok_jpg:
                self._latest_jpeg = buf.tobytes()

            self.resolution = f"{frame.shape[1]}x{frame.shape[0]}"
            self.detections = [
                {"cls": d.cls, "conf": round(float(d.conf), 3), "cx": round(d.cx, 1), "cy": round(d.cy, 1),
                 "w": round(d.w, 1), "h": round(d.h, 1)}
                for d in dets
            ]
            self.qr_results = parsed_qrs
            self.fps = round(1000.0 / max(self.infer_ms, 1.0), 1)
            return self.status()

    def latest_jpeg(self):
        with self._lock:
            return self._latest_jpeg

    def status(self):
        with self._lock:
            return {
                "provenance": self.arbiter.provenance["vision"],
                "running": self.running,
                "source_kind": self.source_kind,
                "source_value": self.source_value,
                "conf": self.conf,
                "show_qr": self.show_qr,
                "mirror": self.mirror,
                "use_yolo": self.use_yolo,
                "model_path": self.model_path,
                "model_label": self.model_label,
                "available_models": self.list_models(),
                "fps": self.fps,
                "infer_ms": self.infer_ms,
                "resolution": self.resolution,
                "detections": list(self.detections),
                "qr_results": list(self.qr_results),
                "last_qr": self.last_qr,
                "has_frame": self._latest_jpeg is not None,
                "error": self.error,
            }
