"""Server, J5 safety parity, security, arbitration, and native simulator tests for Unified HMI."""

import json
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from comms.mentor_session import ProtocolError
from tools.unified_hmi.link_bridge import CommissioningLink, REQUIRED_PHYSICAL_CHECKS, Simulator
from tools.unified_hmi.server import UnifiedHmiServer


ROOT = Path(__file__).resolve().parents[1]
SIM_EXE = ROOT / "dist" / "mentor_commissioning_guarded.exe"


class _FakePhysicalLink(CommissioningLink):
    def __init__(self):
        super().__init__(allow_physical=True)
        self.port = "fake"
        self.firmware_id = "C4 Guarded"
        self.session = "f" * 32
        self.verified = True
        self.state = "DISARMED"
        self.fault = "NONE"
        self.output_mode = "INHIBITED"
        self.probe_result = {"ok": True, "sda": 10, "scl": 11, "address": "0x40"}
        self.channel_map = [0, 1, 2, 3, 4, 5]
        self.pose_seeded = [90, 90, 90, 90, 90, 90]
        self.timed_motion = {"phase": "IDLE", "waypoint": 0, "total": 0, "duration_ms": 0, "delay_ms": 0}
        self.guarded_motion = True
        self.observed = monotonic()
        self.angles = [90, 90, 90, 90, 90, 90]
        self.sent = []

    def alive(self):
        return True

    def close(self):
        pass

    def _write(self, frame):
        self.sent.append(frame)


def test_zero_flag_startup_and_unset_home(tmp_path):
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
    ) as srv:
        client = str(uuid4())
        home_res = srv.dispatch_route("/api/control/get-home", client, {})
        assert home_res["home"] == {"arm": "arm2", "angles": None, "saved": False}

        # Scenario folder CRUD via route
        doc = {"version": "2.0", "name": "Demo_1", "steps": [[90, 90, 90, 90, 90, 85]]}
        saved = srv.dispatch_route("/api/scenarios/save", client, {"filename": "Demo_1", "scenario": doc})
        assert saved["filename"] == "Demo_1.json"
        listed = srv.dispatch_route("/api/scenarios/list", client, {})
        assert [e["filename"] for e in listed["entries"]] == ["Demo_1.json"]
        with pytest.raises(ProtocolError):
            srv.dispatch_route("/api/scenarios/read", client, {"filename": "../secret"})


def test_j5_safety_parity_and_single_joint_guards(tmp_path):
    client = str(uuid4())
    checks = {k: True for k in REQUIRED_PHYSICAL_CHECKS}
    with UnifiedHmiServer(
        0,
        link_factory=_FakePhysicalLink,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        allow_physical=True,
    ) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        srv.dispatch_route("/api/control/set-map", client, {"channels": [0, 1, 2, 3, 4, 5], "confirmed_wiring": True})
        srv.link.pending = None

        res = srv.dispatch_route("/api/control/set-limits", client, {
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [65, 115]],
        })
        assert res["j5_limits_status"] == "accepted_unverified"
        srv.link.pending = None

        # Unverified J5 blocks FULL and SINGLE,5 while allowing SINGLE,0 and CALIBRATE,5
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "full", "checks": checks})
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "single", "joint": 5, "checks": checks})

        srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "single", "joint": 0, "checks": checks})
        srv.link.pending = None
        srv.link.state = "READY"
        srv.link.output_mode = "PHYSICAL_SINGLE_0"
        with pytest.raises(ProtocolError, match="<=15"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[110, 90, 90, 90, 90, 90]]}})
        with pytest.raises(ProtocolError, match="locks other joints"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[95, 91, 90, 90, 90, 90]]}})
        srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[95, 90, 90, 90, 90, 90]]}})
        srv.link.pending = None

        # Calibrate J5: 1-2 deg J5-only
        srv.link.state = "DISARMED"
        srv.link.output_mode = "INHIBITED"
        srv.dispatch_route("/api/control/authorize-physical", client, {
            "mode": "calibrate_j5", "checks": checks, "calibration_acknowledged": True,
        })
        srv.link.pending = None
        srv.link.state = "READY"
        srv.link.output_mode = "PHYSICAL_CALIBRATE_5"
        for bad in ([[90, 90, 90, 90, 90, 90]], [[90, 90, 90, 90, 90, 93]], [[91, 90, 90, 90, 90, 91]]):
            with pytest.raises(ProtocolError):
                srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": bad}})
        srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[90, 90, 90, 90, 90, 92]]}})
        srv.link.pending = None

        # Verify limits & pose, then FULL succeeds
        srv.link.state = "DISARMED"
        srv.link.output_mode = "INHIBITED"
        srv.dispatch_route("/api/control/verify-j5-limits", client, {
            "min_angle": 65, "max_angle": 115, "min_us": 500, "max_us": 2500, "confirmed_mechanical_limits": True,
        })
        srv.link.pending = None
        srv.link._accept("C4:J5VERIFY:1:0")
        srv.dispatch_route("/api/control/verify-j5-pose", client, {"angle": 90, "confirmed_physical_j5_pose": True})
        srv.link.pending = None
        srv.link._accept("C4:J5VERIFY:1:1")
        srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "full", "checks": checks})
        assert any(b"V3:COMMAUTH:" in f and b":FULL\n" in f for f in srv.link.sent)


