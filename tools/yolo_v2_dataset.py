"""V2 dataset extraction, audit, visual review sheets, leakage-safe split, and packaging."""
import argparse
import collections
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile

import cv2
import numpy as np
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import label_core as lc  # noqa: E402

IMG_RE = re.compile(r"(\d{8}_\d{6}_\d{3})")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_timestamp(stem):
    m = IMG_RE.search(stem)
    return dt.datetime.strptime(m.group(1), "%Y%m%d_%H%M%S_%f") if m else None


def cluster_sessions(stems, gap_s=30.0):
    """Group stems chronologically into S01, S02, ... using timestamp gaps > gap_s."""
    timed = []
    untimed = []
    for s in stems:
        t = parse_timestamp(s)
        (timed if t is not None else untimed).append((t, s))
    timed.sort()
    sessions = []
    for t, s in timed:
        if not sessions or (t - sessions[-1][-1][0]).total_seconds() > gap_s:
            sessions.append([(t, s)])
        else:
            sessions[-1].append((t, s))
    stem_to_session = {}
    session_info = []
    for idx, grp in enumerate(sessions, 1):
        sid = f"S{idx:02d}"
        for _, s in grp:
            stem_to_session[s] = sid
        session_info.append({
            "session_id": sid,
            "start": grp[0][0].isoformat(),
            "end": grp[-1][0].isoformat(),
            "count": len(grp),
            "stems": [s for _, s in grp],
        })
    if untimed:
        sid = f"S{len(sessions) + 1:02d}"
        for _, s in untimed:
            stem_to_session[s] = sid
        session_info.append({
            "session_id": sid,
            "start": None,
            "end": None,
            "count": len(untimed),
            "stems": [s for _, s in untimed],
        })
    return stem_to_session, session_info


def extract_zip(zip_path, out_sources_dir):
    """Safely extract dataset.zip into out_sources_dir/{raw,labeled}/... without overwriting V1."""
    raw_out = os.path.join(out_sources_dir, "raw")
    lab_out = os.path.join(out_sources_dir, "labeled")
    os.makedirs(raw_out, exist_ok=True)
    os.makedirs(lab_out, exist_ok=True)
    extracted = {"raw": 0, "labeled": 0}
    with zipfile.ZipFile(zip_path, "r") as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in norm.split("/"):
                raise ValueError(f"Unsafe zip path: {info.filename}")
            if norm.startswith("dataset/raw/"):
                rel = norm[len("dataset/raw/"):]
                dst = os.path.join(raw_out, rel)
                extracted["raw"] += 1
            elif norm.startswith("dataset/labeled/"):
                rel = norm[len("dataset/labeled/"):]
                dst = os.path.join(lab_out, rel)
                extracted["labeled"] += 1
            else:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with z.open(info, "r") as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out)
    return extracted


def _scan_dir(raw_root, lab_root):
    raw_imgs = lc.list_images(raw_root)
    raw_map = {}
    for p in raw_imgs:
        stem = os.path.splitext(os.path.basename(p))[0]
        raw_map[stem] = p
    lab_map = {}
    if os.path.exists(lab_root):
        for dp, _, fs in os.walk(lab_root):
            for f in fs:
                if f.lower().endswith(".txt"):
                    stem = os.path.splitext(f)[0]
                    lab_map[stem] = os.path.join(dp, f)
    return raw_map, lab_map


def validate_label_file(path):
    """Return (boxes_list, bad_lines_list). Empty file -> ([], [])."""
    boxes = []
    bad = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for idx, raw_line in enumerate(f, 1):
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) != 5:
                bad.append((idx, "len!=5", line))
                continue
            try:
                cls_id = int(parts[0])
                cx, cy, bw, bh = map(float, parts[1:])
            except ValueError:
                bad.append((idx, "parse_error", line))
                continue
            if cls_id != 0:
                bad.append((idx, f"class_id={cls_id}!=0", line))
            if not (0.0 <= cx <= 1.0 and 0.0 <= cy <= 1.0 and 0.0 < bw <= 1.0 and 0.0 < bh <= 1.0):
                bad.append((idx, "coord_out_of_range", line))
            if (cx - bw / 2 < -1e-4) or (cx + bw / 2 > 1.0001) or (cy - bh / 2 < -1e-4) or (cy + bh / 2 > 1.0001):
                bad.append((idx, "edge_out_of_bounds", line))
            boxes.append((cls_id, cx, cy, bw, bh))
    return boxes, bad


