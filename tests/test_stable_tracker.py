"""Offline tests for moving-parcel StableBoxTracker object-identity gating."""

import pytest

from tools.unified_hmi.stable_tracker import StableBoxConfig, StableBoxTracker, box_iou, normalized_center_displacement
from vision.detector import Detection


def test_stationary_box_locks_with_rising_edge_trigger():
    tracker = StableBoxTracker(StableBoxConfig(min_frames=3, min_elapsed_s=0.15, min_iou=0.35, max_center_disp_norm=0.25))
    det = [Detection("box", 0.9, 320.0, 240.0, 120.0, 100.0)]

    s1 = tracker.update(det, now_s=1.00)
    assert s1["active"] and s1["track_id"] == 1 and s1["consecutive_frames"] == 1
    assert s1["locked"] is False and s1["trigger_ready"] is False

    s2 = tracker.update(det, now_s=1.08)
    assert s2["track_id"] == 1 and s2["consecutive_frames"] == 2 and s2["locked"] is False

    s3 = tracker.update(det, now_s=1.18)
    assert s3["track_id"] == 1 and s3["consecutive_frames"] == 3
    assert s3["locked"] is True and s3["trigger_ready"] is True

    # Rising-edge trigger fires only once per track_id
    s4 = tracker.update(det, now_s=1.28)
    assert s4["track_id"] == 1 and s4["locked"] is True and s4["trigger_ready"] is False


def test_moving_conveyor_box_locks_where_static_iou_08_fails():
    # Box shifts 28 px per frame horizontally (width=100, height=100 -> diag=141.4)
    # Pairwise IoU is 72/128 = 0.5625 (< 0.80), normalized center disp = 28/141.4 = 0.198 (<= 0.25)
    static_tracker = StableBoxTracker(StableBoxConfig(min_frames=3, min_elapsed_s=0.10, min_iou=0.80, match_mode="iou_only"))
    moving_tracker = StableBoxTracker(StableBoxConfig(min_frames=3, min_elapsed_s=0.10, min_iou=0.35, max_center_disp_norm=0.25, match_mode="iou_or_disp"))

    seq = [Detection("box", 0.88, 120.0 + i * 28.0, 240.0, 100.0, 100.0) for i in range(5)]
    assert box_iou((seq[0].cx, seq[0].cy, seq[0].w, seq[0].h), (seq[1].cx, seq[1].cy, seq[1].w, seq[1].h)) < 0.60
    assert normalized_center_displacement((seq[0].cx, seq[0].cy, seq[0].w, seq[0].h), (seq[1].cx, seq[1].cy, seq[1].w, seq[1].h)) < 0.25

    static_locked = False
    moving_locked = False
    moving_ids = set()
    for i, d in enumerate(seq):
        t = 10.0 + i * 0.06
        ss = static_tracker.update([d], now_s=t)
        sm = moving_tracker.update([d], now_s=t)
        static_locked = static_locked or ss["locked"]
        moving_locked = moving_locked or sm["locked"]
        moving_ids.add(sm["track_id"])

    assert static_locked is False
    assert moving_locked is True
    assert len(moving_ids) == 1  # consistent parcel identity across moving frames


def test_elapsed_time_gate_large_jump_and_dropout_reset():
    tracker = StableBoxTracker(StableBoxConfig(min_frames=3, min_elapsed_s=0.20, max_missed_frames=1))
    d1 = [Detection("box", 0.9, 150.0, 200.0, 100.0, 100.0)]

    # 3 frames too fast (elapsed=0.08 < 0.20) must not lock yet
    tracker.update(d1, now_s=0.00)
    tracker.update(d1, now_s=0.04)
    fast = tracker.update(d1, now_s=0.08)
    assert fast["consecutive_frames"] == 3 and fast["locked"] is False

    slow = tracker.update(d1, now_s=0.25)
    assert slow["locked"] is True and slow["trigger_ready"] is True

    # Large jump starts a new track_id
    d_jump = [Detection("box", 0.9, 520.0, 200.0, 100.0, 100.0)]
    jumped = tracker.update(d_jump, now_s=0.32)
    assert jumped["track_id"] == 2 and jumped["consecutive_frames"] == 1 and jumped["locked"] is False

    # 1 missed frame keeps track alive, 2nd missed frame drops it
    m1 = tracker.update([], now_s=0.38)
    assert m1["active"] is True and m1["missed_frames"] == 1 and m1["locked"] is False
    m2 = tracker.update([], now_s=0.44)
    assert m2["active"] is False and m2["track_id"] is None

    with pytest.raises(ValueError, match="match_mode"):
        tracker.configure(match_mode="invalid")