def test_cross_workspace_arbitration_and_http_security(tmp_path):
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        link_factory=_FakePhysicalLink,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        start_background=True,
    ) as srv:
        http_thread = Thread(target=srv.serve_forever, daemon=True)
        http_thread.start()
        try:
            srv.owner, srv.last_seen = client, monotonic()

            # Operations Auto blocks Teaching Arm
            srv.dispatch_route("/api/operations/start", client, {"mode": "simulated", "interval_s": 0.2})
            with pytest.raises(ProtocolError, match="AUTO_OPERATIONS"):
                srv.dispatch_route("/api/control/arm", client, {})

            # Global STOP halts both Operations and Arm
            srv.dispatch_route("/api/control/stop", client, {})
            assert srv.operations.status()["estopped"] is True
            assert any(b"STOP\n" in f for f in srv.link.sent)

            # HTTP security check (bad token -> 403)
            req = Request(
                f"http://{srv.host}/api/system/status",
                data=b"{}",
                headers={
                    "Host": srv.host,
                    "Origin": f"http://{srv.host}",
                    "Content-Type": "application/json",
                    "X-HMI-Token": "wrong",
                    "X-HMI-Client": client,
                },
                method="POST",
            )
            with pytest.raises(HTTPError) as exc:
                urlopen(req, timeout=2)
            assert exc.value.code == 403

            # Valid HTTP POST succeeds
            req_ok = Request(
                f"http://{srv.host}/api/system/status",
                data=b"{}",
                headers={
                    "Host": srv.host,
                    "Origin": f"http://{srv.host}",
                    "Content-Type": "application/json",
                    "X-HMI-Token": srv.token,
                    "X-HMI-Client": client,
                },
                method="POST",
            )
            with urlopen(req_ok, timeout=2) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                assert payload["arbiter"]["owner"] == "FAULT_STOP"
        finally:
            srv.shutdown()
            http_thread.join(timeout=1.0)


@pytest.mark.skipif(not SIM_EXE.exists(), reason="Native simulator executable not built")
def test_native_simulator_smoke_in_unified_server(tmp_path):
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        link_factory=lambda: Simulator(SIM_EXE, allow_physical=True),
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        allow_physical=True,
        start_background=True,
    ) as srv:
        sleep(0.1)
        srv.dispatch_route("/api/control/connect", client, {})
        deadline = monotonic() + 5.0
        st = None
        while monotonic() < deadline:
            st = srv.dispatch_route("/api/control/poll", client, {})
            if st["verified"] and st["fresh"] and st["state"] == "DISARMED":
                break
            sleep(0.05)
        assert st is not None and st["verified"] and st["state"] == "DISARMED"

        srv.dispatch_route("/api/control/arm", client, {})
        while monotonic() < deadline:
            st = srv.dispatch_route("/api/control/poll", client, {})
            if st["state"] == "READY":
                break
            sleep(0.05)
        assert st["state"] == "READY"
        srv.dispatch_route("/api/control/stop", client, {})


