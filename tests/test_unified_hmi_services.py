"""Tests for ScaleService, VisionService, and OperationsService."""

from pathlib import Path
from queue import Queue
import threading
import time
import numpy as np
import pytest

from comms.mentor_session import ProtocolError
from inspection.patchcore_infer import PatchCoreResult
from tools.patchcore_dataset import extract_square_crop
from tools.scale_core import Msg
from tools.unified_hmi.arbiter import HardwareArbiter, OwnerMode, Provenance
from tools.unified_hmi.operations_service import FIRMWARE_CAPABILITIES, OperationsService
from tools.unified_hmi.scale_service import ScaleService
from tools.unified_hmi.vision_service import VisionService
from vision.detector import Detection


class _FakeSerialLink:
    def __init__(self):
        self.q = Queue()
        self.opened = None
        self.sent = []
        self.closed = False

    def open(self, port, baud=115200):
        self.opened = (port, baud)

    def send(self, cmd):
        self.sent.append(cmd)

    def close(self):
        self.closed = True


def test_scale_service_sim_guards_and_serial_port_lock():
    arb = HardwareArbiter()
    scale = ScaleService(arb)
    assert scale.status()["provenance"] == Provenance.DISCONNECTED

    # Simulated mode: tare, cal readiness guard, calibrate, stats, CSV
    st = scale.connect("simulated")
    assert st["provenance"] == Provenance.SIMULATED
    assert st["connected"] is True

    # Too small delta (<2000 counts) blocked by scale_core.cal_readiness
    with pytest.raises(ProtocolError, match="quá nhỏ|nhỏ"):
        scale.calibrate("200")

    scale.sim_set_load(200.0)
    st = scale.calibrate("200")
    assert st["factor_state"] == "validated"
    assert st["window_stats"]["n"] >= 3

    scale.set_recording(True)
    scale.sim_set_load(350.0)
    csv_text = scale.export_csv_bytes().decode("utf-8")
    assert "timestamp,t_s,raw,grams" in csv_text
    assert "350.0" in csv_text

    # COM port collision with arm
    arb.acquire_port("COM12", "arm")
    with pytest.raises(ProtocolError, match="already locked by arm"):
        scale.connect("serial", port="COM12", serial_factory=_FakeSerialLink)

    # Fake serial mode
    fake = _FakeSerialLink()
    st = scale.connect("serial", port="COM13", serial_factory=lambda: fake)
    assert st["provenance"] == Provenance.REAL
    assert fake.opened == ("COM13", 115200)
    fake.q.put((1.0, Msg("tare", value=50000, text="Tared, offset: 50000")))
    for t in (1.1, 1.2, 1.3):
        fake.q.put((t, Msg("raw", raw=60000, grams=25.0, text="raw: 60000 grams: 25.0")))
    st = scale.calibrate("25")
    assert "c 25" in fake.sent
    scale.disconnect()
    assert fake.closed is True
    assert scale.status()["provenance"] == Provenance.DISCONNECTED


def test_vision_service_synthetic_folder_qr_and_lazy_yolo(tmp_path):
    arb = HardwareArbiter()
    vis = VisionService(arb)
    assert vis.status()["provenance"] == Provenance.DISCONNECTED
    assert vis.use_yolo is False

    # Synthetic parcel with QR
    vis.configure(sim_qr_payload="P001|HN")
    st = vis.start("synthetic")
    assert st["provenance"] == Provenance.SIMULATED
    assert st["has_frame"] is True
    assert vis.latest_jpeg()[:2] == b"\xff\xd8"
    assert any(q["legacy"] and q["legacy"]["zone"] == "A" for q in st["qr_results"])

    # Dynamic QR classification
    vis.configure(sim_qr_payload="https://kiloarm.qd.je/p/PKG-0123456789AB")
    st = vis.step_frame()
    assert any(q["dynamic"]["status"] == "VALID" and q["dynamic"]["public_id"] == "PKG-0123456789AB" for q in st["qr_results"])
    vis.stop()

    # Folder mode with stub detector
    class _StubDet:
        label = "StubYOLO"
        infer_ms = 4.2
        def detect_all(self, _frame, _conf=None):
            return [Detection("box", 0.91, 160.0, 120.0, 80.0, 80.0)]

    vis2 = VisionService(arb, detector_factory=lambda _p: _StubDet())
    vis2.configure(use_yolo=True)
    st2 = vis2.start("folder", "dataset/raw/box")
    assert st2["provenance"] == Provenance.SIMULATED
    assert st2["detections"][0]["cls"] == "box"
    vis2.stop()


