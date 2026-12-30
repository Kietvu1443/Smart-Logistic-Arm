"""Moving-parcel object-identity tracker for Cam 1 inspection gating.

Tracks consistent parcel identity across moving conveyor frames using
configurable IoU, normalized center displacement, box-size ratio, frame count,
and elapsed time rather than requiring a stationary bounding box.
"""

from dataclasses import dataclass
import math
import time


VALID_MATCH_MODES = ("iou_or_disp", "iou_and_disp", "iou_only")


def _get_box(det):
    """Extract (cx, cy, w, h, conf, cls) from a Detection object or dict."""
    if isinstance(det, dict):
        return (
            float(det["cx"]),
            float(det["cy"]),
            float(det["w"]),
            float(det["h"]),
            float(det.get("conf", 0.0)),
            str(det.get("cls", "")),
        )
    return (
        float(det.cx),
        float(det.cy),
        float(det.w),
        float(det.h),
        float(getattr(det, "conf", 0.0)),
        str(getattr(det, "cls", "")),
    )


def box_iou(box_a, box_b):
    """Compute IoU for two (cx, cy, w, h) boxes."""
    ax, ay, aw, ah = box_a[:4]
    bx, by, bw, bh = box_b[:4]
    ax1, ay1, ax2, ay2 = ax - aw / 2.0, ay - ah / 2.0, ax + aw / 2.0, ay + ah / 2.0
    bx1, by1, bx2, by2 = bx - bw / 2.0, by - bh / 2.0, bx + bw / 2.0, by + bh / 2.0
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0.0, aw) * max(0.0, ah)
    area_b = max(0.0, bw) * max(0.0, bh)
    union = area_a + area_b - inter
    if union <= 0.0:
        return 0.0
    return inter / union


def normalized_center_displacement(prev_box, curr_box):
    """Center displacement normalized by previous box diagonal."""
    px, py, pw, ph = prev_box[:4]
    cx, cy = curr_box[0], curr_box[1]
    diag = max(math.hypot(pw, ph), 1.0)
    return math.hypot(cx - px, cy - py) / diag


def size_ratio_ok(prev_box, curr_box, max_size_ratio):
    """Return True if width and height ratios stay within max_size_ratio."""
    pw, ph = max(prev_box[2], 1.0), max(prev_box[3], 1.0)
    cw, ch = max(curr_box[2], 1.0), max(curr_box[3], 1.0)
    rw = max(cw / pw, pw / cw)
    rh = max(ch / ph, ph / ch)
    return rw <= max_size_ratio and rh <= max_size_ratio


@dataclass
class StableBoxConfig:
    min_frames: int = 3
    min_elapsed_s: float = 0.15
    min_iou: float = 0.35
    max_center_disp_norm: float = 0.25
    max_size_ratio: float = 1.6
    max_missed_frames: int = 2
    match_mode: str = "iou_or_disp"

    def normalized(self):
        mode = self.match_mode if self.match_mode in VALID_MATCH_MODES else "iou_or_disp"
        return StableBoxConfig(
            min_frames=max(1, min(int(self.min_frames), 30)),
            min_elapsed_s=max(0.0, min(float(self.min_elapsed_s), 10.0)),
            min_iou=max(0.0, min(float(self.min_iou), 1.0)),
            max_center_disp_norm=max(0.0, min(float(self.max_center_disp_norm), 2.0)),
            max_size_ratio=max(1.05, min(float(self.max_size_ratio), 5.0)),
            max_missed_frames=max(0, min(int(self.max_missed_frames), 30)),
            match_mode=mode,
        )

    def to_dict(self):
        return {
            "min_frames": int(self.min_frames),
            "min_elapsed_s": round(float(self.min_elapsed_s), 3),
            "min_iou": round(float(self.min_iou), 3),
            "max_center_disp_norm": round(float(self.max_center_disp_norm), 3),
            "max_size_ratio": round(float(self.max_size_ratio), 3),
            "max_missed_frames": int(self.max_missed_frames),
            "match_mode": self.match_mode,
        }


