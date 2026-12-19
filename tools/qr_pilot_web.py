"""Localhost-only QR registration, printing and webcam service."""

from base64 import b64encode
from collections import OrderedDict
from contextlib import asynccontextmanager
import json
import math
from pathlib import Path
from threading import Lock, Timer, current_thread
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import UUID

import cv2
import numpy as np
from fastapi import Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field, StringConstraints
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.app.auth import Database, Human
from backend.app.main import create_app
from backend.app.models import Parcel, Product
from backend.app.qr_contract import PUBLIC_ID_PATTERN
from backend.app.schemas import Input
from backend.app.services.qr_print import LabelDecodeError, TEST_HOSTNAME, print_pdf, qr_svg
from qr.staged_decoder import (
    DEFAULT_COOLDOWN_S,
    DEFAULT_TIME_BUDGET_MS,
    QR_ATTEMPT_LIMIT,
    STATUS_DETECTED_UNREADABLE,
    STATUS_INVALID_PAYLOAD,
    STATUS_NOT_FOUND,
    STATUS_VALID,
    StagedDecodeResult,
    StagedQRDecoder,
)
from vision.camera import WebcamCamera

ASSETS = Path(__file__).with_name("qr_pilot_web")
LEASE_SECONDS = 5
MAX_JPEG_BYTES = 4 * 1024 * 1024
MAX_JSON_BYTES = 32 * 1024
MAX_FRAME_SIDE = 3840
MAX_DECODER_SESSIONS = 32
CameraTab = Annotated[UUID, Header(alias="X-Camera-Tab")]
OptionalCameraTab = Annotated[str | None, Header(alias="X-Camera-Tab")]
FrameIdHeader = Annotated[str | None, Header(alias="X-Frame-Id")]
FrameSide = Annotated[int, Query(ge=1, le=1280)]
OptionalFrameSide = Annotated[int | None, Query(ge=1, le=1280)]
Identifier = Annotated[str, StringConstraints(pattern=PUBLIC_ID_PATTERN)]
NO_CACHE = {"Cache-Control": "no-store"}

_STATUS_TO_PILOT = {
    STATUS_VALID: "VALID",
    STATUS_NOT_FOUND: "NO_QR",
    STATUS_INVALID_PAYLOAD: "MALFORMED",
    STATUS_DETECTED_UNREADABLE: "UNREADABLE",
}


class PrintRequest(Input):
    identifiers: Annotated[list[Identifier], Field(min_length=1, max_length=100)]
    branded: bool | None = None
    size_mm: Literal[30, 40, 50] = 30
    ecc: Literal["M", "Q", "H"] = "H"


def _pilot_status(staged_status: str) -> str:
    return _STATUS_TO_PILOT.get(staged_status, "UNREADABLE")