def test_offline_port_enumeration_separated_from_connection(tmp_path):
    fake_ports = [
        {"device": "COM4", "description": "Bluetooth (COM4)", "hwid": "BTHENUM", "is_esp32_native_usb": False},
        {"device": "COM5", "description": "Bluetooth (COM5)", "hwid": "BTHENUM", "is_esp32_native_usb": False},
        {"device": "COM6", "description": "Silicon Labs CP210x USB to UART Bridge (COM6)", "hwid": "USB VID:PID=10C4:EA60", "is_esp32_native_usb": False},
    ]
    opened_ports = []

    def fail_if_opened(*args, **kwargs):
        opened_ports.append((args, kwargs))
        raise AssertionError("Port enumeration must never open a serial port")

    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        port_lister=lambda: fake_ports,
        board_link_factory=fail_if_opened,
    ) as srv:
        client = str(uuid4())
        res = srv.dispatch_route("/api/control/ports", client, {})
        assert [p["device"] for p in res["ports"]] == ["COM4", "COM5", "COM6"]
        assert res["serial_mode"] is False
        assert res["connection_mode"] == "offline"
        assert res["locked_ports"] == {}
        assert srv.arbiter.com_ports == {}
        assert srv.arbiter.provenance["arm"] == "DISCONNECTED"
        assert opened_ports == []


def test_serial_connect_opt_in_authorization_and_j5_safety(tmp_path):
    fake_ports = [
        {"device": "COM6", "description": "Silicon Labs CP210x USB to UART Bridge (COM6)", "hwid": "USB VID:PID=10C4:EA60", "is_esp32_native_usb": False},
    ]
    created_links = []

    class _FakeSerialBoardLink(_FakePhysicalLink):
        def __init__(self, port, allow_physical=False, baudrate=115200):
            super().__init__()
            self.allow_physical = bool(allow_physical)
            self.port = port
            self.baudrate = baudrate
            self.closed = False
            created_links.append(self)

        def connect(self):
            self.state = "DISARMED"

        def close(self):
            self.closed = True

    client = str(uuid4())
    # 1. Zero-flag startup (allow_physical=False): opt-in required, then connects without restart
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        port_lister=lambda: fake_ports,
        board_link_factory=_FakeSerialBoardLink,
        allow_physical=False,
    ) as srv:
        with pytest.raises(ProtocolError, match="Explicit opt-in required"):
            srv.dispatch_route("/api/control/connect", client, {"mode": "serial", "port": "COM6", "baudrate": 115200})
        with pytest.raises(ProtocolError, match="Explicit opt-in required"):
            srv.dispatch_route("/api/control/connect", client, {"port": "COM6", "baudrate": 115200})
        assert created_links == []
        assert srv.arbiter.com_ports == {}

        st = srv.dispatch_route("/api/control/connect", client, {
            "mode": "serial",
            "port": "COM6",
            "baudrate": 115200,
            "confirm_serial_connect": True,
        })
        assert st["serial_mode"] is True
        assert st["port"] == "COM6"
        assert st["provenance"] == "REAL"
        assert srv.arbiter.com_ports == {"COM6": "arm"}
        assert len(created_links) == 1

        # Physical controls remain blocked when allow_physical=False
        with pytest.raises(ProtocolError, match="--allow-physical"):
            srv.dispatch_route("/api/control/probe", client, {})

        # Disconnect releases COM6 and restores zero-flag opt-in requirement
        srv.dispatch_route("/api/control/disconnect", client, {})
        assert created_links[0].closed is True
        assert srv.arbiter.com_ports == {}
        assert srv.arbiter.provenance["arm"] == "DISCONNECTED"
        with pytest.raises(ProtocolError, match="Explicit opt-in required"):
            srv.dispatch_route("/api/control/connect", client, {"mode": "serial", "port": "COM6", "baudrate": 115200})

    # 2. Failed BoardLink open releases arbiter COM port lock
    def _failing_open(*_a, **_kw):
        raise OSError("COM6 busy")

    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios2",
        state_dir=tmp_path / "state2",
        port_lister=lambda: fake_ports,
        board_link_factory=_failing_open,
    ) as srv:
        with pytest.raises(OSError, match="COM6 busy"):
            srv.dispatch_route("/api/control/connect", client, {
                "mode": "serial", "port": "COM6", "baudrate": 115200, "confirm_serial_connect": True,
            })
        assert srv.arbiter.com_ports == {}

    # 3. Zero-flag startup with allow_physical=True still enforces J5 safety gates
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios3",
        state_dir=tmp_path / "state3",
        port_lister=lambda: fake_ports,
        board_link_factory=_FakeSerialBoardLink,
        allow_physical=True,
    ) as srv:
        srv.dispatch_route("/api/control/connect", client, {
            "mode": "serial", "port": "COM6", "baudrate": 115200, "confirm_serial_connect": True,
        })
        checks = {k: True for k in REQUIRED_PHYSICAL_CHECKS}
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "full", "checks": checks})
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "single", "joint": 5, "checks": checks})


