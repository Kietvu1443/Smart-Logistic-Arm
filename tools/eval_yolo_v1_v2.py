"""Independent locked-test-set evaluation comparing YOLO V1 (best.pt) vs V2 (best_v2.pt)."""
import argparse
import collections
import hashlib
import json
import os
import time

import cv2
import numpy as np


def box_iou_matrix(gt_boxes, pred_boxes):
    """Compute IoU matrix [N_gt, N_pred] for xyxy boxes."""
    if not len(gt_boxes) or not len(pred_boxes):
        return np.zeros((len(gt_boxes), len(pred_boxes)), dtype=np.float64)
    g = np.asarray(gt_boxes, dtype=np.float64)
    p = np.asarray(pred_boxes, dtype=np.float64)
    ix1 = np.maximum(g[:, None, 0], p[None, :, 0])
    iy1 = np.maximum(g[:, None, 1], p[None, :, 1])
    ix2 = np.minimum(g[:, None, 2], p[None, :, 2])
    iy2 = np.minimum(g[:, None, 3], p[None, :, 3])
    inter = np.maximum(0.0, ix2 - ix1) * np.maximum(0.0, iy2 - iy1)
    ga = np.maximum(0.0, (g[:, 2] - g[:, 0]) * (g[:, 3] - g[:, 1]))
    pa = np.maximum(0.0, (p[:, 2] - p[:, 0]) * (p[:, 3] - p[:, 1]))
    union = ga[:, None] + pa[None, :] - inter
    return np.where(union > 0, inter / union, 0.0)


def _compute_ap(recalls, precisions):
    mrec = np.concatenate(([0.0], recalls, [1.0]))
    mpre = np.concatenate(([1.0], precisions, [0.0]))
    for i in range(len(mpre) - 1, 0, -1):
        mpre[i - 1] = max(mpre[i - 1], mpre[i])
    idx = np.where(mrec[1:] != mrec[:-1])[0]
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def evaluate_slice(records, conf_thr=0.25):
    """Evaluate detection metrics on a slice of image records.

    Each record: {'gt': [(x1,y1,x2,y2), ...], 'preds': [(x1,y1,x2,y2,conf), ...], 'condition': str}.
    """
    n_gt = sum(len(r["gt"]) for r in records)
    all_preds = []
    for img_i, r in enumerate(records):
        for x1, y1, x2, y2, conf in r["preds"]:
            all_preds.append((float(conf), img_i, (x1, y1, x2, y2)))
    all_preds.sort(key=lambda x: -x[0])

    # Precision / Recall / mean IoU at conf_thr & IoU=0.50
    tp_conf = fp_conf = 0
    matched_ious = []
    for r in records:
        gt = r["gt"]
        preds = sorted([p for p in r["preds"] if p[4] >= conf_thr], key=lambda p: -p[4])
        used = set()
        ious = box_iou_matrix(gt, [p[:4] for p in preds])
        for pi in range(len(preds)):
            best_gi, best_iou = -1, 0.0
            for gi in range(len(gt)):
                if gi not in used and ious[gi, pi] > best_iou:
                    best_gi, best_iou = gi, float(ious[gi, pi])
            if best_iou >= 0.50 and best_gi >= 0:
                used.add(best_gi)
                tp_conf += 1
                matched_ious.append(best_iou)
            else:
                fp_conf += 1

    precision = tp_conf / (tp_conf + fp_conf) if (tp_conf + fp_conf) > 0 else 0.0
    recall = tp_conf / n_gt if n_gt > 0 else 0.0
    mean_iou = float(np.mean(matched_ious)) if matched_ious else 0.0

    # AP across IoU 0.50..0.95
    aps = []
    if n_gt > 0 and all_preds:
        for iou_thr in np.linspace(0.50, 0.95, 10):
            used_by_img = collections.defaultdict(set)
            tps = np.zeros(len(all_preds), dtype=np.float64)
            fps = np.zeros(len(all_preds), dtype=np.float64)
            for k, (_, img_i, pbox) in enumerate(all_preds):
                gt = records[img_i]["gt"]
                if not gt:
                    fps[k] = 1.0
                    continue
                ious = box_iou_matrix(gt, [pbox])[:, 0]
                best_gi = int(np.argmax(ious))
                if ious[best_gi] >= iou_thr and best_gi not in used_by_img[img_i]:
                    used_by_img[img_i].add(best_gi)
                    tps[k] = 1.0
                else:
                    fps[k] = 1.0
            tp_cum = np.cumsum(tps)
            fp_cum = np.cumsum(fps)
            recs = tp_cum / n_gt
            precs = tp_cum / np.maximum(tp_cum + fp_cum, 1e-12)
            aps.append(_compute_ap(recs, precs))
    map50 = aps[0] if aps else 0.0
    map50_95 = float(np.mean(aps)) if aps else 0.0

    return {
        "images": len(records),
        "gt_boxes": n_gt,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "map50": round(map50, 4),
        "map50_95": round(map50_95, 4),
        "mean_iou": round(mean_iou, 4),
    }


