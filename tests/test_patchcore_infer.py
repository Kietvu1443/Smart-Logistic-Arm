"""Unit tests for standalone PatchCore inference, parity verification, and offline demo."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn

from inspection.patchcore_infer import (
    StandalonePatchCoreInferencer,
    render_heatmap_overlay,
    verify_parity,
)
from tools.patchcore_demo import (
    compute_roc_auc,
    run_e2e_inspection,
    save_demo_panels,
    summarize_e2e_metrics,
)


class _DummyPatchCoreModule(nn.Module):
    def forward(self, x: torch.Tensor):
        # Score equals mean red channel; map equals channel 0 resized
        score = x[:, 0, :, :].mean(dim=(1, 2))
        amap = x[:, 0:1, :, :]
        return score, amap


def _build_synthetic_bundle(tmp_path: Path):
    model_path = tmp_path / "patchcore_shared_v1.pt"
    meta_path = tmp_path / "patchcore_shared_v1_meta.json"
    traced = torch.jit.trace(_DummyPatchCoreModule().eval(), torch.zeros(1, 3, 256, 256))
    traced.save(str(model_path))

    meta = {
        "model_version": "patchcore_shared_v1",
        "status": "experimental",
        "provisional_thresholds": True,
        "input_size": 256,
        "thresholds": {
            "max_f1": {"threshold": 0.5},
            "fpr_cap_5pct": {"threshold": 0.6},
            "youden_j": {"threshold": 0.5},
        },
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return model_path, meta_path


def test_standalone_inferencer_no_anomalib_and_parity(tmp_path: Path):
    model_path, meta_path = _build_synthetic_bundle(tmp_path)
    inf = StandalonePatchCoreInferencer(model_path, meta_path, device="cpu")
    assert "anomalib" not in sys.modules

    low_crop = np.full((256, 256, 3), 50, dtype=np.uint8)   # R=50/255 ~ 0.196 < 0.5
    high_crop = np.full((256, 256, 3), 200, dtype=np.uint8)  # R=200/255 ~ 0.784 >= 0.5
    r_low = inf.predict_crop(low_crop)
    r_high = inf.predict_crop(high_crop)
    assert not r_low.is_anomaly
    assert r_high.is_anomaly
    assert r_high.anomaly_map.shape == (256, 256)

    overlay = render_heatmap_overlay(high_crop, r_high.anomaly_map)
    assert overlay.shape == (256, 256, 3)

    # Parity bundle matching exact inferencer outputs
    npz_path = tmp_path / "parity_reference.npz"
    json_path = tmp_path / "parity_reference.json"
    imgs_rgb = np.stack([
        cv2.cvtColor(low_crop, cv2.COLOR_BGR2RGB),
        cv2.cvtColor(high_crop, cv2.COLOR_BGR2RGB),
    ])
    np.savez_compressed(
        npz_path,
        images_rgb_u8=imgs_rgb,
        pred_scores=np.array([r_low.score, r_high.score], dtype=np.float32),
        anomaly_maps=np.stack([r_low.anomaly_map, r_high.anomaly_map]).astype(np.float32),
    )
    json_path.write_text(
        json.dumps({"stems": ["s_low", "s_high"], "threshold": 0.5, "pred_labels": [False, True]}),
        encoding="utf-8",
    )
    rep_ok = verify_parity(inf, npz_path, json_path)
    assert rep_ok["passed"] is True

    # Perturb score -> parity must fail
    np.savez_compressed(
        npz_path,
        images_rgb_u8=imgs_rgb,
        pred_scores=np.array([r_low.score + 0.05, r_high.score], dtype=np.float32),
        anomaly_maps=np.stack([r_low.anomaly_map, r_high.anomaly_map]).astype(np.float32),
    )
    rep_bad = verify_parity(inf, npz_path, json_path)
    assert rep_bad["passed"] is False


def test_e2e_demo_includes_crop_failures_and_ambiguous_detections(tmp_path: Path):
    model_path, meta_path = _build_synthetic_bundle(tmp_path)
    inf = StandalonePatchCoreInferencer(model_path, meta_path, device="cpu")

    # Create 4 raw images: normal ok, damaged ok, damaged missed, normal ambiguous
    specs = [
        ("n_ok", "normal", (40, 40, 40)),
        ("d_ok", "damaged", (40, 40, 220)),      # BGR -> R=220 -> anomaly
        ("d_missed", "damaged", (30, 30, 30)),   # B=30 -> missed
        ("n_ambig", "normal", (31, 40, 40)),     # B=31 -> ambiguous (2 boxes)
    ]
    items = []
    for stem, cond, bgr in specs:
        p = tmp_path / f"{stem}.png"
        img = np.full((240, 320, 3), bgr, dtype=np.uint8)
        cv2.imwrite(str(p), img)
        items.append({"stem": stem, "raw_path": str(p), "condition": cond})

    def fake_det(img: np.ndarray):
        b = int(img[0, 0, 0])
        if b == 30:
            return []
        if b == 31:
            return [(20.0, 20.0, 200.0, 200.0, 0.92), (10.0, 10.0, 50.0, 50.0, 0.40)]
        return [(20.0, 20.0, 200.0, 200.0, 0.95)]

    run = run_e2e_inspection(items, fake_det, inf, repo_root=tmp_path)
    assert run["crop_failures"] == 1
    assert run["ambiguous_detections"] == 1

    summary = summarize_e2e_metrics(run["rows"])
    assert summary["total_images"] == 4
    # E2E includes missed damaged image as FN -> TP=1, FN=1, TN=2, FP=0 -> recall=0.5
    assert summary["e2e_including_failures"]["tp"] == 1
    assert summary["e2e_including_failures"]["fn"] == 1
    assert summary["e2e_including_failures"]["recall"] == 0.5
    # Crop-level only has 3 detected images (1 damaged TP, 2 normal TN)
    assert summary["crop_level_detected_only"]["n"] == 3
    assert summary["crop_level_detected_only"]["auroc"] == 1.0

    saved = save_demo_panels(run["rows"], tmp_path / "demo_out", repo_root=tmp_path)
    assert len(saved) == 4
    assert (tmp_path / "demo_out" / "demo_results.json").exists()
    assert (tmp_path / "demo_out" / "demo_results.csv").exists()
    assert compute_roc_auc(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
