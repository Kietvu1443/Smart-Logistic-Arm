"""Offline regression tests for Unified HMI persistent hardware profiles & settings restoration."""

import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from comms.mentor_session import ProtocolError
from tools.unified_hmi.link_bridge import CommissioningLink, REQUIRED_PHYSICAL_CHECKS, hardware_config
from tools.unified_hmi.server import UnifiedHmiServer


ROOT = Path(__file__).resolve().parents[1]


class _AckTrackingFakeLink(CommissioningLink):
    def __init__(self):
        super().__init__(allow_physical=True)
        self.port = "COM12"
        self.firmware_id = "C4 Guarded"
        self.session = "e" * 32
        self.verified = True
        self.state = "DISARMED"
        self.fault = "NONE"
        self.output_mode = "INHIBITED"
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

    def ack_last(self, *, probe_ok=True, channels=None, pulse=None, direct=None, pose=None, reject=False):
        seq = self.pending
        assert seq is not None
        if reject:
            self._accept(f"C4:REJECT:{self.session}:{seq}")
            return
        if probe_ok is not None and any(b":COMMPROBE:" in f for f in self.sent[-1:]):
            self._accept("C4:PROBE:OK:10:11:0x40" if probe_ok else "C4:PROBE:FAIL:10:11:0x40")
        if channels is not None:
            self._accept("C4:MAP:" + ",".join(map(str, channels)))
        if pulse is not None:
            lo_us, hi_us = pulse
            self._accept(f"C4:PULSE:5:{lo_us}:{hi_us}:{int(lo_us * 4096 / 20000)}:{int(hi_us * 4096 / 20000)}")
        if direct is not None:
            self._accept("C4:DIRECTGRIPPER:" + ("ON" if direct else "OFF"))
        if pose is not None:
            self._accept("C4:POSE:" + ",".join(map(str, pose)))
        self._accept(
            f"C4:STATUS:{self.session}:{seq}:{self.state}:{self.fault}:{self.output_mode}:"
            f"{','.join(map(str, self.angles))}:IDLE:0:0:0:0:GUARDED"
        )


def test_legacy_hardware_json_compatibility_and_server_restart_restoration(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    # Seed a legacy .kilo-hmi/hardware.json (like the repo's existing file)
    legacy_hw = {
        "arm2": {
            "channels": [0, 1, 2, 3, 4, 5],
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [72, 102]],
            "port": "COM12",
            "firmware": "C4 Guarded",
            "j5_limits_verified": False,
        }
    }
    (state_dir / "hardware.json").write_text(json.dumps(legacy_hw), encoding="utf-8")

    # Legacy hardware_config() helper must continue to read it cleanly
    assert hardware_config(state_dir / "hardware.json")["saved"] is True

    client = str(uuid4())
    opened_ports = []

    def fail_if_auto_opened(*args, **kwargs):
        opened_ports.append((args, kwargs))
        raise AssertionError("Server startup must never auto-connect to saved COM port")

    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
        allow_physical=True,
        board_link_factory=fail_if_auto_opened,
    ) as srv1:
        # Never auto-connect or load YOLO on boot
        assert srv1.serial_mode is False
        assert srv1.link is None
        assert opened_ports == []
        assert srv1.vision.use_yolo is False

        # Save host preferences (port, baud, direction inversion, resting pose draft, vision/AI model, UI)
        srv1.dispatch_route("/api/profile/save-preferences", client, {
            "port": "COM12",
            "baudrate": 230400,
            "direction_inversion": [True, False, False, False, False, True],
            "resting_pose_inputs": [90, 90, 90, 90, 90, 88],
            "vision": {
                "source_kind": "folder",
                "cam_index": 1,
                "model_path": "models/best_v2.pt",
                "conf": 0.45,
                "show_qr": False,
                "mirror": True,
                "use_yolo": False,
                "sim_qr_payload": "P099|HCM",
            },
            "ui": {"theme": "light", "lang": "vi", "active_workspace": "hardware", "jog_duration_ms": 1500},
        })

        # Save Home and Transition poses
        srv1.link = _AckTrackingFakeLink()
        srv1.owner, srv1.last_seen = client, monotonic()
        srv1.link.state = "READY"
        srv1.dispatch_route("/api/control/set-home", client, {"angles": [80, 90, 90, 90, 90, 85], "confirmed": True, "previous": None})
        srv1.dispatch_route("/api/control/set-transition", client, {"angles": [85, 95, 90, 90, 90, 88], "confirmed": True, "previous": None})

        # Reject sneaky firmware-backed fields in save-preferences
        with pytest.raises(ProtocolError, match="Firmware-backed"):
            srv1.dispatch_route("/api/profile/save-preferences", client, {"channels": [5, 4, 3, 2, 1, 0]})

    # Restart server on the same state_dir and verify full restoration with zero auto-connect
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
        allow_physical=True,
        board_link_factory=fail_if_auto_opened,
    ) as srv2:
        assert srv2.serial_mode is False
        assert srv2.baudrate == 230400
        assert srv2.joint_limits[5] == [72, 102]
        assert opened_ports == []

        prof = srv2.dispatch_route("/api/profile/get", client, {})
        hw = prof["saved"]["hardware"]
        assert hw["port"] == "COM12"
        assert hw["baudrate"] == 230400
        assert hw["limits"][5] == [72, 102]
        assert hw["direction_inversion"] == [True, False, False, False, False, True]
        assert hw["resting_pose_inputs"] == [90, 90, 90, 90, 90, 88]
        assert hw["j5_limits_verified"] is False
        assert prof["saved"]["home"]["angles"] == [80, 90, 90, 90, 90, 85]
        assert prof["saved"]["transition"]["angles"] == [85, 95, 90, 90, 90, 88]
        assert prof["saved"]["vision"]["model_path"] == "models/best_v2.pt"
        assert prof["saved"]["vision"]["conf"] == 0.45
        assert prof["saved"]["vision"]["mirror"] is True
        assert prof["saved"]["ui"]["lang"] == "vi"
        assert "models/best.pt" in prof["available_models"]
        assert srv2.vision.model_path == "models/best_v2.pt"
        assert srv2.vision.use_yolo is False
        # Legacy reader still works on the same hardware.json
        assert hardware_config(state_dir / "hardware.json")["saved"] is True