def evaluate_background_fps(bg_records, conf_thr=0.25):
    """Evaluate false positives specifically on confirmed background frames."""
    n = len(bg_records)
    fp_boxes = 0
    fp_images = 0
    max_conf = 0.0
    for r in bg_records:
        hits = [p[4] for p in r["preds"] if p[4] >= conf_thr]
        if hits:
            fp_images += 1
            fp_boxes += len(hits)
            max_conf = max(max_conf, max(hits))
    return {
        "bg_images": n,
        "fp_images": fp_images,
        "fp_boxes": fp_boxes,
        "fp_image_rate": round(fp_images / n, 4) if n > 0 else 0.0,
        "max_fp_conf": round(max_conf, 4),
    }


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest_integrity(manifest_path):
    """Verify locked_test_manifest.json has not drifted since lock time."""
    with open(manifest_path, encoding="utf-8") as f:
        man = json.load(f)
    base_dir = os.path.dirname(manifest_path)
    entries = []
    for item in man["items"]:
        img_sha = _sha256_file(os.path.join(base_dir, item["img_rel"]))
        lab_sha = _sha256_file(os.path.join(base_dir, item["lab_rel"]))
        if img_sha != item["img_sha256"] or lab_sha != item["lab_sha256"]:
            raise AssertionError(f"Locked test item modified: {item['export_name']}")
        entries.append((item["export_name"], img_sha, lab_sha))
    entries.sort(key=lambda e: e[0])
    digest = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
    if digest != man["manifest_sha256"]:
        raise AssertionError(f"Locked test manifest SHA-256 mismatch: {digest} != {man['manifest_sha256']}")
    return man


def evaluate_localization_failures(records, conf_thr=0.25, low_iou_thr=0.75):
    """Inspect missed GTs (FN), extra detections on box images (FP), and low-IoU matches."""
    fn_stems = []
    fp_stems = []
    low_iou_matches = []
    matched_ious = []
    for r in records:
        if r.get("condition") == "background":
            continue
        gt = r["gt"]
        preds = sorted([p for p in r["preds"] if p[4] >= conf_thr], key=lambda p: -p[4])
        used = set()
        ious = box_iou_matrix(gt, [p[:4] for p in preds])
        for pi in range(len(preds)):
            best_gi, best_iou = -1, 0.0
            for gi in range(len(gt)):
                if gi not in used and ious[gi, pi] > best_iou:
                    best_gi, best_iou = gi, float(ious[gi, pi])
            if best_iou >= 0.50 and best_gi >= 0:
                used.add(best_gi)
                matched_ious.append(best_iou)
                if best_iou < low_iou_thr:
                    low_iou_matches.append({
                        "stem": r.get("stem", "?"),
                        "box_size": r.get("box_size", "?"),
                        "condition": r.get("condition", "?"),
                        "iou": round(best_iou, 4),
                        "conf": round(float(preds[pi][4]), 4),
                    })
            else:
                fp_stems.append(r.get("stem", "?"))
        for gi in range(len(gt)):
            if gi not in used:
                fn_stems.append(r.get("stem", "?"))
    return {
        "fn_count": len(fn_stems),
        "fn_stems_sample": fn_stems[:10],
        "fp_on_box_images": len(fp_stems),
        "fp_stems_sample": fp_stems[:10],
        "low_iou_count": len(low_iou_matches),
        "low_iou_matches": sorted(low_iou_matches, key=lambda x: x["iou"])[:10],
        "min_matched_iou": round(min(matched_ious), 4) if matched_ious else 0.0,
    }


