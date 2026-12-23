"""Đọc nhãn ngắn trên khung hình lớn."""
import cv2
import numpy as np
import pytest

from tests.hmi2_fake_board import FakeBoard  # noqa: F401  thêm thư mục hmi2 vào sys.path

import camera_worker
import qr_blur
import qr_reader

HOST = "kiloarm.qd.je"


def label(text, module, blur, size=(2560, 1440), at=(900, 500)):
    frame = np.full((size[1], size[0]), 120, np.uint8)
    code = cv2.copyMakeBorder(cv2.QRCodeEncoder_create().encode(text), 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    code = cv2.resize(code, None, fx=module, fy=module, interpolation=cv2.INTER_NEAREST)
    frame[at[1]:at[1] + code.shape[0], at[0]:at[0] + code.shape[1]] = np.where(code > 0, 210, 50)
    frame = cv2.GaussianBlur(frame, (0, 0), blur * module)
    return np.clip(frame + np.random.default_rng(1).normal(0, 3, frame.shape), 0, 255).astype(np.uint8)


def test_blurred_small_label_is_read_with_its_place():
    text, corners, _ = qr_reader.read(label("P001|HN", 3, 0.42), HOST)
    assert text == "P001|HN"
    # 21 ô, viền 2 ô của OpenCV và 4 ô thêm mỗi bên: tâm ở ô 16,5
    assert np.allclose(corners.mean(0), (900 + 16.5 * 3, 500 + 16.5 * 3), atol=4)


def test_hopeless_blur_is_not_guessed():
    assert qr_reader.read(label("P001|HN", 4, 1.0), HOST)[0] == ""
    assert qr_reader.read(np.full((1440, 2560), 90, np.uint8), HOST) == ("", None, "")


def test_blurred_label_with_a_covered_centre_is_read():
    """Như nhãn thật đã chụp: 37 ô, 7 điểm ảnh mỗi ô, mờ nửa ô, mức sửa lỗi H, có hình che ở giữa."""
    text, params = "https://example.test/p/ABCD-0123456789AB", cv2.QRCodeEncoder_Params()
    params.correction_level, params.version = cv2.QRCodeEncoder_CORRECT_LEVEL_H, 5
    code = cv2.QRCodeEncoder_create(params).encode(text)[2:-2, 2:-2]  # bỏ viền 2 ô của OpenCV
    assert code.shape == (37, 37)
    code[15:22, 15:22] = 255
    code = cv2.resize(cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255), None, fx=7, fy=7, interpolation=cv2.INTER_NEAREST)
    frame = np.full((1440, 2560), 120, np.uint8)
    turn = cv2.getRotationMatrix2D((157, 157), 9, 1)
    turn[:, 2] += (1100, 500)
    cv2.warpAffine(np.where(code > 0, 210, 50).astype(np.uint8), turn, (2560, 1440), frame, borderMode=cv2.BORDER_TRANSPARENT)
    frame = cv2.GaussianBlur(frame, (0, 0), 0.55 * 7)
    frame = np.clip(frame + np.random.default_rng(1).normal(0, 2, frame.shape), 0, 255).astype(np.uint8)
    assert qr_reader.read(frame, HOST)[0] == ""
    got, corners, modules, _ = qr_blur.read(frame, 99)
    assert (got, modules) == (text, 37)
    assert np.allclose(corners.mean(0), (1257, 657), atol=4)


def test_blur_reader_does_not_guess():
    noise = np.random.default_rng(2).normal(120, 40, (1440, 2560)).clip(0, 255).astype(np.uint8)
    assert qr_blur.read(noise, 99)[0] == "" and qr_blur.read(np.full((1440, 2560), 90, np.uint8))[0] == ""


def test_our_label_wins_over_another_code_in_view():
    frame = label("cart 2", 8, 0.2, at=(200, 100))
    ours = label("P007|DN", 6, 0.3, at=(1500, 800))
    frame[700:1200, 1400:1900] = ours[700:1200, 1400:1900]
    assert qr_reader.read(frame, HOST)[0] == "P007|DN"
    assert qr_reader.read(label("cart 2", 8, 0.2), HOST)[0] == "cart 2"  # để trang báo "mã lạ"


@pytest.mark.parametrize("text, good", [("P001|HN", True), ("H001|XX", True), ("P001|hn", False), ("P001", False),
                                        ("P001|HN|1", False), ("cart 2", False), (f"https://{HOST}/p/PKG-0123456789AB", True)])
def test_format(text, good):
    assert qr_reader.ours(text, HOST) is good


def test_two_equal_reads_are_needed():
    agreement = qr_reader.Agreement()
    assert [agreement.add(t) for t in ("P001|HN", "P002|HN", "", "P001|HN")] == [False, False, False, True]
    assert not any(agreement.add("") for _ in range(qr_reader.KEEP))
    assert not agreement.add("P001|HN")  # lần đọc cũ đã quá xa


class FakeCapture:
    def __init__(self, light, supported=True):
        self.light, self.supported, self.step, self.auto = light, supported, None, False

    def set(self, key, value):
        if key == cv2.CAP_PROP_AUTO_EXPOSURE:
            self.auto = True
            return True
        if self.supported:
            self.step, self.auto = value, False
        return self.supported

    def level(self):
        return 140 if self.auto else min(255, self.light * 2.0 ** (self.step + 5))


@pytest.mark.parametrize("light, step", [(48, -5), (25, -4), (300, -7), (10, None)])
def test_exposure_is_the_shortest_that_is_bright_enough(light, step):
    capture = FakeCapture(light)
    exposure = camera_worker.Exposure(capture)
    for _ in range(100):
        exposure.look(capture.level())
    assert capture.auto is (step is None)
    assert step is None or capture.step == step
    exposure.auto()
    assert capture.auto


def test_a_hand_over_the_lens_does_not_leave_exposure_on_auto():
    capture = FakeCapture(48)
    exposure = camera_worker.Exposure(capture)
    for _ in range(12):
        exposure.look(3)
    assert not capture.auto
    for _ in range(60):
        exposure.look(3)
    assert capture.auto
    for _ in range(exposure.RETRY + 20):
        exposure.look(capture.level())
    assert not capture.auto and capture.step == -5


def test_exposure_stays_auto_when_the_driver_refuses():
    capture = FakeCapture(50, supported=False)
    exposure = camera_worker.Exposure(capture)
    for _ in range(50):
        exposure.look(20)
    assert capture.auto