def test_operations_service_fsm_fuzzy_gating_and_stop():
    arb = HardwareArbiter()
    ops = OperationsService(arb, enable_backend_probe=False)
    assert ops.status()["capabilities"] == FIRMWARE_CAPABILITIES

    # Real mode rejected honestly
    with pytest.raises(ProtocolError, match="Unavailable on current firmware"):
        ops.start_auto(mode="real")
    with pytest.raises(ProtocolError, match="Unavailable on current firmware"):
        ops.conveyor_command(mode="real")

    # Mutual exclusion with MANUAL_TEACHING
    arb.claim_owner(OwnerMode.MANUAL_TEACHING)
    with pytest.raises(ProtocolError, match="MANUAL_TEACHING"):
        ops.start_auto(mode="simulated")
    arb.release_owner(OwnerMode.MANUAL_TEACHING)

    # Step through full cycle IDLE -> DETECT -> SCAN -> WEIGH -> DECIDE -> PICK -> PLACE -> IDLE
    ops.set_sim_parcel(weight_kg=0.9, conf=0.95, cls="box", qr="P001|HN")
    seen_states = []
    for _ in range(8):
        st = ops.single_step()
        seen_states.append(st["fsm_state"])
    assert "DETECT" in seen_states
    assert "DECIDE" in seen_states
    assert "PLACE" in seen_states
    assert st["stats"]["total"] >= 1
    assert st["stats"]["A"] >= 1
    assert st["last_decision"]["zone"] == "A"

    # Global STOP halts Operations + Brain
    arb.emergency_stop("E-STOP test")
    assert ops.status()["estopped"] is True
    assert ops.status()["fsm_state"] == "MANUAL"
    with pytest.raises(ProtocolError, match="E-STOPPED"):
        ops.single_step()


def test_vision_scan_cameras_skips_active_camera_and_sorts(monkeypatch):
    arb = HardwareArbiter()
    vis = VisionService(arb)
    captured = {}

    def fake_probe(max_index=6, skip_indices=()):
        captured["skip_indices"] = tuple(skip_indices)
        return [(1, "640x480")]

    monkeypatch.setattr("tools.unified_hmi.vision_service.probe_cameras", fake_probe)
    vis.running = True
    vis.source_kind = "cam"
    vis.source_value = 0
    vis.resolution = "1280x720"

    cams = vis.scan_cameras()
    assert captured["skip_indices"] == (0,)
    assert cams == [
        {"index": 0, "resolution": "1280x720"},
        {"index": 1, "resolution": "640x480"},
    ]


def test_dual_cam_fixed_roles_encode_once_and_device_conflict(monkeypatch):
    arb = HardwareArbiter()
    yolo_calls = {"count": 0}

    class _MovingStubDet:
        label = "MovingStubYOLO"
        infer_ms = 2.5

        def detect_all(self, _frame, _conf=None):
            yolo_calls["count"] += 1
            x = 120.0 + yolo_calls["count"] * 24.0
            return [Detection("box", 0.92, x, 240.0, 100.0, 100.0)]

    vis = VisionService(arb, detector_factory=lambda _p: _MovingStubDet())

    # Fixed roles reject generic role/pipeline overrides and cross-role options
    with pytest.raises(ProtocolError, match="fixed"):
        vis.configure_slot("cam1", role="qr_scanner")
    with pytest.raises(ProtocolError, match="fixed"):
        vis.configure_slot("cam2", pipeline="yolo")
    with pytest.raises(ProtocolError, match="QR-only"):
        vis.configure_slot("cam2", use_yolo=True)
    with pytest.raises(ProtocolError, match="QR-only"):
        vis.configure_slot("cam2", model_path="models/best.pt")
    with pytest.raises(ProtocolError, match="no QR"):
        vis.configure_slot("cam1", show_qr=True)

    # Cam 1 runs YOLO + StableBoxTracker (no QR); Cam 2 runs QR only (never YOLO)
    vis.configure_slot("cam1", use_yolo=True, tracker={"min_frames": 2, "min_elapsed_s": 0.0, "min_iou": 0.3, "max_center_disp_norm": 0.3})
    vis.configure_slot("cam2", sim_qr_payload="P009|HCM")
    s1 = vis.start_slot("cam1", "synthetic")
    s2 = vis.start_slot("cam2", "synthetic")
    try:
        assert s1["role"] == "parcel_inspection" and s1["show_qr"] is False
        assert s2["role"] == "qr_scanner" and s2["use_yolo"] is False
        assert s1["patchcore"]["badge"] == "EXPERIMENTAL / PROVISIONAL"
        assert s2["patchcore"] is None
        s1_b = vis.step_slot("cam1")
        assert s1_b["tracker"]["active"] is True
        assert s1_b["tracker"]["locked"] is True
        assert s1_b["qr_results"] == []
        assert any(q["legacy"] and q["legacy"]["zone"] == "B" for q in s2["qr_results"])
        assert s1_b["measured"]["jpeg_encodes"] == s1_b["measured"]["preview_frames"]
        assert s2["measured"]["jpeg_encodes"] == s2["measured"]["preview_frames"]
    finally:
        vis.stop_slot()

    # Physical camera mutual exclusion between cam1 and cam2
    fake_slot1 = vis.slots["cam1"]
    fake_slot1.running = True
    fake_slot1.source_kind = "cam"
    fake_slot1.source_value = 0
    fake_slot1.resolution = "1280x720"
    try:
        with pytest.raises(ProtocolError, match="already in use by cam1"):
            vis.start_slot("cam2", "cam", value=0)
        called = {}
        def fake_caps(max_index=6, skip_indices=()):
            called["skip"] = tuple(skip_indices)
            return [{"index": 1, "backend": "dshow", "resolution": "640x480", "default": {"width": 640, "height": 480, "fps": 30, "fourcc": "MJPG"}, "supported_modes": [], "probe_results": []}]
        monkeypatch.setattr("tools.unified_hmi.vision_service.probe_camera_capabilities", fake_caps)
        caps = vis.scan_camera_capabilities()
        assert called["skip"] == (0,)
        assert [c["index"] for c in caps] == [0, 1]
    finally:
        fake_slot1.running = False
        fake_slot1.source_kind = None
        fake_slot1.source_value = None


