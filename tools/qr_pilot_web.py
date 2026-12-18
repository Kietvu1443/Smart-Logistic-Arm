"""Localhost-only QR registration, printing and webcam service."""

from base64 import b64encode
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock, Timer, current_thread
from time import monotonic
from typing import Annotated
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
from qr.decoder import decode_qr_with_bounds
from qr.dynamic import classify_payload
from vision.camera import WebcamCamera

ASSETS = Path(__file__).with_name("qr_pilot_web")
LEASE_SECONDS = 5
CameraTab = Annotated[UUID, Header(alias="X-Camera-Tab")]
FrameSide = Annotated[int, Query(ge=1, le=1280)]
Identifier = Annotated[str, StringConstraints(pattern=PUBLIC_ID_PATTERN)]
NO_CACHE = {"Cache-Control": "no-store"}


class PrintRequest(Input):
    identifiers: Annotated[list[Identifier], Field(min_length=1, max_length=100)]


def scan_frame(frame):
    text, bounds = decode_qr_with_bounds(frame)
    scan = classify_payload(text, TEST_HOSTNAME)
    return scan, bounds, scan.status if bounds is not None or text else "NO_QR"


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
    def label(identifier: Identifier, actor: Human, db: Database):
        if db.scalar(select(Parcel.id).where(Parcel.public_id == identifier)) is None:
            raise HTTPException(404, "PARCEL_NOT_FOUND")
        try:
            return Response(qr_svg(identifier), media_type="image/svg+xml", headers=NO_CACHE)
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
            return Response(print_pdf(labels), media_type="application/pdf", headers=NO_CACHE)
        except LabelDecodeError as error:
            raise HTTPException(422, "LABEL_DECODE_FAILED") from error

    @app.post("/api/v1/qr-pilot/camera/start", status_code=204)
    def start_camera(actor: Human, tab: CameraTab, index: Annotated[int, Query(ge=0, le=255)] = 0):
        camera.start((actor.credential.id, tab), index)

    @app.post("/api/v1/qr-pilot/camera/stop", status_code=204)
    def stop_camera(actor: Human, tab: CameraTab):
        camera.close((actor.credential.id, tab))

    @app.post("/api/v1/qr-pilot/camera/scan")
    async def scan_camera(request: Request, response: Response, actor: Human, width: FrameSide, height: FrameSide):
        expected = width * height
        pixels = bytearray()
        async for chunk in request.stream():
            if len(pixels) + len(chunk) > expected:
                raise HTTPException(413, "INVALID_CAMERA_FRAME")
            pixels.extend(chunk)
        if len(pixels) != expected:
            raise HTTPException(422, "INVALID_CAMERA_FRAME")
        frame = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width)
        try:
            scan, bounds, status = await run_in_threadpool(scan_frame, frame)
        except cv2.error as error:
            raise HTTPException(422, "INVALID_CAMERA_FRAME") from error
        response.headers.update(NO_CACHE)
        return {
            "status": status,
            "public_id": scan.public_id,
            "bounds": bounds.reshape(-1, 2).tolist() if bounds is not None else None,
        }

    @app.get("/api/v1/qr-pilot/camera/frame")
    def camera_frame(actor: Human, tab: CameraTab, response: Response):
        frame = camera.read((actor.credential.id, tab))
        response.headers.update(NO_CACHE)
        if frame is None or frame.size == 0:
            camera.close((actor.credential.id, tab))
            return {"status": "CAMERA_UNAVAILABLE"}
        try:
            scan, bounds, status = scan_frame(frame)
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
            "public_id": scan.public_id,
            "jpeg": b64encode(jpeg).decode("ascii"),
        }

    return app
