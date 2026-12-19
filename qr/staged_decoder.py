"""Shared staged QR decoder with quality assessment, time budget, and multi-frame recovery.

Design principles:
- Zero guessing or parcel ID reconstruction: every decoded string passes strict validation.
- Bounded latency: checks monotonic time budget (SOFT deadline — native C++ calls inside
  zxing-cpp / OpenCV are not forcibly interrupted mid-call) before every pass and marks overruns honestly.
- Multi-pass calls on one frame (and browser BarcodeDetector hint + server fallback sharing
  the same frame_id) count as ONE attempt toward the backend contract (QR_ATTEMPT_LIMIT = 3).
- Multi-frame sharpness recovery and duplicate cooldown are strictly scoped to
  (camera_session_id, parcel_boundary_id) and reset on any boundary change.
- Leaves qr/decoder.py and qr/dynamic.py unchanged for backward compatibility.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
import time
from typing import Any
from uuid import uuid4

import cv2
import numpy as np

from backend.app.qr_contract import DEFAULT_QR_HOSTNAME, extract_public_id
from .decoder import parse_payload, zone_for_origin
from .dynamic import Scan

STATUS_NOT_FOUND = "QR_NOT_FOUND"
STATUS_DETECTED_UNREADABLE = "QR_DETECTED_UNREADABLE"
STATUS_INVALID_PAYLOAD = "INVALID_PAYLOAD"
STATUS_VALID = "VALID_QR"

QUALITY_GOOD = "GOOD"
QUALITY_BLURRY = "BLURRY"
QUALITY_LOW_CONTRAST = "LOW CONTRAST"

QR_ATTEMPT_LIMIT = 3
DEFAULT_TIME_BUDGET_MS = 80.0
DEFAULT_COOLDOWN_S = 2.0
DEFAULT_BUFFER_FRAMES = 4
DEFAULT_BUFFER_TTL_S = 2.0
LEGACY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$", re.ASCII)

DECODER_PROFILE_FULL = "full"
DECODER_PROFILE_LEAN = "lean"
VALID_DECODER_PROFILES = (DECODER_PROFILE_LEAN, DECODER_PROFILE_FULL)
# PROVISIONAL / reversible pending Phase 4B real-photo validation:
# End-to-end Phase 4A comparison matched "full" on qr_dev (42/44), qr_eval (44/44),
# and qr_hard (18/30) with zero per-fixture diffs, 0 false accepts, and 0 overruns.
# "full" remains implemented and selectable.
DEFAULT_DECODER_PROFILE = DECODER_PROFILE_LEAN

try:
    import zxingcpp  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional fallback path
    zxingcpp = None


def zxing_available() -> bool:
    return zxingcpp is not None


@dataclass(frozen=True)
class QualityAssessment:
    label: str
    sharpness_score: float
    contrast_score: float


@dataclass(frozen=True)
class StagedDecodeResult:
    status: str
    raw_text: str = ""
    public_id: str | None = None
    legacy: dict[str, Any] | None = None
    bounds: np.ndarray | None = None
    method: str = "none"
    stage: str = "none"
    latency_ms: float = 0.0
    passes_attempted: int = 0
    budget_ms: float = DEFAULT_TIME_BUDGET_MS
    budget_exceeded: bool = False
    quality: str = QUALITY_GOOD
    sharpness_score: float = 0.0
    contrast_score: float = 0.0
    cooldown_suppressed: bool = False
    camera_session_id: int = 0
    frame_seq: int = 0
    parcel_boundary_id: str = "default"
    frame_id: str = ""
    backend_attempt_count: int = 0
    attempt_limit: int = QR_ATTEMPT_LIMIT
    recovered_from_prior_frame: bool = False
    server_verified: bool = True
    profile: str = DEFAULT_DECODER_PROFILE

    def to_backend_scan(self, hostname: str = DEFAULT_QR_HOSTNAME) -> Scan:
        if (
            not self.server_verified
            or self.stage == "browser_fast_path"
            or self.method in ("browser_hint", "browser_barcode_detector")
        ):
            raise ValueError("Browser hint result is not server-verified and cannot be submitted to resolve-qr")
        if self.status == STATUS_VALID:
            pid = self.public_id or extract_public_id(self.raw_text, hostname)
            if pid:
                return Scan("VALID", pid)
            return Scan("MALFORMED")
        if self.status == STATUS_INVALID_PAYLOAD:
            return Scan("MALFORMED")
        return Scan("UNREADABLE")


@dataclass
class _BufferedFrame:
    camera_session_id: int
    frame_seq: int
    frame_id: str
    parcel_boundary_id: str
    timestamp_s: float
    sharpness_score: float
    contrast_score: float
    quality: str
    gray: np.ndarray
    retried: bool = False


def assess_image_quality(frame: np.ndarray) -> QualityAssessment:
    """Estimate frame sharpness (Laplacian var) and contrast (P95 - P5) quickly."""
    if frame is None or frame.size == 0:
        return QualityAssessment(QUALITY_LOW_CONTRAST, 0.0, 0.0)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    h, w = gray.shape[:2]
    max_dim = max(h, w)
    if max_dim > 480:
        scale = 480.0 / float(max_dim)
        small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    else:
        small = gray
    sharpness = float(cv2.Laplacian(small, cv2.CV_64F).var())
    p5, p95 = np.percentile(small, (5, 95))
    contrast = float(p95 - p5)
    # Thresholds calibrated on downscaled parcel/QR canvases (dev split).
    if contrast < 65.0:
        label = QUALITY_LOW_CONTRAST
    elif sharpness < 120.0:
        label = QUALITY_BLURRY
    else:
        label = QUALITY_GOOD
    return QualityAssessment(label, round(sharpness, 2), round(contrast, 2))


def validate_payload(
    text: str,
    *,
    hostname: str = DEFAULT_QR_HOSTNAME,
    origin_to_zone: dict[str, str] | None = None,
    mode: str = "both",
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Strictly validate decoded QR text. Never guesses or reconstructs IDs."""
    if not text:
        return STATUS_NOT_FOUND, None, None
    cleaned = text.strip()
    if not cleaned:
        return STATUS_INVALID_PAYLOAD, None, None

    if mode in ("both", "dynamic"):
        pid = extract_public_id(cleaned, hostname)
        if pid is not None:
            return STATUS_VALID, pid, None

    if mode in ("both", "legacy"):
        parsed = parse_payload(cleaned)
        if parsed is not None:
            parcel_id, origin = parsed
            if LEGACY_ID_RE.fullmatch(parcel_id):
                if origin_to_zone is not None:
                    zone = zone_for_origin(origin, origin_to_zone)
                    if zone is not None:
                        return STATUS_VALID, None, {"parcel_id": parcel_id, "origin": origin, "zone": zone}
                else:
                    return STATUS_VALID, None, {"parcel_id": parcel_id, "origin": origin, "zone": None}

    return STATUS_INVALID_PAYLOAD, None, None


