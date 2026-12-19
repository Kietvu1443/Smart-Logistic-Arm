"""Persistent hardware profile and UI preference storage for Unified HMI."""

from copy import deepcopy
import json
from pathlib import Path, PurePosixPath
from threading import RLock

from tools.unified_hmi.link_bridge import (
    ACTIVE_ARM,
    PHYSICAL_DEFAULT_LIMITS,
    ProtocolError,
    SUPPORTED_BAUDRATES,
    catalog_lock,
    kilo_home_pose,
    replace_json,
    saved_channel_map,
    transition_pose,
)


DEFAULT_HARDWARE_PROFILE = {
    "port": None,
    "baudrate": 115200,
    "channels": [0, 1, 2, 3, 4, 5],
    "limits": [list(pair) for pair in PHYSICAL_DEFAULT_LIMITS],
    "j5_pulse": {"min_us": 500, "max_us": 2500},
    "direction_inversion": [False, False, False, False, False, False],
    "j5_motion_mode": "scurve",
    "resting_pose_inputs": [None, None, None, None, None, None],
    "firmware": None,
    "j5_limits_verified": False,
}

DEFAULT_UI_PREFS = {
    "vision": {
        "source_kind": "synthetic",
        "cam_index": 0,
        "model_path": "models/best.pt",
        "conf": 0.25,
        "show_qr": True,
        "mirror": False,
        "use_yolo": False,
        "sim_qr_payload": "P001|HN",
        "cam1": {
            "source_kind": "synthetic",
            "cam_index": 0,
            "device_id": None,
            "device_name": None,
            "width": 1280,
            "height": 720,
            "fps": 30,
            "fourcc": None,
            "backend": None,
            "mirror": False,
            "model_path": "models/best_v2.pt",
            "conf": 0.25,
            "use_yolo": False,
            "tracker": {
                "min_frames": 3,
                "min_elapsed_s": 0.15,
                "min_iou": 0.35,
                "max_center_disp_norm": 0.25,
                "max_size_ratio": 1.6,
                "max_missed_frames": 2,
                "match_mode": "iou_or_disp",
            },
            "patchcore": {
                "model_path": "models/patchcore/patchcore_shared_v1.pt",
                "threshold_key": "max_f1",
                "custom_threshold": None,
                "gate_mode": "stable_once",
            },
        },
        "cam2": {
            "source_kind": "synthetic",
            "cam_index": 1,
            "device_id": None,
            "device_name": None,
            "width": 1280,
            "height": 720,
            "fps": 30,
            "fourcc": None,
            "backend": None,
            "mirror": False,
            "sim_qr_payload": "P001|HN",
            "qr_process_fps_limit": 10.0,
            "qr_time_budget_ms": 80.0,
            "qr_cooldown_s": 2.0,
        },
    },
    "ui": {
        "theme": "dark",
        "lang": "en",
        "active_workspace": "operations",
        "jog_duration_ms": 1000,
    },
}

_FIRMWARE_BACKED_KEYS = {"channels", "limits", "j5_pulse", "j5_motion_mode"}
_SAFETY_VERIFIED_KEYS = {"j5_limits_verified", "j5_pose_verified", "pose_seeded"}


def _validate_port(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProtocolError("COM port must be a string or null.")
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "simulator":
        return None
    if len(cleaned) > 64 or any(ch in cleaned for ch in "\r\n\x00"):
        raise ProtocolError("Invalid COM port name.")
    return cleaned


def _validate_baudrate(value):
    if type(value) is not int or value not in SUPPORTED_BAUDRATES:
        raise ProtocolError("Unsupported baud rate.")
    return value


def _validate_channels(value):
    if (
        not isinstance(value, list)
        or len(value) != 6
        or any(type(ch) is not int or not 0 <= ch <= 15 for ch in value)
        or len(set(value)) != 6
    ):
        raise ProtocolError("Channel map must be six unique integers in 0..15.")
    return list(value)


def _validate_limits(value):
    if (
        not isinstance(value, list)
        or len(value) != 6
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or type(pair[0]) is not int
            or type(pair[1]) is not int
            or not 0 <= pair[0] <= pair[1] <= 180
            for pair in value
        )
    ):
        raise ProtocolError("Joint limits must be six [min, max] integer pairs in 0..180.")
    return [list(pair) for pair in value]