def _tight_dhash_pairs(hashes_a, hashes_b=None, thr=2):
    """Non-chaining pairwise tight dHash matches (hamming <= thr)."""
    pairs = []
    if hashes_b is None:
        keys = sorted(hashes_a)
        for i in range(len(keys)):
            ka = keys[i]
            ha = hashes_a[ka]
            for j in range(i + 1, len(keys)):
                kb = keys[j]
                d = lc.hamming(ha, hashes_a[kb])
                if d <= thr:
                    pairs.append((ka, kb, d))
    else:
        for ka, ha in sorted(hashes_a.items()):
            for kb, hb in sorted(hashes_b.items()):
                d = lc.hamming(ha, hb)
                if d <= thr:
                    pairs.append((ka, kb, d))
    return pairs


def audit_datasets(v1_raw, v1_lab, v2_raw, v2_lab, dhash_thr=2):
    """Audit V1 and V2 datasets for correspondence, labels, duplicates, sessions, and outliers."""
    v1_rmap, v1_lmap = _scan_dir(v1_raw, v1_lab)
    v2_rmap, v2_lmap = _scan_dir(v2_raw, v2_lab)

    def _inspect_side(rmap, lmap, tag):
        missing_lab = sorted(set(rmap) - set(lmap))
        orphan_lab = sorted(set(lmap) - set(rmap))
        matched = sorted(set(rmap) & set(lmap))
        res_counts = collections.Counter()
        corrupt = []
        shas = {}
        dhashes = {}
        sha_groups = collections.defaultdict(list)
        bad_lines = []
        bg_stems = []
        suspicious = []
        total_boxes = 0

        for stem, img_path in sorted(rmap.items()):
            sha = sha256_file(img_path)
            shas[stem] = sha
            sha_groups[sha].append(stem)
            im = cv2.imread(img_path)
            if im is None:
                corrupt.append(stem)
                continue
            h, w = im.shape[:2]
            res_counts[f"{w}x{h}"] += 1
            dhashes[stem] = lc.dhash(im)

            if stem in lmap:
                boxes, bad = validate_label_file(lmap[stem])
                for b in bad:
                    bad_lines.append({"stem": stem, "line": b[0], "reason": b[1], "text": b[2]})
                total_boxes += len(boxes)
                if not boxes:
                    bg_stems.append(stem)
                else:
                    areas = [b[3] * b[4] for b in boxes]
                    reasons = []
                    if w != h and any(a > 0.95 for a in areas):
                        reasons.append("full_frame_non_square")
                    if any(a < 0.01 for a in areas):
                        reasons.append("tiny_box")
                    if len(boxes) != 1:
                        reasons.append(f"box_count={len(boxes)}")
                    if reasons:
                        suspicious.append({
                            "stem": stem,
                            "resolution": f"{w}x{h}",
                            "boxes": [list(b) for b in boxes],
                            "max_area": round(max(areas), 4),
                            "reasons": reasons,
                        })

        exact_dups = [sorted(v) for v in sha_groups.values() if len(v) > 1]
        return {
            "tag": tag,
            "raw_count": len(rmap),
            "labeled_count": len(lmap),
            "matched_count": len(matched),
            "missing_label_stems": missing_lab,
            "orphan_label_stems": orphan_lab,
            "corrupt_stems": corrupt,
            "resolutions": dict(res_counts),
            "total_boxes": total_boxes,
            "background_stems": bg_stems,
            "bad_lines": bad_lines,
            "suspicious_annotations": suspicious,
            "exact_sha_duplicates": exact_dups,
            "shas": shas,
            "dhashes": dhashes,
        }

    v1_info = _inspect_side(v1_rmap, v1_lmap, "v1")
    v2_info = _inspect_side(v2_rmap, v2_lmap, "v2")

    stem_to_sess, sess_info = cluster_sessions(sorted(v2_rmap))
    for s in sess_info:
        s["labeled_count"] = sum(1 for st in s["stems"] if st in v2_lmap)
        s["unlabeled_count"] = s["count"] - s["labeled_count"]

    cross_sha = sorted(set(v1_info["shas"].values()) & set(v2_info["shas"].values()))
    v2_tight_dups = _tight_dhash_pairs(v2_info["dhashes"], thr=dhash_thr)
    cross_tight_dups = _tight_dhash_pairs(v1_info["dhashes"], v2_info["dhashes"], thr=dhash_thr)

    report = {
        "v1": {k: v for k, v in v1_info.items() if k not in ("shas", "dhashes")},
        "v2": {k: v for k, v in v2_info.items() if k not in ("shas", "dhashes")},
        "v2_sessions": [{k: v for k, v in s.items() if k != "stems"} for s in sess_info],
        "v2_stem_to_session": stem_to_sess,
        "cross_v1_v2_sha256_overlap": len(cross_sha),
        "v2_tight_dhash_pairs_count": len(v2_tight_dups),
        "cross_v1_v2_tight_dhash_pairs": cross_tight_dups[:50],
        "cross_v1_v2_tight_dhash_count": len(cross_tight_dups),
    }
    return report


