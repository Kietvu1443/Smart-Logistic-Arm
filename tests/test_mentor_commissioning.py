import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from comms.mentor_session import ProtocolError, encode_waypoints, v3_frame
from tools import mentor_commissioning_gui as gui
from tools.mentor_commissioning_web import HmiServer, MENTOR_HOME, scenario_catalog, timed_waypoints


ROOT = Path(__file__).resolve().parents[1]
PHASE3 = ROOT / "firmware" / "old" / "mentor_control"
PHASE4 = ROOT / "firmware" / "old" / "mentor_commissioning"
SCENARIO = ROOT / "hardware" / "mentor" / "original" / "mentor" / "scenarios" / "zone5_pick_v2026-11-05.json"


@pytest.fixture(scope="module")
def compiler():
    executable = which("g++") or which("clang++")
    return [executable] if executable else [sys.executable, "-m", "ziglang", "c++"]


@pytest.fixture(scope="module")
def runner(compiler, tmp_path_factory):
    program = tmp_path_factory.mktemp("phase4a") / "mentor_commissioning.exe"
    sources = [PHASE4 / "phase3_primitives.cpp", PHASE4 / "commissioning.cpp",
               PHASE3 / "controller.cpp", PHASE3 / "scale.cpp", ROOT / "tests" / "mentor_commissioning.cpp"]
    result = subprocess.run(compiler + ["-std=c++11", "-O1", "-UNDEBUG", "-I", str(PHASE3), "-I", str(PHASE4),
                                       *map(str, sources), "-o", str(program)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return program


def test_native_safety(runner):
    run = subprocess.run([str(runner)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr
    assert "Phase 4A native safety checks passed" in run.stdout


def test_native_assertion_negative_control(runner):
    run = subprocess.run([str(runner), "--negative-control"], capture_output=True, text=True, timeout=15)
    assert run.returncode != 0
    assert "Phase 4A native assertion negative control" in run.stderr


@pytest.mark.parametrize("define", ["MENTOR_ENABLE_PHYSICAL_OUTPUTS", "MENTOR_COMMISSIONING_ENABLE_PHYSICAL_OUTPUTS"])
def test_output_enable_negative_controls(compiler, define):
    run = subprocess.run(compiler + ["-std=c++11", "-fsyntax-only", f"-D{define}", "-I", str(PHASE3),
                                    str(PHASE4 / "commissioning.cpp")], capture_output=True, text=True)
    assert run.returncode != 0
    assert "supports simulated" in run.stderr


def until(poll, predicate, timeout=4):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        poll()
        if predicate():
            return
        sleep(0.01)
    pytest.fail("Timed out waiting for commissioning simulator")


def test_native_simulator_schedule_and_restart_replay(runner):
    stationary = {"version": "2.0", "steps": [[90] * 6] * 30,
                  "commissioning_preview": {"duration_ms": 100, "delay_ms": 0}}
    payload = timed_waypoints(stationary)
    for attempt in range(2):
        link = gui.Simulator(runner)
        try:
            until(link.poll, lambda: link.state == "DISARMED")
            link.action("ARM")
            until(link.poll, lambda: link.state == "READY")
            if not attempt:
                old_session = link.session
                replay = v3_frame("COMMRUNT", old_session, "599", payload)
                link.action("RUNT", payload)
                until(link.poll, lambda: link.state == "RUNNING")
                # GUI supplies only the ordinary 200 ms heartbeat/status bursts.
                def complete():
                    assert not link.state.startswith("Fault"), link.state
                    return link.state == "READY"

                until(link.poll, complete, timeout=5)
            else:
                assert link.session != old_session
                link._write(replay)
                link.command("STATUS")
                previous = link.last_status
                until(link.poll, lambda: link.last_status > previous)
                assert link.state == "READY" and link.angles == [90] * 6
        finally:
            link.close()


def test_home_store_motion_stop_watchdog_and_recovery(runner, tmp_path):
    store = tmp_path / "scenarios.json"
    client = str(uuid4())
    target = [160, 90, 90, 90, 90, 90]

    def exercise(server, restart):
        def post(verb, body=None):
            return server.dispatch(verb, client, body if body is not None else {})

        def poll():
            post("poll")
            server.poll()

        def state(expected):
            until(poll, lambda: server.link.state == expected)

        assert post("get-home")["home"]["angles"] == (target if restart else MENTOR_HOME)
        post("connect")
        state("DISARMED")
        with pytest.raises(ProtocolError, match="requires a ready"):
            post("return-home")
        assert server.link.angles == [90] * 6
        post("arm")
        state("READY")
        assert server.link.angles == [90] * 6
        if restart:
            return

        with pytest.raises(ProtocolError):
            post("set-home", {"angles": [90, 90, 90, 90, 90, 49], "confirmed": True, "previous": None})
        with pytest.raises(ProtocolError, match="Confirm"):
            post("set-home", {"angles": target, "previous": None})
        assert post("set-home", {"angles": target, "confirmed": True, "previous": None})["home"]["saved"]
        with pytest.raises(ProtocolError, match="Confirm"):
            post("set-home", {"angles": [90] * 6, "confirmed": True, "previous": None})
        assert server.link.state == "READY" and server.link.angles == [90] * 6
        post("return-home")
        state("RUNNING")
        until(poll, lambda: 90 < server.link.angles[0] < target[0])
        with pytest.raises(ProtocolError, match="requires a ready"):
            post("return-home")
        post("stop")
        until(poll, lambda: "acknowledged" in server.link.state)
        post("connect")
        state("FAULT")
        assert server.link.fault == "STOP"
        with pytest.raises(ProtocolError, match="requires a ready"):
            post("return-home")
        stopped = server.link.angles
        post("reset")
        state("DISARMED")
        post("arm")
        state("READY")
        assert server.link.angles == stopped

        post("return-home")
        state("RUNNING")
        # No I/O is needed for the native watchdog to trip.
        sleep(1.15)
        post("connect")
        state("FAULT")
        assert server.link.fault == "WATCHDOG"
        with pytest.raises(ProtocolError, match="requires a ready"):
            post("return-home")

    for restart in (False, True):
        with HmiServer(0, lambda: gui.Simulator(runner), store) as server:
            exercise(server, restart)


def test_legacy_routes_use_builtin_timing_on_timed_controller(runner):
    steps = [[46 if i % 2 == 0 else 89, 90, 90, 90, 90, 90] for i in range(30)]
    scenarios = [json.loads(path.read_text(encoding="utf-8-sig")) for path in SCENARIO.parent.glob("*.json")]
    assert len(scenarios) == 8
    for scenario in [*scenarios, {"version": "2.0", "steps": steps}]:
        waypoints = scenario["steps"]
        result = subprocess.run([str(runner), "--legacy-check"], text=True, capture_output=True,
                                input=encode_waypoints(waypoints, gui.LIMITS) + "\n", timeout=5)
        target = ",".join(map(str, waypoints[-1]))
        assert result.returncode == 0, result.stderr
        assert f":READY:NONE:INHIBITED:{target}:IDLE:" in result.stdout
        client = str(uuid4())
        with HmiServer(0, lambda: gui.Simulator(runner)) as server:
            def poll():
                server.dispatch("poll", client, {})
                server.poll()

            server.dispatch("connect", client, {})
            until(poll, lambda: server.link.state == "DISARMED")
            server.dispatch("arm", client, {})
            until(poll, lambda: server.link.state == "READY")
            server.dispatch("run", client, {"scenario": scenario})
            until(poll, lambda: server.link.state == "RUNNING")
            assert server.link.timed_motion["delay_ms"] == 120


def test_gui_teaches_and_previews_with_native_simulator(runner, monkeypatch, tmp_path):
    def enabled(button):
        return str(button.cget("state")) == "normal"

    root = gui.tk.Tk()
    root.withdraw()
    sim = gui.Simulator(runner)
    try:
        window = gui.TeachingWindow(root, sim)
        assert not enabled(window.move)
        until(root.update, lambda: enabled(window.arm))
        assert sim.state == "DISARMED" and not enabled(window.move)
        with pytest.raises(ProtocolError):
            sim.action("RUNHOLD", "91,90,90,90,90,90")
        window.arm.invoke()
        until(root.update, lambda: enabled(window.move))
        window.targets[0].set("91")
        window.move.invoke()
        until(root.update, lambda: sim.angles[0] == 91 and enabled(window.capture))
        window.capture.invoke()
        assert window.document["steps"] == [[91, 90, 90, 90, 90, 90]]

        saved = tmp_path / "taught.json"
        monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **_: str(saved))
        window._save()
        assert gui.scenario_steps(json.loads(saved.read_text())) == window.document["steps"]
        monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_: str(SCENARIO))
        window._load()
        assert window.document == json.loads(SCENARIO.read_text(encoding="utf-8"))
        window._save()
        assert json.loads(saved.read_text()) == window.document
        until(root.update, lambda: enabled(window.preview))
        window.preview.invoke()
        until(root.update, lambda: sim.state == "RUNNING")
        window.stop.invoke()
        until(root.update, lambda: "acknowledged" in sim.state)
        assert not enabled(window.move)
        window.connect.invoke()
        until(root.update, lambda: enabled(window.reset))
        assert sim.fault == "STOP" and not enabled(window.preview)
        window.reset.invoke()
        until(root.update, lambda: enabled(window.arm))
        assert not enabled(window.move)
    finally:
        sim.close()
        root.destroy()


def test_scenario_validation_rejects_wrong_shape_and_limits():
    for step in ([90] * 5, [90] * 5 + [49], [90] * 5 + [True], 90):
        with pytest.raises(ProtocolError):
            gui.scenario_steps({"version": "2.0", "steps": [step]})


def test_server_scenario_catalog_validates_without_overwriting(tmp_path):
    path = tmp_path / "scenarios.json"
    browser = {
        "version": "2.0", "name": "Pickup", "target_color": None,
        "steps": [[93, 90, 90, 90, 90, 90]],
        "commissioning_preview": {"duration_ms": 400, "delay_ms": 300},
    }
    saved = scenario_catalog(path, "save", {"scenario": browser})["scenario"]
    payload = path.read_bytes()
    assert scenario_catalog(path, "list", {}) == [saved]
    with pytest.raises(ProtocolError, match="already exists"):
        scenario_catalog(path, "save", {"scenario": {**browser, "name": "pickup", "steps": [[90] * 6]}})
    with pytest.raises(ProtocolError, match="Invalid movement duration"):
        scenario_catalog(path, "save", {"scenario": {**browser, "commissioning_preview": {"delay_ms": -1}}})
    with pytest.raises(ProtocolError):
        scenario_catalog(path, "save", {"scenario": {**browser, "steps": [[90, 90]]}})
    assert path.read_bytes() == payload
    assert browser == {key: saved[key] for key in browser}
    renamed = scenario_catalog(path, "save", {"scenario": {**browser, "name": "Pickup A"}, "previous": saved})
    with pytest.raises(ProtocolError, match="changed"):
        scenario_catalog(path, "delete", {"previous": saved})
    assert json.loads(path.read_bytes()) == renamed["entries"]
    assert scenario_catalog(path, "delete", {"previous": renamed["scenario"]})["entries"] == []


def test_local_hmi_rejects_cross_origin_and_latches_on_browser_loss(runner):
    done = Event()
    with HmiServer(0, lambda: gui.Simulator(runner)) as server:
        def service():
            while not done.is_set():
                server.poll()
                server.handle_request()

        thread = Thread(target=service)
        thread.start()
        origin = f"http://{server.host}"
        owner, other = str(uuid4()), str(uuid4())

        def post(action, client=owner, site=origin):
            request = Request(f"{origin}/api/control/{action}", data=b"{}", headers={
                "Origin": site, "Content-Type": "application/json",
                "X-HMI-Token": server.token, "X-HMI-Client": client,
            })
            with urlopen(request, timeout=2) as response:
                return json.load(response)

        def state(expected, client=owner):
            until(lambda: sleep(0.05), lambda: post("poll", client)["state"] == expected)

        try:
            assert server.server_address[0] == "127.0.0.1"
            with pytest.raises(HTTPError, match="403"):
                post("connect", site="http://example.test")
            post("connect")
            state("DISARMED")
            with pytest.raises(HTTPError, match="409"):
                post("connect", other)
            post("arm")
            state("READY")
            sleep(2.1)
            assert not post("poll")["owns"]
            with pytest.raises(HTTPError, match="409"):
                post("arm")
            post("connect", other)
            state("FAULT", other)
            assert post("poll", other)["fault"] == "WATCHDOG"
            post("stop", other)
            until(lambda: sleep(0.05), lambda: "acknowledged" in post("poll", other)["state"])
        finally:
            done.set()
            thread.join(timeout=2)


def test_native_physical_teaching_safety(compiler, tmp_path):
    physical_dir = ROOT / "firmware" / "mentor_physical_teaching"
    program = tmp_path / "mentor_physical_teaching.exe"
    sources = [
        physical_dir / "phase3_primitives.cpp",
        physical_dir / "physical_teaching.cpp",
        PHASE3 / "controller.cpp",
        PHASE3 / "scale.cpp",
        ROOT / "tests" / "mentor_physical_teaching.cpp",
    ]
    compile_run = subprocess.run(
        compiler + ["-std=c++11", "-O1", "-UNDEBUG", "-I", str(PHASE3), "-I", str(physical_dir),
                    *map(str, sources), "-o", str(program)],
        capture_output=True, text=True,
    )
    assert compile_run.returncode == 0, compile_run.stderr
    run = subprocess.run([str(program)], capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr
    assert "Phase 4A physical teaching native safety checks passed" in run.stdout


def test_physical_gate_transition_pose_and_templates(runner, tmp_path):
    from tools.mentor_commissioning_web import NAMES, REQUIRED_PHYSICAL_CHECKS, SCENARIOS

    assert set(NAMES) == {"PICK_P1", "PICK_P2", "PICK_P3", "PLACE_A", "PLACE_B"}
    for name in ("PICK_P2", "PICK_P3"):
        doc = json.loads((SCENARIOS / f"{name}.json").read_text(encoding="utf-8"))
        assert doc["steps"] == [] and doc["commissioning_status"] == "unteached_template"

    store = tmp_path / "scenarios.json"
    client = str(uuid4())
    with HmiServer(0, lambda: gui.Simulator(runner), store, allow_physical=False) as server:
        server.dispatch("connect", client, {})
        until(lambda: (server.dispatch("poll", client, {}), server.poll()), lambda: server.link.state == "DISARMED")
        with pytest.raises(ProtocolError, match="--allow-physical"):
            server.dispatch("probe", client, {})

    with HmiServer(0, lambda: gui.Simulator(runner), store, allow_physical=True) as server:
        assert server.dispatch("get-transition", client, {})["transition"] == {"arm": "arm2", "angles": None, "saved": False}
        server.dispatch("connect", client, {})
        until(lambda: (server.dispatch("poll", client, {}), server.poll()), lambda: server.link.state == "DISARMED")
        pose = [95, 100, 150, 60, 82, 50]
        with pytest.raises(ProtocolError, match="Confirm"):
            server.dispatch("set-transition", client, {"angles": pose, "previous": None})
        saved = server.dispatch("set-transition", client, {"angles": pose, "confirmed": True, "previous": None})
        assert saved["transition"] == {"arm": "arm2", "angles": pose, "saved": True}

        checks = {k: True for k in REQUIRED_PHYSICAL_CHECKS}
        checks["no_estop_acknowledged"] = False
        with pytest.raises(ProtocolError, match="prerequisites"):
            server.dispatch("authorize-physical", client, {"mode": "single", "joint": 0, "checks": checks})

        ports_info = server.dispatch("ports", client, {})
        assert "ports" in ports_info and ports_info["serial_mode"] is False
        logs_resp = server.dispatch("logs", client, {"since_id": 0})
        assert any(entry["dir"] in ("TX", "RX", "SYS") for entry in logs_resp["logs"])
        server.dispatch("clear-logs", client, {})
        assert server.dispatch("logs", client, {"since_id": 0})["logs"] == []

        with pytest.raises(ProtocolError, match="Confirm"):
            server.dispatch("set-map", client, {"channels": [0, 1, 8, 3, 4, 5]})
        server.dispatch("set-map", client, {"channels": [0, 1, 8, 3, 4, 5], "confirmed_wiring": True})
        assert server.dispatch("get-map", client, {})["map"] == {"arm": "arm2", "channels": [0, 1, 8, 3, 4, 5], "saved": True}

        disc = server.dispatch("disconnect", client, {})
        assert disc["owns"] is False

    with HmiServer(0, lambda: gui.Simulator(runner), store, allow_physical=True) as server2:
        assert server2.dispatch("get-map", client, {})["map"] == {"arm": "arm2", "channels": [0, 1, 8, 3, 4, 5], "saved": True}
        hw = server2.dispatch("get-hardware", client, {})["hardware"]
        assert hw["saved"] is True and hw["valid"] is True and hw["config"]["channels"] == [0, 1, 8, 3, 4, 5]

        from tools.mentor_commissioning_web import hardware_config

        inv_port = hardware_config(server2.hw_store, current_port="COM99")
        assert inv_port["valid"] is False and "COM99" in inv_port["invalidated_reason"]
        inv_fw = hardware_config(server2.hw_store, current_port="simulator", current_firmware="C4 Legacy")
        assert inv_fw["valid"] is False and "Firmware changed" in inv_fw["invalidated_reason"]


def test_commissioning_link_poll_keeps_heartbeat_when_stale():
    link = gui.CommissioningLink()
    sent = []
    link._write = sent.append
    link.session = "a" * 32
    link.observed = monotonic() - 5.0
    link.last_poll = monotonic() - 1.0
    assert link.fresh is False
    link.poll(keepalive=True)
    assert any(b"COMMHB:" in frame for frame in sent)
    assert any(b"COMMSTATUS:" in frame for frame in sent)


def test_direct_gripper_mode_gating_and_sync(tmp_path):
    link = gui.CommissioningLink(allow_physical=True)
    sent = []
    link._write = sent.append
    link.session = "b" * 32
    link.verified = True
    link.state = "DISARMED"
    link.fault = "NONE"
    link.output_mode = "INHIBITED"
    link.timed_motion = {"phase": "IDLE", "waypoint": 0, "total": 0, "duration_ms": 0, "delay_ms": 0}
    link.observed = monotonic()

    # Boot pulse and runtime pulse/mode acks synchronize state
    link._accept("C4:BOOT:PULSE:CH5:500-2500us:102-512ticks")
    assert link.j5_pulse == {"min_us": 500, "max_us": 2500, "min_ticks": 102, "max_ticks": 512, "confirmed": True}
    link._accept("C4:PULSE:5:600:2400:123:492")
    assert link.j5_pulse == {"min_us": 600, "max_us": 2400, "min_ticks": 123, "max_ticks": 492, "confirmed": True}
    link._accept("C4:DIRECTGRIPPER:ON")
    assert link.direct_gripper is True
    link._accept("C4:DIRECTGRIPPER:OFF")
    assert link.direct_gripper is False

    # CommissioningLink.action gating: disarmed + inhibited + stationary only
    link.state = "READY"
    with pytest.raises(ProtocolError, match="state"):
        link.action("DIRECTGRIPPER", "ON")
    link.state = "DISARMED"
    link.output_mode = "PHYSICAL_SINGLE_5"
    with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
        link.action("DIRECTGRIPPER", "ON")
    link.output_mode = "INHIBITED"
    link.timed_motion["phase"] = "MOVING"
    with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
        link.action("DIRECTGRIPPER", "ON")
    link.timed_motion["phase"] = "IDLE"

    # Server dispatch gating & wire frame generation
    class FakeLink(gui.CommissioningLink):
        def __init__(self):
            super().__init__(allow_physical=True)
            self.port = "fake"
            self.session = "c" * 32
            self.verified = True
            self.state = "DISARMED"
            self.fault = "NONE"
            self.output_mode = "INHIBITED"
            self.timed_motion = {"phase": "IDLE", "waypoint": 0, "total": 0, "duration_ms": 0, "delay_ms": 0}
            self.observed = monotonic()
            self.angles = [90, 90, 90, 90, 90, 90]
            self.sent = []

        def alive(self):
            return True

        def close(self):
            pass

        def _write(self, frame):
            self.sent.append(frame)

    client = str(uuid4())
    store = tmp_path / "scenarios.json"
    with HmiServer(0, FakeLink, store, allow_physical=False) as blocked_srv:
        blocked_srv.owner, blocked_srv.last_seen = client, monotonic()
        with pytest.raises(ProtocolError, match="--allow-physical"):
            blocked_srv.dispatch("set-direct-gripper", client, {"mode": "direct"})

    with HmiServer(0, FakeLink, store, allow_physical=True) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        with pytest.raises(ProtocolError, match="scurve"):
            srv.dispatch("set-direct-gripper", client, {"mode": "invalid"})

        res = srv.dispatch("set-direct-gripper", client, {"mode": "direct"})
        assert any(b"V3:COMMDIRECTGRIPPER:" in f and f.endswith(b":ON\n") for f in srv.link.sent)
        assert "j5_pulse" in res and res["j5_pulse"]["min_us"] == 500 and res["j5_pulse"]["max_us"] == 2500

        srv.link.pending = None
        srv.link._accept("C4:DIRECTGRIPPER:ON")
        polled = srv.dispatch("poll", client, {})
        assert polled["direct_gripper"] is True

        srv.link.state = "READY"
        with pytest.raises(ProtocolError, match="disarmed, inhibited, and stationary"):
            srv.dispatch("set-direct-gripper", client, {"mode": "scurve"})

        srv.link.state = "DISARMED"
        srv.dispatch("set-direct-gripper", client, {"mode": "scurve"})
        assert any(b"V3:COMMDIRECTGRIPPER:" in f and f.endswith(b":OFF\n") for f in srv.link.sent)
        srv.link._accept("C4:BOOT:INHIBITED")
        assert srv.link.direct_gripper is False


def test_j5_calibration_mode_and_verification_gates(tmp_path):
    from tools.mentor_commissioning_web import REQUIRED_PHYSICAL_CHECKS, hardware_config

    link = gui.CommissioningLink(allow_physical=True)
    link._write = lambda _frame: None
    link.session = "d" * 32
    link.verified = True
    link.state = "DISARMED"
    link.fault = "NONE"
    link.output_mode = "INHIBITED"
    link.timed_motion = {"phase": "IDLE", "waypoint": 0, "total": 0, "duration_ms": 0, "delay_ms": 0}
    link.observed = monotonic()

    # C4:J5VERIFY, C4:POSE, C4:PULSE:5, C4:BOOT:INHIBITED state sync
    link._accept("C4:J5VERIFY:1:1")
    assert link.j5_limits_verified is True and link.j5_pose_verified is True
    link._accept("C4:POSE:90,90,90,90,90,90")
    assert link.pose_seeded == [90, 90, 90, 90, 90, 90] and link.j5_pose_verified is False
    link._accept("C4:J5VERIFY:1:1")
    link._accept("C4:PULSE:5:500:2500:102:512")
    assert link.j5_limits_verified is False and link.j5_pose_verified is False
    link._accept("C4:J5VERIFY:1:1")
    link._accept("C4:BOOT:INHIBITED")
    assert link.j5_limits_verified is False and link.j5_pose_verified is False

    # PHYSICAL_CALIBRATE_5 rejected unless allow_physical=True
    virtual_link = gui.CommissioningLink(allow_physical=False)
    virtual_link.session = "e" * 32
    virtual_link.sequence = 5
    virtual_link._accept("C4:STATUS:" + virtual_link.session + ":1:READY:NONE:PHYSICAL_CALIBRATE_5:90,90,90,90,90,90:IDLE:0:0:0:0:GUARDED")
    assert virtual_link.verified is False and virtual_link.state == "Output inhibition unconfirmed"

    class FakeCalibrationLink(gui.CommissioningLink):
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
            self.observed = monotonic()
            self.angles = [90, 90, 90, 90, 90, 90]
            self.sent = []

        def alive(self):
            return True

        def close(self):
            pass

        def _write(self, frame):
            self.sent.append(frame)

    client = str(uuid4())
    store = tmp_path / "scenarios.json"
    checks = {k: True for k in REQUIRED_PHYSICAL_CHECKS}
    with HmiServer(0, FakeCalibrationLink, store, allow_physical=True) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        srv.dispatch("set-map", client, {"channels": [0, 1, 2, 3, 4, 5], "confirmed_wiring": True})
        srv.link.pending = None

        # set-limits marks accepted config as unverified
        res = srv.dispatch("set-limits", client, {"limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [65, 115]]})
        assert res["j5_limits_status"] == "accepted_unverified"
        assert hardware_config(srv.hw_store)["config"]["j5_limits_verified"] is False
        srv.link.pending = None

        # Unverified J5 blocks FULL and SINGLE,5 while allowing SINGLE,0
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch("authorize-physical", client, {"mode": "full", "checks": checks})
        with pytest.raises(ProtocolError, match="Verify J5"):
            srv.dispatch("authorize-physical", client, {"mode": "single", "joint": 5, "checks": checks})
        srv.dispatch("authorize-physical", client, {"mode": "single", "joint": 0, "checks": checks})
        assert any(b"V3:COMMAUTH:" in f and b":SINGLE,0\n" in f for f in srv.link.sent)
        srv.link.pending = None

        # Calibration mode requires acknowledgement, works unverified, and enforces 1-2 deg J5-only jogs
        with pytest.raises(ProtocolError, match="acknowledge"):
            srv.dispatch("authorize-physical", client, {"mode": "calibrate_j5", "checks": checks})
        srv.dispatch("authorize-physical", client, {"mode": "calibrate_j5", "checks": checks, "calibration_acknowledged": True})
        assert any(b"V3:COMMAUTH:" in f and b":CALIBRATE,5\n" in f for f in srv.link.sent)
        srv.link.pending = None
        srv.link.state = "READY"
        srv.link.output_mode = "PHYSICAL_CALIBRATE_5"

        for bad_steps in (
            [[90, 90, 90, 90, 90, 90]],
            [[90, 90, 90, 90, 90, 93]],
            [[91, 90, 90, 90, 90, 91]],
            [[90, 90, 90, 90, 90, 91], [90, 90, 90, 90, 90, 92]],
        ):
            with pytest.raises(ProtocolError):
                srv.dispatch("run", client, {"scenario": {"version": "2.0", "steps": bad_steps}})

        srv.dispatch("run", client, {"scenario": {"version": "2.0", "steps": [[90, 90, 90, 90, 90, 92]]}})
        assert any(b"V3:COMMRUNHOLD:" in f for f in srv.link.sent)
        srv.link.pending = None
        srv.dispatch("run-timed", client, {"scenario": {
            "version": "2.0", "steps": [[90, 90, 90, 90, 90, 92]],
            "commissioning_waypoints": [{"duration_ms": 400, "delay_ms": 0}],
        }})
        assert any(b"V3:COMMRUNT:" in f for f in srv.link.sent)
        srv.link.pending = None

        # Verify limits & pose while disarmed, then FULL succeeds
        srv.link.state = "DISARMED"
        srv.link.output_mode = "INHIBITED"
        with pytest.raises(ProtocolError, match="Confirm"):
            srv.dispatch("verify-j5-limits", client, {"min_angle": 65, "max_angle": 115, "min_us": 500, "max_us": 2500})
        srv.dispatch("verify-j5-limits", client, {
            "min_angle": 65, "max_angle": 115, "min_us": 500, "max_us": 2500, "confirmed_mechanical_limits": True,
        })
        assert any(b"V3:COMMVERIFYGRIPPERLIMITS:" in f and b":65,115,500,2500\n" in f for f in srv.link.sent)
        srv.link.pending = None
        srv.link._accept("C4:J5VERIFY:1:0")

        with pytest.raises(ProtocolError, match="confirm"):
            srv.dispatch("verify-j5-pose", client, {"angle": 90})
        srv.dispatch("verify-j5-pose", client, {"angle": 90, "confirmed_physical_j5_pose": True})
        assert any(b"V3:COMMVERIFYGRIPPERPOSE:" in f and b":90\n" in f for f in srv.link.sent)
        srv.link.pending = None
        srv.link._accept("C4:J5VERIFY:1:1")

        srv.dispatch("authorize-physical", client, {"mode": "full", "checks": checks})
        assert any(b"V3:COMMAUTH:" in f and b":FULL\n" in f for f in srv.link.sent)

    # Static UI check: J5 uses 1-2 deg nudges only; J0-J4 keep 1/5 deg; calibration & verify controls exist
    html = (ROOT / "tools" / "mentor_hmi" / "robot_control.html").read_text(encoding="utf-8")
    assert 'data-nudge-joint="5" data-nudge-delta="-2"' in html
    assert 'data-nudge-joint="5" data-nudge-delta="2"' in html
    assert 'data-nudge-joint="5" data-nudge-delta="-5"' not in html
    assert 'data-nudge-joint="5" data-nudge-delta="5"' not in html
    assert 'data-nudge-joint="0" data-nudge-delta="-5"' in html
    for elem_id in ("authCalibrateJ5", "verifyJ5Limits", "verifyJ5Pose"):
        assert f'id="{elem_id}"' in html

