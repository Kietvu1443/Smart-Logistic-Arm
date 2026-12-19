"""Tests for ScaleService, VisionService, and OperationsService."""

from queue import Queue
import pytest

from comms.mentor_session import ProtocolError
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
        assert s1_b["measured"]["jpeg_encodes"] == s1_b["measured"]["frames_processed"]
        assert s2["measured"]["jpeg_encodes"] == s2["measured"]["frames_processed"]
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