def test_phase2_async_yolo_patchcore_gating_crop_and_gpu_lock():
    arb = HardwareArbiter()
    active_gpu = {"count": 0, "overlap": False}
    seen_crops = []
    yolo_gate = threading.Event()
    pc_gate = threading.Event()

    class _SlowDet:
        label = "SlowBestV2"
        infer_ms = 3.0

        def detect_all(self, _frame, _conf=None):
            active_gpu["count"] += 1
            if active_gpu["count"] > 1:
                active_gpu["overlap"] = True
            try:
                time.sleep(0.01)
                return [Detection("box", 0.93, 320.0, 240.0, 140.0, 120.0)]
            finally:
                active_gpu["count"] -= 1

    class _StubPC:
        model_version = "patchcore_shared_v1"
        provisional = True
        meta = {
            "model_version": "patchcore_shared_v1",
            "provisional_thresholds": True,
            "thresholds": {
                "max_f1": {"threshold": 60.0},
                "fpr_cap_5pct": {"threshold": 65.0},
                "youden_j": {"threshold": 60.0},
            },
        }

        def get_threshold(self, key="max_f1"):
            return float(self.meta["thresholds"][key]["threshold"])

        def predict_crop(self, crop_bgr, threshold_key="max_f1"):
            active_gpu["count"] += 1
            if active_gpu["count"] > 1:
                active_gpu["overlap"] = True
            try:
                seen_crops.append(crop_bgr.copy())
                thr = self.get_threshold(threshold_key)
                score = 62.5
                return PatchCoreResult(
                    score=score,
                    is_anomaly=score >= thr,
                    threshold=thr,
                    anomaly_map=np.full((256, 256), 0.7, dtype=np.float32),
                    infer_ms=5.2,
                )
            finally:
                active_gpu["count"] -= 1

    def _det_factory(_path):
        yolo_gate.wait(timeout=2.0)
        return _SlowDet()

    def _pc_factory(_model_path, _meta_path):
        pc_gate.wait(timeout=2.0)
        return _StubPC()

    vis = VisionService(arb, detector_factory=_det_factory, patchcore_factory=_pc_factory)
    try:
        # 1. Cam 2 strictly rejects PatchCore
        with pytest.raises(ProtocolError, match="QR-only"):
            vis.configure_slot("cam2", patchcore={"enabled": True})
        with pytest.raises(ProtocolError, match="QR-only"):
            vis.inspect_patchcore("cam2")
        with pytest.raises(ProtocolError, match="QR-only"):
            vis.latest_patchcore_heatmap("cam2")

        # 2. Async YOLO + PatchCore transition through LOADING -> READY without blocking
        st = vis.configure_slot(
            "cam1",
            use_yolo=True,
            tracker={"min_frames": 2, "min_elapsed_s": 0.0, "min_iou": 0.3, "max_center_disp_norm": 0.3},
            patchcore={"enabled": True, "threshold_key": "max_f1", "gate_mode": "stable_once"},
        )
        assert st["yolo_state"] == "LOADING"
        assert st["patchcore"]["state"] == "LOADING"
        assert st["patchcore"]["badge"] == "EXPERIMENTAL / PROVISIONAL"
        assert st["patchcore"]["advisory_only"] is True

        yolo_gate.set()
        pc_gate.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = vis.slot_status("cam1")
            if st["yolo_state"] == "READY" and st["patchcore"]["state"] == "READY":
                break
            time.sleep(0.02)
        assert st["yolo_state"] == "READY"
        assert st["patchcore"]["state"] == "READY"

        # 3. stable_once gating runs PatchCore once when track locks; exact crop policy verified
        s1 = vis.step_slot("cam1")
        assert s1["patchcore"]["inspections_count"] == 0
        s2 = vis.step_slot("cam1")
        assert s2["tracker"]["locked"] is True
        assert s2["patchcore"]["inspections_count"] == 1
        assert s2["patchcore"]["verdict"] == "ANOMALY"  # 62.5 >= 60.0
        assert s2["patchcore"]["has_heatmap"] is True
        assert vis.latest_patchcore_heatmap("cam1")[:2] == b"\xff\xd8"
        expected_crop = extract_square_crop(
            vis.slots["cam1"]._last_raw_frame,
            (320.0 - 70.0, 240.0 - 60.0, 320.0 + 70.0, 240.0 + 60.0),
            margin_ratio=0.08,
            out_size=256,
        )
        assert np.array_equal(seen_crops[0], expected_crop)

        # Third frame stays locked on same track -> stable_once does NOT re-run
        s3 = vis.step_slot("cam1")
        assert s3["patchcore"]["inspections_count"] == 1

        # Threshold switch recomputes verdict immediately (62.5 < 65.0 -> NORMAL)
        s_thr = vis.configure_slot("cam1", patchcore={"threshold_key": "fpr_cap_5pct"})
        assert s_thr["patchcore"]["verdict"] == "NORMAL"
        s_cust = vis.configure_slot("cam1", patchcore={"threshold_key": "custom", "custom_threshold": 61.0})
        assert s_cust["patchcore"]["verdict"] == "ANOMALY"

        # every_locked runs again on next locked frame
        vis.configure_slot("cam1", patchcore={"gate_mode": "every_locked"})
        s4 = vis.step_slot("cam1")
        assert s4["patchcore"]["inspections_count"] == 2

        # manual mode skips auto-run on step_frame, runs only on inspect_patchcore()
        vis.configure_slot("cam1", patchcore={"gate_mode": "manual"})
        s5 = vis.step_slot("cam1")
        assert s5["patchcore"]["inspections_count"] == 2
        s6 = vis.inspect_patchcore("cam1")
        assert s6["patchcore"]["inspections_count"] == 3
        assert active_gpu["overlap"] is False

        # apply_saved_prefs never auto-loads after unload
        vis.close()
        vis.apply_saved_prefs({"cam1": {"use_yolo": True, "model_path": "models/best_v2.pt", "patchcore": {"threshold_key": "youden_j"}}})
        st_off = vis.slot_status("cam1")
        assert st_off["use_yolo"] is False
        assert st_off["yolo_state"] == "UNLOADED"
        assert st_off["patchcore"]["state"] == "UNLOADED"
        assert st_off["patchcore"]["threshold_key"] == "youden_j"
    finally:
        yolo_gate.set()
        pc_gate.set()
        vis.close()