def _zxing_corners_to_array(position: Any) -> np.ndarray | None:
    if position is None:
        return None
    try:
        pts = np.array(
            [
                [position.top_left.x, position.top_left.y],
                [position.top_right.x, position.top_right.y],
                [position.bottom_right.x, position.bottom_right.y],
                [position.bottom_left.x, position.bottom_left.y],
            ],
            dtype=np.float32,
        )
        return pts.reshape(1, 4, 2)
    except Exception:
        return None


def _unsharp_mask(gray: np.ndarray, *, amount: float = 1.6, sigma: float = 1.5) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (0, 0), sigmaX=sigma)
    return cv2.addWeighted(gray, 1.0 + amount, blurred, -amount, 0)


def _normalize_illumination_clahe(gray: np.ndarray) -> np.ndarray:
    h, w = gray.shape[:2]
    k = max(31, (min(h, w) // 8) | 1)
    bg = cv2.GaussianBlur(gray, (k, k), 0)
    bg = np.maximum(bg, 1)
    norm = cv2.divide(gray, bg, scale=255)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    return clahe.apply(norm)


def _otsu_binarize(gray: np.ndarray) -> np.ndarray:
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return bw


def _crop_and_upscale(gray: np.ndarray, bounds: np.ndarray | None, scale: int = 2) -> np.ndarray | None:
    h, w = gray.shape[:2]
    if bounds is not None and bounds.size >= 8:
        pts = bounds.reshape(-1, 2)
        x0, y0 = float(pts[:, 0].min()), float(pts[:, 1].min())
        x1, y1 = float(pts[:, 0].max()), float(pts[:, 1].max())
        pad_x = max(16.0, (x1 - x0) * 0.25)
        pad_y = max(16.0, (y1 - y0) * 0.25)
        ix0, iy0 = max(0, int(x0 - pad_x)), max(0, int(y0 - pad_y))
        ix1, iy1 = min(w, int(x1 + pad_x)), min(h, int(y1 + pad_y))
        if ix1 - ix0 >= 16 and iy1 - iy0 >= 16:
            crop = gray[iy0:iy1, ix0:ix1]
            return cv2.resize(crop, (crop.shape[1] * scale, crop.shape[0] * scale), interpolation=cv2.INTER_CUBIC)
    # Fallback center crop only for larger frames so we don't blow up full 1080p frames.
    if max(h, w) >= 600:
        cx, cy = w // 2, h // 2
        cw, ch = w // 3, h // 3
        crop = gray[max(0, cy - ch // 2):min(h, cy + ch // 2), max(0, cx - cw // 2):min(w, cx + cw // 2)]
        if crop.size > 0:
            return cv2.resize(crop, (crop.shape[1] * scale, crop.shape[0] * scale), interpolation=cv2.INTER_CUBIC)
    return None


class StagedQRDecoder:
    """Stateful staged QR decoder scoped to (camera_session_id, parcel_boundary_id)."""

    def __init__(
        self,
        *,
        hostname: str = DEFAULT_QR_HOSTNAME,
        origin_to_zone: dict[str, str] | None = None,
        mode: str = "both",
        time_budget_ms: float = DEFAULT_TIME_BUDGET_MS,
        duplicate_cooldown_s: float = DEFAULT_COOLDOWN_S,
        use_zxing: bool | None = None,
        max_buffer_frames: int = DEFAULT_BUFFER_FRAMES,
        buffer_ttl_s: float = DEFAULT_BUFFER_TTL_S,
        attempt_limit: int = QR_ATTEMPT_LIMIT,
        profile: str = DEFAULT_DECODER_PROFILE,
        lean_unsharp: bool = False,
    ):
        if profile not in VALID_DECODER_PROFILES:
            raise ValueError(f"Unsupported decoder profile: {profile!r}. Expected one of {VALID_DECODER_PROFILES}")
        self.hostname = hostname
        self.origin_to_zone = dict(origin_to_zone) if origin_to_zone is not None else None
        self.mode = mode
        self.time_budget_ms = float(time_budget_ms)
        self.duplicate_cooldown_s = float(duplicate_cooldown_s)
        self.use_zxing = (zxingcpp is not None) if use_zxing is None else (bool(use_zxing) and zxingcpp is not None)
        self.max_buffer_frames = max(1, int(max_buffer_frames))
        self.buffer_ttl_s = max(0.1, float(buffer_ttl_s))
        self.attempt_limit = max(1, int(attempt_limit))
        self.profile = profile
        self.lean_unsharp = bool(lean_unsharp)

        self._cv2_det = cv2.QRCodeDetector()
        self._aruco_det = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None

        self._active_session_id: int | None = None
        self._active_boundary_id: str | None = None
        self._buffer: deque[_BufferedFrame] = deque(maxlen=self.max_buffer_frames)
        self._last_valid_payload: str = ""
        self._last_valid_ts: float = 0.0
        self._attempts_used: int = 0
        self._seen_frame_ids: deque[str] = deque(maxlen=256)
        self._seen_frame_id_set: set[str] = set()

    def reset(self, *, session_id: int | None = None, parcel_boundary_id: str | None = None) -> None:
        self._active_session_id = session_id
        self._active_boundary_id = parcel_boundary_id
        self._buffer.clear()
        self._last_valid_payload = ""
        self._last_valid_ts = 0.0
        self._attempts_used = 0
        self._seen_frame_ids.clear()
        self._seen_frame_id_set.clear()

    def _record_frame_attempt(self, fid: str) -> None:
        """Count distinct frame_id values so browser hint + server fallback = 1 attempt."""
        if not fid:
            self._attempts_used += 1
            return
        if fid in self._seen_frame_id_set:
            return
        if len(self._seen_frame_ids) == self._seen_frame_ids.maxlen:
            oldest = self._seen_frame_ids.popleft()
            self._seen_frame_id_set.discard(oldest)
        self._seen_frame_ids.append(fid)
        self._seen_frame_id_set.add(fid)
        self._attempts_used += 1

    def _ensure_scope(self, session_id: int, parcel_boundary_id: str) -> None:
        if session_id != self._active_session_id or parcel_boundary_id != self._active_boundary_id:
            self.reset(session_id=session_id, parcel_boundary_id=parcel_boundary_id)

    def _run_zxing(self, img: np.ndarray) -> tuple[str, np.ndarray | None]:
        if zxingcpp is None:
            return "", None
        try:
            results = zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode)
        except Exception:
            return "", None
        if not results:
            return "", None
        r = results[0]
        return (r.text or ""), _zxing_corners_to_array(getattr(r, "position", None))

    def _run_cv2(self, img: np.ndarray) -> tuple[str, np.ndarray | None]:
        try:
            text, corners, _ = self._cv2_det.detectAndDecode(img)
        except cv2.error:
            return "", None
        return (text or ""), corners

    def _run_aruco(self, img: np.ndarray) -> tuple[str, np.ndarray | None]:
        if self._aruco_det is None:
            return "", None
        try:
            text, corners, _ = self._aruco_det.detectAndDecode(img)
        except cv2.error:
            return "", None
        return (text or ""), corners

    def _run_named(self, name: str, img: np.ndarray) -> tuple[str, np.ndarray | None]:
        if name == "zxing_cpp":
            return self._run_zxing(img)
        if name == "cv2_aruco":
            return self._run_aruco(img)
        return self._run_cv2(img)

    def _check_cooldown(self, payload: str, now_s: float) -> bool:
        if self.duplicate_cooldown_s <= 0 or not payload:
            return False
        if payload == self._last_valid_payload and (now_s - self._last_valid_ts) < self.duplicate_cooldown_s:
            return True
        return False

    def _record_valid(self, payload: str, now_s: float) -> None:
        self._last_valid_payload = payload
        self._last_valid_ts = now_s

    def _finalize(
        self,
        *,
        status: str,
        raw_text: str,
        public_id: str | None,
        legacy: dict[str, Any] | None,
        bounds: np.ndarray | None,
        method: str,
        stage: str,
        t0: float,
        passes: int,
        budget_exceeded: bool,
        qa: QualityAssessment,
        session_id: int,
        frame_seq: int,
        parcel_boundary_id: str,
        frame_id: str,
        now_s: float,
        recovered: bool = False,
        server_verified: bool = True,
    ) -> StagedDecodeResult:
        suppressed = False
        if status == STATUS_VALID:
            suppressed = self._check_cooldown(raw_text, now_s)
            if not suppressed:
                self._record_valid(raw_text, now_s)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return StagedDecodeResult(
            status=status,
            raw_text=raw_text,
            public_id=public_id,
            legacy=legacy,
            bounds=bounds,
            method=method,
            stage=stage,
            latency_ms=latency_ms,
            passes_attempted=passes,
            budget_ms=self.time_budget_ms,
            budget_exceeded=budget_exceeded or (latency_ms > self.time_budget_ms),
            quality=qa.label,
            sharpness_score=qa.sharpness_score,
            contrast_score=qa.contrast_score,
            cooldown_suppressed=suppressed,
            camera_session_id=session_id,
            frame_seq=frame_seq,
            parcel_boundary_id=parcel_boundary_id,
            frame_id=frame_id,
            backend_attempt_count=min(self._attempts_used, self.attempt_limit),
            attempt_limit=self.attempt_limit,
            recovered_from_prior_frame=recovered,
            server_verified=server_verified,
            profile=self.profile,
        )

    def validate_external_hint(
        self,
        raw_text: str,
        *,
        bounds: np.ndarray | None = None,
        method: str = "browser_hint",
        camera_session_id: int = 0,
        frame_seq: int = 0,
        parcel_boundary_id: str = "default",
        frame_id: str | None = None,
        now_s: float | None = None,
        quality: QualityAssessment | None = None,
    ) -> StagedDecodeResult:
        """Authoritatively validate a browser BarcodeDetector hint on the server.

        Counts the frame_id once toward QR_ATTEMPT_LIMIT so a hint followed by a
        server JPEG fallback for the same frame_id never double-counts attempts.
        Marks server_verified=False so hint-only results cannot be submitted to resolve-qr.
        """
        t0 = time.perf_counter()
        cur_s = time.monotonic() if now_s is None else float(now_s)
        fid = frame_id or str(uuid4())
        self._ensure_scope(camera_session_id, parcel_boundary_id)
        self._record_frame_attempt(fid)
        qa = quality or QualityAssessment(QUALITY_GOOD, 0.0, 0.0)
        st, pid, leg = validate_payload(
            raw_text, hostname=self.hostname, origin_to_zone=self.origin_to_zone, mode=self.mode
        )
        return self._finalize(
            status=st, raw_text=(raw_text or ""), public_id=pid, legacy=leg, bounds=bounds,
            method=method, stage="browser_fast_path", t0=t0, passes=1,
            budget_exceeded=False, qa=qa,
            session_id=camera_session_id, frame_seq=frame_seq,
            parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
            server_verified=False,
        )

    def decode(
        self,
        frame: np.ndarray,
        *,
        camera_session_id: int = 0,
        frame_seq: int = 0,
        parcel_boundary_id: str = "default",
        frame_id: str | None = None,
        now_s: float | None = None,
        enable_multiframe: bool = True,
        enhanced: bool = True,
    ) -> StagedDecodeResult:
        t0 = time.perf_counter()
        cur_s = time.monotonic() if now_s is None else float(now_s)
        fid = frame_id or str(uuid4())
        self._ensure_scope(camera_session_id, parcel_boundary_id)
        # Multiple passes on this frame (or browser hint + server fallback) count as ONE frame_id attempt.
        self._record_frame_attempt(fid)

        if frame is None or frame.size == 0:
            qa = QualityAssessment(QUALITY_LOW_CONTRAST, 0.0, 0.0)
            return self._finalize(
                status=STATUS_NOT_FOUND, raw_text="", public_id=None, legacy=None, bounds=None,
                method="none", stage="empty", t0=t0, passes=0, budget_exceeded=False, qa=qa,
                session_id=camera_session_id, frame_seq=frame_seq,
                parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
            )

        qa = assess_image_quality(frame)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        passes = 0
        budget_exceeded = False
        best_bounds: np.ndarray | None = None

        def has_budget() -> bool:
            nonlocal budget_exceeded
            if (time.perf_counter() - t0) * 1000.0 >= self.time_budget_ms:
                budget_exceeded = True
                return False
            return True

        primary = "zxing_cpp" if self.use_zxing else "cv2_baseline"
        fallbacks: list[str] = []
        if self.use_zxing:
            if self._aruco_det is not None:
                fallbacks.append("cv2_aruco")
            fallbacks.append("cv2_baseline")
        else:
            if self._aruco_det is not None:
                fallbacks.append("cv2_aruco")

        # Stage 0: Fast path on native frame with primary decoder.
        if has_budget():
            passes += 1
            text, bounds = self._run_named(primary, frame)
            if bounds is not None and len(bounds) > 0:
                best_bounds = bounds
            if text:
                st, pid, leg = validate_payload(
                    text, hostname=self.hostname, origin_to_zone=self.origin_to_zone, mode=self.mode
                )
                return self._finalize(
                    status=st, raw_text=text, public_id=pid, legacy=leg, bounds=best_bounds,
                    method=primary, stage="fast_path", t0=t0, passes=passes,
                    budget_exceeded=budget_exceeded, qa=qa,
                    session_id=camera_session_id, frame_seq=frame_seq,
                    parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
                )

        # Stage 1: Bounded adaptive enhancement guided by image quality (skipped when enhanced=False).
        if not enhanced:
            final_status = STATUS_DETECTED_UNREADABLE if best_bounds is not None else STATUS_NOT_FOUND
            return self._finalize(
                status=final_status, raw_text="", public_id=None, legacy=None, bounds=best_bounds,
                method="none", stage="fast_path_only", t0=t0, passes=passes,
                budget_exceeded=budget_exceeded, qa=qa,
                session_id=camera_session_id, frame_seq=frame_seq,
                parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
            )

        enh_candidates: list[tuple[str, np.ndarray]] = []
        if self.profile == DECODER_PROFILE_LEAN:
            crop_up = _crop_and_upscale(gray, best_bounds, scale=2)
            if crop_up is not None:
                enh_candidates.append(("roi_2x", crop_up))
            if self.lean_unsharp:
                enh_candidates.append(("unsharp", _unsharp_mask(gray, amount=1.4, sigma=1.4)))
        elif qa.label == QUALITY_BLURRY:
            enh_candidates.append(("unsharp", _unsharp_mask(gray)))
            enh_candidates.append(("norm_clahe", _normalize_illumination_clahe(gray)))
        elif qa.label == QUALITY_LOW_CONTRAST:
            enh_candidates.append(("norm_clahe", _normalize_illumination_clahe(gray)))
            enh_candidates.append(("unsharp", _unsharp_mask(gray, amount=1.2, sigma=1.2)))
        else:
            enh_candidates.append(("unsharp", _unsharp_mask(gray, amount=1.4, sigma=1.4)))
            enh_candidates.append(("norm_clahe", _normalize_illumination_clahe(gray)))

        if self.profile != DECODER_PROFILE_LEAN:
            crop_up = _crop_and_upscale(gray, best_bounds, scale=2)
            if crop_up is not None:
                enh_candidates.append(("roi_2x", crop_up))
            enh_candidates.append(("otsu", _otsu_binarize(gray)))

        for enh_name, enh_img in enh_candidates:
            if not has_budget():
                break
            passes += 1
            text, bounds = self._run_named(primary, enh_img)
            if bounds is not None and len(bounds) > 0 and best_bounds is None:
                best_bounds = bounds
            if text:
                st, pid, leg = validate_payload(
                    text, hostname=self.hostname, origin_to_zone=self.origin_to_zone, mode=self.mode
                )
                return self._finalize(
                    status=st, raw_text=text, public_id=pid, legacy=leg, bounds=best_bounds,
                    method=f"{primary}+{enh_name}", stage="adaptive_enhance", t0=t0, passes=passes,
                    budget_exceeded=budget_exceeded, qa=qa,
                    session_id=camera_session_id, frame_seq=frame_seq,
                    parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
                )

        # Stage 2: Multi-decoder fallback on native + strongest enhanced candidate (full profile only).
        if self.profile != DECODER_PROFILE_LEAN:
            stage2_imgs = [("native", gray)]
            if enh_candidates:
                stage2_imgs.append(enh_candidates[0])
            for fb_name in fallbacks:
                for img_name, cand in stage2_imgs:
                    if not has_budget():
                        break
                    passes += 1
                    text, bounds = self._run_named(fb_name, cand)
                    if bounds is not None and len(bounds) > 0 and best_bounds is None:
                        best_bounds = bounds
                    if text:
                        st, pid, leg = validate_payload(
                            text, hostname=self.hostname, origin_to_zone=self.origin_to_zone, mode=self.mode
                        )
                        label_method = fb_name if img_name == "native" else f"{fb_name}+{img_name}"
                        return self._finalize(
                            status=st, raw_text=text, public_id=pid, legacy=leg, bounds=best_bounds,
                            method=label_method, stage="multi_decoder", t0=t0, passes=passes,
                            budget_exceeded=budget_exceeded, qa=qa,
                            session_id=camera_session_id, frame_seq=frame_seq,
                            parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
                        )
                if budget_exceeded:
                    break

        # Stage 3: Multi-frame recovery using the sharpest un-retried prior frame in the same scope.
        if enable_multiframe and has_budget():
            # Evict expired entries strictly inside current session/boundary.
            while self._buffer and (cur_s - self._buffer[0].timestamp_s) > self.buffer_ttl_s:
                self._buffer.popleft()
            candidates = [
                b for b in self._buffer
                if not b.retried
                and b.camera_session_id == camera_session_id
                and b.parcel_boundary_id == parcel_boundary_id
                and b.sharpness_score > qa.sharpness_score
            ]
            if candidates:
                sharpest = max(candidates, key=lambda b: b.sharpness_score)
                sharpest.retried = True
                enh = _unsharp_mask(sharpest.gray)
                if has_budget():
                    passes += 1
                    text, bounds = self._run_named(primary, enh)
                    if not text and self.profile != DECODER_PROFILE_LEAN and has_budget() and self._aruco_det is not None:
                        passes += 1
                        text, bounds = self._run_aruco(enh)
                    if text:
                        st, pid, leg = validate_payload(
                            text, hostname=self.hostname, origin_to_zone=self.origin_to_zone, mode=self.mode
                        )
                        rec_qa = QualityAssessment(sharpest.quality, sharpest.sharpness_score, sharpest.contrast_score)
                        return self._finalize(
                            status=st, raw_text=text, public_id=pid, legacy=leg, bounds=bounds,
                            method=f"{primary}+multiframe_sharp", stage="multiframe_recovery",
                            t0=t0, passes=passes, budget_exceeded=budget_exceeded, qa=rec_qa,
                            session_id=sharpest.camera_session_id,
                            frame_seq=sharpest.frame_seq,
                            parcel_boundary_id=sharpest.parcel_boundary_id,
                            frame_id=sharpest.frame_id,
                            now_s=cur_s,
                            recovered=True,
                        )

        if enable_multiframe:
            self._buffer.append(_BufferedFrame(
                camera_session_id=camera_session_id,
                frame_seq=frame_seq,
                frame_id=fid,
                parcel_boundary_id=parcel_boundary_id,
                timestamp_s=cur_s,
                sharpness_score=qa.sharpness_score,
                contrast_score=qa.contrast_score,
                quality=qa.label,
                gray=gray.copy(),
            ))

        final_status = STATUS_DETECTED_UNREADABLE if best_bounds is not None else STATUS_NOT_FOUND
        return self._finalize(
            status=final_status, raw_text="", public_id=None, legacy=None, bounds=best_bounds,
            method="none", stage="exhausted", t0=t0, passes=passes,
            budget_exceeded=budget_exceeded, qa=qa,
            session_id=camera_session_id, frame_seq=frame_seq,
            parcel_boundary_id=parcel_boundary_id, frame_id=fid, now_s=cur_s,
        )
