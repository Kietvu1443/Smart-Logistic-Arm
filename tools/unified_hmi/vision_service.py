"""Fixed-role dual-camera Vision & QR service for Unified HMI.

Roles are intentionally fixed by hardware slot (no generic pipeline config):
- cam1 (parcel_inspection): YOLO + StableBoxTracker (+ advisory PatchCore in Phase 4). No QR.
- cam2 (qr_scanner): QR decoding only. Never runs YOLO or PatchCore.
"""

from pathlib import Path
from threading import Condition, Event, RLock, Thread
import time

import cv2
import numpy as np

from comms.mentor_session import ProtocolError
from config import load_config
from qr.decoder import decode_qr_with_bounds, parse_payload, zone_for_origin
from qr.dynamic import classify_payload
from tools.live_core import FrameSource, clamp_conf, draw, padded_crop, probe_camera_capabilities, probe_cameras
from tools.unified_hmi.arbiter import Provenance
from tools.unified_hmi.stable_tracker import StableBoxTracker


SLOT_CAM1 = "cam1"
SLOT_CAM2 = "cam2"
VALID_SLOTS = (SLOT_CAM1, SLOT_CAM2)
ROLE_INSPECTION = "parcel_inspection"
ROLE_QR = "qr_scanner"
FIXED_SLOT_ROLES = {
    SLOT_CAM1: ROLE_INSPECTION,
    SLOT_CAM2: ROLE_QR,
}


def _make_synthetic_parcel_frame(qr_payload="P001|HN"):
    """Build a deterministic BGR test image with a scannable QR code (Cam 2)."""
    img = np.full((480, 640, 3), (38, 42, 46), dtype=np.uint8)
    cv2.rectangle(img, (150, 90), (490, 390), (195, 165, 120), -1)
    cv2.rectangle(img, (150, 90), (490, 390), (31, 157, 143), 3)
    cv2.putText(img, "KILO-ARM SIM QR", (190, 125), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (25, 25, 25), 2, cv2.LINE_AA)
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