def _validate_pulse(value):
    if not isinstance(value, dict):
        raise ProtocolError("J5 pulse range must be an object.")
    min_us = value.get("min_us")
    max_us = value.get("max_us")
    if type(min_us) is not int or type(max_us) is not int or not 400 <= min_us < max_us <= 2600:
        raise ProtocolError("J5 pulse bounds must satisfy 400 <= min_us < max_us <= 2600.")
    return {"min_us": min_us, "max_us": max_us}


def _validate_inversion(value):
    if not isinstance(value, list) or len(value) != 6 or any(type(v) is not bool for v in value):
        raise ProtocolError("Direction inversion must be six boolean flags.")
    return list(value)


def _validate_motion_mode(value):
    if value not in ("scurve", "direct"):
        raise ProtocolError("J5 motion mode must be 'scurve' or 'direct'.")
    return value


def _validate_resting_pose_inputs(value, limits):
    if not isinstance(value, list) or len(value) != 6:
        raise ProtocolError("Resting pose inputs must be a six-element list.")
    out = []
    for idx, item in enumerate(value):
        if item is None or item == "":
            out.append(None)
        elif type(item) is int:
            lo, hi = limits[idx]
            if not lo <= item <= hi:
                raise ProtocolError(f"Resting pose J{idx} ({item}) outside limits [{lo}, {hi}].")
            out.append(item)
        else:
            raise ProtocolError("Resting pose inputs must be integers or null.")
    return out


def _validate_model_path(value):
    if not isinstance(value, str) or not value.strip():
        raise ProtocolError("AI model path must be a non-empty relative path.")
    norm = value.strip().replace("\\", "/")
    posix = PurePosixPath(norm)
    if posix.is_absolute() or ".." in posix.parts or not norm.endswith(".pt"):
        raise ProtocolError("AI model path must be a safe relative .pt path without '..'.")
    return norm


def _validate_tracker_prefs(raw, current):
    base = deepcopy(current)
    if not isinstance(raw, dict):
        raise ProtocolError("Tracker preferences must be an object.")
    if "min_frames" in raw:
        v = raw["min_frames"]
        if type(v) is not int or not 1 <= v <= 30:
            raise ProtocolError("tracker.min_frames must be an integer in 1..30.")
        base["min_frames"] = v
    if "min_elapsed_s" in raw:
        v = raw["min_elapsed_s"]
        if type(v) not in (int, float) or not 0.0 <= float(v) <= 10.0:
            raise ProtocolError("tracker.min_elapsed_s must be in 0.0..10.0.")
        base["min_elapsed_s"] = round(float(v), 3)
    if "min_iou" in raw:
        v = raw["min_iou"]
        if type(v) not in (int, float) or not 0.0 <= float(v) <= 1.0:
            raise ProtocolError("tracker.min_iou must be in 0.0..1.0.")
        base["min_iou"] = round(float(v), 3)
    if "max_center_disp_norm" in raw:
        v = raw["max_center_disp_norm"]
        if type(v) not in (int, float) or not 0.0 <= float(v) <= 2.0:
            raise ProtocolError("tracker.max_center_disp_norm must be in 0.0..2.0.")
        base["max_center_disp_norm"] = round(float(v), 3)
    if "max_size_ratio" in raw:
        v = raw["max_size_ratio"]
        if type(v) not in (int, float) or not 1.05 <= float(v) <= 5.0:
            raise ProtocolError("tracker.max_size_ratio must be in 1.05..5.0.")
        base["max_size_ratio"] = round(float(v), 3)
    if "max_missed_frames" in raw:
        v = raw["max_missed_frames"]
        if type(v) is not int or not 0 <= v <= 30:
            raise ProtocolError("tracker.max_missed_frames must be an integer in 0..30.")
        base["max_missed_frames"] = v
    if "match_mode" in raw:
        if raw["match_mode"] not in ("iou_or_disp", "iou_and_disp", "iou_only"):
            raise ProtocolError("tracker.match_mode must be 'iou_or_disp', 'iou_and_disp', or 'iou_only'.")
        base["match_mode"] = raw["match_mode"]
    return base


