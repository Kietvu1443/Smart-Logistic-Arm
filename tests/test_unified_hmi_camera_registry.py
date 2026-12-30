"""Regression tests for shared CameraRegistry, lifecycle management, and VisionService integration.

Covers all 9 required scenarios deterministically using mocked enumerator, capability prober,
and synthetic/fake frame sources (no real hardware cameras accessed).
"""

import threading
import time

import numpy as np
import pytest

from comms.mentor_session import ProtocolError
from tools.unified_hmi.arbiter import HardwareArbiter
from tools.unified_hmi.camera_registry import (
    STATE_AVAILABLE,
    STATE_BUSY,
    STATE_DISCONNECTED,
    STATE_ERROR,
    STATE_IN_USE,
    CameraRegistry,
    normalize_device_id,
)
from tools.unified_hmi.vision_service import VisionService


def _fake_sightings_multi():
    """Two physical USB cameras seen on both DirectShow & Media Foundation + 1 virtual cam."""
    return [
        {
            "backend": "dshow",
            "index": 0,
            "name": "Integrated Camera",
            "device_path": r"\\?\usb#vid_5986&pid_217f&mi_00#6&21b93d8c&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
        },
        {
            "backend": "msmf",
            "index": 1,  # Deliberately swapped MSMF index to verify cross-backend alias dedup
            "name": "Integrated Camera",
            "device_path": r"\\?\usb#vid_5986&pid_217f&mi_00#6&21b93d8c&0&0000#{e5323777-f976-4f5b-9b55-b94699c46e44}\global",
        },
        {
            "backend": "dshow",
            "index": 1,
            "name": "Logitech C920",
            "device_path": r"\\?\usb#vid_046d&pid_082d&mi_00#7&11223344&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
        },
        {
            "backend": "msmf",
            "index": 0,  # Deliberately swapped MSMF index
            "name": "Logitech C920",
            "device_path": r"\\?\usb#vid_046d&pid_082d&mi_00#7&11223344&0&0000#{e5323777-f976-4f5b-9b55-b94699c46e44}\global",
        },
    ]


def _make_fake_slot_start(monkeypatch, vis):
    """Patch CameraSlot.start for kind=='cam' so tests never open real OpenCV devices."""
    calls = []

    def fake_start(self, kind="synthetic", value=None, width=1280, height=720, fps=30, fourcc=None, backend=None):
        calls.append({"slot": self.slot_id, "kind": kind, "value": value, "backend": backend})
        if kind != "cam":
            return {"slot": self.slot_id, "running": True, "source_kind": kind, "source_value": value, "resolution": "640x480", "negotiated": {"width": 640, "height": 480, "fps": 30.0, "fourcc": "", "backend": ""}}
        self.running = True
        self.source_kind = "cam"
        self.source_value = int(value)
        self.resolution = f"{width}x{height}"
        self.negotiated_config = {
            "width": int(width),
            "height": int(height),
            "fps": float(fps),
            "fourcc": str(fourcc or ""),
            "backend": str(backend or "dshow"),
        }
        return self.status()

    def fake_stop(self):
        self.running = False
        self.source_kind = None
        self.source_value = None
        return self.status()

    for slot in vis.slots.values():
        monkeypatch.setattr(slot, "start", fake_start.__get__(slot, type(slot)))
        monkeypatch.setattr(slot, "stop", fake_stop.__get__(slot, type(slot)))
    return calls


