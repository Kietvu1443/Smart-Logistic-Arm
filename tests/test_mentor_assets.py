"""Kiểm tra snapshot mentor offline; không import controller hoặc mở serial."""
import hashlib
import json
import re
from pathlib import Path

import pytest


BASE = Path(__file__).resolve().parents[1] / "hardware" / "mentor"
ORIGINAL = BASE / "original"
SCENARIOS = sorted((ORIGINAL / "mentor" / "scenarios").glob("*.json"))


def test_snapshot_integrity():
    manifest = json.loads((BASE / "provenance.json").read_text(encoding="utf-8"))
    recorded = set()
    for entry in manifest["files"]:
        path = BASE / entry["snapshot_path"]
        assert path.resolve().is_relative_to(ORIGINAL.resolve())
        assert path not in recorded
        recorded.add(path)
        data = path.read_bytes()
        assert len(data) == entry["bytes"]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
        assert entry["source_path"] and entry["ownership"] and entry["license"]
        assert entry["local_changes"] == "none; byte-for-byte snapshot"
    assert recorded == {path for path in ORIGINAL.rglob("*") if path.is_file()}
    assert len(SCENARIOS) == 8


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda path: path.stem)
def test_saved_scenario_limits_and_wire_length(path):
    scenario = json.loads(path.read_text(encoding="utf-8"))
    limits = json.loads((ORIGINAL / "mentor/servo_limits.json").read_text())["limits"]
    profile = json.loads((BASE / "profiles/phase1-staging.json").read_text())
    steps = scenario["steps"]
    assert 1 <= len(steps) <= profile["serial_reference"]["max_steps"]
    for step in steps:
        assert len(step) == 6
        for joint, angle in enumerate(step):
            # Firmware uses toInt(): freeze only integer angles, without truncation.
            assert type(angle) is int
            assert limits[str(joint)]["min"] <= angle <= limits[str(joint)]["max"]
    payload = "|".join(",".join(str(angle) for angle in step) for step in steps)
    for prefix in ("RUN:", "RUNHOLD:"):
        assert len((prefix + payload).encode("ascii")) <= profile["serial_reference"]["max_command_bytes_before_newline"]


def test_mapping_candidates_and_uncommissioned_profile():
    profile = json.loads((BASE / "profiles/phase1-staging.json").read_text())
    disk = json.loads((ORIGINAL / "mentor/pca_map.json").read_text())["channels"]
    sketch = (ORIGINAL / "mentor/robot_teaching_web/robot_teaching_web.ino").read_text(encoding="utf-8")
    firmware = [int(value) for value in re.search(r"pcaChannel\[SERVO_COUNT\]\s*=\s*\{([^}]+)\}", sketch)[1].split(",")]
    assert profile["mapping"]["disk_candidate"] == disk
    assert profile["mapping"]["firmware_default_candidate"] == firmware
    assert disk != firmware
    for channels in (disk, firmware):
        assert len(channels) == len(set(channels)) == 6
        assert all(type(channel) is int and 0 <= channel < 16 for channel in channels)
    assert profile["deployment_enabled"] is False
    assert profile["phase2_approved"] is False
    assert profile["mapping"]["commissioned_channels"] is None
    assert profile["home_commissioned"] is False
    assert profile["lifting_limit_kg"] is None
    assert profile["serial_reference"]["port"] is None
    assert set(profile["destinations"]) == {"A", "B", "C", "REJECT"}
    assert all(value is None for value in profile["destinations"].values())
    assert BASE / profile["selected_pickup"]["script"] in SCENARIOS
    assert profile["selected_pickup"]["band"] == 5
    assert profile["selected_pickup"]["commissioned"] is False
    assert profile["selected_pickup"]["verified_pickup_footprint"] is None
    assert re.search(r"#define MAX_STEPS\s+30", sketch)
    assert "_serialBuf.length() > 600" in sketch
    home = json.loads((ORIGINAL / "mentor/home.json").read_text())
    limits = json.loads((ORIGINAL / "mentor/servo_limits.json").read_text())["limits"]
    assert len(home["angles"]) == 6
    assert all(limits[str(i)]["min"] <= angle <= limits[str(i)]["max"] for i, angle in enumerate(home["angles"]))


def test_hx711_final_decision_matches_frozen_bench():
    hx = json.loads((BASE / "profiles/phase1-staging.json").read_text())["hx711"]
    ini = (ORIGINAL / "kilo/hx711_test/platformio.ini").read_text()
    s3 = ini.split("[env:esp32-s3-devkitc-1]", 1)[1]
    for flag in ("-DHX711_DT_PIN=15", "-DHX711_SCK_PIN=16", "-DCALIBRATION_FACTOR=99.7130f"):
        assert flag in s3
    assert (hx["controller"], hx["dt_gpio"], hx["sck_gpio"], hx["calibration_factor"]) == ("same_esp32_s3", 15, 16, 99.7130)
    assert (hx["gain"], hx["channel"], hx["measurement_unit"], hx["kg_per_gram"]) == (128, "A", "g", 0.001)
    assert hx["implemented"] is False
    header = (ORIGINAL / "third_party/HX711/src/HX711.h").read_text()
    assert "byte gain = 128" in header
    assert "version=0.7.5" in (ORIGINAL / "third_party/HX711/library.properties").read_text()
