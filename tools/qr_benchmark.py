"""Benchmark QR decoders on deterministic dev/eval fixtures and optional real photos.

Reports strictly separated sections:
- SYNTHETIC (dev split, frozen eval split)
- SYNTHETIC breakdown: logo_free vs production_logo
- SYNTHETIC breakdown: per-PPM (1, 2, 3, 4, 6)
- HARDWARE / REAL (tests/fixtures/qr_real/ if images are present)

Strict payload validation mirrors backend/app/qr_contract.py and qr/decoder.py
so malformed/wrong payloads NEVER count as valid and any false accept is flagged.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable

import cv2
import numpy as np

# Allow running directly as `python tools/qr_benchmark.py` from repo root.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_HOSTNAME = "kiloarm.qd.je"
PUBLIC_ID_RE = re.compile(r"^PKG-[0-9A-HJKMNP-TV-Z]{12}$", re.ASCII)
LEGACY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$", re.ASCII)
DEFAULT_ORIGIN_TO_ZONE = {"HN": "A", "HCM": "B", "DN": "C"}
REAL_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp")

try:
    import zxingcpp  # type: ignore[import-not-found]
except ImportError:
    zxingcpp = None


def _strict_classify(
    text: str,
    *,
    hostname: str = DEFAULT_HOSTNAME,
    origin_to_zone: dict[str, str] = DEFAULT_ORIGIN_TO_ZONE,
) -> tuple[str, str | None, dict[str, str] | None]:
    """Return (status, public_id, legacy) using the strict repo contract."""
    if not text:
        return "QR_NOT_FOUND", None, None
    prefix = f"https://{hostname}/p/"
    if text.startswith(prefix):
        pid = text[len(prefix):]
        if PUBLIC_ID_RE.fullmatch(pid):
            return "VALID_QR", pid, None
        return "INVALID_PAYLOAD", None, None
    parts = text.strip().split("|")
    if len(parts) == 2 and parts[0] and parts[1]:
        parcel_id, origin = parts[0], parts[1]
        zone = origin_to_zone.get(origin)
        if LEGACY_ID_RE.fullmatch(parcel_id) and zone is not None:
            return "VALID_QR", None, {"parcel_id": parcel_id, "origin": origin, "zone": zone}
    return "INVALID_PAYLOAD", None, None


def _make_raw_decoders() -> dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]]:
    """Return decoder callables returning (raw_text, detected_flag, latency_ms, budget_exceeded)."""
    cv2_det = cv2.QRCodeDetector()
    aruco_det = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None

    def run_cv2(frame: np.ndarray) -> tuple[str, bool, float, bool]:
        t0 = time.perf_counter()
        text, corners, _ = cv2_det.detectAndDecode(frame)
        ms = (time.perf_counter() - t0) * 1000.0
        detected = corners is not None and len(corners) > 0
        return (text or ""), detected, ms, False

    def run_aruco(frame: np.ndarray) -> tuple[str, bool, float, bool]:
        t0 = time.perf_counter()
        text, corners, _ = aruco_det.detectAndDecode(frame)
        ms = (time.perf_counter() - t0) * 1000.0
        detected = corners is not None and len(corners) > 0
        return (text or ""), detected, ms, False

    decoders: dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]] = {
        "cv2_baseline": run_cv2,
    }
    if aruco_det is not None:
        decoders["cv2_aruco"] = run_aruco

    if zxingcpp is not None:
        def run_zxing(frame: np.ndarray) -> tuple[str, bool, float, bool]:
            t0 = time.perf_counter()
            results = zxingcpp.read_barcodes(frame, formats=zxingcpp.BarcodeFormat.QRCode)
            ms = (time.perf_counter() - t0) * 1000.0
            if results:
                return (results[0].text or ""), True, ms, False
            return "", False, ms, False

        decoders["zxing_cpp"] = run_zxing

    return decoders


def _make_staged_decoders(budget_ms: float) -> dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]]:
    try:
        from qr.staged_decoder import StagedQRDecoder
    except ImportError:
        return {}

    decoders: dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]] = {}

    def make_runner(use_zxing: bool):
        def _run(frame: np.ndarray) -> tuple[str, bool, float, bool]:
            dec = StagedQRDecoder(
                time_budget_ms=budget_ms,
                use_zxing=use_zxing,
                duplicate_cooldown_s=0.0,
            )
            res = dec.decode(frame, camera_session_id=1, frame_seq=1, parcel_boundary_id="bench")
            return res.raw_text or "", res.status != "QR_NOT_FOUND", res.latency_ms, res.budget_exceeded
        return _run

    decoders["staged_opencv"] = make_runner(False)
    if zxingcpp is not None:
        decoders["staged_hybrid"] = make_runner(True)
    return decoders


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    if total == 0:
        return {
            "total": 0,
            "correct": 0,
            "success_rate_pct": 0.0,
            "avg_ms": 0.0,
            "p95_ms": 0.0,
            "incorrectly_accepted": 0,
            "budget_overruns": 0,
        }
    correct = sum(1 for r in records if r["correct"])
    latencies = np.asarray([r["latency_ms"] for r in records], dtype=np.float64)
    false_accepts = sum(1 for r in records if r["incorrectly_accepted"])
    overruns = sum(1 for r in records if r["budget_exceeded"])
    return {
        "total": total,
        "correct": correct,
        "success_rate_pct": round(100.0 * correct / total, 2),
        "avg_ms": round(float(latencies.mean()), 2),
        "p95_ms": round(float(np.percentile(latencies, 95)), 2),
        "incorrectly_accepted": false_accepts,
        "budget_overruns": overruns,
    }


def benchmark_manifest(
    fixture_dir: Path,
    decoders: dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]],
) -> dict[str, Any]:
    manifest_path = fixture_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    hostname = manifest.get("hostname", DEFAULT_HOSTNAME)
    origin_to_zone = manifest.get("origin_to_zone", DEFAULT_ORIGIN_TO_ZONE)
    images = manifest["images"]

    out: dict[str, Any] = {
        "split": manifest["split"],
        "seed": manifest.get("seed"),
        "frozen": bool(manifest.get("frozen", False)),
        "provenance": "SYNTHETIC",
        "total_images": len(images),
        "decoders": {},
    }

    for dec_name, dec_fn in decoders.items():
        records: list[dict[str, Any]] = []
        for entry in images:
            img = cv2.imread(str(fixture_dir / entry["filename"]))
            if img is None:
                raise FileNotFoundError(fixture_dir / entry["filename"])
            raw_text, detected, latency_ms, budget_exceeded = dec_fn(img)
            status, pub_id, leg = _strict_classify(
                raw_text, hostname=hostname, origin_to_zone=origin_to_zone
            )
            if status == "QR_NOT_FOUND" and detected:
                status = "QR_DETECTED_UNREADABLE"

            exp_status = entry["expected_status"]
            exp_payload = entry.get("expected_payload")
            if exp_status == "VALID_QR":
                correct = status == "VALID_QR" and raw_text == exp_payload
                incorrectly_accepted = status == "VALID_QR" and raw_text != exp_payload
            elif exp_status == "INVALID_PAYLOAD":
                # Accepting a malformed payload as VALID_QR is a forbidden false accept.
                incorrectly_accepted = status == "VALID_QR"
                correct = not incorrectly_accepted and (status in ("INVALID_PAYLOAD", "QR_NOT_FOUND", "QR_DETECTED_UNREADABLE"))
            else:  # QR_NOT_FOUND
                incorrectly_accepted = status == "VALID_QR"
                correct = not incorrectly_accepted and status in ("QR_NOT_FOUND", "QR_DETECTED_UNREADABLE")

            records.append({
                "id": entry["id"],
                "category": entry["category"],
                "expected_status": exp_status,
                "branded": bool(entry.get("branded", False)),
                "ppm": int(entry.get("ppm", 0)),
                "actual_status": status,
                "correct": correct,
                "incorrectly_accepted": incorrectly_accepted,
                "latency_ms": latency_ms,
                "budget_exceeded": budget_exceeded,
                "public_id": pub_id,
                "legacy": leg,
            })

        by_category: dict[str, Any] = {}
        for cat in sorted({r["category"] for r in records}):
            by_category[cat] = _summarize([r for r in records if r["category"] == cat])

        degraded_recs = [
            r for r in records
            if r["expected_status"] == "VALID_QR" and r["category"] != "clean"
        ]
        clean_recs = [r for r in records if r["category"] == "clean"]
        valid_recs = [r for r in records if r["expected_status"] == "VALID_QR"]

        by_logo = {
            "logo_free": _summarize([r for r in valid_recs if not r["branded"]]),
            "production_logo": _summarize([r for r in valid_recs if r["branded"]]),
        }
        by_logo_degraded = {
            "logo_free": _summarize([r for r in degraded_recs if not r["branded"]]),
            "production_logo": _summarize([r for r in degraded_recs if r["branded"]]),
        }
        by_ppm: dict[str, Any] = {}
        for ppm in sorted({r["ppm"] for r in records if r["category"] == "small_qr_ppm"}):
            by_ppm[str(ppm)] = _summarize(
                [r for r in records if r["category"] == "small_qr_ppm" and r["ppm"] == ppm]
            )
            by_ppm[f"{ppm}_logo_free"] = _summarize(
                [r for r in records if r["category"] == "small_qr_ppm" and r["ppm"] == ppm and not r["branded"]]
            )
            by_ppm[f"{ppm}_production_logo"] = _summarize(
                [r for r in records if r["category"] == "small_qr_ppm" and r["ppm"] == ppm and r["branded"]]
            )

        malformed_recs = [r for r in records if r["expected_status"] == "INVALID_PAYLOAD"]
        negative_recs = [r for r in records if r["expected_status"] == "QR_NOT_FOUND"]

        out["decoders"][dec_name] = {
            "overall_valid": _summarize(valid_recs),
            "clean": _summarize(clean_recs),
            "degraded": _summarize(degraded_recs),
            "degraded_no_1ppm": _summarize([r for r in degraded_recs if not (r["category"] == "small_qr_ppm" and r["ppm"] == 1)]),
            "malformed_rejected": _summarize(malformed_recs),
            "negative_rejected": _summarize(negative_recs),
            "incorrectly_accepted_total": sum(1 for r in records if r["incorrectly_accepted"]),
            "budget_overruns_total": sum(1 for r in records if r["budget_exceeded"]),
            "by_category": by_category,
            "by_logo_all_valid": by_logo,
            "by_logo_degraded": by_logo_degraded,
            "by_ppm": by_ppm,
        }

    return out


def benchmark_real_dir(
    real_dir: Path,
    decoders: dict[str, Callable[[np.ndarray], tuple[str, bool, float, bool]]],
) -> dict[str, Any]:
    if not real_dir.is_dir():
        return {"provenance": "HARDWARE / REAL", "total_images": 0, "present": False, "decoders": {}}
    files = sorted(p for p in real_dir.iterdir() if p.is_file() and p.suffix.lower() in REAL_IMAGE_EXTS)
    if not files:
        return {"provenance": "HARDWARE / REAL", "total_images": 0, "present": False, "decoders": {}}

    labels_path = real_dir / "labels.json"
    labels = json.loads(labels_path.read_text(encoding="utf-8")) if labels_path.is_file() else {}
    out: dict[str, Any] = {
        "provenance": "HARDWARE / REAL",
        "total_images": len(files),
        "labeled_images": sum(1 for p in files if p.name in labels),
        "present": True,
        "decoders": {},
    }
    for dec_name, dec_fn in decoders.items():
        records = []
        for path in files:
            img = cv2.imread(str(path))
            if img is None:
                continue
            raw_text, detected, latency_ms, budget_exceeded = dec_fn(img)
            status, _, _ = _strict_classify(raw_text)
            if status == "QR_NOT_FOUND" and detected:
                status = "QR_DETECTED_UNREADABLE"
            gt = labels.get(path.name)
            if gt:
                exp_status = gt.get("expected_status")
                exp_payload = gt.get("expected_payload")
                if exp_status == "VALID_QR":
                    correct = status == "VALID_QR" and (exp_payload is None or raw_text == exp_payload)
                    false_accept = status == "VALID_QR" and exp_payload is not None and raw_text != exp_payload
                else:
                    false_accept = status == "VALID_QR"
                    correct = not false_accept
            else:
                correct = status == "VALID_QR"
                false_accept = False
            records.append({
                "filename": path.name,
                "correct": correct,
                "incorrectly_accepted": false_accept,
                "latency_ms": latency_ms,
                "budget_exceeded": budget_exceeded,
            })
        out["decoders"][dec_name] = _summarize(records)
    return out


def analyze_per_stage_recovery(fixture_dir: Path, budget_ms: float = 80.0) -> dict[str, Any]:
    """Compare raw zxing_cpp misses against staged_hybrid and each isolated enhancement/fallback pass."""
    from qr.staged_decoder import (
        StagedQRDecoder,
        _crop_and_upscale,
        _normalize_illumination_clahe,
        _otsu_binarize,
        _unsharp_mask,
    )

    manifest = json.loads((fixture_dir / "manifest.json").read_text(encoding="utf-8"))
    hostname = manifest.get("hostname", DEFAULT_HOSTNAME)
    origin_to_zone = manifest.get("origin_to_zone", DEFAULT_ORIGIN_TO_ZONE)
    images = manifest["images"]

    loaded: list[tuple[dict[str, Any], np.ndarray, np.ndarray]] = []
    for entry in images:
        img = cv2.imread(str(fixture_dir / entry["filename"]))
        if img is None:
            raise FileNotFoundError(fixture_dir / entry["filename"])
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        loaded.append((entry, img, gray))

    cv2_det = cv2.QRCodeDetector()
    aruco_det = cv2.QRCodeDetectorAruco() if hasattr(cv2, "QRCodeDetectorAruco") else None

    def _run_zxing(arr: np.ndarray) -> str:
        if zxingcpp is None:
            return ""
        results = zxingcpp.read_barcodes(arr, formats=zxingcpp.BarcodeFormat.QRCode)
        return (results[0].text or "") if results else ""

    def _run_cv2(arr: np.ndarray) -> str:
        text, _, _ = cv2_det.detectAndDecode(arr)
        return text or ""

    def _run_aruco(arr: np.ndarray) -> str:
        if aruco_det is None:
            return ""
        text, _, _ = aruco_det.detectAndDecode(arr)
        return text or ""

    def _eval_text(entry: dict[str, Any], raw_text: str) -> tuple[bool, bool]:
        status, _, _ = _strict_classify(raw_text, hostname=hostname, origin_to_zone=origin_to_zone)
        exp_status = entry["expected_status"]
        exp_payload = entry.get("expected_payload")
        if exp_status == "VALID_QR":
            return (status == "VALID_QR" and raw_text == exp_payload), (status == "VALID_QR" and raw_text != exp_payload)
        return False, (status == "VALID_QR")

    # 1. Baseline: raw zxing_cpp on native frame
    zxing_ok_ids: set[str] = set()
    zxing_missed_ids: list[str] = []
    for entry, img, _ in loaded:
        ok, _ = _eval_text(entry, _run_zxing(img))
        if entry["expected_status"] == "VALID_QR":
            if ok:
                zxing_ok_ids.add(entry["id"])
            else:
                zxing_missed_ids.append(entry["id"])

    # 2. Full staged_hybrid per-fixture recovery
    staged_recovered: list[dict[str, Any]] = []
    staged_still_missed: list[str] = []
    for entry, img, _ in loaded:
        if entry["expected_status"] != "VALID_QR":
            continue
        dec = StagedQRDecoder(time_budget_ms=budget_ms, use_zxing=(zxingcpp is not None), duplicate_cooldown_s=0.0)
        res = dec.decode(img, camera_session_id=1, frame_seq=1, parcel_boundary_id="rec", enable_multiframe=False)
        ok, _ = _eval_text(entry, res.raw_text or "")
        if entry["id"] not in zxing_ok_ids:
            if ok:
                staged_recovered.append({
                    "id": entry["id"],
                    "stage": res.stage,
                    "method": res.method,
                    "latency_ms": res.latency_ms,
                })
            else:
                staged_still_missed.append(entry["id"])

    # 3. Isolated single-pass evaluation across all images (valid recovery + latency + false accepts)
    def _pass_fn(name: str):
        if name == "zxing_cpp+unsharp":
            return lambda img, gray: _run_zxing(_unsharp_mask(gray))
        if name == "zxing_cpp+norm_clahe":
            return lambda img, gray: _run_zxing(_normalize_illumination_clahe(gray))
        if name == "zxing_cpp+roi_2x":
            def _roi(img, gray):
                crop = _crop_and_upscale(gray, None, scale=2)
                return _run_zxing(crop) if crop is not None else ""
            return _roi
        if name == "zxing_cpp+otsu":
            return lambda img, gray: _run_zxing(_otsu_binarize(gray))
        if name == "cv2_aruco+native":
            return lambda img, gray: _run_aruco(gray)
        if name == "cv2_aruco+unsharp":
            return lambda img, gray: _run_aruco(_unsharp_mask(gray))
        if name == "cv2_baseline+native":
            return lambda img, gray: _run_cv2(gray)
        if name == "cv2_baseline+unsharp":
            return lambda img, gray: _run_cv2(_unsharp_mask(gray))
        raise ValueError(name)

    pass_names = (
        "zxing_cpp+unsharp",
        "zxing_cpp+norm_clahe",
        "zxing_cpp+roi_2x",
        "zxing_cpp+otsu",
        "cv2_aruco+native",
        "cv2_aruco+unsharp",
        "cv2_baseline+native",
        "cv2_baseline+unsharp",
    )
    isolated_passes: dict[str, Any] = {}
    for pname in pass_names:
        fn = _pass_fn(pname)
        lats: list[float] = []
        valid_decoded = 0
        false_accepts = 0
        recovered_ids: list[str] = []
        for entry, img, gray in loaded:
            t0 = time.perf_counter()
            raw_text = fn(img, gray)
            lats.append((time.perf_counter() - t0) * 1000.0)
            ok, fa = _eval_text(entry, raw_text)
            if fa:
                false_accepts += 1
            if entry["expected_status"] == "VALID_QR" and ok:
                valid_decoded += 1
                if entry["id"] not in zxing_ok_ids:
                    recovered_ids.append(entry["id"])
        lat_arr = np.asarray(lats, dtype=np.float64)
        isolated_passes[pname] = {
            "valid_decoded": valid_decoded,
            "valid_total": len(zxing_ok_ids) + len(zxing_missed_ids),
            "recovered_count": len(recovered_ids),
            "recovered_ids": recovered_ids,
            "avg_ms": round(float(lat_arr.mean()), 2),
            "p95_ms": round(float(np.percentile(lat_arr, 95)), 2),
            "false_accepts": false_accepts,
        }

    return {
        "split": manifest["split"],
        "valid_total": len(zxing_ok_ids) + len(zxing_missed_ids),
        "zxing_ok_count": len(zxing_ok_ids),
        "zxing_missed_count": len(zxing_missed_ids),
        "zxing_missed_ids": zxing_missed_ids,
        "staged_recovered_count": len(staged_recovered),
        "staged_recovered": staged_recovered,
        "staged_still_missed": staged_still_missed,
        "isolated_passes": isolated_passes,
    }


def print_summary(report: dict[str, Any]) -> None:
    print(f"\n=== QR Benchmark (zxing-cpp={'installed' if zxingcpp is not None else 'not installed'}) ===")
    for split_res in report["splits"]:
        prov = split_res["provenance"]
        frozen_tag = "FROZEN" if split_res["frozen"] else "DEV"
        print(f"\n[{prov} | {split_res['split'].upper()} | {frozen_tag} | n={split_res['total_images']}]")
        for dec_name, d in split_res["decoders"].items():
            c = d["clean"]
            deg = d["degraded"]
            deg_n1 = d["degraded_no_1ppm"]
            print(
                f"  {dec_name:14s} | clean {c['correct']:2d}/{c['total']:2d} ({c['success_rate_pct']:6.2f}%) "
                f"| degraded {deg['correct']:2d}/{deg['total']:2d} ({deg['success_rate_pct']:6.2f}%) "
                f"| deg(no-1px) {deg_n1['correct']:2d}/{deg_n1['total']:2d} ({deg_n1['success_rate_pct']:6.2f}%) "
                f"| avg {deg['avg_ms']:5.1f}ms p95 {deg['p95_ms']:5.1f}ms "
                f"| false_acc={d['incorrectly_accepted_total']} overruns={d['budget_overruns_total']}"
            )
            lf = d["by_logo_degraded"]["logo_free"]
            pl = d["by_logo_degraded"]["production_logo"]
            print(
                f"    logo-split   | plain {lf['correct']:2d}/{lf['total']:2d} ({lf['success_rate_pct']:6.2f}%) "
                f"| prod-logo {pl['correct']:2d}/{pl['total']:2d} ({pl['success_rate_pct']:6.2f}%)"
            )
            cats = " | ".join(
                f"{k}:{v['correct']}/{v['total']}" for k, v in d["by_category"].items()
            )
            print(f"    categories   | {cats}")
            if d["by_ppm"]:
                ppms = " | ".join(
                    f"{k}ppm:{v['correct']}/{v['total']}"
                    for k, v in d["by_ppm"].items()
                    if "_" not in k
                )
                print(f"    small_qr_ppm | {ppms}")
        rec = split_res.get("per_stage_recovery")
        if rec:
            print(f"\n  [SYNTHETIC | PER-STAGE RECOVERY vs zxing_cpp raw | missed={rec['zxing_missed_count']}/{rec['valid_total']}]")
            print(f"    staged_hybrid recovered: {rec['staged_recovered_count']}/{rec['zxing_missed_count']}")
            for item in rec["staged_recovered"]:
                print(f"      + {item['id']} via {item['stage']}/{item['method']} ({item['latency_ms']:.2f} ms)")
            if rec["staged_still_missed"]:
                print(f"    still missed ({len(rec['staged_still_missed'])}): {', '.join(rec['staged_still_missed'])}")
            print("    isolated passes (all images latency, valid recovery vs zxing raw):")
            for pname, ps in rec["isolated_passes"].items():
                ids_str = f" [{', '.join(ps['recovered_ids'])}]" if ps["recovered_ids"] else ""
                print(
                    f"      {pname:22s} | valid {ps['valid_decoded']:2d}/{ps['valid_total']:2d} "
                    f"| recovered +{ps['recovered_count']:2d}{ids_str} "
                    f"| avg {ps['avg_ms']:5.1f}ms p95 {ps['p95_ms']:5.1f}ms | false_acc={ps['false_accepts']}"
                )

    real = report["real_photos"]
    print(f"\n[{real['provenance']} | qr_real | n={real['total_images']}]")
    if not real["present"]:
        print("  No real photos present in tests/fixtures/qr_real/ (skipped).")
    else:
        for dec_name, s in real["decoders"].items():
            print(
                f"  {dec_name:14s} | {s['correct']}/{s['total']} ({s['success_rate_pct']:6.2f}%) "
                f"| avg {s['avg_ms']:5.1f}ms p95 {s['p95_ms']:5.1f}ms | false_acc={s['incorrectly_accepted']}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark QR decoders on Phase 3A fixtures.")
    parser.add_argument("--fixtures-root", type=Path, default=Path("tests/fixtures"))
    parser.add_argument("--splits", nargs="+", choices=("dev", "eval", "hard"), default=("dev", "eval"))
    parser.add_argument("--include-staged", action="store_true")
    parser.add_argument("--budget-ms", type=float, default=80.0)
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args()

    decoders = _make_raw_decoders()
    if args.include_staged:
        decoders.update(_make_staged_decoders(args.budget_ms))

    split_reports = []
    for split in args.splits:
        sdir = args.fixtures_root / f"qr_{split}"
        res = benchmark_manifest(sdir, decoders)
        if args.include_staged and zxingcpp is not None:
            res["per_stage_recovery"] = analyze_per_stage_recovery(sdir, budget_ms=args.budget_ms)
        split_reports.append(res)

    report = {
        "zxing_cpp_version": getattr(zxingcpp, "__version__", None) if zxingcpp is not None else None,
        "numpy_version": np.__version__,
        "opencv_version": cv2.__version__,
        "splits": split_reports,
        "real_photos": benchmark_real_dir(args.fixtures_root / "qr_real", decoders),
    }
    print_summary(report)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