def _validate_patchcore_prefs(raw, current):
    base = deepcopy(current)
    if not isinstance(raw, dict):
        raise ProtocolError("PatchCore preferences must be an object.")
    allowed = {"model_path", "threshold_key", "custom_threshold", "gate_mode"}
    extra = set(raw.keys()) - allowed
    if extra:
        raise ProtocolError(f"Unsupported PatchCore preference keys: {', '.join(sorted(extra))}.")
    if "model_path" in raw and raw["model_path"] is not None:
        v = raw["model_path"]
        if not isinstance(v, str) or not v.strip():
            raise ProtocolError("patchcore.model_path must be a non-empty relative path.")
        norm = v.strip().replace("\\", "/")
        posix = PurePosixPath(norm)
        if posix.is_absolute() or ".." in posix.parts or not (norm.endswith(".pt") or norm.endswith(".onnx")):
            raise ProtocolError("patchcore.model_path must be a safe relative .pt or .onnx path without '..'.")
        base["model_path"] = norm
    if "threshold_key" in raw and raw["threshold_key"] is not None:
        v = raw["threshold_key"]
        if v not in ("max_f1", "fpr_cap_5pct", "youden_j", "custom"):
            raise ProtocolError("patchcore.threshold_key must be 'max_f1', 'fpr_cap_5pct', 'youden_j', or 'custom'.")
        base["threshold_key"] = v
    if "custom_threshold" in raw:
        v = raw["custom_threshold"]
        if v is None or v == "":
            base["custom_threshold"] = None
        elif type(v) in (int, float) and 0.0 <= float(v) <= 10000.0:
            base["custom_threshold"] = round(float(v), 6)
        else:
            raise ProtocolError("patchcore.custom_threshold must be null or a number in 0.0..10000.0.")
    if "gate_mode" in raw and raw["gate_mode"] is not None:
        v = raw["gate_mode"]
        if v not in ("stable_once", "every_locked", "manual"):
            raise ProtocolError("patchcore.gate_mode must be 'stable_once', 'every_locked', or 'manual'.")
        base["gate_mode"] = v
    return base


