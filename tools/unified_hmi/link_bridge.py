"""Re-export frozen commissioning transport, protocol, and storage helpers without modifying them."""

import json

from comms.mentor_session import ProtocolError, encode_waypoints
from tools.mentor_commissioning_gui import (
    BoardLink,
    CommissioningLink,
    FRESH_SECONDS,
    JOINTS,
    LIMITS,
    Simulator,
    scenario_steps,
)
from tools.mentor_commissioning_web import (
    ACTIVE_ARM,
    CALIBRATE_J5_MAX_DELTA_DEG,
    DEFAULT_TIMING,
    MAX_SCENARIO_BYTES,
    PHYSICAL_DEFAULT_LIMITS,
    REQUIRED_PHYSICAL_CHECKS,
    SUPPORTED_BAUDRATES,
    catalog_lock,
    hardware_config,
    has_custom_timing,
    list_com_ports,
    replace_json,
    saved_channel_map,
    timed_waypoints,
    transition_pose,
    waypoint_settings,
)


def encode_timed_with_limits(steps, timings, limits):
    """Validate and encode a base-36 RUNT payload under the given joint limits."""
    encode_waypoints(steps, tuple(tuple(pair) for pair in limits))
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

    def enc(value, width):
        return "".join(digits[value // (36 ** index) % 36] for index in reversed(range(width)))

    return "".join(
        "".join(enc(angle, 2) for angle in step) + enc(t["duration_ms"], 3) + enc(t["delay_ms"], 3)
        for step, t in zip(steps, timings)
    )


def kilo_home_pose(path, body=None, limits=PHYSICAL_DEFAULT_LIMITS):
    """Read or update Arm 2 Home pose; unset Home returns angles=None rather than MENTOR_HOME."""
    valid_limits = tuple(tuple(pair) for pair in limits)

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
            encode_waypoints([poses[ACTIVE_ARM]], valid_limits)
        return poses

    if body is None:
        saved = read().get(ACTIVE_ARM)
    else:
        angles = body.get("angles")
        if not isinstance(angles, list):
            raise ProtocolError("Expected six Home joint angles.")
        encode_waypoints([angles], valid_limits)
        with catalog_lock(path):
            poses = read()
            if body.get("confirmed") is not True or "previous" not in body or body["previous"] != poses.get(ACTIVE_ARM):
                raise ProtocolError("Confirm the current Arm 2 Home pose before replacing it.")
            poses[ACTIVE_ARM] = saved = angles
            replace_json(path, poses)
    return {"arm": ACTIVE_ARM, "angles": saved, "saved": saved is not None}


__all__ = [
    "ACTIVE_ARM",
    "BoardLink",
    "CALIBRATE_J5_MAX_DELTA_DEG",
    "CommissioningLink",
    "DEFAULT_TIMING",
    "FRESH_SECONDS",
    "JOINTS",
    "LIMITS",
    "MAX_SCENARIO_BYTES",
    "PHYSICAL_DEFAULT_LIMITS",
    "ProtocolError",
    "REQUIRED_PHYSICAL_CHECKS",
    "SUPPORTED_BAUDRATES",
    "Simulator",
    "catalog_lock",
    "encode_timed_with_limits",
    "encode_waypoints",
    "hardware_config",
    "has_custom_timing",
    "kilo_home_pose",
    "list_com_ports",
    "replace_json",
    "saved_channel_map",
    "scenario_steps",
    "timed_waypoints",
    "transition_pose",
    "waypoint_settings",
]