def write_audit_reports(report, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "audit_report.json")
    md_path = os.path.join(out_dir, "audit_report.md")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    v1, v2 = report["v1"], report["v2"]
    lines = [
        "# YOLO V2 Dataset Audit Report",
        "",
        "## Summary",
        f"- **V1**: {v1['raw_count']} raw images, {v1['labeled_count']} labels, {v1['total_boxes']} boxes, "
        f"{len(v1['background_stems'])} background, {len(v1['bad_lines'])} bad lines, resolutions={v1['resolutions']}",
        f"- **V2**: {v2['raw_count']} raw images, {v2['labeled_count']} labels, {v2['total_boxes']} boxes, "
        f"{len(v2['missing_label_stems'])} unlabeled, {len(v2['orphan_label_stems'])} orphan labels, "
        f"{len(v2['background_stems'])} background, {len(v2['bad_lines'])} bad lines, resolutions={v2['resolutions']}",
        f"- **Cross V1↔V2**: exact SHA-256 overlap = {report['cross_v1_v2_sha256_overlap']}, "
        f"tight dHash (<=2) pairs = {report['cross_v1_v2_tight_dhash_count']}",
        f"- **V2 tight dHash (<=2) pairs**: {report['v2_tight_dhash_pairs_count']}",
        "",
        "## V2 Capture Sessions (gap > 30s)",
        "| Session | Start | End | Total | Labeled | Unlabeled |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    for s in report["v2_sessions"]:
        lines.append(
            f"| {s['session_id']} | {s['start']} | {s['end']} | {s['count']} | {s['labeled_count']} | {s['unlabeled_count']} |"
        )
    lines += [
        "",
        f"## Suspicious Annotations ({len(v2['suspicious_annotations'])})",
    ]
    for item in v2["suspicious_annotations"]:
        lines.append(f"- `{item['stem']}` ({item['resolution']}): reasons={item['reasons']}, max_area={item['max_area']}")
    lines += [
        "",
        f"## Unlabeled V2 Images ({len(v2['missing_label_stems'])})",
    ]
    for st in v2["missing_label_stems"]:
        lines.append(f"- `{st}` ({report['v2_stem_to_session'].get(st, '?')})")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return json_path, md_path


def _draw_tile(img_path, label_text, boxes=None, tile_w=360, tile_h=220):
    im = cv2.imread(img_path)
    if im is None:
        canvas = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)
    else:
        ih, iw = im.shape[:2]
        if boxes:
            for _, cx, cy, bw, bh in boxes:
                x1 = int((cx - bw / 2) * iw)
                y1 = int((cy - bh / 2) * ih)
                x2 = int((cx + bw / 2) * iw)
                y2 = int((cy + bh / 2) * ih)
                cv2.rectangle(im, (x1, y1), (x2, y2), (0, 255, 0), 3)
        canvas = cv2.resize(im, (tile_w, tile_h - 28), interpolation=cv2.INTER_AREA)
        bar = np.zeros((28, tile_w, 3), dtype=np.uint8)
        canvas = np.vstack([canvas, bar])
    cv2.putText(canvas, label_text[:44], (6, tile_h - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
    return canvas


def _save_grid(tiles, out_path, cols=5, tile_w=360, tile_h=220):
    if not tiles:
        return None
    rows = (len(tiles) + cols - 1) // cols
    grid = np.zeros((rows * tile_h, cols * tile_w, 3), dtype=np.uint8)
    for idx, t in enumerate(tiles):
        r, c = divmod(idx, cols)
        grid[r * tile_h:(r + 1) * tile_h, c * tile_w:(c + 1) * tile_w] = t
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    cv2.imwrite(out_path, grid)
    return out_path


def render_contact_sheets(v1_raw, v2_raw, v2_lab, review_dir, report):
    v1_rmap, _ = _scan_dir(v1_raw, "")
    v2_rmap, v2_lmap = _scan_dir(v2_raw, v2_lab)
    stem_to_sess = report["v2_stem_to_session"]
    outputs = {}

    # 1. Unlabeled images
    unlab_tiles = []
    for idx, st in enumerate(report["v2"]["missing_label_stems"], 1):
        sid = stem_to_sess.get(st, "?")
        short = st.replace("box_20261216_", "b_").replace("damaged_20261216_", "d_")
        unlab_tiles.append(_draw_tile(v2_rmap[st], f"#{idx:02d} {sid} {short}"))
    outputs["unlabeled"] = _save_grid(unlab_tiles, os.path.join(review_dir, "unlabeled_35.png"), cols=5)

    # 2. Suspicious annotations
    susp_tiles = []
    for idx, item in enumerate(report["v2"]["suspicious_annotations"], 1):
        st = item["stem"]
        short = st.replace("box_20261216_", "b_").replace("damaged_20261216_", "d_")
        susp_tiles.append(_draw_tile(
            v2_rmap[st],
            f"#{idx:02d} {short} a={item['max_area']:.2f} n={len(item['boxes'])}",
            boxes=item["boxes"],
        ))
    outputs["suspicious"] = _save_grid(susp_tiles, os.path.join(review_dir, "suspicious_annotations.png"), cols=5)

    # 3. Sessions overview (3 samples per session)
    by_sess = collections.defaultdict(list)
    for st in sorted(v2_rmap):
        by_sess[stem_to_sess[st]].append(st)
    sess_tiles = []
    for sid in sorted(by_sess):
        stems = by_sess[sid]
        picks = sorted(set([0, len(stems) // 2, len(stems) - 1]))
        for pi in picks:
            st = stems[pi]
            boxes = []
            if st in v2_lmap:
                boxes, _ = validate_label_file(v2_lmap[st])
            im = cv2.imread(v2_rmap[st])
            res = f"{im.shape[1]}x{im.shape[0]}" if im is not None else "?"
            short = st.replace("box_20261216_", "b_").replace("damaged_20261216_", "d_")
            sess_tiles.append(_draw_tile(v2_rmap[st], f"{sid} {res} {short}", boxes=boxes))
    outputs["sessions"] = _save_grid(sess_tiles, os.path.join(review_dir, "sessions_overview.png"), cols=3)

    # 4. V1 vs V2 comparison
    v1_stems = sorted(v1_rmap)
    v2_stems = sorted(v2_rmap)
    cmp_tiles = []
    for i in np.linspace(0, len(v1_stems) - 1, min(8, len(v1_stems)), dtype=int):
        st = v1_stems[i]
        cmp_tiles.append(_draw_tile(v1_rmap[st], f"V1 {st[-12:]}"))
    for i in np.linspace(0, len(v2_stems) - 1, min(8, len(v2_stems)), dtype=int):
        st = v2_stems[i]
        sid = stem_to_sess.get(st, "?")
        cmp_tiles.append(_draw_tile(v2_rmap[st], f"V2 {sid} {st[-12:]}"))
    outputs["v1_vs_v2"] = _save_grid(cmp_tiles, os.path.join(review_dir, "v1_vs_v2_samples.png"), cols=4)
    return outputs


def apply_review(v2_raw, v2_lab, decisions_path, manifest_csv):
    """Apply verified review decisions, create empty .txt ONLY for confirmed_background, write manifest.csv."""
    with open(decisions_path, encoding="utf-8") as f:
        dec = json.load(f)

    confirmed_bg = set(dec.get("confirmed_background", []))
    unlab_with_box = set(dec.get("unlabeled_with_box", []))
    quarantined = set(dec.get("quarantined_labels", []))
    sess_meta = dec.get("session_metadata", {})
    img_overrides = dec.get("image_overrides", {})

    overlap = confirmed_bg & unlab_with_box
    if overlap:
        raise ValueError(f"Stems in both confirmed_background and unlabeled_with_box: {sorted(overlap)}")

    v2_rmap, v2_lmap = _scan_dir(v2_raw, v2_lab)
    stem_to_sess, _ = cluster_sessions(sorted(v2_rmap))

    # Write empty .txt ONLY for verified background stems that currently have NO label (or already empty)
    for st in sorted(confirmed_bg):
        if st not in v2_rmap:
            raise ValueError(f"Unknown confirmed_background stem: {st}")
        if st in v2_lmap:
            boxes, _ = validate_label_file(v2_lmap[st])
            if boxes:
                raise ValueError(f"Cannot mark {st} as background: existing label has {len(boxes)} boxes")
            continue
        rel_img = os.path.relpath(v2_rmap[st], v2_raw)
        dst_txt = os.path.join(v2_lab, os.path.splitext(rel_img)[0] + ".txt")
        os.makedirs(os.path.dirname(dst_txt), exist_ok=True)
        with open(dst_txt, "w", encoding="utf-8") as f:
            f.write("")
        v2_lmap[st] = dst_txt

    os.makedirs(os.path.dirname(manifest_csv), exist_ok=True)
    fieldnames = [
        "dataset", "stem", "rel_img", "rel_lab", "session_id", "resolution",
        "condition", "box_size", "physical_box_group", "exclude_from_test",
        "included", "exclude_reason", "sha256", "dhash",
    ]
    counts = collections.Counter()
    with open(manifest_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for st in sorted(v2_rmap):
            img_p = v2_rmap[st]
            rel_img = os.path.relpath(img_p, v2_raw).replace("\\", "/")
            im = cv2.imread(img_p)
            res = f"{im.shape[1]}x{im.shape[0]}" if im is not None else "0x0"
            dh = str(lc.dhash(im)) if im is not None else "0"
            sha = sha256_file(img_p)
            sid = stem_to_sess[st]
            smeta = dict(sess_meta.get(sid, {}))
            smeta.update(img_overrides.get(st, {}))

            if st in confirmed_bg:
                cond = "background"
                bsize = "background"
                pgrp = smeta.get("physical_box_group", f"{sid}_bg")
                incl, reason = 1, ""
            elif st in unlab_with_box:
                cond = "damaged" if st.startswith("damaged_") else "normal"
                bsize = smeta.get("box_size", "unknown")
                pgrp = smeta.get("physical_box_group", sid)
                incl, reason = 0, "unlabeled_with_box"
            elif st in quarantined:
                cond = "damaged" if st.startswith("damaged_") else "normal"
                bsize = smeta.get("box_size", "unknown")
                pgrp = smeta.get("physical_box_group", sid)
                incl, reason = 0, "quarantined_label"
            elif st not in v2_lmap:
                cond = "damaged" if st.startswith("damaged_") else "normal"
                bsize = smeta.get("box_size", "unknown")
                pgrp = smeta.get("physical_box_group", sid)
                incl, reason = 0, "unlabeled_unverified"
            else:
                cond = "damaged" if st.startswith("damaged_") else "normal"
                bsize = smeta.get("box_size", "unknown")
                pgrp = smeta.get("physical_box_group", sid)
                incl, reason = 1, ""

            rel_lab = os.path.relpath(v2_lmap[st], v2_lab).replace("\\", "/") if st in v2_lmap else ""
            excl_test = int(bool(smeta.get("exclude_from_test", False)))
            w.writerow({
                "dataset": "v2",
                "stem": st,
                "rel_img": rel_img,
                "rel_lab": rel_lab,
                "session_id": sid,
                "resolution": res,
                "condition": cond,
                "box_size": bsize,
                "physical_box_group": pgrp,
                "exclude_from_test": excl_test,
                "included": incl,
                "exclude_reason": reason,
                "sha256": sha,
                "dhash": dh,
            })
            counts[f"incl={incl}:{cond}:{bsize}"] += 1
    return dict(counts)


def _group_by_physical_box(rows):
    """Group rows strictly by physical_box_group (prevents static-background dHash chaining)."""
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r["physical_box_group"]].append(r)
    return list(groups.values())


def _split_v2_groups(rows, ratios=(0.65, 0.15, 0.20), seed=42):
    """Stratified group-aware split across (box_size, condition), respecting exclude_from_test."""
    groups = _group_by_physical_box(rows)
    # Determine primary stratum per group (by majority)
    strata_groups = collections.defaultdict(list)
    for grp in groups:
        c = collections.Counter((r["box_size"], r["condition"]) for r in grp)
        stratum = c.most_common(1)[0][0]
        strata_groups[stratum].append(grp)

    rng = random_gen(seed)
    assign = {}
    total_all = sum(len(g) for glist in strata_groups.values() for g in glist)
    g_targets = {"train": ratios[0] * total_all, "val": ratios[1] * total_all, "test": ratios[2] * total_all}
    g_counts = {"train": 0, "val": 0, "test": 0}
    for stratum in sorted(strata_groups):
        glist = strata_groups[stratum]
        rng.shuffle(glist)
        total = sum(len(g) for g in glist)
        targets = {"train": ratios[0] * total, "val": ratios[1] * total, "test": ratios[2] * total}
        counts = {"train": 0, "val": 0, "test": 0}
        # Assign groups that cannot go to test first, then remaining largest-deficit first
        glist_sorted = sorted(glist, key=lambda g: (not any(int(r["exclude_from_test"]) for r in g), -len(g)))
        for grp in glist_sorted:
            no_test = any(int(r["exclude_from_test"]) for r in grp)
            allowed = ("train", "val") if no_test else ("train", "val", "test")
            chosen = max(
                allowed,
                key=lambda s: (
                    (targets[s] - counts[s]) / targets[s] if targets[s] > 0 else -1e9,
                    (g_targets[s] - g_counts[s]) / g_targets[s] if g_targets[s] > 0 else -1e9,
                ),
            )
            counts[chosen] += len(grp)
            g_counts[chosen] += len(grp)
            for r in grp:
                assign[r["stem"]] = chosen
    return assign


def random_gen(seed):
    import random
    return random.Random(seed)


def build_v2_dataset(
    v1_raw, v1_lab, v2_raw, v2_lab, manifest_csv, out_yolo_dir,
    patchcore_manifest_path, zip_out_path, ratios=(0.65, 0.15, 0.20), seed=42, dhash_thr=2,
    physical_identity_note="Physical box identity across V1 and V2 could not be independently verified from metadata.",
):
    with open(manifest_csv, encoding="utf-8") as f:
        v2_rows = [r for r in csv.DictReader(f) if int(r["included"]) == 1]

    v2_assign = _split_v2_groups(v2_rows, ratios=ratios, seed=seed)

    # Scan V1 -> train only
    v1_rmap, v1_lmap = _scan_dir(v1_raw, v1_lab)
    all_items = []
    for st in sorted(v1_rmap):
        if st not in v1_lmap:
            continue
        im = cv2.imread(v1_rmap[st])
        res = f"{im.shape[1]}x{im.shape[0]}" if im is not None else "0x0"
        all_items.append({
            "dataset": "v1",
            "stem": st,
            "export_name": f"v1__{st}" + os.path.splitext(v1_rmap[st])[1].lower(),
            "img_path": v1_rmap[st],
            "lab_path": v1_lmap[st],
            "split": "train",
            "condition": "normal",
            "box_size": "v1_unknown",
            "session_id": "V1",
            "physical_box_group": "V1_ALL",
            "resolution": res,
            "sha256": sha256_file(v1_rmap[st]),
            "dhash": str(lc.dhash(im)) if im is not None else "0",
        })

    for r in v2_rows:
        st = r["stem"]
        img_p = os.path.join(v2_raw, r["rel_img"])
        lab_p = os.path.join(v2_lab, r["rel_lab"])
        all_items.append({
            "dataset": "v2",
            "stem": st,
            "export_name": f"v2__{st}" + os.path.splitext(img_p)[1].lower(),
            "img_path": img_p,
            "lab_path": lab_p,
            "split": v2_assign[st],
            "condition": r["condition"],
            "box_size": r["box_size"],
            "session_id": r["session_id"],
            "physical_box_group": r["physical_box_group"],
            "resolution": r["resolution"],
            "sha256": r["sha256"],
            "dhash": r["dhash"],
        })

    # Leakage checks
    for it in all_items:
        if it["dataset"] == "v1" and it["split"] != "train":
            raise AssertionError(f"V1 image {it['stem']} leaked into {it['split']}")

    v2_only = [it for it in all_items if it["dataset"] == "v2"]
    pgrp_splits = collections.defaultdict(set)
    sha_splits = collections.defaultdict(set)
    for it in all_items:
        sha_splits[it["sha256"]].add(it["split"])
    for it in v2_only:
        pgrp_splits[it["physical_box_group"]].add(it["split"])
    leaked_pgrp = {k: sorted(v) for k, v in pgrp_splits.items() if len(v) > 1}
    leaked_sha = {k: sorted(v) for k, v in sha_splits.items() if len(v) > 1}
    if leaked_pgrp:
        raise AssertionError(f"physical_box_group leaked across splits: {leaked_pgrp}")
    if leaked_sha:
        raise AssertionError(f"SHA-256 leaked across splits: {leaked_sha}")

    cross_dhash_count = 0
    for i in range(len(v2_only)):
        for j in range(i + 1, len(v2_only)):
            if v2_only[i]["split"] != v2_only[j]["split"] and v2_only[i]["condition"] != "background" and v2_only[j]["condition"] != "background":
                if lc.hamming(int(v2_only[i]["dhash"]), int(v2_only[j]["dhash"])) <= dhash_thr:
                    cross_dhash_count += 1

    # Validate labels & export
    for kind in ("images", "labels"):
        for s in lc.SPLITS:
            d = os.path.join(out_yolo_dir, kind, s)
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)

    split_counts = collections.Counter()
    test_entries = []
    for it in all_items:
        boxes, bad = validate_label_file(it["lab_path"])
        if bad:
            raise ValueError(f"Invalid label in {it['lab_path']}: {bad}")
        if not boxes and it["condition"] != "background":
            raise ValueError(f"Empty label on non-background image {it['stem']} ({it['condition']})")

        s = it["split"]
        img_dst = os.path.join(out_yolo_dir, "images", s, it["export_name"])
        lab_dst = os.path.join(out_yolo_dir, "labels", s, os.path.splitext(it["export_name"])[0] + ".txt")
        shutil.copyfile(it["img_path"], img_dst)
        shutil.copyfile(it["lab_path"], lab_dst)
        split_counts[(s, it["dataset"], it["box_size"], it["condition"])] += 1
        if s == "test":
            test_entries.append({
                "export_name": it["export_name"],
                "stem": it["stem"],
                "box_size": it["box_size"],
                "condition": it["condition"],
                "session_id": it["session_id"],
                "physical_box_group": it["physical_box_group"],
                "resolution": it["resolution"],
                "img_rel": f"images/test/{it['export_name']}",
                "lab_rel": f"labels/test/{os.path.splitext(it['export_name'])[0]}.txt",
                "img_sha256": it["sha256"],
                "lab_sha256": sha256_file(lab_dst),
            })

    cfg = {
        "path": ".",
        "train": "images/train",
        "val": "images/val",
        "test": "images/test",
        "names": {0: "box"},
    }
    with open(os.path.join(out_yolo_dir, "data.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)

    # Split manifest CSV
    split_csv = os.path.join(out_yolo_dir, "split_manifest.csv")
    with open(split_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=[
            "export_name", "dataset", "stem", "split", "condition", "box_size",
            "session_id", "physical_box_group", "resolution", "sha256",
        ])
        w.writeheader()
        for it in all_items:
            w.writerow({k: it[k] for k in w.fieldnames})

    # Locked test manifest
    test_entries.sort(key=lambda e: e["export_name"])
    lock_digest = hashlib.sha256(
        json.dumps([(e["export_name"], e["img_sha256"], e["lab_sha256"]) for e in test_entries], sort_keys=True).encode()
    ).hexdigest()
    locked_path = os.path.join(out_yolo_dir, "locked_test_manifest.json")
    with open(locked_path, "w", encoding="utf-8") as f:
        json.dump({
            "locked": True,
            "purpose": "final_evaluation_only_do_not_tune",
            "seed": seed,
            "manifest_sha256": lock_digest,
            "count": len(test_entries),
            "items": test_entries,
        }, f, indent=2)

    # Leakage report
    leak_md = os.path.join(out_yolo_dir, "leakage_report.md")
    lines = [
        "# V2 Dataset Split & Leakage Check Report",
        "",
        f"- **Seed**: {seed} | **Target V2 ratios**: {ratios}",
        "- **V1 images in `val` or `test`**: 0 (all V1 images assigned to `train` only)",
        f"- **Cross-split `physical_box_group` overlaps (within V2)**: 0",
        f"- **Cross-split SHA-256 exact duplicates**: 0",
        f"- **Cross-split tight dHash (<= {dhash_thr}) pairs (informational, static-background collisions)**: {cross_dhash_count}",
        f"- **Physical-box identity check (V1 ↔ V2)**: {physical_identity_note}",
        f"- **Locked test set**: {len(test_entries)} images (manifest SHA-256: `{lock_digest}`)",
        "",
        "## Split Counts",
        "| Split | Source | Box Size | Condition | Count |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for (s, ds, bs, cd), cnt in sorted(split_counts.items()):
        lines.append(f"| {s} | {ds} | {bs} | {cd} | {cnt} |")
    with open(leak_md, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    # PatchCore manifest (preserve normal vs damaged raw paths)
    pc_groups = {"normal": [], "damaged": [], "background": []}
    for it in v2_only:
        pc_groups.setdefault(it["condition"], []).append({
            "stem": it["stem"],
            "raw_path": os.path.relpath(it["img_path"]).replace("\\", "/"),
            "box_size": it["box_size"],
            "session_id": it["session_id"],
            "physical_box_group": it["physical_box_group"],
            "yolo_split": it["split"],
            "resolution": it["resolution"],
            "sha256": it["sha256"],
        })
    os.makedirs(os.path.dirname(patchcore_manifest_path), exist_ok=True)
    with open(patchcore_manifest_path, "w", encoding="utf-8") as f:
        json.dump({
            "note": "Preserved unmodified raw images grouped for future PatchCore training/evaluation.",
            "counts": {k: len(v) for k, v in pc_groups.items()},
            "groups": pc_groups,
        }, f, indent=2)

    # Zip package for Colab
    os.makedirs(os.path.dirname(zip_out_path), exist_ok=True)
    with zipfile.ZipFile(zip_out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in ("data.yaml", "split_manifest.csv", "locked_test_manifest.json", "leakage_report.md"):
            fp = os.path.join(out_yolo_dir, rel)
            z.write(fp, rel)
        for kind in ("images", "labels"):
            for s in lc.SPLITS:
                d = os.path.join(out_yolo_dir, kind, s)
                for fn in sorted(os.listdir(d)):
                    z.write(os.path.join(d, fn), f"{kind}/{s}/{fn}")

    return {
        "total": len(all_items),
        "test_count": len(test_entries),
        "lock_sha256": lock_digest,
        "zip_mb": round(os.path.getsize(zip_out_path) / 1e6, 2),
    }


def main():
    ap = argparse.ArgumentParser(description="Kilo-Arm YOLO V2 dataset preparation CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract")
    p_ext.add_argument("--zip", default="dataset/dataset.zip")
    p_ext.add_argument("--out", default="dataset/v2_sources")

    p_aud = sub.add_parser("audit")
    p_aud.add_argument("--v1-raw", default="dataset/raw/box")
    p_aud.add_argument("--v1-lab", default="dataset/labeled/box")
    p_aud.add_argument("--v2-raw", default="dataset/v2_sources/raw/box")
    p_aud.add_argument("--v2-lab", default="dataset/v2_sources/labeled/box")
    p_aud.add_argument("--out", default="dataset/v2_yolo")

    p_cs = sub.add_parser("contact-sheets")
    p_cs.add_argument("--v1-raw", default="dataset/raw/box")
    p_cs.add_argument("--v2-raw", default="dataset/v2_sources/raw/box")
    p_cs.add_argument("--v2-lab", default="dataset/v2_sources/labeled/box")
    p_cs.add_argument("--audit-json", default="dataset/v2_yolo/audit_report.json")
    p_cs.add_argument("--out", default="dataset/v2_sources/review")

    p_rev = sub.add_parser("apply-review")
    p_rev.add_argument("--v2-raw", default="dataset/v2_sources/raw/box")
    p_rev.add_argument("--v2-lab", default="dataset/v2_sources/labeled/box")
    p_rev.add_argument("--decisions", default="dataset/v2_sources/review_decisions.json")
    p_rev.add_argument("--manifest", default="dataset/v2_sources/manifest.csv")

    p_bld = sub.add_parser("build")
    p_bld.add_argument("--v1-raw", default="dataset/raw/box")
    p_bld.add_argument("--v1-lab", default="dataset/labeled/box")
    p_bld.add_argument("--v2-raw", default="dataset/v2_sources/raw/box")
    p_bld.add_argument("--v2-lab", default="dataset/v2_sources/labeled/box")
    p_bld.add_argument("--manifest", default="dataset/v2_sources/manifest.csv")
    p_bld.add_argument("--out", default="dataset/v2_yolo")
    p_bld.add_argument("--patchcore", default="dataset/v2_sources/patchcore_manifest.json")
    p_bld.add_argument("--zip-out", default="dist/box_yolo_v2_dataset.zip")
    p_bld.add_argument("--seed", type=int, default=42)
    p_bld.add_argument("--physical-note", default="")

    a = ap.parse_args()
    if a.cmd == "extract":
        print(extract_zip(a.zip, a.out))
    elif a.cmd == "audit":
        rep = audit_datasets(a.v1_raw, a.v1_lab, a.v2_raw, a.v2_lab)
        print(write_audit_reports(rep, a.out))
    elif a.cmd == "contact-sheets":
        with open(a.audit_json, encoding="utf-8") as f:
            rep = json.load(f)
        print(render_contact_sheets(a.v1_raw, a.v2_raw, a.v2_lab, a.out, rep))
    elif a.cmd == "apply-review":
        print(apply_review(a.v2_raw, a.v2_lab, a.decisions, a.manifest))
    elif a.cmd == "build":
        kw = {"physical_identity_note": a.physical_note} if a.physical_note else {}
        print(build_v2_dataset(a.v1_raw, a.v1_lab, a.v2_raw, a.v2_lab, a.manifest, a.out, a.patchcore, a.zip_out, seed=a.seed, **kw))


if __name__ == "__main__":
    main()