def _wait_scan_done(reg, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = reg.snapshot()
        if not snap["scan"]["in_progress"]:
            return snap
        time.sleep(0.02)
    raise AssertionError("Async camera scan did not finish in time.")


def test_normalize_device_id_collapses_dshow_and_msmf():
    dshow_id = normalize_device_id(
        r"\\?\usb#vid_5986&pid_217f&mi_00#6&21b93d8c&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
        "Integrated Camera",
        "dshow",
    )
    msmf_id = normalize_device_id(
        r"\\?\usb#vid_5986&pid_217f&mi_00#6&21b93d8c&0&0000#{e5323777-f976-4f5b-9b55-b94699c46e44}\global",
        "Integrated Camera",
        "msmf",
    )
    assert dshow_id == msmf_id == "pnp:usb#vid_5986&pid_217f&mi_00#6&21b93d8c&0&0000"
    assert normalize_device_id(None, "OBS Virtual Camera", "dshow", 0) == "name:obs virtual camera#0"


# Scenario 1: No cameras connected
def test_scenario_1_no_cameras_connected():
    reg = CameraRegistry(enumerator=lambda: [])
    snap = reg.discover()
    assert snap["discovered"] is True
    assert snap["discovery_error"] == ""
    assert snap["cameras"] == []
    with pytest.raises(ProtocolError, match="not connected"):
        reg.resolve_device_for_start("cam1", device_id="pnp:missing")


# Scenario 2: One integrated camera (assignable to either slot, conflict blocked, reassign after stop)
def test_scenario_2_single_integrated_camera_assign_and_reassign(monkeypatch):
    arb = HardwareArbiter()
    sightings = _fake_sightings_multi()[:2]  # Integrated Camera on dshow:0 & msmf:1
    vis = VisionService(arb, camera_enumerator=lambda: sightings)
    _make_fake_slot_start(monkeypatch, vis)
    snap = vis.get_camera_registry(refresh=True)
    assert len(snap["cameras"]) == 1
    cam = snap["cameras"][0]
    assert cam["name"] == "Integrated Camera"
    assert cam["state"] == STATE_AVAILABLE

    # Assign to cam2 first (QR slot), cam1 blocked
    st2 = vis.start_slot("cam2", kind="cam", device_id=cam["device_id"])
    assert st2["device_id"] == cam["device_id"]
    with pytest.raises(ProtocolError, match="already in use by cam2"):
        vis.start_slot("cam1", kind="cam", device_id=cam["device_id"])

    # Stop cam2 -> reassign cleanly to cam1
    vis.stop_slot("cam2")
    snap_mid = vis.get_camera_registry(refresh=False)
    assert snap_mid["cameras"][0]["state"] == STATE_AVAILABLE
    st1 = vis.start_slot("cam1", kind="cam", device_id=cam["device_id"])
    assert st1["device_id"] == cam["device_id"]
    assert vis.get_camera_registry(refresh=False)["cameras"][0]["owner_slot"] == "cam1"


# Scenario 3: Multiple USB cameras (shared registry, human-readable names, cross-backend dedup)
def test_scenario_3_multiple_cameras_deduplicated_and_named():
    reg = CameraRegistry(enumerator=_fake_sightings_multi)
    snap = reg.discover()
    cams = snap["cameras"]
    assert len(cams) == 2
    assert [c["name"] for c in cams] == ["Integrated Camera", "Logitech C920"]
    assert cams[0]["backend_indices"] == {"dshow": 0, "msmf": 1}
    assert cams[1]["backend_indices"] == {"dshow": 1, "msmf": 0}
    assert all(c["state"] == STATE_AVAILABLE for c in cams)


# Scenario 4: Reversed Cam 1 (index 1) and Cam 2 (index 0) assignments, roles intact
def test_scenario_4_reversed_cam1_and_cam2_assignments(monkeypatch):
    arb = HardwareArbiter()
    vis = VisionService(arb, camera_enumerator=_fake_sightings_multi)
    calls = _make_fake_slot_start(monkeypatch, vis)
    cams = vis.get_camera_registry(refresh=True)["cameras"]
    cam_int = cams[0]   # dshow:0
    cam_usb = cams[1]   # dshow:1

    # Reversed: Cam 1 (inspection) gets index 1, Cam 2 (QR) gets index 0
    s1 = vis.start_slot("cam1", kind="cam", device_id=cam_usb["device_id"])
    s2 = vis.start_slot("cam2", kind="cam", device_id=cam_int["device_id"])
    assert s1["role"] == "parcel_inspection" and s1["show_qr"] is False and s1["source_value"] == 1
    assert s2["role"] == "qr_scanner" and s2["use_yolo"] is False and s2["source_value"] == 0
    assert calls[0]["value"] == 1 and calls[1]["value"] == 0

    # Preserved across refresh
    snap = vis.get_camera_registry(refresh=True)
    by_id = {c["device_id"]: c for c in snap["cameras"]}
    assert by_id[cam_usb["device_id"]]["owner_slot"] == "cam1"
    assert by_id[cam_int["device_id"]]["owner_slot"] == "cam2"


# Scenario 5: Duplicate device selection including cross-backend alias (dshow:0 vs msmf:1)
def test_scenario_5_duplicate_and_cross_backend_alias_conflict(monkeypatch):
    arb = HardwareArbiter()
    vis = VisionService(arb, camera_enumerator=_fake_sightings_multi)
    _make_fake_slot_start(monkeypatch, vis)
    cams = vis.get_camera_registry(refresh=True)["cameras"]
    cam_int = cams[0]

    # Cam 1 opens Integrated Camera via dshow:0
    vis.start_slot("cam1", kind="cam", value=0, backend="dshow")
    # Cam 2 attempts same physical camera via canonical device_id
    with pytest.raises(ProtocolError, match="already in use by cam1"):
        vis.start_slot("cam2", kind="cam", device_id=cam_int["device_id"])
    # Cam 2 attempts same physical camera via MSMF alias index 1!
    with pytest.raises(ProtocolError, match="already in use by cam1"):
        vis.start_slot("cam2", kind="cam", value=1, backend="msmf")


# Scenario 6: Rescan while streaming (active camera never probed, overlap coalesced)
def test_scenario_6_rescan_while_streaming_skips_active_and_blocks_overlap(monkeypatch):
    arb = HardwareArbiter()
    probed = []
    gate = threading.Event()

    def slow_prober(index, backend, timeout_s=2.5):
        probed.append((index, backend))
        gate.wait(timeout=1.5)
        return {
            "ok": True,
            "busy": False,
            "backend": backend,
            "resolution": "1280x720",
            "default": {"width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG"},
            "supported_modes": [{"width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG"}],
        }

    vis = VisionService(arb, camera_enumerator=_fake_sightings_multi, capability_prober=slow_prober)
    _make_fake_slot_start(monkeypatch, vis)
    cams = vis.get_camera_registry(refresh=True)["cameras"]
    vis.start_slot("cam1", kind="cam", device_id=cams[0]["device_id"])

    r1 = vis.start_camera_scan(probe_capabilities=True)
    r2 = vis.start_camera_scan(probe_capabilities=True)
    assert r1["started"] is True
    assert r2["started"] is False and r2["reason"] == "scan_in_progress"
    time.sleep(0.05)
    gate.set()
    snap = _wait_scan_done(vis.camera_registry)
    # Active device (dshow:0) MUST NEVER have been probed!
    assert probed == [(1, "dshow")]
    by_id = {c["device_id"]: c for c in snap["cameras"]}
    assert by_id[cams[0]["device_id"]]["state"] == STATE_IN_USE
    assert by_id[cams[1]["device_id"]]["capabilities_probed"] is True
    assert by_id[cams[1]["device_id"]]["resolution"] == "1280x720"


# Scenario 7: USB unplug & reconnect with shifted index (no silent switch, active unplug fault)
def test_scenario_7_usb_unplug_and_reconnect_shifted_index(monkeypatch):
    state = {"sightings": _fake_sightings_multi()}
    arb = HardwareArbiter()
    vis = VisionService(arb, camera_enumerator=lambda: list(state["sightings"]))
    _make_fake_slot_start(monkeypatch, vis)
    cams = vis.get_camera_registry(refresh=True)["cameras"]
    usb_id = cams[1]["device_id"]

    # Cam 1 actively streams Logitech C920 (index 1)
    vis.start_slot("cam1", kind="cam", device_id=usb_id)

    # Unplug Logitech C920
    state["sightings"] = _fake_sightings_multi()[:2]
    snap_unplug = vis.get_camera_registry(refresh=True)
    by_id = {c["device_id"]: c for c in snap_unplug["cameras"]}
    assert by_id[usb_id]["present"] is False
    assert by_id[usb_id]["state"] == STATE_DISCONNECTED
    assert "disconnected" in vis.slots["cam1"].error.lower()

    # Stop cam1; attempt to start disconnected device -> rejected (no silent switch to Integrated!)
    vis.stop_slot("cam1")
    with pytest.raises(ProtocolError, match="disconnected"):
        vis.start_slot("cam1", kind="cam", device_id=usb_id)

    # Reconnect Logitech C920 on shifted index 2 (not 1)
    state["sightings"] = _fake_sightings_multi()[:2] + [
        {
            "backend": "dshow",
            "index": 2,
            "name": "Logitech C920",
            "device_path": r"\\?\usb#vid_046d&pid_082d&mi_00#7&11223344&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
        }
    ]
    snap_re = vis.get_camera_registry(refresh=True)
    re_usb = {c["device_id"]: c for c in snap_re["cameras"]}[usb_id]
    assert re_usb["present"] is True
    assert re_usb["state"] == STATE_AVAILABLE
    assert re_usb["index"] == 2
    assert vis.slots["cam1"].running is False  # Never auto-starts!

    # Starting by canonical device_id resolves shifted index 2 cleanly
    st = vis.start_slot("cam1", kind="cam", device_id=usb_id)
    assert st["source_value"] == 2


# Scenario 8: Camera occupied by another application (BUSY, not dropped)
def test_scenario_8_busy_camera_reported_explicitly():
    def busy_prober(index, backend, timeout_s=2.5):
        if index == 1:
            return {"ok": False, "busy": True, "error": "Occupied by Zoom."}
        return {"ok": True, "busy": False, "backend": backend, "resolution": "640x480", "default": {"width": 640, "height": 480, "fps": 30, "fourcc": ""}, "supported_modes": []}

    reg = CameraRegistry(enumerator=_fake_sightings_multi, capability_prober=busy_prober)
    reg.start_async_scan(probe_capabilities=True)
    snap = _wait_scan_done(reg)
    assert len(snap["cameras"]) == 2  # Never dropped to 0!
    assert snap["cameras"][0]["state"] == STATE_AVAILABLE
    assert snap["cameras"][1]["state"] == STATE_BUSY
    assert "Zoom" in snap["cameras"][1]["last_error"]


# Scenario 9: Discovery failure and recovery (active stream unaffected)
def test_scenario_9_discovery_failure_and_recovery(monkeypatch):
    fail = {"on": False}

    def flaky_enum():
        if fail["on"]:
            raise RuntimeError("COM subsystem unavailable")
        return _fake_sightings_multi()

    arb = HardwareArbiter()
    vis = VisionService(arb, camera_enumerator=flaky_enum)
    _make_fake_slot_start(monkeypatch, vis)
    cams = vis.get_camera_registry(refresh=True)["cameras"]
    vis.start_slot("cam1", kind="cam", device_id=cams[0]["device_id"])

    fail["on"] = True
    snap_err = vis.get_camera_registry(refresh=True)
    assert "COM subsystem unavailable" in snap_err["discovery_error"]
    assert vis.slots["cam1"].running is True  # Active stream untouched!

    fail["on"] = False
    snap_ok = vis.get_camera_registry(refresh=True)
    assert snap_ok["discovery_error"] == ""
    assert len(snap_ok["cameras"]) == 2