def test_unified_j5_direct_gripper_mode_gating_non_actuating_and_ui(tmp_path):
    client = str(uuid4())
    checks = {k: True for k in REQUIRED_PHYSICAL_CHECKS}

    # 1. allow_physical=False rejects set-direct-gripper with zero frames sent
    with UnifiedHmiServer(
        0,
        link_factory=_FakePhysicalLink,
        scenarios_dir=tmp_path / "scenarios_nophys",
        state_dir=tmp_path / "state_nophys",
        allow_physical=False,
    ) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        st = srv.dispatch_route("/api/control/poll", client, {})
        assert st["direct_gripper"] is False
        assert st["j5_motion_mode"] == "scurve"
        with pytest.raises(ProtocolError, match="--allow-physical"):
            srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "direct"})
        assert srv.link.sent == []

    # 2. allow_physical=True: gating, non-actuation, safety preservation, and STOP
    with UnifiedHmiServer(
        0,
        link_factory=_FakePhysicalLink,
        scenarios_dir=tmp_path / "scenarios_phys",
        state_dir=tmp_path / "state_phys",
        allow_physical=True,
    ) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        for bad_mode in ("pwm", "", None):
            with pytest.raises(ProtocolError, match="scurve.*direct"):
                srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": bad_mode})
        assert srv.link.sent == []

        # Switching to Direct PWM while disarmed, inhibited, and stationary sends only COMMDIRECTGRIPPER:ON
        srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "direct"})
        assert any(b"V3:COMMDIRECTGRIPPER:" in f and f.endswith(b":ON\n") for f in srv.link.sent)
        assert not any(
            verb in f for f in srv.link.sent for verb in (b"COMMARM", b"COMMRUNHOLD", b"COMMRUNT", b"COMMAUTH")
        )
        srv.link.pending = None
        srv.link._accept("C4:DIRECTGRIPPER:ON")
        polled = srv.dispatch_route("/api/control/poll", client, {})
        assert polled["direct_gripper"] is True
        assert polled["j5_motion_mode"] == "direct"

        # Rejected when armed, running, or faulted
        srv.link.state = "READY"
        srv.link.output_mode = "PHYSICAL_CALIBRATE_5"
        with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
            srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "scurve"})
        srv.link.state = "DISARMED"
        srv.link.output_mode = "PHYSICAL_SINGLE_5"
        with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
            srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "scurve"})
        srv.link.output_mode = "INHIBITED"
        srv.link.fault = "WATCHDOG"
        with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
            srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "scurve"})
        srv.link.fault = "NONE"
        srv.link.timed_motion["phase"] = "RUNNING"
        with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
            srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "scurve"})
        srv.link.timed_motion["phase"] = "IDLE"

        # Direct PWM preserves J5 authorization gates, 1-2 deg calibration guard, J0-J4 single-joint guard, and STOP
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "full", "checks": checks})
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch_route("/api/control/authorize-physical", client, {"mode": "single", "joint": 5, "checks": checks})

        srv.link.state = "READY"
        srv.link.output_mode = "PHYSICAL_CALIBRATE_5"
        with pytest.raises(ProtocolError, match="1-2 deg"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[90, 90, 90, 90, 90, 93]]}})
        with pytest.raises(ProtocolError, match="only J5"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[91, 90, 90, 90, 90, 91]]}})
        srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[90, 90, 90, 90, 90, 92]]}})
        srv.link.pending = None

        srv.link.output_mode = "PHYSICAL_SINGLE_0"
        with pytest.raises(ProtocolError, match="<=15"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[110, 90, 90, 90, 90, 90]]}})
        with pytest.raises(ProtocolError, match="locks other joints"):
            srv.dispatch_route("/api/control/run", client, {"scenario": {"version": "2.0", "steps": [[95, 91, 90, 90, 90, 90]]}})

        # Switching back to S-Curve works once disarmed, inhibited, and stationary
        srv.link.state = "DISARMED"
        srv.link.output_mode = "INHIBITED"
        srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "scurve"})
        assert any(b"V3:COMMDIRECTGRIPPER:" in f and f.endswith(b":OFF\n") for f in srv.link.sent)
        srv.link.pending = None
        srv.link._accept("C4:DIRECTGRIPPER:OFF")
        polled_off = srv.dispatch_route("/api/control/poll", client, {})
        assert polled_off["direct_gripper"] is False
        assert polled_off["j5_motion_mode"] == "scurve"

        # Global STOP still preempts
        srv.dispatch_route("/api/control/stop", client, {})
        assert any(b"STOP\n" in f for f in srv.link.sent)
        assert srv.arbiter.snapshot()["owner"] == "FAULT_STOP"

    # 3. Static UI assertions in Unified HMI Robot Teaching
    static_dir = ROOT / "tools" / "unified_hmi" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    app_js = (static_dir / "app.js").read_text(encoding="utf-8")
    i18n_js = (static_dir / "i18n.js").read_text(encoding="utf-8")
    teaching_section = html.split('id="ws-teaching"', 1)[1].split('id="ws-vision"', 1)[0]
    assert 'id="j5MotionMode"' in teaching_section
    assert 'value="scurve" selected' in teaching_section
    assert 'value="direct"' in teaching_section
    assert 'id="j5MotionModeBadge"' in teaching_section
    assert 'id="j5MotionModeHint"' in teaching_section
    assert "set-direct-gripper" in app_js
    assert "j5MotionModeBadge" in app_js and "j5MotionModeHint" in app_js
    assert "teach_j5_mode" in i18n_js and "teach_j5_scurve" in i18n_js and "teach_j5_direct" in i18n_js


