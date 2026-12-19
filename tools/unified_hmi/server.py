"""Unified Kilo-Arm Operational HMI HTTP server (pure stdlib, zero-flag startup)."""

import argparse
from collections import deque
from copy import deepcopy
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest, token_hex
from threading import Event, RLock, Thread
from time import monotonic, monotonic_ns
from urllib.parse import parse_qs

from tools.unified_hmi.arbiter import HardwareArbiter, OwnerMode, Provenance
from tools.unified_hmi.link_bridge import (
    BoardLink,
    CALIBRATE_J5_MAX_DELTA_DEG,
    LIMITS,
    MAX_SCENARIO_BYTES,
    PHYSICAL_DEFAULT_LIMITS,
    ProtocolError,
    REQUIRED_PHYSICAL_CHECKS,
    SUPPORTED_BAUDRATES,
    Simulator,
    encode_timed_with_limits,
    encode_waypoints,
    hardware_config,
    has_custom_timing,
    kilo_home_pose,
    list_com_ports,
    saved_channel_map,
    scenario_steps,
    timed_waypoints,
    transition_pose,
    waypoint_settings,
)
from tools.unified_hmi.operations_service import OperationsService
from tools.unified_hmi.profile_store import ProfileStore
from tools.unified_hmi.scale_service import ScaleService
from tools.unified_hmi.scenario_store import ScenarioFolderStore
from tools.unified_hmi.vision_service import VisionService


ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = Path(__file__).with_name("static")
DEFAULT_SCENARIOS_DIR = ROOT / "scenarios"
DEFAULT_STATE_DIR = ROOT / ".kilo-hmi"
LEASE_SECONDS = 0.8
IDLE_LEASE_SECONDS = 15.0
SERIAL_SESSION_TIMEOUT = 15.0
MAX_MJPEG_CLIENTS_PER_SLOT = 4
MAX_MJPEG_CLIENTS_TOTAL = 6
STREAM_SESSION_TTL_S = 600.0
MAX_STREAM_SESSIONS = 16
STREAM_COOKIE_NAME = "kilo_vision_sid"
MJPEG_BOUNDARY = b"kiloarmframe"
_FORBIDDEN_STREAM_QUERY_KEYS = {"token", "hmi_token", "x-hmi-token", "auth"}


