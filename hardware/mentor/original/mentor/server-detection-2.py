"""
server-detection-2.py
Python Server cho hệ thống Robot Arm 6 DOF + Conveyor Belt.

Thay đổi so với bản cũ:
  - Giao tiếp ESP32-S3 qua UART (serial), KHÔNG qua HTTP
  - Dùng YOLOv8 (best.pt) với 3 class: red_cube, white_cube, yellow_cube
  - Robot arm 6 DOF (Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper)
  - ESP32 tự xử lý relay/sensor/conveyor, Python chỉ detection + điều khiển servo
  - Web UI có dropdown chọn COM port

Luồng hoạt động:
  1. Web UI chọn COM port -> Python mở UART
  2. ESP32 bật relay -> băng truyền chạy
  3. Sensor pin 19 phát hiện vật -> ESP32 tắt relay + gửi "DETECT" qua UART
  4. Python chạy YOLOv8 -> gửi "RESULT:xxx" + "RUN:..." qua UART
  5. ESP32 chạy sequence xong -> gửi "DONE" -> bật lại relay
"""
from flask import Flask, request, jsonify, render_template, Response
from ultralytics import YOLO
import cv2
import threading
import time
import numpy as np
import os
import sys
import json
from pathlib import Path
from collections import deque
from typing import Optional, Dict, Any, Tuple, List
from vision_workspace import WorkspaceCalibration
from robot_ml import RobotML, FEATURE_COLUMNS, ZONE_CLASSES

# Fix Unicode print errors trên Windows (cp1252 không encode được emoji)
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from serial_utils import SerialConnection, list_serial_ports
from serial_utils import describe_serial_error
from serial_utils import (
    prepare_scenarios_payload,
    validate_scenario_steps,
    load_scenarios_from_disk,
    save_scenarios_to_disk,
    SCENARIO_FILE_DEFAULT,
    SCENARIOS_DIR_DEFAULT,
    SCENARIO_JSON_VERSION,
    list_scenario_files,
    load_scenario_file,
    save_scenario_file,
    delete_scenario_file,
)
from serial_utils import (
    prepare_home_payload,
    build_sethome_command,
    parse_home_message,
    load_home_from_disk,
    save_home_to_disk,
    HOME_FILE_DEFAULT,
)
from serial_utils import (
    build_setmap_command,
    parse_map_message,
    load_pca_map_from_disk,
    save_pca_map_to_disk,
    PCA_MAP_FILE_DEFAULT,
    PCA_CHANNELS_TOTAL,
)
from serial_utils import (
    prepare_servo_limits_payload,
    load_servo_limits_from_disk,
    save_servo_limits_to_disk,
    default_servo_limits,
    SERVO_LIMITS_FILE_DEFAULT,
    SERVO_LIMITS_COUNT,
)
from serial_utils import request_positions_from_esp32


# ============================================================================
# CONFIG
# ============================================================================
MODEL_PATH = "best.pt"
PYTHON_SERVER_IP = "0.0.0.0"
# Co the chay tren cong khac (vd: 5099) bang bien moi truong ARM_SERVER_PORT.
SERVER_PORT = int(os.environ.get("ARM_SERVER_PORT", "5000"))

CUBE_CLASSES = ["red_cube", "white_cube", "yellow_cube"]

# ML is a decision-support layer for the lab.  It never bypasses fuzzy/safety
# or sends UART commands itself.  A model is used only after train_robot_ml.py
# has produced models/robot_pick_ml.joblib.
robot_ml = RobotML()
ML_EXPERIMENT_ID = "default"
# The selected method decides PICK/VERIFY/REJECT.  Safety interlocks (sensor,
# robot state, camera/zone validity and UART errors) are always enforced.
DECISION_MODE = "both"  # fuzzy | ml | both
DECISION_MODE_LABELS = {
    "fuzzy": "Chỉ Fuzzy",
    "ml": "Chỉ ML",
    "both": "Fuzzy + ML",
}
_ml_history_lock = threading.Lock()
_ml_history = deque(maxlen=5)
_ml_last_features: Optional[Dict[str, Any]] = None
_ml_last_features_ts = 0.0
last_ml_lock = threading.Lock()
last_ml = {
    "ready": False, "zone": None, "zone_confidence": None, "zone_probabilities": {},
    "action": "COLLECTING",
    "model_name": "Chưa train", "version": "", "samples": 0,
    "reason": "Thu 5 frame trước RUN; chưa có model ML.", "ts": 0.0,
}

# Nine taught pick bands along the conveyor direction.  The sensor stops an
# object at one lateral line, so there is deliberately only one column.
# zone1 is the top band in the camera ROI and zone9 the bottom band.
PICK_ZONE_ROWS = 9
PICK_ZONE_COLS = 1
PICK_ZONE_IDS = tuple(f"zone{i}" for i in range(1, PICK_ZONE_ROWS * PICK_ZONE_COLS + 1))
PICK_ZONE_X_SPLITS = ()
PICK_ZONE_Y_SPLITS = tuple(i / PICK_ZONE_ROWS for i in range(1, PICK_ZONE_ROWS))
PICK_ZONE_X_TARGETS = (1 / 2,)
PICK_ZONE_Y_TARGETS = tuple((i + 0.5) / PICK_ZONE_ROWS for i in range(PICK_ZONE_ROWS))
# Keep the established full-width lateral compensation; only longitudinal
# tolerance becomes narrower when moving from three to nine bands.
PICK_ZONE_FUZZY_HALF_WIDTH = 1 / 2
PICK_ZONE_FUZZY_HALF_HEIGHT = 1 / (2 * PICK_ZONE_ROWS)


def zone_scenario_key(zone_id: str, color: str) -> str:
    return f"{zone_id}_{color}"


def zone_pick_key(zone_id: str) -> str:
    return f"{zone_id}_pick"


def color_place_key(color: str) -> str:
    return f"place_{color}"


def is_zone_scenario_key(value: str) -> bool:
    if not isinstance(value, str):
        return False
    return any(value == zone_scenario_key(zone, color)
               for zone in PICK_ZONE_IDS for color in CUBE_CLASSES)


def is_scenario_target(value: str) -> bool:
    """Accept legacy targets and the two-phase zone-pick / colour-place scripts."""
    return (value in CUBE_CLASSES or is_zone_scenario_key(value)
            or value in {zone_pick_key(zone) for zone in PICK_ZONE_IDS}
            or value in {color_place_key(color) for color in CUBE_CLASSES})


def is_current_zone_layout_scenario(data: Any) -> bool:
    """Reject 3-zone taught scripts after switching to the 3x3 layout."""
    if not isinstance(data, dict):
        return False
    target = data.get("target_color")
    if target in {zone_pick_key(zone) for zone in PICK_ZONE_IDS}:
        return str(data.get("version", "")) == SCENARIO_JSON_VERSION
    return True


def _pick_distance_to_center(dx: float, dy: float) -> float:
    """Khoảng cách chuẩn hóa từ object tới tâm zone (0 = tâm, 1 = sát biên).

    dx đã được chuẩn hóa bởi rw/2 (|dx|=1 ở mép trái/phải ROI).
    dy đã được chuẩn hóa bởi nửa cửa sổ mờ zone (|dy|=1 ở mép trên/dưới band).
    Dùng khoảng cách 2-D để phạt cả lệch ngang lẫn lệch dọc.
    """
    return min(1.0, float((dx * dx + dy * dy) ** 0.5))


def compute_pick_confidence(model_proba: Optional[float], dx: float, dy: float) -> float:
    """Kết hợp model_proba với khoảng cách tới tâm zone.

    Trả về độ tin cậy gắp được (0.05..1.00):
    - Tâm zone (distance=0): giữ nguyên model_proba.
    - Mép zone (distance=1): chỉ còn 30% model_proba.
    Nếu model_proba=None (rule-based), dùng 1.0 làm nền rồi vẫn giảm theo
    khoảng cách.
    """
    distance = _pick_distance_to_center(dx, dy)
    proximity = 0.30 + 0.70 * (1.0 - distance)
    base = float(model_proba) if model_proba is not None else 1.0
    base = max(0.0, min(1.0, base))
    return round(max(0.05, base * proximity), 4)


def classify_pick_zone(box: dict, rx: int, ry: int, rw: int, rh: int) -> Dict[str, Any]:
    """Return the zone and fuzzy centre error for a detected box (rule-based)."""
    cx = (float(box["x1"]) + float(box["x2"])) / 2.0
    cy = (float(box["y1"]) + float(box["y2"])) / 2.0
    relative_x = (cx - rx) / max(1.0, float(rw))
    relative_y = (cy - ry) / max(1.0, float(rh))
    col = min(PICK_ZONE_COLS - 1, max(0, int(relative_x * PICK_ZONE_COLS)))
    row = min(PICK_ZONE_ROWS - 1, max(0, int(relative_y * PICK_ZONE_ROWS)))
    index = row * PICK_ZONE_COLS + col
    zone_cx = rx + PICK_ZONE_X_TARGETS[col] * rw
    zone_cy = ry + PICK_ZONE_Y_TARGETS[row] * rh
    dx = (cx - zone_cx) / max(1.0, rw * PICK_ZONE_FUZZY_HALF_WIDTH)
    dy = (cy - zone_cy) / max(1.0, rh * PICK_ZONE_FUZZY_HALF_HEIGHT)
    # Horizontal offset is handled by arm compensation.  Fuzzy acceptance
    # therefore measures only the distance from the selected band's centre.
    error = min(1.0, abs(float(dy)))
    return {
        "id": PICK_ZONE_IDS[index], "index": index + 1,
        "center_x": round(zone_cx, 1), "center_y": round(zone_cy, 1),
        "pixel_u": round(cx, 1), "pixel_v": round(cy, 1),
        "dx": round(dx, 3), "dy": round(dy, 3), "center_error": round(error, 3),
        "pick_confidence": compute_pick_confidence(None, dx, dy),
        "pick_distance": _pick_distance_to_center(dx, dy),
    }


def classify_pick_zone_ml(features: Dict[str, Any], box: dict, rx: int, ry: int, rw: int, rh: int) -> Dict[str, Any]:
    """
    Zone classification dùng ML model.

    Trả về dict giống classify_pick_zone() nhưng zone_id được quyết định
    bởi ML thay vì rule-based. Fallback về rule-based nếu ML không sẵn sàng.

    Args:
        features: dict features đã được _current_ml_features() chuẩn bị
        box: dict bbox detection {x1, y1, x2, y2}
        rx, ry, rw, rh: ROI coordinates

    Returns:
        dict chứa zone info: id, index, center_x/y, pixel_u/v, dx, dy, center_error
    """
    cx = (float(box["x1"]) + float(box["x2"])) / 2.0
    cy = (float(box["y1"]) + float(box["y2"])) / 2.0

    # Thử dùng ML predict zone
    ml_prediction = robot_ml.predict(features) if features else None
    zone_source = "rule_based_fallback"
    model_proba: Optional[float] = None

    if (ml_prediction and ml_prediction.get("ready")
            and set(ml_prediction.get("classes", ())) == set(PICK_ZONE_IDS)
            and ml_prediction.get("zone") in PICK_ZONE_IDS):
        predicted_zone = ml_prediction["zone"]
        index = PICK_ZONE_IDS.index(predicted_zone)
        model_proba = ml_prediction.get("zone_confidence")
        zone_source = f"ml:{float(model_proba):.2f}" if model_proba is not None else "ml"
    else:
        # Fallback: dùng rule-based
        rule_zone = classify_pick_zone(box, rx, ry, rw, rh)
        index = rule_zone["index"] - 1
        predicted_zone = PICK_ZONE_IDS[index]

    row, col = divmod(index, PICK_ZONE_COLS)
    zone_cx = rx + PICK_ZONE_X_TARGETS[col] * rw
    zone_cy = ry + PICK_ZONE_Y_TARGETS[row] * rh
    dx = (cx - zone_cx) / max(1.0, rw * PICK_ZONE_FUZZY_HALF_WIDTH)
    dy = (cy - zone_cy) / max(1.0, rh * PICK_ZONE_FUZZY_HALF_HEIGHT)
    error = min(1.0, abs(float(dy)))
    pick_conf = compute_pick_confidence(model_proba, dx, dy)

    return {
        "id": predicted_zone, "index": index + 1,
        "center_x": round(zone_cx, 1), "center_y": round(zone_cy, 1),
        "pixel_u": round(cx, 1), "pixel_v": round(cy, 1),
        "dx": round(dx, 3), "dy": round(dy, 3), "center_error": round(error, 3),
        "zone_source": zone_source,
        "ml_zone_confidence": model_proba,
        "pick_confidence": pick_conf,
        "pick_distance": _pick_distance_to_center(dx, dy),
    }

# ----- Filter detection (phòng thủ, ngoài conf của model.predict) -----
# model.predict(...) ở một số phiên bản Ultralytics không thực sự lọc theo conf
# nên ta filter thủ công + thêm aspect ratio + diện tích để tránh nhận nhầm
# vật thể ngoài cube (tay người, nền, bóng...).
MIN_DETECTION_CONF = 0.10       # requested YOLO confidence threshold
MIN_BOX_AREA_RATIO = 0.002      # allow cubes farther from the camera
MAX_BOX_AREA_RATIO = 0.65       # allow a cube close to the camera
MIN_ASPECT = 0.35               # perspective may stretch the cube box
MAX_ASPECT = 2.80
NMS_IOU = 0.40                  # IoU threshold cho NMS (loại box trùng)
# Expand only the live overlay; motion uses original YOLO centre.
BBOX_OVERLAY_PADDING_PX = 10

# ----- Color verification (loại box có màu KHÔNG khớp class) -----
# Sau khi model dự đoán class, ta kiểm tra phân bố màu HSV thực sự trong box.
# Nếu class="white_cube" mà median S trong box > 50 (như da tay) -> loại.
# Tương tự cho red_cube / yellow_cube.
COLOR_MATCH_RATIO = {
    "white_cube":  0.35,
    "red_cube":    0.25,
    "yellow_cube": 0.25,
}


