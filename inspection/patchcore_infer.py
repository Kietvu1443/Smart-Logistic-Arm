"""Standalone PatchCore inference & parity verification (zero anomalib dependency)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import torch


@dataclass
class PatchCoreResult:
    score: float
    is_anomaly: bool
    threshold: float
    anomaly_map: np.ndarray  # float32 (H, W)
    infer_ms: float


class StandalonePatchCoreInferencer:
    """Runs exported TorchScript (.pt) or ONNX (.onnx) PatchCore without anomalib."""

    def __init__(self, model_path: Path, meta_path: Path, device: str = "auto") -> None:
        self.model_path = Path(model_path)
        self.meta_path = Path(meta_path)
        self.meta: dict[str, Any] = json.loads(self.meta_path.read_text(encoding="utf-8"))
        for key in ("model_version", "input_size", "thresholds"):
            if key not in self.meta:
                raise ValueError(f"Missing required metadata key: {key}")

        self.input_size = int(self.meta["input_size"])
        self.provisional = bool(self.meta.get("provisional_thresholds", True))
        self.status = str(self.meta.get("status", "experimental"))

        if device == "auto":
            device = "cuda:0" if torch.cuda.is_available() else "cpu"
        self.device = device
        self.backend = "onnx" if self.model_path.suffix.lower() == ".onnx" else "torchscript"

        if self.backend == "torchscript":
            self._ts_model = torch.jit.load(str(self.model_path), map_location=self.device).eval()
            self._ort_session = None
        else:
            import onnxruntime as ort

            providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if self.device.startswith("cuda") else ["CPUExecutionProvider"]
            self._ort_session = ort.InferenceSession(str(self.model_path), providers=providers)
            self._ts_model = None

        # Warm-up
        dummy = np.zeros((self.input_size, self.input_size, 3), dtype=np.uint8)
        self.predict_crop(dummy)

    def get_threshold(self, threshold_key: str = "max_f1") -> float:
        thrs = self.meta["thresholds"]
        if threshold_key not in thrs:
            raise KeyError(f"Threshold key '{threshold_key}' not found in metadata")
        return float(thrs[threshold_key]["threshold"])

    def _preprocess(self, crop_bgr: np.ndarray) -> np.ndarray:
        if crop_bgr.shape[0] != self.input_size or crop_bgr.shape[1] != self.input_size:
            crop_bgr = cv2.resize(crop_bgr, (self.input_size, self.input_size), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        return np.transpose(rgb, (2, 0, 1))[None, ...]  # (1, 3, H, W)

    def predict_crop(self, crop_bgr: np.ndarray, threshold_key: str = "max_f1") -> PatchCoreResult:
        thr = self.get_threshold(threshold_key)
        x_np = self._preprocess(crop_bgr)

        t0 = time.perf_counter()
        if self.backend == "torchscript":
            x_t = torch.from_numpy(x_np).to(self.device)
            with torch.no_grad():
                if self.device.startswith("cuda"):
                    torch.cuda.synchronize()
                score_t, map_t = self._ts_model(x_t)
                if self.device.startswith("cuda"):
                    torch.cuda.synchronize()
            score = float(score_t.reshape(-1)[0].item())
            amap = map_t.squeeze().detach().cpu().numpy().astype(np.float32)
        else:
            inp_name = self._ort_session.get_inputs()[0].name
            out_score, out_map = self._ort_session.run(None, {inp_name: x_np})
            score = float(np.asarray(out_score).reshape(-1)[0])
            amap = np.asarray(out_map).squeeze().astype(np.float32)
        infer_ms = (time.perf_counter() - t0) * 1000.0

        return PatchCoreResult(
            score=score,
            is_anomaly=bool(score >= thr),
            threshold=thr,
            anomaly_map=amap,
            infer_ms=infer_ms,
        )

    def benchmark_latency_and_vram(
        self,
        sample_crop_bgr: np.ndarray,
        warmup: int = 10,
        runs: int = 50,
    ) -> dict[str, float | None]:
        for _ in range(warmup):
            self.predict_crop(sample_crop_bgr)
        if self.device.startswith("cuda") and torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        times = [self.predict_crop(sample_crop_bgr).infer_ms for _ in range(runs)]
        arr = np.asarray(times, dtype=np.float64)
        peak_vram_mb = None
        if self.device.startswith("cuda") and torch.cuda.is_available():
            peak_vram_mb = round(float(torch.cuda.max_memory_allocated()) / (1024.0 * 1024.0), 2)
        return {
            "device": self.device,
            "mean_ms": round(float(arr.mean()), 3),
            "median_ms": round(float(np.median(arr)), 3),
            "p95_ms": round(float(np.percentile(arr, 95)), 3),
            "peak_vram_mb": peak_vram_mb,
        }


def verify_parity(
    inferencer: StandalonePatchCoreInferencer,
    parity_npz_path: Path,
    parity_json_path: Path,
    score_atol: float = 1e-4,
    map_atol: float = 1e-3,
) -> dict[str, Any]:
    """Verify local inference matches Colab Anomalib reference scores, labels, and anomaly maps."""
    npz = np.load(parity_npz_path)
    ref_json = json.loads(Path(parity_json_path).read_text(encoding="utf-8"))
    imgs_rgb = npz["images_rgb_u8"]
    ref_scores = npz["pred_scores"].astype(np.float32)
    ref_maps = npz["anomaly_maps"].astype(np.float32)
    ref_labels = list(ref_json["pred_labels"])
    stems = list(ref_json["stems"])

    max_score_diff = 0.0
    max_map_diff = 0.0
    label_mismatches: list[str] = []
    per_item: list[dict[str, Any]] = []

    for i, stem in enumerate(stems):
        bgr = cv2.cvtColor(imgs_rgb[i], cv2.COLOR_RGB2BGR)
        res = inferencer.predict_crop(bgr)
        s_diff = abs(res.score - float(ref_scores[i]))
        m_diff = float(np.max(np.abs(res.anomaly_map - ref_maps[i])))
        max_score_diff = max(max_score_diff, s_diff)
        max_map_diff = max(max_map_diff, m_diff)
        if bool(res.is_anomaly) != bool(ref_labels[i]):
            label_mismatches.append(stem)
        per_item.append({
            "stem": stem,
            "ref_score": float(ref_scores[i]),
            "local_score": res.score,
            "score_diff": s_diff,
            "map_max_diff": m_diff,
            "ref_label": bool(ref_labels[i]),
            "local_label": bool(res.is_anomaly),
        })

    passed = (max_score_diff <= score_atol) and (max_map_diff <= map_atol) and (len(label_mismatches) == 0)
    return {
        "passed": passed,
        "score_atol": score_atol,
        "map_atol": map_atol,
        "max_score_diff": max_score_diff,
        "max_map_diff": max_map_diff,
        "label_mismatches": label_mismatches,
        "items": per_item,
    }


def render_heatmap_overlay(crop_bgr: np.ndarray, anomaly_map: np.ndarray, alpha: float = 0.45) -> np.ndarray:
    """Render normalized anomaly heatmap overlay onto a 256x256 BGR crop."""
    h, w = crop_bgr.shape[:2]
    amap = anomaly_map.astype(np.float32)
    if amap.shape != (h, w):
        amap = cv2.resize(amap, (w, h), interpolation=cv2.INTER_LINEAR)
    lo, hi = float(amap.min()), float(amap.max())
    norm = ((amap - lo) / (hi - lo) * 255.0) if hi > lo else np.zeros_like(amap)
    heat = cv2.applyColorMap(norm.clip(0, 255).astype(np.uint8), cv2.COLORMAP_JET)
    return cv2.addWeighted(crop_bgr, 1.0 - alpha, heat, alpha, 0.0)
