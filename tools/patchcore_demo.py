"""Offline YOLO V2 + PatchCore inspection demo & locked-test evaluator."""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from inspection.patchcore_infer import (
    StandalonePatchCoreInferencer,
    render_heatmap_overlay,
    verify_parity,
)
from tools.patchcore_dataset import extract_square_crop, make_yolo_detector, sha256_bytes

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WEIGHTS = REPO_ROOT / "models" / "best_v2.pt"
DEFAULT_PC_MODEL = REPO_ROOT / "models" / "patchcore" / "patchcore_shared_v1.pt"
DEFAULT_PC_META = REPO_ROOT / "models" / "patchcore" / "patchcore_shared_v1_meta.json"
DEFAULT_PARITY_DIR = REPO_ROOT / "models" / "patchcore"
DEFAULT_LOCKED_MANIFEST = REPO_ROOT / "dataset" / "patchcore" / "locked_test_manifest.json"
DEFAULT_EVAL_OUT = REPO_ROOT / "dataset" / "patchcore"
DEFAULT_DEMO_OUT = REPO_ROOT / "runs" / "patchcore_demo"


def compute_roc_auc(y_true: np.ndarray, scores: np.ndarray) -> float | None:
    """Exact ROC-AUC via trapezoidal rule (no sklearn dependency)."""
    if len(np.unique(y_true)) < 2:
        return None
    order = np.argsort(-scores, kind="mergesort")
    y_sorted = y_true[order]
    n_pos = float((y_true == 1).sum())
    n_neg = float((y_true == 0).sum())
    tps = np.cumsum(y_sorted == 1) / n_pos
    fps = np.cumsum(y_sorted == 0) / n_neg
    tps = np.concatenate(([0.0], tps))
    fps = np.concatenate(([0.0], fps))
    return float(np.trapezoid(tps, fps) if hasattr(np, "trapezoid") else np.trapz(tps, fps))