def test_phase2_yolo_and_patchcore_error_and_stale_cancel():
    arb = HardwareArbiter()
    release = threading.Event()

    def _boom_det(_p):
        raise RuntimeError("boom-yolo")

    def _slow_pc(_m, _meta):
        release.wait(timeout=2.0)
        raise RuntimeError("stale-error")

    vis = VisionService(arb, detector_factory=_boom_det, patchcore_factory=_slow_pc)
    try:
        vis.configure_slot("cam1", use_yolo=True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and vis.slot_status("cam1")["yolo_state"] == "LOADING":
            time.sleep(0.02)
        st = vis.slot_status("cam1")
        assert st["yolo_state"] == "ERROR"
        assert st["use_yolo"] is False
        assert "boom-yolo" in st["yolo_error"]

        # Unload while PatchCore is LOADING -> stale error must NOT flip UNLOADED to ERROR
        st_pc = vis.configure_slot("cam1", patchcore={"enabled": True})
        assert st_pc["patchcore"]["state"] == "LOADING"
        vis.configure_slot("cam1", patchcore={"enabled": False})
        release.set()
        time.sleep(0.08)
        st_after = vis.slot_status("cam1")
        assert st_after["patchcore"]["state"] == "UNLOADED"
        assert st_after["patchcore"]["error"] == ""
    finally:
        release.set()
        vis.close()


def test_phase21_stable_box_gate_triggers_patchcore_only_after_n_stable_frames():
    arb = HardwareArbiter()
    det_state = {"cx": 200.0}

    class _Det:
        label = "StubYOLO"

        def detect_all(self, _frame, _conf=None):
            return [Detection("box", 0.94, det_state["cx"], 240.0, 100.0, 100.0)]

    class _PC:
        model_version = "patchcore_shared_v1"
        provisional = True
        meta = {"model_version": "patchcore_shared_v1", "thresholds": {"max_f1": {"threshold": 60.0}}}

        def get_threshold(self, key="max_f1"):
            return 60.0

        def predict_crop(self, _crop_bgr, threshold_key="max_f1"):
            return PatchCoreResult(
                score=63.0,
                is_anomaly=True,
                threshold=60.0,
                anomaly_map=np.full((256, 256), 0.5, dtype=np.float32),
                infer_ms=1.0,
            )

    vis = VisionService(arb, detector_factory=lambda _p: _Det(), patchcore_factory=lambda _m, _meta: _PC())
    try:
        vis.configure_slot(
            "cam1",
            use_yolo=True,
            tracker={"min_frames": 4, "min_elapsed_s": 0.0, "min_iou": 0.35, "max_center_disp_norm": 0.25},
            patchcore={"enabled": True, "gate_mode": "stable_once"},
        )
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st = vis.slot_status("cam1")
            if st["yolo_state"] == "READY" and st["patchcore"]["state"] == "READY":
                break
            time.sleep(0.01)

        # Frames 1..3: NOT locked yet -> PatchCore MUST NOT run
        for expected_f in (1, 2, 3):
            st = vis.step_slot("cam1")
            assert st["tracker"]["consecutive_frames"] == expected_f
            assert st["tracker"]["locked"] is False
            assert st["patchcore"]["inspections_count"] == 0

        # Frame 4: locks -> triggers PatchCore once with track/box_id=1 and frame_seq=4
        st4 = vis.step_slot("cam1")
        assert st4["tracker"]["locked"] is True
        assert st4["tracker"]["track_id"] == 1
        assert st4["patchcore"]["inspections_count"] == 1
        assert st4["patchcore"]["inspected_track_id"] == 1
        assert st4["patchcore"]["box_id"] == 1
        assert st4["patchcore"]["frame_seq"] == 4

        # Frame 5: same track remains locked -> stable_once does NOT re-trigger
        st5 = vis.step_slot("cam1")
        assert st5["patchcore"]["inspections_count"] == 1

        # New parcel far away (track_id=2): requires 4 stable frames again
        det_state["cx"] = 520.0
        for expected_f in (1, 2, 3):
            st_n = vis.step_slot("cam1")
            assert st_n["tracker"]["track_id"] == 2
            assert st_n["tracker"]["consecutive_frames"] == expected_f
            assert st_n["patchcore"]["inspections_count"] == 1
        st_n4 = vis.step_slot("cam1")
        assert st_n4["tracker"]["track_id"] == 2 and st_n4["tracker"]["locked"] is True
        assert st_n4["patchcore"]["inspections_count"] == 2
        assert st_n4["patchcore"]["inspected_track_id"] == 2
        assert st_n4["patchcore"]["box_id"] == 2
    finally:
        vis.close()


def test_phase21_stale_result_ttl_session_seq_and_track_id_rejection():
    from tools.unified_hmi.vision_service import CapturedFrame, InferenceResult

    arb = HardwareArbiter()
    pc_started = threading.Event()
    pc_release = threading.Event()

    class _Det:
        label = "StubYOLO"

        def detect_all(self, _frame, _conf=None):
            return [Detection("box", 0.9, 200.0, 240.0, 100.0, 100.0)]

    class _BlockingPC:
        model_version = "patchcore_shared_v1"
        provisional = True
        meta = {"model_version": "patchcore_shared_v1", "thresholds": {"max_f1": {"threshold": 60.0}}}

        def get_threshold(self, key="max_f1"):
            return 60.0

        def predict_crop(self, _crop_bgr, threshold_key="max_f1"):
            pc_started.set()
            pc_release.wait(timeout=2.0)
            return PatchCoreResult(
                score=75.0,
                is_anomaly=True,
                threshold=60.0,
                anomaly_map=np.full((256, 256), 0.9, dtype=np.float32),
                infer_ms=10.0,
            )

    vis = VisionService(arb, detector_factory=lambda _p: _Det(), patchcore_factory=lambda _m, _meta: _BlockingPC())
    slot = vis.slots["cam1"]
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    try:
        vis.configure_slot("cam1", use_yolo=True, result_ttl_ms=50.0, max_result_seq_lag=2, patchcore={"enabled": True, "gate_mode": "manual"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st = vis.slot_status("cam1")
            if st["yolo_state"] == "READY" and st["patchcore"]["state"] == "READY":
                break
            time.sleep(0.01)

        with slot._lock:
            slot._session_id = 10
            slot.track_state = {"active": True, "track_id": 1}
            now_ns = time.monotonic_ns()

            # 1. Session mismatch rejected
            slot._latest_result = InferenceResult(
                camera_id="cam1", camera_session_id=9, frame_seq=1,
                captured_ns=now_ns, published_ns=now_ns, infer_ms=1.0, track_id=1, box_id=1,
            )
            cf = CapturedFrame(session_id=10, frame_seq=1, captured_ns=now_ns, capture_ms=0.5, frame=frame)
            assert slot._select_valid_overlay_locked(cf, now_ns) is None
            assert slot._stale_drop_reasons["session"] >= 1

            # 2. TTL expiry rejected
            slot._latest_result = InferenceResult(
                camera_id="cam1", camera_session_id=10, frame_seq=1,
                captured_ns=now_ns - 200_000_000, published_ns=now_ns, infer_ms=1.0, track_id=1, box_id=1,
            )
            assert slot._select_valid_overlay_locked(cf, now_ns) is None
            assert slot._stale_drop_reasons["ttl"] >= 1

            # 3. frame_seq lag exceeding max_result_seq_lag rejected even within TTL
            slot._latest_result = InferenceResult(
                camera_id="cam1", camera_session_id=10, frame_seq=1,
                captured_ns=now_ns, published_ns=now_ns, infer_ms=1.0, track_id=1, box_id=1,
            )
            cf_far = CapturedFrame(session_id=10, frame_seq=6, captured_ns=now_ns, capture_ms=0.5, frame=frame)
            assert slot._select_valid_overlay_locked(cf_far, now_ns) is None
            assert slot._stale_drop_reasons["frame_seq"] >= 1

            # 4. Track/box identity mismatch rejected even within TTL and seq lag
            slot.track_state = {"active": True, "track_id": 2}
            slot._latest_result = InferenceResult(
                camera_id="cam1", camera_session_id=10, frame_seq=5,
                captured_ns=now_ns, published_ns=now_ns, infer_ms=1.0, track_id=1, box_id=1,
            )
            assert slot._select_valid_overlay_locked(cf_far, now_ns) is None
            assert slot._stale_drop_reasons["track_id"] >= 1

            # Matching session, TTL, seq lag, and track_id succeeds
            slot.track_state = {"active": True, "track_id": 2}
            slot._latest_result = InferenceResult(
                camera_id="cam1", camera_session_id=10, frame_seq=5,
                captured_ns=now_ns, published_ns=now_ns, infer_ms=1.0, track_id=2, box_id=2,
            )
            assert slot._select_valid_overlay_locked(cf_far, now_ns) is not None

        # 5. Late in-flight PatchCore result for track_id=1 MUST NOT contaminate track_id=2
        with slot._lock:
            slot.track_state = {"active": True, "track_id": 1}
        t = threading.Thread(
            target=slot._run_patchcore_on_box,
            args=(frame, Detection("box", 0.9, 200.0, 240.0, 100.0, 100.0)),
            kwargs={"track_id": 1, "session_id": 10, "frame_seq": 5, "captured_ns": time.monotonic_ns(), "check_ttl": False},
        )
        t.start()
        assert pc_started.wait(timeout=2.0)
        with slot._lock:
            slot.track_state = {"active": True, "track_id": 2}
        pc_release.set()
        t.join(timeout=2.0)
        st = vis.slot_status("cam1")
        assert st["patchcore"]["inspections_count"] == 0
        assert st["patchcore"]["verdict"] == "IDLE"
        assert st["measured"]["stale_drop_reasons"]["track_id"] >= 2
    finally:
        pc_release.set()
        vis.close()


def test_phase21_slow_inference_preview_independence_and_metric_separation():
    arb = HardwareArbiter()

    class _SlowDet150ms:
        label = "Slow150msYOLO"

        def detect_all(self, _frame, _conf=None):
            time.sleep(0.15)
            return [Detection("box", 0.91, 320.0, 240.0, 120.0, 100.0)]

    def _slow_qr_150ms(_frame):
        time.sleep(0.15)
        return "P001|HN", None

    vis = VisionService(arb, detector_factory=lambda _p: _SlowDet150ms(), qr_decoder=_slow_qr_150ms)
    try:
        vis.configure_slot("cam1", use_yolo=True, preview_fps_limit=30.0)
        vis.configure_slot("cam2", preview_fps_limit=30.0)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and vis.slot_status("cam1")["yolo_state"] != "READY":
            time.sleep(0.01)

        vis.start_slot("cam1", "synthetic", fps=30)
        vis.start_slot("cam2", "synthetic", fps=30)
        time.sleep(2.2)
        s1 = vis.slot_status("cam1")["measured"]
        s2 = vis.slot_status("cam2")["measured"]

        for label, m in (("cam1", s1), ("cam2", s2)):
            assert m["capture_fps"] >= 20.0, f"{label} capture_fps too low: {m}"
            min_expected = 0.9 * min(m["capture_fps"], m["preview_fps_limit"])
            assert m["preview_fps"] >= min_expected, f"{label} preview_fps {m['preview_fps']} < {min_expected:.2f}: {m}"
            assert 0.0 < m["process_fps"] <= 10.0, f"{label} process_fps not decoupled: {m}"
            assert m["infer_ms"] >= 140.0, f"{label} infer_ms not real: {m}"
            assert m["inference_skipped_frames"] > 0, f"{label} expected intentional skipping: {m}"
            assert m["capture_failures"] == 0, f"{label} unexpected capture failures: {m}"
            assert m["frame_age_ms"] < 80.0, f"{label} frame_age too high: {m}"
            assert m["jpeg_encodes"] == m["preview_frames"], f"{label} encode-once violated: {m}"
    finally:
        vis.close()

    # Clean worker shutdown verification
    for sid in ("cam1", "cam2"):
        slot = vis.slots[sid]
        assert slot._capture_thread is None
        assert slot._preview_thread is None
        assert slot._infer_thread is None


def test_hud_option_h1_leaves_qr_and_patchcore_inputs_unannotated():
    import threading
    import cv2
    import numpy as np
    from tools.patchcore_dataset import extract_square_crop
    from tools.unified_hmi.vision_service import CapturedFrame, PATCHCORE_MARGIN_RATIO, PATCHCORE_OUT_SIZE

    arb = HardwareArbiter()
    bright_frame = np.full((480, 640, 3), 240, dtype=np.uint8)
    orig_bytes = bright_frame.tobytes()
    seen_qr = []
    seen_pc = []
    det_box = Detection("box", 0.95, 160.0, 120.0, 140.0, 120.0)

    class _FakeDet:
        label = "FakeDet"

        def detect_all(self, _frame, _conf=None):
            return [det_box]

    class _FakePCRes:
        def __init__(self):
            self.score = 0.123
            self.threshold = 0.5
            self.is_anomaly = False
            self.infer_ms = 2.5
            self.anomaly_map = np.zeros((32, 32), dtype=np.float32)

    class _SpyPC:
        def predict_crop(self, crop_bgr, threshold_key="max_f1"):
            seen_pc.append(crop_bgr.tobytes())
            return _FakePCRes()

    def _spy_qr(frame):
        seen_qr.append(frame.tobytes())
        return "P001|HN", None

    vis = VisionService(
        arb,
        detector_factory=lambda _p: _FakeDet(),
        patchcore_factory=lambda _mp, _meta: _SpyPC(),
        qr_decoder=_spy_qr,
    )
    try:
        # 1. Cam 2 QR receives byte-for-byte original frame; preview JPEG contains dark pill in top-left.
        c2 = vis.slots["cam2"]
        c2.source_kind = "synthetic"
        c2._session_id = 1
        cf2 = CapturedFrame(session_id=1, frame_seq=1, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=bright_frame.copy())
        c2._encode_preview_frame(cf2)
        c2._run_inference_on_frame(cf2)
        assert len(seen_qr) == 1
        assert seen_qr[0] == orig_bytes
        assert cf2.frame.tobytes() == orig_bytes
        jpg2 = cv2.imdecode(np.frombuffer(c2.latest_jpeg(), dtype=np.uint8), cv2.IMREAD_COLOR)
        assert jpg2 is not None
        assert float(jpg2[10:28, 12:180].mean()) < 140.0  # dark pill present in preview

        # 2. Cam 1 PatchCore crop matches unannotated extract_square_crop byte-for-byte; preview has dark pill.
        c1 = vis.slots["cam1"]
        vis.configure_slot("cam1", use_yolo=True, patchcore={"enabled": True, "gate_mode": "manual"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (
            vis.slot_status("cam1")["yolo_state"] != "READY"
            or vis.slot_status("cam1")["patchcore"]["state"] != "READY"
        ):
            time.sleep(0.01)
        c1.source_kind = "synthetic"
        c1._session_id = 2
        cf1 = CapturedFrame(session_id=2, frame_seq=1, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=bright_frame.copy())
        c1._encode_preview_frame(cf1)
        c1._run_inference_on_frame(cf1)
        c1.inspect_patchcore()
        expected_crop = extract_square_crop(
            bright_frame,
            (det_box.cx - det_box.w / 2.0, det_box.cy - det_box.h / 2.0, det_box.cx + det_box.w / 2.0, det_box.cy + det_box.h / 2.0),
            margin_ratio=PATCHCORE_MARGIN_RATIO,
            out_size=PATCHCORE_OUT_SIZE,
        )
        assert len(seen_pc) == 1
        assert seen_pc[0] == expected_crop.tobytes()
        assert cf1.frame.tobytes() == orig_bytes
        jpg1 = cv2.imdecode(np.frombuffer(c1.latest_jpeg(), dtype=np.uint8), cv2.IMREAD_COLOR)
        assert jpg1 is not None
        assert float(jpg1[10:28, 12:180].mean()) < 140.0
        assert threading.active_count() >= 1
    finally:
        vis.close()


def test_patchcore_inspecting_try_finally_scoping_and_result_age_ms():
    import threading
    import numpy as np

    arb = HardwareArbiter()
    frame = np.full((480, 640, 3), 200, dtype=np.uint8)
    det_box = Detection("box", 0.92, 320.0, 240.0, 120.0, 120.0)
    entered = threading.Event()
    release = threading.Event()
    should_fail = {"flag": False}

    class _FakeDet:
        label = "FakeDet"

        def detect_all(self, _frame, _conf=None):
            return [det_box]

    class _FakePCRes:
        def __init__(self):
            self.score = 0.25
            self.threshold = 0.5
            self.is_anomaly = False
            self.infer_ms = 3.0
            self.anomaly_map = np.zeros((32, 32), dtype=np.float32)

    class _BlockingPC:
        def predict_crop(self, _crop, threshold_key="max_f1"):
            entered.set()
            release.wait(timeout=2.0)
            if should_fail["flag"]:
                raise RuntimeError("boom")
            return _FakePCRes()

    vis = VisionService(
        arb,
        detector_factory=lambda _p: _FakeDet(),
        patchcore_factory=lambda _mp, _meta: _BlockingPC(),
    )
    try:
        vis.configure_slot("cam1", use_yolo=True, patchcore={"enabled": True, "gate_mode": "manual"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (
            vis.slot_status("cam1")["yolo_state"] != "READY"
            or vis.slot_status("cam1")["patchcore"]["state"] != "READY"
        ):
            time.sleep(0.01)

        c1 = vis.slots["cam1"]
        assert c1.status()["patchcore"]["inspecting"] is False
        assert c1.status()["patchcore"]["result_age_ms"] is None

        c1._session_id = 5
        c1.track_state = {"active": True, "track_id": 42, "locked": True, "missed_frames": 0}
        t = threading.Thread(
            target=lambda: c1._run_patchcore_on_box(frame, det_box, track_id=42, session_id=5, frame_seq=1, check_ttl=False)
        )
        t.start()
        assert entered.wait(timeout=2.0)

        # Matching session + track reports inspecting=True
        assert c1.status()["patchcore"]["inspecting"] is True

        # Track change hides inspecting (old inference must not appear on new parcel)
        c1.track_state = {"active": True, "track_id": 43, "locked": False, "missed_frames": 0}
        assert c1.status()["patchcore"]["inspecting"] is False

        # Session change hides inspecting
        c1.track_state = {"active": True, "track_id": 42, "locked": True, "missed_frames": 0}
        c1._session_id = 6
        assert c1.status()["patchcore"]["inspecting"] is False

        # Restore matching session & release -> inspecting resets to False and result_age_ms advances
        c1._session_id = 5
        release.set()
        t.join(timeout=2.0)
        pc1 = c1.status()["patchcore"]
        assert pc1["inspecting"] is False
        assert pc1["verdict"] == "NORMAL"
        age1 = pc1["result_age_ms"]
        assert age1 is not None and age1 >= 0.0
        time.sleep(0.05)
        age2 = c1.status()["patchcore"]["result_age_ms"]
        assert age2 > age1

        # Exception path resets inspecting=False via finally
        entered.clear()
        release.clear()
        should_fail["flag"] = True
        with pytest.raises(RuntimeError, match="boom"):
            release.set()
            c1._run_patchcore_on_box(frame, det_box, track_id=42, session_id=5, frame_seq=2, check_ttl=False)
        assert c1.status()["patchcore"]["inspecting"] is False
    finally:
        vis.close()


def test_cam2_option_b_read_only_qr_freshness_fields():
    from types import SimpleNamespace
    import numpy as np
    from tools.unified_hmi.vision_service import CapturedFrame

    arb = HardwareArbiter()
    frame = np.full((240, 320, 3), 255, dtype=np.uint8)
    vis = VisionService(arb)
    try:
        c2 = vis.slots["cam2"]
        c2.source_kind = "synthetic"
        c2._session_id = 10

        def _make_sres(*, status, raw_text, legacy=None, cooldown=False, recovered=False, seq=1):
            return SimpleNamespace(
                status=status, raw_text=raw_text, public_id=None, legacy=legacy,
                method="zxing_cpp", stage="fast_path", latency_ms=4.0,
                quality="GOOD", sharpness_score=200.0, contrast_score=180.0,
                budget_ms=80.0, budget_exceeded=False, cooldown_suppressed=cooldown,
                frame_seq=seq, camera_session_id=10, parcel_boundary_id="default",
                frame_id=f"f{seq}", backend_attempt_count=1, attempt_limit=3,
                recovered_from_prior_frame=recovered, profile="lean", server_verified=True,
            )

        class _FakeStaged:
            def __init__(self):
                self.next_res = None

            def decode(self, *_args, **_kwargs):
                return self.next_res

            def reset(self, **_kwargs):
                pass

        fake = _FakeStaged()
        c2._staged_qr = fake

        # 1. Fresh valid QR decode
        fake.next_res = _make_sres(status="VALID_QR", raw_text="P001|HN", legacy={"parcel_id": "P001", "origin": "HN", "zone": "A"}, seq=1)
        cf1 = CapturedFrame(session_id=10, frame_seq=1, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=frame)
        c2._run_inference_on_frame(cf1)
        st1 = c2.status()
        assert st1["qr_meta"]["decoded_on_current_frame"] is True
        assert st1["qr_result_age_ms"] is not None and st1["qr_result_age_ms"] >= 0.0
        assert st1["last_valid_qr"]["raw"] == "P001|HN"
        assert st1["last_valid_qr"]["legacy"] == {"parcel_id": "P001", "origin": "HN", "zone": "A"}
        assert st1["last_valid_qr"]["camera_session_id"] == 10
        assert st1["last_valid_qr"]["frame_seq"] == 1
        assert st1["last_valid_qr"]["age_ms"] >= 0.0

        # 2. Independently re-decoded fresh frame with cooldown_suppressed=True keeps decoded_on_current_frame=True
        fake.next_res = _make_sres(status="VALID_QR", raw_text="P001|HN", legacy={"parcel_id": "P001", "origin": "HN", "zone": "A"}, cooldown=True, seq=2)
        cf2 = CapturedFrame(session_id=10, frame_seq=2, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=frame)
        c2._run_inference_on_frame(cf2)
        assert c2.status()["qr_meta"]["cooldown_suppressed"] is True
        assert c2.status()["qr_meta"]["decoded_on_current_frame"] is True

        # 3. Prior-frame recovery sets decoded_on_current_frame=False while preserving last_valid_qr
        fake.next_res = _make_sres(status="VALID_QR", raw_text="P001|HN", legacy={"parcel_id": "P001", "origin": "HN", "zone": "A"}, recovered=True, seq=3)
        cf3 = CapturedFrame(session_id=10, frame_seq=3, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=frame)
        c2._run_inference_on_frame(cf3)
        st3 = c2.status()
        assert st3["qr_meta"]["decoded_on_current_frame"] is False
        assert st3["last_valid_qr"]["raw"] == "P001|HN"

        # 4. Blank frame sets decoded_on_current_frame=False while last_valid_qr age advances
        prev_age = st3["last_valid_qr"]["age_ms"]
        time.sleep(0.03)
        fake.next_res = _make_sres(status="QR_NOT_FOUND", raw_text="", seq=4)
        cf4 = CapturedFrame(session_id=10, frame_seq=4, captured_ns=time.perf_counter_ns(), capture_ms=1.0, frame=frame)
        c2._run_inference_on_frame(cf4)
        st4 = c2.status()
        assert st4["qr_meta"]["decoded_on_current_frame"] is False
        assert st4["last_valid_qr"]["raw"] == "P001|HN"
        assert st4["last_valid_qr"]["age_ms"] > prev_age

        # 5. Session reset clears last_valid_qr and qr_result_age_ms
        c2.stop()
        st5 = c2.status()
        assert st5["last_valid_qr"] is None
        assert st5["qr_result_age_ms"] is None
    finally:
        vis.close()