def _validate_slot_prefs(slot_id, raw, current):
    base = deepcopy(current)
    if not isinstance(raw, dict):
        raise ProtocolError(f"{slot_id} preferences must be an object.")
    if "role" in raw or "pipeline" in raw:
        raise ProtocolError("Camera processing roles are fixed and cannot be overridden in preferences.")
    if slot_id == "cam2":
        for forbidden in ("use_yolo", "model_path", "conf", "tracker", "patchcore"):
            if forbidden in raw:
                raise ProtocolError(f"Cam 2 is fixed to QR-only and rejects '{forbidden}'.")
    if slot_id == "cam1":
        for forbidden in ("show_qr", "sim_qr_payload", "qr_process_fps_limit", "qr_time_budget_ms", "qr_cooldown_s"):
            if forbidden in raw:
                raise ProtocolError(f"Cam 1 is fixed to Parcel Inspection and rejects '{forbidden}'.")
    if "source_kind" in raw:
        if raw["source_kind"] not in ("synthetic", "folder", "cam"):
            raise ProtocolError(f"{slot_id}.source_kind must be 'synthetic', 'folder', or 'cam'.")
        base["source_kind"] = raw["source_kind"]
    if "cam_index" in raw:
        if type(raw["cam_index"]) is not int or not 0 <= raw["cam_index"] <= 32:
            raise ProtocolError(f"{slot_id}.cam_index must be an integer in 0..32.")
        base["cam_index"] = raw["cam_index"]
    if "device_id" in raw:
        v = raw["device_id"]
        if v is None or v == "":
            base["device_id"] = None
        elif isinstance(v, str) and len(v) <= 256 and "\x00" not in v:
            base["device_id"] = v.strip() or None
        else:
            raise ProtocolError(f"{slot_id}.device_id must be null or a string <= 256 chars.")
    if "device_name" in raw:
        v = raw["device_name"]
        if v is None or v == "":
            base["device_name"] = None
        elif isinstance(v, str) and len(v) <= 128 and "\x00" not in v:
            base["device_name"] = v.strip() or None
        else:
            raise ProtocolError(f"{slot_id}.device_name must be null or a string <= 128 chars.")
    for dim in ("width", "height"):
        if dim in raw:
            v = raw[dim]
            if type(v) is not int or not 160 <= v <= 3840:
                raise ProtocolError(f"{slot_id}.{dim} must be an integer in 160..3840.")
            base[dim] = v
    if "fps" in raw:
        v = raw["fps"]
        if type(v) not in (int, float) or not 1 <= float(v) <= 120:
            raise ProtocolError(f"{slot_id}.fps must be in 1..120.")
        base["fps"] = int(v) if type(v) is int else round(float(v), 2)
    if "fourcc" in raw:
        v = raw["fourcc"]
        if v is None or v == "":
            base["fourcc"] = None
        elif isinstance(v, str) and len(v) == 4 and v.isascii() and v.isalnum():
            base["fourcc"] = v.upper()
        else:
            raise ProtocolError(f"{slot_id}.fourcc must be null or 4 ASCII alphanumeric characters.")
    if "backend" in raw:
        v = raw["backend"]
        if v is None or v == "":
            base["backend"] = None
        elif isinstance(v, str) and v.lower() in ("dshow", "msmf", "default"):
            base["backend"] = v.lower()
        else:
            raise ProtocolError(f"{slot_id}.backend must be null, 'dshow', 'msmf', or 'default'.")
    if "mirror" in raw:
        if type(raw["mirror"]) is not bool:
            raise ProtocolError(f"{slot_id}.mirror must be boolean.")
        base["mirror"] = raw["mirror"]
    if slot_id == "cam1":
        if "model_path" in raw and raw["model_path"] is not None:
            base["model_path"] = _validate_model_path(raw["model_path"])
        if "conf" in raw:
            conf = raw["conf"]
            if type(conf) not in (int, float) or not 0.05 <= float(conf) <= 0.95:
                raise ProtocolError("cam1.conf must be in 0.05..0.95.")
            base["conf"] = round(float(conf), 2)
        if "use_yolo" in raw:
            if type(raw["use_yolo"]) is not bool:
                raise ProtocolError("cam1.use_yolo must be boolean.")
            base["use_yolo"] = raw["use_yolo"]
        if "tracker" in raw and raw["tracker"] is not None:
            base["tracker"] = _validate_tracker_prefs(raw["tracker"], base["tracker"])
        if "patchcore" in raw and raw["patchcore"] is not None:
            base["patchcore"] = _validate_patchcore_prefs(raw["patchcore"], base["patchcore"])
    else:
        if "sim_qr_payload" in raw:
            if not isinstance(raw["sim_qr_payload"], str) or len(raw["sim_qr_payload"]) > 128:
                raise ProtocolError("cam2.sim_qr_payload must be a string <= 128 chars.")
            base["sim_qr_payload"] = raw["sim_qr_payload"]
        if "qr_process_fps_limit" in raw:
            v = raw["qr_process_fps_limit"]
            if type(v) not in (int, float) or not 1.0 <= float(v) <= 30.0:
                raise ProtocolError("cam2.qr_process_fps_limit must be in 1.0..30.0.")
            base["qr_process_fps_limit"] = round(float(v), 2)
        if "qr_time_budget_ms" in raw:
            v = raw["qr_time_budget_ms"]
            if type(v) not in (int, float) or not 10.0 <= float(v) <= 250.0:
                raise ProtocolError("cam2.qr_time_budget_ms must be in 10.0..250.0.")
            base["qr_time_budget_ms"] = round(float(v), 2)
        if "qr_cooldown_s" in raw:
            v = raw["qr_cooldown_s"]
            if type(v) not in (int, float) or not 0.0 <= float(v) <= 30.0:
                raise ProtocolError("cam2.qr_cooldown_s must be in 0.0..30.0.")
            base["qr_cooldown_s"] = round(float(v), 2)
    return base