def _make_synthetic_inspection_frame(step_idx=0):
    """Build a moving-parcel BGR test image without QR code (Cam 1)."""
    img = np.full((480, 640, 3), (34, 38, 42), dtype=np.uint8)
    # Conveyor belt bands
    cv2.rectangle(img, (0, 140), (640, 360), (52, 56, 62), -1)
    for x in range(0, 640, 64):
        offset = (x + step_idx * 18) % 640
        cv2.line(img, (offset, 140), (offset, 360), (66, 70, 76), 1)
    cx = 120 + (step_idx * 24) % 400
    cy = 250
    w, h = 140, 120
    x1, y1, x2, y2 = int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2)
    cv2.rectangle(img, (x1, y1), (x2, y2), (190, 155, 110), -1)
    cv2.rectangle(img, (x1, y1), (x2, y2), (31, 157, 143), 3)
    cv2.putText(img, "SIM PARCEL (NO QR)", (max(10, x1 - 4), y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (220, 225, 230), 1, cv2.LINE_AA)
    return img


def _validate_slot_id(slot):
    if slot not in VALID_SLOTS:
        raise ProtocolError(f"Unknown camera slot '{slot}'. Expected 'cam1' or 'cam2'.")
    return slot


class CameraSlot:
    """Single fixed-role camera slot with encode-once JPEG broadcast."""

    def __init__(self, slot_id, *, root_dir, cfg, detector_factory=None, on_provenance_change=None):
        self.slot_id = _validate_slot_id(slot_id)
        self.role = FIXED_SLOT_ROLES[self.slot_id]
        self.root_dir = Path(root_dir)
        self.cfg = cfg
        self._detector_factory = detector_factory
        self._on_provenance_change = on_provenance_change

        self._lock = RLock()
        self._frame_cond = Condition(self._lock)
        self._stop_event = Event()
        self._thread = None
        self._frame_source = FrameSource()

        self.running = False
        self.provenance = Provenance.DISCONNECTED
        self.source_kind = None   # "synthetic" | "folder" | "cam"
        self.source_value = None
        self.mirror = False
        self.requested_config = {"width": 1280, "height": 720, "fps": 30.0, "fourcc": "", "backend": ""}
        self.negotiated_config = {"width": 0, "height": 0, "fps": 0.0, "fourcc": "", "backend": ""}

        # Cam 1 inspection state (never used on Cam 2)
        self.use_yolo = False
        self.conf = 0.25
        self.model_path = self.cfg.get("yolo", {}).get("weights", "models/best.pt")
        self.model_label = "Idle (YOLO not loaded)" if self.role == ROLE_INSPECTION else "QR-only (no YOLO)"
        self._detector = None
        self.tracker = StableBoxTracker() if self.role == ROLE_INSPECTION else None
        self.track_state = self.tracker.snapshot() if self.tracker is not None else None
        self.patchcore = {
            "enabled": False,
            "status": "experimental_not_loaded",
            "badge": "EXPERIMENTAL / PROVISIONAL",
            "note": "Advisory-only; Phase 4 pending. Not wired to Brain/Operations.",
        } if self.role == ROLE_INSPECTION else None

        # Cam 2 QR state (never used on Cam 1)
        self.show_qr = self.role == ROLE_QR
        self._sim_qr_payload = "P001|HN"

        self.fps = 0.0
        self.infer_ms = 0.0
        self.resolution = None
        self.detections = []
        self.qr_results = []
        self.last_qr = ""
        self.error = ""

        self._latest_jpeg = None
        self._frame_seq = 0
        self._jpeg_encodes = 0
        self._frames_processed = 0
        self._synthetic_step = 0

    def _set_provenance(self, value):
        self.provenance = value
        if self._on_provenance_change is not None:
            self._on_provenance_change()

    def _ensure_detector(self):
        if self.role != ROLE_INSPECTION:
            raise ProtocolError("Cam 2 is fixed to QR-only and cannot load YOLO.")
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

    def configure(self, **kwargs):
        if "role" in kwargs or "pipeline" in kwargs:
            raise ProtocolError("Camera processing roles are fixed and cannot be reconfigured.")
        with self._lock:
            if self.role == ROLE_QR:
                if kwargs.get("use_yolo") is True:
                    raise ProtocolError("Cam 2 is fixed to QR-only and cannot enable YOLO.")
                for forbidden in ("model_path", "conf", "tracker", "patchcore"):
                    if forbidden in kwargs and kwargs[forbidden] is not None:
                        raise ProtocolError(f"Cam 2 is fixed to QR-only and rejects '{forbidden}'.")
                if "show_qr" in kwargs and kwargs["show_qr"] is not None:
                    self.show_qr = bool(kwargs["show_qr"])
                if "sim_qr_payload" in kwargs and kwargs["sim_qr_payload"] is not None:
                    self._sim_qr_payload = str(kwargs["sim_qr_payload"])
            else:
                if kwargs.get("show_qr") is True:
                    raise ProtocolError("Cam 1 is fixed to Parcel Inspection (no QR).")
                if "sim_qr_payload" in kwargs and kwargs["sim_qr_payload"] is not None:
                    raise ProtocolError("Cam 1 is fixed to Parcel Inspection and rejects 'sim_qr_payload'.")
                if "conf" in kwargs and kwargs["conf"] is not None:
                    self.conf = clamp_conf(kwargs["conf"])
                if "model_path" in kwargs and kwargs["model_path"] is not None and kwargs["model_path"] != self.model_path:
                    self.model_path = str(kwargs["model_path"])
                    self._detector = None
                if "use_yolo" in kwargs and kwargs["use_yolo"] is not None:
                    self.use_yolo = bool(kwargs["use_yolo"])
                    if self.use_yolo:
                        self._ensure_detector()
                    else:
                        self.model_label = "Idle (YOLO disabled)"
                if "tracker" in kwargs and kwargs["tracker"] is not None:
                    if not isinstance(kwargs["tracker"], dict):
                        raise ProtocolError("Tracker config must be an object.")
                    try:
                        self.tracker.configure(**kwargs["tracker"])
                    except (TypeError, ValueError) as exc:
                        raise ProtocolError(str(exc)) from exc
                    self.track_state = self.tracker.snapshot()
            if "mirror" in kwargs and kwargs["mirror"] is not None:
                self.mirror = bool(kwargs["mirror"])
            if "requested" in kwargs and isinstance(kwargs["requested"], dict):
                req = kwargs["requested"]
                if req.get("width"):
                    self.requested_config["width"] = int(req["width"])
                if req.get("height"):
                    self.requested_config["height"] = int(req["height"])
                if req.get("fps") is not None:
                    self.requested_config["fps"] = float(req["fps"])
                if "fourcc" in req and req["fourcc"] is not None:
                    self.requested_config["fourcc"] = str(req["fourcc"]).upper()
                if "backend" in req and req["backend"] is not None:
                    self.requested_config["backend"] = str(req["backend"]).lower()
            return self.status()

    def start(self, kind="synthetic", value=None, width=1280, height=720, fps=30, fourcc=None, backend=None):
        if kind not in ("synthetic", "folder", "cam"):
            raise ProtocolError("Vision source must be 'synthetic', 'folder', or 'cam'.")
        self.stop()
        with self._lock:
            self.error = ""
            self.requested_config = {
                "width": int(width or 0),
                "height": int(height or 0),
                "fps": float(fps or 0.0),
                "fourcc": str(fourcc or "").upper(),
                "backend": str(backend or "").lower(),
            }
            if kind == "folder":
                folder = Path(value) if value else (self.root_dir / "dataset" / "raw" / "box")
                if not folder.is_absolute():
                    folder = self.root_dir / folder
                ok = self._frame_source.start(
                    "folder", str(folder),
                    width=self.requested_config["width"],
                    height=self.requested_config["height"],
                    fps=self.requested_config["fps"],
                    fourcc=self.requested_config["fourcc"] or None,
                    backend=self.requested_config["backend"] or None,
                )
                if not ok:
                    raise ProtocolError(self._frame_source.error or "No images found in folder.")
                self.source_value = str(folder)
                self.negotiated_config = self._frame_source.metrics()["negotiated"]
                self._set_provenance(Provenance.SIMULATED)
            elif kind == "cam":
                try:
                    idx = int(value if value is not None else 0)
                except (TypeError, ValueError) as exc:
                    raise ProtocolError("Camera index must be an integer.") from exc
                ok = self._frame_source.start(
                    "cam", idx,
                    width=self.requested_config["width"],
                    height=self.requested_config["height"],
                    fps=self.requested_config["fps"],
                    fourcc=self.requested_config["fourcc"] or None,
                    backend=self.requested_config["backend"] or None,
                )
                if not ok:
                    raise ProtocolError(self._frame_source.error or f"Could not open camera {idx}.")
                self.source_value = idx
                self.negotiated_config = self._frame_source.metrics()["negotiated"]
                self._set_provenance(Provenance.REAL)
            else:
                self.source_value = self._sim_qr_payload if self.role == ROLE_QR else "moving_parcel"
                self.negotiated_config = {
                    "width": 640,
                    "height": 480,
                    "fps": round(1.0 / 0.15, 2),
                    "fourcc": "SYN",
                    "backend": "synthetic",
                }
                self._set_provenance(Provenance.SIMULATED)

            if self.tracker is not None:
                self.tracker.reset()
                self.track_state = self.tracker.snapshot()

            self.source_kind = kind
            self.running = True
            self._stop_event.clear()
            self.step_frame()
            self._thread = Thread(target=self._loop, daemon=True, name=f"vision-{self.slot_id}")
            self._thread.start()
            return self.status()

    def stop(self):
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self.running = False
            self._frame_cond.notify_all()
        if thread is not None:
            thread.join(timeout=1.5)
        with self._lock:
            self._frame_source.stop()
            self.source_kind = None
            self.source_value = None
            self.fps = 0.0
            self._set_provenance(Provenance.DISCONNECTED)
            self._frame_cond.notify_all()
            return self.status()

    def notify_stop(self):
        with self._lock:
            self._frame_cond.notify_all()

    def _loop(self):
        while not self._stop_event.wait(0.15):
            try:
                self.step_frame()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.error = str(exc)

    def _read_raw_frame(self):
        if self.source_kind == "synthetic":
            if self.role == ROLE_INSPECTION:
                frame = _make_synthetic_inspection_frame(self._synthetic_step)
                self._synthetic_step += 1
                return frame
            return _make_synthetic_parcel_frame(self._sim_qr_payload)
        if self.source_kind in ("folder", "cam"):
            for _ in range(15):
                _, frame = self._frame_source.latest()
                if frame is not None:
                    return frame
                time.sleep(0.02)
            return None
        if self.role == ROLE_INSPECTION:
            frame = _make_synthetic_inspection_frame(self._synthetic_step)
            self._synthetic_step += 1
            return frame
        return _make_synthetic_parcel_frame(self._sim_qr_payload)

    def step_frame(self):
        with self._lock:
            t0 = time.perf_counter()
            if self.source_kind is None:
                self.source_kind = "synthetic"
                self.source_value = self._sim_qr_payload if self.role == ROLE_QR else "moving_parcel"
                self._set_provenance(Provenance.SIMULATED)
            frame = self._read_raw_frame()
            if frame is None:
                return self.status()

            dets = []
            qrs = []
            parsed_qrs = []

            if self.role == ROLE_INSPECTION:
                # Cam 1: YOLO + StableBoxTracker only. Never runs QR.
                if self.use_yolo:
                    det = self._ensure_detector()
                    dets = det.detect_all(frame, self.conf)
                    self.infer_ms = round(float(getattr(det, "infer_ms", (time.perf_counter() - t0) * 1000)), 2)
                else:
                    self.infer_ms = round((time.perf_counter() - t0) * 1000, 2)
                self.track_state = self.tracker.update(dets)
                track_id = self.track_state.get("track_id")
                track_label = (
                    f"TRK#{track_id} {'LOCK' if self.track_state.get('locked') else 'TRACK'} "
                    f"f={self.track_state.get('consecutive_frames')} "
                    f"iou={self.track_state.get('last_iou'):.2f} "
                    f"d={self.track_state.get('last_center_disp_norm'):.2f}"
                    if track_id is not None else "TRK: none"
                )
                hud = f"CAM1 INSP | {self.provenance} | {self.infer_ms:.1f} ms | {track_label}"
                annotated = draw(frame, dets, [""] * len(dets), mirror=self.mirror, show_qr=False, hud=hud)
            else:
                # Cam 2: QR only. Never loads or runs YOLO/PatchCore.
                if self.show_qr:
                    txt, _ = decode_qr_with_bounds(frame)
                    if txt:
                        qrs.append(txt)
                self.infer_ms = round((time.perf_counter() - t0) * 1000, 2)
                origin_map = self.cfg.get("origin_to_zone", {})
                qr_host = self.cfg.get("inspection", {}).get("qr_hostname", "kiloarm.qd.je")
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
                hud = f"CAM2 QR | {self.provenance} | {self.infer_ms:.1f} ms | {'QR OK' if parsed_qrs else 'NO QR'}"
                annotated = draw(frame, [], [], mirror=self.mirror, show_qr=self.show_qr, hud=hud)

            # Encode JPEG exactly once per processed frame and broadcast to all MJPEG clients.
            ok_jpg, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if ok_jpg:
                self._latest_jpeg = buf.tobytes()
                self._jpeg_encodes += 1
                self._frame_seq += 1
                self._frame_cond.notify_all()

            self._frames_processed += 1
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

    def wait_for_frame(self, last_seq, timeout=0.5):
        """Wait for a newer pre-encoded JPEG frame without re-encoding."""
        with self._lock:
            if self._frame_seq == last_seq and self.running and not self._stop_event.is_set():
                self._frame_cond.wait(timeout=timeout)
            return self._frame_seq, self._latest_jpeg, self.running

    def _measured_metrics(self):
        src = self._frame_source.metrics()["measured"] if self.source_kind in ("folder", "cam") else {
            "fps": round(float(self.fps), 2),
            "capture_ms": 0.0,
            "frames_captured": int(self._frames_processed),
            "read_failures": 0,
            "seq": int(self._frame_seq),
        }
        return {
            "capture_fps": src["fps"],
            "capture_ms": src["capture_ms"],
            "frames_captured": src["frames_captured"],
            "read_failures": src["read_failures"],
            "process_fps": round(float(self.fps), 2),
            "infer_ms": round(float(self.infer_ms), 2),
            "frames_processed": int(self._frames_processed),
            "jpeg_encodes": int(self._jpeg_encodes),
            "frame_seq": int(self._frame_seq),
        }

    def status(self):
        with self._lock:
            if self.source_kind in ("folder", "cam"):
                neg = self._frame_source.metrics()["negotiated"]
                if neg["width"] or neg["height"]:
                    self.negotiated_config = neg
            return {
                "slot": self.slot_id,
                "role": self.role,
                "provenance": self.provenance,
                "running": self.running,
                "source_kind": self.source_kind,
                "source_value": self.source_value,
                "mirror": self.mirror,
                "use_yolo": self.use_yolo if self.role == ROLE_INSPECTION else False,
                "conf": self.conf if self.role == ROLE_INSPECTION else None,
                "model_path": self.model_path if self.role == ROLE_INSPECTION else None,
                "model_label": self.model_label,
                "show_qr": self.show_qr if self.role == ROLE_QR else False,
                "sim_qr_payload": self._sim_qr_payload if self.role == ROLE_QR else None,
                "fps": self.fps,
                "infer_ms": self.infer_ms,
                "resolution": self.resolution,
                "requested": dict(self.requested_config),
                "negotiated": dict(self.negotiated_config),
                "measured": self._measured_metrics(),
                "detections": list(self.detections),
                "tracker": dict(self.track_state) if self.track_state is not None else None,
                "patchcore": dict(self.patchcore) if self.patchcore is not None else None,
                "qr_results": list(self.qr_results),
                "last_qr": self.last_qr,
                "has_frame": self._latest_jpeg is not None,
                "stream_url": f"/api/vision/{self.slot_id}/stream.mjpg",
                "snapshot_url": f"/api/vision/{self.slot_id}/frame.jpg",
                "error": self.error,
            }


class VisionService:
    """Manages fixed-role Cam 1 (inspection) and Cam 2 (QR only) slots plus legacy aliases."""

    def __init__(self, arbiter, root_dir=None, cfg=None, detector_factory=None):
        self.arbiter = arbiter
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parents[2]
        self.cfg = cfg or load_config(self.root_dir / "config.yaml")
        self._detector_factory = detector_factory
        self._lock = RLock()
        self._scan_lock = RLock()

        self.slots = {
            SLOT_CAM1: CameraSlot(
                SLOT_CAM1,
                root_dir=self.root_dir,
                cfg=self.cfg,
                detector_factory=detector_factory,
                on_provenance_change=self._sync_arbiter_provenance,
            ),
            SLOT_CAM2: CameraSlot(
                SLOT_CAM2,
                root_dir=self.root_dir,
                cfg=self.cfg,
                detector_factory=None,  # Hard guarantee: Cam 2 never receives a detector factory
                on_provenance_change=self._sync_arbiter_provenance,
            ),
        }
        self._legacy_active_slot = SLOT_CAM2

        # Legacy direct attributes kept synchronized for backward compatibility
        self.running = False
        self.source_kind = None
        self.source_value = None
        self.resolution = None
        self.conf = 0.25
        self.show_qr = True
        self.mirror = False
        self.use_yolo = False
        self.model_path = self.slots[SLOT_CAM1].model_path
        self._sim_qr_payload = self.slots[SLOT_CAM2]._sim_qr_payload

    def _sync_arbiter_provenance(self):
        provs = {slot.provenance for slot in self.slots.values()}
        if Provenance.REAL in provs:
            self.arbiter.set_provenance("vision", Provenance.REAL)
        elif Provenance.SIMULATED in provs:
            self.arbiter.set_provenance("vision", Provenance.SIMULATED)
        else:
            self.arbiter.set_provenance("vision", Provenance.DISCONNECTED)

    def _active_cam_entries(self, exclude_slot=None):
        entries = {}
        with self._lock:
            for slot_id, slot in self.slots.items():
                if slot_id == exclude_slot:
                    continue
                if slot.running and slot.source_kind == "cam" and isinstance(slot.source_value, int):
                    entries[slot.source_value] = (slot_id, slot)
            # Support legacy tests that assign running/source_kind/source_value directly
            if self.running and self.source_kind == "cam" and isinstance(self.source_value, int):
                entries.setdefault(self.source_value, (None, None))
        return entries

    def get_slot(self, slot):
        return self.slots[_validate_slot_id(slot)]

    def scan_cameras(self):
        with self._scan_lock:
            active_entries = self._active_cam_entries()
            skip_indices = tuple(sorted(active_entries.keys()))
            probed = list(probe_cameras(skip_indices=skip_indices))
            for idx, (slot_id, slot) in active_entries.items():
                if slot is not None:
                    res = slot.resolution or "active"
                else:
                    res = self.resolution or "active"
                probed.append((idx, res))
            probed.sort(key=lambda item: item[0])
            return [{"index": idx, "resolution": res} for idx, res in probed]

    def scan_camera_capabilities(self):
        with self._scan_lock:
            active_entries = self._active_cam_entries()
            skip_indices = tuple(sorted(active_entries.keys()))
            caps = list(probe_camera_capabilities(skip_indices=skip_indices))
            for idx, (slot_id, slot) in active_entries.items():
                if slot is not None:
                    st = slot.status()
                    caps.append({
                        "index": idx,
                        "backend": st["negotiated"].get("backend") or "active",
                        "resolution": st["resolution"] or "active",
                        "active_slot": slot_id,
                        "default": st["negotiated"],
                        "supported_modes": [st["negotiated"]] if st["negotiated"].get("width") else [],
                        "requested": st["requested"],
                        "negotiated": st["negotiated"],
                        "measured": st["measured"],
                        "probe_results": [],
                    })
            caps.sort(key=lambda item: item["index"])
            return caps

    def list_models(self):
        models_dir = self.root_dir / "models"
        if models_dir.is_dir():
            found = sorted(f"models/{p.name}" for p in models_dir.glob("*.pt") if p.is_file())
            if found:
                return found
        return [self.slots[SLOT_CAM1].model_path]

    def _sync_legacy_mirror_attrs(self):
        active = self.slots[self._legacy_active_slot]
        self.running = active.running
        self.source_kind = active.source_kind
        self.source_value = active.source_value
        self.resolution = active.resolution
        self.conf = self.slots[SLOT_CAM1].conf
        self.use_yolo = self.slots[SLOT_CAM1].use_yolo
        self.model_path = self.slots[SLOT_CAM1].model_path
        self.show_qr = self.slots[SLOT_CAM2].show_qr
        self._sim_qr_payload = self.slots[SLOT_CAM2]._sim_qr_payload
        self.mirror = active.mirror

    def apply_saved_prefs(self, prefs):
        """Restore non-actuating vision preferences without opening cameras or loading YOLO."""
        if not isinstance(prefs, dict):
            return
        with self._lock:
            # Legacy flat fields
            if "conf" in prefs and prefs["conf"] is not None:
                self.slots[SLOT_CAM1].configure(conf=prefs["conf"])
            if "model_path" in prefs and prefs["model_path"]:
                self.slots[SLOT_CAM1].configure(model_path=prefs["model_path"])
            if "show_qr" in prefs and prefs["show_qr"] is not None:
                self.slots[SLOT_CAM2].configure(show_qr=prefs["show_qr"])
            if "mirror" in prefs and prefs["mirror"] is not None:
                self.slots[SLOT_CAM1].configure(mirror=prefs["mirror"])
                self.slots[SLOT_CAM2].configure(mirror=prefs["mirror"])
            if "sim_qr_payload" in prefs and prefs["sim_qr_payload"] is not None:
                self.slots[SLOT_CAM2].configure(sim_qr_payload=prefs["sim_qr_payload"])

            # Per-slot preferences (never auto-open camera or auto-load YOLO)
            c1 = prefs.get(SLOT_CAM1)
            if isinstance(c1, dict):
                patch = {}
                if "conf" in c1 and c1["conf"] is not None:
                    patch["conf"] = c1["conf"]
                if "model_path" in c1 and c1["model_path"]:
                    patch["model_path"] = c1["model_path"]
                if "mirror" in c1 and c1["mirror"] is not None:
                    patch["mirror"] = c1["mirror"]
                if isinstance(c1.get("tracker"), dict):
                    patch["tracker"] = c1["tracker"]
                req = {k: c1[k] for k in ("width", "height", "fps", "fourcc", "backend") if k in c1 and c1[k] is not None}
                if req:
                    patch["requested"] = req
                if patch:
                    self.slots[SLOT_CAM1].configure(**patch)

            c2 = prefs.get(SLOT_CAM2)
            if isinstance(c2, dict):
                patch = {}
                if "mirror" in c2 and c2["mirror"] is not None:
                    patch["mirror"] = c2["mirror"]
                if "sim_qr_payload" in c2 and c2["sim_qr_payload"] is not None:
                    patch["sim_qr_payload"] = c2["sim_qr_payload"]
                req = {k: c2[k] for k in ("width", "height", "fps", "fourcc", "backend") if k in c2 and c2[k] is not None}
                if req:
                    patch["requested"] = req
                if patch:
                    self.slots[SLOT_CAM2].configure(**patch)

            self._sync_legacy_mirror_attrs()

    def start_slot(self, slot, kind="synthetic", value=None, width=1280, height=720, fps=30, fourcc=None, backend=None):
        slot_id = _validate_slot_id(slot)
        if kind == "cam":
            try:
                idx = int(value if value is not None else 0)
            except (TypeError, ValueError) as exc:
                raise ProtocolError("Camera index must be an integer.") from exc
            other_active = self._active_cam_entries(exclude_slot=slot_id)
            if idx in other_active and other_active[idx][0] is not None:
                raise ProtocolError(f"Camera {idx} is already in use by {other_active[idx][0]}.")
            value = idx
        st = self.slots[slot_id].start(
            kind=kind, value=value, width=width, height=height, fps=fps, fourcc=fourcc, backend=backend
        )
        self._legacy_active_slot = slot_id
        self._sync_legacy_mirror_attrs()
        return st

    def stop_slot(self, slot=None):
        if slot is None:
            out = {sid: self.slots[sid].stop() for sid in VALID_SLOTS}
            self._sync_legacy_mirror_attrs()
            return {"slots": out}
        slot_id = _validate_slot_id(slot)
        st = self.slots[slot_id].stop()
        self._sync_legacy_mirror_attrs()
        return st

    def step_slot(self, slot):
        slot_id = _validate_slot_id(slot)
        st = self.slots[slot_id].step_frame()
        self._legacy_active_slot = slot_id
        self._sync_legacy_mirror_attrs()
        return st

    def configure_slot(self, slot, **kwargs):
        slot_id = _validate_slot_id(slot)
        st = self.slots[slot_id].configure(**kwargs)
        self._sync_legacy_mirror_attrs()
        return st

    def slot_status(self, slot):
        return self.slots[_validate_slot_id(slot)].status()

    def slots_status(self, mjpeg_stats=None):
        out = {
            "provenance": self.arbiter.provenance["vision"],
            "available_models": self.list_models(),
            "slots": {sid: self.slots[sid].status() for sid in VALID_SLOTS},
        }
        if mjpeg_stats is not None:
            out["mjpeg"] = mjpeg_stats
        return out

    # ---- Legacy single-camera aliases ----
    def configure(self, *, conf=None, show_qr=None, mirror=None, use_yolo=None, model_path=None, sim_qr_payload=None):
        with self._lock:
            cam1_kwargs = {}
            cam2_kwargs = {}
            if conf is not None:
                cam1_kwargs["conf"] = conf
            if model_path is not None:
                cam1_kwargs["model_path"] = model_path
            if use_yolo is not None:
                cam1_kwargs["use_yolo"] = use_yolo
            if show_qr is not None:
                cam2_kwargs["show_qr"] = show_qr
            if sim_qr_payload is not None:
                cam2_kwargs["sim_qr_payload"] = sim_qr_payload
            if mirror is not None:
                cam1_kwargs["mirror"] = mirror
                cam2_kwargs["mirror"] = mirror
            if cam1_kwargs:
                self.slots[SLOT_CAM1].configure(**cam1_kwargs)
            if cam2_kwargs:
                self.slots[SLOT_CAM2].configure(**cam2_kwargs)
            if use_yolo is not None:
                self._legacy_active_slot = SLOT_CAM1 if use_yolo else SLOT_CAM2
            self._sync_legacy_mirror_attrs()
            return self.status()

    def start(self, kind="synthetic", value=None, width=1280, height=720):
        slot_id = SLOT_CAM1 if self.slots[SLOT_CAM1].use_yolo else SLOT_CAM2
        self.start_slot(slot_id, kind=kind, value=value, width=width, height=height)
        return self.status()

    def stop(self):
        self.stop_slot(None)
        return self.status()

    def step_frame(self):
        self.step_slot(self._legacy_active_slot)
        return self.status()

    def latest_jpeg(self, slot=None):
        if slot is not None:
            return self.slots[_validate_slot_id(slot)].latest_jpeg()
        return self.slots[self._legacy_active_slot].latest_jpeg()

    def status(self, mjpeg_stats=None):
        with self._lock:
            active = self.slots[self._legacy_active_slot].status()
            cam1 = self.slots[SLOT_CAM1].status()
            cam2 = self.slots[SLOT_CAM2].status()
            out = {
                "provenance": self.arbiter.provenance["vision"],
                "running": active["running"],
                "source_kind": active["source_kind"],
                "source_value": active["source_value"],
                "conf": cam1["conf"],
                "show_qr": cam2["show_qr"],
                "mirror": active["mirror"],
                "use_yolo": cam1["use_yolo"],
                "model_path": cam1["model_path"],
                "model_label": active["model_label"],
                "available_models": self.list_models(),
                "fps": active["fps"],
                "infer_ms": active["infer_ms"],
                "resolution": active["resolution"],
                "detections": list(cam1["detections"] if self._legacy_active_slot == SLOT_CAM1 else active["detections"]),
                "qr_results": list(cam2["qr_results"]),
                "last_qr": cam2["last_qr"],
                "has_frame": active["has_frame"],
                "error": active["error"],
                "slots": {SLOT_CAM1: cam1, SLOT_CAM2: cam2},
            }
            if mjpeg_stats is not None:
                out["mjpeg"] = mjpeg_stats
            return out