def test_ack_only_persistence_and_rejection_discard(tmp_path):
    state_dir = tmp_path / "state"
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        link_factory=_AckTrackingFakeLink,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
        allow_physical=True,
    ) as srv:
        srv.owner, srv.last_seen = client, monotonic()

        # 1. Dispatch SETLIMITS -> pending only, NOT on disk yet
        srv.dispatch_route("/api/control/set-limits", client, {
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [65, 110]],
        })
        prof = srv.dispatch_route("/api/profile/get", client, {})
        assert "limits" in prof["pending"]
        assert prof["saved"]["hardware"]["limits"][5] == [70, 105]

        # Firmware rejects -> pending cleared, NOT persisted, joint_limits reverted
        with pytest.raises(ProtocolError, match="rejected"):
            srv.link.ack_last(reject=True)
        srv.poll()
        prof_after_reject = srv.dispatch_route("/api/profile/get", client, {})
        assert prof_after_reject["pending"] == {}
        assert prof_after_reject["saved"]["hardware"]["limits"][5] == [70, 105]
        assert srv.joint_limits[5] == [70, 105]

        # 2. Dispatch SETLIMITS -> Firmware ACKs -> persisted to hardware.json and confirmed
        srv.dispatch_route("/api/control/set-limits", client, {
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [68, 108]],
        })
        srv.link.ack_last()
        prof_ok = srv.dispatch_route("/api/profile/get", client, {})
        assert prof_ok["pending"] == {}
        assert prof_ok["confirmed"]["limits"][5] == [68, 108]
        assert prof_ok["saved"]["hardware"]["limits"][5] == [68, 108]

        # 3. Dispatch DIRECTGRIPPER ON -> persisted only after C4:DIRECTGRIPPER:ON + STATUS
        srv.dispatch_route("/api/control/set-direct-gripper", client, {"mode": "direct"})
        assert srv.dispatch_route("/api/profile/get", client, {})["saved"]["hardware"]["j5_motion_mode"] == "scurve"
        srv.link.ack_last(direct=True)
        prof_dir = srv.dispatch_route("/api/profile/get", client, {})
        assert prof_dir["confirmed"]["j5_motion_mode"] == "direct"
        assert prof_dir["saved"]["hardware"]["j5_motion_mode"] == "direct"


