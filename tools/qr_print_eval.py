"""Phase 4A frozen synthetic QR print evaluation (ECC M/Q/H x logo OFF/ON x 30/40/50 mm).

Uses the same SYNTHETIC methodology as qr_hard with a NEW seed (41029) and a
separate frozen split at tests/fixtures/qr_print/. Renders labels directly from
backend/app/services/qr_print.py vector SVGs at 300 DPI via PyMuPDF, then scales
proportionally to physical mm at realistic webcam working distances so V3/V4/V5
and 30/40/50 mm preserve exact relative module sizes in camera pixels.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import sys
from typing import Any

import cv2
import numpy as np
import pymupdf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.qr_contract import canonical_payload
from backend.app.services.qr_print import (
    LabelDecodeError,
    TEST_HOSTNAME,
    qr_metrics,
    qr_svg,
)
from qr.staged_decoder import STATUS_VALID, StagedQRDecoder
from tools.qr_fixture_gen import (
    _apply_gaussian_blur,
    _apply_low_contrast,
    _apply_motion_blur,
    _apply_perspective,
    _apply_rotation,
    _apply_uneven_illumination,
    _make_canvas,
)

SPLIT_NAME = "print"
SPLIT_SEED = 41029
SIZES_MM = (30, 40, 50)
ECC_LIST = ("M", "Q", "H")
LOGO_STATES = (False, True)
DEGRADATIONS = (
    "blur_low_contrast_rot",
    "motion_blur_low_contrast",
    "uneven_light_glare_persp",
    "lowres_distant_blur",
    "jpeg_blur_persp",
    "stress_blur_noise_contrast",
)

# Deterministic camera working distance scale (pixels per mm):
# 3.6 px/mm -> 30mm label is 108px (~2.4-2.9 px/mod), 50mm label is 180px (~4.0-4.9 px/mod).
# 2.6 px/mm -> 30mm label is 78px (~1.7-2.1 px/mod), 50mm label is 130px (~2.9-3.5 px/mod).
BASE_PX_PER_MM = 3.6
DISTANT_PX_PER_MM = 2.6


def _render_svg_to_bgr(svg_bytes: bytes, px_per_mm: float, size_mm: int) -> np.ndarray:
    with pymupdf.open(stream=svg_bytes, filetype="svg") as source:
        with pymupdf.open(stream=source.convert_to_pdf(), filetype="pdf") as vector:
            pixmap = vector[0].get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
            gray = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width).copy()
    target_px = max(32, int(round(size_mm * px_per_mm)))
    scaled = cv2.resize(gray, (target_px, target_px), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(scaled, cv2.COLOR_GRAY2BGR)


def _apply_degradation(
    kind: str,
    svg_bytes: bytes,
    size_mm: int,
    rng: random.Random,
    np_rng: np.random.Generator,
) -> tuple[np.ndarray, float, dict[str, Any]]:
    res = (640, 480)
    canvas = _make_canvas(res, rng)

    if kind == "blur_low_contrast_rot":
        px_per_mm = BASE_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_rotation(canvas, label, angle_deg=18.0)
        img = _apply_gaussian_blur(img, 3, 0.85)
        img = _apply_low_contrast(img, alpha=0.45, beta=105.0)
        params = {"px_per_mm": px_per_mm, "rot_deg": 18.0, "gauss": [3, 0.85], "alpha": 0.45, "beta": 105.0}
    elif kind == "motion_blur_low_contrast":
        px_per_mm = BASE_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_rotation(canvas, label, angle_deg=-10.0)
        img = _apply_motion_blur(img, 5, 12.0)
        img = _apply_low_contrast(img, alpha=0.50, beta=95.0)
        params = {"px_per_mm": px_per_mm, "rot_deg": -10.0, "motion": [5, 12.0], "alpha": 0.50, "beta": 95.0}
    elif kind == "uneven_light_glare_persp":
        px_per_mm = BASE_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_perspective(canvas, label, tilt_frac=0.16, direction="top")
        img = _apply_uneven_illumination(img, angle_deg=30.0, shadow_min=0.28, glare=95.0)
        params = {"px_per_mm": px_per_mm, "tilt_frac": 0.16, "illum": [30.0, 0.28, 95.0]}
    elif kind == "lowres_distant_blur":
        px_per_mm = DISTANT_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_rotation(canvas, label, angle_deg=6.0)
        img = _apply_gaussian_blur(img, 3, 0.65)
        params = {"px_per_mm": px_per_mm, "rot_deg": 6.0, "gauss": [3, 0.65]}
    elif kind == "jpeg_blur_persp":
        px_per_mm = BASE_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_perspective(canvas, label, tilt_frac=0.14, direction="bottom")
        img = _apply_gaussian_blur(img, 3, 0.6)
        ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 35])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        img = cv2.imdecode(enc, cv2.IMREAD_COLOR)
        params = {"px_per_mm": px_per_mm, "tilt_frac": 0.14, "gauss": [3, 0.6], "jpeg_quality": 35}
    elif kind == "stress_blur_noise_contrast":
        px_per_mm = DISTANT_PX_PER_MM
        label = _render_svg_to_bgr(svg_bytes, px_per_mm, size_mm)
        img = _apply_rotation(canvas, label, angle_deg=-15.0)
        img = _apply_gaussian_blur(img, 3, 0.75)
        img = _apply_low_contrast(img, alpha=0.40, beta=110.0)
        noise = np_rng.normal(0.0, 7.0, img.shape).astype(np.float32)
        img = np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)
        params = {"px_per_mm": px_per_mm, "rot_deg": -15.0, "gauss": [3, 0.75], "alpha": 0.40, "beta": 110.0, "noise_sigma": 7.0}
    else:
        raise ValueError(f"Unknown degradation: {kind}")

    return img, px_per_mm, params


def build_and_eval(out_dir: Path, *, budget_ms: float = 80.0) -> dict[str, Any]:
    rng = random.Random(SPLIT_SEED)
    np_rng = np.random.default_rng(SPLIT_SEED)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("prt_*.png"):
        old.unlink()

    entries: list[dict[str, Any]] = []
    render_failures: list[dict[str, Any]] = []
    combo_idx = 0
    img_idx = 0

    for size_mm in SIZES_MM:
        for ecc in ECC_LIST:
            for branded in LOGO_STATES:
                combo_idx += 1
                public_id = f"PKG-0000PRT{combo_idx:05d}"
                payload = canonical_payload(TEST_HOSTNAME, public_id)
                geom = qr_metrics(public_id, size_mm=size_mm, ecc=ecc, hostname=TEST_HOSTNAME)
                try:
                    svg_bytes = qr_svg(public_id, branded=branded, size_mm=size_mm, ecc=ecc, hostname=TEST_HOSTNAME)
                except LabelDecodeError:
                    render_failures.append({
                        "size_mm": size_mm,
                        "ecc": ecc,
                        "branded": branded,
                        "public_id": public_id,
                    })
                    continue

                for deg in DEGRADATIONS:
                    img_idx += 1
                    img, px_per_mm, params = _apply_degradation(deg, svg_bytes, size_mm, rng, np_rng)
                    logo_tag = "branded" if branded else "plain"
                    fid = f"prt_{img_idx:03d}_{size_mm}mm_ecc{ecc}_{logo_tag}_{deg}"
                    fname = f"{fid}.png"
                    ok = cv2.imwrite(str(out_dir / fname), img, [int(cv2.IMWRITE_PNG_COMPRESSION), 6])
                    if not ok:
                        raise RuntimeError(f"Failed to write {out_dir / fname}")
                    entries.append({
                        "id": fid,
                        "filename": fname,
                        "split": SPLIT_NAME,
                        "category": deg,
                        "expected_status": "VALID_QR",
                        "expected_payload": payload,
                        "expected_public_id": public_id,
                        "size_mm": size_mm,
                        "ecc": ecc,
                        "branded": branded,
                        "qr_version": geom["qr_version"],
                        "modules_count": geom["modules_count"],
                        "module_mm": geom["module_mm"],
                        "symbol_mm": geom["symbol_mm"],
                        "quiet_zone_mm": geom["quiet_zone_mm"],
                        "effective_ppm": round(geom["module_mm"] * px_per_mm, 2),
                        "resolution": [640, 480],
                        "degradation_params": params,
                    })

    # Evaluate using warmed StagedQRDecoder (full + lean) and raw zxing_cpp.
    import zxingcpp

    dec_full = StagedQRDecoder(
        hostname=TEST_HOSTNAME,
        mode="dynamic",
        time_budget_ms=budget_ms,
        duplicate_cooldown_s=0.0,
        profile="full",
    )
    dec_lean = StagedQRDecoder(
        hostname=TEST_HOSTNAME,
        mode="dynamic",
        time_budget_ms=budget_ms,
        duplicate_cooldown_s=0.0,
        profile="lean",
    )
    warmup = np.full((64, 64, 3), 255, dtype=np.uint8)
    dec_full.decode(warmup, camera_session_id=0, frame_seq=0, parcel_boundary_id="w", enable_multiframe=False)
    dec_lean.decode(warmup, camera_session_id=0, frame_seq=0, parcel_boundary_id="w", enable_multiframe=False)

    matrix: dict[str, dict[str, Any]] = {}
    false_accepts = 0
    for e in entries:
        img = cv2.imread(str(out_dir / e["filename"]))
        key = f"{e['size_mm']}mm_ECC-{e['ecc']}_{'logo_on' if e['branded'] else 'logo_off'}"
        cell = matrix.setdefault(key, {
            "size_mm": e["size_mm"],
            "ecc": e["ecc"],
            "branded": e["branded"],
            "qr_version": e["qr_version"],
            "modules_count": e["modules_count"],
            "module_mm": e["module_mm"],
            "quiet_zone_mm": e["quiet_zone_mm"],
            "total": 0,
            "zxing_ok": 0,
            "full_ok": 0,
            "lean_ok": 0,
            "lean_lats": [],
        })
        cell["total"] += 1

        zx_res = zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode)
        zx_txt = (zx_res[0].text or "") if zx_res else ""
        if zx_txt == e["expected_payload"]:
            cell["zxing_ok"] += 1
        elif zx_txt and zx_txt.startswith(f"https://{TEST_HOSTNAME}/p/"):
            false_accepts += 1

        rf = dec_full.decode(img, camera_session_id=1, frame_seq=1, parcel_boundary_id="prt", enable_multiframe=False)
        if rf.status == STATUS_VALID and rf.raw_text == e["expected_payload"]:
            cell["full_ok"] += 1
        elif rf.status == STATUS_VALID:
            false_accepts += 1

        rl = dec_lean.decode(img, camera_session_id=1, frame_seq=1, parcel_boundary_id="prt", enable_multiframe=False)
        cell["lean_lats"].append(rl.latency_ms)
        if rl.status == STATUS_VALID and rl.raw_text == e["expected_payload"]:
            cell["lean_ok"] += 1
        elif rl.status == STATUS_VALID:
            false_accepts += 1

    summary_rows = []
    for key, cell in matrix.items():
        n = cell["total"]
        summary_rows.append({
            "combo": key,
            "size_mm": cell["size_mm"],
            "ecc": cell["ecc"],
            "branded": cell["branded"],
            "qr_version": cell["qr_version"],
            "modules_count": cell["modules_count"],
            "module_mm": cell["module_mm"],
            "quiet_zone_mm": cell["quiet_zone_mm"],
            "total": n,
            "zxing_ok": cell["zxing_ok"],
            "zxing_pct": round(100.0 * cell["zxing_ok"] / n, 2),
            "full_ok": cell["full_ok"],
            "full_pct": round(100.0 * cell["full_ok"] / n, 2),
            "lean_ok": cell["lean_ok"],
            "lean_pct": round(100.0 * cell["lean_ok"] / n, 2),
            "lean_avg_ms": round(float(np.mean(cell["lean_lats"])), 2),
        })

    manifest = {
        "split": SPLIT_NAME,
        "seed": SPLIT_SEED,
        "frozen": True,
        "provenance": "SYNTHETIC",
        "hostname": TEST_HOSTNAME,
        "total_images": len(entries),
        "render_failures": render_failures,
        "false_accepts": false_accepts,
        "images": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return {
        "provenance": "SYNTHETIC",
        "seed": SPLIT_SEED,
        "total_images": len(entries),
        "render_failures": render_failures,
        "false_accepts": false_accepts,
        "rows": summary_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate ECC M/Q/H x logo x size preset on frozen qr_print split.")
    parser.add_argument("--out-dir", type=Path, default=Path("tests/fixtures/qr_print"))
    parser.add_argument("--out-json", type=Path, default=Path("dist/qr_print_ecc_matrix.json"))
    args = parser.parse_args()

    res = build_and_eval(args.out_dir)
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")

    print(f"\n=== Phase 4A Print ECC Matrix (SYNTHETIC | seed={res['seed']} | n={res['total_images']} | false_acc={res['false_accepts']}) ===")
    if res["render_failures"]:
        print(f"RENDER FAILURES (300 DPI self-check): {res['render_failures']}")
    print(f"{'Combo':22s} {'Ver':>3s} {'Mod':>5s} {'mm/m':>6s} {'QZmm':>5s} {'zx':>8s} {'full':>8s} {'lean':>8s} {'ms':>6s}")
    for r in res["rows"]:
        print(
            f"{r['combo']:22s} V{r['qr_version']:<2d} {r['modules_count']:>2d}x{r['modules_count']:<2d} "
            f"{r['module_mm']:6.3f} {r['quiet_zone_mm']:5.2f} "
            f"{r['zxing_ok']:2d}/{r['total']:<2d}({r['zxing_pct']:3.0f}) "
            f"{r['full_ok']:2d}/{r['total']:<2d}({r['full_pct']:3.0f}) "
            f"{r['lean_ok']:2d}/{r['total']:<2d}({r['lean_pct']:3.0f}) "
            f"{r['lean_avg_ms']:6.1f}"
        )


if __name__ == "__main__":
    main()
