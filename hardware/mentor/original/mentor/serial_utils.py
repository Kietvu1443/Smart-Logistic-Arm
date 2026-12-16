"""
serial_utils.py
Utility module for UART communication between Python server and ESP32-S3.

Bổ sung:
  - Validate payload JSON cho scenarios (import từ bên ngoài)
  - Helper đọc/ghi file scenarios.json
  - Validate + encode/decode lệnh SETHOME (đặt vị trí home)
"""
import serial
import serial.tools.list_ports
import threading
import time
import queue
import json
import os
from typing import Optional, Callable, List, Dict, Any, Tuple


# ============================================================================
# SCENARIOS JSON HELPERS
# ============================================================================
SCENARIO_JSON_VERSION = "2.0"
SCENARIO_FILE_DEFAULT = "scenarios.json"
SCENARIOS_DIR_DEFAULT = "scenarios"  # folder chứa từng file kịch bản
SERVO_COUNT_PER_STEP = 6  # 6 DOF: Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper
SERVO_MIN = 0
SERVO_MAX = 180


# Vị trí để chèn thêm khi migrate step cũ (5 DOF) sang 6 DOF.
# Pad thêm 90° ở index 4 (Tool Rotate) - giữ nguyên Gripper ở cuối.
LEGACY_PAD_INSERT_AT = 4
LEGACY_PAD_DEFAULT_VALUE = 90


def _coerce_int(value, default=None):
    """Ép một giá trị thành int (chấp nhận số, chuỗi số). Trả về default nếu fail."""
    if isinstance(value, bool):  # bool là subclass của int, loại trừ trước
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except Exception:
            return default
    if isinstance(value, float):
        return int(value)
    return default


def validate_scenario_steps(steps: Any) -> Tuple[bool, str, Any]:
    """
    Validate + convert một list các step cho 1 màu.

    Args:
        steps: list các step, mỗi step là list/tuple 5-6 số (servo angle).

    Returns:
        (ok, error_message, normalized_steps)
        - ok=True  -> normalized_steps là list[list[int]] đã clean
        - ok=False -> normalized_steps=None, error_message mô tả lỗi

    Migration:
        - Legacy 5-DOF step [b,s,e,w,g] -> pad thêm 90 ở vị trí index 4 (Tool Rotate)
          -> [b,s,e,w,90,g]
        - Step có >SERVO_COUNT_PER_STEP phần tử -> bị reject (lỗi)
    """
    if not isinstance(steps, list):
        return False, "steps phải là list", None
    if len(steps) == 0:
        return True, "", []  # cho phép rỗng (kịch bản chưa cấu hình)

    cleaned = []
    for idx, step in enumerate(steps):
        if not isinstance(step, (list, tuple)):
            return False, f"step[{idx}] không phải list/tuple", None

        # Migration: step cũ 5-DOF -> 6-DOF (pad 90 ở index 4)
        if len(step) == SERVO_COUNT_PER_STEP - 1:
            step = list(step)
            step.insert(LEGACY_PAD_INSERT_AT, LEGACY_PAD_DEFAULT_VALUE)
        elif len(step) != SERVO_COUNT_PER_STEP:
            return False, (f"step[{idx}] phải có đúng {SERVO_COUNT_PER_STEP} giá trị "
                           f"(base, shoulder, elbow, wrist, tool_rotate, gripper), "
                           f"hiện có {len(step)}"), None

        new_step = []
        for j, val in enumerate(step):
            iv = _coerce_int(val)
            if iv is None:
                return False, f"step[{idx}][{j}] không phải số: {val!r}", None
            if iv < SERVO_MIN or iv > SERVO_MAX:
                return False, (f"step[{idx}][{j}]={iv} ngoài khoảng "
                               f"[{SERVO_MIN}..{SERVO_MAX}]"), None
            new_step.append(iv)
        cleaned.append(new_step)
    return True, "", cleaned