def compute_metrics_from_preds(y_true: np.ndarray, y_pred: np.ndarray, scores: np.ndarray | None = None) -> dict[str, Any]:
    tp = int(((y_pred == 1) & (y_true == 1)).sum())
    fp = int(((y_pred == 1) & (y_true == 0)).sum())
    fn = int(((y_pred == 0) & (y_true == 1)).sum())
    tn = int(((y_pred == 0) & (y_true == 0)).sum())
    prec = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    rec = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1 = float(2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0
    auroc = compute_roc_auc(y_true, scores) if scores is not None else None
    return {
        "n": int(len(y_true)),
        "n_normal": int((y_true == 0).sum()),
        "n_damaged": int((y_true == 1).sum()),
        "auroc": auroc,
        "precision": prec,
        "recall": rec,
        "f1": f1,
        "fpr": fpr,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def run_e2e_inspection(
    items: list[dict[str, Any]],
    detector: Callable[[np.ndarray], list[tuple[float, float, float, float, float]]],
    inferencer: StandalonePatchCoreInferencer,
    repo_root: Path = REPO_ROOT,
    threshold_key: str = "max_f1",
) -> dict[str, Any]:
    """Run YOLO V2 + PatchCore on raw images, tracking crop failures and ambiguous detections separately."""
    rows: list[dict[str, Any]] = []
    yolo_ms_list: list[float] = []
    pc_ms_list: list[float] = []

    for it in items:
        raw_path = Path(it["raw_path"])
        if not raw_path.is_absolute():
            raw_path = repo_root / raw_path
        img = cv2.imread(str(raw_path))
        if img is None:
            raise FileNotFoundError(f"Cannot read image: {raw_path}")

        t0 = time.perf_counter()
        dets = detector(img)
        yolo_ms = (time.perf_counter() - t0) * 1000.0
        yolo_ms_list.append(yolo_ms)

        if len(dets) == 0:
            rows.append({
                **it,
                "crop_status": "missed",
                "score": None,
                "pred_anomaly": None,
                "e2e_pred_anomaly": 0,  # missed detection fails to flag anomaly
                "yolo_ms": yolo_ms,
                "patchcore_ms": 0.0,
            })
            continue

        best = max(dets, key=lambda d: d[4])
        crop = extract_square_crop(img, best[:4], margin_ratio=0.08, out_size=inferencer.input_size)
        res = inferencer.predict_crop(crop, threshold_key=threshold_key)
        pc_ms_list.append(res.infer_ms)

        rows.append({
            **it,
            "crop_status": "ambiguous" if len(dets) > 1 else "ok",
            "score": res.score,
            "threshold": res.threshold,
            "pred_anomaly": int(res.is_anomaly),
            "e2e_pred_anomaly": int(res.is_anomaly),
            "yolo_ms": yolo_ms,
            "patchcore_ms": res.infer_ms,
            "selected_xyxy": [float(v) for v in best[:4]],
            "selected_conf": float(best[4]),
            "crop_bgr": crop,
            "anomaly_map": res.anomaly_map,
        })

    return {
        "rows": rows,
        "crop_failures": sum(1 for r in rows if r["crop_status"] == "missed"),
        "ambiguous_detections": sum(1 for r in rows if r["crop_status"] == "ambiguous"),
        "yolo_ms": yolo_ms_list,
        "patchcore_ms": pc_ms_list,
    }


def summarize_e2e_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute both crop-level (excluding missed) and end-to-end (including missed & ambiguous) metrics."""
    y_all = np.array([1 if r["condition"] == "damaged" else 0 for r in rows], dtype=int)
    yp_e2e = np.array([int(r["e2e_pred_anomaly"]) for r in rows], dtype=int)
    e2e_metrics = compute_metrics_from_preds(y_all, yp_e2e, scores=None)

    valid_rows = [r for r in rows if r["crop_status"] != "missed"]
    y_crop = np.array([1 if r["condition"] == "damaged" else 0 for r in valid_rows], dtype=int)
    s_crop = np.array([float(r["score"]) for r in valid_rows], dtype=np.float64)
    yp_crop = np.array([int(r["pred_anomaly"]) for r in valid_rows], dtype=int)
    crop_metrics = compute_metrics_from_preds(y_crop, yp_crop, scores=s_crop)

    return {
        "total_images": len(rows),
        "crop_failures": sum(1 for r in rows if r["crop_status"] == "missed"),
        "ambiguous_detections": sum(1 for r in rows if r["crop_status"] == "ambiguous"),
        "e2e_including_failures": e2e_metrics,
        "crop_level_detected_only": crop_metrics,
    }


def save_demo_panels(
    rows: list[dict[str, Any]],
    out_dir: Path,
    repo_root: Path = REPO_ROOT,
) -> list[dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    panels_dir = out_dir / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    json_rows: list[dict[str, Any]] = []

    for r in rows:
        raw_path = Path(r["raw_path"])
        if not raw_path.is_absolute():
            raw_path = repo_root / raw_path
        orig = cv2.imread(str(raw_path))
        h_p = 256
        w_orig = int(round(orig.shape[1] * (h_p / orig.shape[0])))
        orig_vis = orig.copy()
        if r.get("selected_xyxy"):
            x1, y1, x2, y2 = [int(round(v)) for v in r["selected_xyxy"]]
            color = (0, 0, 255) if r.get("pred_anomaly") else (0, 220, 0)
            cv2.rectangle(orig_vis, (x1, y1), (x2, y2), color, 3)
        orig_tile = cv2.resize(orig_vis, (w_orig, h_p))

        if r["crop_status"] == "missed":
            crop_tile = np.zeros((h_p, h_p, 3), dtype=np.uint8)
            heat_tile = np.zeros((h_p, h_p, 3), dtype=np.uint8)
            cv2.putText(crop_tile, "MISSED", (55, 132), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)
            badge = "CROP_FAILED"
        else:
            crop_tile = r["crop_bgr"]
            heat_tile = render_heatmap_overlay(crop_tile, r["anomaly_map"])
            badge = "ANOMALY" if r["pred_anomaly"] else "PASS"
            if r["crop_status"] == "ambiguous":
                badge += " (AMBIG)"

        panel = np.hstack([orig_tile, crop_tile, heat_tile])
        score_txt = f"{r['score']:.4f}" if r["score"] is not None else "N/A"
        thr_txt = f"{r['threshold']:.4f}" if r.get("threshold") is not None else "N/A"
        cv2.putText(
            panel,
            f"{badge} | score={score_txt} thr={thr_txt} (provisional)",
            (10, 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (255, 255, 255),
            2,
        )
        panel_path = panels_dir / f"{r['stem']}_panel.png"
        cv2.imwrite(str(panel_path), panel)

        json_rows.append({
            "stem": r["stem"],
            "condition": r.get("condition"),
            "crop_status": r["crop_status"],
            "score": r["score"],
            "threshold": r.get("threshold"),
            "pred_anomaly": r.get("pred_anomaly"),
            "yolo_ms": round(r["yolo_ms"], 3),
            "patchcore_ms": round(r["patchcore_ms"], 3),
            "panel_path": panel_path.as_posix(),
        })

    (out_dir / "demo_results.json").write_text(json.dumps(json_rows, indent=2), encoding="utf-8")
    with (out_dir / "demo_results.csv").open("w", newline="", encoding="utf-8") as f:
        if json_rows:
            writer = csv.DictWriter(f, fieldnames=list(json_rows[0].keys()))
            writer.writeheader()
            writer.writerows(json_rows)
    return json_rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline YOLO V2 + PatchCore inspection demo")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_par = sub.add_parser("verify-parity")
    p_par.add_argument("--model", type=Path, default=DEFAULT_PC_MODEL)
    p_par.add_argument("--meta", type=Path, default=DEFAULT_PC_META)
    p_par.add_argument("--parity-dir", type=Path, default=DEFAULT_PARITY_DIR)
    p_par.add_argument("--device", default="auto")

    p_eval = sub.add_parser("eval")
    p_eval.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    p_eval.add_argument("--model", type=Path, default=DEFAULT_PC_MODEL)
    p_eval.add_argument("--meta", type=Path, default=DEFAULT_PC_META)
    p_eval.add_argument("--locked-manifest", type=Path, default=DEFAULT_LOCKED_MANIFEST)
    p_eval.add_argument("--out-dir", type=Path, default=DEFAULT_EVAL_OUT)
    p_eval.add_argument("--device", default="auto")

    p_demo = sub.add_parser("demo")
    p_demo.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    p_demo.add_argument("--model", type=Path, default=DEFAULT_PC_MODEL)
    p_demo.add_argument("--meta", type=Path, default=DEFAULT_PC_META)
    p_demo.add_argument("--input", type=Path, required=True)
    p_demo.add_argument("--out", type=Path, default=DEFAULT_DEMO_OUT)
    p_demo.add_argument("--device", default="auto")

    args = parser.parse_args(argv)
    if args.cmd == "verify-parity":
        assert "anomalib" not in sys.modules, "anomalib must NOT be imported locally!"
        inf = StandalonePatchCoreInferencer(args.model, args.meta, device=args.device)
        rep = verify_parity(inf, args.parity_dir / "parity_reference.npz", args.parity_dir / "parity_reference.json")
        print(json.dumps(rep, indent=2))
        return 0 if rep["passed"] else 1

    if args.cmd == "eval":
        locked = json.loads(args.locked_manifest.read_text(encoding="utf-8"))
        expected_sha = sha256_bytes(json.dumps(locked["items"], sort_keys=True).encode("utf-8"))
        assert expected_sha == locked["manifest_sha256"], "Locked test manifest SHA-256 mismatch!"
        det = make_yolo_detector(args.weights, conf=0.25)
        inf = StandalonePatchCoreInferencer(args.model, args.meta, device=args.device)
        run = run_e2e_inspection(locked["items"], det, inf)
        rows = run["rows"]
        strict_rows = [r for r in rows if r.get("slice_tag") == "strict_e2e_unseen"]
        bench = inf.benchmark_latency_and_vram(next(r["crop_bgr"] for r in rows if r["crop_status"] != "missed"))
        summary = {
            "status": "experimental",
            "provisional_thresholds": True,
            "locked_test_sha256": locked["manifest_sha256"],
            "full_patchcore_unseen": summarize_e2e_metrics(rows),
            "strict_e2e_unseen_S03_S07_S11": summarize_e2e_metrics(strict_rows),
            "patchcore_benchmark": bench,
            "yolo_mean_ms": round(float(np.mean(run["yolo_ms"])), 3),
            "patchcore_mean_ms": round(float(np.mean(run["patchcore_ms"])), 3) if run["patchcore_ms"] else None,
        }
        (args.out_dir / "eval_local_report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return 0

    if args.cmd == "demo":
        det = make_yolo_detector(args.weights, conf=0.25)
        inf = StandalonePatchCoreInferencer(args.model, args.meta, device=args.device)
        paths = [args.input] if args.input.is_file() else sorted(p for p in args.input.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        items = [{"stem": p.stem, "raw_path": str(p), "condition": "unknown"} for p in paths]
        run = run_e2e_inspection(items, det, inf)
        saved = save_demo_panels(run["rows"], args.out)
        print(f"Saved {len(saved)} demo panels to {args.out}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