def _validate_vision_prefs(raw, current=None):
    base = deepcopy(current if current is not None else DEFAULT_UI_PREFS["vision"])
    if not isinstance(raw, dict):
        raise ProtocolError("Vision preferences must be an object.")
    if "role" in raw or "pipeline" in raw:
        raise ProtocolError("Camera processing roles are fixed and cannot be overridden in preferences.")
    if "source_kind" in raw:
        if raw["source_kind"] not in ("synthetic", "folder", "cam"):
            raise ProtocolError("Vision source_kind must be 'synthetic', 'folder', or 'cam'.")
        base["source_kind"] = raw["source_kind"]
    if "cam_index" in raw:
        if type(raw["cam_index"]) is not int or not 0 <= raw["cam_index"] <= 32:
            raise ProtocolError("Camera index must be an integer in 0..32.")
        base["cam_index"] = raw["cam_index"]
    if "model_path" in raw and raw["model_path"] is not None:
        base["model_path"] = _validate_model_path(raw["model_path"])
    if "conf" in raw:
        conf = raw["conf"]
        if type(conf) not in (int, float) or not 0.05 <= float(conf) <= 0.95:
            raise ProtocolError("Vision confidence must be in 0.05..0.95.")
        base["conf"] = round(float(conf), 2)
    if "show_qr" in raw:
        if type(raw["show_qr"]) is not bool:
            raise ProtocolError("show_qr must be boolean.")
        base["show_qr"] = raw["show_qr"]
    if "mirror" in raw:
        if type(raw["mirror"]) is not bool:
            raise ProtocolError("mirror must be boolean.")
        base["mirror"] = raw["mirror"]
    if "use_yolo" in raw:
        if type(raw["use_yolo"]) is not bool:
            raise ProtocolError("use_yolo must be boolean.")
        base["use_yolo"] = raw["use_yolo"]
    if "sim_qr_payload" in raw:
        if not isinstance(raw["sim_qr_payload"], str) or len(raw["sim_qr_payload"]) > 128:
            raise ProtocolError("sim_qr_payload must be a string <= 128 chars.")
        base["sim_qr_payload"] = raw["sim_qr_payload"]
    for slot_id in ("cam1", "cam2"):
        if slot_id in raw and raw[slot_id] is not None:
            base[slot_id] = _validate_slot_prefs(slot_id, raw[slot_id], base[slot_id])
    # Propagate legacy flat keys to their owning slot unless explicitly overridden in that slot dict.
    raw_c1 = raw.get("cam1") if isinstance(raw.get("cam1"), dict) else {}
    raw_c2 = raw.get("cam2") if isinstance(raw.get("cam2"), dict) else {}
    for key in ("model_path", "conf", "use_yolo"):
        if key in raw and raw[key] is not None and key not in raw_c1:
            base["cam1"][key] = base[key]
    if "sim_qr_payload" in raw and raw["sim_qr_payload"] is not None and "sim_qr_payload" not in raw_c2:
        base["cam2"]["sim_qr_payload"] = base["sim_qr_payload"]
    if "mirror" in raw and raw["mirror"] is not None:
        if "mirror" not in raw_c1:
            base["cam1"]["mirror"] = base["mirror"]
        if "mirror" not in raw_c2:
            base["cam2"]["mirror"] = base["mirror"]
    return base


def _validate_ui_section(raw, current=None):
    base = deepcopy(current if current is not None else DEFAULT_UI_PREFS["ui"])
    if not isinstance(raw, dict):
        raise ProtocolError("UI preferences must be an object.")
    if "theme" in raw:
        if raw["theme"] not in ("dark", "light"):
            raise ProtocolError("Theme must be 'dark' or 'light'.")
        base["theme"] = raw["theme"]
    if "lang" in raw:
        if raw["lang"] not in ("en", "vi"):
            raise ProtocolError("Language must be 'en' or 'vi'.")
        base["lang"] = raw["lang"]
    if "active_workspace" in raw:
        if raw["active_workspace"] not in ("operations", "teaching", "vision", "weighing", "hardware"):
            raise ProtocolError("Invalid active workspace.")
        base["active_workspace"] = raw["active_workspace"]
    if "jog_duration_ms" in raw:
        dur = raw["jog_duration_ms"]
        if type(dur) is not int or not 100 <= dur <= 10000:
            raise ProtocolError("jog_duration_ms must be an integer in 100..10000.")
        base["jog_duration_ms"] = dur
    return base