class StableBoxTracker:
    """Single-primary-parcel identity tracker for Cam 1 conveyor inspection."""

    def __init__(self, config=None):
        self.config = (config or StableBoxConfig()).normalized()
        self._next_track_id = 1
        self._active = None
        self._triggered_track_id = None
        self._last_snapshot = self._empty_snapshot()

    def _empty_snapshot(self):
        return {
            "active": False,
            "track_id": None,
            "cls": None,
            "conf": 0.0,
            "box": None,
            "consecutive_frames": 0,
            "missed_frames": 0,
            "elapsed_s": 0.0,
            "last_iou": 0.0,
            "last_center_disp_norm": 0.0,
            "velocity_px_per_s": [0.0, 0.0],
            "locked": False,
            "trigger_ready": False,
            "config": self.config.to_dict(),
        }

    def reset(self):
        self._active = None
        self._triggered_track_id = None
        self._last_snapshot = self._empty_snapshot()

    def config_dict(self):
        return self.config.to_dict()

    def configure(self, **kwargs):
        merged = self.config.to_dict()
        for key in merged:
            if key in kwargs and kwargs[key] is not None:
                merged[key] = kwargs[key]
        if "match_mode" in kwargs and kwargs["match_mode"] is not None:
            if kwargs["match_mode"] not in VALID_MATCH_MODES:
                raise ValueError(f"Invalid match_mode '{kwargs['match_mode']}'. Expected one of {VALID_MATCH_MODES}.")
        self.config = StableBoxConfig(**merged).normalized()
        self._last_snapshot["config"] = self.config.to_dict()
        return self.config_dict()

    def _matches(self, prev_box, curr_box):
        if not size_ratio_ok(prev_box, curr_box, self.config.max_size_ratio):
            return False, 0.0, 999.0
        iou = box_iou(prev_box, curr_box)
        disp = normalized_center_displacement(prev_box, curr_box)
        iou_ok = iou >= self.config.min_iou
        disp_ok = disp <= self.config.max_center_disp_norm
        if self.config.match_mode == "iou_only":
            return iou_ok, iou, disp
        if self.config.match_mode == "iou_and_disp":
            return (iou_ok and disp_ok), iou, disp
        return (iou_ok or disp_ok), iou, disp

    def _start_track(self, box, now_s):
        tid = self._next_track_id
        self._next_track_id += 1
        self._active = {
            "track_id": tid,
            "box": box,
            "first_seen_s": now_s,
            "last_seen_s": now_s,
            "consecutive_frames": 1,
            "missed_frames": 0,
            "last_iou": 1.0,
            "last_center_disp_norm": 0.0,
            "velocity_px_per_s": [0.0, 0.0],
        }
        return self._build_snapshot(now_s)

    def _build_snapshot(self, now_s):
        if self._active is None:
            self._last_snapshot = self._empty_snapshot()
            return dict(self._last_snapshot)
        t = self._active
        elapsed = max(0.0, float(now_s - t["first_seen_s"]))
        locked = (
            t["missed_frames"] == 0
            and t["consecutive_frames"] >= self.config.min_frames
            and elapsed >= self.config.min_elapsed_s
        )
        trigger_ready = False
        if locked and self._triggered_track_id != t["track_id"]:
            self._triggered_track_id = t["track_id"]
            trigger_ready = True
        cx, cy, w, h, conf, cls = t["box"]
        self._last_snapshot = {
            "active": True,
            "track_id": t["track_id"],
            "cls": cls,
            "conf": round(conf, 3),
            "box": {"cx": round(cx, 1), "cy": round(cy, 1), "w": round(w, 1), "h": round(h, 1)},
            "consecutive_frames": int(t["consecutive_frames"]),
            "missed_frames": int(t["missed_frames"]),
            "elapsed_s": round(elapsed, 4),
            "last_iou": round(float(t["last_iou"]), 4),
            "last_center_disp_norm": round(float(t["last_center_disp_norm"]), 4),
            "velocity_px_per_s": [round(float(t["velocity_px_per_s"][0]), 1), round(float(t["velocity_px_per_s"][1]), 1)],
            "locked": bool(locked),
            "trigger_ready": bool(trigger_ready),
            "config": self.config.to_dict(),
        }
        return dict(self._last_snapshot)

    def update(self, detections, now_s=None):
        now = time.monotonic() if now_s is None else float(now_s)
        boxes = [_get_box(d) for d in (detections or ())]

        if not boxes:
            if self._active is not None:
                self._active["missed_frames"] += 1
                if self._active["missed_frames"] > self.config.max_missed_frames:
                    self._active = None
                    self._triggered_track_id = None
            return self._build_snapshot(now)

        if self._active is None:
            best = max(boxes, key=lambda b: b[4])
            return self._start_track(best, now)

        prev_box = self._active["box"]
        best_match = None
        for box in boxes:
            ok, iou, disp = self._matches(prev_box, box)
            if ok:
                score = (iou, -disp, box[4])
                if best_match is None or score > best_match[0]:
                    best_match = (score, box, iou, disp)

        if best_match is None:
            best = max(boxes, key=lambda b: b[4])
            return self._start_track(best, now)

        _, matched_box, iou, disp = best_match
        dt = max(now - self._active["last_seen_s"], 1e-6)
        vx = (matched_box[0] - prev_box[0]) / dt
        vy = (matched_box[1] - prev_box[1]) / dt
        self._active["box"] = matched_box
        self._active["last_seen_s"] = now
        self._active["consecutive_frames"] += 1
        self._active["missed_frames"] = 0
        self._active["last_iou"] = iou
        self._active["last_center_disp_norm"] = disp
        self._active["velocity_px_per_s"] = [vx, vy]
        return self._build_snapshot(now)

    def snapshot(self):
        return dict(self._last_snapshot)
