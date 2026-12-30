"""Camera YOLO của HMI 2.0: tiến trình thật với hình vẽ sẵn, và một lần thử mô hình thật trên ảnh có sẵn."""
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))
import camera_setting
import eye as hmi2_eye
import yolo_worker

FAKE = [sys.executable, str(Path(__file__).with_name("hmi2_fake_yolo.py"))]


@pytest.fixture
def look(tmp_path):
    made = []

    def make(**world):
        (tmp_path / "world.json").write_text(json.dumps(world), encoding="utf-8")
        if not made:
            made.append(hmi2_eye.Eye(FAKE + [str(tmp_path / "world.json")]))
            made[0].start()
        return made[0]
    yield make
    for each in made:
        each.stop()


def until(check, timeout=20):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "hết thời gian chờ"
        time.sleep(0.02)


def test_boxes_come_through_the_worker_process(look):
    eye = look(boxes=[[640, 360, 200, 200]])
    until(lambda: eye.latest())
    shot = eye.latest()
    assert shot["size"] == [1280, 720] and eye.jpeg.startswith(b"\xff\xd8")
    assert shot["boxes"][0][:4] == pytest.approx([640, 360, 200, 200], abs=2)
    look(boxes=[])
    until(lambda: eye.latest()["boxes"] == [])
    assert eye.latest()["number"] > shot["number"]


@pytest.mark.parametrize("mode, why", [("none", "VID_4A54 PID_5233"), ("busy", "Không mở được"), ("crash", "dừng đột ngột"), ("model", "best_v2.pt")])
def test_camera_problems_are_named(look, mode, why):
    eye = look(mode=mode)
    until(lambda: not eye.process)
    assert why in eye.error and eye.latest() is None


def test_frozen_and_unwatched_camera_is_closed(look, monkeypatch):
    monkeypatch.setattr(hmi2_eye, "FROZEN_S", 0.5)
    monkeypatch.setattr(hmi2_eye, "CLOSE_S", 0.3)
    eye = look(boxes=[])
    until(lambda: eye.latest())
    look(mode="freeze")
    until(lambda: eye.latest() is None and not eye.process)
    assert "không phản hồi" in eye.error
    monkeypatch.setattr(hmi2_eye, "UNWATCHED_S", 0.3)
    look(boxes=[])
    eye.start()
    until(lambda: not eye.process)
    assert eye.error == ""


def test_two_cameras_are_kept_apart_by_usb_id(tmp_path):
    assert camera_setting.load() == "vid_1bcf&pid_0d1a" and camera_setting.load(key="yolo_camera") == "vid_4a54&pid_5233"
    file = tmp_path / "camera.json"
    file.write_text(camera_setting.FILE.read_text(encoding="utf-8"), encoding="utf-8")
    camera_setting.save("vid_1111&pid_2222", file)
    assert camera_setting.load(file) == "vid_1111&pid_2222" and camera_setting.load(file, "yolo_camera") == "vid_4a54&pid_5233"


def test_worker_never_falls_back_to_another_webcam(monkeypatch):
    sent = []
    monkeypatch.setattr(camera_setting, "plugged", lambda: {"vid_1bcf&pid_0d1a": 0})
    monkeypatch.setattr(yolo_worker, "send", lambda out, info, jpeg=b"": sent.append(info))
    monkeypatch.setattr(yolo_worker, "open_camera", lambda *a: pytest.fail("không được mở camera khác"))
    monkeypatch.setattr(sys, "stdout", type("Out", (), {"buffer": None})())
    yolo_worker.main()
    assert sent == [{"error": "none"}]


def test_real_model_finds_boxes_in_saved_photos():
    """Chỉ chạy khi có mô hình và ảnh (không nằm trong git). Không nói gì về độ đúng với camera thật."""
    root = next((r for r in (yolo_worker.ROOT, *yolo_worker.ROOT.parents) if (r / "models" / "best_v2.pt").exists()), None)
    photos = sorted((root / "dataset" / "raw" / "box").glob("*.jpg"))[:200:20] if root else []
    if not photos:
        pytest.skip("không có mô hình hoặc ảnh trên máy này")
    import cv2
    detect = yolo_worker.detector(root / "models" / "best_v2.pt")
    found = [detect(cv2.imread(str(p))) for p in photos]
    assert all(len(box) == 5 and box[2] > 0 for boxes in found for box in boxes)
    assert sum(bool(boxes) for boxes in found) >= len(photos) * 0.8
