"""Fixed-role dual-camera Vision & QR service for Unified HMI.

Roles are intentionally fixed by hardware slot (no generic pipeline config):
- cam1 (parcel_inspection): YOLO + StableBoxTracker + advisory-only PatchCore (EXPERIMENTAL / PROVISIONAL). No QR.
- cam2 (qr_scanner): QR decoding only. Never runs YOLO or PatchCore.
"""

from collections import deque
from dataclasses import dataclass, field
import gc
import json
from pathlib import Path, PurePosixPath
import sys
from threading import Condition, Event, Lock, RLock, Thread
import time

import cv2
import numpy as np

from comms.mentor_session import ProtocolError
from config import load_config
from qr.decoder import decode_qr_with_bounds, parse_payload, zone_for_origin
from qr.dynamic import classify_payload
from qr.staged_decoder import (
    DEFAULT_COOLDOWN_S,
    DEFAULT_TIME_BUDGET_MS,
    QR_ATTEMPT_LIMIT,
    QUALITY_GOOD,
    STATUS_INVALID_PAYLOAD,
    STATUS_NOT_FOUND,
    STATUS_VALID,
    StagedQRDecoder,
    assess_image_quality,
)
from tools.live_core import FrameSource, clamp_conf, draw, probe_camera_capabilities, probe_cameras
from tools.patchcore_dataset import extract_square_crop
from tools.unified_hmi.arbiter import Provenance
from tools.unified_hmi.camera_registry import CameraRegistry
from tools.unified_hmi.stable_tracker import StableBoxTracker


SLOT_CAM1 = "cam1"
_clock_ns = time.perf_counter_ns
SLOT_CAM2 = "cam2"
VALID_SLOTS = (SLOT_CAM1, SLOT_CAM2)
ROLE_INSPECTION = "parcel_inspection"
ROLE_QR = "qr_scanner"
FIXED_SLOT_ROLES = {
    SLOT_CAM1: ROLE_INSPECTION,
    SLOT_CAM2: ROLE_QR,
}

DEFAULT_PATCHCORE_MODEL = "models/patchcore/patchcore_shared_v1.pt"
DEFAULT_PATCHCORE_META = "models/patchcore/patchcore_shared_v1_meta.json"
PATCHCORE_MARGIN_RATIO = 0.08
PATCHCORE_OUT_SIZE = 256
VALID_MODEL_STATES = ("UNLOADED", "LOADING", "READY", "ERROR")
VALID_PC_GATE_MODES = ("stable_once", "every_locked", "manual")
VALID_PC_THRESHOLD_KEYS = ("max_f1", "fpr_cap_5pct", "youden_j", "custom")

DEFAULT_PREVIEW_FPS_LIMIT = 30.0
DEFAULT_QR_PROCESS_FPS_LIMIT = 10.0
DEFAULT_QR_TIME_BUDGET_MS = DEFAULT_TIME_BUDGET_MS
DEFAULT_QR_COOLDOWN_S = DEFAULT_COOLDOWN_S
DEFAULT_RESULT_TTL_MS = 500.0
DEFAULT_MAX_RESULT_SEQ_LAG = 15
_SYNTHETIC_QR_CACHE = {}
_SYNTHETIC_QR_CACHE_MAX = 16


class _RollingRate:
    """Thread-caller-locked monotonic sliding-window FPS estimator."""

    def __init__(self, maxlen=120, window_s=2.0):
        self._window_ns = int(window_s * 1e9)
        self._ts = deque(maxlen=maxlen)

    def clear(self):
        self._ts.clear()

    def record(self, ts_ns=None):
        self._ts.append(_clock_ns() if ts_ns is None else int(ts_ns))

    def fps(self, now_ns=None):
        if len(self._ts) < 2:
            return 0.0
        now = _clock_ns() if now_ns is None else int(now_ns)
        cutoff = now - self._window_ns
        window = [t for t in self._ts if t >= cutoff]
        if len(window) < 2:
            return 0.0
        span_ns = window[-1] - window[0]
        if span_ns <= 0:
            return 0.0
        return round((len(window) - 1) / (span_ns / 1e9), 2)


class _RollingLatency:
    """Bounded latency tracker reporting last, mean, p95, and max in ms."""

    def __init__(self, maxlen=300):
        self._samples = deque(maxlen=maxlen)

    def clear(self):
        self._samples.clear()

    def record(self, ms):
        val = max(0.0, float(ms))
        self._samples.append(val)

    def last(self):
        return round(float(self._samples[-1]), 2) if self._samples else 0.0

    def summary(self):
        if not self._samples:
            return {"last": 0.0, "mean": 0.0, "p95": 0.0, "max": 0.0}
        arr = np.asarray(self._samples, dtype=np.float64)
        return {
            "last": round(float(arr[-1]), 2),
            "mean": round(float(arr.mean()), 2),
            "p95": round(float(np.percentile(arr, 95)), 2),
            "max": round(float(arr.max()), 2),
        }


@dataclass(frozen=True)
class CapturedFrame:
    session_id: int
    frame_seq: int
    captured_ns: int
    capture_ms: float
    frame: np.ndarray


@dataclass
class InferenceResult:
    camera_id: str
    camera_session_id: int
    frame_seq: int
    captured_ns: int
    published_ns: int
    infer_ms: float
    detections: list = field(default_factory=list)
    track_id: int | None = None
    box_id: int | None = None
    track_state: dict | None = None
    qr_results: list = field(default_factory=list)
    qr_meta: dict | None = None


def _release_gpu_memory():
    """Collect unused tensors and release cached CUDA memory when torch is loaded."""
    gc.collect()
    torch_mod = sys.modules.get("torch")
    if torch_mod is not None:
        try:
            if torch_mod.cuda.is_available():
                torch_mod.cuda.empty_cache()
        except Exception:
            pass


def _safe_rel_model_path(raw, *, exts=(".pt",)):
    if not isinstance(raw, str) or not raw.strip():
        raise ProtocolError("Model path must be a non-empty relative path.")
    norm = raw.strip().replace("\\", "/")
    posix = PurePosixPath(norm)
    if posix.is_absolute() or ".." in posix.parts or posix.suffix.lower() not in exts:
        allowed = ", ".join(exts)
        raise ProtocolError(f"Model path must be a safe relative path ({allowed}) without '..'.")
    return norm


def _make_synthetic_parcel_frame(qr_payload="P001|HN", step_idx=0):
    """Build a deterministic BGR test image with a scannable QR code (Cam 2).

    Caches the QR-rendered base image per payload so capture stays at full 30 FPS
    without re-encoding the QR matrix every frame; a small marker outside the QR
    quiet zone advances per frame so preview updates are visually distinct.
    """
    base = _SYNTHETIC_QR_CACHE.get(qr_payload)
    if base is None:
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
        if len(_SYNTHETIC_QR_CACHE) >= _SYNTHETIC_QR_CACHE_MAX:
            _SYNTHETIC_QR_CACHE.pop(next(iter(_SYNTHETIC_QR_CACHE)))
        _SYNTHETIC_QR_CACHE[qr_payload] = img
        base = img
    frame = base.copy()
    bar_x = 16 + (int(step_idx) * 14) % 100
    cv2.rectangle(frame, (12, 456), (128, 468), (52, 56, 62), -1)
    cv2.rectangle(frame, (bar_x, 456), (bar_x + 12, 468), (31, 157, 143), -1)
    return frame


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


def _parse_patchcore_meta(meta_path):
    """Extract numeric threshold entries and policy metadata from a PatchCore meta JSON."""
    if not meta_path.is_file():
        return None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    thrs_raw = raw.get("thresholds") if isinstance(raw.get("thresholds"), dict) else {}
    thresholds = {}
    for key, val in thrs_raw.items():
        if isinstance(val, dict) and isinstance(val.get("threshold"), (int, float)):
            thresholds[key] = float(val["threshold"])
    return {
        "model_version": str(raw.get("model_version", meta_path.stem)),
        "status": str(raw.get("status", "experimental")),
        "provisional_thresholds": bool(raw.get("provisional_thresholds", True)),
        "input_size": int(raw.get("input_size", PATCHCORE_OUT_SIZE)),
        "crop_policy": raw.get("crop_policy") if isinstance(raw.get("crop_policy"), dict) else {
            "margin_ratio": PATCHCORE_MARGIN_RATIO,
            "out_size": PATCHCORE_OUT_SIZE,
            "pad": "square_black",
        },
        "thresholds": thresholds,
    }


def _meta_path_for_model(model_path):
    p = Path(model_path)
    return p.with_name(f"{p.stem}_meta.json").as_posix()


def _default_yolo_model_path(root_dir, cfg):
    preferred = Path(root_dir) / "models" / "best_v2.pt"
    if preferred.is_file():
        return "models/best_v2.pt"
    return cfg.get("yolo", {}).get("weights", "models/best.pt")


def _draw_compact_hud_pill(img, text):
    """Draw a compact semi-transparent dark charcoal HUD pill on the preview copy only."""
    if img is None or img.size == 0 or not text:
        return img
    h, w = img.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = max(0.42, min(0.60, w / 2200.0))
    (tw, th), base = cv2.getTextSize(text, font, scale, 1)
    pad_x, pad_y = 8, 5
    x1, y1 = 8, 8
    x2 = min(w - 8, x1 + tw + pad_x * 2)
    y2 = min(h - 8, y1 + th + base + pad_y * 2)
    if x2 <= x1 + 4 or y2 <= y1 + 4:
        return img
    roi = img[y1:y2, x1:x2]
    bg = np.full_like(roi, (18, 20, 24))
    cv2.addWeighted(bg, 0.76, roi, 0.24, 0.0, roi)
    cv2.rectangle(img, (x1, y1), (x2 - 1, y2 - 1), (56, 62, 72), 1)
    text_y = min(y2 - pad_y - base, y1 + pad_y + th)
    cv2.putText(img, text, (x1 + pad_x, text_y), font, scale, (235, 240, 245), 1, cv2.LINE_AA)
    return img


def _select_primary_detection(dets, track_state):
    """Choose detection matching the active track box, else highest confidence."""
    if not dets:
        return None
    tbox = track_state.get("box") if isinstance(track_state, dict) else None
    if tbox is not None:
        tcx, tcy = float(tbox["cx"]), float(tbox["cy"])
        return min(dets, key=lambda d: (d.cx - tcx) ** 2 + (d.cy - tcy) ** 2)
    return max(dets, key=lambda d: d.conf)