def test_client_disconnect_during_slow_post_does_not_raise_or_double_reply(tmp_path, monkeypatch):
    import socket
    import struct
    from threading import Event

    client = str(uuid4())
    errors = []
    scan_started = Event()
    scan_done = Event()
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
    ) as srv:
        orig_handle_error = srv.handle_error

        def spy_handle_error(request, client_address):
            errors.append((request, client_address))
            orig_handle_error(request, client_address)

        srv.handle_error = spy_handle_error

        def slow_scan():
            scan_started.set()
            sleep(0.15)
            scan_done.set()
            return [{"index": 0, "resolution": "640x480"}]

        monkeypatch.setattr(srv.vision, "scan_cameras", slow_scan)
        http_thread = Thread(target=srv.serve_forever, daemon=True)
        http_thread.start()
        try:
            body = b"{}"
            req_bytes = (
                f"POST /api/vision/cameras HTTP/1.1\r\n"
                f"Host: {srv.host}\r\n"
                f"Origin: http://{srv.host}\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"X-HMI-Token: {srv.token}\r\n"
                f"X-HMI-Client: {client}\r\n"
                f"Connection: close\r\n"
                f"\r\n"
            ).encode("ascii") + body

            sock = socket.create_connection(("127.0.0.1", srv.server_port), timeout=2.0)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            sock.sendall(req_bytes)
            assert scan_started.wait(timeout=2.0)
            sock.close()
            assert scan_done.wait(timeout=2.0)

            sleep(0.15)
            assert errors == []

            # Normal POST still returns 200
            req_ok = Request(
                f"http://{srv.host}/api/system/status",
                data=b"{}",
                headers={
                    "Host": srv.host,
                    "Origin": f"http://{srv.host}",
                    "Content-Type": "application/json",
                    "X-HMI-Token": srv.token,
                    "X-HMI-Client": client,
                },
                method="POST",
            )
            with urlopen(req_ok, timeout=2) as resp:
                assert resp.status == 200

            # Domain/unknown route error still returns 409 JSON
            req_bad = Request(
                f"http://{srv.host}/api/does-not-exist",
                data=b"{}",
                headers={
                    "Host": srv.host,
                    "Origin": f"http://{srv.host}",
                    "Content-Type": "application/json",
                    "X-HMI-Token": srv.token,
                    "X-HMI-Client": client,
                },
                method="POST",
            )
            with pytest.raises(HTTPError) as exc:
                urlopen(req_bad, timeout=2)
            assert exc.value.code == 409
            assert "error" in json.loads(exc.value.read().decode("utf-8"))
        finally:
            srv.shutdown()
            http_thread.join(timeout=1.0)


