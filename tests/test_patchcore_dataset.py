"""Unit tests for tools/patchcore_dataset.py (hardware-free)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

from tools.patchcore_dataset import (
    audit_manifest,
    build_datasets,
    crop_eligible_images,
    extract_square_crop,
)


def _write_img(path: Path, w: int = 320, h: int = 240, color: tuple[int, int, int] = (80, 120, 160)) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = np.full((h, w, 3), color, dtype=np.uint8)
    cv2.rectangle(img, (40, 30), (200, 180), (20, 200, 20), -1)
    cv2.imwrite(str(path), img)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_extract_square_crop_margin_clamping_and_letterbox():
    img = np.full((100, 200, 3), 255, dtype=np.uint8)
    crop = extract_square_crop(img, [0, 10, 100, 50], margin_ratio=0.08, out_size=256)
    assert crop.shape == (256, 256, 3)
    assert crop.dtype == np.uint8
    # Top/bottom border should be black letterbox padding because bbox is wider than tall
    assert np.all(crop[0, 128] == 0)
    assert np.all(crop[128, 128] == 255)


def test_audit_crop_build_end_to_end_with_missed_and_ambiguous(tmp_path: Path):
    repo = tmp_path
    raw_dir = repo / "dataset" / "v2_sources" / "raw" / "box"
    labels_dir = repo / "dataset" / "v2_sources" / "labeled" / "box"
    labels_dir.mkdir(parents=True, exist_ok=True)

    def mk_item(stem: str, sess: str, size: str, res: str = "1280x720", color=(90, 90, 90)):
        rel = f"dataset/v2_sources/raw/box/{stem}.jpg"
        w, h = (640, 640) if res == "640x640" else (320, 240)
        sha = _write_img(repo / rel, w=w, h=h, color=color)
        return {
            "stem": stem,
            "raw_path": rel,
            "box_size": size,
            "session_id": sess,
            "physical_box_group": f"g_{sess}",
            "resolution": res,
            "sha256": sha,
        }

    # Include S01 (excluded), background (excluded), and all strict sessions S02..S11
    normal = [
        mk_item("box_20261216_143622_001", "S01", "6x3", "640x640", (10, 10, 10)),
        mk_item("box_20261216_144220_001", "S02", "6x3", color=(20, 20, 20)),
        mk_item("box_20261216_144453_001", "S03", "6x3", color=(30, 30, 30)),  # test missed
        mk_item("box_20261216_144453_002", "S03", "6x3", color=(31, 31, 31)),  # test ambiguous
        mk_item("box_20261216_144755_001", "S04", "6x3", color=(40, 40, 40)),
        mk_item("box_20261216_145421_001", "S05", "3x2", color=(50, 50, 50)),
        mk_item("box_20261216_145720_001", "S06", "3x2", color=(60, 60, 60)),
        mk_item("box_20261216_150042_001", "S07", "3x2", color=(70, 70, 70)),
        mk_item("box_20261216_150257_001", "S08", "4x4", color=(80, 80, 80)),
        mk_item("box_20261216_150257_002", "S08", "4x4", color=(81, 81, 81)),
    ]
    damaged = [
        mk_item("damaged_20261216_151524_001", "S09", "4x4", color=(90, 90, 90)),
        mk_item("damaged_20261216_152614_001", "S10", "4x4", color=(100, 100, 100)),
        mk_item("damaged_20261216_153022_001", "S11", "4x4", color=(110, 110, 110)),
    ]
    background = [mk_item("box_20261216_150845_001", "S08", "background", color=(120, 120, 120))]

    manifest_path = repo / "patchcore_manifest.json"
    manifest_path.write_text(
        json.dumps({"groups": {"normal": normal, "damaged": damaged, "background": background}}),
        encoding="utf-8",
    )
    out_dir = repo / "out"
    zip_path = repo / "dist" / "patchcore_dataset.zip"

    audit = audit_manifest(manifest_path, out_dir, repo_root=repo)
    assert audit["eligible_count"] == 12  # 14 total - 1 S01 - 1 background
    assert audit["excluded_count"] == 2
    assert not audit["missing_files"]
    assert not audit["hash_mismatches"]

    # Fake detector: pixel[0,0,0] == 30 -> missed; == 31 -> ambiguous (2 boxes); else 1 box
    def fake_detector(img: np.ndarray):
        val = int(img[0, 0, 0])
        if val == 30:
            return []
        if val == 31:
            return [(30.0, 25.0, 180.0, 170.0, 0.91), (10.0, 10.0, 50.0, 50.0, 0.45)]
        return [(35.0, 25.0, 205.0, 185.0, 0.95)]

    crop_rep = crop_eligible_images(
        manifest_path=manifest_path,
        labels_dir=labels_dir,
        out_dir=out_dir,
        weights_path=repo / "best_v2.pt",
        repo_root=repo,
        detector=fake_detector,
    )
    assert crop_rep["missed_count"] == 1
    assert crop_rep["ambiguous_count"] == 1
    assert crop_rep["ok_count"] == 10

    build_res = build_datasets(out_dir=out_dir, zip_path=zip_path)
    assert zip_path.exists()
    assert build_res["shared_counts"]["train/good"] == 5  # S02 + S04 + S05 + 2*S08
    assert build_res["shared_counts"]["val/good"] == 1
    assert build_res["shared_counts"]["val/damaged"] == 1
    # S03 had 1 missed + 1 ambiguous (kept for E2E test), S07=1, S09=1, S11=1
    locked = json.loads((out_dir / "locked_test_manifest.json").read_text(encoding="utf-8"))
    assert locked["total_images"] == 5
    assert locked["missed_crop_count"] == 1
    assert locked["ambiguous_crop_count"] == 1
    assert (out_dir / "datasets" / "size_4x4_leaky_diagnostic" / "LEAKY_WITHIN_SESSION_DIAGNOSTIC.txt").exists()