class ProfileStore:
    """Manages persistent hardware profile (.kilo-hmi/hardware.json) and UI preferences."""

    def __init__(self, state_dir, home_store, transition_store, map_store, hw_store):
        self.state_dir = Path(state_dir)
        self.home_store = Path(home_store)
        self.transition_store = Path(transition_store)
        self.map_store = Path(map_store)
        self.hw_store = Path(hw_store)
        self.ui_prefs_store = self.state_dir / "ui_prefs.json"
        self._io_lock = RLock()

    def _read_hardware_raw(self):
        try:
            with self.hw_store.open(encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or set(data) - {"arm1", "arm2"}:
            raise ProtocolError("Invalid server hardware config storage.")
        return data

    def _normalize_hardware(self, saved):
        merged = deepcopy(DEFAULT_HARDWARE_PROFILE)
        if isinstance(saved, dict):
            for key in merged:
                if key in saved and saved[key] is not None:
                    merged[key] = deepcopy(saved[key])
            if "port" in saved:
                merged["port"] = saved["port"]
            if "firmware" in saved:
                merged["firmware"] = saved["firmware"]
        merged["j5_limits_verified"] = bool(merged.get("j5_limits_verified", False))
        return merged

    def read_hardware(self):
        data = self._read_hardware_raw()
        return self._normalize_hardware(data.get(ACTIVE_ARM))

    def update_hardware_confirmed(self, patch):
        """Atomically persist firmware-confirmed or validated hardware fields to hardware.json['arm2']."""
        if not isinstance(patch, dict):
            raise ProtocolError("Hardware patch must be an object.")
        with self._io_lock, catalog_lock(self.hw_store):
            data = self._read_hardware_raw()
            existing = data.get(ACTIVE_ARM) or {}
            merged = {**existing, **patch}
            data[ACTIVE_ARM] = merged
            replace_json(self.hw_store, data)
        return self._normalize_hardware(merged)

    def read_ui_prefs(self):
        try:
            with self.ui_prefs_store.open(encoding="utf-8") as file:
                raw = json.load(file)
        except FileNotFoundError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        vision = _validate_vision_prefs(raw.get("vision", {}), DEFAULT_UI_PREFS["vision"])
        ui = _validate_ui_section(raw.get("ui", {}), DEFAULT_UI_PREFS["ui"])
        return {"vision": vision, "ui": ui}

    def update_ui_prefs(self, vision_patch=None, ui_patch=None):
        with self._io_lock, catalog_lock(self.ui_prefs_store):
            current = self.read_ui_prefs()
            next_vision = _validate_vision_prefs(vision_patch, current["vision"]) if vision_patch is not None else current["vision"]
            next_ui = _validate_ui_section(ui_patch, current["ui"]) if ui_patch is not None else current["ui"]
            prefs = {"vision": next_vision, "ui": next_ui}
            replace_json(self.ui_prefs_store, prefs)
        return prefs

    def update_host_preferences(self, body):
        """Persist only host/UI draft preferences; reject firmware-backed or safety-verified fields."""
        if not isinstance(body, dict):
            raise ProtocolError("Preferences payload must be an object.")
        if any(k in body for k in _FIRMWARE_BACKED_KEYS) or any(k in body for k in _SAFETY_VERIFIED_KEYS):
            raise ProtocolError("Firmware-backed settings and safety flags cannot be saved as unconfirmed preferences.")
        hw_section = body.get("hardware")
        if isinstance(hw_section, dict) and (
            any(k in hw_section for k in _FIRMWARE_BACKED_KEYS) or any(k in hw_section for k in _SAFETY_VERIFIED_KEYS)
        ):
            raise ProtocolError("Firmware-backed settings require firmware acknowledgement before persistence.")

        hw_patch = {}
        current_hw = self.read_hardware()
        if "port" in body:
            hw_patch["port"] = _validate_port(body["port"])
        if "baudrate" in body:
            hw_patch["baudrate"] = _validate_baudrate(body["baudrate"])
        if "direction_inversion" in body:
            hw_patch["direction_inversion"] = _validate_inversion(body["direction_inversion"])
        if "resting_pose_inputs" in body:
            hw_patch["resting_pose_inputs"] = _validate_resting_pose_inputs(
                body["resting_pose_inputs"],
                current_hw["limits"],
            )
        if hw_patch:
            self.update_hardware_confirmed(hw_patch)

        vision_patch = body.get("vision")
        ui_patch = body.get("ui")
        if vision_patch is not None or ui_patch is not None:
            self.update_ui_prefs(vision_patch=vision_patch, ui_patch=ui_patch)
        return self.read_full_saved()

    def read_full_saved(self):
        hw = self.read_hardware()
        prefs = self.read_ui_prefs()
        home = kilo_home_pose(self.home_store, limits=hw["limits"])
        transition = transition_pose(self.transition_store)
        return {
            "hardware": hw,
            "home": home,
            "transition": transition,
            "vision": prefs["vision"],
            "ui": prefs["ui"],
        }

    def export_profile(self):
        full = self.read_full_saved()
        hw_export = deepcopy(full["hardware"])
        hw_export["j5_limits_verified"] = False
        return {
            "version": "1.0",
            "kind": "kilo_arm_unified_profile",
            "hardware": hw_export,
            "home": full["home"]["angles"] if full["home"]["saved"] else None,
            "transition": full["transition"]["angles"] if full["transition"]["saved"] else None,
            "vision": deepcopy(full["vision"]),
            "ui": deepcopy(full["ui"]),
        }

    def import_profile(self, doc):
        if not isinstance(doc, dict) or doc.get("version") != "1.0" or doc.get("kind") != "kilo_arm_unified_profile":
            raise ProtocolError("Profile must be a valid Kilo-Arm v1.0 profile JSON.")
        hw_in = doc.get("hardware")
        if not isinstance(hw_in, dict):
            raise ProtocolError("Profile is missing 'hardware' configuration.")

        limits = _validate_limits(hw_in.get("limits", DEFAULT_HARDWARE_PROFILE["limits"]))
        channels = _validate_channels(hw_in.get("channels", DEFAULT_HARDWARE_PROFILE["channels"]))
        pulse = _validate_pulse(hw_in.get("j5_pulse", DEFAULT_HARDWARE_PROFILE["j5_pulse"]))
        inversion = _validate_inversion(hw_in.get("direction_inversion", DEFAULT_HARDWARE_PROFILE["direction_inversion"]))
        motion_mode = _validate_motion_mode(hw_in.get("j5_motion_mode", "scurve"))
        resting = _validate_resting_pose_inputs(
            hw_in.get("resting_pose_inputs", DEFAULT_HARDWARE_PROFILE["resting_pose_inputs"]),
            limits,
        )
        port = _validate_port(hw_in.get("port"))
        baudrate = _validate_baudrate(hw_in.get("baudrate", 115200))
        firmware = hw_in.get("firmware")
        if firmware is not None and (not isinstance(firmware, str) or len(firmware) > 64):
            raise ProtocolError("Invalid firmware identifier in profile.")

        vision_prefs = _validate_vision_prefs(doc.get("vision", {}), DEFAULT_UI_PREFS["vision"])
        ui_prefs = _validate_ui_section(doc.get("ui", {}), DEFAULT_UI_PREFS["ui"])

        home_angles = doc.get("home")
        if home_angles is not None:
            if not isinstance(home_angles, list) or len(home_angles) != 6 or any(type(a) is not int for a in home_angles):
                raise ProtocolError("Profile Home pose must be six integer angles or null.")
            for idx, angle in enumerate(home_angles):
                lo, hi = limits[idx]
                if not lo <= angle <= hi:
                    raise ProtocolError(f"Profile Home J{idx} ({angle}) outside limits [{lo}, {hi}].")

        trans_angles = doc.get("transition")
        if trans_angles is not None:
            if not isinstance(trans_angles, list) or len(trans_angles) != 6 or any(type(a) is not int or not 0 <= a <= 180 for a in trans_angles):
                raise ProtocolError("Profile Transition pose must be six integer angles in 0..180 or null.")

        # Persist validated configuration; always reset safety verification flags.
        self.update_hardware_confirmed({
            "port": port,
            "baudrate": baudrate,
            "channels": channels,
            "limits": limits,
            "j5_pulse": pulse,
            "direction_inversion": inversion,
            "j5_motion_mode": motion_mode,
            "resting_pose_inputs": resting,
            "firmware": firmware,
            "j5_limits_verified": False,
        })
        saved_channel_map(self.map_store, channels)
        self.update_ui_prefs(vision_patch=vision_prefs, ui_patch=ui_prefs)

        with catalog_lock(self.home_store):
            if home_angles is None:
                if self.home_store.exists():
                    self.home_store.unlink()
            else:
                replace_json(self.home_store, {"arm2": list(home_angles)})

        with catalog_lock(self.transition_store):
            if trans_angles is None:
                if self.transition_store.exists():
                    self.transition_store.unlink()
            else:
                replace_json(self.transition_store, {"arm2": list(trans_angles)})

        return self.read_full_saved()

    def reset_defaults(self):
        with self._io_lock, catalog_lock(self.hw_store):
            data = self._read_hardware_raw()
            data[ACTIVE_ARM] = deepcopy(DEFAULT_HARDWARE_PROFILE)
            replace_json(self.hw_store, data)
        with self._io_lock, catalog_lock(self.ui_prefs_store):
            replace_json(self.ui_prefs_store, deepcopy(DEFAULT_UI_PREFS))
        for store in (self.home_store, self.transition_store, self.map_store):
            with catalog_lock(store):
                if store.exists():
                    store.unlink()
        return self.read_full_saved()