def _verify_box_color(frame, box_dict: dict) -> bool:
    """
    Kiểm tra box có màu thực sự khớp với class dự đoán không.
    Dùng HSV median & tỉ lệ pixel khớp để tránh nhận tay/background
    thành cube khi model thiếu negative examples.
    """
    cls = box_dict["class"]
    if cls not in CUBE_CLASSES:
        return False

    h_frame, w_frame = frame.shape[:2]
    x1 = max(0, min(w_frame, box_dict["x1"]))
    y1 = max(0, min(h_frame, box_dict["y1"]))
    x2 = max(0, min(w_frame, box_dict["x2"]))
    y2 = max(0, min(h_frame, box_dict["y2"]))
    if x2 - x1 < 6 or y2 - y1 < 6:
        return False

    crop = frame[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h_ch, s_ch, v_ch = cv2.split(hsv)
    total = s_ch.size

    if cls == "white_cube":
        # White: saturation thấp (<50) & value cao (>150)
        match = ((s_ch < 50) & (v_ch > 150))
    elif cls == "red_cube":
        # Red: hue (vài hoặc 0) & saturation cao
        match = (((h_ch <= 10) | (h_ch >= 170)) & (s_ch > 80))
    elif cls == "yellow_cube":
        # Yellow: hue 20-35 & saturation cao
        match = ((h_ch >= 20) & (h_ch <= 35) & (s_ch > 80))
    else:
        return False

    ratio = float(np.sum(match)) / max(1, total)
    return ratio >= COLOR_MATCH_RATIO.get(cls, 0.5)
DEFAULT_BAUDRATE = 115200

# BGR color map cho từng class (OpenCV dùng BGR)
COLOR_MAP = {
    "red_cube":    (0, 0, 255),
    "white_cube":  (200, 200, 200),
    "yellow_cube": (0, 255, 255),
}


# ============================================================================
# FUZZY LOGIC + ARM POSITION INTERPOLATION
# ============================================================================
# Module suy luận mờ quyết định PICK/VERIFY/REJECT dựa trên (confidence, |e|).
# Đồng thời tách (dx, dy) để bù góc 3 servo (base/shoulder/elbow) trước khi
# gửi RUN xuống ESP32.
FUZZY_ENABLED_DEFAULT = True
FUZZY_EXPERIMENT_MODE = False
if FUZZY_EXPERIMENT_MODE:
    MIN_DETECTION_CONF = 0.10

# Physical pick limits for the nine-band layout. These gates apply to both
# the initial fuzzy decision and the five-frame VERIFY decision.
FUZZY_MIN_CONFIDENCE = 0.10
FUZZY_MAX_CENTER_ERROR = 0.95

# Ngưỡng chuyển điểm mờ R (0..100) thành hành động thực tế.
# R >= 70: PICK — robot thực hiện gắp.
# 40 <= R < 70: VERIFY — giữ băng truyền và kiểm tra/nhận diện lại.
# R < 40: REJECT — không gắp, cho vật thể đi tiếp.
# Hai ngưỡng này có thể thay đổi lúc server đang chạy qua API /api/fuzzy/config.
# Khác với chúng, các tham số hình tam giác/hình thang ở dưới là hằng số mã nguồn.
R_THRESHOLD_PICK   = 70.0
R_THRESHOLD_VERIFY = 40.0

# Các tập mờ của đầu vào confidence (độ tin cậy nhận diện từ YOLO).
# Model YOLO nhỏ của bài lab thường chỉ cho confidence khoảng 0.07–0.10;
# vì vậy không dùng các ngưỡng cao kiểu 0.6 của những model benchmark lớn.
# Bộ lọc màu HSV, hình dạng và diện tích vẫn được áp dụng trước suy luận mờ.
#
# Quy ước tham số:
#   - _trap(x, a, b, c, d): độ thuộc tăng từ a đến b, bằng 1 từ b đến c,
#     rồi giảm về 0 từ c đến d.
#   - _tri(x, a, b, c): độ thuộc bằng 0 tại a/c và đạt 1 tại b.
#
# Confidence THẤP: hình thang (0, 0, 0.035, 0.05).
# Confidence được xem là thấp hoàn toàn trong khoảng 0–0.035,
# sau đó giảm dần về 0 khi tiến tới 0.05.
CONF_LOW_A, CONF_LOW_B, CONF_LOW_C, CONF_LOW_D = 0.0, 0.0, 0.035, 0.05
# Confidence TRUNG BÌNH: tam giác (0.04, 0.055, 0.08).
# Độ thuộc bắt đầu tại 0.04, cao nhất (=1) ở 0.055,
# rồi giảm về 0 tại 0.08.
CONF_MED_A, CONF_MED_B, CONF_MED_C = 0.04, 0.055, 0.08
# Confidence CAO: hình thang (0.055, 0.075, 1, 1).
# Từ 0.055 đến 0.075, mức "cao" tăng dần; từ 0.075 trở lên,
# confidence được xem là cao hoàn toàn.
CONF_HIGH_A, CONF_HIGH_B, CONF_HIGH_C, CONF_HIGH_D = 0.055, 0.075, 1.0, 1.0

# Các tập mờ của đầu vào e: độ lệch ngang tuyệt đối của tâm vật thể
# so với tâm vùng gắp, đã chuẩn hóa trong khoảng 0–1.
# e = 0 nghĩa là vật ở giữa; e càng gần 1 thì vật càng lệch xa.
#
# e NHỎ / vật gần tâm: hình thang (-0.001, 0, 0.12, 0.28).
# Giá trị -0.001 giúp e=0 nằm trong phần bằng 1 của hình thang.
# Vật được xem là gần tâm hoàn toàn đến e=0.12 và giảm dần về 0 tại e=0.28.
E_SMALL_A, E_SMALL_B, E_SMALL_C, E_SMALL_D = -0.001, 0.0, 0.12, 0.28
# e VỪA: tam giác (0.15, 0.40, 0.65).
# Mức lệch vừa mạnh nhất tại e=0.40; vùng giao với tập nhỏ/lớn
# giúp quyết định chuyển tiếp mượt, không bị nhảy ngưỡng đột ngột.
E_MED_A, E_MED_B, E_MED_C = 0.15, 0.35, 0.50
# e LỚN / vật xa tâm: hình thang (0.50, 0.72, 1, 1).
# Từ e=0.50 mức "lệch lớn" bắt đầu tăng và đạt hoàn toàn từ e=0.72 trở lên.
E_LARGE_A, E_LARGE_B, E_LARGE_C, E_LARGE_D = 0.40, 0.50, 1.0, 1.0

# Các tập mờ của đầu ra R: điểm sẵn sàng gắp, trong khoảng 0–100.
# R THẤP / REJECT: hình thang (0, 0, 20, 40).
# Điểm dưới 20 thiên hoàn toàn về bỏ qua; ảnh hưởng của REJECT giảm dần đến R=40.
R_REJECT_A, R_REJECT_B, R_REJECT_C, R_REJECT_D = 0.0, 0.0, 20.0, 40.0
# R TRUNG BÌNH / VERIFY: tam giác (30, 50, 70).
# Điểm quanh 50 biểu thị cần giữ băng truyền và nhận diện lại trước khi quyết định.
R_VERIFY_A, R_VERIFY_B, R_VERIFY_C = 30.0, 50.0, 70.0
# R CAO / PICK: hình thang (60, 78, 100, 100).
# Mức sẵn sàng gắp tăng từ R=60, đạt hoàn toàn từ R=78 đến 100.
R_PICK_A, R_PICK_B, R_PICK_C, R_PICK_D = 60.0, 78.0, 100.0, 100.0

# ----- Arm Position Interpolation -----
# Arm đối diện camera -> trục X bị mirror -> K_base phải âm
ARM_INTERPOLATION_ENABLED = False  # Fuzzy gates fixed taught scenarios; it does not calibrate joints.
K_BASE_DEG_PER_UNIT     = -15.0   # dx=+1 (camera phải) -> base -15° (xoay trái theo POV arm)
K_SHOULDER_DEG_PER_UNIT = +10.0   # dy=+1 (dưới) -> shoulder +10° (cúi xuống)
K_ELBOW_DEG_PER_UNIT    = +8.0    # dy=+1 -> elbow +8° (duỗi)


# ----- Membership functions -----
def _tri(x, a, b, c):
    """Hàm tam giác: tăng từ a->b, giảm từ b->c. Trả về 0 nếu ngoài [a, c]."""
    if x <= a or x >= c:
        return 0.0
    if x <= b:
        return (x - a) / max(1e-9, (b - a))
    return (c - x) / max(1e-9, (c - b))


def _trap(x, a, b, c, d):
    """Hàm hình thang: 1 trong [b, c], tăng từ a->b, giảm từ c->d.
    Biên [a, d] là mu=0; điểm x=a hoặc x=d đều cho mu=0.
    """
    if x <= a or x > d:
        return 0.0
    if x >= b and x <= c:
        return 1.0
    if x < b:
        return (x - a) / max(1e-9, (b - a))
    return (d - x) / max(1e-9, (d - c))


# ----- Fuzzy inference chính -----
def fuzzy_pick_score(confidence, e):
    """
    Nhận confidence (0..1) và center_error (0..1), trả về (R, action).
      R: readiness 0..100
      action: "PICK" | "VERIFY" | "REJECT"
    Pipeline (Mamdani):
      1) Fuzzify 2 input -> 6 mức độ thành viên
      2) Apply 9 luật -> 9 mức kích hoạt output set
      3) Defuzzify bằng centroid trên 101 điểm R ∈ [0, 100]
    """
    # 1) Fuzzify confidence
    mu_c_l = _trap(confidence, CONF_LOW_A, CONF_LOW_B, CONF_LOW_C, CONF_LOW_D)
    mu_c_m = _tri(confidence, CONF_MED_A, CONF_MED_B, CONF_MED_C)
    mu_c_h = _trap(confidence, CONF_HIGH_A, CONF_HIGH_B, CONF_HIGH_C, CONF_HIGH_D)
    # 2) Fuzzify eccentricity (a=-0.001 de x=0 nam trong plateau)
    mu_e_s = _trap(e, E_SMALL_A, E_SMALL_B, E_SMALL_C, E_SMALL_D)
    mu_e_m = _tri(e, E_MED_A, E_MED_B, E_MED_C)
    mu_e_l = _trap(e, E_LARGE_A, E_LARGE_B, E_LARGE_C, E_LARGE_D)
    # 3) 9 luật Mamdani (min cho AND)
    rules = [
        min(mu_c_l, mu_e_s),    # conf=low  & e=small -> reject
        min(mu_c_l, mu_e_m),    # conf=low  & e=med   -> reject
        min(mu_c_l, mu_e_l),    # conf=low  & e=large -> reject
        min(mu_c_m, mu_e_s),    # conf=med  & e=small -> verify
        min(mu_c_m, mu_e_m),    # conf=med  & e=med   -> verify
        min(mu_c_m, mu_e_l),    # conf=med  & e=large -> reject
        min(mu_c_h, mu_e_s),    # conf=high & e=small -> pick
        min(mu_c_h, mu_e_m),    # conf=high & e=med   -> verify
        min(mu_c_h, mu_e_l),    # conf=high & e=large -> pick (wide taught-zone tolerance)
    ]
    # Mỗi rule map sang 1 output set
    out_fn = [_trap, _trap, _trap, _tri, _tri, _trap, _trap, _tri, _trap]
    # Mỗi tuple là (a, b, c, d) cho _trap, hoặc (a, b, c) cho _tri
    out_p  = [
        (R_REJECT_A, R_REJECT_B, R_REJECT_C, R_REJECT_D),
        (R_REJECT_A, R_REJECT_B, R_REJECT_C, R_REJECT_D),
        (R_REJECT_A, R_REJECT_B, R_REJECT_C, R_REJECT_D),
        (R_VERIFY_A, R_VERIFY_B, R_VERIFY_C),
        (R_VERIFY_A, R_VERIFY_B, R_VERIFY_C),
        (R_REJECT_A, R_REJECT_B, R_REJECT_C, R_REJECT_D),
        (R_PICK_A, R_PICK_B, R_PICK_C, R_PICK_D),
        (R_VERIFY_A, R_VERIFY_B, R_VERIFY_C),
        (R_PICK_A, R_PICK_B, R_PICK_C, R_PICK_D),
    ]
    # 4) Centroid defuzzification
    num = 0.0
    den = 0.0
    for k in range(101):
        x = float(k)
        mu_x = 0.0
        for s, fn, p in zip(rules, out_fn, out_p):
            if s > 0:
                mu_x = max(mu_x, s * fn(x, *p))
        num += mu_x * x
        den += mu_x
    R = num / den if den > 1e-9 else 0.0
    if R >= R_THRESHOLD_PICK:
        action = "PICK"
    elif R >= R_THRESHOLD_VERIFY:
        action = "VERIFY"
    else:
        action = "REJECT"
    return round(R, 1), action


def apply_fuzzy_pick_limits(confidence: float, center_error: float, action: str) -> str:
    """Enforce the requested minimum confidence and maximum zone-centre error."""
    if float(confidence) < FUZZY_MIN_CONFIDENCE:
        return "REJECT"
    if float(center_error) > FUZZY_MAX_CENTER_ERROR:
        return "REJECT"
    return action


# ----- Tính offset tâm bbox so với tâm ROI -----
def compute_center_offsets(box, rx, ry, rw, rh):
    """
    Trả về (e_abs, dx, dy):
      e_abs: 0..1, độ lệch ngang |dx| dùng cho fuzzy.
      dx:    -1..+1, lệch trái(-) / phải(+), chuẩn hoá theo nửa chiều rộng ROI
      dy:    -1..+1, lệch trên(-) / dưới(+), chuẩn hoá theo nửa chiều cao ROI
    """
    cx = (box["x1"] + box["x2"]) * 0.5
    cy = (box["y1"] + box["y2"]) * 0.5
    roi_cx = rx + rw * 0.5
    roi_cy = ry + rh * 0.5
    dx = float(np.clip((cx - roi_cx) / max(1.0, rw * 0.5), -1.0, 1.0))
    dy = float(np.clip((cy - roi_cy) / max(1.0, rh * 0.5), -1.0, 1.0))
    # The proximity sensor stops every object at one fixed conveyor position,
    # so vertical image displacement is perspective/noise rather than a pick
    # error. The project scenario defines fuzzy eccentricity from ROI X only.
    e_abs = abs(dx)
    return e_abs, dx, dy


# ----- Tính offset góc cho arm -----
def compute_arm_compensation(dx, dy):
    """
    Tính offset góc cho base/shoulder/elbow dựa trên (dx, dy).
    Wrist/Tool/Gripper giữ nguyên (không phụ thuộc X/Y).
    """
    return {
        "delta_base":     K_BASE_DEG_PER_UNIT     * dx,
        "delta_shoulder": K_SHOULDER_DEG_PER_UNIT * dy,
        "delta_elbow":    K_ELBOW_DEG_PER_UNIT    * dy,
        "delta_wrist":    0.0,
        "delta_tool":     0.0,
        "delta_gripper":  0.0,
    }


# ----- Áp dụng offset vào list step -----
def apply_compensation_to_scenario(steps, comp):
    """
    Trả về list step mới đã cộng offset (giữ wrist/tool/gripper cố định).
    Clip về [0, 180] để không vượt giới hạn servo.
    Chỉ cộng vào servo[0]=base, servo[1]=shoulder, servo[2]=elbow.
    """
    out = []
    for step in steps:
        s = list(step)
        if len(s) < 3:
            out.append(s)
            continue
        s[0] = int(np.clip(s[0] + comp["delta_base"],     0, 180))
        s[1] = int(np.clip(s[1] + comp["delta_shoulder"], 0, 180))
        s[2] = int(np.clip(s[2] + comp["delta_elbow"],    0, 180))
        out.append(s)
    return out


# ============================================================================
# YOLOV8 MODEL
# ============================================================================
print("Loading YOLOv8 model...")
if not os.path.exists(MODEL_PATH):
    print(f"ERROR: Model file not found: {MODEL_PATH}")
    print("Detection will be disabled until model is provided.")
    model = None
else:
    try:
        model = YOLO(MODEL_PATH)
        print(f"Model loaded: {MODEL_PATH}")
        print(f"Classes: {model.names}")
    except Exception as e:
        print(f"ERROR loading model: {e}")
        model = None


# ============================================================================
# SERIAL CONNECTION (UART)
# ============================================================================
serial_conn: SerialConnection = None  # type: ignore
serial_lock = threading.Lock()
uart_logs = deque(maxlen=200)  # log gần nhất để hiển thị trên UI
detect_request_lock = threading.Lock()
# The camera preview is for display only.  A taught scenario may start only
# within a real sensor cycle initiated by the ESP32's DETECT message.
_sensor_cycle_lock = threading.Lock()
_sensor_cycle_active = False


def _set_sensor_cycle(active: bool) -> None:
    global _sensor_cycle_active
    with _sensor_cycle_lock:
        _sensor_cycle_active = bool(active)


def _sensor_cycle_is_active() -> bool:
    with _sensor_cycle_lock:
        return _sensor_cycle_active


def add_log(direction: str, msg: str):
    """Thêm log vào buffer. direction: 'RX' (nhận) hoặc 'TX' (gửi) hoặc 'SYS'."""
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {direction}: {msg}"
    uart_logs.append(line)
    print(line)


def on_esp32_message(line: str):
    """Callback khi ESP32 gửi message qua UART."""
    add_log("RX", line)

    # Đồng bộ home position nếu ESP32 gửi HOME:... / HOME_SET:...
    if line.startswith("HOME:") or line.startswith("HOME_SET:"):
        if handle_home_message(line):
            add_log("SYS", f"Home position đã đồng bộ từ ESP32: {line}")
        return

    # Đồng bộ PCA map nếu ESP32 gửi MAP:... / MAP_SET:...
    if line.startswith("MAP:") or line.startswith("MAP_SET:"):
        if handle_pca_map_message(line):
            add_log("SYS", f"PCA map đã đồng bộ từ ESP32: {line}")
        return

    # Xử lý một số message quan trọng
    if line == "SENSOR:BLOCK":
        add_log("SYS", "Vật vừa được sensor phát hiện")
    elif line == "SENSOR:CLEAR":
        add_log("SYS", "Sensor đã trống")
    elif line == "DETECT":
        # DETECT marks the start of one physical object cycle. If an earlier
        # command was lost, the ESP32 cannot be running it now (otherwise it
        # would not emit DETECT), so discard that stale server-side job.
        with _staged_job_lock:
            stale_job = _staged_job["stage"] != "IDLE"
        if stale_job:
            add_log("SYS", "DETECT mới: xoá job cũ chưa có DONE")
            reset_scenario_state()
        _set_sensor_cycle(True)
        # ESP32 yêu cầu detection -> chạy detection và gửi kết quả + sequence
        threading.Thread(target=handle_detect_request, daemon=True).start()
    elif line == "DONE":
        add_log("SYS", "ESP32 đã chạy xong kịch bản")
        # DONE from phase 1 starts phase 2 using the remembered YOLO class.
        # Only DONE from phase 2 returns the job to IDLE.
        handled, message = advance_staged_job_on_done()
        if handled:
            add_log("SYS", message)
        else:
            reset_scenario_state()
    elif line == "READY":
        add_log("SYS", "ESP32 đã sẵn sàng")


def handle_detect_request():
    """
    Được gọi khi ESP32 gửi 'DETECT' qua UART.
    Chạy YOLOv8 -> gửi RUN (nếu match kịch bản) qua UART.
    Lệnh RESULT chỉ log nội bộ (ESP32 không có handler cho RESULT, gửi lên sẽ bị báo "Unknown command").
    """
    if not detect_request_lock.acquire(blocking=False):
        # A duplicate request must never release the object: the first DETECT
        # still owns the sensor/belt interlock.
        add_log("SYS", "Bỏ qua DETECT trùng; vẫn giữ băng tải dừng")
        return

    try:
        _fms_set("DETECTING", source="esp32")
        add_log("SYS", "Bắt đầu detection...")
        # A sensor-triggered request is allowed to wait briefly for the
        # preview loop instead of returning "busy" and releasing the belt.
        color = run_detection(wait_for_lock_s=2.0)
        add_log("SYS", f"Detection result: {color}")

        # Fuzzy is the only decision gate for the sensor-triggered cycle.
        # run_detection() has already executed the corresponding policy:
        # PICK -> starts the taught scenario, VERIFY -> keeps collecting frames,
        # REJECT/busy -> this handler resumes the conveyor below.
        if FUZZY_ENABLED_DEFAULT:
            with last_fuzzy_lock:
                fuzzy_action = last_fuzzy["action"]
            if color != "busy" and fuzzy_action == "PICK_BLOCKED":
                add_log("SYS", "Fuzzy PICK_BLOCKED: holding belt for IK/calibration correction")
                return
            if color != "busy" and fuzzy_action == "PICK":
                add_log("SYS", "Fuzzy=PICK: scenario đã được kích hoạt")
                return
            if color != "busy" and fuzzy_action == "VERIFY":
                add_log("SYS", "Fuzzy=VERIFY: giữ băng tải, lấy thêm frame")
                return
            add_log("SYS", f"Fuzzy={fuzzy_action}: giữ băng tải chờ xử lý")
            _fms_set("WAITING_PICK", reason="fuzzy_reject_or_busy", result=color)
            return

        # Nếu detect được cube -> gửi kịch bản tương ứng
        if color in scenarios:
            seq = scenarios[color]
            if seq and len(seq) > 0:
                payload = "|".join(",".join(str(a) for a in step) for step in seq)
                send_to_esp32(f"RUN:{payload}")
                add_log("SYS", f"Đã gửi kịch bản cho {color} ({len(seq)} steps)")
                return
            add_log("SYS", f"Chưa cấu hình kịch bản cho {color}")
        else:
            add_log("SYS", "Không có kịch bản phù hợp")

        # No matching script is also fail-closed.  The instructor can use the
        # explicit release control after checking the object.
        add_log("SYS", "Không có kịch bản phù hợp: giữ băng tải chờ xử lý")
        _fms_set("WAITING_PICK", reason="no_matching_scenario", result=color)
    finally:
        detect_request_lock.release()


def send_to_esp32(line: str) -> bool:
    """Gửi 1 line lệnh xuống ESP32 qua UART."""
    with serial_lock:
        if serial_conn is None or not serial_conn.is_open:
            add_log("SYS", "Không thể gửi: UART chưa kết nối")
            return False
        ok = serial_conn.send(line)
        if ok:
            add_log("TX", line)
        else:
            add_log("SYS", "Gửi UART thất bại")
        return ok


# ============================================================================
# CAMERA (RAW - chỉ để hiển thị preview, không chạy detection ở đây)
# ============================================================================
camera_instance = None
camera_frame = None              # frame mới nhất (numpy BGR) do camera_thread grab liên tục
camera_lock = threading.Lock()
current_camera_index = None    # index camera đang mở (None = chưa có)
target_camera_index = 0       # Camera 0 là camera AI của cell này
CAMERA_SCAN_MAX = 8           # quét tối đa 8 index (0..7) khi liệt kê camera


def list_available_cameras(max_index: int = CAMERA_SCAN_MAX) -> list:
    """
    Quét các index 0..max_index-1 với các backend OpenCV phổ biến,
    trả về danh sách camera có thể mở & đọc được 1 frame.
    """
    results = []
    backends = [
        (cv2.CAP_DSHOW, "DSHOW"),
        (cv2.CAP_MSMF,  "MSMF"),
        (cv2.CAP_ANY,   "ANY"),
    ]
    for idx in range(max_index):
        opened = False
        chosen_backend = None
        chosen_w, chosen_h = 0, 0
        for backend_id, backend_label in backends:
            try:
                cap = cv2.VideoCapture(idx, backend_id)
                if cap.isOpened():
                    # Đọc 2 frame để loại bỏ frame "warmup" rác hay gặp trên DSHOW
                    ok = False
                    for _ in range(3):
                        r, _ = cap.read()
                        if r:
                            ok = True
                            break
                        time.sleep(0.05)
                    if ok:
                        chosen_backend = backend_label
                        chosen_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                        chosen_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                        opened = True
                        cap.release()
                        break
                cap.release()
            except Exception:
                continue
        if opened:
            results.append({
                "index": idx,
                "backend": chosen_backend,
                "width": chosen_w,
                "height": chosen_h,
                "label": f"Camera {idx}" + (f" ({chosen_w}x{chosen_h})" if chosen_w and chosen_h else ""),
            })
    return results


def camera_thread():
    """
    Camera thread (liên tục grab frame).

    - Mở/giữ camera theo `target_camera_index`. Khi target đổi -> release camera cũ,
      thử mở lại với các backend DSHOW -> MSMF -> ANY.
    - Sau khi mở được, LIÊN TỤC grab frame để giữ OpenCV stream hoạt động
      (nếu không grab liên tục, camera trên Windows DSHOW rất hay bị "ngủ"
       và trả `read() == False` ở các thread khác -> UI báo "Read Failed").
    - Frame mới nhất được lưu vào `camera_frame` (BGR numpy) để /snapshot và
      detection loop chỉ cần đọc biến này (không cạnh tranh OpenCV buffer).
    """
    global camera_instance, camera_frame, current_camera_index
    backends = [
        (cv2.CAP_DSHOW, "DSHOW"),
        (cv2.CAP_MSMF,  "MSMF"),
        (cv2.CAP_ANY,   "ANY"),
    ]
    cap = None
    opened_idx = None
    fail_streak = 0

    while True:
        # 1) Đọc target dưới lock
        with camera_lock:
            tgt = target_camera_index

        # 2) Nếu target đổi -> release camera cũ, mở camera mới
        if tgt != opened_idx:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            cap = None
            opened_idx = None
            fail_streak = 0

            if tgt is not None and tgt >= 0:
                opened = False
                for backend_id, backend_label in backends:
                    try:
                        new_cap = cv2.VideoCapture(tgt, backend_id)
                        if new_cap.isOpened():
                            # Warm-up: đọc vài frame đầu để camera vào trạng thái streaming
                            warmup_ok = False
                            for _ in range(5):
                                r, _ = new_cap.read()
                                if r:
                                    warmup_ok = True
                                    break
                                time.sleep(0.05)
                            if warmup_ok:
                                try:
                                    new_cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                                    new_cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                                    new_cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                                    new_cap.set(cv2.CAP_PROP_FPS, 30)
                                except Exception:
                                    pass
                                # Bỏ frame warmup, chỉ giữ frame mới nhất
                                new_cap.read()
                                print(f"[Camera] Opened idx={tgt} backend={backend_label}")
                                cap = new_cap
                                opened_idx = tgt
                                opened = True
                                break
                            else:
                                new_cap.release()
                        else:
                            new_cap.release()
                    except Exception as e:
                        print(f"[Camera] Backend {backend_label} failed: {e}")
                if not opened:
                    print(f"[Camera] Failed to open camera idx={tgt}")
                    with camera_lock:
                        camera_frame = None
                        camera_instance = None
                        current_camera_index = None

        # 3) Liên tục grab frame để giữ stream sống
        if cap is not None:
            try:
                ok = cap.grab()  # grab() nhẹ hơn read(), đủ để giữ stream
                if ok:
                    ret, frame = cap.retrieve()
                    if ret and frame is not None:
                        fail_streak = 0
                        with camera_lock:
                            camera_instance = cap
                            camera_frame = frame  # share ref; UI consumer sẽ copy khi cần mutate
                            current_camera_index = opened_idx
                    else:
                        fail_streak += 1
                else:
                    fail_streak += 1
            except Exception as e:
                print(f"[Camera] Grab error: {e}")
                fail_streak += 1

            # Nếu fail quá nhiều -> tự reopen
            if fail_streak >= 60:  # ~2s nếu grab ~30fps
                print(f"[Camera] Too many failed grabs ({fail_streak}), reopening...")
                opened_idx = -1
                fail_streak = 0
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                cap = None
                with camera_lock:
                    camera_frame = None
                    camera_instance = None
                    current_camera_index = None
        else:
            # Chưa có camera -> ngủ nhẹ, vòng lặp ngoài sẽ thử lại
            time.sleep(0.2)


# ============================================================================
# YOLOV8 DETECTION
# ============================================================================
# Cache detection mới nhất (cập nhật bởi detection thread + run_detection)
last_detection_lock = threading.Lock()
inference_lock = threading.Lock()
calib_test_lock = threading.Lock()
CALIB_TEST_OFFSET = 0.30  # normalized dx/dy; gives a visible but small motion
calib_reference_positions: Optional[List[int]] = None
last_detection = {
    "color": None,        # tên class tốt nhất: red_cube / white_cube / yellow_cube / None
    "boxes": [],          # list các dict {class, conf, x1, y1, x2, y2} ở toạ độ ảnh gốc
    "timestamp": 0,       # thời điểm detect
    "frame_shape": None,  # (h, w) của frame đã detect
}
LIVE_DETECTION_INTERVAL_S = 0.20


def _update_last_detection(color, boxes, frame_shape):
    """Cập nhật cache last_detection (thread-safe)."""
    with last_detection_lock:
        last_detection["color"] = color
        last_detection["boxes"] = list(boxes)
        last_detection["timestamp"] = time.time()
        last_detection["frame_shape"] = frame_shape


# ============================================================================
# FUZZY DECISION CACHE + CSV LOG (phục vụ Lab 03 - huấn luyện ML)
# ============================================================================
last_fuzzy_lock = threading.Lock()
last_fuzzy = {
    "class": None,        # red_cube / white_cube / yellow_cube / None
    "conf": 0.0,          # confidence từ YOLO
    "e": 0.0,             # center_error (|e| 0..1, dùng cho Fuzzy)
    "R": 0.0,             # readiness 0..100
    "action": "REJECT",   # PICK / VERIFY / REJECT
    "dx": 0.0,            # Arm interp: lệch trái(-) / phải(+), [-1..+1]
    "dy": 0.0,            # Arm interp: lệch trên(-) / dưới(+), [-1..+1]
    "delta_base": 0.0,    # bù góc base (°)
    "delta_shoulder": 0.0, # bù góc shoulder (°)
    "delta_elbow": 0.0,   # bù góc elbow (°)
    "localization": None, # pixel + belt(mm) + robot(mm), when calibrated
    "dynamic_mode": False,
    "localization_reason": "dynamic calibration disabled",
    "ts": 0.0,
}

# Buffer log cho Lab 03: lưu (ts, conf, e, R, action, color, dx, dy, picked)
_fuzzy_log_lock = threading.Lock()
_fuzzy_log: List[Dict[str, Any]] = []   # bounded
FUZZY_LOG_MAX = 2000
FUZZY_LOG_CSV_PATH = "fuzzy_log.csv"    # appended mỗi lần _append_fuzzy_log

import csv as _csv


def _update_last_fuzzy(cls, conf, e, R, action, dx=0.0, dy=0.0, comp=None,
                       localization=None, dynamic_mode=False, localization_reason=""):
    """Cập nhật cache last_fuzzy (thread-safe)."""
    with last_fuzzy_lock:
        last_fuzzy["class"] = cls
        last_fuzzy["conf"] = round(float(conf), 4)
        last_fuzzy["e"] = round(float(e), 4)
        last_fuzzy["R"] = round(float(R), 1)
        last_fuzzy["action"] = action
        last_fuzzy["dx"] = round(float(dx), 3)
        last_fuzzy["dy"] = round(float(dy), 3)
        if comp is not None:
            last_fuzzy["delta_base"]     = round(float(comp["delta_base"]), 1)
            last_fuzzy["delta_shoulder"] = round(float(comp["delta_shoulder"]), 1)
            last_fuzzy["delta_elbow"]    = round(float(comp["delta_elbow"]), 1)
        last_fuzzy["localization"] = dict(localization) if localization else None
        last_fuzzy["dynamic_mode"] = bool(dynamic_mode)
        last_fuzzy["localization_reason"] = localization_reason
        last_fuzzy["ts"] = time.time()


def _append_fuzzy_log(cls, conf, e, R, action, dx=0.0, dy=0.0,
                     comp=None, picked=None):
    """
    Lưu 1 dòng vào buffer + ghi nối vào fuzzy_log.csv (cho Lab 03 huấn luyện ML).
    `picked`: True/False/None - thực sự đã gửi RUN thành công hay không
    """
    row = {
        "ts": time.time(),
        "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "class": cls or "none",
        "conf": round(float(conf), 4),
        "e": round(float(e), 4),
        "R": round(float(R), 1),
        "action": action,
        "dx": round(float(dx), 3),
        "dy": round(float(dy), 3),
        "delta_base":     round(float((comp or {}).get("delta_base", 0)), 1),
        "delta_shoulder": round(float((comp or {}).get("delta_shoulder", 0)), 1),
        "delta_elbow":    round(float((comp or {}).get("delta_elbow", 0)), 1),
        "picked": 1 if picked else (0 if picked is False else ""),
        "fms_state": _get_fms_state_safe(),
    }
    with _fuzzy_log_lock:
        _fuzzy_log.append(row)
        if len(_fuzzy_log) > FUZZY_LOG_MAX:
            del _fuzzy_log[:len(_fuzzy_log) - FUZZY_LOG_MAX]
    # Append vào file CSV trên đĩa
    try:
        file_exists = os.path.exists(FUZZY_LOG_CSV_PATH)
        with open(FUZZY_LOG_CSV_PATH, "a", newline="", encoding="utf-8") as f:
            writer = _csv.DictWriter(f, fieldnames=list(row.keys()))
            if not file_exists:
                writer.writeheader()
            writer.writerow(row)
    except Exception as ex:
        print(f"[Fuzzy] Lỗi ghi CSV: {ex}")


def _get_fms_state_safe():
    """Helper: lấy FMS state hiện tại (an toàn nếu state machine chưa khởi tạo)."""
    try:
        return get_fms_state()["state"]
    except Exception:
        return "UNKNOWN"


# ============================================================================
# ML PRE-RUN FEATURES (5 frames strictly before RUN)
# ============================================================================
def _capture_ml_frame(cls, conf, zone, box, rx, ry, rw, rh):
    """
    Thu thập features cho ZONE CLASSIFICATION từ mỗi frame detection.

    Features mới (zone classification):
      - pixel_u, pixel_v: tọa độ pixel centroid bounding box (YOLO center)
      - confidence: YOLO confidence hiện tại (dùng cho lọc 5 frame)

    Zone_id được lưu để debug, không dùng làm input cho ML.
    """
    if cls not in CUBE_CLASSES or not zone or box is None:
        return
    bw = max(1, box["x2"] - box["x1"])
    bh = max(1, box["y2"] - box["y1"])
    cx = (float(box["x1"]) + float(box["x2"])) / 2.0
    cy = (float(box["y1"]) + float(box["y2"])) / 2.0
    sample = {
        "class_id": cls,
        "zone_id": zone["id"],
        "confidence": float(conf),
        "pixel_u": round(cx, 1),
        "pixel_v": round(cy, 1),
    }
    with _ml_history_lock:
        if _ml_history and _ml_history[-1]["class_id"] != cls:
            _ml_history.clear()
        _ml_history.append(sample)


def _current_ml_features(cls=None):
    """
    Lấy features cho ZONE CLASSIFICATION từ 5 frame gần nhất.

    Trả về dict: {pixel_u, pixel_v} (trung bình 5 frame gần nhất)
    hoặc None nếu chưa đủ 5 frame cùng vật.
    """
    global _ml_last_features, _ml_last_features_ts
    with _ml_history_lock:
        rows = list(_ml_history)
    if len(rows) < 5:
        return None
    tail = rows[-5:]
    if cls and any(row["class_id"] != cls for row in tail):
        return None
    # Trung bình pixel coordinates từ 5 frame
    features = {
        "pixel_u": round(sum(r["pixel_u"] for r in tail) / 5.0, 1),
        "pixel_v": round(sum(r["pixel_v"] for r in tail) / 5.0, 1),
    }
    with _ml_history_lock:
        _ml_last_features = dict(features)
        _ml_last_features_ts = time.time()
    return features


def _recent_ml_features(cls):
    """Retain the verified pre-RUN features briefly while RUN is dispatched."""
    features = _current_ml_features(cls)
    if features is not None:
        return features
    with _ml_history_lock:
        if (_ml_last_features and time.time() - _ml_last_features_ts <= 10):
            return dict(_ml_last_features)
    return None


def _update_last_ml(result=None, samples=0, reason=""):
    with last_ml_lock:
        if result:
            last_ml.update(result)
        else:
            last_ml.update({"ready": False, "zone": None, "zone_confidence": None,
                            "action": "COLLECTING", "model_name": "Chưa train", "version": ""})
        last_ml["samples"] = samples
        last_ml["reason"] = reason
        last_ml["ts"] = time.time()


def _ml_decision(cls):
    """
    Lấy ML zone prediction. Trả về (features, prediction).
    prediction=None nghĩa là ML chưa sẵn sàng hoặc chưa đủ features.
    """
    features = _current_ml_features(cls)
    samples = len(_ml_history)
    if features is None:
        _update_last_ml(None, samples, "Đang thu đủ 5 frame cùng vật/cùng zone trước RUN.")
        return None, None
    prediction = robot_ml.predict(features)
    if prediction and set(prediction.get("classes", ())) != set(PICK_ZONE_IDS):
        prediction = None
    if prediction is None:
        _update_last_ml(None, samples, "Chưa có model hợp lệ; dùng Fuzzy + Safety Gate.")
    else:
        _update_last_ml(prediction, samples, "ML chỉ đề xuất; Safety Gate vẫn quyết định cuối.")
    return features, prediction


def _combine_pick_action(fuzzy_action, ml_prediction, has_candidate=True):
    """Apply the selected decision policy without weakening physical safety."""
    if DECISION_MODE == "fuzzy":
        return fuzzy_action
    if DECISION_MODE == "ml":
        # Five pre-RUN frames are still required so ML sees the same feature
        # window used during training.  Without a model, ML-only must not run.
        if ml_prediction is None:
            return "VERIFY" if has_candidate else "REJECT"
        return ml_prediction["action"]

    # both: conservative conjunction.  Neither method may promote REJECT.
    if ml_prediction is None:
        # A loaded ML model has not yet received its five pre-RUN samples.
        # Do not accidentally bypass it in combined mode.
        if robot_ml.status().get("ready") and has_candidate:
            return "VERIFY"
        return fuzzy_action
    if fuzzy_action == "REJECT" or ml_prediction["action"] == "REJECT":
        return "REJECT"
    if fuzzy_action == "VERIFY" or ml_prediction["action"] == "VERIFY":
        return "VERIFY"
    return "PICK"


def _rule_baseline_action(features):
    """
    Rule-based baseline cho comparison table.
    Với zone classification: rule action = zone_id (zone1..zone9),
    dùng làm baseline so sánh với ML predicted zone.
    """
    return features.get("zone_id", "UNKNOWN")


def _decision_trace(features):
    with last_fuzzy_lock:
        fuzzy = dict(last_fuzzy)
    with last_ml_lock:
        ml = dict(last_ml)
    return {
        "decision_mode": DECISION_MODE,
        "rule_action": _rule_baseline_action(features),
        "fuzzy_action": fuzzy.get("action"), "fuzzy_R": fuzzy.get("R"),
        "ml_zone": ml.get("zone"), "ml_zone_confidence": ml.get("zone_confidence"),
        "ml_action": ml.get("action"),
    }


def _iou(b1: dict, b2: dict) -> float:
    """Intersection-over-Union giữa 2 box (dict có x1/y1/x2/y2)."""
    x1 = max(b1["x1"], b2["x1"])
    y1 = max(b1["y1"], b2["y1"])
    x2 = min(b1["x2"], b2["x2"])
    y2 = min(b1["y2"], b2["y2"])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    a1 = max(1, (b1["x2"] - b1["x1"]) * (b1["y2"] - b1["y1"]))
    a2 = max(1, (b2["x2"] - b2["x1"]) * (b2["y2"] - b2["y1"]))
    return inter / (a1 + a2 - inter)


def _nms(boxes: list, iou_thr: float) -> list:
    """Non-Maximum Suppression: giữ box conf cao nhất, loại box chồng chéo > iou_thr."""
    if not boxes:
        return []
    sorted_boxes = sorted(boxes, key=lambda b: b["conf"], reverse=True)
    kept = []
    while sorted_boxes:
        b = sorted_boxes.pop(0)
        kept.append(b)
        sorted_boxes = [o for o in sorted_boxes if _iou(b, o) < iou_thr]
    return kept


def _do_inference(frame, rx, ry, rw, rh):
    """
    Chạy YOLOv8 trên ROI của frame.
    Trả về (best_cls, best_conf, best_box, boxes_data) với boxes_data đã convert
    sang toạ độ frame gốc. best_box là dict bbox có conf cao nhất (hoặc None).

    Filter áp dụng (ngoài conf của model.predict):
    - conf < MIN_DETECTION_CONF        -> bỏ
    - aspect ratio ngoài [MIN, MAX]    -> bỏ (cube phải gần vuông)
    - diện tích ngoài [MIN, MAX] %ROI  -> bỏ (cube không quá to/nhỏ)
    - NMS loại box trùng               -> giữ conf cao nhất
    - color mismatch                   -> bỏ (màu HSV trong box không khớp class,
                                          vd tay da người nhận nhầm white_cube)
    """
    roi = frame[ry:ry + rh, rx:rx + rw]
    # Vẫn truyền conf cho model.predict (một số version có tôn trọng)
    results = model.predict(roi, conf=MIN_DETECTION_CONF, verbose=False)

    roi_area = max(1, rw * rh)
    raw_boxes = []

    for r in results:
        if r.boxes is None or len(r.boxes) == 0:
            continue
        for box in r.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            cls_name = model.names[cls_id]

            # Filter 1: confidence (defensive — nếu model.predict không filter không)
            if conf < MIN_DETECTION_CONF:
                continue

            x1, y1, x2, y2 = box.xyxy[0].tolist()
            bw = max(1.0, x2 - x1)
            bh = max(1.0, y2 - y1)

            # Filter 2: aspect ratio (cube gần vuông, loại tay/vật dài)
            aspect = bw / bh
            if aspect < MIN_ASPECT or aspect > MAX_ASPECT:
                continue

            # Filter 3: diện tích hợp lý so với ROI
            area_ratio = (bw * bh) / roi_area
            if area_ratio < MIN_BOX_AREA_RATIO or area_ratio > MAX_BOX_AREA_RATIO:
                continue

            # Chỉ quan tâm các class cube
            if cls_name not in CUBE_CLASSES:
                continue

            raw_boxes.append({
                "class": cls_name,
                "conf": float(conf),
                "x1": int(x1 + rx), "y1": int(y1 + ry),
                "x2": int(x2 + rx), "y2": int(y2 + ry),
            })

    # NMS: gộp các box trùng nhau
    boxes_data = _nms(raw_boxes, NMS_IOU)

    # Filter 4 (mới): color verification — màu HSV thực sự trong box có khớp class?
    #   Box được dự đoán là cube thì phần lớn pixel phải có màu đúng của cube đó.
    #   Tay người (da) có S~60-90 nên fail white_cube; fail red/yellow do hue khác.
    verified_boxes = [b for b in boxes_data if _verify_box_color(frame, b)]
    if verified_boxes:
        boxes_data = verified_boxes

    # best_cls = class cube có conf cao nhất sau khi đã qua tất cả filter
    best_cls = None
    best_conf = 0.0
    best_box = None
    for b in boxes_data:
        if b["class"] in CUBE_CLASSES and b["conf"] > best_conf:
            best_conf = b["conf"]
            best_cls = b["class"]
            best_box = b

    return best_cls, best_conf, best_box, boxes_data


def _run_detection_once() -> str:
    """
    Chạy YOLOv8 detection trên ROI của frame hiện tại.
    Returns: tên class ('red_cube'/'white_cube'/'yellow_cube') hoặc 'none' nếu không thấy.
    Cũng cập nhật cache last_detection (kèm bounding boxes) cho UI.

    Pipeline:
      1) YOLOv8 inference -> best_cls, best_box
      2) Tính (e_abs, dx, dy) từ best_box
      3) Fuzzy pick score -> (R, action)
      4) Nếu FUZZY_ENABLED_DEFAULT:
         - PICK   -> _trigger_with_compensation()
         - VERIFY -> _enter_verify_mode()
         - REJECT -> no-op
      5) Ngược lại (fallback): _maybe_auto_trigger()

    Lưu ý: dùng `camera_frame` (frame đã được camera_thread grab sẵn) để tránh
    cạnh tranh buffer với /snapshot endpoint.
    """
    global camera_frame
    if model is None:
        return "none"
    if camera_frame is None:
        return "none"

    try:
        with camera_lock:
            frame = camera_frame
        if frame is None:
            return "none"
        # copy() để camera_thread có thể tiếp tục ghi đè camera_frame mà không ảnh hưởng inference
        frame = frame.copy()

        # Crop ROI ở giữa
        h, w = frame.shape[:2]
        rw, rh = 400, 300
        rx, ry = (w - rw) // 2, (h - rh) // 2

        best_cls, best_conf, best_box, boxes_data = _do_inference(frame, rx, ry, rw, rh)
        _update_last_detection(best_cls, boxes_data, frame.shape[:2])

        # --- Image offset is for UI only; calibrated millimetres drive motion. ---
        e_abs = dx = dy = 0.0
        if best_box is not None:
            e_abs, dx, dy = compute_center_offsets(best_box, rx, ry, rw, rh)

        # Thu thập features trước (cần cho cả ML và rule-based)
        # Features sẽ được dùng bởi ML predict zone
        # _capture_ml_frame cần zone info, dùng tạm rule-based zone để lấy
        temp_zone = None
        if best_box is not None:
            temp_zone = classify_pick_zone(best_box, rx, ry, rw, rh)
            _capture_ml_frame(best_cls, best_conf, temp_zone, best_box, rx, ry, rw, rh)

        # Lấy ML features từ 5 frame history
        ml_features = _current_ml_features(best_cls) if best_cls in CUBE_CLASSES else None

        # ML zone classification - ưu tiên ML, fallback về rule-based
        pick_zone = None
        localization_reason = "no object in a pick zone"
        if best_box is not None:
            if ml_features and robot_ml.status().get("ready"):
                # Dùng ML để phân loại zone
                pick_zone = classify_pick_zone_ml(ml_features, best_box, rx, ry, rw, rh)
                zone_src = pick_zone.get("zone_source", "rule_based_fallback")
                # Ghi đè "độ tin cậy" hiển thị = model_proba × proximity-to-center.
                # UI sẽ thấy số này thay vì raw zone_confidence của model
                # (DecisionTree luôn trả 1.00 nếu pixel_v nằm sâu trong band).
                pick_conf = float(pick_zone.get("pick_confidence", 0.0))
                model_proba_raw = pick_zone.get("ml_zone_confidence")
                with last_ml_lock:
                    last_ml["zone_confidence"] = round(pick_conf, 4)
                    if model_proba_raw is not None:
                        last_ml["zone_source"] = (
                            f"ml:{float(model_proba_raw):.2f}·dc={pick_conf:.2f}"
                        )
                    last_ml["pick_confidence"] = round(pick_conf, 4)
                    last_ml["pick_distance"] = float(pick_zone.get("pick_distance", 0.0))
                localization_reason = (
                    f"{pick_zone['id']} ({zone_src}) centre=({pick_zone['center_x']:.0f},"
                    f"{pick_zone['center_y']:.0f}), e={e_abs:.2f}"
                )
            else:
                # Fallback: dùng rule-based zone
                pick_zone = temp_zone
                pick_conf = float(pick_zone.get("pick_confidence", 0.0))
                with last_ml_lock:
                    last_ml["zone_confidence"] = round(pick_conf, 4)
                    last_ml["pick_confidence"] = round(pick_conf, 4)
                    last_ml["pick_distance"] = float(pick_zone.get("pick_distance", 0.0))
                localization_reason = (
                    f"{pick_zone['id']} (rule_based_no_ml) centre=({pick_zone['center_x']:.0f},"
                    f"{pick_zone['center_y']:.0f}), e={e_abs:.2f}"
                )
            e_abs = pick_zone["center_error"]
            dx, dy = pick_zone["dx"], pick_zone["dy"]

        # --- Fuzzy decision ---
        conf_for_fuzzy = best_conf if best_cls else 0.0
        R, action = fuzzy_pick_score(conf_for_fuzzy, e_abs)
        action = apply_fuzzy_pick_limits(conf_for_fuzzy, e_abs, action)
        # _ml_decision ghi đè zone_confidence bằng raw model prob (DecisionTree → 1.00).
        # Lưu lại pick_confidence từ classify_pick_zone_ml trước khi bị ghi đè.
        _pending_pick_conf = None
        if pick_zone and "pick_confidence" in pick_zone:
            _pending_pick_conf = float(pick_zone["pick_confidence"])
        ml_features_decision, ml_prediction = _ml_decision(best_cls)
        # Restore pick_confidence sau _ml_decision (bị ghi đè bởi raw model prob).
        if _pending_pick_conf is not None:
            with last_ml_lock:
                last_ml["zone_confidence"] = round(_pending_pick_conf, 4)
                last_ml["pick_confidence"] = round(_pending_pick_conf, 4)
                last_ml["pick_distance"] = float(pick_zone.get("pick_distance", 0.0))
        action = _combine_pick_action(action, ml_prediction, best_cls in CUBE_CLASSES)
        # A configured calibration is a safety contract: do not fall back to
        # arbitrary pixel/servo offsets when it says the object is unsafe.
        if False:  # legacy continuous-calibration policy is disabled
            action = "PREVIEW"
            localization_reason = "preview only — dynamic motion is disabled"
        elif False:
            action = "REJECT"
            R = 0.0
            add_log("VISION", f"Pick rejected: {localization_reason}")
        comp = None
        _update_last_fuzzy(best_cls, best_conf, e_abs, R, action, dx, dy, comp,
                           pick_zone, True, localization_reason)
        _append_fuzzy_log(best_cls, best_conf, e_abs, R, action, dx, dy, comp)

        # --- Phân nhánh ---
        if FUZZY_ENABLED_DEFAULT:
            if best_cls in CUBE_CLASSES:
                if action == "PICK":
                    _maybe_auto_trigger(best_cls, pick_zone["id"] if pick_zone else None)
                elif action == "VERIFY":
                    _enter_verify_mode(best_cls, best_conf, e_abs, R, dx, dy, pick_zone)
                # REJECT: no-op
        else:
            # Fallback cũ
            if best_cls and best_cls in CUBE_CLASSES:
                _maybe_auto_trigger(best_cls)

        # Luôn update state machine (kể cả khi không thấy cube)
        # để tự reset về IDLE khi cube biến mất / timeout.
        _update_scenario_state_on_detection(best_cls)
        return best_cls if best_cls else "none"
    except Exception as e:
        print(f"[Detection] Error: {e}")
        import traceback
        traceback.print_exc()
    return "none"


def run_detection(wait_for_lock_s: float = 0.0) -> str:
    """Run inference; a sensor request may briefly wait for preview inference."""
    acquired = (inference_lock.acquire(timeout=wait_for_lock_s)
                if wait_for_lock_s > 0 else inference_lock.acquire(blocking=False))
    if not acquired:
        return "busy"
    try:
        # Clear the previous bbox before inference. A picked cube must not
        # remain visible as a stale overlay while YOLO processes the next frame.
        _update_last_detection(None, [], None)
        return _run_detection_once()
    finally:
        inference_lock.release()


def detection_loop():
    """Background thread: chạy YOLOv8 mỗi ~1s để cache last_detection luôn tươi."""
    print("[Detection Loop] Started")
    while True:
        try:
            with last_detection_lock:
                age = time.time() - last_detection["timestamp"] if last_detection["timestamp"] > 0 else 999
                has_result = last_detection["color"] is not None
            # Nếu cache cũ quá 1s HOẶc chưa từng có -> chạy lại
            # The UART DETECT worker owns inference while ESP32 is waiting.
            fms_state = get_fms_state()["state"]
            if fms_state != "DETECTING" and (age > LIVE_DETECTION_INTERVAL_S or not has_result):
                if model is not None and camera_frame is not None:
                    run_detection()

            # Fuzzy VERIFY timeout check
            try:
                fms = get_fms_state()
                if fms["state"] == "VERIFY":
                    if time.time() - _verify_start_ts > _VERIFY_TIMEOUT_S:
                        print(f"[Fuzzy] VERIFY timeout ({_VERIFY_TIMEOUT_S}s)")
                        with _fuzzy_log_lock:
                            buf_size = len(_verify_buffer)
                        if buf_size >= 2:
                            _evaluate_verify_buffer()
                        else:
                            _fms_set("IDLE", reason="verify_timeout_no_data")
                            with _fuzzy_log_lock:
                                _verify_buffer.clear()
            except Exception:
                pass
        except Exception as e:
            print(f"[Detection Loop] Error: {e}")
        time.sleep(0.08)


def draw_detections(frame):
    """Vẽ bounding boxes + ROI + info overlay lên frame. Trả về frame đã vẽ."""
    h, w = frame.shape[:2]

    # Vẽ ROI (khung detection)
    rw, rh = 400, 300
    rx, ry = (w - rw) // 2, (h - rh) // 2
    cv2.rectangle(frame, (rx, ry), (rx + rw, ry + rh), (255, 0, 0), 1)
    cv2.putText(frame, "ROI", (rx + 4, ry + 14),
                cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 0), 1)
    roi_cx, roi_cy = rx + rw // 2, ry + rh // 2
    cv2.drawMarker(frame, (roi_cx, roi_cy), (255, 0, 0),
                   markerType=cv2.MARKER_CROSS, markerSize=18, thickness=2)
    cv2.putText(frame, "ROI center", (roi_cx + 7, roi_cy - 7),
                cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 0), 1)

    # Show the nine taught longitudinal bands and every centre used by fuzzy logic.
    for fraction in PICK_ZONE_X_SPLITS:
        x = int(rx + fraction * rw)
        cv2.line(frame, (x, ry), (x, ry + rh), (255, 128, 0), 2)
    for fraction in PICK_ZONE_Y_SPLITS:
        y = int(ry + fraction * rh)
        cv2.line(frame, (rx, y), (rx + rw, y), (255, 128, 0), 2)
    for index, zone_id in enumerate(PICK_ZONE_IDS):
        row, col = divmod(index, PICK_ZONE_COLS)
        left = int(rx + (0.0 if col == 0 else PICK_ZONE_X_SPLITS[col - 1]) * rw)
        top = int(ry + (0.0 if row == 0 else PICK_ZONE_Y_SPLITS[row - 1]) * rh)
        cx = int(rx + PICK_ZONE_X_TARGETS[col] * rw)
        cy = int(ry + PICK_ZONE_Y_TARGETS[row] * rh)
        cv2.drawMarker(frame, (cx, cy), (0, 255, 255), markerType=cv2.MARKER_CROSS, markerSize=16, thickness=2)
        cv2.putText(frame, zone_id.upper(), (left + 7, top + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 0), 1)

    # Lấy detection mới nhất
    with last_detection_lock:
        boxes = list(last_detection["boxes"])
        det_color = last_detection["color"]
        det_ts = last_detection["timestamp"]

    # Vẽ từng bounding box và tâm bbox. Tâm của bbox tốt nhất được nối với
    # tâm ROI; chính độ lệch này được chuẩn hóa thành e cho fuzzy logic.
    best_box = None
    for box in boxes:
        x1, y1, x2, y2 = box["x1"], box["y1"], box["x2"], box["y2"]
        cls = box["class"]
        conf = box["conf"]
        color = COLOR_MAP.get(cls, (0, 255, 0))
        dx1 = max(0, x1 - BBOX_OVERLAY_PADDING_PX)
        dy1 = max(0, y1 - BBOX_OVERLAY_PADDING_PX)
        dx2 = min(frame.shape[1] - 1, x2 + BBOX_OVERLAY_PADDING_PX)
        dy2 = min(frame.shape[0] - 1, y2 + BBOX_OVERLAY_PADDING_PX)
        cv2.rectangle(frame, (dx1, dy1), (dx2, dy2), color, 2)

        label = f"{cls} {conf:.0%}"
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        ly = max(dy1 - 4, th + 4)
        cv2.rectangle(frame, (dx1, ly - th - 4), (dx1 + tw + 4, ly), color, -1)
        cv2.putText(frame, label, (dx1 + 2, ly - 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
        bx, by = (x1 + x2) // 2, (y1 + y2) // 2
        cv2.circle(frame, (bx, by), 4, color, -1)
        cv2.circle(frame, (bx, by), 6, (255, 255, 255), 1)
        if best_box is None or conf > best_box["conf"]:
            best_box = box

    if best_box is not None:
        bx = (best_box["x1"] + best_box["x2"]) // 2
        by = (best_box["y1"] + best_box["y2"]) // 2
        zone = classify_pick_zone(best_box, rx, ry, rw, rh)
        zone_center = (int(zone["center_x"]), int(zone["center_y"]))
        cv2.line(frame, zone_center, (bx, by), (0, 255, 255), 2)
        cv2.circle(frame, (bx, by), 7, (0, 255, 255), 2)
        cv2.putText(frame, f"{zone['id']}  e={zone['center_error']:.2f}", (bx + 8, by + 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)

    # Overlay info
    info_color = (0, 255, 255) if det_color else (160, 160, 160)
    cv2.putText(frame, f"Detected: {det_color or 'none'}",
                (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, info_color, 2)
    cv2.putText(frame, f"Objects: {len(boxes)}",
                (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    if det_ts > 0:
        age = time.time() - det_ts
        age_txt = f"Last: {int(age*1000)}ms ago" if age < 60 else f"Last: {int(age)}s ago"
        cv2.putText(frame, age_txt, (10, h - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 200, 200), 1)
    cv2.putText(frame, time.strftime("%H:%M:%S"), (w - 90, 25),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

    # ---- Fuzzy overlay ----
    with last_fuzzy_lock:
        lf = dict(last_fuzzy)
    ix, iy = 10, h - 130
    cv2.rectangle(frame, (ix - 4, iy - 18), (ix + 240, iy + 105), (0, 0, 0), -1)
    cv2.putText(frame, f"Detected: {lf['class'] or 'none'}",
                (ix, iy), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.putText(frame, f"Conf: {lf['conf']:.2f}",
                (ix, iy + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.putText(frame, f"E:    {lf['e']:.2f}",
                (ix, iy + 40), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    zone_text = (lf.get("localization") or {}).get("id", "--")
    cv2.putText(frame, f"Zone: {zone_text}",
                (ix, iy + 60), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    color_action = {"PICK": (0, 255, 0), "VERIFY": (0, 255, 255),
                    "REJECT": (0, 0, 255)}.get(lf["action"], (200, 200, 200))
    cv2.putText(frame, f"R:    {lf['R']:.1f}  [{lf['action']}]",
                (ix, iy + 80), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color_action, 2)
    # Make the fuzzy rejection explainable in the live image: centre error and
    # class confidence are separate inputs, so a centred but uncertain cube is
    # intentionally rejected.
    if not lf['class']:
        fuzzy_reason = "Why: no cube"
    elif lf['conf'] < FUZZY_MIN_CONFIDENCE:
        fuzzy_reason = "Why: LOW CONFIDENCE"
    elif lf['e'] > FUZZY_MAX_CENTER_ERROR:
        fuzzy_reason = "Why: OFF CENTER"
    else:
        fuzzy_reason = "Why: fuzzy verify"
    cv2.putText(frame, fuzzy_reason, (ix, iy + 100),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, color_action, 1)

    return frame


# ============================================================================
# SCENARIOS - KỊCH BẢN THEO MÀU
# ============================================================================
# Mỗi scenario là list các step, mỗi step là [base, shoulder, elbow, wrist, gripper]

# ---------- AUTO / MANUAL MODE ----------
# AUTO:   detection_loop tự gửi RUN:... xuống ESP32 khi YOLO thấy cube
#         (có debounce để tránh spam, mặc định 2.5s giữa 2 lần trigger cùng màu)
# MANUAL: không tự động; user phải bấm "▶ Chạy kịch bản"
auto_mode_lock = threading.Lock()
auto_mode: bool = True  # mặc định AUTO
# Lưu lần cuối trigger mỗi màu, để debounce
_last_auto_trigger: Dict[str, float] = {}
AUTO_TRIGGER_DEBOUNCE_S = 2.5
# Lưu lần trigger gần nhất (màu + ts + msg) để UI hiển thị
_last_auto_trigger_info: Dict[str, Any] = {"color": None, "ts": 0.0, "ok": None, "message": ""}

# One physical cube is processed in independently taught scripts.  Phase 1
# (zone) is complete on its own; if a matching Phase 2 (colour) exists, it is
# chained after the ESP32 reports DONE.
_staged_job_lock = threading.Lock()
_staged_job: Dict[str, Any] = {
    "stage": "IDLE",       # IDLE | PHASE1_ONLY_RUNNING | PHASE1_RUNNING | PHASE2_RUNNING | ERROR
    "color": None,
    "zone": None,
    "started_at": 0.0,
}

# ---------- Scenario state machine ----------
# Tránh AUTO trigger lặp khi cube còn nằm trong ROI:
#   - IDLE:       sẵn sàng trigger kịch bản
#   - RUNNING:    đang chạy kịch bản -> KHÔNG trigger lại
# Chuyển RUNNING -> IDLE khi:
#   - timeout SCENARIO_RUNNING_TIMEOUT_S (8s)  [an toàn khi ESP32 bị treo]
#   - HOẶC cube biến mất khỏi ROI liên tục CLEAR_AFTER_DISAPPEAR_S (1.5s)
#     [robot đã gắp cube lên rồi -> sẵn sàng cho vật tiếp theo]
_scenario_state_lock = threading.Lock()
_scenario_state: str = "IDLE"
_scenario_running_color: Optional[str] = None
_scenario_running_start: float = 0.0
SCENARIO_RUNNING_TIMEOUT_S = 8.0
_last_cube_seen_ts: float = 0.0
CLEAR_AFTER_DISAPPEAR_S = 1.5


# ============================================================================
# FUZZY STATE MACHINE (9 trạng thái - FMS)
# ============================================================================
# Theo tài liệu §6-7:
#   IDLE         : chờ vật
#   SENSOR_BLOCK : băng vừa dừng, đợi YOLO
#   DETECTING    : đang chạy YOLO
#   VERIFY       : đang verify (buffer 5 frame + median)
#   RUNNING      : ESP32 đang chạy kịch bản
#   RETURN_HOME  : robot đang về home
#   RESUME       : đang bật lại relay (băng chạy)
#   ERROR        : lỗi (timeout, exception)
#   STOPPED      : STOP khẩn cấp
FMS_STATES = ("IDLE", "SENSOR_BLOCK", "DETECTING", "VERIFY", "WAITING_PICK",
              "RUNNING", "RETURN_HOME", "RESUME", "ERROR", "STOPPED")

_fms_lock = threading.Lock()
_fms_state: str = "IDLE"
_fms_state_entered: float = 0.0
_fms_state_detail: Dict[str, Any] = {}

# Buffer cho VERIFY state (5 frame)
_VERIFY_BUFFER_SIZE = 5
_VERIFY_TIMEOUT_S = 3.0
_verify_buffer: List[Dict[str, Any]] = []
_verify_start_ts: float = 0.0


def _fms_set(new_state: str, **detail) -> None:
    """Chuyển FMS state (chỉ log khi state thực sự đổi)."""
    global _fms_state, _fms_state_entered, _fms_state_detail
    with _fms_lock:
        old = _fms_state
        if old == new_state:
            return
        _fms_state = new_state
        _fms_state_entered = time.time()
        _fms_state_detail = dict(detail)
    try:
        add_log("FMS", f"{old} -> {new_state} ({detail})")
    except Exception:
        pass


def get_fms_state() -> Dict[str, Any]:
    """Trả về FMS state hiện tại cho UI / API."""
    with _fms_lock:
        return {
            "state": _fms_state,
            "elapsed_s": round(time.time() - _fms_state_entered, 2),
            "detail": dict(_fms_state_detail),
        }


def reset_fms_state() -> None:
    """Force reset FMS về IDLE (gọi từ API /api/fms/reset)."""
    _fms_set("IDLE", reason="manual_reset")
    with _fuzzy_log_lock:
        _verify_buffer.clear()


# ============================================================================
# ARM COMPENSATION TRIGGER
# ============================================================================
def _fit_pick_vertical_clearance(waypoints, robot, minimum_clearance_mm=30.0):
    """Fit approach/lift height to the reachable top of this *specific* XY.

    A fixed ``pick_z + 60`` can lie just outside the IK envelope near one
    side of the belt, even though the taught grasp height itself is valid.
    Search downward for a reachable common approach/lift height.  We still
    fail closed if it cannot preserve the configured minimum clearance.
    """
    if len(waypoints) < 4:
        raise ValueError("pick plan is incomplete")
    x, y, pick_z, roll, _ = waypoints[1]
    requested_z = max(float(waypoints[0][2]), float(waypoints[3][2]))
    minimum_z = float(pick_z) + float(minimum_clearance_mm)
    candidate_z = requested_z
    reachable_z = None

    while candidate_z + 1e-6 >= minimum_z:
        # Approach is open; lift is closed.  The first five IK joints are
        # identical for both gripper states, so testing the approach is enough.
        if robot.inverse_kinematics(x, y, candidate_z, roll=roll,
                                    target_pitch=None, elbow_up=True,
                                    gripper=waypoints[0][4]) is not None:
            reachable_z = candidate_z
            break
        candidate_z -= 1.0

    if reachable_z is None:
        raise ValueError(
            f"cannot keep {minimum_clearance_mm:.0f}mm vertical clearance at "
            f"({x:.1f}, {y:.1f}); teach a reachable pick Z or adjust robot limits"
        )

    adjusted = list(waypoints)
    for index in (0, 3):
        wx, wy, _, wroll, gripper = adjusted[index]
        adjusted[index] = (wx, wy, reachable_z, wroll, gripper)
    return adjusted, requested_z, reachable_z


def _trigger_localized_pick(color, point):
    """Plan a complete pick from a calibrated belt point, then send one RUN."""
    global _scenario_state, _scenario_running_color, _scenario_running_start

    # Dynamic XYZ/IK motion was removed with the robot_kinematics dependency.
    # Fixed, taught scenarios remain the supported way to move the arm.
    add_log("ARM", "Dynamic IK is disabled; use a taught scenario")
    return False

    with auto_mode_lock:
        if not auto_mode:
            return False
    with _scenario_state_lock:
        if _scenario_state == "RUNNING":
            return False

    try:
        with workspace_lock:
            if not workspace_calibration.ready:
                raise ValueError("workspace calibration is not enabled")
            waypoints = workspace_calibration.build_pick_waypoints(point, color)
            min_clearance = float(workspace_calibration.config.get("motion", {}).get(
                "min_approach_clearance_mm", 30.0
            ))
        with robot_lock:
            waypoints, requested_z, reachable_z = _fit_pick_vertical_clearance(
                waypoints, robot_arm, min_clearance
            )
            steps = robot_kinematics.build_pick_place_steps(waypoints, robot_arm, elbow_up=True)
    except (KeyError, TypeError, ValueError) as exc:
        reason = f"Dynamic pick blocked: {exc}"
        add_log("ARM", reason)
        _fms_set("ERROR", reason="dynamic_pick_plan_failed", error=str(exc))
        # Distinguish a visual PICK from a successful motion plan. The DETECT
        # handler recognises PICK_BLOCKED and keeps the belt interlocked.
        with last_fuzzy_lock:
            last_fuzzy["action"] = "PICK_BLOCKED"
            last_fuzzy["localization_reason"] = reason
            last_fuzzy["ts"] = time.time()
        # Do not resume the belt after an IK/planning failure: the object is
        # still in the pick zone and needs operator intervention.
        return False

    payload = "|".join(",".join(str(angle) for angle in step) for step in steps)
    ok = send_to_esp32(f"RUN:{payload}")
    if not ok:
        _fms_set("ERROR", reason="dynamic_pick_uart_failed")
        return False

    with _scenario_state_lock:
        _scenario_state = "RUNNING"
        _scenario_running_color = color
        _scenario_running_start = time.time()
    _last_auto_trigger[color] = time.time()
    message = (f"Dynamic pick {color}: belt=({point['belt_x_mm']:.1f},"
               f"{point['belt_y_mm']:.1f})mm -> robot=({point['robot_x_mm']:.1f},"
               f"{point['robot_y_mm']:.1f})mm, {len(steps)} IK steps")
    _last_auto_trigger_info.update({
        "color": color, "ts": time.time(), "ok": True, "message": message,
    })
    if reachable_z < requested_z - 0.1:
        add_log("ARM", f"Approach/lift adjusted for IK: {requested_z:.1f} -> {reachable_z:.1f} mm")
    add_log("ARM", message)
    return True


def _trigger_with_compensation(color, dx, dy, comp):
    """
    Gửi RUN xuống ESP32 với scenario đã được bù theo (dx, dy).
    Nếu ARM_INTERPOLATION_ENABLED=False hoặc comp=None -> fallback về _maybe_auto_trigger.

    Guard rails (FIX TREO SERVER + FIX MANUAL MODE):
      1) Nếu mode=MANUAL -> KHÔNG auto-gửi RUN (user phải bấm tay).
      2) Nếu state=RUNNING -> KHÔNG gửi RUN trùng (debounce scenario đang chạy).
    """
    global _scenario_state, _scenario_running_color, _scenario_running_start

    # --- Guard rail 1: tôn trọng MANUAL mode ---
    with auto_mode_lock:
        if not auto_mode:
            return  # user muốn điều khiển tay, không auto-trigger

    # --- Guard rail 2: tránh gửi RUN trùng khi scenario đang chạy ---
    with _scenario_state_lock:
        if _scenario_state == "RUNNING":
            return

    if not ARM_INTERPOLATION_ENABLED or comp is None:
        _maybe_auto_trigger(color)
        return

    with scenarios_lock:
        base_steps = [list(s) for s in scenarios.get(color, [])]
    if not base_steps:
        add_log("ARM", f"Không có scenario cho {color}, fallback trigger thường")
        _maybe_auto_trigger(color)
        return

    new_steps = apply_compensation_to_scenario(base_steps, comp)
    payload = "|".join(",".join(str(a) for a in s) for s in new_steps)
    ok = send_to_esp32(f"RUN:{payload}")

    # Cập nhật state cũ (backward compat với UI hiện tại)
    if ok:
        with _scenario_state_lock:
            _scenario_state = "RUNNING"
            _scenario_running_color = color
            _scenario_running_start = time.time()
    _last_auto_trigger[color] = time.time()
    msg = (f"Pick {color} dx={dx:+.2f} dy={dy:+.2f} "
           f"Δ=[{comp['delta_base']:+.1f}°, "
           f"{comp['delta_shoulder']:+.1f}°, "
           f"{comp['delta_elbow']:+.1f}°]")
    _last_auto_trigger_info.update({
        "color": color, "ts": time.time(), "ok": ok, "message": msg,
    })
    add_log("ARM", msg)
    # Log thêm dòng "picked"
    _append_fuzzy_log(color, last_fuzzy["conf"], last_fuzzy["e"],
                      last_fuzzy["R"], "PICK", dx, dy, comp, picked=ok)


# ============================================================================
# VERIFY MODE (buffer 5 frame + median)
# ============================================================================
def _enter_verify_mode(cls, conf, e, R, dx, dy, localization=None):
    """
    Băng đã được ESP32 dừng (SENSOR_BLOCK). Lưu mẫu hiện tại vào buffer.
    Khi buffer đầy 5 frame -> gọi _evaluate_verify_buffer().
    Timeout 3s cũng trigger evaluate (trong detection_loop).
    """
    global _verify_start_ts
    # Do not call _fms_set while holding _fms_lock: _fms_set takes the same
    # non-reentrant lock and previously deadlocked the detection thread here.
    with _fms_lock:
        should_enter_verify = _fms_state != "VERIFY"
    if should_enter_verify:
        _fms_set("VERIFY", color=cls, R=R, dx=dx, dy=dy)
    with _fuzzy_log_lock:
        _verify_buffer.append({
            "conf": conf, "e": e, "R": R,
            "ts": time.time(), "class": cls, "dx": dx, "dy": dy,
            "localization": localization,
        })
        if len(_verify_buffer) > _VERIFY_BUFFER_SIZE:
            _verify_buffer.pop(0)
    _verify_start_ts = time.time()
    if len(_verify_buffer) >= _VERIFY_BUFFER_SIZE:
        _evaluate_verify_buffer()


def _evaluate_verify_buffer():
    """
    Tính median conf/e/dx/dy từ buffer 5 frame, gọi lại fuzzy_pick_score.
    PICK   -> _trigger_with_compensation
    REJECT -> IDLE
    VERIFY -> giữ nguyên
    """
    with _fuzzy_log_lock:
        if not _verify_buffer:
            return
        samples = list(_verify_buffer)

    # With nine narrower longitudinal bands, a noisy edge detection can move
    # between adjacent zones over five frames.  Vote for one zone first, then
    # feed Fuzzy only offsets measured against that same zone centre.
    zone_counts: Dict[str, int] = {}
    for sample in samples:
        localization = sample.get("localization") or {}
        zone_id = localization.get("id")
        if zone_id in PICK_ZONE_IDS:
            zone_counts[zone_id] = zone_counts.get(zone_id, 0) + 1
    verified_zone_id = max(zone_counts, key=zone_counts.get) if zone_counts else None
    stable_samples = [sample for sample in samples
                      if (sample.get("localization") or {}).get("id") == verified_zone_id]
    if not stable_samples:
        stable_samples = samples

    confs = [s["conf"] for s in stable_samples]
    es    = [s["e"]    for s in stable_samples]
    dxs   = [s["dx"]   for s in stable_samples]
    dys   = [s["dy"]   for s in stable_samples]
    cls   = stable_samples[-1]["class"]
    verified_zone = next((s.get("localization") for s in reversed(stable_samples)
                          if s.get("localization") is not None), None)
    mc  = float(np.median(confs))
    me  = float(np.median(es))
    mdx = float(np.median(dxs))
    mdy = float(np.median(dys))
    R2, action2 = fuzzy_pick_score(mc, me)
    action2 = apply_fuzzy_pick_limits(mc, me, action2)
    comp2 = compute_arm_compensation(mdx, mdy)
    _, ml_prediction = _ml_decision(cls)
    action2 = _combine_pick_action(action2, ml_prediction, cls in CUBE_CLASSES)
    _update_last_fuzzy(cls, mc, me, R2, action2, mdx, mdy, comp2,
                       verified_zone, True, "median of zone-centre frames")
    _append_fuzzy_log(cls, mc, me, R2, action2, mdx, mdy, comp2)

    if action2 == "PICK":
        if cls in CUBE_CLASSES:
            _maybe_auto_trigger(cls, verified_zone["id"] if verified_zone else None)
    elif action2 == "REJECT":
        _fms_set("WAITING_PICK", reason="verify_reject")
    else:
        _fms_set("WAITING_PICK", reason="verify_inconclusive")
    with _fuzzy_log_lock:
        _verify_buffer.clear()


def get_mode() -> str:
    with auto_mode_lock:
        return "AUTO" if auto_mode else "MANUAL"


def set_mode(mode_str: str) -> Tuple[bool, str]:
    global auto_mode
    s = (mode_str or "").strip().upper()
    if s in ("AUTO", "1", "TRUE", "ON", "YES"):
        with auto_mode_lock:
            auto_mode = True
        return True, "Đã chuyển sang AUTO (tự động trigger khi detect)"
    if s in ("MANUAL", "0", "FALSE", "OFF", "NO"):
        with auto_mode_lock:
            auto_mode = False
        return True, "Đã chuyển sang MANUAL (chỉ chạy khi bấm nút)"
    return False, f"Mode không hợp lệ: '{mode_str}' (chấp nhận AUTO/MANUAL)"


def trigger_scenario_for_color(color: str, zone_id: Optional[str] = None) -> Tuple[bool, str]:
    """Run phase 1 for its zone; chain phase 2 only when its script exists."""
    if color not in CUBE_CLASSES:
        return False, f"Màu không hợp lệ: {color}"
    if zone_id not in PICK_ZONE_IDS:
        return False, "Vật chưa thuộc vùng gắp hợp lệ"
    # The record is created at the sole phase-1 dispatch point, not only in
    # the automatic caller. A brief cache protects the verified five frames
    # while the detector changes to the next camera frame.
    trial_features = _recent_ml_features(color)
    # Pure Fuzzy is deliberately immediate.  No 5-frame ML feature window is
    # required to dispatch its taught scenario.
    if trial_features is None and DECISION_MODE == "fuzzy":
        trial_features = {}
    if trial_features is None:
        return False, "Chưa đủ 5 frame vision trước RUN; giữ băng tải để thu dữ liệu"
    trial_prediction = robot_ml.predict(trial_features) if trial_features else None
    pick_id = zone_pick_key(zone_id)
    place_id = color_place_key(color)
    with scenarios_lock:
        pick_steps = [list(step) for step in scenarios.get(pick_id, [])]
        place_steps = [list(step) for step in scenarios.get(place_id, [])]
    if not pick_steps:
        return False, f"Chưa có kịch bản gắp/nâng cho {pick_id}"

    # Pha 2 là tùy chọn. Chỉ RUNHOLD khi thực sự sẽ nối sang pha 2; nếu không,
    # RUN thường để ESP32 tự kết thúc Pha 1 và cho băng tải chạy lại.
    chain_phase2 = bool(place_steps)
    payload = "|".join(",".join(str(a) for a in step) for step in pick_steps)
    ok = send_to_esp32(f"RUNHOLD:{payload}" if chain_phase2 else f"RUN:{payload}")
    if ok:
        if trial_features:
            trial_features["zone_id"] = zone_id
            robot_ml.start_trial(trial_features, ML_EXPERIMENT_ID, trial_prediction,
                                 trace=_decision_trace(trial_features), class_id=color)
        else:
            add_log("ML", "Fuzzy-only RUN ngay: chưa đủ 5 frame nên không ghi trial ML")
        with _staged_job_lock:
            _staged_job.update({
                "stage": "PHASE1_RUNNING" if chain_phase2 else "PHASE1_ONLY_RUNNING",
                "color": color, "zone": zone_id,
                "started_at": time.time(),
            })
        if chain_phase2:
            return True, f"Pha 1: đã gửi {len(pick_steps)} bước gắp/nâng {zone_id}; nhớ {color} cho pha 2"
        return True, f"Pha 1: đã gửi {len(pick_steps)} bước gắp/nâng {zone_id}; không có {place_id} nên kết thúc độc lập"
    return False, "Gửi UART thất bại"


def advance_staged_job_on_done() -> Tuple[bool, str]:
    """Finish independent phase 1, or advance a chained phase 1 -> phase 2."""
    with _staged_job_lock:
        stage = _staged_job["stage"]
        color = _staged_job["color"]
        zone_id = _staged_job["zone"]
        if stage == "PHASE1_ONLY_RUNNING":
            _staged_job.update({"stage": "IDLE", "color": None, "zone": None, "started_at": 0.0})
            reset_scenario_state(clear_staged=False)
            _set_sensor_cycle(False)
            _fms_set("IDLE", reason="phase1_only_done")
            robot_ml.mark_pending_ready()
            return True, "Pha 1 hoàn tất độc lập; chưa có pha 2 nên băng tải chạy lại"
        if stage == "PHASE1_RUNNING":
            _staged_job["stage"] = "PHASE2_SENDING"
        elif stage == "PHASE2_RUNNING":
            _staged_job.update({"stage": "IDLE", "color": None, "zone": None, "started_at": 0.0})
            reset_scenario_state(clear_staged=False)
            _set_sensor_cycle(False)
            _fms_set("IDLE", reason="phase2_done")
            robot_ml.mark_pending_ready()
            return True, "Pha 2 hoàn tất; băng tải có thể chạy lại"
        else:
            return False, "DONE không thuộc job hai pha"

    place_id = color_place_key(color)
    with scenarios_lock:
        place_steps = [list(step) for step in scenarios.get(place_id, [])]
    if not place_steps:
        with _staged_job_lock:
            _staged_job["stage"] = "ERROR"
        _fms_set("ERROR", reason="phase2_script_missing", color=color, zone=zone_id)
        return True, f"Pha 1 xong nhưng thiếu kịch bản {place_id}; giữ băng tải dừng"

    payload = "|".join(",".join(str(a) for a in step) for step in place_steps)
    if not send_to_esp32(f"RUN:{payload}"):
        with _staged_job_lock:
            _staged_job["stage"] = "ERROR"
        _fms_set("ERROR", reason="phase2_uart_failed", color=color, zone=zone_id)
        return True, "Không gửi được pha 2; giữ băng tải dừng"

    with _staged_job_lock:
        _staged_job.update({"stage": "PHASE2_RUNNING", "started_at": time.time()})
    with _scenario_state_lock:
        global _scenario_state, _scenario_running_color, _scenario_running_start
        _scenario_state = "RUNNING"
        _scenario_running_color = f"phase2:{color}"
        _scenario_running_start = time.time()
    _fms_set("RUNNING", phase=2, color=color, zone=zone_id, scenario=place_id)
    return True, f"Pha 1 xong; đã gửi pha 2 {place_id} ({len(place_steps)} bước)"


def _maybe_auto_trigger(color: str, zone_id: Optional[str] = None) -> None:
    """Được gọi từ run_detection. Nếu mode=AUTO, state=IDLE và cube mới -> trigger.

    Tránh trigger lặp khi cube còn nằm trong ROI: chỉ trigger khi state=IDLE.
    State RUNNING -> IDLE khi:
      - timeout SCENARIO_RUNNING_TIMEOUT_S (8s), HOẶC
      - cube biến mất khỏi ROI liên tục trong CLEAR_AFTER_DISAPPEAR_S (1.5s)
        (tức là robot đã gắp cube lên rồi).
    """
    global _last_auto_trigger_info, _scenario_state, _scenario_running_color, _scenario_running_start
    with auto_mode_lock:
        mode_on = auto_mode
    if not mode_on:
        return
    if not _sensor_cycle_is_active():
        # The live preview may show a cube while the belt is still moving.
        # It can update the overlay but must not send a motion command.
        return
    # 1) State machine: không trigger nếu đang chạy kịch bản
    with _scenario_state_lock:
        if _scenario_state == "RUNNING":
            return
    # 2) Debounce giữa 2 lần trigger cùng màu
    now = time.time()
    scenario_id = f"{zone_id}+{color}" if zone_id in PICK_ZONE_IDS else color
    last_ts = _last_auto_trigger.get(scenario_id, 0.0)
    if now - last_ts < AUTO_TRIGGER_DEBOUNCE_S:
        return
    # 3) Trigger
    _last_auto_trigger[scenario_id] = now
    ok, msg = trigger_scenario_for_color(color, zone_id)
    if ok:
        with _scenario_state_lock:
            _scenario_state = "RUNNING"
            _scenario_running_color = scenario_id
            _scenario_running_start = now
        _fms_set("RUNNING", color=color, zone=zone_id, scenario=scenario_id,
                 source="fuzzy_zone_PICK")
    _last_auto_trigger_info = {
        "color": scenario_id,
        "ts": now,
        "ok": ok,
        "message": msg,
    }
    add_log("AUTO", f"[{color}] {msg}")
    print(f"[AUTO] {'✅' if ok else '❌'} {color}: {msg}")


def _update_scenario_state_on_detection(best_cls: Optional[str]) -> None:
    """Gọi từ run_detection. Cập nhật state machine dựa trên detection mới nhất.

    - Nếu có cube: cập nhật _last_cube_seen_ts, không đổi state
    - Nếu không có cube: nếu state=RUNNING và (timeout HOẶC cube biến mất đủ lâu)
      thì reset về IDLE
    """
    global _last_cube_seen_ts, _scenario_state, _scenario_running_color, _scenario_running_start
    now = time.time()
    if best_cls and best_cls in CUBE_CLASSES:
        _last_cube_seen_ts = now
    # A staged two-phase job is completed only by ESP32 DONE.  The cube may
    # disappear from the camera during phase 1 because it is already held.
    with _staged_job_lock:
        if _staged_job["stage"] != "IDLE":
            return
    with _scenario_state_lock:
        if _scenario_state != "RUNNING":
            return
        # Check timeout: chạy quá lâu -> coi như lỗi, reset
        if now - _scenario_running_start > SCENARIO_RUNNING_TIMEOUT_S:
            print(f"[AUTO] Timeout scenario "
                  f"{_scenario_running_color} "
                  f"({now - _scenario_running_start:.1f}s) -> IDLE")
            _scenario_state = "IDLE"
            _scenario_running_color = None
            return
        # Check cube biến mất khỏi ROI liên tục trong CLEAR_AFTER_DISAPPEAR_S
        # (chỉ check khi best_cls is None, vì nếu cube vẫn còn thì robot
        # chưa nhặt xong -> giữ RUNNING)
        if best_cls is None and _last_cube_seen_ts > 0 \
                and (now - _last_cube_seen_ts) > CLEAR_AFTER_DISAPPEAR_S:
            print(f"[AUTO] Cube disappeared for "
                  f"{now - _last_cube_seen_ts:.1f}s -> IDLE "
                  f"(sẵn sàng cho vật tiếp theo)")
            _scenario_state = "IDLE"
            _scenario_running_color = None


def reset_scenario_state(clear_staged: bool = True) -> None:
    """Force reset state về IDLE (gọi từ API khi cần)."""
    global _scenario_state, _scenario_running_color, _scenario_running_start
    with _scenario_state_lock:
        _scenario_state = "IDLE"
        _scenario_running_color = None
        _scenario_running_start = 0.0
    if clear_staged:
        with _staged_job_lock:
            _staged_job.update({"stage": "IDLE", "color": None, "zone": None, "started_at": 0.0})
        _set_sensor_cycle(False)
    print("[AUTO] State đã force reset về IDLE")


def get_scenario_state() -> Dict[str, Any]:
    """Trả về state hiện tại cho UI (backward compat). Thêm fms_state cho UI mới."""
    with _staged_job_lock:
        staged = dict(_staged_job)
    with _scenario_state_lock:
        if _scenario_state == "RUNNING":
            elapsed = time.time() - _scenario_running_start
            remain = max(0, SCENARIO_RUNNING_TIMEOUT_S - elapsed)
            return {
                "state": "RUNNING",
                "color": _scenario_running_color,
                "elapsed_s": round(elapsed, 1),
                "remaining_s": round(remain, 1),
                "staged_job": staged,
                "fms_state": get_fms_state(),
            }
        return {
            "state": "IDLE",
            "color": None,
            "elapsed_s": 0.0,
            "remaining_s": 0.0,
            "staged_job": staged,
            "fms_state": get_fms_state(),
        }


def get_auto_trigger_info() -> Dict[str, Any]:
    """Trả về thông tin trigger gần nhất cho UI."""
    return dict(_last_auto_trigger_info)


scenarios_lock = threading.Lock()
scenarios = {
    "red_cube": [
        [90, 90, 90, 90, 90, 90],
        [45, 60, 90, 90, 90, 90],
        [45, 60, 90, 90, 90, 30],   # gắp
        [45, 60, 90, 90, 90, 30],
        [135, 60, 90, 90, 90, 30],  # thả
        [135, 60, 90, 90, 90, 90],  # mở gripper
    ],
    "white_cube": [
        [90, 90, 90, 90, 90, 90],
        [90, 70, 80, 90, 90, 90],
        [90, 70, 80, 90, 90, 30],
        [160, 70, 80, 90, 90, 30],
        [160, 70, 80, 90, 90, 90],
    ],
    "yellow_cube": [
        [90, 90, 90, 90, 90, 90],
        [90, 90, 70, 90, 90, 90],
        [90, 90, 70, 90, 90, 30],
        [20, 90, 70, 90, 90, 30],
        [20, 90, 70, 90, 90, 90],
    ],
}

# Two-phase teaching contract.  Leave new scripts empty rather than copying a
# complete legacy sequence: a copied sequence might open the gripper before
# the colour-specific placement phase.  The UI guides the teacher to create
# three pick/lift and three place/drop scripts.
for _zone_id in PICK_ZONE_IDS:
    scenarios[zone_pick_key(_zone_id)] = []
for _cube_color in CUBE_CLASSES:
    scenarios[color_place_key(_cube_color)] = []

# Kịch bản hiện đang mở trong UI (file riêng trong folder scenarios/).
# Khi user "Lưu step mới" sẽ tự động append vào steps và ghi lại file.
current_scenario_lock = threading.Lock()
current_scenario = {
    "file": None,           # tên file (ví dụ: "red_cube_pick.json")
    "name": None,           # tên hiển thị
    "target_color": None,   # red_cube / white_cube / yellow_cube
    "steps": [],            # list các step [[..]]
    "created_at": None,
    "updated_at": None,
}


def get_scenarios():
    with scenarios_lock:
        return {k: list(v) for k, v in scenarios.items()}


def set_scenario(color: str, steps):
    if not is_scenario_target(color):
        return False
    with scenarios_lock:
        scenarios[color] = [list(s) for s in steps]
    return True


def apply_scenarios_dict(new_scenarios: Dict[str, list], only_colors: Optional[set] = None) -> Dict[str, int]:
    """
    Ghi đè scenarios hiện tại bằng dict mới (thread-safe).
    Args:
        new_scenarios: dict {color: [[..steps..], ...]} đã được validate.
        only_colors: nếu khác None, chỉ apply các color trong tập này.
    Returns:
        dict {color: count_steps_loaded} báo các màu đã được áp dụng.
    """
    applied: Dict[str, int] = {}
    with scenarios_lock:
        for color, steps in new_scenarios.items():
            if color not in CUBE_CLASSES:
                continue
            if only_colors is not None and color not in only_colors:
                continue
            scenarios[color] = [list(s) for s in steps]
            applied[color] = len(steps)
    return applied


# ============================================================================
# HOME POSITION (vị trí home - có thể thay đổi runtime, lưu file, đồng bộ ESP32)
# ============================================================================
home_lock = threading.Lock()
home_position: Dict[str, Any] = {
    "channels": [0, 1, 2, 3, 4, 5],
    "angles": [95, 90, 180, 54, 82, 50],
    "delay_ms": 0,
    "esp32_synchronized": False,  # True nếu ESP32 đã được gửi SETHOME
}


# ============================================================================
# SERVO LIMITS (gioi han min/max cho slider + lenh SERVO: truc tiep)
# ============================================================================
SERVO_LIMITS_PATH = SERVO_LIMITS_FILE_DEFAULT
servo_limits_lock = threading.Lock()
servo_limits: Dict[int, Dict[str, int]] = default_servo_limits()

try:
    _ok, _msg, _loaded = load_servo_limits_from_disk(SERVO_LIMITS_PATH)
    if _ok:
        with servo_limits_lock:
            servo_limits.update(_loaded)
        print(f"[Servo] {_msg}")
    else:
        print(f"[Servo] Dung gioi han mac dinh ({_msg})")
except Exception as e:
    print(f"[Servo] Loi doc gioi han, dung mac dinh: {e}")


def get_servo_limits() -> Dict[int, Dict[str, int]]:
    """Tra ve ban sao gioi han hien tai cho tung servo (0..5)."""
    with servo_limits_lock:
        return {idx: dict(lim) for idx, lim in sorted(servo_limits.items())}


def clamp_servo_angle(servo_id: int, angle: int) -> int:
    """Chua goc servo vao gioi han da cau hinh. Luon tra ve goc hop le."""
    with servo_limits_lock:
        lim = servo_limits.get(int(servo_id))
    if not lim:
        return int(max(0, min(180, angle)))
    return int(max(lim["min"], min(lim["max"], angle)))


# ============================================================================
# ROBOT KINEMATICS (removed)
# ============================================================================
# The server intentionally runs without robot_kinematics.py.  The legacy
# XYZ/FK/IK endpoints are intercepted below with a clear 410 response instead
# of failing at import time or issuing an unsafe partial motion.
KINEMATICS_ENABLED = False


def block_removed_kinematics_endpoints():
    if request.path.startswith("/api/robot/") or request.path == "/api/workspace/teach-point":
        return jsonify({
            "success": False,
            "message": "Robot kinematics (FK/IK) has been removed; use taught servo scenarios."
        }), 410

# Dynamic pick is deliberately fail-closed.  Until the camera/belt/robot
# calibration has been measured and enabled, legacy taught scenarios remain
# available but no pixel-derived motion is sent to the robot.
WORKSPACE_CALIBRATION_PATH = "workspace_calibration.json"
workspace_lock = threading.Lock()
try:
    workspace_calibration = WorkspaceCalibration.load(WORKSPACE_CALIBRATION_PATH)
    print("[Workspace] calibration loaded; dynamic pick="
          f"{'enabled' if workspace_calibration.ready else 'disabled'}")
except Exception as e:
    print(f"[Workspace] calibration unavailable; dynamic pick disabled: {e}")
    workspace_calibration = WorkspaceCalibration({"enabled": False}, Path(WORKSPACE_CALIBRATION_PATH))


def _update_home_position(channels, angles, delay_ms, mark_synced: bool = True):
    with home_lock:
        home_position["channels"] = list(channels)
        home_position["angles"] = list(int(a) for a in angles)
        home_position["delay_ms"] = int(delay_ms)
        if mark_synced:
            home_position["esp32_synchronized"] = True


def _build_home_uart() -> str:
    """Encode home position hiện tại thành UART command `SETHOME:...`."""
    with home_lock:
        return build_sethome_command(home_position["angles"], home_position["delay_ms"])


def sync_home_to_esp32() -> bool:
    """Gửi SETHOME tới ESP32 để firmware cập nhật homeAngles."""
    cmd = _build_home_uart()
    ok = send_to_esp32(cmd)
    if ok:
        with home_lock:
            home_position["esp32_synchronized"] = True
        add_log("SYS", f"Đã đồng bộ home tới ESP32: {cmd}")
    return ok


def handle_home_message(line: str):
    """
    Callback nội bộ: nếu ESP32 gửi 'HOME:...' hoặc 'HOME_SET:...' thì đồng bộ cache phía Python.
    """
    parsed = parse_home_message(line)
    if parsed:
        _update_home_position(parsed["channels"], parsed["angles"],
                              parsed["delay_ms"], mark_synced=True)
        return True
    return False


# ============================================================================
# PCA CHANNEL MAP (ánh xạ servo logical id -> PWM channel thực tế trên PCA9685)
# ============================================================================
pca_map_lock = threading.Lock()
pca_map: list = [0, 1, 8, 3, 4, 5]  # default PCA9685 mapping for the arm


def _update_pca_map(channels, mark_synced: bool = True):
    with pca_map_lock:
        pca_map[:] = [int(c) for c in channels]
        if mark_synced:
            pca_map_esp32_synced = True


# Đồng bộ cờ esp32_synced cho pca_map
pca_map_esp32_synced = False


def _build_pca_map_uart() -> str:
    with pca_map_lock:
        return build_setmap_command(pca_map)


def sync_pca_map_to_esp32() -> bool:
    """Gửi SETMAP tới ESP32 để firmware cập nhật pcaChannel[]."""
    cmd = _build_pca_map_uart()
    ok = send_to_esp32(cmd)
    if ok:
        global pca_map_esp32_synced
        pca_map_esp32_synced = True
        add_log("SYS", f"Đã đồng bộ PCA map tới ESP32: {cmd}")
    return ok


def handle_pca_map_message(line: str):
    """Parse MAP:... hoặc MAP_SET:... từ ESP32 và cập nhật cache."""
    parsed = parse_map_message(line)
    if parsed:
        _update_pca_map(parsed, mark_synced=True)
        return True
    return False


# ============================================================================
# FLASK APP
# ============================================================================
app = Flask(__name__, template_folder="templates")
app.before_request(block_removed_kinematics_endpoints)


# ---------------------------------------------------------------------------
# No-cache cho HTML response (tránh browser hiển thị style cũ khi vừa sửa code)
# ---------------------------------------------------------------------------
@app.after_request
def _no_cache_html(response):
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


# ---------- Trang chính ----------
@app.route("/")
@app.route("/robot")
def index():
    return render_template("robot_control.html")


# ---------- Serial (UART) ----------
@app.route("/api/serial/ports", methods=["GET"])
def api_serial_ports():
    return jsonify({"success": True, "ports": list_serial_ports()})


@app.route("/api/serial/status", methods=["GET"])
def api_serial_status():
    global serial_conn
    is_open = serial_conn is not None and serial_conn.is_open
    return jsonify({
        "connected": is_open,
        "port": serial_conn.port if is_open else None,
        "baudrate": serial_conn.baudrate if is_open else None,
    })


@app.route("/api/serial/connect", methods=["POST"])
def api_serial_connect():
    global serial_conn
    data = request.get_json(silent=True) or {}
    port = data.get("port") or request.args.get("port")
    baudrate = int(data.get("baudrate") or request.args.get("baudrate") or DEFAULT_BAUDRATE)
    if not port:
        return jsonify({"success": False, "message": "Thiếu port"}), 400

    # Ngắt kết nối cũ nếu có
    if serial_conn is not None:
        serial_conn.disconnect()
        serial_conn = None

    serial_conn = SerialConnection(port=port, baudrate=baudrate)
    serial_conn.add_rx_callback(on_esp32_message)
    ok = serial_conn.connect()
    if ok:
        return jsonify({"success": True, "port": port, "baudrate": baudrate,
                        "message": "Connected"})
    return jsonify({"success": False, "port": port, "baudrate": baudrate,
                    "message": describe_serial_error(serial_conn.last_error, port),
                    "error": serial_conn.last_error})


@app.route("/api/serial/disconnect", methods=["POST"])
def api_serial_disconnect():
    global serial_conn
    if serial_conn:
        serial_conn.disconnect()
        serial_conn = None
    return jsonify({"success": True})


@app.route("/api/serial/send", methods=["POST"])
def api_serial_send():
    data = request.get_json(silent=True) or {}
    cmd = data.get("command") or request.args.get("command")
    if not cmd:
        return jsonify({"success": False, "message": "Thiếu command"}), 400
    ok = send_to_esp32(cmd)
    return jsonify({"success": ok})


@app.route("/api/serial/logs", methods=["GET"])
def api_serial_logs():
    return jsonify({"logs": list(uart_logs)})


# ---------- Servo control ----------
@app.route("/api/servos/move", methods=["POST"])
def api_servo_move():
    data = request.get_json(silent=True) or {}
    servo_id = data.get("servo", request.args.get("servo"))
    angle = data.get("angle", request.args.get("angle"))
    if servo_id is None or angle is None:
        return jsonify({"success": False, "message": "Thiếu servo/angle"}), 400
    sid = int(servo_id)
    requested = int(angle)
    # Gioi han da cau hinh tren UI la chot chan cuoi cho lenh servo thu cong.
    clamped = clamp_servo_angle(sid, requested)
    ok = send_to_esp32(f"SERVO:{sid}:{clamped}")
    return jsonify({
        "success": ok,
        "angle": clamped,
        "requested": requested,
        "clamped": clamped != requested,
        "limits": get_servo_limits().get(sid),
    })


@app.route("/api/servos/home", methods=["POST"])
def api_servo_home():
    return jsonify({"success": send_to_esp32("HOME")})


# ---------- Servo limits (min/max cấu hình được) ----------
@app.route("/api/servos/limits", methods=["GET"])
def api_get_servo_limits():
    """Trả về giới hạn min/max hiện tại của từng servo."""
    return jsonify({
        "success": True,
        "limits": {str(idx): dict(lim) for idx, lim in get_servo_limits().items()},
        "defaults": {str(idx): dict(lim) for idx, lim in default_servo_limits().items()},
        "path": SERVO_LIMITS_PATH,
    })


@app.route("/api/servos/limits", methods=["POST"])
def api_set_servo_limits():
    """
    Cập nhật giới hạn min/max cho servo.

    Body JSON (partial được, servo không nêu thì giữ nguyên):
      {"limits": {"5": {"min": 60, "max": 120}}}
      hoặc {"limits": {"5": [60, 120]}}

    Giới hạn mới được áp dụng ngay cho slider và cho lệnh SERVO: gửi thẳng.
    """
    data = request.get_json(silent=True) or {}
    ok, err, new_limits = prepare_servo_limits_payload(data)
    if not ok:
        return jsonify({"success": False, "message": err}), 400

    with servo_limits_lock:
        for idx, lim in new_limits.items():
            servo_limits[int(idx)] = {"min": int(lim["min"]), "max": int(lim["max"])}

    saved, save_msg = save_servo_limits_to_disk(get_servo_limits(), SERVO_LIMITS_PATH)
    if not saved:
        add_log("SYS", f"Canh bao: doi gioi han servo nhung khong luu duoc file: {save_msg}")

    updated = [{"servo": int(idx), "min": lim["min"], "max": lim["max"]}
               for idx, lim in new_limits.items()]

    return jsonify({
        "success": True,
        "limits": {str(idx): dict(lim) for idx, lim in get_servo_limits().items()},
        "updated": updated,
        "saved": saved,
        "message": save_msg,
    })


@app.route("/api/servos/limits/reset", methods=["POST"])
def api_reset_servo_limits():
    """Khôi phục giới hạn mặc định (ghi đè file)."""
    with servo_limits_lock:
        servo_limits.clear()
        servo_limits.update(default_servo_limits())
    saved, save_msg = save_servo_limits_to_disk(get_servo_limits(), SERVO_LIMITS_PATH)
    return jsonify({
        "success": True,
        "limits": {str(idx): dict(lim) for idx, lim in get_servo_limits().items()},
        "saved": saved,
        "message": save_msg,
    })



@app.route("/api/servos/positions", methods=["GET"])
def api_get_servo_positions():
    """
    Đọc vị trí thực của 6 servo từ ESP32 (qua lệnh GETPOS).
    Trả về {"success": True, "angles": [a0..a5]} (uint16, đã làm tròn).

    Dùng để UI sync slider với vị trí thật của robot trước khi lưu step,
    tránh lệch do moveSmooth chưa hoàn thành.
    """
    with serial_lock:
        if serial_conn is None or not serial_conn.is_open:
            return jsonify({"success": False, "message": "UART chưa kết nối"}), 400
        angles = request_positions_from_esp32(serial_conn, timeout=1.0)
    if angles is None:
        return jsonify({"success": False, "message": "Timeout hoặc lỗi khi đọc POS từ ESP32"}), 504
    return jsonify({"success": True, "angles": angles})


# ---------- Home position (set / get / load file) ----------
@app.route("/api/home", methods=["GET"])
def api_get_home():
    """Trả về home position hiện tại (cache phía Python)."""
    with home_lock:
        return jsonify({"success": True, **home_position})


@app.route("/api/home", methods=["POST"])
def api_set_home():
    """
    Set home position mới. Body JSON:
      {
        "channels": [0, 1, 2, 3, 4],
        "angles":   [90, 0, 70, 68, 130],
        "delay_ms": 100
      }
    Hành vi:
      - Validate (đúng 5 channels, mỗi góc 0..180, delay 0..10000)
      - Cập nhật cache
      - Gửi SETHOME:... tới ESP32 (nếu đã kết nối UART)
      - Nếu query 'move=1' -> ngay sau khi set, gửi 'HOME' để robot về vị trí mới
      - Nếu query 'autosave=1' -> ghi ra file home.json
    """
    # multipart upload?
    raw_text = None
    try:
        if "file" in request.files:
            raw_text = request.files["file"].read().decode("utf-8", errors="replace")
        elif request.form.get("json"):
            raw_text = request.form.get("json")
        elif request.is_json:
            raw_text = request.get_data(as_text=True)
        else:
            raw_text = request.get_data(as_text=True)
    except Exception as e:
        return jsonify({"success": False, "message": f"Không đọc được body: {e}"}), 400
    if not raw_text or not raw_text.strip():
        return jsonify({"success": False, "message": "Body rỗng"}), 400

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return jsonify({"success": False, "message": f"JSON không hợp lệ: {e}"}), 400

    ok, err, new_home = prepare_home_payload(data)
    if not ok:
        return jsonify({"success": False, "message": err}), 400

    _update_home_position(new_home["channels"], new_home["angles"],
                          new_home["delay_ms"], mark_synced=False)

    # Đồng bộ xuống ESP32
    uart_sent = send_to_esp32(_build_home_uart())

    # Tuỳ chọn: di chuyển về home ngay
    moved = False
    if request.args.get("move", "0") in ("1", "true", "yes"):
        moved = bool(send_to_esp32("HOME"))

    # Tuỳ chọn: ghi ra file
    saved_msg = None
    if request.args.get("autosave", "0") in ("1", "true", "yes"):
        ok_save, msg_save = save_home_to_disk(new_home, HOME_FILE_DEFAULT)
        saved_msg = {"ok": ok_save, "message": msg_save}

    return jsonify({
        "success": True,
        "home": new_home,
        "uart_sent": uart_sent,
        "moved": moved,
        "autosave": saved_msg,
    })


@app.route("/api/home/move", methods=["POST"])
def api_home_move():
    """Gửi lệnh HOME tới ESP32 để di chuyển robot về homeAngles đã set.
    Trước khi HOME, luôn đồng bộ SETHOME để chắc chắn ESP32 dùng đúng home
    hiện tại của server (phòng trường hợp firmware chưa flash bản mới)."""
    sync_home_to_esp32()
    time.sleep(0.05)
    ok = send_to_esp32("HOME")
    return jsonify({"success": ok})


@app.route("/api/home/sync", methods=["POST"])
def api_home_sync():
    """Gửi lại homeAngles hiện tại xuống ESP32 (phòng khi ESP32 vừa restart)."""
    ok = sync_home_to_esp32()
    return jsonify({"success": ok})


@app.route("/api/home/load-file", methods=["POST"])
def api_home_load_file():
    """Đọc home.json và gửi SETHOME xuống ESP32."""
    path = request.args.get("path") or HOME_FILE_DEFAULT
    ok, msg, home = load_home_from_disk(path)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    _update_home_position(home["channels"], home["angles"],
                          home["delay_ms"], mark_synced=False)
    uart_sent = send_to_esp32(_build_home_uart())
    return jsonify({
        "success": True,
        "path": path,
        "home": home,
        "uart_sent": uart_sent,
    })


@app.route("/api/home/save-file", methods=["POST"])
def api_home_save_file():
    """Ghi home position hiện tại ra file JSON."""
    with home_lock:
        snapshot = {k: home_position[k] for k in ("channels", "angles", "delay_ms")}
    ok, message = save_home_to_disk(snapshot, HOME_FILE_DEFAULT)
    return jsonify({"success": ok, "message": message})


@app.route("/api/home/template", methods=["GET"])
def api_home_template():
    """Trả về template JSON mẫu cho home."""
    template = {
        "version": SCENARIO_JSON_VERSION,
        "exported_at": "",
        "channels": [0, 1, 2, 3, 4, 5],
        "angles": [90, 90, 90, 90, 90, 90],
        "delay_ms": 0,
    }
    return Response(
        json.dumps(template, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": 'attachment; filename="home_template.json"'},
    )


# ---------- PCA Channel Map (ánh xạ servo -> PWM channel trên PCA9685) ----------
@app.route("/api/pca-map", methods=["GET"])
def api_get_pca_map():
    """Trả về mapping servo logical id -> PCA9685 PWM channel hiện tại."""
    with pca_map_lock:
        return jsonify({
            "success": True,
            "channels": list(pca_map),
            "esp32_synchronized": pca_map_esp32_synced,
            "pca_channels_total": PCA_CHANNELS_TOTAL,
            "servo_count": 6,
        })


@app.route("/api/pca-map", methods=["POST"])
def api_set_pca_map():
    """
    Cập nhật mapping servo -> PCA channel.

    Body JSON:
      {"channels": [0, 1, 2, 3, 4, 6]}  -- Servo 5 (Gripper) -> PWM 6

    Query params:
      ?sync=1    -> gửi SETMAP xuống ESP32 (mặc định bật)
      ?autosave=1 -> ghi pca_map.json (mặc định bật)
    """
    data = request.get_json(silent=True)
    if not data or "channels" not in data:
        return jsonify({"success": False,
                        "message": "Body phải có key 'channels' (list[int])"}), 400
    chs = data["channels"]
    if not isinstance(chs, list) or len(chs) == 0:
        return jsonify({"success": False, "message": "'channels' phải là list không rỗng"}), 400
    if len(chs) > PCA_CHANNELS_TOTAL:
        return jsonify({"success": False,
                        "message": f"Quá nhiều channel (tối đa {PCA_CHANNELS_TOTAL})"}), 400
    cleaned = []
    for i, v in enumerate(chs):
        try:
            iv = int(v)
        except (TypeError, ValueError):
            return jsonify({"success": False, "message": f"channels[{i}]={v!r} không phải số"}), 400
        if iv < 0 or iv >= PCA_CHANNELS_TOTAL:
            return jsonify({"success": False,
                            "message": f"channels[{i}]={iv} ngoài khoảng [0..{PCA_CHANNELS_TOTAL-1}]"}), 400
        cleaned.append(iv)

    _update_pca_map(cleaned, mark_synced=False)
    global pca_map_esp32_synced
    pca_map_esp32_synced = False

    sync = request.args.get("sync", "1") not in ("0", "false", "no")
    uart_sent = False
    if sync:
        uart_sent = sync_pca_map_to_esp32()

    saved_msg = None
    if request.args.get("autosave", "1") not in ("0", "false", "no"):
        ok_save, msg_save = save_pca_map_to_disk(cleaned, PCA_MAP_FILE_DEFAULT)
        saved_msg = {"ok": ok_save, "message": msg_save}

    return jsonify({
        "success": True,
        "channels": cleaned,
        "uart_sent": uart_sent,
        "autosave": saved_msg,
    })


@app.route("/api/pca-map/sync", methods=["POST"])
def api_pca_map_sync():
    """Gửi lại pca_map hiện tại xuống ESP32 (phòng khi ESP32 vừa restart)."""
    ok = sync_pca_map_to_esp32()
    return jsonify({"success": ok})


@app.route("/api/pca-map/load-file", methods=["POST"])
def api_pca_map_load_file():
    """Đọc pca_map.json và gửi SETMAP xuống ESP32."""
    path = request.args.get("path") or PCA_MAP_FILE_DEFAULT
    ok, msg, chs = load_pca_map_from_disk(path)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    _update_pca_map(chs, mark_synced=False)
    global pca_map_esp32_synced
    pca_map_esp32_synced = False
    uart_sent = sync_pca_map_to_esp32()
    return jsonify({
        "success": True,
        "path": path,
        "channels": chs,
        "uart_sent": uart_sent,
    })


@app.route("/api/pca-map/save-file", methods=["POST"])
def api_pca_map_save_file():
    """Ghi pca_map hiện tại ra file JSON."""
    with pca_map_lock:
        snap = list(pca_map)
    ok, message = save_pca_map_to_disk(snap, PCA_MAP_FILE_DEFAULT)
    return jsonify({"success": ok, "message": message})


@app.route("/api/pca-map/default", methods=["POST"])
def api_pca_map_default():
    """Reset về mapping mặc định [0,1,2,3,4,6] (Gripper -> PWM 6)."""
    _update_pca_map([0, 1, 2, 3, 4, 6], mark_synced=False)
    global pca_map_esp32_synced
    pca_map_esp32_synced = False
    uart_sent = sync_pca_map_to_esp32()
    return jsonify({"success": True, "channels": [0, 1, 2, 3, 4, 6], "uart_sent": uart_sent})


@app.route("/api/conveyor", methods=["POST"])
def api_conveyor():
    """
    Legacy conveyor API (backward-compat): chi gui CONVEYOR:ON / CONVEYOR:OFF.
    Moi (BELT): con kien them ket ho hon? - xem /api/belt/* phia duoi.
    """
    data = request.get_json(silent=True) or {}
    state = (data.get("state") or request.args.get("state") or "").upper()
    if state not in ("ON", "OFF"):
        return jsonify({"success": False, "message": "state phai la ON hoac OFF"}), 400
    return jsonify({"success": send_to_esp32(f"CONVEYOR:{state}")})


# ============================================================================
# BELT CONTROL (BTS7960 + JGB37-545 encoder)
# ============================================================================
# ESP32 ho tro cac lenh:
#   BELT:START         - bat belt (PWM len duty hien tai / PID target)
#   BELT:STOP          - dung belt (PWM ve 0, ramp down)
#   BELT:DIR:FWD|REV   - dat chieu (FWD mac dinh)
#   BELT:SPEED:<0-100> - set toc do theo % (PID se dieu chinh duty)
#   BELT:DUTY:<0-255>  - open-loop duty (bo qua PID, dung de test)
#   BELT:PID:Kp,Ki,Kd  - cap nhat he so PID (vi du "BELT:PID:1.5,0.2,0.0")
#   BELT:STATUS        - tra BELT_STATUS:rpm=...,duty=...,state=...
#
# Cache Python: luu status moi nhat ESP32 tra ve, dung cho UI poll nhanh
# (UI khong can ping ESP32 10 Hz - chi can goi /api/belt/status).
# ============================================================================

belt_status_lock = threading.Lock()
belt_status: Dict[str, Any] = {
    "rpm": 0.0,
    "duty": 0,
    "target_duty": 0,
    "state": "STOPPED",      # STOPPED / FWD / REV
    "target_rpm": 60.0,
    "pid_kp": 1.5,
    "pid_ki": 0.2,
    "pid_kd": 0.0,
    "stalled": False,
    "last_update": 0.0,      # time.time() cuoi cung nhan status tu ESP32
}


def _update_belt_status_from_message(line: str) -> bool:
    """
    Parse 'BELT_STATUS:rpm=...,duty=...,state=...' tu ESP32 -> cap nhat cache.
    Returns: True neu parse thanh cong.
    """
    if not isinstance(line, str) or not line.startswith("BELT_STATUS:"):
        return False
    body = line[len("BELT_STATUS:"):]
    parsed: Dict[str, Any] = {}
    for kv in body.split(","):
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        k = k.strip()
        v = v.strip()
        try:
            if k in ("duty", "target_duty"):
                parsed[k] = int(v)
            elif k == "stalled":
                parsed[k] = (v == "1" or v.lower() == "true")
            else:
                parsed[k] = float(v)
        except (ValueError, TypeError):
            continue
    if not parsed:
        return False
    parsed["last_update"] = time.time()
    with belt_status_lock:
        belt_status.update(parsed)
    return True


# Hook vao on_esp32_message de tu dong catch moi BELT_STATUS ESP32 gui ve
_original_on_esp32_message = on_esp32_message
def on_esp32_message(line: str):  # type: ignore[no-redef]
    """Wrapper: parse BELT_STATUS truoc khi xu ly message goc."""
    _update_belt_status_from_message(line)
    _original_on_esp32_message(line)


def _request_belt_status(timeout: float = 0.5) -> bool:
    """
    Gui 'BELT:STATUS' xuong ESP32 va cho response.
    Returns True neu nhan duoc BELT_STATUS (se duoc update vao cache boi hook).
    """
    if serial_conn is None or not serial_conn.is_open:
        return False
    # Drain queue truoc de loai bo cac line cu khong lien quan
    try:
        serial_conn.drain()
    except Exception:
        pass
    if not send_to_esp32("BELT:STATUS"):
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = serial_conn.read_line(timeout=min(0.1, deadline - time.time()))
        if not line:
            continue
        if line.startswith("BELT_STATUS:"):
            return True
    return False


@app.route("/api/belt/status", methods=["GET"])
def api_belt_status():
    """
    Tra ve trang thai belt moi nhat.
    Query: ?refresh=1  -> ping ESP32 de lay status moi (mac dinh dung cache).
    """
    refresh = request.args.get("refresh", "0") in ("1", "true", "yes")
    if refresh:
        ok = _request_belt_status(timeout=0.4)
        if not ok:
            return jsonify({
                "success": False,
                "message": "UART chua ket noi hoac ESP32 khong phan hoi",
                "cached": dict(belt_status),
            }), 504
    with belt_status_lock:
        return jsonify({"success": True, "belt": dict(belt_status)})


@app.route("/api/belt/start", methods=["POST"])
def api_belt_start():
    """Bat belt (gui BELT:START)."""
    ok = send_to_esp32("BELT:START")
    return jsonify({"success": ok})


@app.route("/api/belt/stop", methods=["POST"])
def api_belt_stop():
    """Dung belt (gui BELT:STOP)."""
    ok = send_to_esp32("BELT:STOP")
    return jsonify({"success": ok})


@app.route("/api/belt/release-object", methods=["POST"])
def api_belt_release_object():
    """Explicitly skip a sensor-held object after the instructor checks it."""
    ok = send_to_esp32("RELEASE_OBJECT")
    if ok:
        reset_scenario_state()
        reset_fms_state()
    return jsonify({
        "success": ok,
        "message": "Đã bỏ qua vật đang chờ và cho băng tải chạy lại" if ok else "UART chưa kết nối",
    })


@app.route("/api/belt/direction", methods=["POST"])
def api_belt_direction():
    """
    Dat chieu belt.
    Body: {"direction": "FWD"|"REV"}
    """
    body = request.get_json(silent=True) or {}
    d = (body.get("direction") or request.args.get("direction") or "").upper()
    if d not in ("FWD", "REV"):
        return jsonify({"success": False, "message": "direction phai la FWD hoac REV"}), 400
    ok = send_to_esp32(f"BELT:DIR:{d}")
    return jsonify({"success": ok, "direction": d})


@app.route("/api/belt/speed", methods=["POST"])
def api_belt_speed():
    """
    Set toc do belt (0..100%) - PID se giu RPM on dinh.
    Body: {"speed": 0..100}
    """
    body = request.get_json(silent=True) or {}
    try:
        pct = int(body.get("speed", request.args.get("speed", 60)))
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "speed phai la so nguyen 0..100"}), 400
    if pct < 0 or pct > 100:
        return jsonify({"success": False, "message": "speed phai trong khoang 0..100"}), 400
    ok = send_to_esp32(f"BELT:SPEED:{pct}")
    if ok:
        with belt_status_lock:
            belt_status["target_rpm"] = pct * (60.0 / 100.0)
    return jsonify({"success": ok, "speed": pct})


@app.route("/api/belt/duty", methods=["POST"])
def api_belt_duty():
    """
    Set open-loop PWM duty (0..255), BO QUA PID (dung de test thu).
    Body: {"duty": 0..255}
    """
    body = request.get_json(silent=True) or {}
    try:
        duty = int(body.get("duty", request.args.get("duty", 0)))
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "duty phai la so nguyen 0..255"}), 400
    if duty < 0 or duty > 255:
        return jsonify({"success": False, "message": "duty phai trong khoang 0..255"}), 400
    ok = send_to_esp32(f"BELT:DUTY:{duty}")
    return jsonify({"success": ok, "duty": duty})


@app.route("/api/belt/pid", methods=["POST"])
def api_belt_pid():
    """
    Cap nhat he so PID (Kp, Ki, Kd) cho belt.
    Body: {"Kp": float, "Ki": float, "Kd": float}
    """
    body = request.get_json(silent=True) or {}
    try:
        kp = float(body.get("Kp", request.args.get("Kp", 1.5)))
        ki = float(body.get("Ki", request.args.get("Ki", 0.2)))
        kd = float(body.get("Kd", request.args.get("Kd", 0.0)))
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"Kp/Ki/Kd phai la so: {e}"}), 400
    cmd = f"BELT:PID:{kp},{ki},{kd}"
    ok = send_to_esp32(cmd)
    if ok:
        with belt_status_lock:
            belt_status["pid_kp"] = kp
            belt_status["pid_ki"] = ki
            belt_status["pid_kd"] = kd
    return jsonify({"success": ok, "Kp": kp, "Ki": ki, "Kd": kd})


@app.route("/api/belt", methods=["POST"])
def api_belt():
    """
    Unified belt API.
    Body: {"action": "start"|"stop", "direction"?: "FWD"|"REV",
           "speed"?: 0..100, "duty"?: 0..255, "Kp"?: float, "Ki"?: float, "Kd"?: float}
    - Chi cac truong hop le moi gui lenh.
    """
    body = request.get_json(silent=True) or {}
    action = (body.get("action") or request.args.get("action") or "").lower()
    sent_cmds = []
    errors = []
    if action == "start":
        if send_to_esp32("BELT:START"):
            sent_cmds.append("BELT:START")
        else:
            errors.append("BELT:START")
    elif action == "stop":
        if send_to_esp32("BELT:STOP"):
            sent_cmds.append("BELT:STOP")
        else:
            errors.append("BELT:STOP")
    else:
        return jsonify({
            "success": False,
            "message": "action phai la 'start' hoac 'stop'"
        }), 400
    if "direction" in body:
        d = str(body["direction"]).upper()
        if d in ("FWD", "REV"):
            if send_to_esp32(f"BELT:DIR:{d}"):
                sent_cmds.append(f"BELT:DIR:{d}")
        else:
            errors.append(f"direction khong hop le: {d}")
    if "speed" in body:
        try:
            pct = int(body["speed"])
            if 0 <= pct <= 100:
                if send_to_esp32(f"BELT:SPEED:{pct}"):
                    sent_cmds.append(f"BELT:SPEED:{pct}")
                else:
                    errors.append(f"BELT:SPEED:{pct}")
            else:
                errors.append(f"speed ngoai khoang: {pct}")
        except (TypeError, ValueError):
            errors.append("speed khong phai so")
    if "duty" in body:
        try:
            d = int(body["duty"])
            if 0 <= d <= 255:
                if send_to_esp32(f"BELT:DUTY:{d}"):
                    sent_cmds.append(f"BELT:DUTY:{d}")
                else:
                    errors.append(f"BELT:DUTY:{d}")
            else:
                errors.append(f"duty ngoai khoang: {d}")
        except (TypeError, ValueError):
            errors.append("duty khong phai so")
    if any(k in body for k in ("Kp", "Ki", "Kd")):
        try:
            kp = float(body.get("Kp", belt_status.get("pid_kp", 1.5)))
            ki = float(body.get("Ki", belt_status.get("pid_ki", 0.2)))
            kd = float(body.get("Kd", belt_status.get("pid_kd", 0.0)))
            cmd = f"BELT:PID:{kp},{ki},{kd}"
            if send_to_esp32(cmd):
                sent_cmds.append(cmd)
        except (TypeError, ValueError) as e:
            errors.append(f"PID params khong hop le: {e}")
    return jsonify({
        "success": len(errors) == 0,
        "sent_commands": sent_cmds,
        "errors": errors,
    })


# ---------- Speed ----------
@app.route("/api/speed", methods=["POST"])
def api_speed():
    data = request.get_json(silent=True) or {}
    steps = data.get("steps", request.args.get("steps", 30))
    delay = data.get("delay", request.args.get("delay", 15))
    ok = send_to_esp32(f"SETSPEED:{int(steps)}:{int(delay)}")
    return jsonify({"success": ok})


@app.route("/api/pause", methods=["POST"])
def api_pause():
    data = request.get_json(silent=True) or {}
    pause = data.get("pause", request.args.get("pause", 500))
    return jsonify({"success": send_to_esp32(f"SETPAUSE:{int(pause)}")})


@app.route("/api/continuous", methods=["POST"])
def api_continuous():
    data = request.get_json(silent=True) or {}
    enabled = data.get("enabled", request.args.get("enabled", False))
    state = "on" if enabled in (True, "true", "1", "on") else "off"
    return jsonify({"success": send_to_esp32(f"SETCONTINUOUS:{state}")})


# ---------- Auto / Manual mode ----------
@app.route("/api/mode", methods=["GET"])
def api_get_mode():
    """Trả về mode hiện tại + thông tin trigger AUTO gần nhất + scenario state."""
    return jsonify({
        "success": True,
        "mode": get_mode(),
        "auto_trigger": get_auto_trigger_info(),
        "scenario_state": get_scenario_state(),
    })


@app.route("/api/mode", methods=["POST"])
def api_set_mode():
    """Đổi mode. Body: {"mode": "AUTO"|"MANUAL"} hoặc form `mode=...`."""
    body = request.get_json(silent=True) or {}
    mode_str = body.get("mode") or request.form.get("mode") or request.args.get("mode") or ""
    ok, msg = set_mode(mode_str)
    return jsonify({
        "success": ok,
        "mode": get_mode(),
        "message": msg,
    })


@app.route("/api/scenario-state", methods=["GET"])
def api_get_scenario_state():
    """Trả về state machine hiện tại (IDLE/RUNNING) + thời gian."""
    return jsonify({
        "success": True,
        "scenario_state": get_scenario_state(),
    })


@app.route("/api/scenario-state/reset", methods=["POST"])
def api_reset_scenario_state():
    """Force reset state machine về IDLE (khi bị kẹt ở RUNNING do lỗi)."""
    reset_scenario_state()
    return jsonify({
        "success": True,
        "message": "Đã reset scenario state về IDLE",
        "scenario_state": get_scenario_state(),
    })


# ============================================================================
# FUZZY + ARM INTERPOLATION API
# ============================================================================
@app.route("/api/fms", methods=["GET"])
def api_get_fms():
    """Trả về Fuzzy State Machine 9 trạng thái hiện tại."""
    return jsonify({"success": True, "fms": get_fms_state()})


@app.route("/api/fms/reset", methods=["POST"])
def api_reset_fms():
    """Force reset FMS về IDLE + clear verify buffer."""
    reset_fms_state()
    return jsonify({"success": True, "fms": get_fms_state()})


@app.route("/api/fuzzy/state", methods=["GET"])
def api_get_fuzzy_state():
    """Trả về cache last_fuzzy + FMS state + verify buffer size."""
    with last_fuzzy_lock:
        snap = dict(last_fuzzy)
    with _fuzzy_log_lock:
        buf_size = len(_verify_buffer)
    return jsonify({
        "success": True,
        "last": snap,
        "fms": get_fms_state(),
        "verify_buffer_size": buf_size,
        "arm_interp_enabled": ARM_INTERPOLATION_ENABLED,
        "ml": robot_ml.status(),
        "ml_last": dict(last_ml),
        "ml_experiment_id": ML_EXPERIMENT_ID,
        "decision_mode": DECISION_MODE,
        "decision_mode_label": DECISION_MODE_LABELS[DECISION_MODE],
    })


@app.route("/api/ml/status", methods=["GET"])
def api_ml_status():
    return jsonify({"success": True, "ml": robot_ml.status(), "last": dict(last_ml),
                    "experiment_id": ML_EXPERIMENT_ID, "decision_mode": DECISION_MODE,
                    "decision_mode_label": DECISION_MODE_LABELS[DECISION_MODE]})


@app.route("/api/decision-mode", methods=["GET", "POST"])
def api_decision_mode():
    global DECISION_MODE
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        requested = str(body.get("mode", "")).strip().lower()
        if requested not in DECISION_MODE_LABELS:
            return jsonify({"success": False, "message": "mode phải là fuzzy, ml hoặc both."}), 400
        DECISION_MODE = requested
        add_log("DECISION", f"Decision mode changed to {DECISION_MODE}")
    return jsonify({"success": True, "mode": DECISION_MODE,
                    "label": DECISION_MODE_LABELS[DECISION_MODE]})


@app.route("/api/ml/experiment", methods=["POST"])
def api_ml_experiment():
    global ML_EXPERIMENT_ID
    body = request.get_json(silent=True) or {}
    value = str(body.get("experiment_id", "")).strip()
    if not value or len(value) > 80:
        return jsonify({"success": False, "message": "experiment_id cần 1–80 ký tự."}), 400
    ML_EXPERIMENT_ID = value
    return jsonify({"success": True, "experiment_id": ML_EXPERIMENT_ID})


@app.route("/api/ml/label", methods=["POST"])
def api_ml_label():
    """
    Gán nhãn zone cho trial đang chờ.

    Body:
      - zone_id: bắt buộc (zone1..zone9)
      - pick_success: optional (True/False, default True)
      - error_type: optional (default "none")
      - trial_id: optional (để verify)
    """
    body = request.get_json(silent=True) or {}
    if "zone_id" not in body:
        return jsonify({"success": False, "message": "Thiếu zone_id."}), 400
    try:
        zone_id = str(body["zone_id"]).strip()
        if zone_id not in ZONE_CLASSES:
            return jsonify({"success": False,
                            "message": f"zone_id phải là một trong {ZONE_CLASSES}."}), 400
        pick_success = bool(body.get("pick_success", True))
        row = robot_ml.label_pending(zone_id, pick_success,
                                     str(body.get("error_type", "none")),
                                     str(body.get("trial_id", "")))
        return jsonify({"success": True, "row": row, "message": "Đã ghi nhãn vào datasets/robot_pick_log.csv"})
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400


@app.route("/api/ml/reload", methods=["POST"])
def api_ml_reload():
    loaded = robot_ml.reload_model()
    return jsonify({"success": True, "loaded": loaded, "ml": robot_ml.status()})


@app.route("/api/ml/dataset", methods=["GET"])
def api_ml_dataset():
    path = Path("datasets") / "robot_pick_log.csv"
    if not path.exists():
        return jsonify({"success": False, "message": "Chưa có dataset."}), 404
    return Response(path.read_bytes(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=robot_pick_log.csv"})


@app.route("/api/ml/execution-log", methods=["GET"])
def api_ml_execution_log():
    path = Path("datasets") / "robot_pick_execution_log.csv"
    if not path.exists():
        return jsonify({"success": False, "message": "Chưa có trial mới để tạo execution log."}), 404
    return Response(path.read_bytes(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=robot_pick_execution_log.csv"})


@app.route("/api/ml/comparison", methods=["GET"])
def api_ml_comparison():
    path = Path("datasets") / "robot_decision_comparison.csv"
    if not path.exists():
        return jsonify({"success": False, "message": "Chưa có trial đã gán nhãn để so sánh."}), 404
    return Response(path.read_bytes(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=robot_decision_comparison.csv"})


@app.route("/api/fuzzy/log", methods=["GET"])
def api_fuzzy_log():
    """Trả về log gần nhất (Lab 03). Hỗ trợ ?download=1 để tải CSV."""
    download = request.args.get("download", "0") in ("1", "true", "yes")
    with _fuzzy_log_lock:
        rows = list(_fuzzy_log)
    if download:
        if os.path.exists(FUZZY_LOG_CSV_PATH):
            with open(FUZZY_LOG_CSV_PATH, "rb") as f:
                body = f.read()
            return Response(
                body,
                mimetype="text/csv",
                headers={
                    "Content-Disposition":
                        f'attachment; filename="fuzzy_log_{time.strftime("%Y%m%d_%H%M%S")}.csv"'
                },
            )
        import io
        buf = io.StringIO()
        if rows:
            w = _csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": 'attachment; filename="fuzzy_log.csv"'},
        )
    return jsonify({"success": True, "rows": rows, "count": len(rows)})


@app.route("/api/fuzzy/config", methods=["GET", "POST"])
def api_fuzzy_config():
    """GET: trả config hiện tại. POST: cập nhật ngưỡng + experiment mode."""
    global FUZZY_ENABLED_DEFAULT, R_THRESHOLD_PICK, R_THRESHOLD_VERIFY, FUZZY_EXPERIMENT_MODE, MIN_DETECTION_CONF
    if request.method == "GET":
        return jsonify({
            "success": True,
            "enabled": FUZZY_ENABLED_DEFAULT,
            "experiment_mode": FUZZY_EXPERIMENT_MODE,
            "min_detection_conf": MIN_DETECTION_CONF,
            "R_threshold_pick": R_THRESHOLD_PICK,
            "R_threshold_verify": R_THRESHOLD_VERIFY,
        })
    body = request.get_json(silent=True) or {}
    if "enabled" in body:
        FUZZY_ENABLED_DEFAULT = bool(body["enabled"])
    if "experiment_mode" in body:
        FUZZY_EXPERIMENT_MODE = bool(body["experiment_mode"])
        MIN_DETECTION_CONF = 0.10
    if "R_threshold_pick" in body:
        R_THRESHOLD_PICK = float(body["R_threshold_pick"])
    if "R_threshold_verify" in body:
        R_THRESHOLD_VERIFY = float(body["R_threshold_verify"])
    return jsonify({
        "success": True,
        "enabled": FUZZY_ENABLED_DEFAULT,
        "experiment_mode": FUZZY_EXPERIMENT_MODE,
        "min_detection_conf": MIN_DETECTION_CONF,
        "R_threshold_pick": R_THRESHOLD_PICK,
        "R_threshold_verify": R_THRESHOLD_VERIFY,
    })


@app.route("/api/fuzzy/surface", methods=["GET"])
def api_fuzzy_surface():
    """Tính R trên lưới 101x101 (conf, |e|) -> JSON 2D array cho heatmap."""
    grid = 101
    surface = []
    for j in range(grid):
        e = j / (grid - 1)
        row = []
        for i in range(grid):
            conf = i / (grid - 1)
            r, _ = fuzzy_pick_score(conf, e)
            row.append(round(r, 1))
        surface.append(row)
    return jsonify({
        "success": True,
        "grid": grid,
        "conf_axis": [round(i / (grid - 1), 2) for i in range(grid)],
        "e_axis":    [round(j / (grid - 1), 2) for j in range(grid)],
        "surface": surface,
        "thresholds": {"pick": R_THRESHOLD_PICK, "verify": R_THRESHOLD_VERIFY},
    })


@app.route("/api/workspace/calibration", methods=["GET", "POST"])
def api_workspace_calibration():
    """Read or replace the explicit camera/belt/robot calibration contract."""
    global workspace_calibration
    if request.method == "GET":
        with workspace_lock:
            return jsonify({
                "success": True,
                "ready": workspace_calibration.ready,
                "calibrated": workspace_calibration.calibrated,
                "enabled": workspace_calibration.enabled,
                "pick_height_ready": workspace_calibration.pick_height_ready,
                "calibration": workspace_calibration.config,
            })

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "Body must be a calibration JSON object"}), 400
    candidate = WorkspaceCalibration(data, Path(WORKSPACE_CALIBRATION_PATH))
    if candidate.enabled and not candidate.ready:
        return jsonify({
            "success": False,
            "message": "enabled=true requires camera map, robot map, and taught motion.pick_z_mm",
        }), 400
    with workspace_lock:
        candidate.save()
        workspace_calibration = candidate
    return jsonify({"success": True, "ready": candidate.ready,
                    "calibrated": candidate.calibrated, "enabled": candidate.enabled,
                    "pick_height_ready": candidate.pick_height_ready})


@app.route("/api/workspace/camera-homography", methods=["POST"])
def api_workspace_camera_homography():
    """Build camera->belt homography from four clicked belt corners."""
    data = request.get_json(silent=True) or {}
    pixels = data.get("pixel_points")
    try:
        length = float(data.get("belt_length_mm"))
        width = float(data.get("belt_width_mm"))
        src = np.asarray(pixels, dtype=np.float32)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid points or belt dimensions"}), 400
    if src.shape != (4, 2) or length <= 0 or width <= 0:
        return jsonify({"success": False, "message": "Need four [u,v] points and positive length/width"}), 400
    # Required click order: origin, +X, +X+Y, +Y on the belt plane.
    dst = np.asarray([[0, 0], [length, 0], [length, width], [0, width]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    return jsonify({"success": True, "camera_to_belt_homography": matrix.tolist()})


@app.route("/api/workspace/belt-to-robot", methods=["POST"])
def api_workspace_belt_to_robot():
    """Build a planar belt->robot transform from three taught correspondences."""
    data = request.get_json(silent=True) or {}
    try:
        belt = np.asarray(data.get("belt_points"), dtype=np.float32)
        robot = np.asarray(data.get("robot_points"), dtype=np.float32)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "Invalid teaching points"}), 400
    if belt.shape != (3, 2) or robot.shape != (3, 2):
        return jsonify({"success": False, "message": "Need exactly three [x,y] belt and robot points"}), 400
    affine = cv2.getAffineTransform(belt, robot)
    matrix = np.vstack([affine, [0.0, 0.0, 1.0]])
    return jsonify({"success": True, "belt_to_robot_transform": matrix.tolist()})


@app.route("/api/workspace/teach-point", methods=["POST"])
def api_workspace_teach_point():
    """Record current gripper-tip XY through ESP32 GETPOS followed by FK."""
    fms = get_fms_state()["state"]
    if fms in ("RUNNING", "VERIFY", "DETECTING"):
        return jsonify({"success": False, "message": f"Robot is busy ({fms})"}), 409
    with serial_lock:
        if serial_conn is None or not serial_conn.is_open:
            return jsonify({"success": False, "message": "UART is not connected"}), 400
        angles = request_positions_from_esp32(serial_conn, timeout=1.2, expected_count=6)
    if angles is None:
        return jsonify({"success": False, "message": "Could not read current servo position"}), 504
    with robot_lock:
        joints = robot_arm.servo_to_joint(angles)
        pose = robot_arm.forward_kinematics(joints)
    return jsonify({
        "success": True, "servo_angles": angles,
        "robot_point": {"x": round(pose.x, 2), "y": round(pose.y, 2), "z": round(pose.z, 2)},
    })


@app.route("/api/arm-calib", methods=["GET", "POST"])
def api_arm_calib():
    return jsonify({"success": False,
                    "message": "Calibration đã bị tắt: hệ thống dùng fuzzy + scenario cố định"}), 410
    """GET: trả K hiện tại. POST: cập nhật K_base/K_shoulder/K_elbow + enabled."""
    global K_BASE_DEG_PER_UNIT, K_SHOULDER_DEG_PER_UNIT, K_ELBOW_DEG_PER_UNIT, ARM_INTERPOLATION_ENABLED
    if request.method == "GET":
        return jsonify({
            "success": True,
            "enabled": ARM_INTERPOLATION_ENABLED,
            "K_base": K_BASE_DEG_PER_UNIT,
            "K_shoulder": K_SHOULDER_DEG_PER_UNIT,
            "K_elbow": K_ELBOW_DEG_PER_UNIT,
        })
    body = request.get_json(silent=True) or {}
    if "enabled" in body:
        ARM_INTERPOLATION_ENABLED = bool(body["enabled"])
    if "K_base" in body:
        K_BASE_DEG_PER_UNIT = float(body["K_base"])
    if "K_shoulder" in body:
        K_SHOULDER_DEG_PER_UNIT = float(body["K_shoulder"])
    if "K_elbow" in body:
        K_ELBOW_DEG_PER_UNIT = float(body["K_elbow"])
    return jsonify({
        "success": True,
        "enabled": ARM_INTERPOLATION_ENABLED,
        "K_base": K_BASE_DEG_PER_UNIT,
        "K_shoulder": K_SHOULDER_DEG_PER_UNIT,
        "K_elbow": K_ELBOW_DEG_PER_UNIT,
    })


@app.route("/api/calib/preview", methods=["POST"])
def api_calib_preview():
    return jsonify({"success": False,
                    "message": "Calibration đã bị tắt: hệ thống dùng fuzzy + scenario cố định"}), 410
    """Body: {dx, dy} -> trả Δ với K hiện tại (dùng cho UI live preview)."""
    body = request.get_json(silent=True) or {}
    dx = float(body.get("dx", 0))
    dy = float(body.get("dy", 0))
    comp = compute_arm_compensation(dx, dy)
    return jsonify({
        "success": True,
        "dx": dx, "dy": dy,
        "delta_base":     round(comp["delta_base"], 2),
        "delta_shoulder": round(comp["delta_shoulder"], 2),
        "delta_elbow":    round(comp["delta_elbow"], 2),
        "K_base":     K_BASE_DEG_PER_UNIT,
        "K_shoulder": K_SHOULDER_DEG_PER_UNIT,
        "K_elbow":    K_ELBOW_DEG_PER_UNIT,
    })


@app.route("/api/calib/test", methods=["POST"])
def api_calib_test():
    return jsonify({"success": False,
                    "message": "Calibration đã bị tắt: hệ thống dùng fuzzy + scenario cố định"}), 410
    """Move the physical arm a small amount for one calibration direction test."""
    body = request.get_json(silent=True) or {}
    direction = str(body.get("direction", "")).lower()
    test_vectors = {
        "left":  (-CALIB_TEST_OFFSET, 0.0),
        "right": ( CALIB_TEST_OFFSET, 0.0),
        "shoulder_up":   (0.0, -CALIB_TEST_OFFSET),
        "shoulder_down": (0.0,  CALIB_TEST_OFFSET),
        "elbow_up":      (0.0, -CALIB_TEST_OFFSET),
        "elbow_down":    (0.0,  CALIB_TEST_OFFSET),
    }
    if direction not in test_vectors:
        return jsonify({"success": False, "message": "direction không hợp lệ"}), 400
    if serial_conn is None or not serial_conn.is_open:
        return jsonify({"success": False, "message": "Chưa kết nối ESP32"}), 409
    if not calib_test_lock.acquire(blocking=False):
        return jsonify({"success": False, "message": "Calibration test đang chạy"}), 409

    global calib_reference_positions
    try:
        fms = get_fms_state()["state"]
        if fms in ("RUNNING", "DETECTING"):
            return jsonify({"success": False,
                            "message": f"Arm đang bận ({fms}); hãy đợi xong trước khi test"}), 409

        # Never command a relative move from a guessed position.
        positions = request_positions_from_esp32(serial_conn, timeout=1.2, expected_count=6)
        if positions is None or len(positions) != 6:
            return jsonify({"success": False,
                            "message": "Không đọc được vị trí servo hiện tại từ ESP32"}), 504

        # Keep every test relative to one fixed pose. The old implementation
        # added the delta to the last test pose, making the arm drift away on
        # every answer/retest.
        if calib_reference_positions is None:
            calib_reference_positions = list(positions)
        reference = list(calib_reference_positions)

        dx, dy = test_vectors[direction]
        comp = compute_arm_compensation(dx, dy)
        targets = list(reference)
        if direction in ("left", "right"):
            targets[0] = max(0, min(180, round(reference[0] + comp["delta_base"])))
            test_servo = 0
        elif direction.startswith("shoulder_"):
            targets[1] = max(0, min(180, round(reference[1] + comp["delta_shoulder"])))
            test_servo = 1
        else:
            targets[2] = max(0, min(180, round(reference[2] + comp["delta_elbow"])))
            test_servo = 2

        # Command all positioning joints so changing test direction also
        # returns the other joints to the fixed calibration reference.
        affected = (0, 1, 2)
        for servo_id in affected:
            if not send_to_esp32(f"SERVO:{servo_id}:{targets[servo_id]}"):
                return jsonify({"success": False,
                                "message": f"Không gửi được lệnh servo {servo_id}"}), 502

        add_log("CALIB", f"{direction}: ref={reference} current={positions} -> {targets} (dx={dx:+.2f}, dy={dy:+.2f})")
        return jsonify({
            "success": True,
            "direction": direction,
            "test_dx": dx,
            "test_dy": dy,
            "positions": positions,
            "reference": reference,
            "targets": targets,
            "affected_servos": affected,
            "test_servo": test_servo,
            "delta_base": round(comp["delta_base"], 2),
            "delta_shoulder": round(comp["delta_shoulder"], 2),
            "delta_elbow": round(comp["delta_elbow"], 2),
            "K_base": K_BASE_DEG_PER_UNIT,
            "K_shoulder": K_SHOULDER_DEG_PER_UNIT,
            "K_elbow": K_ELBOW_DEG_PER_UNIT,
        })
    finally:
        calib_test_lock.release()


@app.route("/api/calib/home", methods=["POST"])
def api_calib_home():
    return jsonify({"success": False,
                    "message": "Calibration đã bị tắt: dùng nút Home thông thường"}), 410
    """Return arm to the configured home pose and clear the calibration reference."""
    global calib_reference_positions
    if serial_conn is None or not serial_conn.is_open:
        return jsonify({"success": False, "message": "Chưa kết nối ESP32"}), 409
    if not send_to_esp32("HOME"):
        return jsonify({"success": False, "message": "Không gửi được lệnh HOME"}), 502
    calib_reference_positions = None
    add_log("CALIB", "Về HOME và xoá mốc calibration")
    return jsonify({"success": True, "message": "Arm đang về HOME; chờ hoàn tất rồi mới test"})


@app.route("/api/calib/suggest", methods=["POST"])
def api_calib_suggest():
    return jsonify({"success": False,
                    "message": "Calibration đã bị tắt: hệ thống dùng fuzzy + scenario cố định"}), 410
    """
    Body: {axis, feedback}
      axis: "base"|"shoulder"|"elbow"
      feedback: "correct"|"wrong_direction"|"too_far"|"too_little"
    Auto-apply K mới (flip/0.7x/1.4x) và trả về giá trị mới.
    """
    body = request.get_json(silent=True) or {}
    axis = body.get("axis", "")
    feedback = body.get("feedback", "")

    global K_BASE_DEG_PER_UNIT, K_SHOULDER_DEG_PER_UNIT, K_ELBOW_DEG_PER_UNIT
    cur = {"base": K_BASE_DEG_PER_UNIT, "shoulder": K_SHOULDER_DEG_PER_UNIT,
           "elbow": K_ELBOW_DEG_PER_UNIT}.get(axis, 0.0)

    if feedback == "wrong_direction":
        new_K = -cur
        action = "flipped_sign"
    elif feedback == "too_far":
        new_K = cur * 0.7
        action = "reduced_30pct"
    elif feedback == "too_little":
        new_K = cur * 1.4
        action = "increased_40pct"
    else:
        new_K = cur
        action = "unchanged"

    if axis == "base":
        K_BASE_DEG_PER_UNIT = new_K
    elif axis == "shoulder":
        K_SHOULDER_DEG_PER_UNIT = new_K
    elif axis == "elbow":
        K_ELBOW_DEG_PER_UNIT = new_K

    return jsonify({
        "success": True,
        "axis": axis,
        "old_K": cur,
        "new_K": new_K,
        "action": action,
    })


# ---------- Scenarios ----------
@app.route("/api/scenarios", methods=["GET"])
def api_get_scenarios():
    return jsonify({"success": True, "scenarios": get_scenarios()})


@app.route("/api/scenarios/<color>", methods=["GET"])
def api_get_scenario(color):
    if not is_scenario_target(color):
        return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
    return jsonify({"success": True, "color": color, "steps": scenarios.get(color, [])})


@app.route("/api/scenarios/<color>", methods=["POST"])
def api_set_scenario(color):
    if not is_scenario_target(color):
        return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
    data = request.get_json(silent=True) or {}
    steps = data.get("steps")
    if not isinstance(steps, list):
        return jsonify({"success": False, "message": "steps phải là list"}), 400
    if set_scenario(color, steps):
        return jsonify({"success": True, "color": color, "count": len(steps)})
    return jsonify({"success": False, "message": "Set thất bại"}), 400


@app.route("/api/scenarios/<color>/play", methods=["POST"])
def api_play_scenario(color):
    if not is_scenario_target(color):
        return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
    seq = scenarios.get(color, [])
    if not seq:
        return jsonify({"success": False, "message": f"Chưa có kịch bản cho {color}"}), 400
    payload = "|".join(",".join(str(a) for a in step) for step in seq)
    ok = send_to_esp32(f"RUN:{payload}")
    return jsonify({"success": ok, "steps": len(seq)})


# ---------- Folder kịch bản (mỗi kịch bản 1 file .json trong SCENARIOS_DIR_DEFAULT) ----------
@app.route("/api/scenarios/files", methods=["GET"])
def api_list_scenario_files():
    """Liệt kê tất cả file kịch bản trong folder scenarios/."""
    ok, msg, files = list_scenario_files(SCENARIOS_DIR_DEFAULT)
    return jsonify({
        "success": ok,
        "files": files,
        "message": msg,
        "dir": SCENARIOS_DIR_DEFAULT,
        "current": current_scenario["file"],
    })


@app.route("/api/scenarios/files/<name>", methods=["GET"])
def api_load_scenario_file(name):
    """Load 1 file kịch bản và set làm current_scenario + sync vào cache `scenarios` theo màu."""
    ok, msg, data = load_scenario_file(name, SCENARIOS_DIR_DEFAULT)
    if not ok or not isinstance(data, dict):
        return jsonify({"success": False, "message": msg}), 404
    target_color = data.get("target_color")
    steps = data.get("steps") or []
    if not is_current_zone_layout_scenario(data):
        return jsonify({"success": False,
                        "message": "Kịch bản zone cũ (3 vùng) không thể dùng cho lưới 3x3; hãy dạy và lưu lại."}), 409
    # Sync vào cache `scenarios` để detection flow vẫn dùng được
    if is_scenario_target(target_color) and is_current_zone_layout_scenario(data):
        with scenarios_lock:
            scenarios[target_color] = [list(s) for s in steps]
    # Cập nhật current_scenario
    with current_scenario_lock:
        current_scenario["file"] = f"{name}.json"
        current_scenario["name"] = data.get("name") or name
        current_scenario["target_color"] = target_color
        current_scenario["steps"] = [list(s) for s in steps]
        current_scenario["created_at"] = data.get("created_at")
        current_scenario["updated_at"] = data.get("updated_at")
    return jsonify({
        "success": True,
        "scenario": data,
        "message": msg,
        "current": {
            "file": current_scenario["file"],
            "name": current_scenario["name"],
            "target_color": current_scenario["target_color"],
            "steps": current_scenario["steps"],
        },
    })


@app.route("/api/scenarios/files/<name>", methods=["POST"])
def api_save_scenario_file(name):
    """
    Lưu 1 kịch bản vào file trong folder scenarios/.
    Body JSON:
      {
        "name": "Tên hiển thị",
        "target_color": "red_cube" | "white_cube" | "yellow_cube",
        "steps": [[base, shoulder, elbow, wrist, tool, gripper], ...],
        "created_at": "...optional..."  (giữ nguyên nếu đang update)
      }
    """
    body = request.get_json(silent=True) or {}
    target_color = body.get("target_color")
    steps = body.get("steps")
    if target_color and not is_scenario_target(target_color):
        return jsonify({"success": False, "message": "target_color không hợp lệ"}), 400
    if steps is None:
        return jsonify({"success": False, "message": "Thiếu steps"}), 400
    payload = {
        "name": body.get("name") or name,
        "target_color": target_color,
        "steps": steps,
        "created_at": body.get("created_at") or current_scenario.get("created_at"),
    }
    ok, msg = save_scenario_file(name, payload, SCENARIOS_DIR_DEFAULT)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    # Sync vào cache
    if is_scenario_target(target_color):
        with scenarios_lock:
            scenarios[target_color] = [list(s) for s in steps]
    # Cập nhật current_scenario
    with current_scenario_lock:
        current_scenario["file"] = f"{name}.json"
        current_scenario["name"] = payload["name"]
        current_scenario["target_color"] = target_color
        current_scenario["steps"] = [list(s) for s in steps]
    return jsonify({"success": True, "message": msg,
                    "current": dict(current_scenario)})


@app.route("/api/scenarios/files/<name>", methods=["DELETE"])
def api_delete_scenario_file(name):
    """Xóa 1 file kịch bản. Nếu đang là current thì clear current_scenario + cache scenarios."""
    # Đọc metadata TRƯỚC khi xóa file (để biết target_color)
    target_color_to_clear = None
    try:
        _, _, data_preview = load_scenario_file(name, SCENARIOS_DIR_DEFAULT)
        if isinstance(data_preview, dict):
            tc = data_preview.get("target_color")
            if is_scenario_target(tc):
                target_color_to_clear = tc
    except Exception:
        pass

    ok, msg = delete_scenario_file(name, SCENARIOS_DIR_DEFAULT)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    with current_scenario_lock:
        if current_scenario["file"] == f"{name}.json":
            current_scenario["file"] = None
            current_scenario["name"] = None
            current_scenario["target_color"] = None
            current_scenario["steps"] = []
    # QUAN TRỌNG: cũng phải clear `scenarios[target_color]` cache
    # để /api/scenarios không còn trả về steps cũ của file đã xóa.
    if target_color_to_clear:
        with scenarios_lock:
            scenarios[target_color_to_clear] = []
    return jsonify({
        "success": True,
        "message": msg,
        "deleted_file": f"{name}.json",
        "cleared_color": target_color_to_clear,
    })


@app.route("/api/scenarios/current", methods=["GET"])
def api_get_current_scenario():
    """Trả về current_scenario (kịch bản đang mở trong UI)."""
    with current_scenario_lock:
        return jsonify({"success": True, "current": dict(current_scenario)})


@app.route("/api/scenarios/current/append-step", methods=["POST"])
def api_current_append_step():
    """
    Append 1 step vào current_scenario (sync từ ESP32 trước) rồi auto save lại file.
    Body JSON: {"sync_first": true|false}
      - sync_first=true (mặc định): gọi GETPOS để lấy góc thực trước khi append

    FIX CACHE STALE: reload file từ disk trước khi append để tránh trường hợp
    UI xóa hết step rồi bấm thêm -> server vẫn lấy steps cũ trong memory
    (current_scenario["steps"] không sync khi UI xóa local) -> file bị ghi đè
    thành "full cũ + 1 step mới".
    """
    body = request.get_json(silent=True) or {}
    sync_first = body.get("sync_first", True)
    with current_scenario_lock:
        if not current_scenario["file"]:
            return jsonify({"success": False,
                            "message": "Chưa mở kịch bản nào. Hãy chọn hoặc tạo kịch bản trước."}), 400
        file_name = current_scenario["file"]
        target_color = current_scenario["target_color"]

    # FIX: reload steps từ file trên disk (KHÔNG tin tưởng current_scenario["steps"]
    # vì UI có thể đã xóa local mà chưa sync lên server).
    name_only = file_name[:-5] if file_name.lower().endswith(".json") else file_name
    ok_reload, msg_reload, disk_data = load_scenario_file(name_only, SCENARIOS_DIR_DEFAULT)
    if ok_reload and isinstance(disk_data, dict):
        # File tồn tại -> dùng steps trên disk làm base
        steps = [list(s) for s in (disk_data.get("steps") or [])]
        # Cập nhật current_scenario cho khớp với disk
        with current_scenario_lock:
            current_scenario["steps"] = steps
    else:
        # File KHÔNG tồn tại (đã bị xóa ngoài API) -> bắt đầu lại từ 0,
        # KHÔNG dùng memory cache cũ để tránh "full cũ + 1 step mới"
        steps = []
        with current_scenario_lock:
            current_scenario["steps"] = []
        if not ok_reload:
            add_log("SYS", f"File {name_only}.json không tồn tại, bắt đầu lại từ 0")

    # Sync từ ESP32 nếu cần
    if sync_first:
        with serial_lock:
            if serial_conn is None or not serial_conn.is_open:
                return jsonify({"success": False, "message": "UART chưa kết nối"}), 400
            angles = request_positions_from_esp32(serial_conn, timeout=1.0)
        if angles is None:
            return jsonify({"success": False, "message": "Timeout đọc POS từ ESP32"}), 504
    else:
        angles = body.get("angles")
        if not isinstance(angles, list) or len(angles) != 6:
            return jsonify({"success": False, "message": "Thiếu angles"}), 400
    # Append
    steps.append([int(a) for a in angles])
    # Save lại file
    payload = {
        "name": current_scenario.get("name") or file_name[:-5],
        "target_color": target_color,
        "steps": steps,
    }
    ok, msg = save_scenario_file(name_only, payload, SCENARIOS_DIR_DEFAULT)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400
    # Update current + cache
    if is_scenario_target(target_color):
        with scenarios_lock:
            scenarios[target_color] = [list(s) for s in steps]
    with current_scenario_lock:
        current_scenario["steps"] = steps
    return jsonify({
        "success": True,
        "message": f"Đã append step #{len(steps)}: {angles}",
        "step": angles,
        "total_steps": len(steps),
    })


# ---------- Export / Import scenarios (JSON) ----------
def _build_export_payload(colors_subset=None):
    """Tạo dict JSON để export. Nếu colors_subset khác None thì chỉ lấy các màu đó."""
    with scenarios_lock:
        src = scenarios
    picked = {}
    for c in (colors_subset or CUBE_CLASSES):
        if c in src:
            picked[c] = [list(s) for s in src[c]]
    return {
        "version": SCENARIO_JSON_VERSION,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "scenarios": picked,
    }


@app.route("/api/scenarios/export", methods=["GET"])
def api_scenarios_export():
    """
    Trả về JSON chứa toàn bộ scenarios.
    Query params:
      ?color=red_cube   -> chỉ export 1 màu
      ?download=1       -> trả về file .json để browser tải về (Content-Disposition)
    """
    color_param = request.args.get("color")
    download = request.args.get("download", "0") in ("1", "true", "yes")

    if color_param:
        if color_param not in CUBE_CLASSES:
            return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
        payload = _build_export_payload({color_param})
    else:
        payload = _build_export_payload()

    body = json.dumps(payload, indent=2, ensure_ascii=False)

    if download:
        fname = f"scenarios_{time.strftime('%Y%m%d_%H%M%S')}.json"
        return Response(
            body,
            mimetype="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{fname}"',
                "X-Scenario-Version": SCENARIO_JSON_VERSION,
            },
        )

    return Response(body, mimetype="application/json")


@app.route("/api/scenarios/import", methods=["POST"])
def api_scenarios_import():
    """
    Import scenarios từ JSON (body hoặc file upload).

    Chấp nhận:
      - Content-Type: application/json -> body là JSON object
        {"scenarios": {"red_cube": [[...]], ...}}  HOẶC  {"red_cube": [...], ...}
      - multipart/form-data với field 'file' là file .json
      - form field 'json' chứa string JSON

    Query params:
      ?color=red_cube  -> chỉ import 1 màu (các màu khác trong payload bị bỏ)
      ?autosave=1      -> sau khi apply, ghi scenarios.json
    """
    # ---- Lấy raw JSON text ----
    raw_text = None
    try:
        # multipart upload
        if "file" in request.files:
            f = request.files["file"]
            raw_text = f.read().decode("utf-8", errors="replace")
        # form field 'json'
        elif request.form.get("json"):
            raw_text = request.form.get("json")
        # JSON body
        elif request.is_json:
            raw_text = request.get_data(as_text=True)
        else:
            # thử parse body thô
            raw_text = request.get_data(as_text=True)
    except Exception as e:
        return jsonify({"success": False, "message": f"Không đọc được body: {e}"}), 400

    if not raw_text or not raw_text.strip():
        return jsonify({"success": False, "message": "Body rỗng"}), 400

    # ---- Parse JSON ----
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return jsonify({"success": False, "message": f"JSON không hợp lệ: {e}"}), 400

    # ---- Validate payload ----
    ok, err, new_scenarios = prepare_scenarios_payload(data)
    if not ok:
        return jsonify({"success": False, "message": err}), 400

    # ---- Filter theo ?color= nếu có ----
    only_color = request.args.get("color") or (request.get_json(silent=True) or {}).get("color")
    if only_color:
        if only_color not in CUBE_CLASSES:
            return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
        if only_color in new_scenarios:
            new_scenarios = {only_color: new_scenarios[only_color]}
        else:
            return jsonify({
                "success": False,
                "message": f"Payload không chứa màu '{only_color}'",
            }), 400

    if not new_scenarios:
        return jsonify({
            "success": False,
            "message": "Payload không chứa màu hợp lệ nào (red_cube/white_cube/yellow_cube)",
        }), 400

    # ---- Apply ----
    applied = apply_scenarios_dict(new_scenarios)

    # ---- Autosave ----
    autosave = request.args.get("autosave", "0") in ("1", "true", "yes")
    saved_msg = None
    if autosave:
        with scenarios_lock:
            snap = {c: [list(s) for s in scenarios[c]] for c in CUBE_CLASSES}
        ok_save, msg_save = save_scenarios_to_disk(snap, SCENARIO_FILE_DEFAULT)
        saved_msg = {"ok": ok_save, "message": msg_save}

    return jsonify({
        "success": True,
        "applied": applied,
        "total_steps": sum(applied.values()),
        "autosave": saved_msg,
    })


@app.route("/api/scenarios/load-file", methods=["POST"])
def api_scenarios_load_file():
    """
    Load scenarios.json từ đĩa (mặc định: scenarios.json cùng thư mục server).

    Query params:
      ?path=scenarios.json   -> đường dẫn file (mặc định: scenarios.json)
      ?color=red_cube        -> chỉ load 1 màu
    """
    path = request.args.get("path") or SCENARIO_FILE_DEFAULT
    only_color = request.args.get("color")

    ok, msg, new_scenarios = load_scenarios_from_disk(path)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    if only_color:
        if only_color not in CUBE_CLASSES:
            return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
        if only_color in new_scenarios:
            new_scenarios = {only_color: new_scenarios[only_color]}
        else:
            return jsonify({
                "success": False,
                "message": f"File không chứa màu '{only_color}'",
            }), 400

    applied = apply_scenarios_dict(new_scenarios)
    return jsonify({
        "success": True,
        "path": path,
        "applied": applied,
        "total_steps": sum(applied.values()),
    })


@app.route("/api/scenarios/save-file", methods=["POST"])
def api_scenarios_save_file():
    """
    Ghi scenarios hiện tại ra file JSON trên đĩa (mặc định: scenarios.json).

    Body JSON (optional):
      {"path": "scenarios.json"}  -> đổi đường dẫn
      {"color": "red_cube"}       -> chỉ ghi 1 màu
    """
    data = request.get_json(silent=True) or {}
    path = data.get("path") or request.args.get("path") or SCENARIO_FILE_DEFAULT
    only_color = data.get("color") or request.args.get("color")

    with scenarios_lock:
        snap = {c: [list(s) for s in scenarios[c]] for c in CUBE_CLASSES}

    if only_color:
        if only_color not in CUBE_CLASSES:
            return jsonify({"success": False, "message": "Màu không hợp lệ"}), 400
        snap = {only_color: snap.get(only_color, [])}

    ok, message = save_scenarios_to_disk(snap, path)
    return jsonify({"success": ok, "path": path, "message": message})


@app.route("/api/scenarios/template", methods=["GET"])
def api_scenarios_template():
    """Trả về template JSON rỗng để user tải về điền vào."""
    template = {
        "version": SCENARIO_JSON_VERSION,
        "exported_at": "",
        "scenarios": {
            "red_cube": [
                [90, 90, 90, 90, 90, 90],
                [45, 60, 90, 90, 90, 90],
                [45, 60, 90, 90, 90, 30],
            ],
            "white_cube": [],
            "yellow_cube": [],
        },
    }
    return Response(
        json.dumps(template, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={"Content-Disposition": 'attachment; filename="scenarios_template.json"'},
    )


@app.route("/api/test/detect", methods=["GET"])
def api_test_detect():
    """Test detection thủ công (không qua ESP32). Cũng cập nhật cache bbox."""
    color = run_detection()
    if color == "busy":
        return jsonify({
            "success": False,
            "busy": True,
            "error": "YOLO đang xử lý một detection khác",
        }), 409
    with last_detection_lock:
        return jsonify({
            "success": True,
            "detected": color,
            "boxes": list(last_detection["boxes"]),
        })


@app.route("/api/last_detection", methods=["GET"])
def api_last_detection():
    """Trả về detection cache gần nhất (kèm bbox)."""
    with last_detection_lock:
        ts = last_detection["timestamp"]
        return jsonify({
            "success": True,
            "color": last_detection["color"],
            "boxes": list(last_detection["boxes"]),
            "timestamp": ts,
            "age_ms": int((time.time() - ts) * 1000) if ts > 0 else -1,
        })


# ---------- Camera: list & select ----------
@app.route("/api/cameras", methods=["GET"])
def api_cameras():
    """Liệt kê các camera khả dụng + cho biết camera nào đang được dùng."""
    try:
        cameras = list_available_cameras()
        with camera_lock:
            cur = current_camera_index
            tgt = target_camera_index
        return jsonify({
            "ok": True,
            "cameras": cameras,
            "current": cur,
            "target": tgt,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/camera/select", methods=["POST"])
def api_camera_select():
    """
    Yêu cầu AI server chuyển sang camera index được chỉ định.
    Body JSON: {"index": <int>}
    Camera thread sẽ release camera hiện tại và mở camera mới trong ~1s.
    """
    global target_camera_index
    data = request.get_json(silent=True) or {}
    try:
        idx = int(data.get("index", 1))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Invalid index"}), 400
    if idx < 0 or idx >= CAMERA_SCAN_MAX:
        return jsonify({
            "ok": False,
            "error": f"Index phải trong khoảng 0..{CAMERA_SCAN_MAX - 1}",
        }), 400

    with camera_lock:
        target_camera_index = idx
    try:
        add_log("SYS", f"Yêu cầu chuyển camera -> index {idx}")
    except Exception:
        pass
    return jsonify({"ok": True, "target": idx})


# ---------- Camera snapshot ----------
@app.route("/snapshot")
def snapshot():
    # Lấy frame mới nhất do camera_thread grab liên tục (tránh cạnh tranh OpenCV buffer)
    with camera_lock:
        frame = camera_frame
    if frame is None:
        with camera_lock:
            ci = current_camera_index
        blank = 255 * np.ones((240, 320, 3), dtype=np.uint8)
        msg = "No Camera" if ci is None else f"Camera {ci} not ready"
        cv2.putText(blank, msg, (40, 120),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        _, buf = cv2.imencode(".jpg", blank, [cv2.IMWRITE_JPEG_QUALITY, 60])
        return Response(buf.tobytes(), mimetype="image/jpeg")

    # copy() trước khi vẽ overlay để không mutate frame đang được camera_thread tái sử dụng
    frame = draw_detections(frame.copy())
    _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return Response(buf.tobytes(), mimetype="image/jpeg")


# ============================================================================
# ROBOT KINEMATICS API (XYZ + Joint system)
# ============================================================================

@app.route("/api/robot/config", methods=["GET"])
def api_robot_get_config():
    """Lay toan bo robot config (DH params + joint configs)."""
    with robot_lock:
        return jsonify({
            "success": True,
            "config": robot_arm.to_dict()
        })


@app.route("/api/robot/config", methods=["POST"])
def api_robot_set_config():
    """Cap nhat toan bo robot config (DH params + joint configs)."""
    global robot_arm
    data = request.get_json(silent=True) or {}
    try:
        with robot_lock:
            robot_arm = robot_kinematics.RobotArm.from_dict(data)
            robot_arm.save_config(ROBOT_CONFIG_PATH)
        return jsonify({
            "success": True,
            "message": f"Robot config da cap nhat, da luu vao {ROBOT_CONFIG_PATH}",
            "config": robot_arm.to_dict()
        })
    except Exception as e:
        return jsonify({"success": False, "message": f"Loi: {e}"}), 400


@app.route("/api/robot/joint/<int:idx>", methods=["POST"])
def api_robot_set_joint(idx):
    """Cap nhat 1 joint config (direction, zero_offset, joint_min/max, home_angle)."""
    if idx < 0 or idx >= len(robot_arm.joints):
        return jsonify({"success": False, "message": f"Joint index {idx} khong hop le"}), 400
    data = request.get_json(silent=True) or {}
    with robot_lock:
        joint = robot_arm.joints[idx]
        for field in ["direction", "zero_offset", "joint_min", "joint_max", "home_angle",
                      "servo_min", "servo_max"]:
            if field in data:
                setattr(joint, field, data[field])
        robot_arm.save_config(ROBOT_CONFIG_PATH)
        return jsonify({
            "success": True,
            "message": f"Joint {idx} ({joint.name}) da cap nhat",
            "joint": joint.__dict__
        })


@app.route("/api/robot/workspace", methods=["GET"])
def api_robot_workspace():
    """Tra ve workspace limits (max/min reach, z range)."""
    with robot_lock:
        return jsonify({
            "success": True,
            "workspace": robot_arm.compute_workspace_limits()
        })


@app.route("/api/robot/ik", methods=["POST"])
def api_robot_ik():
    """
    Tinh IK: XYZ -> joint angles.
    Body: {"x": mm, "y": mm, "z": mm, "roll": deg, "pitch": deg or null, "elbow_up": bool, "gripper": deg}
    """
    data = request.get_json(silent=True) or {}
    try:
        x = float(data.get("x", 0))
        y = float(data.get("y", 0))
        z = float(data.get("z", 0))
        roll = float(data.get("roll", 0))
        target_pitch = data.get("pitch", None)  # None = auto
        elbow_up = bool(data.get("elbow_up", True))
        gripper = float(data.get("gripper", 30))
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"Input khong hop le: {e}"}), 400

    with robot_lock:
        if target_pitch is not None:
            try:
                target_pitch = float(target_pitch)
            except (TypeError, ValueError):
                target_pitch = None
        joint_angles = robot_arm.inverse_kinematics(
            x, y, z, roll=roll, target_pitch=target_pitch,
            elbow_up=elbow_up, gripper=gripper
        )

    if joint_angles is None:
        return jsonify({
            "success": False,
            "message": f"Khong reach duoc ({x}, {y}, {z}) hoac vuot joint limits"
        }), 400

    # Verify bang FK
    pose = robot_arm.forward_kinematics(joint_angles)
    with robot_lock:
        servo_angles = robot_arm.joint_to_servo(joint_angles)

    return jsonify({
        "success": True,
        "target": {"x": x, "y": y, "z": z, "roll": roll, "gripper": gripper},
        "joint_angles": [round(a, 2) for a in joint_angles],
        "servo_angles": servo_angles,
        "fk_pose": pose.to_dict(),
        "fk_error_mm": round(math.sqrt(
            (pose.x - x) ** 2 + (pose.y - y) ** 2 + (pose.z - z) ** 2
        ), 2)
    })


@app.route("/api/robot/fk", methods=["POST"])
def api_robot_fk():
    """
    Tinh FK: joint angles -> XYZ pose.
    Body: {"joint_angles": [b, s, e, w, t, g]} (deg, geometric frame)
    """
    data = request.get_json(silent=True) or {}
    joint_angles = data.get("joint_angles", data.get("joint", None))
    if not joint_angles or len(joint_angles) < 5:
        return jsonify({"success": False, "message": "Can 5+ joint_angles (deg)"}), 400
    try:
        joint_angles = [float(a) for a in joint_angles]
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"joint_angles khong hop le: {e}"}), 400

    with robot_lock:
        pose = robot_arm.forward_kinematics(joint_angles)
        servo_angles = robot_arm.joint_to_servo(joint_angles)

    return jsonify({
        "success": True,
        "joint_angles": [round(a, 2) for a in joint_angles],
        "servo_angles": servo_angles,
        "pose": pose.to_dict()
    })


@app.route("/api/robot/fk-from-servo", methods=["POST"])
def api_robot_fk_from_servo():
    """
    Tinh FK tu servo angles (PWM degrees) -> XYZ pose.
    Body: {"servo_angles": [b, s, e, w, t, g]}
    """
    data = request.get_json(silent=True) or {}
    servo_angles = data.get("servo_angles", None)
    if not servo_angles or len(servo_angles) != 6:
        return jsonify({"success": False, "message": "Can 6 servo_angles"}), 400
    try:
        servo_angles = [int(a) for a in servo_angles]
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"servo_angles khong hop le: {e}"}), 400

    with robot_lock:
        joint_angles = robot_arm.servo_to_joint(servo_angles)
        pose = robot_arm.forward_kinematics(joint_angles)

    return jsonify({
        "success": True,
        "servo_angles": servo_angles,
        "joint_angles": [round(a, 2) for a in joint_angles],
        "pose": pose.to_dict()
    })


@app.route("/api/robot/move-ik", methods=["POST"])
def api_robot_move_ik():
    """
    Tinh IK + gui RUN command den ESP32.
    Body: {"x": mm, "y": mm, "z": mm, "roll": deg, "pitch": deg or null, "elbow_up": bool, "gripper": deg,
           "duration_ms": int (optional, default 1000)}
    """
    data = request.get_json(silent=True) or {}
    try:
        x = float(data.get("x", 0))
        y = float(data.get("y", 0))
        z = float(data.get("z", 0))
        roll = float(data.get("roll", 0))
        target_pitch = data.get("pitch", None)
        elbow_up = bool(data.get("elbow_up", True))
        gripper = float(data.get("gripper", 30))
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"Input khong hop le: {e}"}), 400

    with robot_lock:
        if target_pitch is not None:
            try:
                target_pitch = float(target_pitch)
            except (TypeError, ValueError):
                target_pitch = None
        joint_angles = robot_arm.inverse_kinematics(
            x, y, z, roll=roll, target_pitch=target_pitch,
            elbow_up=elbow_up, gripper=gripper
        )
        if joint_angles is None:
            return jsonify({
                "success": False,
                "message": f"IK khong giai duoc cho ({x}, {y}, {z})"
            }), 400
        servo_angles = robot_arm.joint_to_servo(joint_angles)

    # Gui SERVO command cho tung servo (single-point move, khong qua kich ban)
    results = []
    for i, ang in enumerate(servo_angles):
        ok = send_to_esp32(f"SERVO:{i}:{ang}")
        results.append({"servo": i, "angle": ang, "ok": ok})

    return jsonify({
        "success": True,
        "message": f"Da gui SERVO commands cho 6 servos",
        "target": {"x": x, "y": y, "z": z, "roll": roll, "gripper": gripper},
        "servo_angles": servo_angles,
        "results": results
    })


@app.route("/api/robot/scenario-from-xyz", methods=["POST"])
def api_robot_scenario_from_xyz():
    """
    Build scenario (joint angles) tu list XYZ waypoints.
    Body: {"waypoints": [[x, y, z, roll, gripper], ...], "elbow_up": bool}
    Returns: scenario (list of 6-servo steps) de import vao current_scenario.
    """
    data = request.get_json(silent=True) or {}
    waypoints = data.get("waypoints", None)
    if not waypoints or not isinstance(waypoints, list):
        return jsonify({"success": False, "message": "Can 'waypoints' (list of [x,y,z,roll,gripper])"}), 400
    elbow_up = bool(data.get("elbow_up", True))

    try:
        with robot_lock:
            steps = robot_kinematics.build_pick_place_steps(waypoints, robot_arm, elbow_up=elbow_up)
    except ValueError as e:
        return jsonify({"success": False, "message": str(e)}), 400

    return jsonify({
        "success": True,
        "message": f"Da build {len(steps)} steps tu {len(waypoints)} waypoints",
        "waypoints": waypoints,
        "steps": steps
    })


@app.route("/api/robot/joint-to-servo", methods=["POST"])
def api_robot_joint_to_servo():
    """Convert joint angles (geometric frame) -> servo angles (PWM)."""
    data = request.get_json(silent=True) or {}
    joint_angles = data.get("joint_angles", None)
    if not joint_angles or len(joint_angles) != 6:
        return jsonify({"success": False, "message": "Can 6 joint_angles"}), 400
    try:
        joint_angles = [float(a) for a in joint_angles]
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"joint_angles khong hop le: {e}"}), 400

    with robot_lock:
        servo_angles = robot_arm.joint_to_servo(joint_angles)

    return jsonify({
        "success": True,
        "joint_angles": joint_angles,
        "servo_angles": servo_angles
    })


@app.route("/api/robot/servo-to-joint", methods=["POST"])
def api_robot_servo_to_joint():
    """Convert servo angles (PWM) -> joint angles (geometric frame)."""
    data = request.get_json(silent=True) or {}
    servo_angles = data.get("servo_angles", None)
    if not servo_angles or len(servo_angles) != 6:
        return jsonify({"success": False, "message": "Can 6 servo_angles"}), 400
    try:
        servo_angles = [int(a) for a in servo_angles]
    except (TypeError, ValueError) as e:
        return jsonify({"success": False, "message": f"servo_angles khong hop le: {e}"}), 400

    with robot_lock:
        joint_angles = robot_arm.servo_to_joint(servo_angles)

    return jsonify({
        "success": True,
        "servo_angles": servo_angles,
        "joint_angles": [round(a, 2) for a in joint_angles]
    })


# ============================================================================
# MAIN
# ============================================================================
if __name__ == "__main__":
    print("=" * 60)
    print(" Robot Arm Server - UART + YOLOv8")
    print("=" * 60)
    print(f" Web UI:  http://localhost:{SERVER_PORT}/robot")
    print(f" Model:   {MODEL_PATH}")
    print(f" Classes: {CUBE_CLASSES}")
    print("=" * 60)

    # Auto-load scenarios.json nếu có (override default scenarios - backward compat)
    if os.path.exists(SCENARIO_FILE_DEFAULT):
        ok_load, msg_load, loaded = load_scenarios_from_disk(SCENARIO_FILE_DEFAULT)
        if ok_load and loaded:
            applied = apply_scenarios_dict(loaded)
            print(f"[Startup] {msg_load}")
            print(f"[Startup] Áp dụng: {applied}")
        else:
            print(f"[Startup] Bỏ qua scenarios.json: {msg_load}")
    else:
        print(f"[Startup] Không tìm thấy {SCENARIO_FILE_DEFAULT}, dùng default scenarios.")

    # Auto-load từ folder scenarios/ (ưu tiên hơn scenarios.json)
    if os.path.isdir(SCENARIOS_DIR_DEFAULT):
        ok_l, msg_l, files = list_scenario_files(SCENARIOS_DIR_DEFAULT)
        print(f"[Startup] Folder {SCENARIOS_DIR_DEFAULT}: {msg_l}")
        # Nạp mọi file hợp lệ vào bộ nhớ runtime. Dynamic AUTO cần đồng thời
        # có cả ba script gắp vùng và ba script thả màu, không chỉ file đầu tiên.
        loaded_phase_files = 0
        for item in files:
            ok_phase, _, phase_data = load_scenario_file(item["file"], SCENARIOS_DIR_DEFAULT)
            if not ok_phase or not isinstance(phase_data, dict):
                continue
            phase_target = phase_data.get("target_color")
            if is_scenario_target(phase_target) and is_current_zone_layout_scenario(phase_data):
                with scenarios_lock:
                    scenarios[phase_target] = [list(s) for s in (phase_data.get("steps") or [])]
                loaded_phase_files += 1
        if loaded_phase_files:
            print(f"[Startup] Đã nạp {loaded_phase_files} file scenario vào runtime")

        # FIX CACHE STALE: Sau khi nạp từ folder, clear mọi key 2-pha KHÔNG có file
        # tương ứng trên disk. Tránh trường hợp scenarios.json (legacy) hoặc cache
        # cũ "ghi đè" lên folder trống -> user xóa file vẫn thấy steps cũ khi restart.
        with scenarios_lock:
            existing_targets = set()
            for item in files:
                ok_phase, _, phase_data = load_scenario_file(item["file"], SCENARIOS_DIR_DEFAULT)
                if ok_phase and isinstance(phase_data, dict) and is_current_zone_layout_scenario(phase_data):
                    existing_targets.add(phase_data.get("target_color"))
            for key in list(scenarios.keys()):
                if key in CUBE_CLASSES:
                    # Legacy keys (red_cube/white_cube/yellow_cube) cũng clear nếu
                    # không có file nào trong folder ghi vào chúng (tránh scenarios.json cũ)
                    if key not in existing_targets:
                        scenarios[key] = []
                elif (key.startswith("zone") and key.endswith("_pick")) or key.startswith("place_"):
                    if key not in existing_targets:
                        scenarios[key] = []
        print(f"[Startup] Đã dọn cache cho các key 2-pha không có file trên disk")

        # Load file đầu tiên làm current scenario cho giao diện (nếu có)
        if files:
            first = files[0]
            ok_load2, msg_load2, data2 = load_scenario_file(first["file"], SCENARIOS_DIR_DEFAULT)
            if ok_load2 and isinstance(data2, dict):
                tc = data2.get("target_color")
                steps = data2.get("steps") or []
                if is_scenario_target(tc) and is_current_zone_layout_scenario(data2):
                    with scenarios_lock:
                        scenarios[tc] = [list(s) for s in steps]
                with current_scenario_lock:
                    current_scenario["file"] = first["file"]
                    current_scenario["name"] = data2.get("name") or first["name"]
                    current_scenario["target_color"] = tc
                    current_scenario["steps"] = [list(s) for s in steps]
                    current_scenario["created_at"] = data2.get("created_at")
                    current_scenario["updated_at"] = data2.get("updated_at")
                print(f"[Startup] Auto-loaded current scenario: {first['file']} "
                      f"(target={tc}, {len(steps)} steps)")
    else:
        print(f"[Startup] Folder {SCENARIOS_DIR_DEFAULT} chưa tồn tại - "
              f"sẽ được tạo tự động khi lưu kịch bản đầu tiên.")

    # Auto-load home.json nếu có (SETHOME sẽ được gửi xuống ESP32 khi kết nối UART)
    if os.path.exists(HOME_FILE_DEFAULT):
        ok_load, msg_load, home_loaded = load_home_from_disk(HOME_FILE_DEFAULT)
        if ok_load and home_loaded:
            _update_home_position(home_loaded["channels"], home_loaded["angles"],
                                  home_loaded["delay_ms"], mark_synced=False)
            print(f"[Startup] {msg_load}")
            print(f"[Startup] Home position: angles={home_loaded['angles']} delay_ms={home_loaded['delay_ms']}")
        else:
            print(f"[Startup] Bỏ qua {HOME_FILE_DEFAULT}: {msg_load}")
    else:
        print(f"[Startup] Không tìm thấy {HOME_FILE_DEFAULT}, dùng default home.")

    # Auto-load pca_map.json nếu có
    if os.path.exists(PCA_MAP_FILE_DEFAULT):
        ok_load, msg_load, map_loaded = load_pca_map_from_disk(PCA_MAP_FILE_DEFAULT)
        if ok_load and map_loaded:
            _update_pca_map(map_loaded, mark_synced=False)
            print(f"[Startup] {msg_load}")
            print(f"[Startup] PCA map: {map_loaded}")
        else:
            print(f"[Startup] Bỏ qua {PCA_MAP_FILE_DEFAULT}: {msg_load}")
    else:
        print(f"[Startup] Không tìm thấy {PCA_MAP_FILE_DEFAULT}, dùng default map {pca_map}.")

    # Khởi động camera thread
    cam_thread = threading.Thread(target=camera_thread, daemon=True)
    cam_thread.start()
    time.sleep(2)

    # Khởi động background detection loop (cập nhật cache bbox mỗi ~1s)
    det_thread = threading.Thread(target=detection_loop, daemon=True)
    det_thread.start()

    print(f"\nAvailable serial ports:")
    for p in list_serial_ports():
        print(f"  - {p['device']}: {p['description']}")

    print(f"\nOpen http://localhost:{SERVER_PORT}/robot in browser.")
    print("Select COM port in web UI to connect ESP32.\n")

    try:
        app.run(host=PYTHON_SERVER_IP, port=SERVER_PORT, debug=False, use_reloader=False, threaded=True)
    except KeyboardInterrupt:
        if serial_conn:
            serial_conn.disconnect()
