"""Canonical QR identity shared by the backend and the offline inspection client."""

import re

DEFAULT_QR_HOSTNAME = "kiloarm.qd.je"
PUBLIC_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
PUBLIC_ID_PATTERN = r"^PKG-[0-9A-HJKMNP-TV-Z]{12}$"
PUBLIC_ID = re.compile(PUBLIC_ID_PATTERN, re.ASCII)
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)


def validate_hostname(hostname: str) -> str:
    if len(hostname) > 253 or "." not in hostname or not all(
        HOST_LABEL.fullmatch(part) for part in hostname.split(".")
    ):
        raise ValueError("QR hostname must be a lowercase DNS name without a scheme or port")
    return hostname


def canonical_payload(hostname: str, public_id: str) -> str:
    validate_hostname(hostname)
    if not PUBLIC_ID.fullmatch(public_id):
        raise ValueError("invalid parcel identifier")
    return f"https://{hostname}/p/{public_id}"


def extract_public_id(payload: str, hostname: str) -> str | None:
    prefix = f"https://{validate_hostname(hostname)}/p/"
    if not payload.startswith(prefix):
        return None
    identifier = payload[len(prefix):]
    return identifier if PUBLIC_ID.fullmatch(identifier) else None