def prepare_scenarios_payload(data: Any) -> Tuple[bool, str, Dict[str, list]]:
    """
    Chuẩn hoá payload import từ bên ngoài.

    Chấp nhận 2 dạng:
      1) {"scenarios": {"red_cube": [[...], ...], "white_cube": [...], "yellow_cube": [...]}}
      2) {"red_cube": [[...], ...], ...}   (rút gọn, không có key "scenarios")

    Returns:
        (ok, error_message, scenarios_dict) với scenarios_dict đã validate.
        Chỉ chứa các color hợp lệ trong CUBE_CLASSES (import script sẽ truyền vào).
    """
    if not isinstance(data, dict):
        return False, "payload phải là JSON object", {}

    # Lấy phần scenarios
    if "scenarios" in data and isinstance(data["scenarios"], dict):
        raw = data["scenarios"]
    else:
        raw = data

    if not isinstance(raw, dict):
        return False, "scenarios phải là object", {}

    out: Dict[str, list] = {}
    for color, steps in raw.items():
        ok, err, normalized = prepare_scenarios_payload_single_color(color, steps)
        if not ok:
            return False, err, {}
        if normalized is not None:
            out[color] = normalized
    return True, "", out


def prepare_scenarios_payload_single_color(color: str, steps: Any) -> Tuple[bool, str, Any]:
    """Validate 1 color. Nếu color lạ -> trả về ok=True, normalized=None để bỏ qua."""
    if not isinstance(color, str):
        return False, "color phải là string", None
    if color == "scenarios" or color.startswith("_"):
        return True, "", None  # bỏ qua metadata field
    ok, err, normalized = validate_scenario_steps(steps)
    if not ok:
        return False, f"[{color}] {err}", None
    return True, "", normalized