def _load_gt_xyxy(lab_path, w, h):
    boxes = []
    with open(lab_path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            _, cx, cy, bw, bh = map(float, s.split()[:5])
            x1 = (cx - bw / 2.0) * w
            y1 = (cy - bh / 2.0) * h
            x2 = (cx + bw / 2.0) * w
            y2 = (cy + bh / 2.0) * h
            boxes.append((x1, y1, x2, y2))
    return boxes


def _run_model_on_manifest(weights_path, manifest_path, conf_thr=0.25, imgsz=640):
    import torch
    from ultralytics import YOLO

    man = verify_manifest_integrity(manifest_path)
    base_dir = os.path.dirname(manifest_path)
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    half = device.startswith("cuda")
    model = YOLO(weights_path)

    # Warmup
    dummy = np.zeros((imgsz, imgsz, 3), dtype=np.uint8)
    for _ in range(3):
        model.predict(dummy, imgsz=imgsz, device=device, quantize=16 if half else None, verbose=False)

    records = []
    frames = []
    for item in man["items"]:
        img_p = os.path.join(base_dir, item["img_rel"])
        lab_p = os.path.join(base_dir, item["lab_rel"])
        im = cv2.imread(img_p)
        h, w = im.shape[:2]
        frames.append(im)
        gt = _load_gt_xyxy(lab_p, w, h)
        r = model.predict(im, imgsz=imgsz, conf=0.001, device=device, quantize=16 if half else None, verbose=False)[0]
        preds = []
        for i in range(len(r.boxes)):
            x1, y1, x2, y2 = r.boxes.xyxy[i].tolist()
            c = float(r.boxes.conf[i])
            preds.append((x1, y1, x2, y2, c))
        records.append({
            "stem": item["stem"],
            "box_size": item["box_size"],
            "condition": item["condition"],
            "gt": gt,
            "preds": preds,
        })

    # Latency benchmark on CUDA (if available) and CPU
    latency = {}
    bench_frames = frames[:min(30, len(frames))]
    for dev_name, use_half in ([("cuda:0", True)] if torch.cuda.is_available() else []) + [("cpu", False)]:
        q = 16 if use_half else None
        for _ in range(min(10, len(bench_frames))):
            model.predict(bench_frames[0], imgsz=imgsz, device=dev_name, quantize=q, verbose=False)
        if dev_name.startswith("cuda"):
            torch.cuda.synchronize()
        ts = []
        for fr in bench_frames:
            t0 = time.perf_counter()
            model.predict(fr, imgsz=imgsz, device=dev_name, quantize=q, verbose=False)
            if dev_name.startswith("cuda"):
                torch.cuda.synchronize()
            ts.append((time.perf_counter() - t0) * 1000.0)
        latency[dev_name] = {
            "mean_ms": round(float(np.mean(ts)), 2),
            "median_ms": round(float(np.median(ts)), 2),
            "p95_ms": round(float(np.percentile(ts, 95)), 2),
        }

    # Slices
    box_records = [r for r in records if r["condition"] != "background"]
    bg_records = [r for r in records if r["condition"] == "background"]
    slices = {
        "overall_all": evaluate_slice(records, conf_thr=conf_thr),
        "overall_boxes": evaluate_slice(box_records, conf_thr=conf_thr),
        "normal_boxes": evaluate_slice([r for r in records if r["condition"] == "normal"], conf_thr=conf_thr),
        "damaged_boxes": evaluate_slice([r for r in records if r["condition"] == "damaged"], conf_thr=conf_thr),
    }
    for sz in ("3x2", "4x4", "6x3"):
        sub = [r for r in records if r["box_size"] == sz]
        if sub:
            slices[f"size_{sz}"] = evaluate_slice(sub, conf_thr=conf_thr)

    return {
        "weights": weights_path,
        "manifest_sha256": man["manifest_sha256"],
        "slices": slices,
        "background_fp": evaluate_background_fps(bg_records, conf_thr=conf_thr),
        "localization_failures": evaluate_localization_failures(records, conf_thr=conf_thr),
        "latency_ms": latency,
    }


def format_report_md(results_by_name):
    lines = ["# YOLO Locked Test-Set Evaluation Report", ""]
    names = list(results_by_name.keys())
    first = results_by_name[names[0]]
    lines.append(f"- **Locked test manifest SHA-256**: `{first['manifest_sha256']}`")
    for n, res in results_by_name.items():
        lines.append(f"- **{n}**: `{res['weights']}`")
    lines += [
        "",
        "## Detection Metrics (conf=0.25 for P/R/IoU; AP across conf>=0.001)",
        "| Model | Slice | Images | GT Boxes | Precision | Recall | mAP50 | mAP50-95 | Mean IoU |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for n, res in results_by_name.items():
        for sname, m in res["slices"].items():
            lines.append(
                f"| {n} | {sname} | {m['images']} | {m['gt_boxes']} | "
                f"{m['precision']:.4f} | {m['recall']:.4f} | {m['map50']:.4f} | {m['map50_95']:.4f} | {m['mean_iou']:.4f} |"
            )

    lines += [
        "",
        "## Background False Positives (conf >= 0.25)",
        "| Model | BG Images | FP Images | FP Boxes | FP Image Rate | Max FP Conf |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for n, res in results_by_name.items():
        bg = res["background_fp"]
        lines.append(
            f"| {n} | {bg['bg_images']} | {bg['fp_images']} | {bg['fp_boxes']} | "
            f"{bg['fp_image_rate']:.4f} | {bg['max_fp_conf']:.4f} |"
        )

    lines += [
        "",
        "## Localization Failures (conf >= 0.25, IoU >= 0.50 match, low IoU < 0.75)",
        "| Model | Missed GTs (FN) | Extra FP on Box Images | Low-IoU Matches (<0.75) | Min Matched IoU |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for n, res in results_by_name.items():
        lf = res.get("localization_failures", {})
        lines.append(
            f"| {n} | {lf.get('fn_count', 0)} | {lf.get('fp_on_box_images', 0)} | "
            f"{lf.get('low_iou_count', 0)} | {lf.get('min_matched_iou', 0.0):.4f} |"
        )
    for n, res in results_by_name.items():
        lf = res.get("localization_failures", {})
        if lf.get("low_iou_matches"):
            lines.append(f"- **{n} lowest-IoU matches**: " + ", ".join(
                f"`{m['stem']}` ({m['box_size']}/{m['condition']}, IoU={m['iou']:.3f}, conf={m['conf']:.2f})"
                for m in lf["low_iou_matches"][:5]
            ))
        if lf.get("fn_stems_sample"):
            lines.append(f"- **{n} missed GT sample stems**: " + ", ".join(f"`{s}`" for s in lf["fn_stems_sample"][:5]))

    lines += [
        "",
        "## Inference Latency (imgsz=640)",
        "| Model | Device | Mean (ms) | Median (ms) | P95 (ms) |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for n, res in results_by_name.items():
        for dev, lm in res["latency_ms"].items():
            lines.append(f"| {n} | {dev} | {lm['mean_ms']:.2f} | {lm['median_ms']:.2f} | {lm['p95_ms']:.2f} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="Evaluate YOLO V1 / V2 on locked test manifest")
    ap.add_argument("--v1", default="models/best.pt")
    ap.add_argument("--v2", default=None)
    ap.add_argument("--manifest", default="dataset/v2_yolo/locked_test_manifest.json")
    ap.add_argument("--out", default="dataset/v2_yolo/eval_v1_baseline.md")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--imgsz", type=int, default=640)
    a = ap.parse_args()

    results = {"V1": _run_model_on_manifest(a.v1, a.manifest, conf_thr=a.conf, imgsz=a.imgsz)}
    if a.v2:
        results["V2"] = _run_model_on_manifest(a.v2, a.manifest, conf_thr=a.conf, imgsz=a.imgsz)

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    md = format_report_md(results)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(md)
    json_out = os.path.splitext(a.out)[0] + ".json"
    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"Saved {a.out} and {json_out}")


if __name__ == "__main__":
    main()
