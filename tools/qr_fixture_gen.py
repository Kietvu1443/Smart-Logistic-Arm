"""Deterministic synthetic QR fixture generator for Phase 3A benchmarking.

Generates strictly separated splits:
- tests/fixtures/qr_dev/   (seed=3001, development & tuning)
- tests/fixtures/qr_eval/  (seed=9007, frozen held-out evaluation; do NOT tune against it)
- tests/fixtures/qr_hard/  (seed=17023, frozen held-out combined degradations; do NOT tune against it)

Copies the production 5x5 / 7x7 center robotic-arm logo placement logic from
backend/app/services/qr_print.py without modifying qr_print.py.
Pure OpenCV + NumPy + stdlib so it runs in .venv, backend/.venv, and temp venvs.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import random
import re
from typing import Any

import cv2
import numpy as np

DEFAULT_HOSTNAME = "kiloarm.qd.je"
PUBLIC_ID_RE = re.compile(r"^PKG-[0-9A-HJKMNP-TV-Z]{12}$", re.ASCII)
QUIET_ZONE_MODULES = 4
DEFAULT_ORIGIN_TO_ZONE = {"HN": "A", "HCM": "B", "DN": "C"}

# ISO/IEC 18004 alignment pattern center coordinates for versions 1..10.
_ALIGNMENT_PATTERNS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

# Exact ARM vector path segments from backend/app/services/qr_print.py (10x10 unit box):
# M2 8.5h4 | M4 8.5V7l-2-2 4-2 1.5 1.5 | M7.5 4.5l1.2-.4 | M7.5 4.5l-.4 1.2
_ARM_POLYLINES: tuple[tuple[tuple[float, float], ...], ...] = (
    ((2.0, 8.5), (6.0, 8.5)),
    ((4.0, 8.5), (4.0, 7.0), (2.0, 5.0), (6.0, 3.0), (7.5, 4.5)),
    ((7.5, 4.5), (8.7, 4.1)),
    ((7.5, 4.5), (7.1, 5.7)),
)


def pattern_position(version: int) -> tuple[int, ...]:
    """Return alignment pattern center coordinates for a QR version."""
    return _ALIGNMENT_PATTERNS.get(version, ())


def select_logo_width(modules_count: int, version: int) -> int | None:
    """Copy of logo_options() geometry check from backend/app/services/qr_print.py."""
    positions = pattern_position(version)
    for width in (7, 5):
        start = (modules_count - width) // 2
        if start < 9 or any(
            start - 2 <= y < start + width + 2 and start - 2 <= x < start + width + 2
            for y in positions
            for x in positions
        ):
            continue
        return width
    return None


def _encode_qr_matrix(payload: str, *, min_version: int = 0) -> tuple[np.ndarray, int]:
    """Encode payload with ECC-H and strip OpenCV's 2-module built-in border.

    Returns (raw_matrix_uint8, qr_version) where 0=dark, 255=light.
    """
    params = cv2.QRCodeEncoder_Params()
    params.correction_level = cv2.QRCodeEncoder_CORRECT_LEVEL_H
    if min_version > 0:
        params.version = int(min_version)
    encoder = cv2.QRCodeEncoder_create(params)
    mat = encoder.encode(payload)
    if mat is None or mat.size == 0:
        raise ValueError(f"Failed to encode QR payload: {payload!r}")
    # OpenCV adds a 2-module white border around the raw symbol matrix.
    raw = mat[2:-2, 2:-2]
    modules_count = int(raw.shape[0])
    if raw.shape[0] != raw.shape[1] or (modules_count - 17) % 4 != 0:
        raise ValueError(f"Unexpected QR matrix shape {raw.shape} for {payload!r}")
    version = (modules_count - 17) // 4
    return raw, version


def render_qr_label(
    payload: str,
    *,
    ppm: int,
    branded: bool = False,
    border: int = QUIET_ZONE_MODULES,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Render a BGR QR label with exact pixel-per-module scale and optional center logo."""
    if ppm < 1:
        raise ValueError("ppm must be >= 1")
    min_ver = 3 if branded and len(payload) <= 20 else 0
    raw, version = _encode_qr_matrix(payload, min_version=min_ver)
    modules_count = int(raw.shape[0])
    total_modules = modules_count + 2 * border
    padded = cv2.copyMakeBorder(raw, border, border, border, border, cv2.BORDER_CONSTANT, value=255)
    gray = cv2.resize(
        padded,
        (total_modules * ppm, total_modules * ppm),
        interpolation=cv2.INTER_NEAREST,
    )
    img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    logo_modules = 0
    if branded:
        width = select_logo_width(modules_count, version)
        if width is None:
            # Promote version once if needed (e.g. V1/V2 has no safe 5x5/7x7 center gap).
            raw, version = _encode_qr_matrix(payload, min_version=max(3, version + 1))
            modules_count = int(raw.shape[0])
            total_modules = modules_count + 2 * border
            padded = cv2.copyMakeBorder(raw, border, border, border, border, cv2.BORDER_CONSTANT, value=255)
            gray = cv2.resize(
                padded,
                (total_modules * ppm, total_modules * ppm),
                interpolation=cv2.INTER_NEAREST,
            )
            img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
            width = select_logo_width(modules_count, version)
        if width is not None:
            logo_modules = width
            start = (modules_count - width) // 2
            corner_px = (start + border) * ppm
            box_px = width * ppm
            cv2.rectangle(img, (corner_px, corner_px), (corner_px + box_px - 1, corner_px + box_px - 1), (255, 255, 255), -1)
            scale = box_px / 10.0
            thickness = max(1, int(round(1.2 * scale)))
            line_type = cv2.LINE_AA if ppm >= 3 else cv2.LINE_8
            for poly in _ARM_POLYLINES:
                pts = [
                    (int(round(corner_px + px * scale)), int(round(corner_px + py * scale)))
                    for px, py in poly
                ]
                for p0, p1 in zip(pts, pts[1:]):
                    cv2.line(img, p0, p1, (0, 0, 0), thickness, lineType=line_type)

    meta = {
        "branded": bool(branded),
        "logo_modules": logo_modules,
        "ppm": int(ppm),
        "qr_version": int(version),
        "modules_count": modules_count,
        "symbol_px": modules_count * int(ppm),
        "total_symbol_px_with_qz": total_modules * int(ppm),
    }
    return img, meta


