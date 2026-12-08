import datetime
import os

import cv2
import numpy as np
from tools import capture_core as cc


def noisy():
    return np.random.default_rng(0).integers(0, 255, (480, 640, 3), dtype=np.uint8)


def test_blur_score_sharp_vs_blurred():
    sharp = noisy()
    assert cc.blur_score(sharp) > cc.blur_score(cv2.GaussianBlur(sharp, (31, 31), 0)) * 10
    assert cc.blur_score(np.full((100, 100, 3), 128, np.uint8)) == 0


def test_motion():
    a = np.zeros((480, 640, 3), np.uint8)
    b = a.copy()
    b[100:400, 100:500] = 255
    assert cc.has_motion(a, b, 4.0)
    assert not cc.has_motion(a, a.copy(), 4.0)
    assert not cc.has_motion(None, a, 4.0)


def test_center_crop():
    assert cc.center_crop(np.zeros((720, 1280, 3), np.uint8)).shape[:2] == (640, 640)
    assert cc.center_crop(np.zeros((480, 640, 3), np.uint8)).shape[:2] == (480, 480)


def test_filename_never_overwrites(tmp_path):
    now = datetime.datetime(2026, 1, 2, 3, 4, 5, 678000)
    p1 = cc.make_path(str(tmp_path), "box", now)
    assert os.path.basename(p1) == "box_20260102_030405_678.jpg"
    open(p1, "wb").close()
    p2 = cc.make_path(str(tmp_path), "box", now)
    assert p2 != p1 and p2.endswith("_1.jpg")


def test_save_count_undo(tmp_path):
    s = cc.Saver(str(tmp_path))
    assert cc.count_images(str(tmp_path)) == {l: 0 for l in cc.LABELS}
    p1 = s.save(noisy(), "bag")
    p2 = s.save(noisy(), "bag")
    s.save(noisy(), "box")
    assert cv2.imread(p1).shape[:2] == (480, 640)   # mặc định: cả khung hình
    assert cc.count_images(str(tmp_path))["bag"] == 2
    assert s.undo_last().endswith(".jpg")      # box
    assert s.undo_last() == p2 and not os.path.exists(p2)
    assert s.undo_last() == p1
    assert s.undo_last() is None


def test_save_square_crop_option(tmp_path):
    p = cc.Saver(str(tmp_path)).save(noisy(), "box", crop=True)
    assert cv2.imread(p).shape[:2] == (480, 480)


def test_target():
    assert cc.parse_target("50") == 50
    assert cc.parse_target("") == 0 and cc.parse_target("abc") == 0 and cc.parse_target("-3") == 0
    assert cc.target_reached(50, 50) and cc.target_reached(51, 50)
    assert not cc.target_reached(49, 50)
    assert not cc.target_reached(10**6, 0)   # 0 = không giới hạn


def test_new_setting_defaults():
    assert cc.DEFAULT_SETTINGS["target"] == 50
    assert cc.DEFAULT_SETTINGS["square_crop"] is False
    assert cc.DEFAULT_SETTINGS["manual_skip_blur"] is False


def test_settings_roundtrip(tmp_path):
    f = str(tmp_path / "s.json")
    assert cc.load_settings(f) == cc.DEFAULT_SETTINGS
    cc.save_settings(f, {**cc.DEFAULT_SETTINGS, "label": "bag", "junk": 1})
    s = cc.load_settings(f)
    assert s["label"] == "bag" and "junk" not in s
