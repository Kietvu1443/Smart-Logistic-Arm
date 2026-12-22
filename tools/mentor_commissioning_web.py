"""Local Mentor Web HMI for the existing output-inhibited commissioning target."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import compare_digest, token_hex
from tempfile import NamedTemporaryFile
from threading import Event, RLock, Thread
from time import monotonic

from comms.mentor_session import ProtocolError, encode_waypoints
from tools.mentor_commissioning_gui import BoardLink, LIMITS, Simulator, scenario_steps


SUPPORTED_BAUDRATES = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
PHYSICAL_DEFAULT_LIMITS = [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [70, 105]]
CALIBRATE_J5_MAX_DELTA_DEG = 180


def list_com_ports():
    try:
        from serial.tools import list_ports

        ports = []
        for p in sorted(list_ports.comports(), key=lambda item: item.device):
            hwid = p.hwid or ""
            ports.append({
                "device": p.device,
                "description": p.description or p.device,
                "hwid": hwid,
                "is_esp32_native_usb": "303A" in hwid.upper(),
            })
        return ports
    except Exception:
        return []


ASSETS = Path(__file__).with_name("mentor_hmi")
SCENARIOS = Path(__file__).resolve().parents[1] / "hardware" / "mentor" / "commissioning"
NAMES = ("PICK_P1", "PICK_P2", "PICK_P3", "PLACE_A", "PLACE_B")
LEASE_SECONDS = 0.8
IDLE_LEASE_SECONDS = 15.0
SERIAL_SESSION_TIMEOUT = 15.0
STORE = SCENARIOS.parents[2] / ".mentor-hmi" / "scenarios.json"
MAX_SCENARIO_BYTES = 8192
DEFAULT_TIMING = {"duration_ms": 1000, "delay_ms": 120}
ACTIVE_ARM = "arm2"
MENTOR_HOME = [95, 90, 180, 54, 82, 50]
REQUIRED_PHYSICAL_CHECKS = (
    "power_isolation_verified",
    "power_loss_protection_verified",
    "no_estop_acknowledged",
    "arm1_conveyor_isolated",
    "unloaded_clear_workspace",
)


def has_custom_timing(document):
    return "commissioning_preview" in document or "commissioning_waypoints" in document


def waypoint_settings(document, steps):
    def valid(timing):
        return isinstance(timing, dict) and all(
            type(timing.get(key)) is int and lower <= timing[key] <= 10000
            for key, lower in (("duration_ms", 100), ("delay_ms", 0))
        )

    timing = document.get("commissioning_preview", DEFAULT_TIMING)
    timings = document.get("commissioning_waypoints", [timing] * len(steps))
    if (not valid(timing) or not isinstance(timings, list) or len(timings) != len(steps)
            or not all(map(valid, timings))):
        raise ProtocolError("Invalid movement duration or waypoint delay.")
    return timings


def timed_waypoints(document):
    steps = scenario_steps(document)
    timings = waypoint_settings(document, steps)
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

    def encode(value, width):
        return "".join(digits[value // (36 ** index) % 36] for index in reversed(range(width)))

    return "".join("".join(encode(angle, 2) for angle in step)
                   + encode(timing["duration_ms"], 3) + encode(timing["delay_ms"], 3)
                   for step, timing in zip(steps, timings))


def stored_scenario(document):
    steps = scenario_steps(document)
    name = document.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or name != name.strip():
        raise ProtocolError("Enter a scenario name of 1–80 characters.")
    waypoint_settings(document, steps)
    scenario = {**document, "target_color": None, "commissioning_status": "virtual_only_unverified"}
    if len(json.dumps(scenario, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_SCENARIO_BYTES:
        raise ProtocolError("Scenario exceeds 8 KiB.")
    return scenario


@contextmanager
def catalog_lock(path):
    # Hold a nonblocking OS lock across the read/modify/replace, including across HMI processes.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def replace_json(path, value):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file, indent=2, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def home_pose(path, body=None):
    def read():
        try:
            with path.open(encoding="utf-8") as file:
                poses = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(poses, dict) or set(poses) - {"arm1", "arm2"}:
            raise ProtocolError("Invalid server Home pose storage.")
        if ACTIVE_ARM in poses:
            if not isinstance(poses[ACTIVE_ARM], list):
                raise ProtocolError("Invalid saved Arm 2 Home pose.")
            encode_waypoints([poses[ACTIVE_ARM]], LIMITS)
        return poses

    if body is None:
        saved = read().get(ACTIVE_ARM)
    else:
        angles = body.get("angles")
        if not isinstance(angles, list):
            raise ProtocolError("Expected six Home joint angles.")
        encode_waypoints([angles], LIMITS)
        with catalog_lock(path):
            poses = read()
            if body.get("confirmed") is not True or "previous" not in body or body["previous"] != poses.get(ACTIVE_ARM):
                raise ProtocolError("Confirm the current Arm 2 Home pose before replacing it.")
            poses[ACTIVE_ARM] = saved = angles
            replace_json(path, poses)
    return {"arm": ACTIVE_ARM, "angles": MENTOR_HOME if saved is None else saved, "saved": saved is not None}


def transition_pose(path, body=None):
    def read():
        try:
            with path.open(encoding="utf-8") as file:
                poses = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(poses, dict) or set(poses) - {"arm1", "arm2"}:
            raise ProtocolError("Invalid server transition pose storage.")
        if ACTIVE_ARM in poses:
            if not isinstance(poses[ACTIVE_ARM], list):
                raise ProtocolError("Invalid saved Arm 2 transition pose.")
            encode_waypoints([poses[ACTIVE_ARM]], LIMITS)
        return poses

    if body is None:
        saved = read().get(ACTIVE_ARM)
    else:
        angles = body.get("angles")
        if not isinstance(angles, list):
            raise ProtocolError("Expected six transition joint angles.")
        encode_waypoints([angles], LIMITS)
        with catalog_lock(path):
            poses = read()
            if body.get("confirmed") is not True or "previous" not in body or body["previous"] != poses.get(ACTIVE_ARM):
                raise ProtocolError("Confirm the current Arm 2 transition pose before replacing it.")
            poses[ACTIVE_ARM] = saved = angles
            replace_json(path, poses)
    return {"arm": ACTIVE_ARM, "angles": saved, "saved": saved is not None}


def saved_channel_map(path, channels=None):
    def read():
        try:
            with path.open(encoding="utf-8") as file:
                maps = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(maps, dict) or set(maps) - {"arm1", "arm2"}:
            raise ProtocolError("Invalid server PCA9685 channel map storage.")
        if ACTIVE_ARM in maps:
            entry = maps[ACTIVE_ARM]
            if (not isinstance(entry, list) or len(entry) != 6
                    or any(type(ch) is not int or not 0 <= ch <= 15 for ch in entry)
                    or len(set(entry)) != 6):
                raise ProtocolError("Invalid saved Arm 2 PCA9685 channel map.")
        return maps

    if channels is None:
        saved = read().get(ACTIVE_ARM)
    else:
        if (not isinstance(channels, list) or len(channels) != 6
                or any(type(ch) is not int or not 0 <= ch <= 15 for ch in channels)
                or len(set(channels)) != 6):
            raise ProtocolError("Expected six unique PCA9685 channels in 0..15.")
        with catalog_lock(path):
            maps = read()
            maps[ACTIVE_ARM] = saved = list(channels)
            replace_json(path, maps)
    return {"arm": ACTIVE_ARM, "channels": saved, "saved": saved is not None}


def hardware_config(path, update=None, current_port=None, current_firmware=None):
    def read():
        try:
            with path.open(encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or set(data) - {"arm1", "arm2"}:
            raise ProtocolError("Invalid server hardware config storage.")
        return data

    if update is not None:
        with catalog_lock(path):
            data = read()
            existing = data.get(ACTIVE_ARM) or {}
            merged = {**existing, **update}
            data[ACTIVE_ARM] = merged
            replace_json(path, data)
            saved = merged
    else:
        saved = read().get(ACTIVE_ARM)

    if not saved:
        return {"arm": ACTIVE_ARM, "saved": False, "valid": False, "invalidated_reason": None, "config": None}
    reason = None
    if current_port and saved.get("port") and saved["port"] != current_port:
        reason = f"COM port changed ({saved['port']} -> {current_port})"
    elif current_firmware and saved.get("firmware") and saved["firmware"] != current_firmware:
        reason = f"Firmware changed ({saved['firmware']} -> {current_firmware})"
    return {
        "arm": ACTIVE_ARM,
        "saved": True,
        "valid": reason is None,
        "invalidated_reason": reason,
        "config": saved,
    }


def scenario_catalog(path, operation, body):
    def read():
        try:
            with path.open(encoding="utf-8") as file:
                entries = json.load(file)
        except FileNotFoundError:
            return []
        if not isinstance(entries, list):
            raise ProtocolError("The server scenario catalog must contain a JSON array.")
        return [stored_scenario(entry) for entry in entries]

    if operation == "list":
        return read()
    if operation not in ("save", "delete"):
        raise ProtocolError("Unknown scenario operation.")
    previous = body.get("previous")
    if previous is not None:
        previous = stored_scenario(previous)
    replacement = stored_scenario(body.get("scenario")) if operation == "save" else None
    if replacement is None and previous is None:
        raise ProtocolError("Select a saved scenario before deleting it.")
    with catalog_lock(path):
        entries = read()
        if previous is not None:
            if previous not in entries:
                raise ProtocolError("The saved scenario changed. Reopen it before editing or deleting.")
            index = entries.index(previous)
            entries.pop(index)
        else:
            index = len(entries)
        if replacement is not None:
            if any(entry["name"].casefold() == replacement["name"].casefold() for entry in entries):
                raise ProtocolError("A server scenario with that name already exists.")
            entries.insert(index, replacement)
        replace_json(path, entries)
    return {"entries": entries, "scenario": replacement}


class HmiServer(ThreadingHTTPServer):
    timeout = 0.04
    daemon_threads = True

    def __init__(self, port, link_factory, scenario_store=STORE, allow_physical=False,
                 serial_port=None, baudrate=115200, start_background=False):
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.token = token_hex(32)
        self.owner = None
        self.last_seen = float("-inf")
        self.error = ""
        self.scenario_store = scenario_store
        self.home_store = scenario_store.with_name(f"{scenario_store.stem}.home.json")
        self.transition_store = scenario_store.with_name(f"{scenario_store.stem}.transition.json")
        self.map_store = scenario_store.with_name(f"{scenario_store.stem}.pcamap.json")
        self.hw_store = scenario_store.with_name(f"{scenario_store.stem}.hardware.json")
        self.allow_physical = bool(allow_physical)
        self.serial_mode = serial_port is not None
        self.port_name = serial_port
        self.baudrate = int(baudrate)
        self.joint_limits = [list(pair) for pair in (PHYSICAL_DEFAULT_LIMITS if self.allow_physical else LIMITS)]
        if self.allow_physical:
            saved_hw = hardware_config(self.hw_store)
            if saved_hw["saved"] and saved_hw["valid"] and saved_hw["config"] and saved_hw["config"].get("limits"):
                self.joint_limits = [list(pair) for pair in saved_hw["config"]["limits"]]
        self._auto_probe_attempted = False
        self._auto_map_attempted = False
        self._auto_limits_attempted = False
        self._lock = RLock()
        self._stop_event = Event()
        self._poll_thread = None
        self.link = None
        try:
            self.link = link_factory()
            self.link.auto_connect = False
            if start_background:
                self.start_background_poller()
        except BaseException:
            self.server_close()
            raise

    def start_background_poller(self):
        if self._poll_thread is not None:
            return

        def run():
            while not self._stop_event.wait(0.025):
                self.poll()

        self._poll_thread = Thread(target=run, daemon=True)
        self._poll_thread.start()

    def owns(self, client):
        if self.owner != client:
            return False
        if self.serial_mode:
            return monotonic() - self.last_seen < SERIAL_SESSION_TIMEOUT
        idle = self.link is not None and self.link.alive() and self.link.state == "DISARMED"
        lease = IDLE_LEASE_SECONDS if idle else LEASE_SECONDS
        return monotonic() - self.last_seen < lease

    def _auto_prepare_physical(self):
        if (not self.serial_mode or not self.allow_physical or self.link is None
                or not self.link.alive() or not self.link.verified or not self.link.fresh
                or self.link.state != "DISARMED" or self.link.pending is not None
                or self.link.fault != "NONE"):
            return
        if self.link.probe_result is None and not self._auto_probe_attempted:
            self._auto_probe_attempted = True
            self.link.action("PROBE")
            return
        if (self.link.probe_result and self.link.probe_result.get("ok")
                and self.link.channel_map is None and not self._auto_map_attempted):
            self._auto_map_attempted = True
            hw = hardware_config(self.hw_store, current_port=self.port_name, current_firmware=self.link.firmware_id)
            if hw["saved"] and hw["valid"] and hw["config"] and hw["config"].get("channels"):
                self.link.action("SETMAP", ",".join(map(str, hw["config"]["channels"])))
                return
        if (self.link.probe_result and self.link.probe_result.get("ok")
                and self.link.channel_map is not None and not self._auto_limits_attempted
                and self.link.angles is not None):
            self._auto_limits_attempted = True
            self.link.action("SETLIMITS", ",".join(str(v) for pair in self.joint_limits for v in pair))

    @staticmethod
    def _require_disarmed_inhibited_stationary(link, message):
        if (not link.alive() or not link.verified or not link.fresh
                or link.state != "DISARMED" or link.fault != "NONE"
                or link.output_mode not in (None, "INHIBITED")
                or (link.timed_motion is not None and link.timed_motion.get("phase") != "IDLE")):
            raise ProtocolError(message)

    def poll(self):
        with self._lock:
            if self.link is None or not self.link.alive():
                return
            try:
                self.link.poll(keepalive=self.owns(self.owner))
                self._auto_prepare_physical()
            except (ValueError, OSError) as error:
                self.error = str(error)

    def dispatch(self, operation, client, body):
      with self._lock:
        link = self.link
        if operation == "ports":
            return {
                "ports": list_com_ports(),
                "active_port": self.port_name,
                "active_baudrate": self.baudrate,
                "serial_mode": self.serial_mode,
            }
        if operation == "logs":
            since_id = body.get("since_id", 0)
            if type(since_id) is not int or since_id < 0:
                since_id = 0
            return {"logs": link.recent_logs(since_id) if link is not None else []}
        if operation == "clear-logs":
            if link is not None:
                link.clear_logs()
            return {"ok": True}
        if operation == "get-home":
            return {"home": home_pose(self.home_store)}
        if operation == "get-transition":
            return {"transition": transition_pose(self.transition_store)}
        if operation == "get-map":
            return {"map": saved_channel_map(self.map_store)}
        if operation == "get-hardware":
            active_port = self.port_name if self.serial_mode else (link.port if link else None)
            active_fw = link.firmware_id if (link is not None and link.alive() and link.verified) else None
            return {"hardware": hardware_config(self.hw_store, current_port=active_port, current_firmware=active_fw)}
        if operation == "stop":
            if link is None:
                raise ProtocolError("No commissioning target is connected.")
            link.stop()
        elif operation == "connect":
            if self.owner != client and self.owns(self.owner):
                raise ProtocolError("Another browser tab owns the commissioning controls.")
            if self.serial_mode:
                req_port = body.get("port") or self.port_name
                req_baud = body.get("baudrate", self.baudrate)
                if not isinstance(req_port, str) or not req_port.strip():
                    raise ProtocolError("Select a valid COM port.")
                if type(req_baud) is not int or req_baud not in SUPPORTED_BAUDRATES:
                    raise ProtocolError("Select a valid baud rate.")
                req_port = req_port.strip()
                if link is None or not link.alive() or req_port != self.port_name or req_baud != self.baudrate:
                    if link is not None and link.alive():
                        try:
                            if link.verified and link.state in ("READY", "RUNNING"):
                                link.stop()
                        finally:
                            link.close()
                    link = BoardLink(req_port, allow_physical=self.allow_physical, baudrate=req_baud)
                    link.auto_connect = False
                    self.link = link
                    self.port_name = req_port
                    self.baudrate = req_baud
            if link is None:
                raise ProtocolError("No commissioning target available.")
            self._auto_probe_attempted = False
            self._auto_map_attempted = False
            self._auto_limits_attempted = False
            link.connect()
            self.owner, self.last_seen = client, monotonic()
            self.error = ""
        elif operation == "disconnect":
            if not self.owns(client):
                raise ProtocolError("Connect this tab before disconnecting.")
            if link is not None and link.alive():
                try:
                    if link.verified and link.state in ("READY", "RUNNING"):
                        link.stop()
                    if self.serial_mode:
                        link.log("INFO", "SYS", f"Disconnected from {self.port_name}")
                finally:
                    if self.serial_mode:
                        link.close()
            self.owner = None
            self.last_seen = float("-inf")
        elif operation == "poll":
            if self.owns(client):
                self.last_seen = monotonic()
        else:
            if not self.owns(client):
                raise ProtocolError("Connect this tab before issuing a virtual command.")
            if link is None:
                raise ProtocolError("No commissioning target is connected.")
            if operation in ("arm", "reset"):
                link.action(operation.upper())
            elif operation in ("run", "run-timed"):
                scenario = body.get("scenario")
                if self.allow_physical and link.output_mode == "PHYSICAL_CALIBRATE_5":
                    if not isinstance(scenario, dict) or scenario.get("version") != "2.0":
                        raise ProtocolError("Expected a valid v2 calibration jog scenario.")
                    steps = scenario.get("steps")
                    if not isinstance(steps, list) or len(steps) != 1:
                        raise ProtocolError("J5 Calibration Mode allows single-step 1–2° diagnostic jogs only.")
                    active_limits = tuple(tuple(pair) for pair in self.joint_limits)
                    encode_waypoints(steps, active_limits)
                    if link.angles is None:
                        raise ProtocolError("Wait for fresh controller angles before jogging J5.")
                    if steps[0][:5] != link.angles[:5]:
                        raise ProtocolError("J5 Calibration Mode locks J0–J4; only J5 may move.")
                    delta = abs(steps[0][5] - link.angles[5])
                    if not 1 <= delta <= CALIBRATE_J5_MAX_DELTA_DEG:
                        raise ProtocolError("J5 Calibration Mode allows 1–2° diagnostic jogs only.")
                    if has_custom_timing(scenario):
                        if not link.fresh or link.timed_motion is None:
                            raise ProtocolError("This controller supports built-in timing only. Custom timing is available in browser preview.")
                        timings = waypoint_settings(scenario, steps)
                        digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                        def enc(value, width):
                            return "".join(digits[value // (36 ** index) % 36] for index in reversed(range(width)))
                        payload = "".join(enc(angle, 2) for angle in steps[0]) + enc(timings[0]["duration_ms"], 3) + enc(timings[0]["delay_ms"], 3)
                        link.action("RUNT", payload)
                    else:
                        link.action("RUNHOLD", encode_waypoints(steps, active_limits))
                else:
                    if self.allow_physical and isinstance(scenario, dict) and scenario.get("version") == "2.0" and isinstance(scenario.get("steps"), list) and len(scenario["steps"]) == 1:
                        active_limits = tuple(tuple(pair) for pair in self.joint_limits)
                        steps = scenario["steps"]
                        encode_waypoints(steps, active_limits)
                    else:
                        steps = scenario_steps(scenario)
                        active_limits = LIMITS
                    if has_custom_timing(scenario):
                        if not link.fresh or link.timed_motion is None:
                            raise ProtocolError("This controller supports built-in timing only. Custom timing is available in browser preview.")
                        if active_limits is LIMITS:
                            link.action("RUNT", timed_waypoints(scenario))
                        else:
                            timings = waypoint_settings(scenario, steps)
                            digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                            def enc(value, width):
                                return "".join(digits[value // (36 ** index) % 36] for index in reversed(range(width)))
                            payload = "".join("".join(enc(angle, 2) for angle in step) + enc(t["duration_ms"], 3) + enc(t["delay_ms"], 3) for step, t in zip(steps, timings))
                            link.action("RUNT", payload)
                    else:
                        link.action("RUNHOLD", encode_waypoints(steps, active_limits))
            elif operation in ("return-home", "set-home"):
                if (not link.alive() or not link.verified or not link.fresh or not link.guarded_motion
                        or link.state != "READY" or link.pending is not None or link.angles is None):
                    raise ProtocolError("Home requires a ready, output-inhibited controller with guarded motion.")
                if operation == "set-home":
                    return {"home": home_pose(self.home_store, body)}
                pose = home_pose(self.home_store)
                link.action("RUNT", timed_waypoints({"version": "2.0", "steps": [pose["angles"]]}))
            elif operation == "set-transition":
                return {"transition": transition_pose(self.transition_store, body)}
            elif operation in ("probe", "set-map", "set-pose", "set-limits", "set-pulse", "verify-j5-limits", "verify-j5-pose", "set-direct-gripper", "authorize-physical", "inhibit", "read-pwm"):
                if not self.allow_physical:
                    raise ProtocolError("Physical teaching mode requires starting the HMI with --allow-physical.")
                if operation == "probe":
                    link.action("PROBE")
                elif operation == "read-pwm":
                    ch = body.get("channel")
                    if type(ch) is not int or not 0 <= ch <= 15:
                        raise ProtocolError("Select a PCA9685 channel 0..15.")
                    link.action("READPWM", str(ch))
                elif operation == "set-map":
                    if body.get("confirmed_wiring") is not True:
                        raise ProtocolError("Confirm the PCA9685 channels against the actual physical wiring before applying.")
                    channels = body.get("channels")
                    saved_channel_map(self.map_store, channels)
                    link.action("SETMAP", ",".join(map(str, channels)))
                    hardware_config(self.hw_store, update={
                        "channels": list(channels),
                        "limits": self.joint_limits,
                        "j5_limits_verified": False,
                        "port": self.port_name if self.serial_mode else (link.port if link else None),
                        "firmware": link.firmware_id if link.verified else None,
                    })
                elif operation == "set-pose":
                    self._require_disarmed_inhibited_stationary(link, "Resting pose can only be seeded while disarmed, inhibited, and stationary.")
                    angles = body.get("angles")
                    if not isinstance(angles, list):
                        raise ProtocolError("Expected six initial joint angles.")
                    encode_waypoints([angles], tuple(tuple(pair) for pair in self.joint_limits))
                    link.action("SETPOSE", ",".join(map(str, angles)))
                elif operation == "set-limits":
                    self._require_disarmed_inhibited_stationary(link, "Joint limits can only be changed while disarmed, inhibited, and stationary.")
                    limits = body.get("limits")
                    if (not isinstance(limits, list) or len(limits) != 6
                            or any(not isinstance(pair, list) or len(pair) != 2
                                   or type(pair[0]) is not int or type(pair[1]) is not int
                                   or not 0 <= pair[0] <= pair[1] <= 180 for pair in limits)):
                        raise ProtocolError("Expected six [min, max] integer joint limits in 0..180.")
                    link.action("SETLIMITS", ",".join(str(v) for pair in limits for v in pair))
                    self.joint_limits = [list(pair) for pair in limits]
                    existing_hw = hardware_config(self.hw_store)
                    if existing_hw["saved"]:
                        hardware_config(self.hw_store, update={"limits": self.joint_limits, "j5_limits_verified": False})
                elif operation == "set-pulse":
                    self._require_disarmed_inhibited_stationary(link, "Pulse range can only be changed while disarmed, inhibited, and stationary.")
                    joint = body.get("joint")
                    min_us = body.get("min_us")
                    max_us = body.get("max_us")
                    if (type(joint) is not int or not 0 <= joint <= 5
                            or type(min_us) is not int or type(max_us) is not int
                            or not 400 <= min_us < max_us <= 2600):
                        raise ProtocolError("Expected joint 0..5 and integer pulse bounds 400 <= min_us < max_us <= 2600.")
                    link.action("SETPULSE", f"{joint},{min_us},{max_us}")
                    if joint == 5 and hardware_config(self.hw_store)["saved"]:
                        hardware_config(self.hw_store, update={"j5_limits_verified": False})
                elif operation == "verify-j5-limits":
                    self._require_disarmed_inhibited_stationary(link, "J5 mechanical limits can only be verified while disarmed, inhibited, and stationary.")
                    if body.get("confirmed_mechanical_limits") is not True:
                        raise ProtocolError("Confirm that J5 mechanical open/close limits were physically verified.")
                    if not (link.probe_result and link.probe_result.get("ok") and link.channel_map is not None):
                        raise ProtocolError("Complete I2C probe and PCA9685 channel mapping before verifying J5 limits.")
                    lo, hi = self.joint_limits[5]
                    min_us, max_us = link.j5_pulse["min_us"], link.j5_pulse["max_us"]
                    if (body.get("min_angle") != lo or body.get("max_angle") != hi
                            or body.get("min_us") != min_us or body.get("max_us") != max_us):
                        raise ProtocolError("J5 limit verification parameters do not match active limits and pulse range.")
                    link.action("VERIFYGRIPPERLIMITS", f"{lo},{hi},{min_us},{max_us}")
                    if hardware_config(self.hw_store)["saved"]:
                        hardware_config(self.hw_store, update={
                            "j5_limits_verified": True,
                            "j5_verified_limits": [lo, hi],
                            "j5_verified_pulse": [min_us, max_us],
                        })
                elif operation == "verify-j5-pose":
                    self._require_disarmed_inhibited_stationary(link, "J5 physical position can only be verified while disarmed, inhibited, and stationary.")
                    if body.get("confirmed_physical_j5_pose") is not True:
                        raise ProtocolError("Explicitly confirm that physical J5 matches the seeded resting angle.")
                    if link.pose_seeded is None or len(link.pose_seeded) != 6:
                        raise ProtocolError("Seed the resting pose before confirming the physical J5 position.")
                    angle = body.get("angle")
                    if type(angle) is not int or angle != link.pose_seeded[5]:
                        raise ProtocolError("Physical J5 confirmation angle must match the seeded J5 angle.")
                    link.action("VERIFYGRIPPERPOSE", str(angle))
                elif operation == "set-direct-gripper":
                    mode = body.get("mode")
                    if mode not in ("scurve", "direct"):
                        raise ProtocolError("Select J5 motion mode 'scurve' or 'direct'.")
                    self._require_disarmed_inhibited_stationary(link, "J5 Motion Mode can only be changed while disarmed, inhibited, and stationary.")
                    link.action("DIRECTGRIPPER", "ON" if mode == "direct" else "OFF")
                elif operation == "authorize-physical":
                    checks = body.get("checks")
                    if not isinstance(checks, dict) or any(checks.get(key) is not True for key in REQUIRED_PHYSICAL_CHECKS):
                        raise ProtocolError("All physical safety prerequisites must be explicitly confirmed.")
                    mode = body.get("mode")
                    if mode == "full":
                        if not (link.j5_limits_verified and link.j5_pose_verified):
                            raise ProtocolError("Verify J5 mechanical limits and physical J5 position before arming Full-Arm.")
                        link.action("AUTH", "FULL")
                    elif mode == "single":
                        joint = body.get("joint")
                        if type(joint) is not int or not 0 <= joint <= 5:
                            raise ProtocolError("Select a joint 0..5 for single-joint authorization.")
                        if joint == 5 and not (link.j5_limits_verified and link.j5_pose_verified):
                            raise ProtocolError("Verify J5 mechanical limits and physical J5 position before arming Single-Joint J5.")
                        link.action("AUTH", f"SINGLE,{joint}")
                    elif mode == "calibrate_j5":
                        if body.get("calibration_acknowledged") is not True:
                            raise ProtocolError("Explicitly acknowledge unloaded 1–2° J5 calibration mode.")
                        link.action("AUTH", "CALIBRATE,5")
                    else:
                        raise ProtocolError("Invalid physical authorization mode.")
                elif operation == "inhibit":
                    link.action("INHIBIT")
            else:
                raise ProtocolError("Unknown commissioning operation.")
        alive = link is not None and link.alive()
        outputs = (link.output_mode or "INHIBITED") if (alive and link.verified and link.fresh) else None
        return {"state": link.state if alive else "Disconnected",
                "fault": link.fault if alive else "NONE",
                "owns": self.owns(client), "verified": alive and link.verified,
                "fresh": alive and link.fresh, "pending": alive and link.pending is not None,
                "angles": link.angles if (alive and link.fresh) else None, "error": self.error,
                "motion": link.timed_motion if (alive and link.fresh) else None,
                "guarded": link.guarded_motion if (alive and link.fresh) else False,
                "allow_physical": self.allow_physical,
                "serial_mode": self.serial_mode,
                "port": self.port_name if self.serial_mode else (link.port if link else None),
                "baudrate": self.baudrate if self.serial_mode else None,
                "firmware": link.firmware_id if (alive and link.verified) else None,
                "heartbeat_age_ms": int((monotonic() - link.observed) * 1000) if (alive and link.fresh) else None,
                "probe": link.probe_result if link else None,
                "channel_map": link.channel_map if link else None,
                "pose_seeded": link.pose_seeded if link else None,
                "last_pwm": link.last_pwm if link else None,
                "direct_gripper": bool(link.direct_gripper) if link else False,
                "j5_limits_verified": bool(link.j5_limits_verified) if link else False,
                "j5_pose_verified": bool(link.j5_pose_verified) if link else False,
                "j5_limits_status": "physically_verified" if (link and link.j5_limits_verified) else "accepted_unverified",
                "calibration_max_step_deg": CALIBRATE_J5_MAX_DELTA_DEG,
                "j5_pulse": dict(link.j5_pulse) if link else {"min_us": 500, "max_us": 2500, "min_ticks": 102, "max_ticks": 512, "confirmed": False},
                "limits": self.joint_limits,
                "outputs": outputs}

    def server_close(self):
        self._stop_event.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=1.0)
        try:
            with self._lock:
                if self.link is not None:
                    try:
                        if self.link.verified and self.link.alive():
                            self.link.stop()
                    finally:
                        self.link.close()
        finally:
            super().server_close()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(0.25)
        super().setup()

    def reply(self, status, body, content_type="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.reply(403, {"error": "Use the local HMI address."})
        if self.path == "/":
            content = (ASSETS / "robot_control.html").read_text(encoding="utf-8")
            return self.reply(200, content.replace("__HMI_TOKEN__", self.server.token).encode(), "text/html; charset=utf-8")
        if self.path in ("/mentor.css", "/commissioning.js", "/keepalive-worker.js"):
            content_type = "text/css" if self.path.endswith(".css") else "text/javascript"
            return self.reply(200, (ASSETS / self.path[1:]).read_bytes(), content_type)
        name = self.path.removeprefix("/api/scenarios/")
        if name in NAMES and self.path == f"/api/scenarios/{name}":
            return self.reply(200, (SCENARIOS / f"{name}.json").read_bytes())
        self.reply(404, {"error": "Unknown resource."})

    def do_POST(self):
        host = self.server.host
        if (self.headers.get("Host") != host or self.headers.get("Origin") != f"http://{host}"
                or not compare_digest(self.headers.get("X-HMI-Token", ""), self.server.token)):
            return self.reply(403, {"error": "Local HMI session required."})
        try:
            client = self.headers.get("X-HMI-Client", "")
            size = int(self.headers.get("Content-Length", "0"))
            storage_request = self.path.startswith("/api/scenario-store/")
            limit = 3 * MAX_SCENARIO_BYTES if storage_request else MAX_SCENARIO_BYTES
            if not (len(client) == 36 and client.isascii() and 0 < size <= limit
                    and self.headers.get_content_type() == "application/json"):
                raise ProtocolError("Invalid HMI request.")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ProtocolError("Invalid HMI command.")
            if storage_request:
                result = scenario_catalog(self.server.scenario_store, self.path.removeprefix("/api/scenario-store/"), body)
            elif self.path.startswith("/api/control/"):
                result = self.server.dispatch(self.path.removeprefix("/api/control/"), client, body)
            else:
                raise ProtocolError("Invalid HMI command.")
            return self.reply(200, result)
        except (ValueError, OSError) as error:
            self.reply(409, {"error": str(error)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", help="authorized, isolated ESP32-S3 port")
    target.add_argument("--simulator", type=Path)
    parser.add_argument("--http-port", type=int, default=8765)
    parser.add_argument("--scenario-store", type=Path, default=STORE)
    parser.add_argument("--allow-physical", action="store_true", help="enable gated physical teaching controls for Arm 2")
    args = parser.parse_args()
    factory = (lambda: BoardLink(args.port, allow_physical=args.allow_physical)) if args.port else (lambda: Simulator(args.simulator, allow_physical=args.allow_physical))
    with HmiServer(args.http_port, factory, args.scenario_store, allow_physical=args.allow_physical, serial_port=args.port, start_background=True) as server:
        print(f"http://{server.host}", flush=True)
        try:
            while True:
                server.handle_request()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