def test_apply_saved_profile_readback_skip_and_non_actuating(tmp_path):
    state_dir = tmp_path / "state"
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        link_factory=_AckTrackingFakeLink,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
        allow_physical=True,
    ) as srv:
        srv.profile_store.update_hardware_confirmed({
            "channels": [0, 1, 2, 3, 4, 5],
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [66, 104]],
            "j5_pulse": {"min_us": 550, "max_us": 2450},
            "j5_motion_mode": "direct",
            "direction_inversion": [True, False, False, False, False, False],
            "resting_pose_inputs": [90, 90, 90, 90, 90, 90],
        })
        srv.owner, srv.last_seen = client, monotonic()

        # Simulate firmware already having matching channel_map and direct_gripper
        srv.link.probe_result = {"ok": True, "sda": 10, "scl": 11, "address": "0x40"}
        srv.link.channel_map = [0, 1, 2, 3, 4, 5]
        srv.link.direct_gripper = True

        # Start Apply Saved Profile -> skips probe, channels, j5_motion_mode, direction_inversion, resting_pose_inputs
        # Only queues SETLIMITS and SETPULSE!
        res = srv.dispatch_route("/api/profile/apply", client, {"confirmed_wiring": False})
        steps_by_key = {s["key"]: s["status"] for s in res["apply_job"]["steps"]}
        assert steps_by_key["probe"] == "skipped"
        assert steps_by_key["channels"] == "skipped"
        assert steps_by_key["j5_motion_mode"] == "skipped"
        assert steps_by_key["direction_inversion"] == "skipped"
        assert steps_by_key["resting_pose_inputs"] == "skipped"
        assert steps_by_key["limits"] == "running"
        assert steps_by_key["j5_pulse"] == "queued"

        # Ack SETLIMITS -> automatically dispatches SETPULSE
        srv.link.ack_last()
        res2 = srv.dispatch_route("/api/profile/get", client, {})
        steps2 = {s["key"]: s["status"] for s in res2["apply_job"]["steps"]}
        assert steps2["limits"] == "applied"
        assert steps2["j5_pulse"] == "running"

        # Ack SETPULSE -> completed; zero ARM/AUTH/RUNHOLD/RUNT/SETPOSE frames ever sent!
        srv.link.ack_last(pulse=(550, 2450))
        res3 = srv.dispatch_route("/api/profile/get", client, {})
        assert res3["apply_job"]["state"] == "completed"
        assert all(
            verb not in f
            for f in srv.link.sent
            for verb in (b"COMMARM", b"COMMAUTH", b"COMMRUNHOLD", b"COMMRUNT", b"COMMSETPOSE", b"COMMSETMAP", b"COMMPROBE", b"COMMDIRECTGRIPPER")
        )
        # Resting pose remains unverified!
        assert res3["arm"]["j5_pose_verified"] is False if "arm" in res3 else srv.link.j5_pose_verified is False

        # Re-applying now when everything matches skips ALL writes cleanly
        sent_count_before = len(srv.link.sent)
        res4 = srv.dispatch_route("/api/profile/apply", client, {"confirmed_wiring": False})
        assert res4["apply_job"]["state"] == "completed"
        assert all(s["status"] == "skipped" for s in res4["apply_job"]["steps"])
        assert len(srv.link.sent) == sent_count_before


def test_profile_export_import_reset_and_safety_invariants(tmp_path):
    state_dir = tmp_path / "state"
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        link_factory=_AckTrackingFakeLink,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
        allow_physical=True,
    ) as srv:
        srv.owner, srv.last_seen = client, monotonic()
        srv.profile_store.update_hardware_confirmed({
            "port": "COM9",
            "baudrate": 460800,
            "channels": [1, 0, 2, 3, 4, 5],
            "limits": [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [75, 100]],
            "j5_pulse": {"min_us": 600, "max_us": 2400},
            "j5_motion_mode": "direct",
            "resting_pose_inputs": [90, 90, 90, 90, 90, 85],
            "j5_limits_verified": True,
        })
        exported = srv.dispatch_route("/api/profile/export", client, {})["profile"]
        # Export always strips safety verification flag
        assert exported["hardware"]["j5_limits_verified"] is False

        # Reject path traversal in model_path on import
        bad_doc = json.loads(json.dumps(exported))
        bad_doc["vision"]["model_path"] = "../evil.pt"
        with pytest.raises(ProtocolError, match="relative .pt"):
            srv.dispatch_route("/api/profile/import", client, {"profile": bad_doc})

        # Reset clears custom profile & home/transition without sending any serial commands
        sent_before = len(srv.link.sent)
        reset_res = srv.dispatch_route("/api/profile/reset", client, {})
        assert len(srv.link.sent) == sent_before
        assert reset_res["saved"]["hardware"]["port"] is None
        assert reset_res["saved"]["hardware"]["baudrate"] == 115200
        assert reset_res["saved"]["hardware"]["limits"][5] == [70, 105]
        assert reset_res["saved"]["hardware"]["j5_motion_mode"] == "scurve"
        assert reset_res["saved"]["home"]["saved"] is False

        # Import restores exported values while keeping safety flags false
        exported["hardware"]["j5_limits_verified"] = True  # Even if tampered in JSON
        imp_res = srv.dispatch_route("/api/profile/import", client, {"profile": exported})
        assert imp_res["saved"]["hardware"]["port"] == "COM9"
        assert imp_res["saved"]["hardware"]["channels"] == [1, 0, 2, 3, 4, 5]
        assert imp_res["saved"]["hardware"]["j5_limits_verified"] is False

        # Applying imported profile with differing channels requires confirmed_wiring=True
        with pytest.raises(ProtocolError, match="Confirm physical PCA9685 wiring"):
            srv.dispatch_route("/api/profile/apply", client, {"confirmed_wiring": False})
        assert len(srv.link.sent) == sent_before


