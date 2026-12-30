"""Audit, YOLO V2 box-cropping, and leakage-safe dataset builder for PatchCore."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import shutil
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = REPO_ROOT / "dataset" / "v2_sources" / "patchcore_manifest.json"
DEFAULT_LABELS_DIR = REPO_ROOT / "dataset" / "v2_sources" / "labeled" / "box"
DEFAULT_OUT_DIR = REPO_ROOT / "dataset" / "patchcore"
DEFAULT_WEIGHTS = REPO_ROOT / "models" / "best_v2.pt"
DEFAULT_ZIP = REPO_ROOT / "dist" / "patchcore_dataset.zip"

EXCLUDED_SESSIONS = {"S01"}  # 640x640 close-up framing
SHARED_SPLITS = {
    "train_good": {"S02", "S04", "S05", "S08"},
    "val_good": {"S06"},
    "val_damaged": {"S10"},
    "test_good": {"S03", "S07"},
    "test_damaged": {"S09", "S11"},
}
YOLO_SEEN_TRAIN_SESSIONS = {"S01", "S02", "S05", "S08", "S09"}

LIMITATIONS_LIST = [
    "Zero damaged 3x2 or 6x3 samples: all 113 damaged images are 4x4 (S09, S10, S11). Size-specific 3x2/6x3 models can only measure normal-only FPR; AUROC, recall, and F1 are undefined.",
    "Single 4x4 normal session (S08, 74 images): under strict session-disjoint splitting, S08 is in train only, leaving 0 independent 4x4 normal samples in val and test.",
    "Size/appearance confounding: in val and test, all normal boxes are 3x2 or 6x3 (plain brown cardboard) while all damaged boxes are 4x4 (green/black tape or punctures). Strong val/test AUROC does not prove cross-size generalization.",
    "Unverified physical-box identity across same-size sessions: same-size sessions (S02-S04, S05-S07, S09-S11) may reuse the same physical cardboard box; physical-object independence across same-size sessions is NOT claimed.",
    "Framing and resolution heterogeneity: S01 (15 640x640 close-ups) is excluded; S11 switches mid-session from 1280x720 (4 frames) to 1920x1080 (23 frames).",
    "Experimental status & provisional thresholds: all calibrated thresholds are provisional until additional independent normal and damaged boxes across sizes are collected.",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_stem_timestamp(stem: str) -> datetime.datetime:
    parts = stem.split("_")
    return datetime.datetime.strptime(parts[1] + parts[2] + parts[3] + "000", "%Y%m%d%H%M%S%f")


def load_manifest(manifest_path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def audit_manifest(
    manifest_path: Path = DEFAULT_MANIFEST,
    out_dir: Path = DEFAULT_OUT_DIR,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Audit patchcore_manifest.json, verify raw files/hashes, and document limitations."""
    data = load_manifest(manifest_path)
    groups = data.get("groups", {})
    missing_files: list[str] = []
    hash_mismatches: list[str] = []
    session_rows: list[dict[str, Any]] = []
    eligible_items: list[dict[str, Any]] = []
    excluded_items: list[dict[str, Any]] = []

    for cond in ("normal", "damaged", "background"):
        items = groups.get(cond, [])
        by_sess: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for it in items:
            raw_abs = repo_root / it["raw_path"]
            if not raw_abs.exists():
                missing_files.append(it["raw_path"])
            else:
                actual = sha256_file(raw_abs)
                if it.get("sha256") and actual != it["sha256"]:
                    hash_mismatches.append(it["raw_path"])
            by_sess[(it["session_id"], it["box_size"])].append(it)

            if cond == "background" or it["session_id"] in EXCLUDED_SESSIONS:
                reason = "background" if cond == "background" else "excluded_session_S01_640x640_closeup"
                excluded_items.append({**it, "condition": cond, "exclude_reason": reason})
            else:
                eligible_items.append({**it, "condition": cond})

        for (sess, bsize), lst in sorted(by_sess.items()):
            res_counts = dict(Counter(x["resolution"] for x in lst))
            role = "excluded" if (cond == "background" or sess in EXCLUDED_SESSIONS) else "eligible"
            session_rows.append({
                "condition": cond,
                "session_id": sess,
                "box_size": bsize,
                "count": len(lst),
                "resolutions": res_counts,
                "role": role,
            })

    report = {
        "manifest_path": manifest_path.as_posix(),
        "raw_counts": {k: len(groups.get(k, [])) for k in ("normal", "damaged", "background")},
        "eligible_count": len(eligible_items),
        "eligible_normal": sum(1 for x in eligible_items if x["condition"] == "normal"),
        "eligible_damaged": sum(1 for x in eligible_items if x["condition"] == "damaged"),
        "excluded_count": len(excluded_items),
        "missing_files": missing_files,
        "hash_mismatches": hash_mismatches,
        "sessions": session_rows,
        "limitations": LIMITATIONS_LIST,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "audit_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    md = [
        "# PatchCore Dataset Audit Report",
        "",
        f"- **Manifest**: `{manifest_path.as_posix()}`",
        f"- **Raw counts**: normal={report['raw_counts']['normal']}, damaged={report['raw_counts']['damaged']}, background={report['raw_counts']['background']}",
        f"- **Eligible for PatchCore crops**: {report['eligible_count']} (normal={report['eligible_normal']}, damaged={report['eligible_damaged']})",
        f"- **Excluded**: {report['excluded_count']} (`S01` 640x640 close-ups + `background`)",
        f"- **Missing files**: {len(missing_files)} | **SHA-256 mismatches**: {len(hash_mismatches)}",
        "",
        "## Per-Session Breakdown",
        "| Condition | Session | Box Size | Count | Resolutions | Role |",
        "| --- | --- | --- | ---: | --- | --- |",
    ]
    for r in session_rows:
        md.append(
            f"| {r['condition']} | {r['session_id']} | {r['box_size']} | {r['count']} | {r['resolutions']} | {r['role']} |"
        )
    md.extend(["", "## Explicit Dataset Limitations"])
    for lim in LIMITATIONS_LIST:
        md.append(f"- {lim}")
    (out_dir / "audit_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return report


def extract_square_crop(
    img_bgr: np.ndarray,
    xyxy: Iterable[float],
    margin_ratio: float = 0.08,
    out_size: int = 256,
) -> np.ndarray:
    """Expand bbox by margin_ratio, clamp to image, letterbox-pad to square (black), resize to out_size."""
    h_img, w_img = img_bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in xyxy]
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    mx = bw * margin_ratio
    my = bh * margin_ratio

    cx1 = max(0, int(np.floor(x1 - mx)))
    cy1 = max(0, int(np.floor(y1 - my)))
    cx2 = min(w_img, int(np.ceil(x2 + mx)))
    cy2 = min(h_img, int(np.ceil(y2 + my)))
    if cx2 <= cx1 or cy2 <= cy1:
        raise ValueError(f"Empty crop box after clamping: {(cx1, cy1, cx2, cy2)}")

    crop = img_bgr[cy1:cy2, cx1:cx2]
    ch, cw = crop.shape[:2]
    side = max(ch, cw)
    canvas = np.zeros((side, side, 3), dtype=np.uint8)
    y_off = (side - ch) // 2
    x_off = (side - cw) // 2
    canvas[y_off : y_off + ch, x_off : x_off + cw] = crop
    return cv2.resize(canvas, (out_size, out_size), interpolation=cv2.INTER_LINEAR)