class CameraSlot:
    """Single fixed-role camera slot with encode-once JPEG broadcast."""

    def __init__(
        self,
        slot_id,
        *,
        root_dir,
        cfg,
        detector_factory=None,
        patchcore_factory=None,
        qr_decoder=None,
        gpu_lock=None,
        on_provenance_change=None,
    ):
        self.slot_id = _validate_slot_id(slot_id)
        self.role = FIXED_SLOT_ROLES[self.slot_id]
        self.root_dir = Path(root_dir)
        self.cfg = cfg
        # Hard guarantee: Cam 2 never receives a detector factory, PatchCore factory, or GPU lock.
        self._detector_factory = detector_factory if self.role == ROLE_INSPECTION else None
        self._patchcore_factory = patchcore_factory if self.role == ROLE_INSPECTION else None
        self._gpu_lock = (gpu_lock if gpu_lock is not None else Lock()) if self.role == ROLE_INSPECTION else None
        # Hard guarantee: Cam 1 never receives a QR decoder.
        self._custom_qr_decoder = qr_decoder if self.role == ROLE_QR else None
        self._qr_decoder = (qr_decoder if qr_decoder is not None else decode_qr_with_bounds) if self.role == ROLE_QR else None
        self._on_provenance_change = on_provenance_change

        # Lock hierarchy invariant: NEVER nest _lock and _slot_lock, and NEVER hold either during inference/encode.
        self._lock = RLock()
        self._frame_cond = Condition(self._lock)
        self._slot_lock = Lock()
        self._preview_cond = Condition(self._slot_lock)
        self._infer_cond = Condition(self._slot_lock)
        self._stop_event = Event()
        self._capture_thread = None
        self._preview_thread = None
        self._infer_thread = None
        self._frame_source = FrameSource()

        # Bounded latest-frame slots (capacity 1 each)
        self._latest_for_preview = None
        self._latest_for_infer = None
        self._preview_dropped_slot = 0
        self._preview_rate_limited_slot = 0
        self._inference_skipped_slot = 0

        self.running = False
        self.provenance = Provenance.DISCONNECTED
        self.source_kind = None   # "synthetic" | "folder" | "cam"
        self.source_value = None
        self.device_id = None
        self.device_name = None
        self.mirror = False
        self.requested_config = {"width": 1280, "height": 720, "fps": 30.0, "fourcc": "", "backend": ""}
        self.negotiated_config = {"width": 0, "height": 0, "fps": 0.0, "fourcc": "", "backend": ""}
        self.preview_fps_limit = DEFAULT_PREVIEW_FPS_LIMIT
        self.result_ttl_ms = DEFAULT_RESULT_TTL_MS
        self.max_result_seq_lag = DEFAULT_MAX_RESULT_SEQ_LAG

        # Session & sequence tags
        self._session_id = 0
        self._capture_seq = 0
        self._latest_result = None
        self._last_rejected_result_key = None

        # Cam 1 inspection state (never used on Cam 2)
        self.use_yolo = False
        self.yolo_state = "UNLOADED"
        self.yolo_error = ""
        self._yolo_gen = 0
        self._yolo_loader_thread = None
        self.conf = 0.25
        self.model_path = _default_yolo_model_path(self.root_dir, self.cfg) if self.role == ROLE_INSPECTION else None
        self.model_label = "Idle (YOLO not loaded)" if self.role == ROLE_INSPECTION else "QR-only (no YOLO)"
        self._detector = None
        self.tracker = StableBoxTracker() if self.role == ROLE_INSPECTION else None
        self.track_state = self.tracker.snapshot() if self.tracker is not None else None

        # Cam 1 PatchCore state (advisory-only; never used on Cam 2)
        self._pc_inferencer = None
        self._pc_gen = 0
        self._pc_loader_thread = None
        self._pc_inspecting_token = 0
        self._pc_inspecting_active = False
        self._pc_inspecting_session_id = None
        self._pc_inspecting_track_id = None
        self._latest_heatmap_jpeg = None
        self._heatmap_seq = 0
        self._last_raw_frame = None
        self._last_dets = []
        if self.role == ROLE_INSPECTION:
            meta_info = _parse_patchcore_meta(self.root_dir / DEFAULT_PATCHCORE_META) or {}
            init_thrs = dict(meta_info.get("thresholds") or {})
            self.patchcore = {
                "enabled": False,
                "state": "UNLOADED",
                "error": "",
                "model_path": DEFAULT_PATCHCORE_MODEL,
                "meta_path": DEFAULT_PATCHCORE_META,
                "model_version": meta_info.get("model_version", "patchcore_shared_v1"),
                "badge": "EXPERIMENTAL / PROVISIONAL",
                "experimental": True,
                "provisional_thresholds": bool(meta_info.get("provisional_thresholds", True)),
                "advisory_only": True,
                "note": "Advisory-only visual inspection; not wired to Brain, Operations, or actuation.",
                "threshold_key": "max_f1",
                "custom_threshold": None,
                "available_thresholds": init_thrs,
                "threshold_value": init_thrs.get("max_f1"),
                "gate_mode": "stable_once",
                "crop_policy": {
                    "margin_ratio": PATCHCORE_MARGIN_RATIO,
                    "out_size": PATCHCORE_OUT_SIZE,
                    "pad": "square_black",
                },
                "score": None,
                "is_anomaly": None,
                "verdict": "IDLE",
                "inspecting": False,
                "result_age_ms": None,
                "infer_ms": 0.0,
                "inspected_track_id": None,
                "box_id": None,
                "camera_id": SLOT_CAM1,
                "camera_session_id": 0,
                "frame_seq": None,
                "captured_ns": None,
                "published_ns": None,
                "crop_status": "none",
                "inspections_count": 0,
                "has_heatmap": False,
                "heatmap_seq": 0,
                "heatmap_url": "/api/vision/cam1/patchcore/heatmap.jpg",
            }
        else:
            self.patchcore = None

        # Cam 2 QR state (never used on Cam 1)
        self.show_qr = self.role == ROLE_QR
        self._sim_qr_payload = "P001|HN"
        self.qr_process_fps_limit = DEFAULT_QR_PROCESS_FPS_LIMIT if self.role == ROLE_QR else None
        self.qr_time_budget_ms = DEFAULT_QR_TIME_BUDGET_MS if self.role == ROLE_QR else None
        self.qr_cooldown_s = DEFAULT_QR_COOLDOWN_S if self.role == ROLE_QR else None
        self._qr_parcel_boundary_id = "default"
        self._qr_budget_overruns = 0
        self._qr_rate_limited_slot = 0
        self._qr_cooldown_suppressed = 0
        self._qr_max_backlog_depth = 0
        self._last_qr_infer_ns = 0
        if self.role == ROLE_QR:
            qr_host = self.cfg.get("inspection", {}).get("qr_hostname", "kiloarm.qd.je")
            origin_map = self.cfg.get("origin_to_zone", {})
            self._staged_qr = StagedQRDecoder(
                hostname=qr_host,
                origin_to_zone=origin_map,
                mode="both",
                time_budget_ms=self.qr_time_budget_ms,
                duplicate_cooldown_s=self.qr_cooldown_s,
            )
            self.qr_meta = {
                "status": STATUS_NOT_FOUND,
                "method": "none",
                "stage": "idle",
                "latency_ms": 0.0,
                "quality": QUALITY_GOOD,
                "sharpness_score": 0.0,
                "contrast_score": 0.0,
                "budget_ms": float(self.qr_time_budget_ms),
                "budget_exceeded": False,
                "cooldown_suppressed": False,
                "frame_seq": 0,
                "camera_session_id": 0,
                "parcel_boundary_id": self._qr_parcel_boundary_id,
                "frame_id": "",
                "backend_attempt_count": 0,
                "attempt_limit": QR_ATTEMPT_LIMIT,
                "recovered_from_prior_frame": False,
                "decoded_on_current_frame": False,
                "profile": "legacy",
                "server_verified": True,
            }
        else:
            self._staged_qr = None
            self.qr_meta = None

        # Real monotonic metrics (no fake 1000/infer_ms FPS)
        self.fps = 0.0
        self.infer_ms = 0.0
        self.resolution = None
        self.detections = []
        self.qr_results = []
        self._last_valid_qr = None
        self._qr_budget_overruns = 0
        self._qr_rate_limited_slot = 0
        self._qr_cooldown_suppressed = 0
        self._qr_max_backlog_depth = 0
        self._last_qr_infer_ns = 0
        if self._staged_qr is not None:
            self._staged_qr.reset(session_id=self._session_id, parcel_boundary_id=self._qr_parcel_boundary_id)
        if self.qr_meta is not None:
            self.qr_meta = {
                "status": STATUS_NOT_FOUND,
                "method": "none",
                "stage": "idle",
                "latency_ms": 0.0,
                "quality": QUALITY_GOOD,
                "sharpness_score": 0.0,
                "contrast_score": 0.0,
                "budget_ms": float(self.qr_time_budget_ms or DEFAULT_QR_TIME_BUDGET_MS),
                "budget_exceeded": False,
                "cooldown_suppressed": False,
                "frame_seq": 0,
                "camera_session_id": int(self._session_id),
                "parcel_boundary_id": self._qr_parcel_boundary_id,
                "frame_id": "",
                "backend_attempt_count": 0,
                "attempt_limit": QR_ATTEMPT_LIMIT,
                "recovered_from_prior_frame": False,
                "decoded_on_current_frame": False,
                "profile": "legacy",
                "server_verified": True,
            }
        self.last_qr = ""
        self.error = ""

        self._capture_rate = _RollingRate()
        self._preview_rate = _RollingRate()
        self._process_rate = _RollingRate()
        self._capture_latency = _RollingLatency()
        self._preview_encode_latency = _RollingLatency()
        self._infer_latency = _RollingLatency()
        self._frame_age_stats = _RollingLatency()

        self._latest_jpeg = None
        self._frame_seq = 0
        self._jpeg_encodes = 0
        self._preview_frames = 0
        self._frames_captured = 0
        self._capture_failures = 0
        self._frames_processed = 0
        self._stale_results_dropped = 0
        self._stale_drop_reasons = {"ttl": 0, "session": 0, "frame_seq": 0, "track_id": 0}
        self._synthetic_step = 0

    def _set_provenance(self, value):
        self.provenance = value
        if self._on_provenance_change is not None:
            self._on_provenance_change()

    # ---- Cam 1 async YOLO load / unload ----
    def _resolve_model_file(self, rel_path, exts=(".pt",)):
        norm = _safe_rel_model_path(rel_path, exts=exts)
        abs_path = Path(norm)
        if not abs_path.is_absolute():
            abs_path = self.root_dir / abs_path
        return norm, abs_path

    def _start_yolo_load(self, wait_grace_s=0.05):
        if self.role != ROLE_INSPECTION:
            raise ProtocolError("Cam 2 is fixed to QR-only and cannot load YOLO.")
        norm, abs_path = self._resolve_model_file(self.model_path, exts=(".pt",))
        if self._detector_factory is None and not abs_path.is_file():
            with self._lock:
                self._yolo_gen += 1
                self._detector = None
                self.use_yolo = False
                self.yolo_state = "ERROR"
                self.yolo_error = f"YOLO weights not found: {norm}"
                self.model_label = f"Error: {self.yolo_error}"
            raise ProtocolError(self.yolo_error)

        with self._lock:
            self._yolo_gen += 1
            gen = self._yolo_gen
            self.model_path = norm
            self.use_yolo = True
            self.yolo_state = "LOADING"
            self.yolo_error = ""
            self.model_label = f"Loading {norm}..."
            old_det = self._detector
            self._detector = None
            factory = self._detector_factory
            yolo_cfg = dict(self.cfg.get("yolo", {}))

        def _worker():
            new_det = None
            try:
                if old_det is not None:
                    with self._gpu_lock:
                        _release_gpu_memory()
                with self._gpu_lock:
                    if factory is not None:
                        new_det = factory(norm)
                    else:
                        from vision.detector import YoloDetector  # Lazy import so startup/tests avoid ultralytics

                        new_det = YoloDetector(
                            str(abs_path),
                            device=yolo_cfg.get("device", "auto"),
                            half=yolo_cfg.get("half", True),
                        )
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    if gen == self._yolo_gen:
                        self._detector = None
                        self.use_yolo = False
                        self.yolo_state = "ERROR"
                        self.yolo_error = str(exc)
                        self.model_label = f"Error: {exc}"
                return

            discard = False
            with self._lock:
                if gen != self._yolo_gen or not self.use_yolo:
                    discard = True
                else:
                    self._detector = new_det
                    self.yolo_state = "READY"
                    self.yolo_error = ""
                    self.model_label = getattr(new_det, "label", Path(norm).name)
            if discard:
                del new_det
                with self._gpu_lock:
                    _release_gpu_memory()

        thread = Thread(target=_worker, daemon=True, name="yolo-loader-cam1")
        with self._lock:
            self._yolo_loader_thread = thread
        thread.start()
        if wait_grace_s and wait_grace_s > 0:
            thread.join(timeout=wait_grace_s)

    def unload_yolo(self):
        if self.role != ROLE_INSPECTION:
            return
        with self._lock:
            self._yolo_gen += 1
            old_det = self._detector
            self._detector = None
            self.use_yolo = False
            self.yolo_state = "UNLOADED"
            self.yolo_error = ""
            self.model_label = "Idle (YOLO not loaded)"
            self.detections = []
            self._last_dets = []
            if self.tracker is not None:
                self.tracker.reset()
                self.track_state = self.tracker.snapshot()
        if old_det is not None:
            del old_det
            with self._gpu_lock:
                _release_gpu_memory()

    # ---- Cam 1 async PatchCore load / unload ----
    def _resolve_pc_threshold_value(self, pc_dict):
        key = pc_dict.get("threshold_key", "max_f1")
        if key == "custom":
            val = pc_dict.get("custom_threshold")
            return float(val) if val is not None else None
        thrs = pc_dict.get("available_thresholds") or {}
        if key in thrs:
            return float(thrs[key])
        return None

    def _recompute_pc_verdict_locked(self):
        pc = self.patchcore
        if pc is None:
            return
        thr = self._resolve_pc_threshold_value(pc)
        pc["threshold_value"] = thr
        if pc["score"] is not None and thr is not None:
            is_anom = bool(float(pc["score"]) >= float(thr))
            pc["is_anomaly"] = is_anom
            pc["verdict"] = "ANOMALY" if is_anom else "NORMAL"

    def _start_patchcore_load(self, wait_grace_s=0.05):
        if self.role != ROLE_INSPECTION:
            raise ProtocolError("Cam 2 is fixed to QR-only and cannot load PatchCore.")
        with self._lock:
            model_rel = self.patchcore["model_path"]
        norm, abs_model = self._resolve_model_file(model_rel, exts=(".pt", ".onnx"))
        meta_rel = _meta_path_for_model(norm)
        abs_meta = self.root_dir / meta_rel

        if self._patchcore_factory is None:
            if not abs_model.is_file():
                with self._lock:
                    self._pc_gen += 1
                    self._pc_inferencer = None
                    self.patchcore["enabled"] = False
                    self.patchcore["state"] = "ERROR"
                    self.patchcore["error"] = f"PatchCore model not found: {norm}"
                    self.patchcore["verdict"] = "ERROR"
                raise ProtocolError(self.patchcore["error"])
            if not abs_meta.is_file():
                with self._lock:
                    self._pc_gen += 1
                    self._pc_inferencer = None
                    self.patchcore["enabled"] = False
                    self.patchcore["state"] = "ERROR"
                    self.patchcore["error"] = f"PatchCore metadata not found: {meta_rel}"
                    self.patchcore["verdict"] = "ERROR"
                raise ProtocolError(self.patchcore["error"])

        meta_info = _parse_patchcore_meta(abs_meta) or {}
        with self._lock:
            self._pc_gen += 1
            gen = self._pc_gen
            self.patchcore["model_path"] = norm
            self.patchcore["meta_path"] = meta_rel
            if meta_info:
                self.patchcore["model_version"] = meta_info["model_version"]
                self.patchcore["available_thresholds"] = dict(meta_info["thresholds"])
                self.patchcore["provisional_thresholds"] = bool(meta_info["provisional_thresholds"])
                self._recompute_pc_verdict_locked()
            self.patchcore["enabled"] = True
            self.patchcore["state"] = "LOADING"
            self.patchcore["error"] = ""
            old_inf = self._pc_inferencer
            self._pc_inferencer = None
            factory = self._patchcore_factory
            device = self.cfg.get("yolo", {}).get("device", "auto")

        def _worker():
            new_inf = None
            try:
                if old_inf is not None:
                    with self._gpu_lock:
                        _release_gpu_memory()
                with self._gpu_lock:
                    if factory is not None:
                        new_inf = factory(norm, meta_rel)
                    else:
                        from inspection.patchcore_infer import StandalonePatchCoreInferencer  # Zero anomalib import

                        new_inf = StandalonePatchCoreInferencer(abs_model, abs_meta, device=device)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    if gen == self._pc_gen:
                        self._pc_inferencer = None
                        self.patchcore["enabled"] = False
                        self.patchcore["state"] = "ERROR"
                        self.patchcore["error"] = str(exc)
                        self.patchcore["verdict"] = "ERROR"
                return

            discard = False
            with self._lock:
                if gen != self._pc_gen or not self.patchcore["enabled"]:
                    discard = True
                else:
                    self._pc_inferencer = new_inf
                    self.patchcore["state"] = "READY"
                    self.patchcore["error"] = ""
                    # Sync thresholds from loaded inferencer metadata when available
                    inf_meta = getattr(new_inf, "meta", None) or {}
                    thrs_raw = inf_meta.get("thresholds") if isinstance(inf_meta.get("thresholds"), dict) else {}
                    parsed_thrs = {
                        k: float(v["threshold"])
                        for k, v in thrs_raw.items()
                        if isinstance(v, dict) and isinstance(v.get("threshold"), (int, float))
                    }
                    if parsed_thrs:
                        self.patchcore["available_thresholds"] = parsed_thrs
                    if "model_version" in inf_meta:
                        self.patchcore["model_version"] = str(inf_meta["model_version"])
                    self.patchcore["provisional_thresholds"] = bool(getattr(new_inf, "provisional", True))
                    self._recompute_pc_verdict_locked()
            if discard:
                del new_inf
                with self._gpu_lock:
                    _release_gpu_memory()

        thread = Thread(target=_worker, daemon=True, name="patchcore-loader-cam1")
        with self._lock:
            self._pc_loader_thread = thread
        thread.start()
        if wait_grace_s and wait_grace_s > 0:
            thread.join(timeout=wait_grace_s)

    def unload_patchcore(self):
        if self.role != ROLE_INSPECTION or self.patchcore is None:
            return
        with self._lock:
            self._pc_gen += 1
            old_inf = self._pc_inferencer
            self._pc_inferencer = None
            self._pc_inspecting_active = False
            self._pc_inspecting_session_id = None
            self._pc_inspecting_track_id = None
            self._latest_heatmap_jpeg = None
            self.patchcore["enabled"] = False
            self.patchcore["state"] = "UNLOADED"
            self.patchcore["error"] = ""
            self.patchcore["score"] = None
            self.patchcore["is_anomaly"] = None
            self.patchcore["verdict"] = "IDLE"
            self.patchcore["inspecting"] = False
            self.patchcore["result_age_ms"] = None
            self.patchcore["infer_ms"] = 0.0
            self.patchcore["inspected_track_id"] = None
            self.patchcore["box_id"] = None
            self.patchcore["camera_session_id"] = self._session_id
            self.patchcore["frame_seq"] = None
            self.patchcore["captured_ns"] = None
            self.patchcore["published_ns"] = None
            self.patchcore["crop_status"] = "none"
            self.patchcore["has_heatmap"] = False
        if old_inf is not None:
            del old_inf
            with self._gpu_lock:
                _release_gpu_memory()

    def unload_all_models(self):
        self.unload_patchcore()
        self.unload_yolo()

    def _record_stale_drop_locked(self, reason, key=None):
        """Increment stale drop counters once per distinct (session, frame_seq, reason) key."""
        if key is not None and key == self._last_rejected_result_key:
            return
        if key is not None:
            self._last_rejected_result_key = key
        self._stale_results_dropped += 1
        if reason in self._stale_drop_reasons:
            self._stale_drop_reasons[reason] += 1

    def _run_patchcore_on_box(
        self,
        frame,
        det,
        *,
        crop_status="ok",
        track_id=None,
        session_id=None,
        frame_seq=None,
        captured_ns=None,
        check_ttl=True,
    ):
        """Crop with exact training policy (margin_ratio=0.08, out_size=256) and run PatchCore under _gpu_lock."""
        with self._lock:
            inf = self._pc_inferencer
            if self.patchcore is None or self.patchcore["state"] != "READY" or inf is None:
                return
            thr_key = self.patchcore["threshold_key"]
            custom_thr = self.patchcore["custom_threshold"]
            thr_val = self._resolve_pc_threshold_value(self.patchcore)
            ttl_ns = int(self.result_ttl_ms * 1e6)
            if session_id is None:
                session_id = self._session_id
            if captured_ns is None:
                captured_ns = _clock_ns()
            self._pc_inspecting_token += 1
            my_token = self._pc_inspecting_token
            self._pc_inspecting_active = True
            self._pc_inspecting_session_id = session_id
            self._pc_inspecting_track_id = track_id
            self.patchcore["inspecting"] = True

        try:
            x1 = float(det.cx - det.w / 2.0)
            y1 = float(det.cy - det.h / 2.0)
            x2 = float(det.cx + det.w / 2.0)
            y2 = float(det.cy + det.h / 2.0)

            crop_bgr = extract_square_crop(
                frame,
                (x1, y1, x2, y2),
                margin_ratio=PATCHCORE_MARGIN_RATIO,
                out_size=PATCHCORE_OUT_SIZE,
            )

            # StandalonePatchCoreInferencer expects a metadata key; for "custom", call with "max_f1" and override verdict.
            query_key = "max_f1" if thr_key == "custom" else thr_key
            with self._gpu_lock:
                res = inf.predict_crop(crop_bgr, threshold_key=query_key)

            from inspection.patchcore_infer import render_heatmap_overlay

            heat_bgr = render_heatmap_overlay(crop_bgr, res.anomaly_map)
            ok_jpg, buf = cv2.imencode(".jpg", heat_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            heat_bytes = buf.tobytes() if ok_jpg else None

            active_thr = float(custom_thr) if (thr_key == "custom" and custom_thr is not None) else (
                float(thr_val) if thr_val is not None else float(res.threshold)
            )
            is_anom = bool(float(res.score) >= active_thr)
            pub_ns = _clock_ns()

            with self._lock:
                if self.patchcore is None or self.patchcore["state"] != "READY":
                    return
                if session_id != self._session_id:
                    self._record_stale_drop_locked("session", ("pc_session", session_id, frame_seq))
                    return
                if check_ttl and (pub_ns - captured_ns) > ttl_ns:
                    self._record_stale_drop_locked("ttl", ("pc_ttl", session_id, frame_seq))
                    return
                if track_id is not None and self.track_state is not None:
                    cur_active = bool(self.track_state.get("active"))
                    cur_tid = self.track_state.get("track_id") if cur_active else None
                    if cur_tid != track_id:
                        self._record_stale_drop_locked("track_id", ("pc_track", session_id, frame_seq, track_id, cur_tid))
                        return
                self.patchcore["score"] = round(float(res.score), 4)
                self.patchcore["threshold_value"] = round(active_thr, 4)
                self.patchcore["is_anomaly"] = is_anom
                self.patchcore["verdict"] = "ANOMALY" if is_anom else "NORMAL"
                self.patchcore["infer_ms"] = round(float(res.infer_ms), 2)
                self.patchcore["inspected_track_id"] = track_id
                self.patchcore["box_id"] = track_id
                self.patchcore["camera_id"] = self.slot_id
                self.patchcore["camera_session_id"] = session_id
                self.patchcore["frame_seq"] = frame_seq
                self.patchcore["captured_ns"] = captured_ns
                self.patchcore["published_ns"] = pub_ns
                self.patchcore["crop_status"] = crop_status
                self.patchcore["inspections_count"] += 1
                self.patchcore["error"] = ""
                if heat_bytes is not None:
                    self._latest_heatmap_jpeg = heat_bytes
                    self._heatmap_seq += 1
                    self.patchcore["has_heatmap"] = True
                    self.patchcore["heatmap_seq"] = int(self._heatmap_seq)
        finally:
            with self._lock:
                if self._pc_inspecting_token == my_token:
                    self._pc_inspecting_active = False
                    self._pc_inspecting_session_id = None
                    self._pc_inspecting_track_id = None
                    if self.patchcore is not None:
                        self.patchcore["inspecting"] = False

    def inspect_patchcore(self):
        """Manual advisory-only PatchCore inspection on the latest Cam 1 frame."""
        if self.role != ROLE_INSPECTION or self.patchcore is None:
            raise ProtocolError("Cam 2 is fixed to QR-only and cannot run PatchCore.")
        with self._lock:
            if self.patchcore["state"] != "READY" or self._pc_inferencer is None:
                raise ProtocolError("PatchCore is not loaded yet.")
            frame = self._last_raw_frame.copy() if self._last_raw_frame is not None else None
            det_obj = self._detector if self.yolo_state == "READY" else None
            conf = self.conf
            dets = list(self._last_dets)
            trk = dict(self.track_state) if self.track_state is not None else None

        if frame is None:
            frame = self._read_raw_frame()
        if frame is None:
            raise ProtocolError("No Cam 1 frame available for PatchCore inspection.")

        if det_obj is None:
            with self._lock:
                self.patchcore["verdict"] = "SKIPPED_NO_YOLO"
                self.patchcore["crop_status"] = "none"
            return self.status()

        if not dets:
            with self._gpu_lock:
                dets = det_obj.detect_all(frame, conf)
        if not dets:
            with self._lock:
                self.patchcore["verdict"] = "SKIPPED_NO_BOX"
                self.patchcore["crop_status"] = "missed"
            return self.status()

        primary = _select_primary_detection(dets, trk)
        crop_status = "ambiguous" if len(dets) > 1 else "ok"
        track_id = trk.get("track_id") if isinstance(trk, dict) else None
        with self._lock:
            session_id = self._session_id
            frame_seq = self._capture_seq
        self._run_patchcore_on_box(
            frame,
            primary,
            crop_status=crop_status,
            track_id=track_id,
            session_id=session_id,
            frame_seq=frame_seq,
            captured_ns=_clock_ns(),
            check_ttl=False,
        )
        return self.status()

    def latest_patchcore_heatmap(self):
        if self.role != ROLE_INSPECTION:
            raise ProtocolError("Cam 2 is fixed to QR-only and has no PatchCore heatmap.")
        with self._lock:
            return self._latest_heatmap_jpeg

    def _configure_patchcore(self, pc_cfg):
        if not isinstance(pc_cfg, dict):
            raise ProtocolError("PatchCore config must be an object.")
        need_load = False
        need_unload = False
        with self._lock:
            cur = self.patchcore
            if "model_path" in pc_cfg and pc_cfg["model_path"] is not None:
                norm = _safe_rel_model_path(pc_cfg["model_path"], exts=(".pt", ".onnx"))
                if norm != cur["model_path"]:
                    cur["model_path"] = norm
                    cur["meta_path"] = _meta_path_for_model(norm)
                    meta_info = _parse_patchcore_meta(self.root_dir / cur["meta_path"])
                    if meta_info:
                        cur["model_version"] = meta_info["model_version"]
                        cur["available_thresholds"] = dict(meta_info["thresholds"])
                        cur["provisional_thresholds"] = bool(meta_info["provisional_thresholds"])
                    if cur["enabled"] or cur["state"] in ("LOADING", "READY"):
                        need_load = True
            if "threshold_key" in pc_cfg and pc_cfg["threshold_key"] is not None:
                tk = str(pc_cfg["threshold_key"])
                valid_keys = set(VALID_PC_THRESHOLD_KEYS) | set((cur.get("available_thresholds") or {}).keys())
                if tk not in valid_keys:
                    raise ProtocolError(f"Unsupported PatchCore threshold_key '{tk}'.")
                cur["threshold_key"] = tk
            if "custom_threshold" in pc_cfg:
                ct = pc_cfg["custom_threshold"]
                if ct is None or ct == "":
                    cur["custom_threshold"] = None
                elif isinstance(ct, (int, float)) and not isinstance(ct, bool) and 0.0 <= float(ct) <= 10000.0:
                    cur["custom_threshold"] = round(float(ct), 6)
                else:
                    raise ProtocolError("PatchCore custom_threshold must be null or a number in 0.0..10000.0.")
            if "gate_mode" in pc_cfg and pc_cfg["gate_mode"] is not None:
                gm = str(pc_cfg["gate_mode"])
                if gm not in VALID_PC_GATE_MODES:
                    raise ProtocolError(f"PatchCore gate_mode must be one of {VALID_PC_GATE_MODES}.")
                cur["gate_mode"] = gm
            if "enabled" in pc_cfg and pc_cfg["enabled"] is not None:
                want = bool(pc_cfg["enabled"])
                if want:
                    if cur["state"] not in ("READY", "LOADING") or need_load:
                        need_load = True
                else:
                    need_load = False
                    need_unload = True
            self._recompute_pc_verdict_locked()

        if need_unload:
            self.unload_patchcore()
        elif need_load:
            self._start_patchcore_load()

    def configure(self, **kwargs):
        if "role" in kwargs or "pipeline" in kwargs:
            raise ProtocolError("Camera processing roles are fixed and cannot be reconfigured.")
        want_yolo_load = False
        want_yolo_unload = False
        pc_cfg = None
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
                if "qr_process_fps_limit" in kwargs and kwargs["qr_process_fps_limit"] is not None:
                    qlim = float(kwargs["qr_process_fps_limit"])
                    if not 1.0 <= qlim <= 30.0:
                        raise ProtocolError("qr_process_fps_limit must be in 1.0..30.0.")
                    self.qr_process_fps_limit = round(qlim, 2)
                if "qr_time_budget_ms" in kwargs and kwargs["qr_time_budget_ms"] is not None:
                    qbud = float(kwargs["qr_time_budget_ms"])
                    if not 10.0 <= qbud <= 250.0:
                        raise ProtocolError("qr_time_budget_ms must be in 10.0..250.0.")
                    self.qr_time_budget_ms = round(qbud, 2)
                    if self._staged_qr is not None:
                        self._staged_qr.time_budget_ms = self.qr_time_budget_ms
                    if self.qr_meta is not None:
                        self.qr_meta["budget_ms"] = self.qr_time_budget_ms
                if "qr_cooldown_s" in kwargs and kwargs["qr_cooldown_s"] is not None:
                    qcd = float(kwargs["qr_cooldown_s"])
                    if not 0.0 <= qcd <= 30.0:
                        raise ProtocolError("qr_cooldown_s must be in 0.0..30.0.")
                    self.qr_cooldown_s = round(qcd, 2)
                    if self._staged_qr is not None:
                        self._staged_qr.duplicate_cooldown_s = self.qr_cooldown_s
            else:
                if kwargs.get("show_qr") is True:
                    raise ProtocolError("Cam 1 is fixed to Parcel Inspection (no QR).")
                for forbidden in ("sim_qr_payload", "qr_process_fps_limit", "qr_time_budget_ms", "qr_cooldown_s"):
                    if forbidden in kwargs and kwargs[forbidden] is not None:
                        raise ProtocolError(f"Cam 1 is fixed to Parcel Inspection and rejects '{forbidden}'.")
                if "conf" in kwargs and kwargs["conf"] is not None:
                    self.conf = clamp_conf(kwargs["conf"])
                model_changed = False
                if "model_path" in kwargs and kwargs["model_path"] is not None:
                    norm = _safe_rel_model_path(kwargs["model_path"], exts=(".pt",))
                    if norm != self.model_path:
                        self.model_path = norm
                        model_changed = True
                if "use_yolo" in kwargs and kwargs["use_yolo"] is not None:
                    want = bool(kwargs["use_yolo"])
                    if want:
                        if self.yolo_state not in ("READY", "LOADING") or model_changed:
                            want_yolo_load = True
                    else:
                        want_yolo_unload = True
                elif model_changed and (self.use_yolo or self.yolo_state in ("READY", "LOADING")):
                    want_yolo_load = True
                if "tracker" in kwargs and kwargs["tracker"] is not None:
                    if not isinstance(kwargs["tracker"], dict):
                        raise ProtocolError("Tracker config must be an object.")
                    try:
                        self.tracker.configure(**kwargs["tracker"])
                    except (TypeError, ValueError) as exc:
                        raise ProtocolError(str(exc)) from exc
                    self.track_state = self.tracker.snapshot()
                if "patchcore" in kwargs and kwargs["patchcore"] is not None:
                    pc_cfg = kwargs["patchcore"]
            if "mirror" in kwargs and kwargs["mirror"] is not None:
                self.mirror = bool(kwargs["mirror"])
            if "preview_fps_limit" in kwargs and kwargs["preview_fps_limit"] is not None:
                lim = float(kwargs["preview_fps_limit"])
                if not 1.0 <= lim <= 120.0:
                    raise ProtocolError("preview_fps_limit must be in 1.0..120.0.")
                self.preview_fps_limit = round(lim, 2)
            if "result_ttl_ms" in kwargs and kwargs["result_ttl_ms"] is not None:
                ttl = float(kwargs["result_ttl_ms"])
                if not 10.0 <= ttl <= 60000.0:
                    raise ProtocolError("result_ttl_ms must be in 10.0..60000.0.")
                self.result_ttl_ms = round(ttl, 2)
            if "max_result_seq_lag" in kwargs and kwargs["max_result_seq_lag"] is not None:
                lag = int(kwargs["max_result_seq_lag"])
                if not 1 <= lag <= 1000:
                    raise ProtocolError("max_result_seq_lag must be an integer in 1..1000.")
                self.max_result_seq_lag = lag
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

        if want_yolo_unload:
            self.unload_yolo()
        elif want_yolo_load:
            self._start_yolo_load()
        if pc_cfg is not None:
            self._configure_patchcore(pc_cfg)
        return self.status()

    def _reset_session_metrics_locked(self):
        self._capture_seq = 0
        self._latest_result = None
        self._last_rejected_result_key = None
        self._capture_rate.clear()
        self._preview_rate.clear()
        self._process_rate.clear()
        self._capture_latency.clear()
        self._preview_encode_latency.clear()
        self._infer_latency.clear()
        self._frame_age_stats.clear()
        self._frames_captured = 0
        self._capture_failures = 0
        self._preview_frames = 0
        self._frames_processed = 0
        self._stale_results_dropped = 0
        self._stale_drop_reasons = {"ttl": 0, "session": 0, "frame_seq": 0, "track_id": 0}
        self.fps = 0.0
        self.infer_ms = 0.0
        self.detections = []
        self.qr_results = []
        self._last_valid_qr = None
        self._qr_budget_overruns = 0
        self._qr_rate_limited_slot = 0
        self._qr_cooldown_suppressed = 0
        self._qr_max_backlog_depth = 0
        self._last_qr_infer_ns = 0
        if self._staged_qr is not None:
            self._staged_qr.reset(session_id=self._session_id, parcel_boundary_id=self._qr_parcel_boundary_id)
        if self.qr_meta is not None:
            self.qr_meta = {
                "status": STATUS_NOT_FOUND,
                "method": "none",
                "stage": "idle",
                "latency_ms": 0.0,
                "quality": QUALITY_GOOD,
                "sharpness_score": 0.0,
                "contrast_score": 0.0,
                "budget_ms": float(self.qr_time_budget_ms or DEFAULT_QR_TIME_BUDGET_MS),
                "budget_exceeded": False,
                "cooldown_suppressed": False,
                "frame_seq": 0,
                "camera_session_id": int(self._session_id),
                "parcel_boundary_id": self._qr_parcel_boundary_id,
                "frame_id": "",
                "backend_attempt_count": 0,
                "attempt_limit": QR_ATTEMPT_LIMIT,
                "recovered_from_prior_frame": False,
                "decoded_on_current_frame": False,
                "profile": "legacy",
                "server_verified": True,
            }
        self._pc_inspecting_active = False
        self._pc_inspecting_session_id = None
        self._pc_inspecting_track_id = None
        if self.patchcore is not None:
            self.patchcore["inspecting"] = False
            self.patchcore["result_age_ms"] = None
            self.patchcore["camera_session_id"] = self._session_id
            self.patchcore["frame_seq"] = None
            self.patchcore["captured_ns"] = None
            self.patchcore["published_ns"] = None
            self.patchcore["box_id"] = None

    def start(
        self,
        kind="synthetic",
        value=None,
        width=1280,
        height=720,
        fps=30,
        fourcc=None,
        backend=None,
        bootstrap_sync=True,
    ):
        if kind not in ("synthetic", "folder", "cam"):
            raise ProtocolError("Vision source must be 'synthetic', 'folder', or 'cam'.")
        self.stop()
        with self._lock:
            self.error = ""
            req_fps = float(fps or 30.0)
            self.requested_config = {
                "width": int(width or 0),
                "height": int(height or 0),
                "fps": req_fps,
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
                syn_fps = max(1.0, min(req_fps, 120.0))
                self.source_value = self._sim_qr_payload if self.role == ROLE_QR else "moving_parcel"
                self.negotiated_config = {
                    "width": 640,
                    "height": 480,
                    "fps": round(syn_fps, 2),
                    "fourcc": "SYN",
                    "backend": "synthetic",
                }
                self._set_provenance(Provenance.SIMULATED)

            if self.tracker is not None:
                self.tracker.reset()
                self.track_state = self.tracker.snapshot()

            self._session_id += 1
            session_id = self._session_id
            self._reset_session_metrics_locked()
            self.source_kind = kind
            self.running = True
            self._stop_event.clear()

        with self._slot_lock:
            self._latest_for_preview = None
            self._latest_for_infer = None
            self._preview_dropped_slot = 0
            self._preview_rate_limited_slot = 0
            self._inference_skipped_slot = 0

        if bootstrap_sync:
            self.step_frame()

        cap_t = Thread(target=self._capture_loop, args=(session_id,), daemon=True, name=f"vision-cap-{self.slot_id}")
        prev_t = Thread(target=self._preview_loop, args=(session_id,), daemon=True, name=f"vision-prev-{self.slot_id}")
        inf_t = Thread(target=self._infer_loop, args=(session_id,), daemon=True, name=f"vision-inf-{self.slot_id}")
        with self._lock:
            self._capture_thread = cap_t
            self._preview_thread = prev_t
            self._infer_thread = inf_t
        cap_t.start()
        prev_t.start()
        inf_t.start()
        return self.status()

    def stop(self):
        with self._lock:
            self._session_id += 1
            self._stop_event.set()
            threads = [self._capture_thread, self._preview_thread, self._infer_thread]
            self._capture_thread = None
            self._preview_thread = None
            self._infer_thread = None
            self.running = False
            self._frame_cond.notify_all()
        with self._slot_lock:
            self._latest_for_preview = None
            self._latest_for_infer = None
            self._preview_cond.notify_all()
            self._infer_cond.notify_all()
        self._frame_source.stop()
        for t in threads:
            if t is not None:
                t.join(timeout=2.0)
        with self._lock:
            self.source_kind = None
            self.source_value = None
            self.fps = 0.0
            self._latest_result = None
            self._last_raw_frame = None
            self._last_valid_qr = None
            self._pc_inspecting_active = False
            self._pc_inspecting_session_id = None
            self._pc_inspecting_track_id = None
            if self.patchcore is not None:
                self.patchcore["inspecting"] = False
            if self._staged_qr is not None:
                self._staged_qr.reset(session_id=self._session_id, parcel_boundary_id=self._qr_parcel_boundary_id)
            self._set_provenance(Provenance.DISCONNECTED)
            self._frame_cond.notify_all()
            return self.status()

    def reset_qr_parcel_boundary(self, boundary_id=None):
        """Reset Cam 2 staged QR recovery buffer, cooldown, and attempt count for a new parcel."""
        if self.role != ROLE_QR:
            raise ProtocolError("Cam 1 is fixed to Parcel Inspection (no QR).")
        with self._lock:
            self._qr_parcel_boundary_id = str(boundary_id) if boundary_id else f"parcel-{int(_clock_ns())}"
            if self._staged_qr is not None:
                self._staged_qr.reset(session_id=self._session_id, parcel_boundary_id=self._qr_parcel_boundary_id)
            if self.qr_meta is not None:
                self.qr_meta["parcel_boundary_id"] = self._qr_parcel_boundary_id
                self.qr_meta["backend_attempt_count"] = 0
                self.qr_meta["cooldown_suppressed"] = False
            return self._qr_parcel_boundary_id

    def notify_stop(self):
        with self._lock:
            self._frame_cond.notify_all()
        with self._slot_lock:
            self._preview_cond.notify_all()
            self._infer_cond.notify_all()

    def _publish_captured_frame(self, frame, capture_ms, captured_ns, session_id):
        with self._lock:
            if session_id != self._session_id:
                return None
            self._capture_seq += 1
            frame_seq = self._capture_seq
            self._frames_captured += 1
            self._capture_rate.record(captured_ns)
            self._capture_latency.record(capture_ms)
            self._last_raw_frame = frame
            self.resolution = f"{frame.shape[1]}x{frame.shape[0]}"
        cf = CapturedFrame(
            session_id=session_id,
            frame_seq=frame_seq,
            captured_ns=int(captured_ns),
            capture_ms=float(capture_ms),
            frame=frame,
        )
        with self._slot_lock:
            if self._latest_for_preview is not None:
                self._preview_dropped_slot += 1
            self._latest_for_preview = cf
            if self._latest_for_infer is not None:
                self._inference_skipped_slot += 1
            self._latest_for_infer = cf
            if self.role == ROLE_QR and self._qr_max_backlog_depth < 1:
                self._qr_max_backlog_depth = 1
            self._preview_cond.notify_all()
            self._infer_cond.notify_all()
        return cf

    def _capture_loop(self, session_id):
        with self._lock:
            kind = self.source_kind
            target_fps = max(1.0, min(float(self.requested_config.get("fps") or 30.0), 120.0))
        if kind == "synthetic":
            period_ns = int(round(1e9 / target_fps))
            next_ns = _clock_ns()
            while not self._stop_event.is_set():
                with self._lock:
                    if session_id != self._session_id:
                        break
                    role = self.role
                    step_idx = self._synthetic_step
                    if role == ROLE_INSPECTION:
                        self._synthetic_step += 1
                    else:
                        self._synthetic_step += 1
                    qr_payload = self._sim_qr_payload
                try:
                    t0 = time.perf_counter()
                    if role == ROLE_INSPECTION:
                        frame = _make_synthetic_inspection_frame(step_idx)
                    else:
                        frame = _make_synthetic_parcel_frame(qr_payload, step_idx=step_idx)
                    cap_ms = (time.perf_counter() - t0) * 1000.0
                    captured_ns = _clock_ns()
                    self._publish_captured_frame(frame, cap_ms, captured_ns, session_id)
                except Exception as exc:  # noqa: BLE001
                    with self._lock:
                        self._capture_failures += 1
                        self.error = str(exc)
                next_ns += period_ns
                now_ns = _clock_ns()
                if now_ns - next_ns > 5 * period_ns:
                    next_ns = now_ns
                rem_s = (next_ns - now_ns) / 1e9
                if rem_s > 0:
                    self._stop_event.wait(rem_s)
            return

        last_src_seq = 0
        while not self._stop_event.is_set():
            with self._lock:
                if session_id != self._session_id:
                    break
            try:
                seq, frame, captured_ns, cap_ms = self._frame_source.wait_latest(last_src_seq, timeout=0.2)
                if frame is not None and seq != last_src_seq:
                    last_src_seq = seq
                    self._publish_captured_frame(frame, cap_ms, captured_ns, session_id)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._capture_failures += 1
                    self.error = str(exc)

    def _preview_loop(self, session_id):
        tokens = 2.0
        last_refill_ns = _clock_ns()
        while not self._stop_event.is_set():
            with self._slot_lock:
                if self._latest_for_preview is None and not self._stop_event.is_set():
                    self._preview_cond.wait(timeout=0.2)
                cf = self._latest_for_preview
                self._latest_for_preview = None
            if cf is None or self._stop_event.is_set():
                continue
            with self._lock:
                if session_id != self._session_id or cf.session_id != self._session_id:
                    continue
                lim = float(self.preview_fps_limit)
            if lim > 0:
                now_ns = _clock_ns()
                dt_s = max(0.0, (now_ns - last_refill_ns) / 1e9)
                last_refill_ns = now_ns
                tokens = min(2.0, tokens + dt_s * lim)
                if tokens < 1.0:
                    with self._slot_lock:
                        self._preview_rate_limited_slot += 1
                    continue
                tokens -= 1.0
            try:
                self._encode_preview_frame(cf)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.error = str(exc)

    def _infer_loop(self, session_id):
        while not self._stop_event.is_set():
            with self._slot_lock:
                if self._latest_for_infer is None and not self._stop_event.is_set():
                    self._infer_cond.wait(timeout=0.2)
                cf = self._latest_for_infer
                self._latest_for_infer = None
            if cf is None or self._stop_event.is_set():
                continue
            with self._lock:
                if session_id != self._session_id or cf.session_id != self._session_id:
                    self._record_stale_drop_locked("session", ("inf_session", cf.session_id, cf.frame_seq))
                    continue
                is_qr = self.role == ROLE_QR
                qlim = float(self.qr_process_fps_limit or 0.0) if is_qr else 0.0
                last_qr_ns = self._last_qr_infer_ns
            if is_qr and qlim > 0.0:
                now_ns = _clock_ns()
                min_interval_ns = int(1e9 / qlim)
                if last_qr_ns > 0 and (now_ns - last_qr_ns) < min_interval_ns:
                    with self._slot_lock:
                        self._qr_rate_limited_slot += 1
                    continue
                with self._lock:
                    self._last_qr_infer_ns = now_ns
            try:
                self._run_inference_on_frame(cf)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.error = str(exc)

    def _select_valid_overlay_locked(self, cf, now_ns):
        res = self._latest_result
        if res is None:
            return None
        if res.camera_id != self.slot_id or res.camera_session_id != cf.session_id:
            self._record_stale_drop_locked("session", ("ov_session", res.camera_session_id, res.frame_seq))
            return None
        ttl_ns = int(self.result_ttl_ms * 1e6)
        if (now_ns - res.captured_ns) > ttl_ns:
            self._record_stale_drop_locked("ttl", ("ov_ttl", res.camera_session_id, res.frame_seq))
            return None
        seq_lag = cf.frame_seq - res.frame_seq
        if seq_lag < 0 or seq_lag > int(self.max_result_seq_lag):
            self._record_stale_drop_locked("frame_seq", ("ov_seq", res.camera_session_id, res.frame_seq))
            return None
        if self.role == ROLE_INSPECTION and self.track_state is not None:
            cur_tid = self.track_state.get("track_id") if self.track_state.get("active") else None
            if res.track_id is not None and cur_tid != res.track_id:
                self._record_stale_drop_locked("track_id", ("ov_track", res.camera_session_id, res.frame_seq, res.track_id, cur_tid))
                return None
        return res

    def _patchcore_overlay_matches_locked(self, cf, active_res, now_ns):
        pc = self.patchcore
        if pc is None or pc.get("verdict") not in ("NORMAL", "ANOMALY"):
            return False
        if pc.get("camera_id") != self.slot_id or pc.get("camera_session_id") != cf.session_id:
            return False
        box_id = pc.get("box_id")
        if box_id is None or active_res is None or active_res.track_id != box_id:
            return False
        pc_cap_ns = pc.get("captured_ns")
        if pc_cap_ns is not None and (now_ns - int(pc_cap_ns)) > int(self.result_ttl_ms * 1e6):
            return False
        return True

    def _encode_preview_frame(self, cf):
        t_enc_start = _clock_ns()
        with self._lock:
            if cf.session_id != self._session_id:
                return
            mirror = self.mirror
            prov = self.provenance
            show_qr = self.show_qr
            cap_fps = self._capture_rate.fps(t_enc_start)
            prev_fps = self._preview_rate.fps(t_enc_start)
            proc_fps = self._process_rate.fps(t_enc_start)
            last_infer_ms = self.infer_ms
            cur_age_ms = max(0.0, (t_enc_start - cf.captured_ns) / 1e6)
            active_res = self._select_valid_overlay_locked(cf, t_enc_start)
            dets = list(active_res.detections) if active_res is not None else []
            parsed_qrs = list(active_res.qr_results) if active_res is not None else []
            track_snap = dict(active_res.track_state) if (active_res is not None and active_res.track_state) else None
            pc_badge = ""
            if self.role == ROLE_INSPECTION and self._patchcore_overlay_matches_locked(cf, active_res, t_enc_start):
                pc_badge = f" | PC:{self.patchcore['verdict']}"

        if self.role == ROLE_INSPECTION:
            if track_snap is not None and track_snap.get("track_id") is not None:
                track_short = f"TRK#{track_snap['track_id']} {'LOCK' if track_snap.get('locked') else 'TRK'}"
            else:
                track_short = "TRK: none"
            pc_short = pc_badge.replace(" | PC:", " · PC:") if pc_badge else ""
            hud = f"CAM1 · {prov} · {prev_fps:.1f} fps · {track_short}{pc_short}"
            annotated = draw(cf.frame, dets, [""] * len(dets), mirror=mirror, show_qr=False, hud=None)
            _draw_compact_hud_pill(annotated, hud)
        else:
            qmeta = active_res.qr_meta if (active_res is not None and active_res.qr_meta) else None
            if qmeta is not None:
                qr_short = qmeta["status"]
            else:
                qr_short = "QR OK" if parsed_qrs else ("NO QR" if active_res is not None else "WAIT")
            hud = f"CAM2 · {prov} · {prev_fps:.1f} fps · {qr_short}"
            annotated = draw(cf.frame, [], [], mirror=mirror, show_qr=show_qr, hud=None)
            _draw_compact_hud_pill(annotated, hud)

        ok_jpg, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        pub_ns = _clock_ns()
        enc_ms = max(0.0, (pub_ns - t_enc_start) / 1e6)
        age_ms = max(0.0, (pub_ns - cf.captured_ns) / 1e6)
        if not ok_jpg:
            return
        jpeg_bytes = buf.tobytes()
        with self._lock:
            if cf.session_id != self._session_id:
                return
            self._latest_jpeg = jpeg_bytes
            self._jpeg_encodes += 1
            self._preview_frames += 1
            self._frame_seq += 1
            self._preview_rate.record(pub_ns)
            self._preview_encode_latency.record(enc_ms)
            self._frame_age_stats.record(age_ms)
            self.fps = self._preview_rate.fps(pub_ns)
            self._frame_cond.notify_all()

    def _run_inference_on_frame(self, cf):
        with self._lock:
            if cf.session_id != self._session_id:
                self._record_stale_drop_locked("session", ("inf_session", cf.session_id, cf.frame_seq))
                return
            det_obj = self._detector if (self.role == ROLE_INSPECTION and self.yolo_state == "READY") else None
            conf = self.conf
            show_qr = self.show_qr
            pc_ready = bool(self.patchcore and self.patchcore["state"] == "READY" and self._pc_inferencer is not None)
            pc_gate_mode = self.patchcore["gate_mode"] if self.patchcore is not None else "manual"

        if self.role == ROLE_INSPECTION:
            if det_obj is None:
                return
            t0 = time.perf_counter()
            with self._gpu_lock:
                dets = det_obj.detect_all(cf.frame, conf)
            infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            pub_ns = _clock_ns()
            pc_to_run = None

            with self._lock:
                if cf.session_id != self._session_id:
                    self._record_stale_drop_locked("session", ("inf_session", cf.session_id, cf.frame_seq))
                    return
                self._last_raw_frame = cf.frame
                self._last_dets = list(dets)
                track_snap = self.tracker.update(dets, now_s=cf.captured_ns / 1e9)
                self.track_state = track_snap
                track_id = track_snap.get("track_id")
                res = InferenceResult(
                    camera_id=self.slot_id,
                    camera_session_id=cf.session_id,
                    frame_seq=cf.frame_seq,
                    captured_ns=cf.captured_ns,
                    published_ns=pub_ns,
                    infer_ms=infer_ms,
                    detections=list(dets),
                    track_id=track_id,
                    box_id=track_id,
                    track_state=dict(track_snap),
                    qr_results=[],
                )
                self._latest_result = res
                self._frames_processed += 1
                self._process_rate.record(pub_ns)
                self._infer_latency.record(infer_ms)
                self.infer_ms = infer_ms
                self.detections = [
                    {"cls": d.cls, "conf": round(float(d.conf), 3), "cx": round(d.cx, 1), "cy": round(d.cy, 1),
                     "w": round(d.w, 1), "h": round(d.h, 1)}
                    for d in dets
                ]
                if pc_ready and pc_gate_mode != "manual":
                    should_run = bool(
                        track_snap.get("trigger_ready") if pc_gate_mode == "stable_once" else track_snap.get("locked")
                    )
                    if should_run and dets:
                        primary = _select_primary_detection(dets, track_snap)
                        crop_status = "ambiguous" if len(dets) > 1 else "ok"
                        pc_to_run = (primary, crop_status, track_id, cf.session_id, cf.frame_seq, cf.captured_ns)

            if pc_to_run is not None:
                try:
                    self._run_patchcore_on_box(
                        cf.frame,
                        pc_to_run[0],
                        crop_status=pc_to_run[1],
                        track_id=pc_to_run[2],
                        session_id=pc_to_run[3],
                        frame_seq=pc_to_run[4],
                        captured_ns=pc_to_run[5],
                    )
                except Exception as exc:  # noqa: BLE001
                    with self._lock:
                        self.patchcore["error"] = str(exc)
                        self.patchcore["verdict"] = "ERROR"
            return

        # Cam 2: QR only. Never loads or runs YOLO/PatchCore.
        if not show_qr:
            return
        with self._lock:
            custom_dec = self._custom_qr_decoder
            staged_dec = self._staged_qr
            boundary_id = self._qr_parcel_boundary_id
            budget_ms = float(self.qr_time_budget_ms or DEFAULT_QR_TIME_BUDGET_MS)
        origin_map = self.cfg.get("origin_to_zone", {})
        qr_host = self.cfg.get("inspection", {}).get("qr_hostname", "kiloarm.qd.je")
        parsed_qrs = []
        txt = ""
        if custom_dec is not None:
            t0 = time.perf_counter()
            txt, _ = custom_dec(cf.frame)
            infer_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            qa = assess_image_quality(cf.frame)
            budget_exc = infer_ms > budget_ms
            if txt:
                legacy = parse_payload(txt)
                dyn = classify_payload(txt, qr_host)
                valid_legacy = bool(legacy and zone_for_origin(legacy[1], origin_map) is not None)
                q_status = STATUS_VALID if (dyn.status == "VALID" or valid_legacy) else STATUS_INVALID_PAYLOAD
                parsed_qrs.append({
                    "raw": txt,
                    "status": q_status,
                    "legacy": (
                        {"parcel_id": legacy[0], "origin": legacy[1], "zone": zone_for_origin(legacy[1], origin_map)}
                        if legacy else None
                    ),
                    "dynamic": {"status": dyn.status, "public_id": dyn.public_id},
                })
            else:
                q_status = STATUS_NOT_FOUND
            qr_meta = {
                "status": q_status,
                "method": "custom",
                "stage": "custom",
                "latency_ms": infer_ms,
                "quality": qa.label,
                "sharpness_score": qa.sharpness_score,
                "contrast_score": qa.contrast_score,
                "budget_ms": budget_ms,
                "budget_exceeded": budget_exc,
                "cooldown_suppressed": False,
                "frame_seq": cf.frame_seq,
                "camera_session_id": cf.session_id,
                "parcel_boundary_id": boundary_id,
                "frame_id": "",
                "backend_attempt_count": 1,
                "attempt_limit": QR_ATTEMPT_LIMIT,
                "recovered_from_prior_frame": False,
                "decoded_on_current_frame": bool(parsed_qrs),
                "profile": "legacy",
                "server_verified": True,
            }
        else:
            sres = staged_dec.decode(
                cf.frame,
                camera_session_id=cf.session_id,
                frame_seq=cf.frame_seq,
                parcel_boundary_id=boundary_id,
                now_s=cf.captured_ns / 1e9,
            )
            infer_ms = sres.latency_ms
            txt = sres.raw_text
            if txt:
                dyn = classify_payload(txt, qr_host)
                parsed_qrs.append({
                    "raw": txt,
                    "status": sres.status,
                    "legacy": dict(sres.legacy) if sres.legacy else None,
                    "dynamic": {"status": dyn.status, "public_id": sres.public_id},
                })
            qr_meta = {
                "status": sres.status,
                "method": sres.method,
                "stage": sres.stage,
                "latency_ms": sres.latency_ms,
                "quality": sres.quality,
                "sharpness_score": sres.sharpness_score,
                "contrast_score": sres.contrast_score,
                "budget_ms": sres.budget_ms,
                "budget_exceeded": sres.budget_exceeded,
                "cooldown_suppressed": sres.cooldown_suppressed,
                "frame_seq": sres.frame_seq,
                "camera_session_id": sres.camera_session_id,
                "parcel_boundary_id": sres.parcel_boundary_id,
                "frame_id": sres.frame_id,
                "backend_attempt_count": sres.backend_attempt_count,
                "attempt_limit": sres.attempt_limit,
                "recovered_from_prior_frame": sres.recovered_from_prior_frame,
                "decoded_on_current_frame": bool(parsed_qrs and not sres.recovered_from_prior_frame),
                "profile": sres.profile,
                "server_verified": sres.server_verified,
            }
        pub_ns = _clock_ns()
        with self._lock:
            if cf.session_id != self._session_id:
                self._record_stale_drop_locked("session", ("inf_session", cf.session_id, cf.frame_seq))
                return
            if qr_meta["budget_exceeded"]:
                self._qr_budget_overruns += 1
            if qr_meta["cooldown_suppressed"]:
                self._qr_cooldown_suppressed += 1
            self.qr_meta = dict(qr_meta)
            res = InferenceResult(
                camera_id=self.slot_id,
                camera_session_id=cf.session_id,
                frame_seq=cf.frame_seq,
                captured_ns=cf.captured_ns,
                published_ns=pub_ns,
                infer_ms=infer_ms,
                detections=[],
                track_id=None,
                box_id=None,
                track_state=None,
                qr_results=parsed_qrs,
                qr_meta=dict(qr_meta),
            )
            self._latest_result = res
            self._frames_processed += 1
            self._process_rate.record(pub_ns)
            self._infer_latency.record(infer_ms)
            self.infer_ms = infer_ms
            self.qr_results = parsed_qrs
            if parsed_qrs and qr_meta["status"] == STATUS_VALID:
                top = parsed_qrs[-1]
                self.last_qr = top["raw"]
                self._last_valid_qr = {
                    "raw": top["raw"],
                    "status": top["status"],
                    "legacy": dict(top["legacy"]) if top.get("legacy") else None,
                    "dynamic": dict(top["dynamic"]) if top.get("dynamic") else None,
                    "camera_session_id": int(cf.session_id),
                    "frame_seq": int(qr_meta["frame_seq"]),
                    "_captured_ns": int(cf.captured_ns),
                }

    def _read_raw_frame(self):
        if self.source_kind == "synthetic":
            step_idx = self._synthetic_step
            self._synthetic_step += 1
            if self.role == ROLE_INSPECTION:
                return _make_synthetic_inspection_frame(step_idx)
            return _make_synthetic_parcel_frame(self._sim_qr_payload, step_idx=step_idx)
        if self.source_kind in ("folder", "cam"):
            for _ in range(15):
                _, frame = self._frame_source.latest()
                if frame is not None:
                    return frame
                time.sleep(0.02)
            return None
        step_idx = self._synthetic_step
        self._synthetic_step += 1
        if self.role == ROLE_INSPECTION:
            return _make_synthetic_inspection_frame(step_idx)
        return _make_synthetic_parcel_frame(self._sim_qr_payload, step_idx=step_idx)

    def step_frame(self):
        """Deterministic single-frame capture -> infer -> preview encode step."""
        t0 = time.perf_counter()
        with self._lock:
            if self.source_kind is None:
                self.source_kind = "synthetic"
                self.source_value = self._sim_qr_payload if self.role == ROLE_QR else "moving_parcel"
                self._set_provenance(Provenance.SIMULATED)
            session_id = self._session_id
            frame = self._read_raw_frame()
            if frame is None:
                self._capture_failures += 1
                return self.status()
            cap_ms = (time.perf_counter() - t0) * 1000.0
            captured_ns = _clock_ns()
            self._capture_seq += 1
            frame_seq = self._capture_seq
            self._frames_captured += 1
            self._capture_rate.record(captured_ns)
            self._capture_latency.record(cap_ms)
            self._last_raw_frame = frame
            self.resolution = f"{frame.shape[1]}x{frame.shape[0]}"
        cf = CapturedFrame(
            session_id=session_id,
            frame_seq=frame_seq,
            captured_ns=captured_ns,
            capture_ms=cap_ms,
            frame=frame,
        )
        self._run_inference_on_frame(cf)
        self._encode_preview_frame(cf)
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
        now_ns = _clock_ns()
        with self._slot_lock:
            prev_dropped = int(self._preview_dropped_slot)
            prev_rate_limited = int(self._preview_rate_limited_slot)
            inf_skipped = int(self._inference_skipped_slot)
            qr_rate_limited = int(self._qr_rate_limited_slot)
            qr_backlog = 1 if (self.role == ROLE_QR and self._latest_for_infer is not None) else 0
            qr_max_backlog = int(self._qr_max_backlog_depth)
        if self.source_kind in ("folder", "cam"):
            src = self._frame_source.metrics()["measured"]
            capture_failures = int(src["read_failures"]) + int(self._capture_failures)
        else:
            capture_failures = int(self._capture_failures)
        age_sum = self._frame_age_stats.summary()
        inf_sum = self._infer_latency.summary()
        cap_fps = self._capture_rate.fps(now_ns)
        prev_fps = self._preview_rate.fps(now_ns)
        proc_fps = self._process_rate.fps(now_ns)
        return {
            "capture_fps": cap_fps,
            "capture_ms": self._capture_latency.last(),
            "frames_captured": int(self._frames_captured),
            "capture_failures": capture_failures,
            "read_failures": capture_failures,
            "preview_fps": prev_fps,
            "preview_fps_limit": float(self.preview_fps_limit),
            "preview_encode_ms": self._preview_encode_latency.last(),
            "preview_frames": int(self._preview_frames),
            "jpeg_encodes": int(self._jpeg_encodes),
            "preview_dropped_frames": prev_dropped,
            "preview_rate_limited_frames": prev_rate_limited,
            "preview_seq": int(self._frame_seq),
            "process_fps": proc_fps,
            "infer_ms": round(float(self.infer_ms), 2),
            "infer_latency_ms": inf_sum,
            "frames_processed": int(self._frames_processed),
            "inference_runs": int(self._frames_processed),
            "inference_skipped_frames": inf_skipped,
            "infer_frame_seq": int(self._latest_result.frame_seq) if self._latest_result is not None else 0,
            "frame_age_ms": age_sum["last"],
            "frame_age_stats_ms": age_sum,
            "stale_results_dropped": int(self._stale_results_dropped),
            "stale_drop_reasons": dict(self._stale_drop_reasons),
            "frame_seq": int(self._capture_seq),
            "camera_session_id": int(self._session_id),
            "qr_process_fps_limit": float(self.qr_process_fps_limit) if self.qr_process_fps_limit is not None else None,
            "qr_time_budget_ms": float(self.qr_time_budget_ms) if self.qr_time_budget_ms is not None else None,
            "qr_cooldown_s": float(self.qr_cooldown_s) if self.qr_cooldown_s is not None else None,
            "qr_budget_overruns": int(self._qr_budget_overruns),
            "qr_rate_limited_frames": qr_rate_limited,
            "qr_cooldown_suppressed": int(self._qr_cooldown_suppressed),
            "qr_backlog_depth": qr_backlog,
            "qr_max_backlog_depth": qr_max_backlog,
        }

    def status(self):
        with self._lock:
            now_ns = _clock_ns()
            if self.source_kind in ("folder", "cam"):
                neg = self._frame_source.metrics()["negotiated"]
                if neg["width"] or neg["height"]:
                    self.negotiated_config = neg
            pc_out = None
            if self.patchcore is not None:
                pc_out = dict(self.patchcore)
                pc_out["available_thresholds"] = dict(self.patchcore.get("available_thresholds") or {})
                pc_out["crop_policy"] = dict(self.patchcore.get("crop_policy") or {})
                cur_tid = self.track_state.get("track_id") if (self.track_state and self.track_state.get("active")) else None
                pc_out["inspecting"] = bool(
                    self._pc_inspecting_active
                    and self._pc_inspecting_session_id == self._session_id
                    and self._pc_inspecting_track_id == cur_tid
                )
                ts_ns = self.patchcore.get("captured_ns")
                if ts_ns is None:
                    ts_ns = self.patchcore.get("published_ns")
                pc_out["result_age_ms"] = round(max(0.0, (now_ns - int(ts_ns)) / 1e6), 1) if ts_ns is not None else None
            qr_result_age_ms = None
            if self.role == ROLE_QR and self._latest_result is not None and self._latest_result.camera_session_id == self._session_id:
                qr_result_age_ms = round(max(0.0, (now_ns - int(self._latest_result.captured_ns)) / 1e6), 1)
            last_valid_qr_out = None
            if self.role == ROLE_QR and self._last_valid_qr is not None and self._last_valid_qr["camera_session_id"] == self._session_id:
                last_valid_qr_out = {
                    "raw": self._last_valid_qr["raw"],
                    "status": self._last_valid_qr["status"],
                    "legacy": dict(self._last_valid_qr["legacy"]) if self._last_valid_qr["legacy"] else None,
                    "dynamic": dict(self._last_valid_qr["dynamic"]) if self._last_valid_qr["dynamic"] else None,
                    "camera_session_id": self._last_valid_qr["camera_session_id"],
                    "frame_seq": self._last_valid_qr["frame_seq"],
                    "age_ms": round(max(0.0, (now_ns - int(self._last_valid_qr["_captured_ns"])) / 1e6), 1),
                }
            return {
                "slot": self.slot_id,
                "role": self.role,
                "provenance": self.provenance,
                "running": self.running,
                "source_kind": self.source_kind,
                "source_value": self.source_value,
                "device_id": self.device_id,
                "device_name": self.device_name,
                "mirror": self.mirror,
                "use_yolo": self.use_yolo if self.role == ROLE_INSPECTION else False,
                "yolo_state": self.yolo_state if self.role == ROLE_INSPECTION else "UNLOADED",
                "yolo_error": self.yolo_error if self.role == ROLE_INSPECTION else "",
                "conf": self.conf if self.role == ROLE_INSPECTION else None,
                "model_path": self.model_path if self.role == ROLE_INSPECTION else None,
                "model_label": self.model_label,
                "show_qr": self.show_qr if self.role == ROLE_QR else False,
                "sim_qr_payload": self._sim_qr_payload if self.role == ROLE_QR else None,
                "fps": self._preview_rate.fps(),
                "infer_ms": self.infer_ms,
                "resolution": self.resolution,
                "preview_fps_limit": float(self.preview_fps_limit),
                "result_ttl_ms": float(self.result_ttl_ms),
                "max_result_seq_lag": int(self.max_result_seq_lag),
                "requested": dict(self.requested_config),
                "negotiated": dict(self.negotiated_config),
                "measured": self._measured_metrics(),
                "detections": list(self.detections),
                "tracker": dict(self.track_state) if self.track_state is not None else None,
                "patchcore": pc_out,
                "qr_results": list(self.qr_results),
                "qr_meta": dict(self.qr_meta) if self.qr_meta is not None else None,
                "qr_result_age_ms": qr_result_age_ms,
                "last_valid_qr": last_valid_qr_out,
                "qr_process_fps_limit": float(self.qr_process_fps_limit) if self.qr_process_fps_limit is not None else None,
                "qr_time_budget_ms": float(self.qr_time_budget_ms) if self.qr_time_budget_ms is not None else None,
                "qr_cooldown_s": float(self.qr_cooldown_s) if self.qr_cooldown_s is not None else None,
                "last_qr": self.last_qr,
                "has_frame": self._latest_jpeg is not None,
                "stream_url": f"/api/vision/{self.slot_id}/stream.mjpg",
                "snapshot_url": f"/api/vision/{self.slot_id}/frame.jpg",
                "error": self.error,
            }


class VisionService:
    """Manages fixed-role Cam 1 (inspection) and Cam 2 (QR only) slots plus legacy aliases."""

    def __init__(
        self,
        arbiter,
        root_dir=None,
        cfg=None,
        detector_factory=None,
        patchcore_factory=None,
        qr_decoder=None,
        camera_registry=None,
        camera_enumerator=None,
        capability_prober=None,
    ):
        self.arbiter = arbiter
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parents[2]
        self.cfg = cfg or load_config(self.root_dir / "config.yaml")
        self._detector_factory = detector_factory
        self._patchcore_factory = patchcore_factory
        self._qr_decoder = qr_decoder
        self.camera_registry = camera_registry or CameraRegistry(
            enumerator=camera_enumerator,
            capability_prober=capability_prober,
        )
        self._gpu_lock = Lock()
        self._lock = RLock()
        self._scan_lock = RLock()

        self.slots = {
            SLOT_CAM1: CameraSlot(
                SLOT_CAM1,
                root_dir=self.root_dir,
                cfg=self.cfg,
                detector_factory=detector_factory,
                patchcore_factory=patchcore_factory,
                qr_decoder=None,         # Hard guarantee: Cam 1 never runs QR
                gpu_lock=self._gpu_lock,
                on_provenance_change=self._sync_arbiter_provenance,
            ),
            SLOT_CAM2: CameraSlot(
                SLOT_CAM2,
                root_dir=self.root_dir,
                cfg=self.cfg,
                detector_factory=None,   # Hard guarantee: Cam 2 never receives a detector factory
                patchcore_factory=None,  # Hard guarantee: Cam 2 never receives a PatchCore factory
                qr_decoder=qr_decoder,
                gpu_lock=None,           # Hard guarantee: Cam 2 never touches GPU lock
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

    def list_patchcore_models(self):
        pc_dir = self.root_dir / "models" / "patchcore"
        found = []
        if pc_dir.is_dir():
            for p in sorted(pc_dir.iterdir()):
                if not p.is_file() or p.suffix.lower() not in (".pt", ".onnx"):
                    continue
                meta_path = p.with_name(f"{p.stem}_meta.json")
                if not meta_path.is_file():
                    continue
                meta = _parse_patchcore_meta(meta_path) or {}
                found.append({
                    "model_path": f"models/patchcore/{p.name}",
                    "meta_path": f"models/patchcore/{meta_path.name}",
                    "model_version": meta.get("model_version", p.stem),
                    "status": meta.get("status", "experimental"),
                    "provisional_thresholds": bool(meta.get("provisional_thresholds", True)),
                    "thresholds": dict(meta.get("thresholds") or {}),
                    "crop_policy": dict(meta.get("crop_policy") or {}),
                })
        return found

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
        """Restore non-actuating vision preferences without opening cameras or loading YOLO/PatchCore."""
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

            # Per-slot preferences (never auto-open camera or auto-load YOLO/PatchCore)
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
                if isinstance(c1.get("patchcore"), dict):
                    pc_safe = {
                        k: v for k, v in c1["patchcore"].items()
                        if k in ("model_path", "threshold_key", "custom_threshold", "gate_mode")
                    }
                    if pc_safe:
                        patch["patchcore"] = pc_safe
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
                for qk in ("qr_process_fps_limit", "qr_time_budget_ms", "qr_cooldown_s"):
                    if qk in c2 and c2[qk] is not None:
                        patch[qk] = c2[qk]
                req = {k: c2[k] for k in ("width", "height", "fps", "fourcc", "backend") if k in c2 and c2[k] is not None}
                if req:
                    patch["requested"] = req
                if patch:
                    self.slots[SLOT_CAM2].configure(**patch)

            self._sync_legacy_mirror_attrs()

    def _active_slots_snapshot(self):
        """Return currently active physical camera ownership info for CameraRegistry."""
        out = {}
        with self._lock:
            for slot_id, slot in self.slots.items():
                if slot.running and slot.source_kind == "cam":
                    st = slot.negotiated_config
                    out[slot_id] = {
                        "device_id": slot.device_id,
                        "name": slot.device_name,
                        "index": slot.source_value if isinstance(slot.source_value, int) else None,
                        "backend": (st.get("backend") or slot.requested_config.get("backend") or "dshow"),
                        "resolution": slot.resolution or "",
                        "negotiated": dict(st) if isinstance(st, dict) else {},
                    }
        return out

    def _on_active_camera_unplugged(self, slot_id, device_id, name):
        slot = self.slots.get(slot_id)
        if slot is None:
            return
        with slot._lock:
            if slot.running and slot.source_kind == "cam" and (slot.device_id == device_id or slot.device_id is None):
                slot.error = f"Camera '{name or device_id}' disconnected."

    def get_camera_registry(self, refresh=False):
        if refresh:
            return self.camera_registry.discover(
                active_slots_provider=self._active_slots_snapshot,
                on_active_unplug=self._on_active_camera_unplugged,
            )
        return self.camera_registry.snapshot(active_slots_provider=self._active_slots_snapshot)

    def start_camera_scan(self, probe_capabilities=True):
        return self.camera_registry.start_async_scan(
            probe_capabilities=probe_capabilities,
            active_slots_provider=self._active_slots_snapshot,
            on_active_unplug=self._on_active_camera_unplugged,
        )

    def start_camera_watcher(self, interval_s=3.0):
        self.camera_registry.start_watcher(
            interval_s=interval_s,
            active_slots_provider=self._active_slots_snapshot,
            on_active_unplug=self._on_active_camera_unplugged,
        )

    def stop_camera_watcher(self):
        self.camera_registry.stop_watcher()

    def start_slot(self, slot, kind="synthetic", value=None, width=1280, height=720, fps=30, fourcc=None, backend=None, device_id=None):
        slot_id = _validate_slot_id(slot)
        resolved_id = None
        resolved_name = None
        resolved_backend = backend
        if kind == "cam":
            idx_arg = value
            if idx_arg is not None:
                try:
                    idx_arg = int(idx_arg)
                except (TypeError, ValueError) as exc:
                    raise ProtocolError("Camera index must be an integer.") from exc
            elif not device_id:
                idx_arg = 0
            # Legacy test guard (when tests set VisionService.running/source_value directly)
            other_active = self._active_cam_entries(exclude_slot=slot_id)
            if idx_arg is not None and idx_arg in other_active and other_active[idx_arg][0] is not None:
                raise ProtocolError(f"Camera {idx_arg} is already in use by {other_active[idx_arg][0]}.")
            resolved_id, resolved_name, resolved_backend, resolved_idx = self.camera_registry.resolve_device_for_start(
                slot_id,
                device_id=device_id,
                index=idx_arg,
                backend=backend,
                active_slots_provider=self._active_slots_snapshot,
            )
            value = resolved_idx
        try:
            st = self.slots[slot_id].start(
                kind=kind, value=value, width=width, height=height, fps=fps, fourcc=fourcc, backend=resolved_backend
            )
        except Exception as exc:
            if kind == "cam" and resolved_id:
                msg = str(exc)
                if "open" in msg.lower() or "busy" in msg.lower() or "use" in msg.lower():
                    self.camera_registry.mark_device_busy(resolved_id, msg)
                else:
                    self.camera_registry.mark_device_error(resolved_id, msg)
            raise
        if kind == "cam":
            self.slots[slot_id].device_id = resolved_id
            self.slots[slot_id].device_name = resolved_name
            self.camera_registry.claim_device(
                slot_id,
                resolved_id,
                backend=resolved_backend or st.get("negotiated", {}).get("backend") or "dshow",
                index=value,
                name=resolved_name,
                resolution=st.get("resolution") or "",
                negotiated=st.get("negotiated"),
            )
            st = self.slots[slot_id].status()
        else:
            self.slots[slot_id].device_id = None
            self.slots[slot_id].device_name = None
            self.camera_registry.release_device(slot_id)
        self._legacy_active_slot = slot_id
        self._sync_legacy_mirror_attrs()
        return st

    def stop_slot(self, slot=None):
        if slot is None:
            out = {}
            for sid in VALID_SLOTS:
                out[sid] = self.slots[sid].stop()
                self.slots[sid].device_id = None
                self.slots[sid].device_name = None
                self.camera_registry.release_device(sid)
            self._sync_legacy_mirror_attrs()
            return {"slots": out}
        slot_id = _validate_slot_id(slot)
        st = self.slots[slot_id].stop()
        self.slots[slot_id].device_id = None
        self.slots[slot_id].device_name = None
        self.camera_registry.release_device(slot_id)
        self._sync_legacy_mirror_attrs()
        return st

    def close(self):
        self.stop_camera_watcher()
        self.stop_slot(None)
        self.slots[SLOT_CAM1].unload_all_models()
        self._sync_legacy_mirror_attrs()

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

    def inspect_patchcore(self, slot=SLOT_CAM1):
        slot_id = _validate_slot_id(slot)
        st = self.slots[slot_id].inspect_patchcore()
        self._sync_legacy_mirror_attrs()
        return st

    def latest_patchcore_heatmap(self, slot=SLOT_CAM1):
        slot_id = _validate_slot_id(slot)
        return self.slots[slot_id].latest_patchcore_heatmap()

    def slot_status(self, slot):
        return self.slots[_validate_slot_id(slot)].status()

    def slots_status(self, mjpeg_stats=None):
        out = {
            "provenance": self.arbiter.provenance["vision"],
            "available_models": self.list_models(),
            "available_patchcore_models": self.list_patchcore_models(),
            "camera_registry": self.camera_registry.snapshot(active_slots_provider=self._active_slots_snapshot),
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
                "yolo_state": cam1["yolo_state"],
                "yolo_error": cam1["yolo_error"],
                "model_path": cam1["model_path"],
                "model_label": active["model_label"],
                "available_models": self.list_models(),
                "available_patchcore_models": self.list_patchcore_models(),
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