class UnifiedHmiServer(ThreadingHTTPServer):
    timeout = 0.04
    daemon_threads = True

    def __init__(
        self,
        port=8770,
        link_factory=None,
        *,
        scenarios_dir=DEFAULT_SCENARIOS_DIR,
        state_dir=DEFAULT_STATE_DIR,
        allow_physical=False,
        serial_port=None,
        baudrate=115200,
        simulator_path=None,
        start_background=False,
        enable_backend_probe=False,
        port_lister=list_com_ports,
        board_link_factory=BoardLink,
    ):
        super().__init__(("127.0.0.1", port), UnifiedHandler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.token = token_hex(32)
        self.owner = None
        self.last_seen = float("-inf")
        self.error = ""

        self.scenarios_dir = Path(scenarios_dir)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.scenario_store = ScenarioFolderStore(self.scenarios_dir)
        self.home_store = self.state_dir / "home.json"
        self.transition_store = self.state_dir / "transition.json"
        self.map_store = self.state_dir / "pcamap.json"
        self.hw_store = self.state_dir / "hardware.json"
        self.profile_store = ProfileStore(
            self.state_dir,
            self.home_store,
            self.transition_store,
            self.map_store,
            self.hw_store,
        )
        saved_full = self.profile_store.read_full_saved()
        saved_hw = saved_full["hardware"]

        self.allow_physical = bool(allow_physical)
        self._started_with_serial = serial_port is not None
        self.serial_mode = self._started_with_serial
        self.port_name = serial_port
        self.baudrate = int(baudrate) if self._started_with_serial else int(saved_hw["baudrate"])
        self.simulator_path = Path(simulator_path) if simulator_path else None
        self._link_factory = link_factory
        self._port_lister = port_lister
        self._board_link_factory = board_link_factory

        self.joint_limits = [list(pair) for pair in (PHYSICAL_DEFAULT_LIMITS if self.allow_physical else LIMITS)]
        if self.allow_physical and saved_hw.get("limits"):
            self.joint_limits = [list(pair) for pair in saved_hw["limits"]]
        self._last_confirmed_limits = [list(pair) for pair in self.joint_limits]

        self.arbiter = HardwareArbiter()
        self.scale = ScaleService(self.arbiter)
        self.vision = VisionService(self.arbiter, root_dir=ROOT)
        self.vision.apply_saved_prefs(saved_full["vision"])
        self.operations = OperationsService(self.arbiter, root_dir=ROOT, enable_backend_probe=enable_backend_probe)
        self.arbiter.register_stop_callback("arm", self._stop_arm_from_arbiter)

        self._pending_hw_writes = {}
        self._confirmed_hw = {}
        self._apply_job = {"state": "idle", "steps": [], "queue": [], "error": ""}
        self._stream_lock = RLock()
        self._stream_sessions = {}  # sid -> {"client": str, "expires_at": float}
        self._mjpeg_clients = {"cam1": 0, "cam2": 0}
        self._mjpeg_frames_sent = {"cam1": 0, "cam2": 0}
        self._mjpeg_client_ts = {"cam1": {}, "cam2": {}}  # cid -> deque(maxlen=120) of monotonic_ns
        self._mjpeg_next_cid = 0
        self._lock = RLock()
        self._stop_event = Event()
        self._poll_thread = None
        self.link = None

        try:
            if self._link_factory is not None:
                self.link = self._link_factory()
            elif self.serial_mode:
                self.link = BoardLink(self.port_name, allow_physical=self.allow_physical, baudrate=self.baudrate)
            elif self.simulator_path is not None:
                self.link = Simulator(self.simulator_path, allow_physical=self.allow_physical)
            if self.link is not None:
                self.link.auto_connect = False
            if start_background:
                self.start_background_poller()
                self.vision.start_camera_watcher(interval_s=3.0)
        except BaseException:
            self.server_close()
            raise

    def mint_stream_session(self, client):
        now = monotonic()
        sid = token_hex(24)
        with self._stream_lock:
            expired = [k for k, v in self._stream_sessions.items() if v["expires_at"] <= now]
            for k in expired:
                self._stream_sessions.pop(k, None)
            while len(self._stream_sessions) >= MAX_STREAM_SESSIONS:
                oldest = min(self._stream_sessions.items(), key=lambda item: item[1]["expires_at"])[0]
                self._stream_sessions.pop(oldest, None)
            self._stream_sessions[sid] = {"client": client, "expires_at": now + STREAM_SESSION_TTL_S}
        return sid, int(STREAM_SESSION_TTL_S)

    def validate_stream_session(self, sid):
        if not sid or not isinstance(sid, str):
            return False
        now = monotonic()
        with self._stream_lock:
            expired = [k for k, v in self._stream_sessions.items() if v["expires_at"] <= now]
            for k in expired:
                self._stream_sessions.pop(k, None)
            for stored_sid in self._stream_sessions:
                if compare_digest(stored_sid, sid):
                    return True
        return False

    def acquire_mjpeg_slot(self, slot_id):
        with self._stream_lock:
            if slot_id not in self._mjpeg_clients:
                return None
            if self._mjpeg_clients[slot_id] >= MAX_MJPEG_CLIENTS_PER_SLOT:
                return None
            if sum(self._mjpeg_clients.values()) >= MAX_MJPEG_CLIENTS_TOTAL:
                return None
            self._mjpeg_clients[slot_id] += 1
            self._mjpeg_next_cid += 1
            cid = self._mjpeg_next_cid
            self._mjpeg_client_ts[slot_id][cid] = deque(maxlen=120)
            return cid

    def release_mjpeg_slot(self, slot_id, client_id=None):
        with self._stream_lock:
            if slot_id in self._mjpeg_clients and self._mjpeg_clients[slot_id] > 0:
                self._mjpeg_clients[slot_id] -= 1
            if client_id is not None and slot_id in self._mjpeg_client_ts:
                self._mjpeg_client_ts[slot_id].pop(client_id, None)

    def record_mjpeg_frame_sent(self, slot_id, client_id=None):
        now_ns = monotonic_ns()
        with self._stream_lock:
            if slot_id in self._mjpeg_frames_sent:
                self._mjpeg_frames_sent[slot_id] += 1
            if client_id is not None and slot_id in self._mjpeg_client_ts:
                dq = self._mjpeg_client_ts[slot_id].get(client_id)
                if dq is not None:
                    dq.append(now_ns)

    def mjpeg_stats(self):
        now_ns = monotonic_ns()
        cutoff_ns = now_ns - 2_000_000_000
        with self._stream_lock:
            delivered_fps = {}
            for sid in ("cam1", "cam2"):
                rates = []
                for dq in self._mjpeg_client_ts[sid].values():
                    window = [t for t in dq if t >= cutoff_ns]
                    if len(window) >= 2 and window[-1] > window[0]:
                        rates.append((len(window) - 1) / ((window[-1] - window[0]) / 1e9))
                delivered_fps[sid] = round(sum(rates) / len(rates), 2) if rates else 0.0
            return {
                "limits": {"per_slot": MAX_MJPEG_CLIENTS_PER_SLOT, "total": MAX_MJPEG_CLIENTS_TOTAL},
                "active_clients": dict(self._mjpeg_clients),
                "total_active_clients": int(sum(self._mjpeg_clients.values())),
                "frames_sent": dict(self._mjpeg_frames_sent),
                "delivered_fps": delivered_fps,
            }

    def _stop_arm_from_arbiter(self, _reason):
        with self._lock:
            if self.link is not None and self.link.verified and self.link.alive():
                self.link.stop()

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

    def _reset_session_hw_tracking(self):
        self._pending_hw_writes = {}
        self._confirmed_hw = {}
        self._apply_job = {"state": "idle", "steps": [], "queue": [], "error": ""}

    def _clear_pending_without_persist(self, reason=""):
        if "limits" in self._pending_hw_writes:
            self.joint_limits = [list(pair) for pair in self._last_confirmed_limits]
        self._pending_hw_writes.clear()
        if self._apply_job.get("state") == "running":
            self._apply_job["state"] = "failed"
            self._apply_job["queue"] = []
            self._apply_job["error"] = reason or "Hardware write rejected or disconnected."

    def _reconcile_hw_confirmations(self):
        link = self.link
        if link is None or not link.alive() or not link.verified:
            if self._pending_hw_writes:
                self._clear_pending_without_persist("Controller disconnected before acknowledgement.")
            return
        if link.fault != "NONE":
            if self._pending_hw_writes:
                self._clear_pending_without_persist(f"Controller faulted ({link.fault}) before acknowledgement.")
            return

        if link.channel_map is not None:
            self._confirmed_hw["channels"] = list(link.channel_map)
        if link.j5_pulse.get("confirmed"):
            self._confirmed_hw["j5_pulse"] = {
                "min_us": int(link.j5_pulse["min_us"]),
                "max_us": int(link.j5_pulse["max_us"]),
            }
        if link.fresh:
            self._confirmed_hw["j5_motion_mode"] = "direct" if link.direct_gripper else "scurve"
        if link.pose_seeded is not None:
            self._confirmed_hw["pose_seeded"] = list(link.pose_seeded)

        completed = []
        for key, entry in list(self._pending_hw_writes.items()):
            if link.pending is not None:
                continue
            if link.last_status < entry["seq"]:
                self._clear_pending_without_persist("Command was rejected or aborted before acknowledgement.")
                return
            expected = entry["value"]
            confirmed = False
            if key == "channels":
                confirmed = link.channel_map == expected
            elif key == "limits":
                confirmed = True
            elif key == "j5_pulse":
                confirmed = (
                    bool(link.j5_pulse.get("confirmed"))
                    and link.j5_pulse.get("min_us") == expected["min_us"]
                    and link.j5_pulse.get("max_us") == expected["max_us"]
                )
            elif key == "j5_motion_mode":
                confirmed = ("direct" if link.direct_gripper else "scurve") == expected
            elif key == "j5_limits_verified":
                confirmed = bool(link.j5_limits_verified) is True
            elif key == "pose_seeded":
                confirmed = link.pose_seeded == expected
            if not confirmed:
                continue

            if key in ("channels", "limits", "j5_pulse", "j5_motion_mode", "j5_limits_verified"):
                self._confirmed_hw[key] = deepcopy(expected)
            if key == "limits":
                self._last_confirmed_limits = [list(pair) for pair in expected]
            if entry.get("save_map"):
                saved_channel_map(self.map_store, expected)
            patch = dict(entry.get("persist_patch") or {})
            if link.firmware_id:
                patch.setdefault("firmware", link.firmware_id)
            if patch:
                self.profile_store.update_hardware_confirmed(patch)
            completed.append(key)

        for key in completed:
            self._pending_hw_writes.pop(key, None)

    def _set_apply_step_status(self, key, status, detail=""):
        for item in self._apply_job["steps"]:
            if item["key"] == key:
                item["status"] = status
                item["detail"] = detail
                return

    def _advance_apply_job(self):
        if self._apply_job.get("state") != "running":
            return
        link = self.link
        if link is None or not link.alive() or link.fault != "NONE":
            self._apply_job["state"] = "failed"
            self._apply_job["queue"] = []
            self._apply_job["error"] = "Controller unavailable or faulted during profile apply."
            return
        if link.pending is not None:
            return

        # Verify the previously dispatched step finished cleanly.
        for item in self._apply_job["steps"]:
            if item["status"] == "running":
                if item["key"] == "probe":
                    if not (link.probe_result and link.probe_result.get("ok")):
                        item["status"] = "failed"
                        item["detail"] = "I2C probe failed"
                        self._apply_job["state"] = "failed"
                        self._apply_job["queue"] = []
                        self._apply_job["error"] = "I2C probe failed; remaining profile steps aborted."
                        return
                item["status"] = "applied"
                item["detail"] = "Confirmed by firmware"

        if not self._apply_job["queue"]:
            self._apply_job["state"] = "completed"
            return

        next_step = self._apply_job["queue"].pop(0)
        key = next_step["key"]
        val = next_step["value"]
        self._set_apply_step_status(key, "running", "Waiting for firmware ACK")
        if key == "probe":
            link.action("PROBE")
        elif key == "channels":
            link.action("SETMAP", ",".join(map(str, val)))
            self._pending_hw_writes["channels"] = {
                "seq": link.pending,
                "value": list(val),
                "save_map": True,
                "persist_patch": {"channels": list(val), "j5_limits_verified": False},
            }
        elif key == "limits":
            link.action("SETLIMITS", ",".join(str(v) for pair in val for v in pair))
            self.joint_limits = [list(pair) for pair in val]
            self._pending_hw_writes["limits"] = {
                "seq": link.pending,
                "value": [list(pair) for pair in val],
                "persist_patch": {"limits": [list(pair) for pair in val], "j5_limits_verified": False},
            }
        elif key == "j5_pulse":
            link.action("SETPULSE", f"5,{val['min_us']},{val['max_us']}")
            self._pending_hw_writes["j5_pulse"] = {
                "seq": link.pending,
                "value": dict(val),
                "persist_patch": {"j5_pulse": dict(val), "j5_limits_verified": False},
            }
        elif key == "j5_motion_mode":
            link.action("DIRECTGRIPPER", "ON" if val == "direct" else "OFF")
            self._pending_hw_writes["j5_motion_mode"] = {
                "seq": link.pending,
                "value": val,
                "persist_patch": {"j5_motion_mode": val},
            }

    def _start_apply_saved_profile(self, client, body):
        if not self.allow_physical:
            raise ProtocolError("Physical teaching mode requires starting the HMI with --allow-physical.")
        if not self.owns(client):
            raise ProtocolError("Connect this tab before applying saved profile.")
        link = self.link
        if link is None:
            raise ProtocolError("No arm target is connected.")
        self._require_disarmed_inhibited_stationary(
            link,
            "Saved profile can only be applied while disarmed, inhibited, and stationary.",
        )
        self._reconcile_hw_confirmations()
        saved = self.profile_store.read_hardware()
        confirmed_wiring = body.get("confirmed_wiring") is True

        channels_match = link.channel_map == saved["channels"]
        if not channels_match and not confirmed_wiring:
            raise ProtocolError("Confirm physical PCA9685 wiring before applying a different channel map.")

        steps = []
        queue = []

        if link.probe_result and link.probe_result.get("ok"):
            steps.append({"key": "probe", "status": "skipped", "detail": "I2C already verified"})
        else:
            steps.append({"key": "probe", "status": "queued", "detail": "Probe I2C"})
            queue.append({"key": "probe", "value": None})

        if channels_match:
            steps.append({"key": "channels", "status": "skipped", "detail": "Matches firmware"})
        else:
            steps.append({"key": "channels", "status": "queued", "detail": f"Set {saved['channels']}"})
            queue.append({"key": "channels", "value": list(saved["channels"])})

        if self._confirmed_hw.get("limits") == saved["limits"]:
            steps.append({"key": "limits", "status": "skipped", "detail": "Matches confirmed limits"})
        else:
            steps.append({"key": "limits", "status": "queued", "detail": f"Set J5 {saved['limits'][5]}"})
            queue.append({"key": "limits", "value": [list(p) for p in saved["limits"]]})

        pulse_confirmed = (
            bool(link.j5_pulse.get("confirmed"))
            and link.j5_pulse.get("min_us") == saved["j5_pulse"]["min_us"]
            and link.j5_pulse.get("max_us") == saved["j5_pulse"]["max_us"]
        )
        if pulse_confirmed:
            steps.append({"key": "j5_pulse", "status": "skipped", "detail": "Matches firmware"})
        else:
            steps.append({"key": "j5_pulse", "status": "queued", "detail": f"{saved['j5_pulse']['min_us']}-{saved['j5_pulse']['max_us']} us"})
            queue.append({"key": "j5_pulse", "value": dict(saved["j5_pulse"])})

        fw_mode = "direct" if link.direct_gripper else "scurve"
        if fw_mode == saved["j5_motion_mode"]:
            steps.append({"key": "j5_motion_mode", "status": "skipped", "detail": "Matches firmware"})
        else:
            steps.append({"key": "j5_motion_mode", "status": "queued", "detail": f"Set {saved['j5_motion_mode']}"})
            queue.append({"key": "j5_motion_mode", "value": saved["j5_motion_mode"]})

        steps.append({"key": "direction_inversion", "status": "skipped", "detail": "Unsupported on C4 firmware (UI metadata only)"})
        steps.append({"key": "resting_pose_inputs", "status": "skipped", "detail": "Manual review required (never auto-seeded)"})

        self._apply_job = {
            "state": "running" if queue else "completed",
            "steps": steps,
            "queue": queue,
            "error": "",
        }
        if queue:
            self._advance_apply_job()

    def _profile_payload(self, _client):
        self._reconcile_hw_confirmations()
        self._advance_apply_job()
        full = self.profile_store.read_full_saved()
        pending_out = {k: deepcopy(v["value"]) for k, v in self._pending_hw_writes.items()}
        confirmed_out = deepcopy(self._confirmed_hw)
        return {
            "saved": full,
            "pending": pending_out,
            "confirmed": confirmed_out,
            "apply_job": {
                "state": self._apply_job["state"],
                "steps": deepcopy(self._apply_job["steps"]),
                "error": self._apply_job["error"],
            },
            "available_models": self.vision.list_models(),
            "available_patchcore_models": self.vision.list_patchcore_models(),
        }

    @staticmethod
    def _require_disarmed_inhibited_stationary(link, message):
        if (
            not link.alive()
            or not link.verified
            or not link.fresh
            or link.state != "DISARMED"
            or link.fault != "NONE"
            or link.output_mode not in (None, "INHIBITED")
            or (link.timed_motion is not None and link.timed_motion.get("phase") != "IDLE")
        ):
            raise ProtocolError(message)

    def poll(self):
        with self._lock:
            if self.link is None or not self.link.alive():
                if self._pending_hw_writes:
                    self._clear_pending_without_persist("Controller disconnected.")
                return
            try:
                self.link.poll(keepalive=self.owns(self.owner))
                self._reconcile_hw_confirmations()
                self._advance_apply_job()
            except (ProtocolError, ValueError, OSError) as error:
                self.error = str(error)
                self._clear_pending_without_persist(self.error)

    def _arm_status_payload(self, client):
        link = self.link
        alive = link is not None and link.alive()
        outputs = (link.output_mode or "INHIBITED") if (alive and link.verified and link.fresh) else None
        return {
            "state": link.state if alive else "Disconnected",
            "fault": link.fault if alive else "NONE",
            "owns": self.owns(client),
            "verified": alive and link.verified,
            "fresh": alive and link.fresh,
            "pending": alive and link.pending is not None,
            "angles": link.angles if (alive and link.fresh) else None,
            "error": self.error,
            "motion": link.timed_motion if (alive and link.fresh) else None,
            "guarded": link.guarded_motion if (alive and link.fresh) else False,
            "allow_physical": self.allow_physical,
            "serial_mode": self.serial_mode,
            "target_configured": link is not None or self.simulator_path is not None or self.serial_mode,
            "port": self.port_name if self.serial_mode else (link.port if link else None),
            "baudrate": self.baudrate if self.serial_mode else None,
            "firmware": link.firmware_id if (alive and link.verified) else None,
            "heartbeat_age_ms": int((monotonic() - link.observed) * 1000) if (alive and link.fresh) else None,
            "probe": link.probe_result if link else None,
            "channel_map": link.channel_map if link else None,
            "pose_seeded": link.pose_seeded if link else None,
            "last_pwm": link.last_pwm if link else None,
            "direct_gripper": bool(link.direct_gripper) if link else False,
            "j5_motion_mode": "direct" if (link and link.direct_gripper) else "scurve",
            "j5_limits_verified": bool(link.j5_limits_verified) if link else False,
            "j5_pose_verified": bool(link.j5_pose_verified) if link else False,
            "j5_limits_status": "physically_verified" if (link and link.j5_limits_verified) else "accepted_unverified",
            "calibration_max_step_deg": CALIBRATE_J5_MAX_DELTA_DEG,
            "j5_pulse": dict(link.j5_pulse) if link else {"min_us": 500, "max_us": 2500, "min_ticks": 102, "max_ticks": 512, "confirmed": False},
            "limits": self.joint_limits,
            "outputs": outputs,
            "provenance": self.arbiter.provenance["arm"],
            "arbiter": self.arbiter.snapshot(),
        }

    def dispatch_control(self, operation, client, body):
        with self._lock:
            link = self.link
            if operation == "ports":
                sim_avail = self.simulator_path is not None and self.simulator_path.exists()
                conn_mode = "serial" if self.serial_mode else ("simulator" if (self.link is not None or sim_avail) else "offline")
                saved_hw = self.profile_store.read_hardware()
                return {
                    "ports": self._port_lister(),
                    "locked_ports": dict(self.arbiter.com_ports),
                    "active_port": self.port_name if self.serial_mode else None,
                    "active_baudrate": self.baudrate if self.serial_mode else None,
                    "saved_port": saved_hw["port"],
                    "saved_baudrate": saved_hw["baudrate"],
                    "serial_mode": self.serial_mode,
                    "allow_physical": self.allow_physical,
                    "simulator_available": sim_avail,
                    "connection_mode": conn_mode,
                }
            if operation == "logs":
                since_id = body.get("since_id", 0)
                if type(since_id) is not int or since_id < 0:
                    since_id = 0
                arm_logs = link.recent_logs(since_id) if link is not None else []
                return {"logs": arm_logs, "arbiter_events": self.arbiter.recent_events(since_id)}
            if operation == "clear-logs":
                if link is not None:
                    link.clear_logs()
                return {"ok": True}
            if operation == "get-home":
                return {"home": kilo_home_pose(self.home_store)}
            if operation == "get-transition":
                return {"transition": transition_pose(self.transition_store)}
            if operation == "get-map":
                return {"map": saved_channel_map(self.map_store)}
            if operation == "get-hardware":
                active_port = self.port_name if self.serial_mode else (link.port if link else None)
                active_fw = link.firmware_id if (link is not None and link.alive() and link.verified) else None
                return {"hardware": hardware_config(self.hw_store, current_port=active_port, current_firmware=active_fw)}

            if operation == "stop":
                self.arbiter.emergency_stop("Operator Software STOP")
                return self._arm_status_payload(client)

            if operation == "connect":
                if self.owner != client and self.owns(self.owner):
                    raise ProtocolError("Another browser tab owns the teaching controls.")
                req_mode = body.get("mode")
                req_port_raw = body.get("port")
                if req_mode is None:
                    if req_port_raw == "simulator":
                        req_mode = "simulator"
                    elif self.serial_mode or (isinstance(req_port_raw, str) and req_port_raw.strip()):
                        req_mode = "serial"
                    else:
                        req_mode = "simulator"
                if req_mode not in ("serial", "simulator"):
                    raise ProtocolError("Connection mode must be 'serial' or 'simulator'.")

                if req_mode == "serial":
                    req_port = req_port_raw or self.port_name
                    req_baud = body.get("baudrate", self.baudrate)
                    if not isinstance(req_port, str) or not req_port.strip() or req_port.strip() == "simulator":
                        raise ProtocolError("Select a valid COM port.")
                    if type(req_baud) is not int or req_baud not in SUPPORTED_BAUDRATES:
                        raise ProtocolError("Select a valid baud rate.")
                    if not self._started_with_serial and body.get("confirm_serial_connect") is not True:
                        raise ProtocolError("Explicit opt-in required: confirm serial connection authorization before opening a COM port.")
                    req_port = req_port.strip()
                    self.arbiter.acquire_port(req_port, "arm")
                    if link is None or not self.serial_mode or not link.alive() or req_port != self.port_name or req_baud != self.baudrate:
                        if link is not None and link.alive():
                            try:
                                if link.verified and link.state in ("READY", "RUNNING"):
                                    link.stop()
                            finally:
                                link.close()
                        try:
                            link = self._board_link_factory(req_port, allow_physical=self.allow_physical, baudrate=req_baud)
                        except BaseException:
                            self.arbiter.release_port("arm")
                            raise
                        link.auto_connect = False
                        self.link = link
                        self.port_name = req_port
                        self.baudrate = req_baud
                        self.serial_mode = True
                else:
                    if self.serial_mode and link is not None and link.alive():
                        try:
                            if link.verified and link.state in ("READY", "RUNNING"):
                                link.stop()
                        finally:
                            link.close()
                        self.arbiter.release_port("arm")
                        link = None
                        self.link = None
                        self.serial_mode = False
                    if link is None and self.simulator_path is not None:
                        link = Simulator(self.simulator_path, allow_physical=self.allow_physical)
                        link.auto_connect = False
                        self.link = link

                if link is None:
                    raise ProtocolError("No simulator configured. Select a discovered COM port with explicit serial authorization, or start with --simulator.")
                self._reset_session_hw_tracking()
                link.connect()
                self.owner, self.last_seen = client, monotonic()
                self.error = ""
                self.arbiter.set_provenance("arm", Provenance.REAL if self.serial_mode else Provenance.SIMULATED)
                if self.serial_mode:
                    self.profile_store.update_hardware_confirmed({"port": self.port_name, "baudrate": self.baudrate})
                return self._arm_status_payload(client)

            if operation == "disconnect":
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
                if self.serial_mode:
                    self.link = None
                    self.serial_mode = self._started_with_serial
                    if not self._started_with_serial:
                        self.port_name = None
                self.arbiter.release_port("arm")
                self.arbiter.release_owner(OwnerMode.MANUAL_TEACHING)
                self.arbiter.set_provenance("arm", Provenance.DISCONNECTED)
                self._reset_session_hw_tracking()
                self.owner = None
                self.last_seen = float("-inf")
                return self._arm_status_payload(client)

            if operation == "poll":
                if self.owns(client):
                    self.last_seen = monotonic()
                self._reconcile_hw_confirmations()
                self._advance_apply_job()
                return self._arm_status_payload(client)

            if not self.owns(client):
                raise ProtocolError("Connect this tab before issuing a robot command.")
            if link is None:
                raise ProtocolError("No arm target is connected.")

            if operation == "reset":
                link.action("RESET")
                self.arbiter.clear_stop(can_clear=True)
                return self._arm_status_payload(client)

            if operation == "arm":
                self.arbiter.claim_owner(OwnerMode.MANUAL_TEACHING)
                link.action("ARM")
                return self._arm_status_payload(client)

            if operation in ("run", "run-timed"):
                self.arbiter.claim_owner(OwnerMode.MANUAL_TEACHING)
                scenario = body.get("scenario")
                if self.allow_physical and link.output_mode == "PHYSICAL_CALIBRATE_5":
                    if not isinstance(scenario, dict) or scenario.get("version") != "2.0":
                        raise ProtocolError("Expected a valid v2 calibration jog scenario.")
                    steps = scenario.get("steps")
                    if not isinstance(steps, list) or len(steps) != 1:
                        raise ProtocolError("J5 Calibration Mode allows single-step 1-2 deg diagnostic jogs only.")
                    active_limits = tuple(tuple(pair) for pair in self.joint_limits)
                    encode_waypoints(steps, active_limits)
                    if link.angles is None:
                        raise ProtocolError("Wait for fresh controller angles before jogging J5.")
                    if steps[0][:5] != link.angles[:5]:
                        raise ProtocolError("J5 Calibration Mode locks J0-J4; only J5 may move.")
                    delta = abs(steps[0][5] - link.angles[5])
                    if not 1 <= delta <= CALIBRATE_J5_MAX_DELTA_DEG:
                        raise ProtocolError("J5 Calibration Mode allows 1-2 deg diagnostic jogs only.")
                    if has_custom_timing(scenario):
                        if not link.fresh or link.timed_motion is None:
                            raise ProtocolError("This controller supports built-in timing only. Custom timing is available in browser preview.")
                        timings = waypoint_settings(scenario, steps)
                        link.action("RUNT", encode_timed_with_limits(steps, timings, active_limits))
                    else:
                        link.action("RUNHOLD", encode_waypoints(steps, active_limits))
                elif (
                    self.allow_physical
                    and isinstance(link.output_mode, str)
                    and link.output_mode.startswith("PHYSICAL_SINGLE_")
                ):
                    joint = int(link.output_mode.rsplit("_", 1)[1])
                    if not isinstance(scenario, dict) or scenario.get("version") != "2.0":
                        raise ProtocolError("Expected a valid v2 single-joint scenario.")
                    steps = scenario.get("steps")
                    if not isinstance(steps, list) or len(steps) != 1:
                        raise ProtocolError("Single-joint mode executes one step at a time.")
                    active_limits = tuple(tuple(pair) for pair in self.joint_limits)
                    encode_waypoints(steps, active_limits)
                    if link.angles is None:
                        raise ProtocolError("Wait for fresh controller angles before jogging.")
                    for idx in range(6):
                        if idx != joint and steps[0][idx] != link.angles[idx]:
                            raise ProtocolError(f"Single-joint mode locks other joints; only J{joint} may move.")
                    if abs(steps[0][joint] - link.angles[joint]) > 15:
                        raise ProtocolError(f"Single-joint mode limits J{joint} step to <=15 deg.")
                    if has_custom_timing(scenario):
                        if not link.fresh or link.timed_motion is None:
                            raise ProtocolError("This controller supports built-in timing only. Custom timing is available in browser preview.")
                        timings = waypoint_settings(scenario, steps)
                        link.action("RUNT", encode_timed_with_limits(steps, timings, active_limits))
                    else:
                        link.action("RUNHOLD", encode_waypoints(steps, active_limits))
                else:
                    if (
                        self.allow_physical
                        and isinstance(scenario, dict)
                        and scenario.get("version") == "2.0"
                        and isinstance(scenario.get("steps"), list)
                        and len(scenario["steps"]) == 1
                    ):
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
                            link.action("RUNT", encode_timed_with_limits(steps, timings, active_limits))
                    else:
                        link.action("RUNHOLD", encode_waypoints(steps, active_limits))
                return self._arm_status_payload(client)

            if operation in ("return-home", "set-home"):
                if (
                    not link.alive()
                    or not link.verified
                    or not link.fresh
                    or not link.guarded_motion
                    or link.state != "READY"
                    or link.pending is not None
                    or link.angles is None
                ):
                    raise ProtocolError("Home requires a ready, output-inhibited controller with guarded motion.")
                if operation == "set-home":
                    return {"home": kilo_home_pose(self.home_store, body, limits=self.joint_limits)}
                self.arbiter.claim_owner(OwnerMode.MANUAL_TEACHING)
                pose = kilo_home_pose(self.home_store, limits=self.joint_limits)
                if not pose["saved"] or pose["angles"] is None:
                    raise ProtocolError("Home pose is unset. Save a verified Home pose before returning home.")
                link.action(
                    "RUNT",
                    encode_timed_with_limits([pose["angles"]], [{"duration_ms": 1000, "delay_ms": 120}], self.joint_limits),
                )
                return self._arm_status_payload(client)

            if operation == "set-transition":
                return {"transition": transition_pose(self.transition_store, body)}

            if operation in (
                "probe",
                "set-map",
                "set-pose",
                "set-limits",
                "set-pulse",
                "verify-j5-limits",
                "verify-j5-pose",
                "set-direct-gripper",
                "authorize-physical",
                "inhibit",
                "read-pwm",
            ):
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
                    if (
                        not isinstance(channels, list)
                        or len(channels) != 6
                        or any(type(ch) is not int or not 0 <= ch <= 15 for ch in channels)
                        or len(set(channels)) != 6
                    ):
                        raise ProtocolError("Channel map must be six unique integers in 0..15.")
                    link.action("SETMAP", ",".join(map(str, channels)))
                    self._pending_hw_writes["channels"] = {
                        "seq": link.pending,
                        "value": list(channels),
                        "save_map": True,
                        "persist_patch": {"channels": list(channels), "j5_limits_verified": False},
                    }
                elif operation == "set-pose":
                    self._require_disarmed_inhibited_stationary(link, "Resting pose can only be seeded while disarmed, inhibited, and stationary.")
                    angles = body.get("angles")
                    if not isinstance(angles, list):
                        raise ProtocolError("Expected six initial joint angles.")
                    encode_waypoints([angles], tuple(tuple(pair) for pair in self.joint_limits))
                    link.action("SETPOSE", ",".join(map(str, angles)))
                    self._pending_hw_writes["pose_seeded"] = {
                        "seq": link.pending,
                        "value": list(angles),
                        "persist_patch": {"resting_pose_inputs": list(angles)},
                    }
                elif operation == "set-limits":
                    self._require_disarmed_inhibited_stationary(link, "Joint limits can only be changed while disarmed, inhibited, and stationary.")
                    limits = body.get("limits")
                    if (
                        not isinstance(limits, list)
                        or len(limits) != 6
                        or any(
                            not isinstance(pair, list)
                            or len(pair) != 2
                            or type(pair[0]) is not int
                            or type(pair[1]) is not int
                            or not 0 <= pair[0] <= pair[1] <= 180
                            for pair in limits
                        )
                    ):
                        raise ProtocolError("Expected six [min, max] integer joint limits in 0..180.")
                    link.action("SETLIMITS", ",".join(str(v) for pair in limits for v in pair))
                    self.joint_limits = [list(pair) for pair in limits]
                    self._pending_hw_writes["limits"] = {
                        "seq": link.pending,
                        "value": [list(pair) for pair in limits],
                        "persist_patch": {"limits": [list(pair) for pair in limits], "j5_limits_verified": False},
                    }
                elif operation == "set-pulse":
                    self._require_disarmed_inhibited_stationary(link, "Pulse range can only be changed while disarmed, inhibited, and stationary.")
                    joint = body.get("joint")
                    min_us = body.get("min_us")
                    max_us = body.get("max_us")
                    if (
                        type(joint) is not int
                        or not 0 <= joint <= 5
                        or type(min_us) is not int
                        or type(max_us) is not int
                        or not 400 <= min_us < max_us <= 2600
                    ):
                        raise ProtocolError("Expected joint 0..5 and integer pulse bounds 400 <= min_us < max_us <= 2600.")
                    link.action("SETPULSE", f"{joint},{min_us},{max_us}")
                    if joint == 5:
                        self._pending_hw_writes["j5_pulse"] = {
                            "seq": link.pending,
                            "value": {"min_us": min_us, "max_us": max_us},
                            "persist_patch": {"j5_pulse": {"min_us": min_us, "max_us": max_us}, "j5_limits_verified": False},
                        }
                elif operation == "verify-j5-limits":
                    self._require_disarmed_inhibited_stationary(link, "J5 mechanical limits can only be verified while disarmed, inhibited, and stationary.")
                    if body.get("confirmed_mechanical_limits") is not True:
                        raise ProtocolError("Confirm that J5 mechanical open/close limits were physically verified.")
                    if not (link.probe_result and link.probe_result.get("ok") and link.channel_map is not None):
                        raise ProtocolError("Complete I2C probe and PCA9685 channel mapping before verifying J5 limits.")
                    lo, hi = self.joint_limits[5]
                    min_us, max_us = link.j5_pulse["min_us"], link.j5_pulse["max_us"]
                    if (
                        body.get("min_angle") != lo
                        or body.get("max_angle") != hi
                        or body.get("min_us") != min_us
                        or body.get("max_us") != max_us
                    ):
                        raise ProtocolError("J5 limit verification parameters do not match active limits and pulse range.")
                    link.action("VERIFYGRIPPERLIMITS", f"{lo},{hi},{min_us},{max_us}")
                    self._pending_hw_writes["j5_limits_verified"] = {
                        "seq": link.pending,
                        "value": True,
                        "persist_patch": {
                            "j5_limits_verified": True,
                            "j5_verified_limits": [lo, hi],
                            "j5_verified_pulse": [min_us, max_us],
                        },
                    }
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
                    self._pending_hw_writes["j5_motion_mode"] = {
                        "seq": link.pending,
                        "value": mode,
                        "persist_patch": {"j5_motion_mode": mode},
                    }
                elif operation == "authorize-physical":
                    self.arbiter.claim_owner(OwnerMode.MANUAL_TEACHING)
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
                            raise ProtocolError("Explicitly acknowledge unloaded 1-2 deg J5 calibration mode.")
                        link.action("AUTH", "CALIBRATE,5")
                    else:
                        raise ProtocolError("Invalid physical authorization mode.")
                elif operation == "inhibit":
                    link.action("INHIBIT")
                    self.arbiter.release_owner(OwnerMode.MANUAL_TEACHING)
                return self._arm_status_payload(client)

            raise ProtocolError("Unknown control operation.")

    def dispatch_route(self, path, client, body):
        if path.startswith("/api/control/"):
            return self.dispatch_control(path.removeprefix("/api/control/"), client, body)

        if path == "/api/profile/get":
            with self._lock:
                return self._profile_payload(client)
        if path == "/api/profile/save-preferences":
            with self._lock:
                saved = self.profile_store.update_host_preferences(body)
                if not self.serial_mode and "baudrate" in body:
                    self.baudrate = int(saved["hardware"]["baudrate"])
                if isinstance(body.get("vision"), dict):
                    self.vision.apply_saved_prefs(self.profile_store.read_ui_prefs()["vision"])
                return self._profile_payload(client)
        if path == "/api/profile/apply":
            with self._lock:
                self._start_apply_saved_profile(client, body)
                out = self._profile_payload(client)
                out["arm"] = self._arm_status_payload(client)
                return out
        if path == "/api/profile/export":
            with self._lock:
                return {"profile": self.profile_store.export_profile()}
        if path == "/api/profile/import":
            with self._lock:
                imported = self.profile_store.import_profile(body.get("profile"))
                if self.allow_physical and "limits" not in self._confirmed_hw:
                    self.joint_limits = [list(pair) for pair in imported["hardware"]["limits"]]
                    self._last_confirmed_limits = [list(pair) for pair in self.joint_limits]
                self.vision.apply_saved_prefs(imported["vision"])
                return self._profile_payload(client)
        if path == "/api/profile/reset":
            with self._lock:
                reset_full = self.profile_store.reset_defaults()
                if self.allow_physical and "limits" not in self._confirmed_hw:
                    self.joint_limits = [list(pair) for pair in reset_full["hardware"]["limits"]]
                    self._last_confirmed_limits = [list(pair) for pair in self.joint_limits]
                self.vision.apply_saved_prefs(reset_full["vision"])
                return self._profile_payload(client)

        if path == "/api/system/status":
            return {"arbiter": self.arbiter.snapshot(), "arm": self._arm_status_payload(client)}
        if path == "/api/system/clear-stop":
            arm_faulted = self.link is not None and self.link.alive() and self.link.state == "FAULT"
            if arm_faulted:
                self.arbiter.clear_stop(can_clear=False)
            self.operations.clear_estop()
            return {"arbiter": self.arbiter.clear_stop(can_clear=True), "operations": self.operations.status()}

        if path == "/api/scenarios/list":
            return {"entries": self.scenario_store.list_files()}
        if path == "/api/scenarios/read":
            return self.scenario_store.read(body.get("filename", ""))
        if path == "/api/scenarios/save":
            return self.scenario_store.save(body.get("filename"), body.get("scenario"), overwrite=bool(body.get("overwrite", True)))
        if path == "/api/scenarios/delete":
            return self.scenario_store.delete(body.get("filename", ""))

        if path == "/api/scale/status":
            return self.scale.status(body.get("cal_grams", "200"))
        if path == "/api/scale/connect":
            return self.scale.connect(body.get("mode", "simulated"), port=body.get("port"), baudrate=body.get("baudrate", 115200))
        if path == "/api/scale/disconnect":
            return self.scale.disconnect()
        if path == "/api/scale/tare":
            return self.scale.tare()
        if path == "/api/scale/calibrate":
            return self.scale.calibrate(body.get("grams", ""))
        if path == "/api/scale/sim-load":
            return self.scale.sim_set_load(body.get("grams", 0.0))
        if path == "/api/scale/record":
            return self.scale.set_recording(bool(body.get("active", False)))

        if path == "/api/vision/status":
            return self.vision.status(mjpeg_stats=self.mjpeg_stats())
        if path == "/api/vision/cameras":
            return {"cameras": self.vision.scan_cameras()}
        if path == "/api/vision/cameras/registry":
            return self.vision.get_camera_registry(refresh=bool(body.get("refresh", False)))
        if path == "/api/vision/cameras/scan":
            return self.vision.start_camera_scan(probe_capabilities=bool(body.get("probe_capabilities", True)))
        if path == "/api/vision/cameras/capabilities":
            return {
                "cameras": self.vision.scan_camera_capabilities(),
                "registry": self.vision.get_camera_registry(refresh=False),
            }
        if path == "/api/vision/stream-session":
            sid, max_age = self.mint_stream_session(client)
            return {
                "ok": True,
                "max_age_s": max_age,
                "cookie_name": STREAM_COOKIE_NAME,
                "streams": {
                    "cam1": "/api/vision/cam1/stream.mjpg",
                    "cam2": "/api/vision/cam2/stream.mjpg",
                },
                "_set_cookie": f"{STREAM_COOKIE_NAME}={sid}; HttpOnly; SameSite=Strict; Path=/api/vision/; Max-Age={max_age}",
            }
        if path == "/api/vision/slots/status":
            return self.vision.slots_status(mjpeg_stats=self.mjpeg_stats())
        if path == "/api/vision/slots/start":
            slot_id = body.get("slot")
            kind = body.get("kind", "synthetic")
            value = body.get("value")
            device_id = body.get("device_id")
            st = self.vision.start_slot(
                slot_id,
                kind=kind,
                value=value,
                width=body.get("width", 1280),
                height=body.get("height", 720),
                fps=body.get("fps", 30),
                fourcc=body.get("fourcc"),
                backend=body.get("backend"),
                device_id=device_id,
            )
            slot_patch = {"source_kind": kind}
            if kind == "cam":
                if st.get("source_value") is not None:
                    slot_patch["cam_index"] = int(st["source_value"])
                elif value is not None:
                    slot_patch["cam_index"] = int(value)
                if st.get("device_id"):
                    slot_patch["device_id"] = st["device_id"]
                if st.get("device_name"):
                    slot_patch["device_name"] = st["device_name"]
            for k in ("width", "height", "fps", "fourcc", "backend"):
                if k in body and body[k] is not None:
                    slot_patch[k] = body[k]
            self.profile_store.update_ui_prefs(vision_patch={slot_id: slot_patch})
            return st
        if path == "/api/vision/slots/stop":
            return self.vision.stop_slot(body.get("slot"))
        if path == "/api/vision/slots/step":
            return self.vision.step_slot(body.get("slot"))
        if path == "/api/vision/slots/patchcore/inspect":
            return self.vision.inspect_patchcore(body.get("slot", "cam1"))
        if path == "/api/vision/slots/config":
            slot_id = body.get("slot")
            allowed_keys = (
                "conf", "show_qr", "mirror", "use_yolo", "model_path", "sim_qr_payload",
                "tracker", "requested", "role", "pipeline", "patchcore",
                "preview_fps_limit", "result_ttl_ms", "max_result_seq_lag",
                "qr_process_fps_limit", "qr_time_budget_ms", "qr_cooldown_s",
            )
            cfg_kwargs = {k: body[k] for k in allowed_keys if k in body}
            st = self.vision.configure_slot(slot_id, **cfg_kwargs)
            pref_keys = (
                "mirror", "conf", "model_path", "sim_qr_payload", "tracker",
                "qr_process_fps_limit", "qr_time_budget_ms", "qr_cooldown_s",
            )
            slot_patch = {k: body[k] for k in pref_keys if k in body and body[k] is not None}
            if slot_id == "cam1" and isinstance(body.get("patchcore"), dict):
                pc_pref = {
                    k: v for k, v in body["patchcore"].items()
                    if k in ("model_path", "threshold_key", "custom_threshold", "gate_mode")
                }
                if pc_pref:
                    slot_patch["patchcore"] = pc_pref
            if slot_patch:
                self.profile_store.update_ui_prefs(vision_patch={slot_id: slot_patch})
            return st
        if path == "/api/vision/start":
            kind = body.get("kind", "synthetic")
            value = body.get("value")
            st = self.vision.start(kind=kind, value=value)
            patch = {"source_kind": kind}
            if kind == "cam" and value is not None:
                patch["cam_index"] = int(value)
            self.profile_store.update_ui_prefs(vision_patch=patch)
            return st
        if path == "/api/vision/stop":
            return self.vision.stop()
        if path == "/api/vision/step":
            return self.vision.step_frame()
        if path == "/api/vision/config":
            st = self.vision.configure(
                conf=body.get("conf"),
                show_qr=body.get("show_qr"),
                mirror=body.get("mirror"),
                use_yolo=body.get("use_yolo"),
                model_path=body.get("model_path"),
                sim_qr_payload=body.get("sim_qr_payload"),
            )
            vision_patch = {
                k: body[k]
                for k in ("conf", "show_qr", "mirror", "use_yolo", "model_path", "sim_qr_payload")
                if k in body and body[k] is not None
            }
            if vision_patch:
                self.profile_store.update_ui_prefs(vision_patch=vision_patch)
            return st

        if path == "/api/operations/status":
            return self.operations.status()
        if path == "/api/operations/start":
            return self.operations.start_auto(mode=body.get("mode", "simulated"), step_interval_s=body.get("interval_s", 0.3))
        if path == "/api/operations/stop":
            return self.operations.stop_auto()
        if path == "/api/operations/step":
            return self.operations.single_step()
        if path == "/api/operations/manual":
            return self.operations.set_manual(bool(body.get("enabled", True)))
        if path == "/api/operations/sim-parcel":
            return self.operations.set_sim_parcel(
                weight_kg=body.get("weight_kg"),
                conf=body.get("conf"),
                cls=body.get("cls"),
                qr=body.get("qr"),
                use_cycle=bool(body.get("use_cycle", False)),
            )
        if path == "/api/operations/reset-stats":
            return self.operations.reset_stats()
        if path == "/api/operations/conveyor":
            return self.operations.conveyor_command(mode=body.get("mode", "real"), action=body.get("action", "start"))
        if path == "/api/operations/backend-health":
            return {"backend": self.operations.probe_backend(force=True)}

        raise ProtocolError("Unknown HMI command.")

    def server_close(self):
        self._stop_event.set()
        with self._stream_lock:
            self._stream_sessions.clear()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=1.0)
        try:
            self.operations.stop_auto()
        except Exception:
            pass
        try:
            self.vision.close()
        except Exception:
            pass
        try:
            self.scale.disconnect()
        except Exception:
            pass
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


_CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, TimeoutError)


class UnifiedHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(0.25)
        super().setup()

    def reply(self, status, body, content_type="application/json", extra_headers=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        for name, value in (extra_headers or ()):
            self.send_header(name, value)
        try:
            self.end_headers()
            self.wfile.write(body)
        except _CLIENT_DISCONNECT_ERRORS:
            return

    def _check_stream_auth(self, query_string, *, allow_token_header=False):
        params = parse_qs(query_string, keep_blank_values=True)
        if any(k.lower() in _FORBIDDEN_STREAM_QUERY_KEYS for k in params):
            return False, "Tokens are forbidden in stream URLs."
        sec_fetch = self.headers.get("Sec-Fetch-Site")
        if sec_fetch and sec_fetch.lower() not in ("same-origin", "none"):
            return False, "Cross-site stream request rejected."
        referer = self.headers.get("Referer")
        if referer and not referer.startswith(f"http://{self.server.host}/"):
            return False, "Foreign referer stream request rejected."
        if allow_token_header:
            hdr_tok = self.headers.get("X-HMI-Token", "")
            if hdr_tok and compare_digest(hdr_tok, self.server.token):
                return True, ""
        raw_cookie = self.headers.get("Cookie", "")
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except Exception:
            return False, "Invalid session cookie."
        morsel = cookie.get(STREAM_COOKIE_NAME)
        if morsel is None or not self.server.validate_stream_session(morsel.value):
            return False, "Authenticated HMI stream session required."
        return True, ""

    def _serve_mjpeg(self, slot_id):
        slot = self.server.vision.get_slot(slot_id)
        if not slot.running:
            return self.reply(404, {"error": f"{slot_id} is not running."})
        client_id = self.server.acquire_mjpeg_slot(slot_id)
        if client_id is None:
            return self.reply(429, {"error": "MJPEG client limit reached."})
        try:
            self.request.settimeout(2.0)
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={MJPEG_BOUNDARY.decode('ascii')}")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            last_seq = 0
            while not self.server._stop_event.is_set():
                seq, jpeg, running = slot.wait_for_frame(last_seq, timeout=0.5)
                if not running and jpeg is None:
                    break
                if jpeg is not None and seq != last_seq:
                    header = (
                        b"--" + MJPEG_BOUNDARY + b"\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(jpeg)).encode("ascii") + b"\r\n\r\n"
                    )
                    self.wfile.write(header)
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
                    self.wfile.flush()
                    self.server.record_mjpeg_frame_sent(slot_id, client_id=client_id)
                    last_seq = seq
                if not running:
                    break
        except _CLIENT_DISCONNECT_ERRORS:
            return
        finally:
            self.server.release_mjpeg_slot(slot_id, client_id=client_id)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.reply(403, {"error": "Use the local HMI address."})
        path, _, query_string = self.path.partition("?")
        if path == "/":
            content = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
            return self.reply(200, content.replace("__HMI_TOKEN__", self.server.token).encode(), "text/html; charset=utf-8")
        static_types = {
            "/styles.css": "text/css; charset=utf-8",
            "/i18n.js": "text/javascript; charset=utf-8",
            "/app.js": "text/javascript; charset=utf-8",
            "/keepalive-worker.js": "text/javascript; charset=utf-8",
            "/favicon.svg": "image/svg+xml",
        }
        if path in static_types:
            return self.reply(200, (STATIC_DIR / path[1:]).read_bytes(), static_types[path])
        if path in ("/api/vision/cam1/stream.mjpg", "/api/vision/cam2/stream.mjpg"):
            ok, reason = self._check_stream_auth(query_string)
            if not ok:
                return self.reply(403, {"error": reason})
            slot_id = "cam1" if path.startswith("/api/vision/cam1/") else "cam2"
            return self._serve_mjpeg(slot_id)
        if path == "/api/vision/cam1/patchcore/heatmap.jpg":
            ok, reason = self._check_stream_auth(query_string, allow_token_header=True)
            if not ok:
                return self.reply(403, {"error": reason})
            jpeg = self.server.vision.latest_patchcore_heatmap("cam1")
            if jpeg is None:
                return self.reply(404, {"error": "No PatchCore heatmap available."})
            return self.reply(200, jpeg, "image/jpeg")
        if path in ("/api/vision/cam1/frame.jpg", "/api/vision/cam2/frame.jpg"):
            ok, reason = self._check_stream_auth(query_string, allow_token_header=True)
            if not ok:
                return self.reply(403, {"error": reason})
            slot_id = "cam1" if path.startswith("/api/vision/cam1/") else "cam2"
            jpeg = self.server.vision.latest_jpeg(slot_id)
            if jpeg is None:
                return self.reply(404, {"error": f"No {slot_id} frame available."})
            return self.reply(200, jpeg, "image/jpeg")
        if path == "/api/vision/frame.jpg":
            ok, reason = self._check_stream_auth(query_string, allow_token_header=True)
            if not ok:
                return self.reply(403, {"error": reason})
            jpeg = self.server.vision.latest_jpeg()
            if jpeg is None:
                return self.reply(404, {"error": "No vision frame available."})
            return self.reply(200, jpeg, "image/jpeg")
        if path == "/api/scale/export.csv":
            csv_bytes = self.server.scale.export_csv_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="kilo_arm_scale.csv"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            try:
                self.end_headers()
                self.wfile.write(csv_bytes)
            except _CLIENT_DISCONNECT_ERRORS:
                return
            return
        self.reply(404, {"error": "Unknown resource."})

    def do_POST(self):
        host = self.server.host
        if (
            self.headers.get("Host") != host
            or self.headers.get("Origin") != f"http://{host}"
            or not compare_digest(self.headers.get("X-HMI-Token", ""), self.server.token)
        ):
            return self.reply(403, {"error": "Local HMI session required."})
        try:
            client = self.headers.get("X-HMI-Client", "")
            size = int(self.headers.get("Content-Length", "0"))
            storage_request = self.path.startswith("/api/scenarios/")
            limit = 3 * MAX_SCENARIO_BYTES if storage_request else MAX_SCENARIO_BYTES
            if not (
                len(client) == 36
                and client.isascii()
                and 0 < size <= limit
                and self.headers.get_content_type() == "application/json"
            ):
                raise ProtocolError("Invalid HMI request.")
            try:
                raw_body = self.rfile.read(size)
            except _CLIENT_DISCONNECT_ERRORS:
                return
            body = json.loads(raw_body)
            if not isinstance(body, dict):
                raise ProtocolError("Invalid HMI command.")
            result = self.server.dispatch_route(self.path, client, body)
        except (ValueError, OSError) as error:
            return self.reply(409, {"error": str(error)})
        extra_headers = None
        if isinstance(result, dict) and "_set_cookie" in result:
            result = dict(result)
            cookie_val = result.pop("_set_cookie")
            extra_headers = [("Set-Cookie", cookie_val)]
        return self.reply(200, result, extra_headers=extra_headers)


def main():
    parser = argparse.ArgumentParser(description="Kilo-Arm Unified Operational HMI")
    target = parser.add_mutually_exclusive_group(required=False)
    target.add_argument("--port", help="optional ESP32-S3 serial port")
    target.add_argument("--simulator", type=Path, help="optional native simulator executable")
    parser.add_argument("--http-port", type=int, default=8770)
    parser.add_argument("--scenarios-dir", type=Path, default=DEFAULT_SCENARIOS_DIR)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    parser.add_argument("--allow-physical", action="store_true", help="enable gated physical teaching controls")
    parser.add_argument("--enable-backend-probe", action="store_true", help="enable optional Phase 5A backend health probe")
    args = parser.parse_args()
    with UnifiedHmiServer(
        port=args.http_port,
        scenarios_dir=args.scenarios_dir,
        state_dir=args.state_dir,
        allow_physical=args.allow_physical,
        serial_port=args.port,
        simulator_path=args.simulator,
        start_background=True,
        enable_backend_probe=args.enable_backend_probe,
    ) as server:
        print(f"http://{server.host}", flush=True)
        try:
            while True:
                server.handle_request()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