def load_scenarios_from_disk(path: str = SCENARIO_FILE_DEFAULT) -> Tuple[bool, str, Dict[str, list]]:
    """
    Đọc file JSON scenarios từ đĩa.
    Returns: (ok, message, scenarios_dict)
    """
    if not os.path.exists(path):
        return False, f"Không tìm thấy file: {path}", {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return False, f"File JSON không hợp lệ: {e}", {}
    except Exception as e:
        return False, f"Không đọc được file: {e}", {}

    ok, err, scenarios = prepare_scenarios_payload(data)
    if not ok:
        return False, f"Payload không hợp lệ: {err}", {}
    return True, f"Đã load {len(scenarios)} màu từ {path}", scenarios


def save_scenarios_to_disk(scenarios: Dict[str, list], path: str = SCENARIO_FILE_DEFAULT) -> Tuple[bool, str]:
    """Ghi scenarios ra file JSON (pretty-print)."""
    try:
        payload = {
            "version": SCENARIO_JSON_VERSION,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "scenarios": scenarios,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True, f"Đã lưu {len(scenarios)} màu vào {path}"
    except Exception as e:
        return False, f"Không ghi được file: {e}"


# ============================================================================
# SCENARIOS FOLDER (mỗi kịch bản 1 file .json)
# ============================================================================
import re as _re


def _sanitize_scenario_name(name: str) -> str:
    """
    Chuẩn hoá tên kịch bản để làm tên file an toàn:
      - Bỏ ký tự đặc biệt, chỉ giữ a-z, A-Z, 0-9, _, -, .
      - Thay space bằng _
      - Không cho phép rỗng -> trả "untitled"
      - Bỏ đuôi .json nếu có
    """
    if not isinstance(name, str):
        name = str(name)
    name = name.strip()
    if name.lower().endswith(".json"):
        name = name[:-5]
    name = _re.sub(r"\s+", "_", name)
    name = _re.sub(r"[^A-Za-z0-9_\-.]", "", name)
    if not name:
        name = "untitled"
    return name[:80]  # giới hạn độ dài


def list_scenario_files(dir_path: str = SCENARIOS_DIR_DEFAULT) -> Tuple[bool, str, list]:
    """
    Liệt kê tất cả file kịch bản trong folder.
    Returns: (ok, message, [ {name, file, target_color, step_count, updated_at}, ... ])
    """
    out = []
    if not os.path.isdir(dir_path):
        return True, f"Folder {dir_path} chưa tồn tại", []
    for fn in sorted(os.listdir(dir_path)):
        if not fn.lower().endswith(".json"):
            continue
        full = os.path.join(dir_path, fn)
        if not os.path.isfile(full):
            continue
        try:
            with open(full, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            out.append({
                "name": fn[:-5],
                "file": fn,
                "target_color": None,
                "step_count": 0,
                "updated_at": None,
                "error": f"Lỗi đọc file: {e}",
            })
            continue
        steps = data.get("steps")
        if not isinstance(steps, list):
            steps = []
        out.append({
            "name": data.get("name", fn[:-5]),
            "file": fn,
            "target_color": data.get("target_color"),
            "step_count": len(steps),
            "created_at": data.get("created_at"),
            "updated_at": data.get("updated_at"),
        })
    return True, f"Tìm thấy {len(out)} kịch bản", out


def load_scenario_file(filename: str, dir_path: str = SCENARIOS_DIR_DEFAULT) -> Tuple[bool, str, Any]:
    """
    Đọc 1 file kịch bản trong folder theo tên file (đã sanitize).
    Returns: (ok, message, scenario_dict)
    """
    safe = _sanitize_scenario_name(filename)
    safe = safe if safe.lower().endswith(".json") else safe + ".json"
    full = os.path.join(dir_path, safe)
    if not os.path.isfile(full):
        return False, f"Không tìm thấy file: {full}", None
    try:
        with open(full, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return False, f"Lỗi đọc file: {e}", None
    # Validate steps (nếu có)
    steps = data.get("steps")
    if isinstance(steps, list) and len(steps) > 0:
        ok, err, normalized = validate_scenario_steps(steps)
        if not ok:
            return False, f"File kịch bản không hợp lệ: {err}", None
        data["steps"] = normalized
    return True, f"Đã load {safe}", data


def save_scenario_file(name: str, scenario: Dict[str, Any],
                       dir_path: str = SCENARIOS_DIR_DEFAULT) -> Tuple[bool, str]:
    """
    Lưu 1 kịch bản vào file trong folder.
    scenario phải có dạng: {name, target_color, steps: [[..]], ...}
    """
    safe = _sanitize_scenario_name(name)
    fname = safe if safe.lower().endswith(".json") else safe + ".json"
    # Validate steps
    steps = scenario.get("steps", [])
    if not isinstance(steps, list):
        return False, "steps phải là list", ""
    if len(steps) > 0:
        ok, err, normalized = validate_scenario_steps(steps)
        if not ok:
            return False, err, ""
        steps = normalized
    # Đảm bảo folder tồn tại
    os.makedirs(dir_path, exist_ok=True)
    # Cập nhật metadata
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    payload = {
        "version": SCENARIO_JSON_VERSION,
        "name": scenario.get("name") or safe,
        "target_color": scenario.get("target_color"),
        "created_at": scenario.get("created_at") or now,
        "updated_at": now,
        "steps": steps,
    }
    full = os.path.join(dir_path, fname)
    try:
        with open(full, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True, f"Đã lưu kịch bản '{payload['name']}' vào {full}"
    except Exception as e:
        return False, f"Lỗi ghi file: {e}", ""


def delete_scenario_file(filename: str, dir_path: str = SCENARIOS_DIR_DEFAULT) -> Tuple[bool, str]:
    """Xóa 1 file kịch bản trong folder."""
    safe = _sanitize_scenario_name(filename)
    fname = safe if safe.lower().endswith(".json") else safe + ".json"
    full = os.path.join(dir_path, fname)
    if not os.path.isfile(full):
        return False, f"Không tìm thấy file: {full}", ""
    try:
        os.remove(full)
        return True, f"Đã xóa {full}"
    except Exception as e:
        return False, f"Lỗi xóa file: {e}"


# ============================================================================
# PCA CHANNEL MAP HELPERS
# ============================================================================
PCA_MAP_FILE_DEFAULT = "pca_map.json"
PCA_CHANNELS_TOTAL = 16  # PCA9685 có 16 channel (0..15)


def build_setmap_command(channels) -> str:
    """Encode mapping array thành UART command `SETMAP:c0,c1,...,cN`."""
    parts = [str(int(max(0, min(PCA_CHANNELS_TOTAL - 1, _coerce_int(c, 0))))) for c in channels]
    return f"SETMAP:{','.join(parts)}"


def parse_map_message(message: str):
    """
    Parse message MAP:... / MAP_SET:... từ firmware.
    Returns: list[int] các channel theo thứ tự servo 0..N-1, hoặc None.
    """
    if not isinstance(message, str):
        return None
    msg = message.strip()
    if not (msg.startswith("MAP:") or msg.startswith("MAP_SET:")):
        return None
    body = msg.split(":", 1)[1]
    out = []
    for a in body.split(","):
        v = _coerce_int(a.strip())
        if v is None or v < 0 or v >= PCA_CHANNELS_TOTAL:
            return None
        out.append(int(v))
    return out


def load_pca_map_from_disk(path: str = PCA_MAP_FILE_DEFAULT) -> Tuple[bool, str, list]:
    """Đọc PCA map từ file JSON. Format: {"channels": [0,1,2,3,4,6], "version": "1.0"}"""
    if not os.path.exists(path):
        return False, f"Không tìm thấy file: {path}", []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return False, f"File JSON không hợp lệ: {e}", []
    except Exception as e:
        return False, f"Không đọc được file: {e}", []

    if not isinstance(data, dict) or "channels" not in data:
        return False, "File không có key 'channels'", []
    chs = data["channels"]
    if not isinstance(chs, list) or len(chs) == 0:
        return False, "'channels' phải là list không rỗng", []
    cleaned = []
    for i, v in enumerate(chs):
        iv = _coerce_int(v)
        if iv is None or iv < 0 or iv >= PCA_CHANNELS_TOTAL:
            return False, f"channels[{i}]={v!r} không hợp lệ (cần 0..{PCA_CHANNELS_TOTAL-1})", []
        cleaned.append(int(iv))
    return True, f"Đã load map từ {path}", cleaned


def save_pca_map_to_disk(channels, path: str = PCA_MAP_FILE_DEFAULT) -> Tuple[bool, str]:
    """Ghi PCA map ra file JSON."""
    try:
        payload = {
            "version": SCENARIO_JSON_VERSION,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "channels": list(int(c) for c in channels),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True, f"Đã lưu map vào {path}"
    except Exception as e:
        return False, f"Không ghi được file: {e}"


# ============================================================================
# SERVO LIMITS HELPERS
# ============================================================================
SERVO_LIMITS_FILE_DEFAULT = "servo_limits.json"
SERVO_LIMITS_COUNT = 6  # 6 DOF: Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper

# Mac dinh: servo 0..4 chay full 0..180; servo 5 (Gripper) bi gioi han hep
# vi ham kep khong chiu duoc goc ngoai dai nay.
DEFAULT_SERVO_LIMITS = {
    0: {"min": 0, "max": 180},
    1: {"min": 0, "max": 180},
    2: {"min": 0, "max": 180},
    3: {"min": 0, "max": 180},
    4: {"min": 0, "max": 180},
    5: {"min": 70, "max": 105},
}


def default_servo_limits() -> Dict[int, Dict[str, int]]:
    """Tra ve ban sao cua gioi han mac dinh (de khong sua truc tiep global)."""
    return {idx: dict(lim) for idx, lim in DEFAULT_SERVO_LIMITS.items()}


def prepare_servo_limits_payload(data: Any) -> Tuple[bool, str, Dict[int, Dict[str, int]]]:
    """
    Chuan hoa payload gioi han servo.

    Chap nhan:
      - {"limits": {"0": {"min": 0, "max": 180}, ...}}
      - {"limits": {"0": [0, 180], ...}}
      - {"0": {"min": 0, "max": 180}, ...}
      - list 6 phan tu [min, max] theo thu tu servo 0..5

    Returns: (ok, error_message, {servo_index: {"min": int, "max": int}})
    """
    if not isinstance(data, (dict, list)):
        return False, "payload phai la object hoac list", {}

    raw = data
    if isinstance(data, dict):
        if "limits" in data:
            raw = data["limits"]
        elif "servo_limits" in data:
            raw = data["servo_limits"]
        else:
            raw = data

    limits: Dict[int, Dict[str, int]] = {}

    if isinstance(raw, list):
        if len(raw) != SERVO_LIMITS_COUNT:
            return False, f"'limits' phai co {SERVO_LIMITS_COUNT} phan tu (servo 0..{SERVO_LIMITS_COUNT-1})", {}
        items = list(enumerate(raw))
    elif isinstance(raw, dict):
        items = []
        for key, value in raw.items():
            idx = _coerce_int(key)
            if idx is None or idx < 0 or idx >= SERVO_LIMITS_COUNT:
                return False, f"servo index {key!r} khong hop le (can 0..{SERVO_LIMITS_COUNT-1})", {}
            items.append((idx, value))
    else:
        return False, "'limits' phai la object hoac list", {}

    for idx, value in items:
        lo = hi = None
        if isinstance(value, dict):
            lo = _coerce_int(value.get("min"))
            hi = _coerce_int(value.get("max"))
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            lo = _coerce_int(value[0])
            hi = _coerce_int(value[1])
        else:
            return False, f"limits[{idx}] phai la {{min,max}} hoac [min,max]", {}

        if lo is None or hi is None:
            return False, f"limits[{idx}] thieu gia tri min/max hop le", {}
        if lo < SERVO_MIN or hi > SERVO_MAX:
            return False, f"limits[{idx}] nam ngoai khoang servo [{SERVO_MIN}..{SERVO_MAX}]", {}
        if lo > hi:
            return False, f"limits[{idx}]: min ({lo}) khong duoc lon hon max ({hi})", {}
        limits[idx] = {"min": int(lo), "max": int(hi)}

    if not limits:
        return False, "payload khong chua gioi han nao", {}
    return True, "", limits


def load_servo_limits_from_disk(path: str = SERVO_LIMITS_FILE_DEFAULT) -> Tuple[bool, str, Dict[int, Dict[str, int]]]:
    """Doc gioi han servo tu file JSON."""
    if not os.path.exists(path):
        return False, f"Khong tim thay file: {path}", {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return False, f"File JSON khong hop le: {e}", {}
    except Exception as e:
        return False, f"Khong doc duoc file: {e}", {}

    ok, err, limits = prepare_servo_limits_payload(data)
    if not ok:
        return False, f"Payload khong hop le: {err}", {}
    return True, f"Da load gioi han servo tu {path}", limits


def save_servo_limits_to_disk(limits: Dict[int, Dict[str, int]],
                               path: str = SERVO_LIMITS_FILE_DEFAULT) -> Tuple[bool, str]:
    """Ghi gioi han servo ra file JSON."""
    try:
        payload = {
            "version": SCENARIO_JSON_VERSION,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "limits": {str(int(idx)): {"min": int(lim["min"]), "max": int(lim["max"])}
                       for idx, lim in sorted(limits.items())},
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True, f"Da luu gioi han servo vao {path}"
    except Exception as e:
        return False, f"Khong ghi duoc file: {e}"


# ============================================================================
# HOME POSITION HELPERS
# ============================================================================
HOME_FILE_DEFAULT = "home.json"
EXPECTED_HOME_CHANNEL_COUNT = 6  # SERVO_COUNT trên firmware (6 DOF)


def build_sethome_command(angles, delay_ms: int = 0) -> str:
    """Encode home position thành UART command `SETHOME:a1,a2,a3,a4,a5|delay_ms`."""
    parts = [str(int(max(0, min(180, _coerce_int(a, 0))))) for a in angles]
    d = max(0, min(10000, int(_coerce_int(delay_ms, 0))))
    return f"SETHOME:{','.join(parts)}|{d}"


def parse_home_message(message: str):
    """
    Parse message từ firmware về home.
    Format: "HOME:a1,a2,a3,a4,a5|delay_ms"  hoặc  "HOME_SET:..." (cùng format)
    Returns: dict {channels, angles, delay_ms} hoặc None nếu không khớp.
    """
    if not isinstance(message, str):
        return None
    msg = message.strip()
    if not (msg.startswith("HOME:") or msg.startswith("HOME_SET:")):
        return None
    body = msg.split(":", 1)[1]
    angles_part = body
    delay_ms = 0
    if "|" in body:
        angles_part, delay_str = body.split("|", 1)
        delay_ms = _coerce_int(delay_str.strip(), 0) or 0
    angles = []
    for a in angles_part.split(","):
        v = _coerce_int(a.strip())
        if v is None:
            return None
        angles.append(int(v))
    if len(angles) != EXPECTED_HOME_CHANNEL_COUNT:
        return None
    return {
        "channels": list(range(len(angles))),
        "angles": angles,
        "delay_ms": int(delay_ms),
    }


def prepare_home_payload(data: Any) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Chuẩn hoá JSON home position.
    Input có thể là:
      - {"channels": [...], "angles": [...], "delay_ms": N}
      - {"angles": [...], "delay_ms": N}
      - list các số: [a1, a2, a3, a4, a5] (mặc định delay_ms=0)
    Returns: (ok, error_message, normalized_dict)
    """
    if isinstance(data, list):
        angles_raw = data
        channels = list(range(len(angles_raw)))
        delay_ms = 0
    elif isinstance(data, dict):
        if "angles" not in data:
            return False, "payload phải có key 'angles'", {}
        angles_raw = data["angles"]
        channels = data.get("channels") or list(range(len(angles_raw)))
        delay_ms = _coerce_int(data.get("delay_ms", 0), 0) or 0
    else:
        return False, "payload phải là object hoặc list", {}

    if not isinstance(angles_raw, list):
        return False, "'angles' phải là list", {}

    # Pad nếu thiếu (legacy 5-DOF home -> 6-DOF)
    truncated = False
    padded = False
    if len(angles_raw) < EXPECTED_HOME_CHANNEL_COUNT:
        # Chèn thêm giá trị mặc định (90°) ở vị trí LEGACY_PAD_INSERT_AT
        while len(angles_raw) < EXPECTED_HOME_CHANNEL_COUNT:
            angles_raw.insert(LEGACY_PAD_INSERT_AT, LEGACY_PAD_DEFAULT_VALUE)
        channels = list(range(EXPECTED_HOME_CHANNEL_COUNT))
        padded = True
    elif len(angles_raw) > EXPECTED_HOME_CHANNEL_COUNT:
        angles_raw = angles_raw[:EXPECTED_HOME_CHANNEL_COUNT]
        channels = (channels or list(range(len(angles_raw))))[:EXPECTED_HOME_CHANNEL_COUNT]
        truncated = True

    clean_angles = []
    for i, v in enumerate(angles_raw):
        iv = _coerce_int(v)
        if iv is None:
            return False, f"angles[{i}] không phải số: {v!r}", {}
        if iv < SERVO_MIN or iv > SERVO_MAX:
            return False, f"angles[{i}]={iv} ngoài khoảng [{SERVO_MIN}..{SERVO_MAX}]", {}
        clean_angles.append(iv)

    clean_channels = []
    for i, c in enumerate(channels):
        ic = _coerce_int(c)
        if ic is None:
            return False, f"channels[{i}] không phải số: {c!r}", {}
        clean_channels.append(ic)

    delay_ms = max(0, min(10000, int(delay_ms)))
    return True, "", {
        "channels": clean_channels,
        "angles": clean_angles,
        "delay_ms": delay_ms,
        "truncated": truncated,
        "padded": padded,
    }


def load_home_from_disk(path: str = HOME_FILE_DEFAULT) -> Tuple[bool, str, Dict[str, Any]]:
    """Đọc home position từ file JSON."""
    if not os.path.exists(path):
        return False, f"Không tìm thấy file: {path}", {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return False, f"File JSON không hợp lệ: {e}", {}
    except Exception as e:
        return False, f"Không đọc được file: {e}", {}

    ok, err, home = prepare_home_payload(data)
    if not ok:
        return False, f"Payload không hợp lệ: {err}", {}
    return True, f"Đã load home từ {path}", home


def save_home_to_disk(home: Dict[str, Any], path: str = HOME_FILE_DEFAULT) -> Tuple[bool, str]:
    """Ghi home position ra file JSON."""
    try:
        payload = {
            "version": SCENARIO_JSON_VERSION,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            **home,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return True, f"Đã lưu home vào {path}"
    except Exception as e:
        return False, f"Không ghi được file: {e}"


def list_serial_ports() -> List[Dict[str, str]]:
    """
    Quét tất cả COM port (hoặc /dev/tty*) đang có trên máy.

    Returns:
        List of dict: [{"device": "COM3", "description": "USB Serial", "vid": "0x1234", "pid": "0x5678"}, ...]
    """
    ports = []
    try:
        for p in serial.tools.list_ports.comports():
            ports.append({
                "device": p.device,
                "description": p.description or "",
                "manufacturer": p.manufacturer or "",
                "vid": hex(p.vid) if p.vid is not None else "",
                "pid": hex(p.pid) if p.pid is not None else "",
                "is_esp32_native_usb": is_esp32_native_usb(p),
            })
    except Exception as e:
        print(f"[serial_utils] Error listing ports: {e}")
    return ports


# ESP32-S3 native USB dùng VID 0x303A.  Trên Windows, interface này được
# driver "USB Serial Device" (usbser.sys) gắn vào một CDC-ACM KHÔNG hỗ trợ
# SetCommState, nên mọi lệnh đổi baud rate đều fail với WinError 31
# ("A device attached to the system is not functioning").  Board có thể vẫn
# liệt kê port này nhưng không dùng được để giao tiếp UART thật.
ESP32_NATIVE_USB_VID = 0x303A


def is_esp32_native_usb(port_info) -> bool:
    """True nếu port là native USB của ESP32 (VID 0x303A)."""
    vid = getattr(port_info, "vid", None)
    return vid == ESP32_NATIVE_USB_VID


def describe_serial_error(error: str, port: str = "") -> str:
    """
    Dịch lỗi mở serial port sang thông điệp tiếng Việt dễ hành động.

    Lỗi phổ biến trên Windows:
      - "Access is denied" (WinError 5)      -> port đang bị tiến trình khác giữ.
      - "A device attached to the system is not functioning" (WinError 31)
        + ESP32-S3 native USB                -> driver CDC không hỗ trợ đổi baud.
      - "cannot find the file" (WinError 2)  -> board vừa rút/cắm lại, port đổi số.
    """
    text = (error or "").lower()
    where = f" ({port})" if port else ""

    if "access is denied" in text or "permissionerror" in text:
        return (f"Port bị truy cập bị từ chối{where}. Một tiến trình khác đang "
                f"giữ port này — hãy đóng Serial Monitor / Arduino IDE / script "
                f"cũ rồi thử lại.")
    if "not functioning" in text or "cannot configure port" in text:
        return (f"Không cấu hình được port{where}. Nếu đây là ESP32-S3 native "
                f"USB (VID 0x303A), driver CDC của Windows không hỗ trợ đổi baud "
                f"rate — hãy chọn cổng USB-UART bridge (CH343/CP210x) thay vì "
                f"cổng native USB.")
    if "cannot find the file" in text or "filenotfounderror" in text:
        return (f"Không tìm thấy port{where}. Board có thể vừa được rút/cắm lại "
                f"và đổi số COM — hãy bấm nút quét lại danh sách port.")
    if "resource busy" in text or "device is busy" in text:
        return f"Port đang bị dùng{where}. Hãy đóng các ứng dụng đang mở serial rồi thử lại."
    return f"Không mở được port{where}: {error}"


class SerialConnection:
    """
    Quản lý kết nối UART đến ESP32-S3.
    - Thread-safe send/receive
    - Tự động reconnect khi mất kết nối
    - Cung cấp callback khi nhận được line mới
    """

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.1):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.serial: Optional[serial.Serial] = None
        self._rx_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._rx_callbacks: List[Callable[[str], None]] = []
        self._lock = threading.Lock()
        self._rx_queue = queue.Queue()
        self.is_open = False
        # Lưu lỗi mở port gần nhất để API báo nguyên nhân cụ thể cho UI.
        self.last_error = ""

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------
    def connect(self) -> bool:
        """Mở kết nối UART."""
        try:
            # ESP32-S3 development boards commonly wire DTR/RTS to EN/BOOT.
            # Opening a port with the usual automatic DTR toggle can therefore
            # put a running robot board into DOWNLOAD mode.  Configure both
            # control lines *before* opening and never pulse them here.
            self.serial = serial.Serial(
                port=None,
                baudrate=self.baudrate,
                timeout=self.timeout,
                write_timeout=1.0,
            )
            try:
                self.serial.setDTR(False)
                self.serial.setRTS(False)
            except Exception:
                pass
            self.serial.port = self.port
            self.serial.open()
            self.is_open = True
            self.last_error = ""
            self._stop_event.clear()
            self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
            self._rx_thread.start()
            print(f"[SerialConnection] Connected to {self.port} @ {self.baudrate}")
            return True
        except Exception as e:
            self.last_error = str(e)
            print(f"[SerialConnection] Failed to open {self.port}: {e}")
            self.is_open = False
            return False

    def disconnect(self):
        """Đóng kết nối UART."""
        self._stop_event.set()
        if self._rx_thread and self._rx_thread.is_alive():
            self._rx_thread.join(timeout=1.0)
        with self._lock:
            if self.serial and self.serial.is_open:
                try:
                    self.serial.close()
                except Exception:
                    pass
        self.is_open = False
        print(f"[SerialConnection] Disconnected from {self.port}")

    # ------------------------------------------------------------------
    # Send / Receive
    # ------------------------------------------------------------------
    def send(self, line: str) -> bool:
        """
        Gửi 1 line lệnh (kết thúc bằng \\n).
        Trả về True nếu gửi thành công.
        """
        if not self.is_open or not self.serial:
            print(f"[SerialConnection] Cannot send, port not open")
            return False
        try:
            payload = (line + "\n").encode("utf-8")
            with self._lock:
                self.serial.write(payload)
                self.serial.flush()
            return True
        except Exception as e:
            print(f"[SerialConnection] Send error: {e}")
            self.is_open = False
            return False

    def read_line(self, timeout: float = 0.5) -> Optional[str]:
        """
        Đọc 1 line từ buffer (không block).
        Trả về None nếu không có gì trong khoảng timeout.
        """
        try:
            return self._rx_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self):
        """Xóa toàn bộ line đang chờ trong buffer."""
        while True:
            try:
                self._rx_queue.get_nowait()
            except queue.Empty:
                break

    # ------------------------------------------------------------------
    # Callback registration
    # ------------------------------------------------------------------
    def add_rx_callback(self, cb: Callable[[str], None]):
        """Đăng ký callback được gọi mỗi khi nhận 1 line mới."""
        self._rx_callbacks.append(cb)

    # ------------------------------------------------------------------
    # Internal: background RX thread
    # ------------------------------------------------------------------
    def _rx_loop(self):
        """Luồng đọc UART liên tục, đẩy line vào queue + gọi callback."""
        buffer = ""
        while not self._stop_event.is_set():
            try:
                if not self.serial or not self.serial.is_open:
                    time.sleep(0.1)
                    continue

                # Đọc chunk dữ liệu
                chunk = self.serial.read(256)
                if not chunk:
                    continue

                buffer += chunk.decode("utf-8", errors="replace")

                # Tách line khi gặp \n
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip("\r").strip()
                    if not line:
                        continue
                    # Đẩy vào queue + gọi callback
                    try:
                        self._rx_queue.put_nowait(line)
                    except queue.Full:
                        pass
                    for cb in self._rx_callbacks:
                        try:
                            cb(line)
                        except Exception as e:
                            print(f"[SerialConnection] Callback error: {e}")
            except Exception as e:
                print(f"[SerialConnection] RX loop error: {e}")
                time.sleep(0.2)


# ============================================================================
# REQUEST POSITIONS (GETPOS)
# ============================================================================
def request_positions_from_esp32(serial_conn, timeout: float = 1.0, expected_count: int = 6):
    """
    Gửi lệnh `GETPOS` đến ESP32 và đọc response `POS:a0,a1,...,aN`.

    Args:
        serial_conn: instance SerialConnection đang mở.
        timeout: tổng thời gian chờ tối đa (giây).
        expected_count: số giá trị mong đợi (mặc định 6 DOF).

    Returns:
        list[int] các góc, hoặc None nếu timeout / lỗi / sai format.

    Ghi chú:
        - Drain queue trước để bỏ các line cũ (LOG, STATE, STEP, ...) không liên quan.
        - Chỉ chấp nhận line bắt đầu bằng "POS:" để tránh nhầm với message khác.
        - Nếu line POS: không có đủ `expected_count` giá trị -> tiếp tục chờ line kế tiếp
          cho đến khi hết timeout.
    """
    if serial_conn is None or not serial_conn.is_open:
        return None
    # Bỏ hết line đang chờ trong queue
    try:
        serial_conn.drain()
    except Exception:
        pass
    if not serial_conn.send("GETPOS"):
        return None

    deadline = time.time() + timeout
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        line = serial_conn.read_line(timeout=min(0.1, remaining))
        if not line:
            continue
        if not line.startswith("POS:"):
            # Bỏ qua các line khác (LOG:, STATE:, STEP:, ...)
            continue
        try:
            parts = [p.strip() for p in line[4:].split(",")]
            angles = [int(p) for p in parts if p != ""]
            if len(angles) != expected_count:
                continue
            return angles
        except Exception:
            continue
    return None


# Test khi chạy trực tiếp
if __name__ == "__main__":
    print("Available serial ports:")
    for p in list_serial_ports():
        print(f"  - {p['device']}: {p['description']}")