def _read_one_mjpeg_frame(resp):
    """Read one JPEG frame from a multipart/x-mixed-replace response."""
    buf = b""
    deadline = monotonic() + 3.0
    while monotonic() < deadline:
        chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
        if not chunk:
            break
        buf += chunk
        start = buf.find(b"\xff\xd8")
        if start != -1:
            end = buf.find(b"\xff\xd9", start + 2)
            if end != -1:
                return buf[start:end + 2]
    return None


def test_mjpeg_auth_cookie_encode_once_bounds_and_ui_safety(tmp_path):
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
    ) as srv:
        http_thread = Thread(target=srv.serve_forever, daemon=True)
        http_thread.start()
        try:
            def _post(path, payload):
                req = Request(
                    f"http://{srv.host}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Host": srv.host,
                        "Origin": f"http://{srv.host}",
                        "Content-Type": "application/json",
                        "X-HMI-Token": srv.token,
                        "X-HMI-Client": client,
                    },
                    method="POST",
                )
                return urlopen(req, timeout=5)

            # Start both fixed-role synthetic slots
            with _post("/api/vision/slots/start", {"slot": "cam1", "kind": "synthetic"}) as r:
                assert r.status == 200
            with _post("/api/vision/slots/start", {"slot": "cam2", "kind": "synthetic"}) as r:
                assert r.status == 200

            # 1. Unauthenticated MJPEG and snapshot requests rejected (403)
            for path in ("/api/vision/cam1/stream.mjpg", "/api/vision/cam2/frame.jpg", "/api/vision/frame.jpg"):
                with pytest.raises(HTTPError) as exc:
                    urlopen(f"http://{srv.host}{path}", timeout=2)
                assert exc.value.code == 403

            # 2. Mint HttpOnly SameSite=Strict cookie scoped to /api/vision/
            with _post("/api/vision/stream-session", {}) as r:
                assert r.status == 200
                set_cookie = r.headers.get("Set-Cookie", "")
                assert "HttpOnly" in set_cookie
                assert "SameSite=Strict" in set_cookie
                assert "Path=/api/vision/" in set_cookie
                cookie_pair = set_cookie.split(";", 1)[0]

            # 3. Query-string tokens strictly forbidden even with valid cookie
            req_tok = Request(
                f"http://{srv.host}/api/vision/cam1/stream.mjpg?token={srv.token}",
                headers={"Cookie": cookie_pair},
            )
            with pytest.raises(HTTPError) as exc:
                urlopen(req_tok, timeout=2)
            assert exc.value.code == 403

            # 4. Cross-site Sec-Fetch-Site and foreign Referer rejected
            req_xs = Request(
                f"http://{srv.host}/api/vision/cam1/stream.mjpg",
                headers={"Cookie": cookie_pair, "Sec-Fetch-Site": "cross-site"},
            )
            with pytest.raises(HTTPError) as exc:
                urlopen(req_xs, timeout=2)
            assert exc.value.code == 403

            req_ref = Request(
                f"http://{srv.host}/api/vision/cam1/stream.mjpg",
                headers={"Cookie": cookie_pair, "Referer": "http://evil.example/page"},
            )
            with pytest.raises(HTTPError) as exc:
                urlopen(req_ref, timeout=2)
            assert exc.value.code == 403

            # 5. Per-camera snapshot endpoints work with BOTH valid cookie AND X-HMI-Token header
            for path in ("/api/vision/cam1/frame.jpg", "/api/vision/cam2/frame.jpg", "/api/vision/frame.jpg"):
                req_img = Request(f"http://{srv.host}{path}", headers={"Cookie": cookie_pair})
                with urlopen(req_img, timeout=2) as r:
                    assert r.status == 200
                    assert r.read()[:2] == b"\xff\xd8"
                req_tok_hdr = Request(f"http://{srv.host}{path}", headers={"X-HMI-Token": srv.token})
                with urlopen(req_tok_hdr, timeout=2) as r:
                    assert r.status == 200
                    assert r.read()[:2] == b"\xff\xd8"

            # 5b. PatchCore heatmap endpoint auth & 404 before inspect
            with pytest.raises(HTTPError) as exc:
                urlopen(f"http://{srv.host}/api/vision/cam1/patchcore/heatmap.jpg", timeout=2)
            assert exc.value.code == 403
            req_hm = Request(f"http://{srv.host}/api/vision/cam1/patchcore/heatmap.jpg", headers={"Cookie": cookie_pair})
            with pytest.raises(HTTPError) as exc:
                urlopen(req_hm, timeout=2)
            assert exc.value.code == 404

            # 5c. MJPEG session expiration -> 403, then renewal restores 200
            with srv._stream_lock:
                for entry in srv._stream_sessions.values():
                    entry["expires_at"] = monotonic() - 1.0
            req_exp = Request(f"http://{srv.host}/api/vision/cam1/stream.mjpg", headers={"Cookie": cookie_pair})
            with pytest.raises(HTTPError) as exc:
                urlopen(req_exp, timeout=2)
            assert exc.value.code == 403
            with _post("/api/vision/stream-session", {}) as r:
                assert r.status == 200
                cookie_pair = r.headers.get("Set-Cookie", "").split(";", 1)[0]

            # 6. 3 concurrent MJPEG clients share pre-encoded JPEG (encode-once)
            st_before = srv.vision.slots["cam1"].status()["measured"]
            enc_before = st_before["jpeg_encodes"]
            prev_before = st_before["preview_frames"]
            sent_before = srv.mjpeg_stats()["frames_sent"]["cam1"]
            streams = []
            try:
                for _ in range(3):
                    req_s = Request(f"http://{srv.host}/api/vision/cam1/stream.mjpg", headers={"Cookie": cookie_pair})
                    streams.append(urlopen(req_s, timeout=3))
                frames = [_read_one_mjpeg_frame(s) for s in streams]
                assert all(f is not None and f[:2] == b"\xff\xd8" for f in frames)
                sleep(0.25)
                st_after = srv.vision.slots["cam1"].status()["measured"]
                enc_delta = st_after["jpeg_encodes"] - enc_before
                prev_delta = st_after["preview_frames"] - prev_before
                sent_delta = srv.mjpeg_stats()["frames_sent"]["cam1"] - sent_before
                assert enc_delta >= 1 and enc_delta == prev_delta
                assert sent_delta >= 3

                # 4th client succeeds (per-slot limit = 4); 5th gets HTTP 429
                req_4 = Request(f"http://{srv.host}/api/vision/cam1/stream.mjpg", headers={"Cookie": cookie_pair})
                streams.append(urlopen(req_4, timeout=3))
                req_5 = Request(f"http://{srv.host}/api/vision/cam1/stream.mjpg", headers={"Cookie": cookie_pair})
                with pytest.raises(HTTPError) as exc:
                    urlopen(req_5, timeout=2)
                assert exc.value.code == 429
            finally:
                for s in streams:
                    s.close()

            # Wait briefly for disconnect cleanup
            deadline = monotonic() + 2.0
            while monotonic() < deadline and srv.mjpeg_stats()["total_active_clients"] > 0:
                sleep(0.05)
            assert srv.mjpeg_stats()["active_clients"]["cam1"] == 0
            assert srv.mjpeg_stats()["delivered_fps"]["cam1"] == 0.0

            # 7. Legacy /api/vision/status alias still works and exposes mjpeg + slots
            with _post("/api/vision/status", {}) as r:
                data = json.loads(r.read().decode("utf-8"))
                assert "slots" in data and "cam1" in data["slots"] and "cam2" in data["slots"]
                assert "mjpeg" in data

            # 8. Static UI checks: dual cameras, PatchCore advisory panel, no URL tokens, visibilitychange stream detach
            static_dir = ROOT / "tools" / "unified_hmi" / "static"
            html = (static_dir / "index.html").read_text(encoding="utf-8")
            app_js = (static_dir / "app.js").read_text(encoding="utf-8")
            assert 'id="cam1Frame"' in html and 'id="cam2Frame"' in html
            assert 'id="cam1YoloState"' in html
            assert 'id="cam1PatchcoreHeatmap"' in html
            assert "EXPERIMENTAL / PROVISIONAL" in html
            assert "QR ONLY" in html
            cam2_section = html.split('id="cam2Card"', 1)[1].split('id="ws-weighing"', 1)[0]
            assert "Patchcore" not in cam2_section and "cam2UseYolo" not in cam2_section
            # Fault banners sit outside collapsible Advanced drawers so collapsing never hides faults
            for slot in ("cam1", "cam2"):
                card_html = html.split(f'id="{slot}Card"', 1)[1].split(f'id="{slot}AdvDrawer"', 1)[0]
                assert f'id="{slot}FaultBanner"' in card_html
            # Canonical Hardware Profile card exists exactly once, inside ws-hardware
            hw_section = html.split('id="ws-hardware"', 1)[1].split('id="monitorDock"', 1)[0]
            for pid in (
                "applySavedProfileBtn",
                "exportProfileBtn",
                "importProfileBtn",
                "importProfileFile",
                "resetProfileBtn",
                "profileApplySummary",
                "profileStateTable",
            ):
                assert html.count(f'id="{pid}"') == 1, f"Expected single id={pid}"
                assert f'id="{pid}"' in hw_section, f"Expected id={pid} inside ws-hardware"
            # Honest Display FPS naming & no invented QR Destination field
            assert "Estimated Display FPS" in html
            assert "Destination" not in html.split('id="ws-vision"', 1)[1].split('id="ws-weighing"', 1)[0]
            assert "visibilitychange" in app_js
            assert "streamSessionExpiresAt" in app_js
            assert "/api/vision/stream-session" in app_js
            assert "__kiloVisionPresentationFps" in app_js
            assert "?token=" not in app_js and "X-HMI-Token" not in html
            vis_src = (ROOT / "tools" / "unified_hmi" / "vision_service.py").read_text(encoding="utf-8")
            assert "wait(0.15)" not in vis_src
            assert "1000.0 / max(self.infer_ms" not in vis_src
        finally:
            srv.shutdown()
            http_thread.join(timeout=1.0)


