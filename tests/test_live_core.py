import numpy as np

from tools import live_core as lc
from vision.detector import Detection


def test_padded_crop_clamps_to_frame():
    frame = np.zeros((100, 200, 3), np.uint8)
    d = Detection("box", 0.9, cx=195, cy=5, w=40, h=40)
    assert lc.padded_crop(frame, d).shape[:2] == (31, 31)   # y 0..31, x 169..200
    d = Detection("box", 0.9, cx=100, cy=50, w=20, h=20)
    assert lc.padded_crop(frame, d).shape[:2] == (26, 26)


def test_conf_helpers():
    assert lc.clamp_conf(0.01) == 0.05 and lc.clamp_conf(2) == 0.95 and lc.clamp_conf(0.3) == 0.3
    assert lc.conf_color(0.9) != lc.conf_color(0.5) != lc.conf_color(0.1)
    assert lc.parse_resolution("1280x720") == (1280, 720)


def test_zone_text():
    z = {"HN": "A"}
    assert lc.zone_text("P001|HN", z) == ("P001", "HN", "A")
    assert lc.zone_text("P001|XX", z) == ("P001", "XX", None)
    assert lc.zone_text("garbage", z) is None


def test_settings_roundtrip_and_defaults(tmp_path):
    p = str(tmp_path / "s.json")
    assert lc.load_settings(p) == lc.DEFAULT_SETTINGS
    lc.save_settings(p, {"conf": 0.5, "bogus": 1})
    s = lc.load_settings(p)
    assert s["conf"] == 0.5 and "bogus" not in s


def test_save_raw_unique_names(tmp_path):
    f = np.zeros((8, 8, 3), np.uint8)
    a, b = lc.save_raw(f, str(tmp_path), now=1.000), lc.save_raw(f, str(tmp_path), now=1.001)
    assert a != b and a.endswith("live_1000.jpg") and (tmp_path / "box").is_dir()


def test_draw_mirror_does_not_modify_input_and_marks_box():
    f = np.zeros((100, 200, 3), np.uint8)
    d = Detection("box", 0.9, cx=20, cy=50, w=20, h=20)
    out = lc.draw(f, [d], ["P1|HN"], mirror=True, hud="x")
    assert f.sum() == 0 and out.shape == f.shape
    assert out[:, 150:].sum() > 0     # box mirrored to the right side (200-20 = 180)


def test_frame_source_folder(tmp_path):
    import cv2
    cv2.imwrite(str(tmp_path / "a.jpg"), np.full((20, 30, 3), 200, np.uint8))
    src = lc.FrameSource()
    assert src.start("folder", str(tmp_path))
    import time
    for _ in range(50):
        seq, f = src.latest()
        if f is not None:
            break
        time.sleep(0.02)
    src.stop()
    assert f is not None and f.shape[:2] == (20, 30)
    assert not lc.FrameSource().start("folder", str(tmp_path / "nope"))


def test_probe_cameras_restores_log_level_and_honors_skip_indices(monkeypatch):
    import cv2
    import pytest

    logging_mod = cv2.utils.logging
    original_level = logging_mod.getLogLevel()
    probed = []

    class _FakeCap:
        def __init__(self, idx, *_args):
            self.idx = idx
            probed.append(idx)

        def isOpened(self):
            return self.idx == 2

        def get(self, prop):
            return 640 if prop == cv2.CAP_PROP_FRAME_WIDTH else 480

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", _FakeCap)
    try:
        found = lc.probe_cameras(max_index=4, skip_indices=(1,))
        assert found == [(2, "640x480")]
        assert 1 not in probed
        assert probed == [0, 2, 3]
        assert logging_mod.getLogLevel() == original_level

        def _boom(*_args):
            raise RuntimeError("boom")

        monkeypatch.setattr(cv2, "VideoCapture", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            lc.probe_cameras(max_index=2)
        assert logging_mod.getLogLevel() == original_level
    finally:
        logging_mod.setLogLevel(original_level)


def test_probe_camera_capabilities_and_framesource_metrics(monkeypatch):
    import cv2
    import time

    logging_mod = cv2.utils.logging
    original_level = logging_mod.getLogLevel()
    fourcc_mjpg = cv2.VideoWriter_fourcc(*"MJPG")
    fourcc_yuy2 = cv2.VideoWriter_fourcc(*"YUY2")
    frame_stub = np.zeros((16, 16, 3), dtype=np.uint8)

    class _CapWithModes:
        def __init__(self, idx, _flag=None):
            self.idx = idx
            self.w = 640
            self.h = 480
            self.fps = 30.0
            self.fourcc = fourcc_yuy2

        def isOpened(self):
            return self.idx == 0

        def set(self, prop, value):
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                # Clamp to 1280x720 max to simulate negotiated != requested
                self.w = min(int(value), 1280)
            elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                self.h = min(int(value), 720)
            elif prop == cv2.CAP_PROP_FPS:
                self.fps = min(float(value), 30.0)
            elif prop == cv2.CAP_PROP_FOURCC:
                self.fourcc = int(value) if int(value) in (fourcc_mjpg, fourcc_yuy2) else fourcc_yuy2
            return True

        def get(self, prop):
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                return self.w
            if prop == cv2.CAP_PROP_FRAME_HEIGHT:
                return self.h
            if prop == cv2.CAP_PROP_FPS:
                return self.fps
            if prop == cv2.CAP_PROP_FOURCC:
                return self.fourcc
            return 0

        def read(self):
            time.sleep(0.005)
            return True, frame_stub

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", _CapWithModes)
    try:
        caps = lc.probe_camera_capabilities(
            max_index=3,
            skip_indices=(1,),
            candidate_modes=((640, 480, 30), (1920, 1080, 60)),
            candidate_fourccs=("MJPG", "YUY2"),
            backends=[("dshow", 0)],
        )
        assert len(caps) == 1
        c = caps[0]
        assert c["index"] == 0 and c["backend"] == "dshow"
        assert c["default"]["width"] == 640 and c["default"]["fourcc"] == "YUY2"
        # Requested 1920x1080@60 negotiated down to 1280x720@30
        assert any(
            pr["requested"] and pr["requested"]["width"] == 1920
            and pr["negotiated"]["width"] == 1280 and pr["negotiated"]["fps"] == 30.0
            for pr in c["probe_results"]
        )
        assert logging_mod.getLogLevel() == original_level

        src = lc.FrameSource()
        try:
            assert src.start("cam", 0, width=1920, height=1080, fps=60, fourcc="MJPG", backend="dshow")
            time.sleep(0.05)
            m = src.metrics()
        finally:
            src.stop()
        assert m["requested"]["width"] == 1920 and m["requested"]["fourcc"] == "MJPG"
        assert m["negotiated"]["width"] == 1280 and m["negotiated"]["fourcc"] == "MJPG"
        assert m["measured"]["frames_captured"] >= 1
    finally:
        logging_mod.setLogLevel(original_level)