def _make_canvas(resolution: tuple[int, int], rng: random.Random) -> np.ndarray:
    """Create a realistic slightly textured parcel/cardboard background."""
    w, h = resolution
    base_b = rng.randint(120, 165)
    base_g = rng.randint(155, 195)
    base_r = rng.randint(185, 225)
    canvas = np.full((h, w, 3), (base_b, base_g, base_r), dtype=np.uint8)
    # Subtle cardboard striping (deterministic & compressible for PNG fixtures)
    stripe_step = rng.choice((16, 20, 24))
    for y in range(0, h, stripe_step):
        cv2.line(canvas, (0, y), (w, y), (base_b - 6, base_g - 6, base_r - 6), 1)
    # Subtle shipping label border inside canvas
    margin_x = max(16, w // 10)
    margin_y = max(16, h // 10)
    cv2.rectangle(canvas, (margin_x, margin_y), (w - margin_x, h - margin_y), (235, 238, 240), -1)
    cv2.rectangle(canvas, (margin_x, margin_y), (w - margin_x, h - margin_y), (160, 165, 170), 2)
    return canvas


def _place_on_canvas(canvas: np.ndarray, label: np.ndarray, *, rng: random.Random, jitter_px: int = 0) -> np.ndarray:
    out = canvas.copy()
    ch, cw = out.shape[:2]
    lh, lw = label.shape[:2]
    if lh > ch or lw > cw:
        raise ValueError(f"Label {lw}x{lh} exceeds canvas {cw}x{ch}")
    cx = (cw - lw) // 2 + (rng.randint(-jitter_px, jitter_px) if jitter_px else 0)
    cy = (ch - lh) // 2 + (rng.randint(-jitter_px, jitter_px) if jitter_px else 0)
    cx = max(0, min(cw - lw, cx))
    cy = max(0, min(ch - lh, cy))
    out[cy : cy + lh, cx : cx + lw] = label
    return out


def _apply_gaussian_blur(img: np.ndarray, ksize: int, sigma: float) -> np.ndarray:
    return cv2.GaussianBlur(img, (ksize, ksize), sigma)


def _apply_motion_blur(img: np.ndarray, length: int, angle_deg: float) -> np.ndarray:
    kernel = np.zeros((length, length), dtype=np.float32)
    center = length // 2
    rad = math.radians(angle_deg)
    dx = math.cos(rad) * (length / 2.0)
    dy = math.sin(rad) * (length / 2.0)
    p0 = (int(round(center - dx)), int(round(center - dy)))
    p1 = (int(round(center + dx)), int(round(center + dy)))
    cv2.line(kernel, p0, p1, 1.0, thickness=1)
    s = float(kernel.sum())
    if s > 0:
        kernel /= s
    else:
        kernel[center, :] = 1.0 / length
    return cv2.filter2D(img, -1, kernel)


def _apply_low_contrast(img: np.ndarray, alpha: float, beta: float) -> np.ndarray:
    return np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)


def _apply_uneven_illumination(img: np.ndarray, angle_deg: float, shadow_min: float, glare: float) -> np.ndarray:
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rad = math.radians(angle_deg)
    proj = (xx / max(w - 1, 1) - 0.5) * math.cos(rad) + (yy / max(h - 1, 1) - 0.5) * math.sin(rad)
    proj = (proj - proj.min()) / max(float(proj.max() - proj.min()), 1e-6)
    grad = shadow_min + (1.0 - shadow_min) * proj
    # Add a localized specular glare hotspot
    gx, gy = w * 0.62, h * 0.38
    dist2 = ((xx - gx) / (w * 0.22)) ** 2 + ((yy - gy) / (h * 0.22)) ** 2
    glare_map = glare * np.exp(-dist2)
    out = img.astype(np.float32) * grad[..., None] + glare_map[..., None]
    return np.clip(out, 0, 255).astype(np.uint8)


def _apply_rotation(canvas: np.ndarray, label: np.ndarray, angle_deg: float) -> np.ndarray:
    ch, cw = canvas.shape[:2]
    # Place centered on white buffer equal to canvas size, warp only the label region cleanly.
    buf = canvas.copy()
    lh, lw = label.shape[:2]
    cx, cy = (cw - lw) // 2, (ch - lh) // 2
    buf[cy : cy + lh, cx : cx + lw] = label
    mat = cv2.getRotationMatrix2D((cw / 2.0, ch / 2.0), angle_deg, 1.0)
    return cv2.warpAffine(buf, mat, (cw, ch), flags=cv2.INTER_LINEAR, borderValue=(235, 238, 240))


def _apply_perspective(canvas: np.ndarray, label: np.ndarray, tilt_frac: float, direction: str) -> np.ndarray:
    ch, cw = canvas.shape[:2]
    lh, lw = label.shape[:2]
    x0, y0 = (cw - lw) / 2.0, (ch - lh) / 2.0
    src = np.float32([[x0, y0], [x0 + lw, y0], [x0 + lw, y0 + lh], [x0, y0 + lh]])
    dx = lw * tilt_frac
    dy = lh * tilt_frac * 0.55
    if direction == "top":
        dst = np.float32([[x0 + dx, y0 + dy], [x0 + lw - dx, y0 + dy], [x0 + lw, y0 + lh], [x0, y0 + lh]])
    else:
        dst = np.float32([[x0, y0], [x0 + lw, y0], [x0 + lw - dx, y0 + lh - dy], [x0 + dx, y0 + lh - dy]])
    H = cv2.getPerspectiveTransform(src, dst)
    buf = canvas.copy()
    buf[int(y0) : int(y0) + lh, int(x0) : int(x0) + lw] = label
    return cv2.warpPerspective(buf, H, (cw, ch), flags=cv2.INTER_LINEAR, borderValue=(235, 238, 240))


def _make_negative(kind: str, resolution: tuple[int, int], rng: random.Random) -> np.ndarray:
    w, h = resolution
    if kind == "blank_white":
        return np.full((h, w, 3), 255, dtype=np.uint8)
    if kind == "cardboard_noise":
        img = np.full((h, w, 3), (125, 160, 192), dtype=np.uint8)
        np_rng = np.random.default_rng(rng.randint(0, 2**31 - 1))
        noise = np_rng.integers(-18, 19, size=(h, w, 3), dtype=np.int16)
        return np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    if kind == "finder_distractor":
        img = _make_canvas(resolution, rng)
        cx, cy = w // 2, h // 2
        # Draw concentric square distractors that resemble QR finder patterns without valid data
        for ox, oy in ((-70, -60), (70, -60), (-70, 60)):
            x, y = cx + ox, cy + oy
            cv2.rectangle(img, (x - 24, y - 24), (x + 24, y + 24), (10, 10, 10), -1)
            cv2.rectangle(img, (x - 16, y - 16), (x + 16, y + 16), (255, 255, 255), -1)
            cv2.rectangle(img, (x - 8, y - 8), (x + 8, y + 8), (10, 10, 10), -1)
        return img
    # parcel_no_qr
    img = _make_canvas(resolution, rng)
    cv2.putText(img, "FRAGILE - NO QR", (w // 4, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (40, 40, 40), 2, cv2.LINE_AA)
    return img


def _dyn_payload(public_id: str) -> str:
    assert PUBLIC_ID_RE.fullmatch(public_id), f"Invalid Crockford ID: {public_id}"
    return f"https://{DEFAULT_HOSTNAME}/p/{public_id}"


def build_split(split: str, out_dir: Path, seed: int) -> dict[str, Any]:
    """Generate a deterministic fixture split (dev or eval) and write manifest.json."""
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove only previously generated PNGs so accidental manual files aren't touched
    for old in out_dir.glob(f"{split}_*.png"):
        old.unlink()

    is_dev = split == "dev"
    prefix = "D" if is_dev else "E"
    id_stem = "DEV" if is_dev else "E0A"  # Both strictly valid Crockford Base32 (no I, L, O, U)

    def next_dyn(idx: int) -> tuple[str, str]:
        pid = f"PKG-0000{id_stem}{idx:05d}"
        return _dyn_payload(pid), pid

    def next_leg(idx: int, origin: str) -> tuple[str, dict[str, str]]:
        parcel_id = f"{prefix}{idx:03d}"
        return f"{parcel_id}|{origin}", {
            "parcel_id": parcel_id,
            "origin": origin,
            "zone": DEFAULT_ORIGIN_TO_ZONE[origin],
        }

    entries: list[dict[str, Any]] = []
    counter = 0

    def save_entry(
        category: str,
        img: np.ndarray,
        *,
        expected_status: str,
        expected_payload: str | None,
        expected_public_id: str | None,
        expected_legacy: dict[str, str] | None,
        label_meta: dict[str, Any],
        resolution: tuple[int, int],
        degradation_params: dict[str, Any],
    ) -> None:
        nonlocal counter
        counter += 1
        tag = "branded" if label_meta.get("branded") else "plain"
        fid = f"{split}_{counter:03d}_{category}_{tag}"
        fname = f"{fid}.png"
        ok = cv2.imwrite(str(out_dir / fname), img, [int(cv2.IMWRITE_PNG_COMPRESSION), 6])
        if not ok:
            raise RuntimeError(f"Failed to write {out_dir / fname}")
        entries.append({
            "id": fid,
            "filename": fname,
            "split": split,
            "category": category,
            "expected_status": expected_status,
            "expected_payload": expected_payload,
            "expected_public_id": expected_public_id,
            "expected_legacy": expected_legacy,
            "branded": bool(label_meta.get("branded", False)),
            "logo_modules": int(label_meta.get("logo_modules", 0)),
            "ppm": int(label_meta.get("ppm", 0)),
            "qr_version": int(label_meta.get("qr_version", 0)),
            "modules_count": int(label_meta.get("modules_count", 0)),
            "symbol_px": int(label_meta.get("symbol_px", 0)),
            "total_symbol_px_with_qz": int(label_meta.get("total_symbol_px_with_qz", 0)),
            "resolution": [resolution[0], resolution[1]],
            "degradation_params": degradation_params,
        })

    resolutions = ((640, 480), (1280, 720), (1920, 1080))
    origins = ("HN", "HCM", "DN")

    # 1. Clean (logo-free & branded, dynamic & legacy, all 3 resolutions)
    for i, res in enumerate(resolutions):
        for branded in (False, True):
            payload, pid = next_dyn(10 + i * 2 + int(branded))
            ppm = 4 if res == (640, 480) else (6 if res == (1280, 720) else 8)
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _place_on_canvas(_make_canvas(res, rng), label, rng=rng, jitter_px=12)
            save_entry(
                "clean", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"kind": "none"},
            )
    for branded in (False, True):
        payload, leg = next_leg(1 + int(branded), origins[0 if is_dev else 1])
        label, meta = render_qr_label(payload, ppm=6, branded=branded)
        res = (640, 480)
        img = _place_on_canvas(_make_canvas(res, rng), label, rng=rng, jitter_px=8)
        save_entry(
            "clean", img,
            expected_status="VALID_QR", expected_payload=payload,
            expected_public_id=None, expected_legacy=leg,
            label_meta=meta, resolution=res, degradation_params={"kind": "none", "legacy": True},
        )

    # 2. Gaussian blur (realistic camera defocus)
    gauss_specs = ((5, 1.2), (7, 1.6)) if is_dev else ((5, 1.35), (7, 1.8))
    for i, (ksize, sigma) in enumerate(gauss_specs):
        for branded in (False, True):
            payload, pid = next_dyn(20 + i * 2 + int(branded))
            res = resolutions[i % 2]
            ppm = 6 if res == (1280, 720) else 5
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _apply_gaussian_blur(_place_on_canvas(_make_canvas(res, rng), label, rng=rng), ksize, sigma)
            save_entry(
                "gaussian_blur", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"ksize": ksize, "sigma": sigma},
            )

    # 3. Motion blur
    motion_specs = ((7, 0.0), (11, 25.0)) if is_dev else ((9, 15.0), (11, -30.0))
    for i, (length, angle) in enumerate(motion_specs):
        for branded in (False, True):
            payload, pid = next_dyn(30 + i * 2 + int(branded))
            res = resolutions[(i + 1) % 2]
            label, meta = render_qr_label(payload, ppm=6, branded=branded)
            img = _apply_motion_blur(_place_on_canvas(_make_canvas(res, rng), label, rng=rng), length, angle)
            save_entry(
                "motion_blur", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"length": length, "angle_deg": angle},
            )

    # 4. Low contrast
    lc_specs = ((0.28, 120.0), (0.20, 145.0)) if is_dev else ((0.25, 130.0), (0.18, 155.0))
    for i, (alpha, beta) in enumerate(lc_specs):
        for branded in (False, True):
            payload, pid = next_dyn(40 + i * 2 + int(branded))
            res = resolutions[i % 2]
            label, meta = render_qr_label(payload, ppm=5, branded=branded)
            img = _apply_low_contrast(_place_on_canvas(_make_canvas(res, rng), label, rng=rng), alpha, beta)
            save_entry(
                "low_contrast", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"alpha": alpha, "beta": beta},
            )

    # 5. Uneven illumination (gradient shadow + glare hotspot)
    illum_specs = ((20.0, 0.25, 85.0), (-35.0, 0.20, 110.0)) if is_dev else ((40.0, 0.22, 95.0), (-55.0, 0.18, 120.0))
    for i, (angle, shadow_min, glare) in enumerate(illum_specs):
        for branded in (False, True):
            payload, pid = next_dyn(50 + i * 2 + int(branded))
            res = (1280, 720) if i == 0 else (640, 480)
            label, meta = render_qr_label(payload, ppm=5, branded=branded)
            img = _apply_uneven_illumination(
                _place_on_canvas(_make_canvas(res, rng), label, rng=rng), angle, shadow_min, glare
            )
            save_entry(
                "uneven_illumination", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={"angle_deg": angle, "shadow_min": shadow_min, "glare": glare},
            )

    # 6. Rotation (15, 30, 45 deg; negative angles in eval)
    rot_angles = (15.0, 30.0, 45.0) if is_dev else (-15.0, 30.0, -45.0)
    for i, angle in enumerate(rot_angles):
        for branded in (False, True):
            payload, pid = next_dyn(60 + i * 2 + int(branded))
            res = (640, 480) if i == 0 else (1280, 720)
            label, meta = render_qr_label(payload, ppm=5, branded=branded)
            img = _apply_rotation(_make_canvas(res, rng), label, angle)
            save_entry(
                "rotation", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"angle_deg": angle},
            )

    # 7. Perspective warp
    persp_specs = ((0.12, "top"), (0.18, "bottom")) if is_dev else ((0.14, "bottom"), (0.20, "top"))
    for i, (tilt, direction) in enumerate(persp_specs):
        for branded in (False, True):
            payload, pid = next_dyn(70 + i * 2 + int(branded))
            res = (1280, 720) if i == 0 else (640, 480)
            label, meta = render_qr_label(payload, ppm=6, branded=branded)
            img = _apply_perspective(_make_canvas(res, rng), label, tilt, direction)
            save_entry(
                "perspective", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res, degradation_params={"tilt_frac": tilt, "direction": direction},
            )

    # 8. Small QR across all 5 required PPM levels: 1, 2, 3, 4, 6
    # Use legacy payload for 1 PPM logo-free (V1 21x21 -> 21px modules region) and dynamic for 2..6 + 1 PPM branded.
    ppm_levels = (1, 2, 3, 4, 6)
    for i, ppm in enumerate(ppm_levels):
        for branded in (False, True):
            res = resolutions[i % len(resolutions)]
            if ppm == 1 and not branded:
                payload, leg = next_leg(10 + i, origins[i % 3])
                pid = None
            elif ppm == 1 and branded:
                # Branded requires >= V3 (29x29) for 7x7 logo center box
                payload, leg = next_leg(15 + i, origins[(i + 1) % 3])
                pid = None
            else:
                payload, pid = next_dyn(80 + i * 2 + int(branded))
                leg = None
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _place_on_canvas(_make_canvas(res, rng), label, rng=rng, jitter_px=15)
            save_entry(
                "small_qr_ppm", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=leg,
                label_meta=meta, resolution=res, degradation_params={"ppm": ppm},
            )

    # 9. Negative (no QR)
    neg_kinds = ("blank_white", "cardboard_noise", "finder_distractor", "parcel_no_qr")
    for i, kind in enumerate(neg_kinds):
        res = resolutions[i % len(resolutions)]
        img = _make_negative(kind, res, rng)
        save_entry(
            "negative", img,
            expected_status="QR_NOT_FOUND", expected_payload=None,
            expected_public_id=None, expected_legacy=None,
            label_meta={"branded": False}, resolution=res, degradation_params={"kind": kind},
        )

    # 10. Malformed payloads (must be decoded as INVALID_PAYLOAD, NEVER accepted as VALID_QR)
    malformed_payloads = (
        ("wrong_host", f"https://evil.example/p/PKG-0000{id_stem}00991"),
        ("http_scheme", f"http://{DEFAULT_HOSTNAME}/p/PKG-0000{id_stem}00992"),
        ("forbidden_crockford", f"https://{DEFAULT_HOSTNAME}/p/PKG-0000ILOU0099"),
        ("wrong_length", f"https://{DEFAULT_HOSTNAME}/p/PKG-12345"),
        ("broken_legacy_no_pipe", "P001"),
        ("broken_legacy_multi_pipe", "a|b|c"),
        ("broken_legacy_empty_id", "|HN"),
        ("unknown_origin", "P001|XX"),
        ("plain_text", "NOT_A_PARCEL"),
    )
    for i, (reason, bad_payload) in enumerate(malformed_payloads):
        res = (640, 480) if i % 2 == 0 else (1280, 720)
        label, meta = render_qr_label(bad_payload, ppm=5, branded=False)
        img = _place_on_canvas(_make_canvas(res, rng), label, rng=rng)
        save_entry(
            "malformed", img,
            expected_status="INVALID_PAYLOAD", expected_payload=bad_payload,
            expected_public_id=None, expected_legacy=None,
            label_meta=meta, resolution=res, degradation_params={"reason": reason},
        )

    manifest = {
        "split": split,
        "seed": seed,
        "frozen": not is_dev,
        "hostname": DEFAULT_HOSTNAME,
        "origin_to_zone": DEFAULT_ORIGIN_TO_ZONE,
        "total_images": len(entries),
        "images": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _apply_sensor_noise(img: np.ndarray, sigma: float, rng: random.Random) -> np.ndarray:
    np_rng = np.random.default_rng(rng.randint(0, 2**31 - 1))
    noise = np_rng.normal(0.0, sigma, size=img.shape)
    return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def _apply_jpeg_roundtrip(img: np.ndarray, quality: int) -> np.ndarray:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError(f"JPEG encode failed at quality={quality}")
    decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if decoded is None:
        raise RuntimeError(f"JPEG decode failed at quality={quality}")
    return decoded


def build_hard_split(out_dir: Path, seed: int = 17023) -> dict[str, Any]:
    """Generate the frozen held-out combined-degradation benchmark split (qr_hard).

    All degradation tiers are defined upfront from realistic camera/label conditions
    before running any decoder. Do NOT modify or tune this split after benchmarking.
    """
    split = "hard"
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"{split}_*.png"):
        old.unlink()

    id_stem = "HRD"  # Strictly valid Crockford Base32 (no I, L, O, U)

    def next_dyn(idx: int) -> tuple[str, str]:
        pid = f"PKG-0000{id_stem}{idx:05d}"
        return _dyn_payload(pid), pid

    entries: list[dict[str, Any]] = []
    counter = 0

    def save_entry(
        category: str,
        img: np.ndarray,
        *,
        expected_status: str,
        expected_payload: str | None,
        expected_public_id: str | None,
        expected_legacy: dict[str, str] | None,
        label_meta: dict[str, Any],
        resolution: tuple[int, int],
        degradation_params: dict[str, Any],
    ) -> None:
        nonlocal counter
        counter += 1
        tag = "branded" if label_meta.get("branded") else "plain"
        fid = f"{split}_{counter:03d}_{category}_{tag}"
        fname = f"{fid}.png"
        ok = cv2.imwrite(str(out_dir / fname), img, [int(cv2.IMWRITE_PNG_COMPRESSION), 6])
        if not ok:
            raise RuntimeError(f"Failed to write {out_dir / fname}")
        entries.append({
            "id": fid,
            "filename": fname,
            "split": split,
            "category": category,
            "expected_status": expected_status,
            "expected_payload": expected_payload,
            "expected_public_id": expected_public_id,
            "expected_legacy": expected_legacy,
            "branded": bool(label_meta.get("branded", False)),
            "logo_modules": int(label_meta.get("logo_modules", 0)),
            "ppm": int(label_meta.get("ppm", 0)),
            "qr_version": int(label_meta.get("qr_version", 0)),
            "modules_count": int(label_meta.get("modules_count", 0)),
            "symbol_px": int(label_meta.get("symbol_px", 0)),
            "total_symbol_px_with_qz": int(label_meta.get("total_symbol_px_with_qz", 0)),
            "resolution": [resolution[0], resolution[1]],
            "degradation_params": degradation_params,
        })

    # 1. combo_blur_low_contrast_rot_small (8 fixtures)
    combo1_specs = (
        ("gaussian", (640, 480), 3, 22.0, (5, 1.1), (0.30, 120.0)),
        ("gaussian", (640, 480), 2, -32.0, (5, 1.3), (0.22, 135.0)),
        ("motion", (1280, 720), 3, 18.0, (7, 15.0), (0.28, 125.0)),
        ("motion", (640, 480), 2, -28.0, (9, -25.0), (0.20, 140.0)),
    )
    for i, (blur_kind, res, ppm, rot, blur_p, (alpha, beta)) in enumerate(combo1_specs):
        for branded in (False, True):
            payload, pid = next_dyn(100 + i * 2 + int(branded))
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _apply_rotation(_make_canvas(res, rng), label, rot)
            if blur_kind == "gaussian":
                img = _apply_gaussian_blur(img, blur_p[0], blur_p[1])
            else:
                img = _apply_motion_blur(img, blur_p[0], blur_p[1])
            img = _apply_low_contrast(img, alpha, beta)
            save_entry(
                "combo_blur_low_contrast_rot_small", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={
                    "blur_kind": blur_kind, "blur_params": list(blur_p),
                    "rot_deg": rot, "ppm": ppm, "alpha": alpha, "beta": beta,
                },
            )

    # 2. combo_glare_uneven_perspective (8 fixtures)
    combo2_specs = (
        ((1280, 720), 4, (0.16, "top"), (35.0, 0.20, 115.0), None, None),
        ((640, 480), 3, (0.22, "bottom"), (-45.0, 0.15, 140.0), (3, 0.8), None),
        ((1280, 720), 4, (0.18, "top"), (25.0, 0.22, 105.0), None, (0.25, 125.0)),
        ((640, 480), 3, (0.24, "bottom"), (-50.0, 0.18, 130.0), None, (0.18, 140.0)),
    )
    for i, (res, ppm, (tilt, direction), (ang, sh, gl), gauss_p, lc_p) in enumerate(combo2_specs):
        for branded in (False, True):
            payload, pid = next_dyn(200 + i * 2 + int(branded))
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _apply_perspective(_make_canvas(res, rng), label, tilt, direction)
            if lc_p is not None:
                img = _apply_low_contrast(img, lc_p[0], lc_p[1])
            img = _apply_uneven_illumination(img, ang, sh, gl)
            if gauss_p is not None:
                img = _apply_gaussian_blur(img, gauss_p[0], gauss_p[1])
            save_entry(
                "combo_glare_uneven_perspective", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={
                    "ppm": ppm, "tilt_frac": tilt, "direction": direction,
                    "illum": [ang, sh, gl],
                    "gauss": list(gauss_p) if gauss_p else None,
                    "low_contrast": list(lc_p) if lc_p else None,
                },
            )

    # 3. combo_logo_blur_lowres (6 fixtures)
    combo3_specs = (
        (3, ("gaussian", (5, 1.25))),
        (2, ("gaussian", (5, 1.05))),
        (2, ("motion_gaussian", (7, 10.0, 3, 0.8))),
    )
    for i, (ppm, (kind, p)) in enumerate(combo3_specs):
        for branded in (False, True):
            res = (640, 480)
            payload, pid = next_dyn(300 + i * 2 + int(branded))
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _place_on_canvas(_make_canvas(res, rng), label, rng=rng, jitter_px=10)
            if kind == "gaussian":
                img = _apply_gaussian_blur(img, p[0], p[1])
            else:
                img = _apply_motion_blur(img, p[0], p[1])
                img = _apply_gaussian_blur(img, p[2], p[3])
            save_entry(
                "combo_logo_blur_lowres", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={"ppm": ppm, "blur_kind": kind, "params": list(p)},
            )

    # 4. combo_glare_blur_noise_small (4 fixtures)
    combo4_specs = (
        (3, 12.0, (5, 1.0), (0.26, 110.0), 8.0),
        (2, -20.0, (3, 0.9), (0.22, 120.0), 12.0),
    )
    for i, (ppm, rot, (k, sig), (alpha, beta), noise_sigma) in enumerate(combo4_specs):
        for branded in (False, True):
            res = (640, 480)
            payload, pid = next_dyn(400 + i * 2 + int(branded))
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _apply_rotation(_make_canvas(res, rng), label, rot)
            img = _apply_gaussian_blur(img, k, sig)
            img = _apply_low_contrast(img, alpha, beta)
            img = _apply_sensor_noise(img, noise_sigma, rng)
            save_entry(
                "combo_glare_blur_noise_small", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={
                    "ppm": ppm, "rot_deg": rot, "gauss": [k, sig],
                    "low_contrast": [alpha, beta], "noise_sigma": noise_sigma,
                },
            )

    # 5. combo_jpeg_blur_perspective (4 fixtures)
    combo5_specs = (
        ((1280, 720), 3, (0.18, "top"), (30.0, 0.22, 110.0), None, None, 40),
        ((640, 480), 2, (0.20, "bottom"), None, (3, 0.85), (0.26, 125.0), 30),
    )
    for i, (res, ppm, (tilt, direction), illum_p, gauss_p, lc_p, jpeg_q) in enumerate(combo5_specs):
        for branded in (False, True):
            payload, pid = next_dyn(500 + i * 2 + int(branded))
            label, meta = render_qr_label(payload, ppm=ppm, branded=branded)
            img = _apply_perspective(_make_canvas(res, rng), label, tilt, direction)
            if gauss_p is not None:
                img = _apply_gaussian_blur(img, gauss_p[0], gauss_p[1])
            if lc_p is not None:
                img = _apply_low_contrast(img, lc_p[0], lc_p[1])
            if illum_p is not None:
                img = _apply_uneven_illumination(img, illum_p[0], illum_p[1], illum_p[2])
            img = _apply_jpeg_roundtrip(img, jpeg_q)
            save_entry(
                "combo_jpeg_blur_perspective", img,
                expected_status="VALID_QR", expected_payload=payload,
                expected_public_id=pid, expected_legacy=None,
                label_meta=meta, resolution=res,
                degradation_params={
                    "ppm": ppm, "tilt_frac": tilt, "direction": direction,
                    "illum": list(illum_p) if illum_p else None,
                    "gauss": list(gauss_p) if gauss_p else None,
                    "low_contrast": list(lc_p) if lc_p else None,
                    "jpeg_quality": jpeg_q,
                },
            )

    # 6. negative (4 fixtures)
    neg_specs = (
        ("blank_white", (640, 480), None),
        ("cardboard_noise", (1280, 720), None),
        ("finder_distractor", (640, 480), "blur"),
        ("parcel_no_qr", (1280, 720), "illum"),
    )
    for kind, res, extra in neg_specs:
        img = _make_negative(kind, res, rng)
        if extra == "blur":
            img = _apply_gaussian_blur(img, 5, 1.2)
        elif extra == "illum":
            img = _apply_uneven_illumination(img, 30.0, 0.25, 90.0)
        save_entry(
            "negative", img,
            expected_status="QR_NOT_FOUND", expected_payload=None,
            expected_public_id=None, expected_legacy=None,
            label_meta={"branded": False}, resolution=res,
            degradation_params={"kind": kind, "extra": extra},
        )

    # 7. malformed (6 fixtures — mild rotation/blur, must NEVER produce false accepts)
    malformed_payloads = (
        ("wrong_host", f"https://evil.example/p/PKG-0000{id_stem}00991"),
        ("http_scheme", f"http://{DEFAULT_HOSTNAME}/p/PKG-0000{id_stem}00992"),
        ("forbidden_crockford", f"https://{DEFAULT_HOSTNAME}/p/PKG-0000ILOU0099"),
        ("wrong_length", f"https://{DEFAULT_HOSTNAME}/p/PKG-12345"),
        ("broken_legacy_no_pipe", "H001"),
        ("unknown_origin", "H001|XX"),
    )
    for i, (reason, bad_payload) in enumerate(malformed_payloads):
        res = (640, 480) if i % 2 == 0 else (1280, 720)
        label, meta = render_qr_label(bad_payload, ppm=4, branded=False)
        img = _apply_rotation(_make_canvas(res, rng), label, 10.0 if i % 2 == 0 else -12.0)
        img = _apply_gaussian_blur(img, 3, 0.7)
        save_entry(
            "malformed", img,
            expected_status="INVALID_PAYLOAD", expected_payload=bad_payload,
            expected_public_id=None, expected_legacy=None,
            label_meta=meta, resolution=res,
            degradation_params={"reason": reason, "rot_deg": 10.0 if i % 2 == 0 else -12.0, "blur": [3, 0.7]},
        )

    manifest = {
        "split": split,
        "seed": seed,
        "frozen": True,
        "hostname": DEFAULT_HOSTNAME,
        "origin_to_zone": DEFAULT_ORIGIN_TO_ZONE,
        "total_images": len(entries),
        "images": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic Phase 3A QR fixture sets.")
    parser.add_argument("--out-root", type=Path, default=Path("tests/fixtures"))
    parser.add_argument("--splits", nargs="+", choices=("dev", "eval", "hard"), default=("dev", "eval"))
    args = parser.parse_args()

    seeds = {"dev": 3001, "eval": 9007, "hard": 17023}
    for split in args.splits:
        target = args.out_root / f"qr_{split}"
        if split == "hard":
            manifest = build_hard_split(target, seeds[split])
        else:
            manifest = build_split(split, target, seeds[split])
        print(f"Generated {manifest['total_images']} fixtures in {target} (seed={seeds[split]}, frozen={manifest['frozen']})")


if __name__ == "__main__":
    main()
