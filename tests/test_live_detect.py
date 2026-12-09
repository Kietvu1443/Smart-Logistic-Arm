import numpy as np

from tools.live_detect import padded_crop, parse_cam
from vision.detector import Detection


def test_parse_cam(tmp_path):
    assert parse_cam("0") == ("cam", 0)
    assert parse_cam(str(tmp_path)) == ("folder", str(tmp_path))
    assert parse_cam("clip.mp4") == ("file", "clip.mp4")


def test_padded_crop_clamps_to_frame():
    frame = np.zeros((100, 200, 3), np.uint8)
    d = Detection("box", 0.9, cx=195, cy=5, w=40, h=40)
    assert padded_crop(frame, d).shape[:2] == (31, 31)   # y 0..31, x 169..200
    d = Detection("box", 0.9, cx=100, cy=50, w=20, h=20)
    assert padded_crop(frame, d).shape[:2] == (26, 26)
