"""Camera-to-belt-to-robot coordinates for dynamic pick planning.

The camera never commands joints directly.  It estimates a point on the belt
plane in millimetres and transforms that point into the robot frame.  A
calibration must be explicitly enabled before the result may be used for
motion.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np


@dataclass
class WorkspaceCalibration:
    config: Dict[str, Any]
    path: Path

    @classmethod
    def load(cls, path: str = "workspace_calibration.json") -> "WorkspaceCalibration":
        file_path = Path(path)
        with file_path.open("r", encoding="utf-8") as handle:
            config = json.load(handle)
        return cls(config=config, path=file_path)

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", False))

    @property
    def calibrated(self) -> bool:
        return self._matrix("camera_to_belt_homography") is not None and \
            (self._robot_corners() is not None or self._matrix("belt_to_robot_transform") is not None)

    @property
    def ready(self) -> bool:
        """True only when a valid calibration is explicitly authorised for motion."""
        return self.enabled and self.calibrated and self.pick_height_ready

    @property
    def pick_height_ready(self) -> bool:
        """A real-cell taught grasp height is mandatory for dynamic motion."""
        try:
            # np.isfinite returns numpy.bool_, which Flask cannot JSON encode.
            return bool(np.isfinite(float(self.config.get("motion", {}).get("pick_z_mm"))))
        except (TypeError, ValueError):
            return False

    def _matrix(self, key: str) -> Optional[np.ndarray]:
        raw = self.config.get(key)
        if not isinstance(raw, list):
            return None
        try:
            matrix = np.asarray(raw, dtype=np.float64)
        except (TypeError, ValueError):
            return None
        return matrix if matrix.shape == (3, 3) else None

    def pixel_to_belt(self, u: float, v: float) -> Tuple[float, float]:
        matrix = self._matrix("camera_to_belt_homography")
        if matrix is None:
            raise ValueError("camera_to_belt_homography is not calibrated")
        point = np.array([[[float(u), float(v)]]], dtype=np.float32)
        mapped = cv2.perspectiveTransform(point, matrix.astype(np.float32))[0, 0]
        return float(mapped[0]), float(mapped[1])

    def save(self) -> None:
        self.path.write_text(json.dumps(self.config, indent=2, ensure_ascii=False) + "\n",
                             encoding="utf-8")

    def belt_to_robot(self, xb: float, yb: float) -> Tuple[float, float]:
        corners = self._robot_corners()
        if corners is not None:
            zone = self.config.get("pick_zone_belt_mm", {})
            try:
                x0, x1 = float(zone["x_min"]), float(zone["x_max"])
                y0, y1 = float(zone["y_min"]), float(zone["y_max"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("pick_zone_belt_mm is required for corner interpolation") from exc
            if x1 <= x0 or y1 <= y0:
                raise ValueError("invalid pick_zone_belt_mm")
            # Bilinear interpolation inside the taught robot quadrilateral.
            # P0, PX, PXY, PY correspond to (0,0), (1,0), (1,1), (0,1).
            s = float(np.clip((xb - x0) / (x1 - x0), 0.0, 1.0))
            t = float(np.clip((yb - y0) / (y1 - y0), 0.0, 1.0))
            p0, px, pxy, py = corners
            target = ((1 - s) * (1 - t) * p0 + s * (1 - t) * px +
                      s * t * pxy + (1 - s) * t * py)
            return float(target[0]), float(target[1])
        matrix = self._matrix("belt_to_robot_transform")
        if matrix is None:
            raise ValueError("belt_to_robot_transform is not calibrated")
        mapped = matrix @ np.array([float(xb), float(yb), 1.0])
        if abs(mapped[2]) < 1e-9:
            raise ValueError("invalid belt_to_robot_transform")
        return float(mapped[0] / mapped[2]), float(mapped[1] / mapped[2])

    def _robot_corners(self) -> Optional[np.ndarray]:
        raw = self.config.get("robot_corner_points")
        if not isinstance(raw, list):
            return None
        try:
            corners = np.asarray(raw, dtype=np.float64)
        except (TypeError, ValueError):
            return None
        return corners if corners.shape == (4, 2) else None

    def localize_box(self, box: Dict[str, Any]) -> Dict[str, float]:
        u = (float(box["x1"]) + float(box["x2"])) / 2.0
        v = (float(box["y1"]) + float(box["y2"])) / 2.0
        xb, yb = self.pixel_to_belt(u, v)
        xr, yr = self.belt_to_robot(xb, yb)
        return {
            "pixel_u": round(u, 2), "pixel_v": round(v, 2),
            "belt_x_mm": round(xb, 2), "belt_y_mm": round(yb, 2),
            "robot_x_mm": round(xr, 2), "robot_y_mm": round(yr, 2),
        }

    def validate_pick(self, point: Dict[str, float]) -> Tuple[bool, str, float]:
        """Return (allowed, reason, normalized_position_uncertainty)."""
        zone = self.config.get("pick_zone_belt_mm", {})
        margin = float(self.config.get("safe_edge_margin_mm", 0.0))
        xb, yb = point["belt_x_mm"], point["belt_y_mm"]
        required = ("x_min", "x_max", "y_min", "y_max")
        if not all(key in zone for key in required):
            return False, "pick zone is not configured", 1.0
        if not (float(zone["x_min"]) <= xb <= float(zone["x_max"])):
            return False, "object is outside the longitudinal pick zone", 1.0
        if not (float(zone["y_min"]) + margin <= yb <= float(zone["y_max"]) - margin):
            return False, "object is too close to a belt edge", 1.0
        uncertainty = float(self.config.get("position_uncertainty_mm", 99.0))
        max_uncertainty = max(1.0, float(self.config.get("max_position_uncertainty_mm", 10.0)))
        return True, "ok", float(np.clip(uncertainty / max_uncertainty, 0.0, 1.0))

    def build_pick_waypoints(self, point: Dict[str, float], class_name: str):
        """Create approach/pick/lift/place waypoints in the robot frame."""
        motion = self.config.get("motion", {})
        xr, yr = point["robot_x_mm"], point["robot_y_mm"]
        if not self.pick_height_ready:
            raise ValueError("pick_z_mm has not been taught; move to grasp height and press Ghi Z gắp")
        pick_z = float(motion["pick_z_mm"])
        approach_z = pick_z + float(motion.get("approach_height_mm", 60.0))
        lift_z = pick_z + float(motion.get("lift_height_mm", 90.0))
        roll = float(motion.get("roll_deg", 0.0))
        gripper_open = float(motion.get("gripper_open", 30.0))
        gripper_closed = float(motion.get("gripper_closed", 90.0))
        bins = self.config.get("place_bins_robot_mm", {})
        place = bins.get(class_name) or bins.get("default")
        if not isinstance(place, dict):
            raise ValueError(f"no place bin configured for {class_name}")
        px, py = float(place["x"]), float(place["y"])
        pz = float(place.get("z", pick_z))
        place_approach_z = pz + float(motion.get("place_approach_height_mm", 70.0))
        home = motion.get("home_robot_mm", {"x": 200.0, "y": 0.0, "z": 220.0})
        return [
            (xr, yr, approach_z, roll, gripper_open),
            (xr, yr, pick_z, roll, gripper_open),
            (xr, yr, pick_z, roll, gripper_closed),
            (xr, yr, lift_z, roll, gripper_closed),
            (px, py, place_approach_z, roll, gripper_closed),
            (px, py, pz, roll, gripper_closed),
            (px, py, pz, roll, gripper_open),
            (px, py, place_approach_z, roll, gripper_open),
            (float(home["x"]), float(home["y"]), float(home["z"]), roll, gripper_open),
        ]