def _load_gt_xyxy(label_path: Path, img_w: int, img_h: int) -> list[list[float]]:
    if not label_path.exists():
        return []
    boxes: list[list[float]] = []
    for line in label_path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if len(parts) != 5:
            continue
        _, cx, cy, w, h = [float(x) for x in parts]
        x1 = (cx - w / 2.0) * img_w
        y1 = (cy - h / 2.0) * img_h
        x2 = (cx + w / 2.0) * img_w
        y2 = (cy + h / 2.0) * img_h
        boxes.append([x1, y1, x2, y2])
    return boxes


def _bbox_iou(a: list[float], b: list[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    denom = area_a + area_b - inter
    return float(inter / denom) if denom > 0.0 else 0.0


def make_yolo_detector(weights_path: Path, conf: float = 0.25) -> Callable[[np.ndarray], list[tuple[float, float, float, float, float]]]:
    """Create a callable returning [(x1, y1, x2, y2, conf), ...] using ultralytics YOLO."""
    import torch
    from ultralytics import YOLO

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    model = YOLO(str(weights_path))
    model.predict(np.zeros((640, 640, 3), np.uint8), device=device, conf=conf, verbose=False)

    def _detect(img_bgr: np.ndarray) -> list[tuple[float, float, float, float, float]]:
        res = model.predict(img_bgr, device=device, conf=conf, verbose=False)[0]
        out: list[tuple[float, float, float, float, float]] = []
        for i in range(len(res.boxes)):
            x1, y1, x2, y2 = res.boxes.xyxy[i].tolist()
            c = float(res.boxes.conf[i])
            out.append((x1, y1, x2, y2, c))
        return out

    return _detect


def crop_eligible_images(
    manifest_path: Path = DEFAULT_MANIFEST,
    labels_dir: Path = DEFAULT_LABELS_DIR,
    out_dir: Path = DEFAULT_OUT_DIR,
    weights_path: Path = DEFAULT_WEIGHTS,
    conf: float = 0.25,
    margin_ratio: float = 0.08,
    out_size: int = 256,
    repo_root: Path = REPO_ROOT,
    detector: Callable[[np.ndarray], list[tuple[float, float, float, float, float]]] | None = None,
) -> dict[str, Any]:
    """Run YOLO V2 on all eligible images and save standardized 256x256 crops, logging failures & ambiguities."""
    data = load_manifest(manifest_path)
    groups = data.get("groups", {})
    if detector is None:
        detector = make_yolo_detector(weights_path, conf=conf)

    crops_dir = out_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    crop_failures: list[dict[str, Any]] = []
    ambiguous_detections: list[dict[str, Any]] = []
    ious: list[float] = []

    for cond in ("normal", "damaged"):
        for it in groups.get(cond, []):
            if it["session_id"] in EXCLUDED_SESSIONS:
                continue
            raw_abs = repo_root / it["raw_path"]
            img = cv2.imread(str(raw_abs))
            if img is None:
                raise FileNotFoundError(f"Failed to read image: {raw_abs}")
            h_img, w_img = img.shape[:2]
            dets = detector(img)
            gt_boxes = _load_gt_xyxy(labels_dir / f"{it['stem']}.txt", w_img, h_img)

            base_rec: dict[str, Any] = {
                "stem": it["stem"],
                "condition": cond,
                "session_id": it["session_id"],
                "box_size": it["box_size"],
                "physical_box_group": it["physical_box_group"],
                "resolution": it["resolution"],
                "raw_path": it["raw_path"],
                "raw_sha256": it.get("sha256") or sha256_file(raw_abs),
                "yolo_seen": it["session_id"] in YOLO_SEEN_TRAIN_SESSIONS,
                "num_detections": len(dets),
            }

            if len(dets) == 0:
                rec = {
                    **base_rec,
                    "crop_status": "missed",
                    "crop_path": None,
                    "crop_sha256": None,
                    "selected_conf": None,
                    "selected_xyxy": None,
                    "gt_iou": None,
                }
                records.append(rec)
                crop_failures.append(rec)
                continue

            best = max(dets, key=lambda d: d[4])
            xyxy = [float(best[0]), float(best[1]), float(best[2]), float(best[3])]
            best_conf = float(best[4])
            gt_iou = max((_bbox_iou(xyxy, g) for g in gt_boxes), default=None)
            if gt_iou is not None:
                ious.append(gt_iou)

            crop_img = extract_square_crop(img, xyxy, margin_ratio=margin_ratio, out_size=out_size)
            crop_abs = crops_dir / f"{it['stem']}.png"
            cv2.imwrite(str(crop_abs), crop_img)
            crop_rel = f"crops/{it['stem']}.png"
            crop_hash = sha256_file(crop_abs)

            status = "ambiguous" if len(dets) > 1 else "ok"
            rec = {
                **base_rec,
                "crop_status": status,
                "crop_path": crop_rel,
                "crop_sha256": crop_hash,
                "selected_conf": round(best_conf, 6),
                "selected_xyxy": [round(v, 2) for v in xyxy],
                "all_detections": [[round(float(x), 4) for x in d] for d in dets],
                "gt_iou": round(gt_iou, 6) if gt_iou is not None else None,
            }
            records.append(rec)
            if status == "ambiguous":
                ambiguous_detections.append(rec)

    report = {
        "weights": weights_path.as_posix(),
        "conf_threshold": conf,
        "margin_ratio": margin_ratio,
        "out_size": out_size,
        "total_eligible": len(records),
        "ok_count": sum(1 for r in records if r["crop_status"] == "ok"),
        "missed_count": len(crop_failures),
        "ambiguous_count": len(ambiguous_detections),
        "mean_gt_iou": round(float(np.mean(ious)), 6) if ious else None,
        "min_gt_iou": round(float(np.min(ious)), 6) if ious else None,
        "crop_failures": crop_failures,
        "ambiguous_detections": ambiguous_detections,
        "records": records,
    }
    (out_dir / "crop_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    md = [
        "# PatchCore YOLO V2 Crop Report",
        "",
        f"- **Detector**: `{weights_path.as_posix()}` (`conf >= {conf}`)",
        f"- **Crop policy**: `+{int(margin_ratio * 100)}%` margin (clamped), black square letterbox-pad, lossless `{out_size}x{out_size}` PNG",
        f"- **Total eligible**: {report['total_eligible']} | **OK (1 box)**: {report['ok_count']} | **Missed (0 boxes)**: {report['missed_count']} | **Ambiguous (>1 box)**: {report['ambiguous_count']}",
        f"- **GT IoU**: mean={report['mean_gt_iou']}, min={report['min_gt_iou']}",
        "",
        "## Crop Failures (Missed Detections — No Silent GT Fallback)",
    ]
    if crop_failures:
        for r in crop_failures:
            md.append(f"- `{r['stem']}` ({r['session_id']}, {r['condition']}, {r['box_size']})")
    else:
        md.append("- None (0 missed detections).")
    md.extend(["", "## Ambiguous Detections (>1 Box)"])
    if ambiguous_detections:
        for r in ambiguous_detections:
            md.append(f"- `{r['stem']}` ({r['session_id']}, {r['condition']}, {r['box_size']}): n={r['num_detections']}, top_conf={r['selected_conf']}")
    else:
        md.append("- None (0 multi-box detections).")
    (out_dir / "crop_report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return report


def _copy_crop(rec: dict[str, Any], out_dir: Path, dst_dir: Path) -> None:
    if not rec.get("crop_path"):
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_dir / rec["crop_path"], dst_dir / f"{rec['stem']}.png")


def build_datasets(
    out_dir: Path = DEFAULT_OUT_DIR,
    zip_path: Path = DEFAULT_ZIP,
) -> dict[str, Any]:
    """Build leakage-safe Anomalib splits, locked test manifest, leakage report, and Colab zip."""
    crop_report = json.loads((out_dir / "crop_report.json").read_text(encoding="utf-8"))
    records: list[dict[str, Any]] = crop_report["records"]
    ds_root = out_dir / "datasets"
    if ds_root.exists():
        shutil.rmtree(ds_root)
    ds_root.mkdir(parents=True, exist_ok=True)

    # 1. Primary shared_strict split
    shared_dir = ds_root / "shared_strict"
    split_counts: dict[str, int] = Counter()
    split_sessions: dict[str, set[str]] = defaultdict(set)
    split_hashes: dict[str, set[str]] = defaultdict(set)
    val_manifest_items: list[dict[str, Any]] = []
    test_manifest_items: list[dict[str, Any]] = []

    for rec in records:
        sess = rec["session_id"]
        cond = rec["condition"]
        if sess in SHARED_SPLITS["train_good"] and cond == "normal":
            if rec["crop_status"] != "ok":
                continue  # keep train strictly clean; logged in crop_report
            _copy_crop(rec, out_dir, shared_dir / "train" / "good")
            split_counts["train/good"] += 1
            split_sessions["train"].add(sess)
            split_hashes["train"].add(rec["crop_sha256"])
        elif sess in SHARED_SPLITS["val_good"] and cond == "normal":
            _copy_crop(rec, out_dir, shared_dir / "val" / "good")
            if rec["crop_status"] != "missed":
                split_counts["val/good"] += 1
                split_hashes["val"].add(rec["crop_sha256"])
            split_sessions["val"].add(sess)
            val_manifest_items.append(rec)
        elif sess in SHARED_SPLITS["val_damaged"] and cond == "damaged":
            _copy_crop(rec, out_dir, shared_dir / "val" / "damaged")
            if rec["crop_status"] != "missed":
                split_counts["val/damaged"] += 1
                split_hashes["val"].add(rec["crop_sha256"])
            split_sessions["val"].add(sess)
            val_manifest_items.append(rec)
        elif sess in SHARED_SPLITS["test_good"] and cond == "normal":
            _copy_crop(rec, out_dir, shared_dir / "test" / "good")
            if rec["crop_status"] != "missed":
                split_counts["test/good"] += 1
                split_hashes["test"].add(rec["crop_sha256"])
            split_sessions["test"].add(sess)
            slice_tag = "strict_e2e_unseen"
            test_manifest_items.append({**rec, "slice_tag": slice_tag})
        elif sess in SHARED_SPLITS["test_damaged"] and cond == "damaged":
            _copy_crop(rec, out_dir, shared_dir / "test" / "damaged")
            if rec["crop_status"] != "missed":
                split_counts["test/damaged"] += 1
                split_hashes["test"].add(rec["crop_sha256"])
            split_sessions["test"].add(sess)
            slice_tag = "yolo_seen_patchcore_unseen" if rec["yolo_seen"] else "strict_e2e_unseen"
            test_manifest_items.append({**rec, "slice_tag": slice_tag})

    # Verify strict leakage invariants
    assert not (split_sessions["train"] & split_sessions["val"]), "Session leakage train<->val"
    assert not (split_sessions["train"] & split_sessions["test"]), "Session leakage train<->test"
    assert not (split_sessions["val"] & split_sessions["test"]), "Session leakage val<->test"
    assert not (split_hashes["train"] & split_hashes["val"]), "SHA256 duplicate train<->val"
    assert not (split_hashes["train"] & split_hashes["test"]), "SHA256 duplicate train<->test"
    assert not (split_hashes["val"] & split_hashes["test"]), "SHA256 duplicate val<->test"

    # 2. Size-specific normal-only baselines (3x2 and 6x3)
    s32_dir = ds_root / "size_3x2_normal_only"
    s63_dir = ds_root / "size_6x3_normal_only"
    for rec in records:
        if rec["condition"] != "normal" or rec["crop_status"] == "missed":
            continue
        sess = rec["session_id"]
        if sess == "S05" and rec["crop_status"] == "ok":
            _copy_crop(rec, out_dir, s32_dir / "train" / "good")
        elif sess == "S06":
            _copy_crop(rec, out_dir, s32_dir / "val" / "good")
        elif sess == "S07":
            _copy_crop(rec, out_dir, s32_dir / "test" / "good")
        elif sess in {"S02", "S04"} and rec["crop_status"] == "ok":
            _copy_crop(rec, out_dir, s63_dir / "train" / "good")
        elif sess == "S03":
            _copy_crop(rec, out_dir, s63_dir / "test" / "good")

    # 3. Size 4x4 leaky within-S08 diagnostic (explicitly marked LEAKY)
    s44_dir = ds_root / "size_4x4_leaky_diagnostic"
    s08_normals = sorted(
        [r for r in records if r["session_id"] == "S08" and r["condition"] == "normal" and r["crop_status"] != "missed"],
        key=lambda r: parse_stem_timestamp(r["stem"]),
    )
    # Split S08 at its >=12.1s temporal gaps: 0:43 train, 43:63 val, 63: test
    n_s08 = len(s08_normals)
    t_end = min(43, n_s08)
    v_end = min(63, n_s08)
    for idx, rec in enumerate(s08_normals):
        if idx < t_end and rec["crop_status"] == "ok":
            _copy_crop(rec, out_dir, s44_dir / "train" / "good")
        elif t_end <= idx < v_end:
            _copy_crop(rec, out_dir, s44_dir / "val" / "good")
        elif idx >= v_end:
            _copy_crop(rec, out_dir, s44_dir / "test" / "good")
    for rec in records:
        if rec["condition"] == "damaged" and rec["crop_status"] != "missed":
            if rec["session_id"] == "S10":
                _copy_crop(rec, out_dir, s44_dir / "val" / "damaged")
            elif rec["session_id"] in {"S09", "S11"}:
                _copy_crop(rec, out_dir, s44_dir / "test" / "damaged")

    (s44_dir / "LEAKY_WITHIN_SESSION_DIAGNOSTIC.txt").write_text(
        "WARNING: LEAKY_WITHIN_SESSION_DIAGNOSTIC\n"
        "S08 (the sole 4x4 normal session) is split temporally (0:43 train, 43:63 val, 63:74 test).\n"
        "This diagnostic is NOT independent and MUST NEVER be used for primary threshold calibration.\n",
        encoding="utf-8",
    )

    # Sort manifests & lock test manifest SHA-256
    test_sorted = sorted(test_manifest_items, key=lambda r: r["stem"])
    val_sorted = sorted(val_manifest_items, key=lambda r: r["stem"])
    manifest_payload_bytes = json.dumps(test_sorted, sort_keys=True).encode("utf-8")
    locked_manifest = {
        "note": "SHA-256 locked test set for PatchCore evaluation. Never use for threshold calibration or tuning.",
        "manifest_sha256": sha256_bytes(manifest_payload_bytes),
        "total_images": len(test_sorted),
        "strict_e2e_unseen_count": sum(1 for r in test_sorted if r["slice_tag"] == "strict_e2e_unseen"),
        "yolo_seen_patchcore_unseen_count": sum(1 for r in test_sorted if r["slice_tag"] == "yolo_seen_patchcore_unseen"),
        "missed_crop_count": sum(1 for r in test_sorted if r["crop_status"] == "missed"),
        "ambiguous_crop_count": sum(1 for r in test_sorted if r["crop_status"] == "ambiguous"),
        "items": test_sorted,
    }
    (out_dir / "locked_test_manifest.json").write_text(json.dumps(locked_manifest, indent=2), encoding="utf-8")
    (out_dir / "val_manifest.json").write_text(json.dumps({"total_images": len(val_sorted), "items": val_sorted}, indent=2), encoding="utf-8")

    # Leakage report
    leakage_lines = [
        "# PatchCore Split & Leakage Report",
        "",
        f"- **Locked test manifest SHA-256**: `{locked_manifest['manifest_sha256']}`",
        f"- **shared_strict counts**: {dict(sorted(split_counts.items()))}",
        "- **Cross-split session overlap (shared_strict)**: 0",
        "- **Damaged samples in any train split**: 0",
        "- **Cross-split crop SHA-256 duplicates (shared_strict)**: 0",
        "- **size_4x4_leaky_diagnostic**: `leaky_within_session=true` (S08 temporal split; quarantined from primary calibration).",
        "",
        "## Disclaimers & Limitations",
        "- Physical-object independence across same-size sessions (`S02-S04`, `S05-S07`, `S09-S11`) is NOT claimed.",
        "- Generalization across box sizes (`3x2`, `4x4`, `6x3`) is NOT claimed.",
        "- Size-specific `3x2` and `6x3` baselines have 0 damaged samples (normal-only evaluation; no threshold calibration).",
    ]
    (out_dir / "leakage_report.md").write_text("\n".join(leakage_lines) + "\n", encoding="utf-8")

    # Package zip for Colab
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for sub in ("datasets",):
            for p in sorted((out_dir / sub).rglob("*")):
                if p.is_file():
                    zf.write(p, p.relative_to(out_dir).as_posix())
        for fname in ("locked_test_manifest.json", "val_manifest.json", "crop_report.json", "audit_report.json", "leakage_report.md"):
            fp = out_dir / fname
            if fp.exists():
                zf.write(fp, fname)

    return {
        "shared_counts": dict(split_counts),
        "locked_test_sha256": locked_manifest["manifest_sha256"],
        "zip_path": zip_path.as_posix(),
        "zip_size_mb": round(zip_path.stat().st_size / (1024 * 1024), 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PatchCore dataset audit, YOLO V2 cropper, and split builder")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("audit", "crop", "build", "all"):
        p = sub.add_parser(name)
        p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
        p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
        p.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
        p.add_argument("--zip-path", type=Path, default=DEFAULT_ZIP)
        p.add_argument("--conf", type=float, default=0.25)

    args = parser.parse_args(argv)
    if args.cmd in ("audit", "all"):
        res = audit_manifest(args.manifest, args.out_dir)
        print("AUDIT:", json.dumps({k: res[k] for k in ("raw_counts", "eligible_count", "excluded_count", "missing_files", "hash_mismatches")}))
    if args.cmd in ("crop", "all"):
        res = crop_eligible_images(args.manifest, DEFAULT_LABELS_DIR, args.out_dir, args.weights, conf=args.conf)
        print("CROP:", json.dumps({k: res[k] for k in ("total_eligible", "ok_count", "missed_count", "ambiguous_count", "mean_gt_iou", "min_gt_iou")}))
    if args.cmd in ("build", "all"):
        res = build_datasets(args.out_dir, args.zip_path)
        print("BUILD:", json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
