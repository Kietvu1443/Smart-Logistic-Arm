import csv
import json
import os
import zipfile

import cv2
import numpy as np
import pytest

from tools import yolo_v2_dataset as yv2


def _write_img(path, w=128, h=96, seed=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img = np.random.default_rng(seed).integers(0, 255, (h, w, 3), dtype=np.uint8)
    cv2.imwrite(path, img)


def _write_txt(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))


def test_audit_detects_full_frame_and_bad_class(tmp_path):
    v1_r, v1_l = tmp_path / "v1_r", tmp_path / "v1_l"
    v2_r, v2_l = tmp_path / "v2_r", tmp_path / "v2_l"
    _write_img(str(v1_r / "box_20261208_100000_000.jpg"), 160, 90, seed=1)
    _write_txt(str(v1_l / "box_20261208_100000_000.txt"), ["0 0.5 0.5 0.2 0.2"])

    _write_img(str(v2_r / "box_20261216_140000_000.jpg"), 160, 90, seed=2)
    _write_txt(str(v2_l / "box_20261216_140000_000.txt"), ["0 0.5 0.5 0.999 0.998"])
    _write_img(str(v2_r / "box_20261216_140005_000.jpg"), 160, 90, seed=3)
    _write_txt(str(v2_l / "box_20261216_140005_000.txt"), ["1 0.5 0.5 0.2 0.2"])
    _write_img(str(v2_r / "box_20261216_140010_000.jpg"), 160, 90, seed=4)

    rep = yv2.audit_datasets(str(v1_r), str(v1_l), str(v2_r), str(v2_l))
    assert rep["v2"]["raw_count"] == 3
    assert rep["v2"]["missing_label_stems"] == ["box_20261216_140010_000"]
    assert len(rep["v2"]["bad_lines"]) == 1
    assert rep["v2"]["suspicious_annotations"][0]["reasons"] == ["full_frame_non_square"]


def test_apply_review_blocks_unlabeled_box_as_background(tmp_path):
    v2_r, v2_l = tmp_path / "v2_r", tmp_path / "v2_l"
    _write_img(str(v2_r / "box_20261216_140000_000.jpg"), seed=10)
    dec = tmp_path / "dec.json"
    dec.write_text(json.dumps({
        "confirmed_background": ["box_20261216_140000_000"],
        "unlabeled_with_box": ["box_20261216_140000_000"],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="both confirmed_background and unlabeled_with_box"):
        yv2.apply_review(str(v2_r), str(v2_l), str(dec), str(tmp_path / "m.csv"))


def test_build_v2_dataset_no_leakage_and_locked_test(tmp_path):
    v1_r, v1_l = tmp_path / "v1_r", tmp_path / "v1_l"
    v2_r, v2_l = tmp_path / "v2_r", tmp_path / "v2_l"

    for i in range(4):
        st = f"box_20261208_10000{i}_000"
        _write_img(str(v1_r / f"{st}.jpg"), 160, 90, seed=100 + i)
        _write_txt(str(v1_l / f"{st}.txt"), ["0 0.5 0.5 0.2 0.2"])

    # Create 6 distinct sessions across normal/damaged/background
    sessions = {}
    seed = 200
    for s_idx, (prefix, bsize, cond, is_bg) in enumerate([
        ("box", "3x2", "normal", False),
        ("box", "3x2", "normal", False),
        ("box", "4x4", "normal", False),
        ("damaged", "3x2", "damaged", False),
        ("damaged", "4x4", "damaged", False),
        ("box", "background", "background", True),
    ]):
        hh = f"14{s_idx:02d}00"
        for k in range(3):
            st = f"{prefix}_20261216_{hh}_{k:03d}"
            _write_img(str(v2_r / f"{st}.jpg"), 160, 90, seed=seed)
            seed += 1
            if not is_bg:
                _write_txt(str(v2_l / f"{st}.txt"), ["0 0.5 0.5 0.25 0.25"])
        sessions[f"S{s_idx + 1:02d}"] = {
            "box_size": bsize,
            "physical_box_group": f"grp_{s_idx}",
            "exclude_from_test": False,
        }

    # Add 1 unlabeled image with a box (must stay excluded, never empty .txt)
    unlab_box = "box_20261216_150000_000"
    _write_img(str(v2_r / f"{unlab_box}.jpg"), 160, 90, seed=999)
    bg_stems = [f"box_20261216_140500_{k:03d}" for k in range(3)]

    dec = tmp_path / "dec.json"
    dec.write_text(json.dumps({
        "confirmed_background": bg_stems,
        "unlabeled_with_box": [unlab_box],
        "quarantined_labels": [],
        "session_metadata": sessions,
    }), encoding="utf-8")

    manifest_csv = tmp_path / "manifest.csv"
    yv2.apply_review(str(v2_r), str(v2_l), str(dec), str(manifest_csv))
    assert not (v2_l / f"{unlab_box}.txt").exists()
    assert all((v2_l / f"{st}.txt").read_text(encoding="utf-8") == "" for st in bg_stems)

    out_yolo = tmp_path / "v2_yolo"
    pc_path = tmp_path / "patchcore.json"
    zip_out = tmp_path / "v2.zip"
    res = yv2.build_v2_dataset(
        str(v1_r), str(v1_l), str(v2_r), str(v2_l),
        str(manifest_csv), str(out_yolo), str(pc_path), str(zip_out), seed=42,
    )
    assert res["total"] == 22
    assert res["test_count"] > 0

    with open(out_yolo / "split_manifest.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert all(r["split"] == "train" for r in rows if r["dataset"] == "v1")
    pc = json.loads(pc_path.read_text(encoding="utf-8"))
    assert pc["counts"]["normal"] == 9 and pc["counts"]["damaged"] == 6 and pc["counts"]["background"] == 3
    with zipfile.ZipFile(zip_out) as z:
        assert "locked_test_manifest.json" in z.namelist()
        assert "data.yaml" in z.namelist()