def _encode_crop_preview_jpeg(frame: np.ndarray, bounds: np.ndarray | None, max_side: int = 240) -> str | None:
    if frame is None or frame.size == 0:
        return None
    h, w = frame.shape[:2]
    if bounds is not None and bounds.size >= 8:
        pts = bounds.reshape(-1, 2)
        x0, y0 = float(pts[:, 0].min()), float(pts[:, 1].min())
        x1, y1 = float(pts[:, 0].max()), float(pts[:, 1].max())
        pad_x = max(12.0, (x1 - x0) * 0.20)
        pad_y = max(12.0, (y1 - y0) * 0.20)
        ix0, iy0 = max(0, int(x0 - pad_x)), max(0, int(y0 - pad_y))
        ix1, iy1 = min(w, int(x1 + pad_x)), min(h, int(y1 + pad_y))
        if ix1 - ix0 >= 8 and iy1 - iy0 >= 8:
            crop = frame[iy0:iy1, ix0:ix1]
        else:
            crop = frame
    else:
        cw, ch = max(1, int(w * 0.4)), max(1, int(h * 0.4))
        cx, cy = w // 2, h // 2
        crop = frame[max(0, cy - ch // 2):min(h, cy + ch // 2), max(0, cx - cw // 2):min(w, cx + cw // 2)]
    ch, cw = crop.shape[:2]
    if ch == 0 or cw == 0:
        return None
    scale = min(1.0, float(max_side) / float(max(ch, cw)))
    if scale < 1.0:
        crop = cv2.resize(crop, (max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    if not ok:
        return None
    return b64encode(buf).decode("ascii")


def _parse_browser_bounds(raw_bounds: Any) -> np.ndarray | None:
    if raw_bounds is None:
        return None
    if not isinstance(raw_bounds, list) or len(raw_bounds) != 4:
        raise HTTPException(422, "INVALID_CAMERA_FRAME")
    pts: list[list[float]] = []
    for pt in raw_bounds:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise HTTPException(422, "INVALID_CAMERA_FRAME")
        x, y = pt[0], pt[1]
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise HTTPException(422, "INVALID_CAMERA_FRAME")
        if not (math.isfinite(x) and math.isfinite(y)):
            raise HTTPException(422, "INVALID_CAMERA_FRAME")
        pts.append([float(x), float(y)])
    return np.asarray(pts, dtype=np.float32).reshape(1, 4, 2)


def _format_scan_response(
    res: StagedDecodeResult,
    *,
    enhanced: bool,
    frame_width: int,
    frame_height: int,
    crop_preview_jpeg: str | None = None,
) -> dict[str, Any]:
    return {
        "status": _pilot_status(res.status),
        "public_id": res.public_id,
        "bounds": res.bounds.reshape(-1, 2).tolist() if res.bounds is not None else None,
        # Backward-compatible diagnostics
        "staged_status": res.status,
        "method": res.method,
        "stage": res.stage,
        "latency_ms": res.latency_ms,
        "passes_attempted": res.passes_attempted,
        "budget_ms": res.budget_ms,
        "budget_exceeded": res.budget_exceeded,
        "quality": res.quality,
        "sharpness_score": res.sharpness_score,
        "contrast_score": res.contrast_score,
        "cooldown_suppressed": res.cooldown_suppressed,
        "frame_id": res.frame_id,
        "frame_seq": res.frame_seq,
        "backend_attempt_count": res.backend_attempt_count,
        "attempt_limit": res.attempt_limit,
        "enhanced": bool(enhanced),
        "frame_width": int(frame_width),
        "frame_height": int(frame_height),
        "crop_preview_jpeg": crop_preview_jpeg,
        "server_verified": bool(res.server_verified),
        "profile": res.profile,
    }


class _PilotDecoderPool:
    """Bounded thread-safe LRU pool of StagedQRDecoder instances scoped per (credential, tab)."""

    def __init__(self, max_entries: int = MAX_DECODER_SESSIONS):
        self._max_entries = max(1, int(max_entries))
        self._lock = Lock()
        self._entries: OrderedDict[tuple[Any, str], tuple[Lock, StagedQRDecoder]] = OrderedDict()

    def get(self, key: tuple[Any, str]) -> tuple[Lock, StagedQRDecoder]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry
            if len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            dec = StagedQRDecoder(
                hostname=TEST_HOSTNAME,
                mode="dynamic",
                time_budget_ms=DEFAULT_TIME_BUDGET_MS,
                duplicate_cooldown_s=DEFAULT_COOLDOWN_S,
                attempt_limit=QR_ATTEMPT_LIMIT,
            )
            entry = (Lock(), dec)
            self._entries[key] = entry
            return entry


def scan_frame(
    frame: np.ndarray,
    *,
    decoder: StagedQRDecoder | None = None,
    enhanced: bool = True,
    camera_session_id: int = 0,
    frame_seq: int = 0,
    parcel_boundary_id: str = "default",
    frame_id: str | None = None,
):
    dec = decoder or StagedQRDecoder(
        hostname=TEST_HOSTNAME,
        mode="dynamic",
        time_budget_ms=DEFAULT_TIME_BUDGET_MS,
        duplicate_cooldown_s=0.0,
        attempt_limit=QR_ATTEMPT_LIMIT,
    )
    res = dec.decode(
        frame,
        camera_session_id=camera_session_id,
        frame_seq=frame_seq,
        parcel_boundary_id=parcel_boundary_id,
        frame_id=frame_id,
        enable_multiframe=True,
        enhanced=enhanced,
    )
    return res, res.bounds, _pilot_status(res.status)


class WebcamLease:
    def __init__(self, camera_factory):
        self.camera_factory = camera_factory
        self.lock = Lock()
        self.camera = self.owner = self.timer = None
        self.until = 0

    def _close(self):
        if self.timer is not None:
            self.timer.cancel()
        if self.camera is not None:
            self.camera.close()
        self.camera = self.owner = self.timer = None

    def _schedule(self, delay):
        self.timer = Timer(delay, self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _expire(self):
        with self.lock:
            if self.camera is not None and self.timer is current_thread():
                remaining = self.until - monotonic()
                if remaining <= 0:
                    self._close()
                else:
                    self._schedule(remaining)

    def start(self, owner, index):
        with self.lock:
            if self.camera is not None and monotonic() >= self.until:
                self._close()
            if self.owner is not None and self.owner != owner:
                raise HTTPException(409, "CAMERA_BUSY")
            self.until = monotonic() + LEASE_SECONDS
            if self.camera is None:
                self.camera = self.camera_factory(index)
                self.owner = owner
                self._schedule(LEASE_SECONDS)

    def read(self, owner):
        with self.lock:
            if self.owner != owner or monotonic() >= self.until:
                raise HTTPException(409, "CAMERA_NOT_STARTED")
            self.until = monotonic() + LEASE_SECONDS
            return self.camera.read()

    def close(self, owner=None):
        with self.lock:
            if owner is None or self.owner == owner:
                self._close()


def create_qr_app(*, sessions=None, camera_factory=WebcamCamera):
    app = create_app(sessions=sessions, qr_hostname=TEST_HOSTNAME)
    camera = WebcamLease(camera_factory)
    decoder_pool = _PilotDecoderPool()

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            camera.close()

    app.router.lifespan_context = lifespan
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(ASSETS / "index.html", headers={
            **NO_CACHE,
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                                       "media-src 'self' blob:; frame-src blob:; object-src 'none'; frame-ancestors 'none'",
        })

    @app.get("/pilot.js", include_in_schema=False)
    def javascript():
        return FileResponse(ASSETS / "pilot.js", media_type="text/javascript", headers=NO_CACHE)

    @app.get("/pilot.css", include_in_schema=False)
    def stylesheet():
        return FileResponse(ASSETS / "pilot.css", media_type="text/css", headers=NO_CACHE)

    @app.get("/api/v1/qr-pilot/session")
    def session(actor: Human, response: Response):
        response.headers.update(NO_CACHE)
        return {"principal_id": actor.principal.id, "role": actor.principal.role, "hostname": TEST_HOSTNAME}

    @app.get("/api/v1/qr-pilot/labels/{identifier}.svg")
    def label(
        identifier: Identifier,
        actor: Human,
        db: Database,
        branded: bool | None = None,
        size_mm: Literal[30, 40, 50] = 30,
        ecc: Literal["M", "Q", "H"] = "H",
    ):
        if db.scalar(select(Parcel.id).where(Parcel.public_id == identifier)) is None:
            raise HTTPException(404, "PARCEL_NOT_FOUND")
        try:
            # Omit branded => preserve legacy reprint look (branded=True).
            use_branded = True if branded is None else bool(branded)
            return Response(
                qr_svg(identifier, branded=use_branded, size_mm=size_mm, ecc=ecc),
                media_type="image/svg+xml",
                headers=NO_CACHE,
            )
        except LabelDecodeError as error:
            raise HTTPException(422, "LABEL_DECODE_FAILED") from error

    @app.post("/api/v1/qr-pilot/preview.pdf")
    def preview(data: PrintRequest, actor: Human, db: Database):
        identifiers = list(dict.fromkeys(data.identifiers))
        products = db.execute(select(Parcel.public_id, Product.sku).join(
            Product, Product.id == Parcel.product_id,
        ).where(Parcel.public_id.in_(identifiers)))
        sku_by_id = {identifier: sku for identifier, sku in products}
        if len(sku_by_id) != len(identifiers):
            raise HTTPException(404, "PARCEL_NOT_FOUND")
        try:
            labels = [(identifier, sku_by_id[identifier]) for identifier in identifiers]
            use_branded = True if data.branded is None else bool(data.branded)
            return Response(
                print_pdf(labels, branded=use_branded, size_mm=data.size_mm, ecc=data.ecc),
                media_type="application/pdf",
                headers=NO_CACHE,
            )
        except LabelDecodeError as error:
            raise HTTPException(422, "LABEL_DECODE_FAILED") from error

    @app.post("/api/v1/qr-pilot/camera/start", status_code=204)
    def start_camera(actor: Human, tab: CameraTab, index: Annotated[int, Query(ge=0, le=255)] = 0):
        camera.start((actor.credential.id, tab), index)

    @app.post("/api/v1/qr-pilot/camera/stop", status_code=204)
    def stop_camera(actor: Human, tab: CameraTab):
        camera.close((actor.credential.id, tab))

    @app.post("/api/v1/qr-pilot/camera/scan")
    async def scan_camera(
        request: Request,
        response: Response,
        actor: Human,
        width: OptionalFrameSide = None,
        height: OptionalFrameSide = None,
        tab: OptionalCameraTab = None,
        frame_id_header: FrameIdHeader = None,
        enhanced: bool = True,
        include_crop: bool = False,
        frame_id: str | None = None,
        frame_seq: int = 0,
        camera_session_id: int = 0,
        parcel_boundary_id: str = "default",
        cooldown_s: Annotated[float | None, Query(ge=0.0, le=30.0)] = None,
        profile: Literal["lean", "full"] | None = None,
    ):
        ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        tab_key = (tab or "default")[:64]
        dec_lock, decoder = decoder_pool.get((actor.credential.id, tab_key))
        eff_frame_id = frame_id or frame_id_header

        if ctype == "application/json":
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_JSON_BYTES:
                    raise HTTPException(413, "INVALID_CAMERA_FRAME")
                raw.extend(chunk)
            if not raw:
                raise HTTPException(422, "INVALID_CAMERA_FRAME")
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise HTTPException(422, "INVALID_CAMERA_FRAME") from error
            if not isinstance(payload, dict) or not isinstance(payload.get("browser_raw_text"), str):
                raise HTTPException(422, "INVALID_CAMERA_FRAME")
            bounds = _parse_browser_bounds(payload.get("browser_bounds"))
            hint_fid = payload.get("frame_id") or eff_frame_id
            hint_seq = int(payload.get("frame_seq", frame_seq))
            hint_sess = int(payload.get("camera_session_id", camera_session_id))
            hint_boundary = str(payload.get("parcel_boundary_id", parcel_boundary_id))[:64]
            hint_enhanced = bool(payload.get("enhanced", enhanced))
            hint_w = int(payload.get("frame_width") or 0)
            hint_h = int(payload.get("frame_height") or 0)
            hint_cd = payload.get("cooldown_s", cooldown_s)
            if hint_cd is not None:
                if not isinstance(hint_cd, (int, float)) or not (0.0 <= float(hint_cd) <= 30.0):
                    raise HTTPException(422, "INVALID_CAMERA_FRAME")

            def _validate_hint():
                with dec_lock:
                    prev_cd = decoder.duplicate_cooldown_s
                    if hint_cd is not None:
                        decoder.duplicate_cooldown_s = float(hint_cd)
                    try:
                        return decoder.validate_external_hint(
                            payload["browser_raw_text"],
                            bounds=bounds,
                            method="browser_hint",
                            camera_session_id=hint_sess,
                            frame_seq=hint_seq,
                            parcel_boundary_id=hint_boundary,
                            frame_id=hint_fid,
                        )
                    finally:
                        decoder.duplicate_cooldown_s = prev_cd

            res = await run_in_threadpool(_validate_hint)
            response.headers.update(NO_CACHE)
            return _format_scan_response(
                res,
                enhanced=hint_enhanced,
                frame_width=hint_w,
                frame_height=hint_h,
                crop_preview_jpeg=None,
            )

        is_jpeg = ctype == "image/jpeg"
        raw_bytes: bytes
        if is_jpeg:
            buf = bytearray()
            async for chunk in request.stream():
                if len(buf) + len(chunk) > MAX_JPEG_BYTES:
                    raise HTTPException(413, "INVALID_CAMERA_FRAME")
                buf.extend(chunk)
            if not buf:
                raise HTTPException(422, "INVALID_CAMERA_FRAME")
            raw_bytes = bytes(buf)
        else:
            if width is None or height is None:
                raise HTTPException(422, "INVALID_CAMERA_FRAME")
            expected = width * height
            pixels = bytearray()
            async for chunk in request.stream():
                if len(pixels) + len(chunk) > expected:
                    raise HTTPException(413, "INVALID_CAMERA_FRAME")
                pixels.extend(chunk)
            if len(pixels) != expected:
                raise HTTPException(422, "INVALID_CAMERA_FRAME")
            raw_bytes = bytes(pixels)

        def _process_frame_sync():
            if is_jpeg:
                arr = np.frombuffer(raw_bytes, dtype=np.uint8)
                frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if frame is None or frame.size == 0 or max(frame.shape[:2]) > MAX_FRAME_SIDE:
                    raise HTTPException(422, "INVALID_CAMERA_FRAME")
                fh, fw = frame.shape[:2]
            else:
                frame = np.frombuffer(raw_bytes, dtype=np.uint8).reshape(height, width)
                fh, fw = height, width
            with dec_lock:
                prev_cd = decoder.duplicate_cooldown_s
                prev_prof = decoder.profile
                if cooldown_s is not None:
                    decoder.duplicate_cooldown_s = float(cooldown_s)
                if profile is not None:
                    decoder.profile = profile
                try:
                    res = decoder.decode(
                        frame,
                        camera_session_id=camera_session_id,
                        frame_seq=frame_seq,
                        parcel_boundary_id=parcel_boundary_id[:64],
                        frame_id=eff_frame_id,
                        enable_multiframe=True,
                        enhanced=enhanced,
                    )
                finally:
                    decoder.duplicate_cooldown_s = prev_cd
                    decoder.profile = prev_prof
            crop_b64 = _encode_crop_preview_jpeg(frame, res.bounds) if include_crop else None
            return res, fw, fh, crop_b64

        try:
            res, fw, fh, crop_b64 = await run_in_threadpool(_process_frame_sync)
        except cv2.error as error:
            raise HTTPException(422, "INVALID_CAMERA_FRAME") from error
        response.headers.update(NO_CACHE)
        return _format_scan_response(
            res,
            enhanced=enhanced,
            frame_width=fw,
            frame_height=fh,
            crop_preview_jpeg=crop_b64,
        )

    @app.get("/api/v1/qr-pilot/camera/frame")
    def camera_frame(actor: Human, tab: CameraTab, response: Response):
        frame = camera.read((actor.credential.id, tab))
        response.headers.update(NO_CACHE)
        if frame is None or frame.size == 0:
            camera.close((actor.credential.id, tab))
            return {"status": "CAMERA_UNAVAILABLE"}
        dec_lock, decoder = decoder_pool.get((actor.credential.id, str(tab)))
        try:
            with dec_lock:
                res, bounds, status = scan_frame(frame, decoder=decoder)
            if bounds is not None:
                cv2.polylines(frame, [bounds.reshape(-1, 2).astype("int32")], True, (30, 200, 75), 3)
            encoded, jpeg = cv2.imencode(".jpg", frame)
        except cv2.error as error:
            camera.close((actor.credential.id, tab))
            raise HTTPException(503, "CAMERA_UNAVAILABLE") from error
        if not encoded:
            camera.close((actor.credential.id, tab))
            raise HTTPException(503, "CAMERA_UNAVAILABLE")
        return {
            "status": status,
            "public_id": res.public_id,
            "jpeg": b64encode(jpeg).decode("ascii"),
            "staged_status": res.status,
            "method": res.method,
            "stage": res.stage,
            "latency_ms": res.latency_ms,
            "quality": res.quality,
            "budget_exceeded": res.budget_exceeded,
            "cooldown_suppressed": res.cooldown_suppressed,
        }

    return app