def test_camera_registry_endpoints_and_device_id_persistence(tmp_path, monkeypatch):
    srv = UnifiedHmiServer(
        port=0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=tmp_path / "state",
        start_background=False,
    )
    try:
        client = "cam-reg-client"
        sightings = [
            {
                "backend": "dshow",
                "index": 0,
                "name": "Integrated Camera",
                "device_path": r"\\?\usb#vid_5986&pid_217f#001#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
            },
            {
                "backend": "dshow",
                "index": 1,
                "name": "USB Macro Cam",
                "device_path": r"\\?\usb#vid_046d&pid_082d#002#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global",
            },
        ]
        srv.vision.camera_registry._enumerator = lambda: sightings
        srv.vision.camera_registry._prober = lambda idx, backend, timeout_s=2.5: {
            "ok": True,
            "busy": False,
            "backend": backend,
            "resolution": "1280x720",
            "default": {"width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG"},
            "supported_modes": [{"width": 1280, "height": 720, "fps": 30.0, "fourcc": "MJPG"}],
        }

        def fake_start(self, kind="synthetic", value=None, width=1280, height=720, fps=30, fourcc=None, backend=None):
            self.running = True
            self.source_kind = kind
            self.source_value = int(value) if value is not None else None
            self.resolution = f"{width}x{height}"
            self.negotiated_config = {"width": width, "height": height, "fps": fps, "fourcc": fourcc or "", "backend": backend or "dshow"}
            return self.status()

        for slot in srv.vision.slots.values():
            monkeypatch.setattr(slot, "start", fake_start.__get__(slot, type(slot)))

        reg = srv.dispatch_route("/api/vision/cameras/registry", client, {"refresh": True})
        assert len(reg["cameras"]) == 2
        usb_cam = reg["cameras"][1]

        # Reversed assignment: cam1 gets USB Macro Cam (index 1) via device_id
        st1 = srv.dispatch_route(
            "/api/vision/slots/start",
            client,
            {"slot": "cam1", "kind": "cam", "device_id": usb_cam["device_id"], "width": 1280, "height": 720, "fps": 30},
        )
        assert st1["device_id"] == usb_cam["device_id"]
        assert st1["source_value"] == 1
        saved = srv.profile_store.read_full_saved()["vision"]["cam1"]
        assert saved["device_id"] == usb_cam["device_id"]
        assert saved["device_name"] == "USB Macro Cam"
        assert saved["cam_index"] == 1

        # Async scan endpoint starts cleanly without probing active cam1
        scan_res = srv.dispatch_route("/api/vision/cameras/scan", client, {"probe_capabilities": True})
        assert scan_res["started"] is True
        for _ in range(50):
            cur = srv.dispatch_route("/api/vision/cameras/registry", client, {"refresh": False})
            if not cur["scan"]["in_progress"]:
                break
            sleep(0.02)
        assert cur["scan"]["in_progress"] is False
        assert cur["cameras"][0]["capabilities_probed"] is True
        assert cur["cameras"][1]["owner_slot"] == "cam1"
    finally:
        srv.server_close()


