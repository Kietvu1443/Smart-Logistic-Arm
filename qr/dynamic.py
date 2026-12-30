"""Offline QR classification using the legacy OpenCV decoder without changing its parser."""

from dataclasses import dataclass
from typing import Literal

import cv2

from backend.app.qr_contract import DEFAULT_QR_HOSTNAME, extract_public_id
from .decoder import decode_qr

ScanStatus = Literal["VALID", "UNREADABLE", "MALFORMED", "CAMERA_UNAVAILABLE"]


@dataclass(frozen=True)
class Scan:
    status: ScanStatus
    public_id: str | None = None


def classify_payload(payload: str, hostname: str = DEFAULT_QR_HOSTNAME) -> Scan:
    if not payload:
        return Scan("UNREADABLE")
    identifier = extract_public_id(payload, hostname)
    return Scan("VALID", identifier) if identifier else Scan("MALFORMED")


def scan_frame(frame, hostname: str = DEFAULT_QR_HOSTNAME) -> Scan:
    if frame is None or frame.size == 0:
        return Scan("CAMERA_UNAVAILABLE")
    try:
        return classify_payload(decode_qr(frame), hostname)
    except cv2.error:
        return Scan("CAMERA_UNAVAILABLE")