def test_dual_cam_slot_prefs_persist_and_reject_role_override(tmp_path):
    state_dir = tmp_path / "state"
    client = str(uuid4())
    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
    ) as srv:
        # Reject role override and cross-role keys
        with pytest.raises(ProtocolError, match="fixed"):
            srv.dispatch_route("/api/profile/save-preferences", client, {"vision": {"cam1": {"role": "qr_scanner"}}})
        with pytest.raises(ProtocolError, match="QR-only"):
            srv.dispatch_route("/api/profile/save-preferences", client, {"vision": {"cam2": {"use_yolo": True}}})
        with pytest.raises(ProtocolError, match="Parcel Inspection"):
            srv.dispatch_route("/api/profile/save-preferences", client, {"vision": {"cam1": {"show_qr": True}}})
        with pytest.raises(ProtocolError, match="QR-only"):
            srv.dispatch_route("/api/profile/save-preferences", client, {"vision": {"cam2": {"patchcore": {"threshold_key": "max_f1"}}}})

        # Persist valid per-slot device + tracker + PatchCore preferences in ui_prefs.json only
        srv.dispatch_route("/api/profile/save-preferences", client, {
            "vision": {
                "cam1": {
                    "source_kind": "cam",
                    "cam_index": 0,
                    "width": 1280,
                    "height": 720,
                    "fps": 30,
                    "fourcc": "mjpg",
                    "backend": "dshow",
                    "use_yolo": True,
                    "tracker": {"min_frames": 4, "min_iou": 0.4, "max_center_disp_norm": 0.3, "match_mode": "iou_and_disp"},
                    "patchcore": {
                        "model_path": "models/patchcore/patchcore_shared_v1.pt",
                        "threshold_key": "fpr_cap_5pct",
                        "custom_threshold": 63.25,
                        "gate_mode": "manual",
                    },
                },
                "cam2": {
                    "source_kind": "cam",
                    "cam_index": 1,
                    "width": 640,
                    "height": 480,
                    "fps": 30,
                    "sim_qr_payload": "P077|DN",
                },
            }
        })
        assert not (state_dir / "hardware.json").exists()

    with UnifiedHmiServer(
        0,
        scenarios_dir=tmp_path / "scenarios",
        state_dir=state_dir,
    ) as srv2:
        c1 = srv2.vision.slots["cam1"].status()
        c2 = srv2.vision.slots["cam2"].status()
        assert c1["requested"]["fourcc"] == "MJPG" and c1["requested"]["backend"] == "dshow"
        assert c1["tracker"]["config"]["min_frames"] == 4
        assert c1["tracker"]["config"]["match_mode"] == "iou_and_disp"
        assert c1["patchcore"]["threshold_key"] == "fpr_cap_5pct"
        assert c1["patchcore"]["custom_threshold"] == 63.25
        assert c1["patchcore"]["gate_mode"] == "manual"
        assert c2["sim_qr_payload"] == "P077|DN"
        # Startup never auto-opens cameras or auto-loads YOLO/PatchCore (even if saved use_yolo=True)
        assert c1["running"] is False and c1["use_yolo"] is False and c1["yolo_state"] == "UNLOADED"
        assert c1["patchcore"]["enabled"] is False and c1["patchcore"]["state"] == "UNLOADED"
        assert c2["running"] is False
