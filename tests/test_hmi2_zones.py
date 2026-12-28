"""Zone băng, hình dạng kiện và kiểm tra bài của luồng tự động: chỉ là tính toán, không cần bo mạch."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))
import zones

SIZE = (1000, 1000)
LEFT = {"name": "Zone 1", "points": [[0, 0], [.5, 0], [.5, 1], [0, 1]]}
RIGHT = {"name": "Zone 2", "points": [[.5, 0], [1, 0], [1, 1], [.5, 1]]}
CONFIG = {"zones": [LEFT, RIGHT], "belt_axis": "x", "square_max": 1.15, "rect_min": 1.35, "min_share": 60, "only_shape": "",
          "pick": {"Zone 1": {"vuong": "gắp 1"}, "Zone 2": {"doc": "gắp 2"}}}


def test_share_of_a_box_across_two_zones():
    assert zones.shares([500, 500, 100, 100], SIZE, [LEFT, RIGHT]) == {"Zone 1": 50, "Zone 2": 50}
    assert zones.shares([460, 500, 100, 100], SIZE, [LEFT, RIGHT]) == {"Zone 1": 90, "Zone 2": 10}
    assert zones.shares([100, 500, 100, 100], SIZE, [LEFT]) == {"Zone 1": 100}
    assert zones.shares([900, 500, 100, 100], SIZE, [LEFT]) == {"Zone 1": 0}


@pytest.mark.parametrize("turn", [1, -1])
def test_slanted_zone_drawn_in_either_direction(turn):
    diamond = {"name": "Z", "points": [[.5, .4], [.6, .5], [.5, .6], [.4, .5]][::turn]}
    assert zones.convex(diamond["points"])
    assert zones.shares([500, 500, 200, 200], SIZE, [diamond]) == {"Z": 50}
    assert zones.overlap(diamond["points"], LEFT["points"]) == pytest.approx(0.01)
    assert zones.overlap(LEFT["points"], RIGHT["points"]) == 0


def test_crossed_or_dented_zones_are_not_convex():
    assert not zones.convex([[0, 0], [1, 1], [1, 0], [0, 1]])
    assert not zones.convex([[0, 0], [1, 0], [.2, .2], [0, 1]])


@pytest.mark.parametrize("w, h, axis, shape", [
    (100, 100, "x", "vuong"), (115, 100, "x", "vuong"), (100, 115, "y", "vuong"), (120, 100, "x", ""), (100, 134, "x", ""),
    (135, 100, "x", "doc"), (100, 135, "x", "ngang"), (200, 100, "y", "ngang"), (100, 200, "y", "doc"), (0, 10, "x", "")])
def test_shape_from_the_sides(w, h, axis, shape):
    assert zones.shape_of([0, 0, w, h], axis, 1.15, 1.35) == shape


@pytest.mark.parametrize("cx, zone", [(490, "Zone 1"), (491, "")])
def test_share_must_reach_the_minimum(cx, zone):
    seen = zones.look([[cx, 500, 100, 100]], SIZE, CONFIG)  # 60% và 59%
    assert seen["zone"] == zone and bool(seen["why"]) == (not zone)
    if not zone:
        assert "59%" in seen["why"]


@pytest.mark.parametrize("boxes, why", [
    ([], "Không thấy"), ([[200, 500, 100, 100]] * 2, "2 kiện"), ([[200, 500, 125, 100]], "Chưa chắc"),
    ([[200, 500, 200, 100]], "Chưa gán bài gắp cho chữ nhật dọc băng ở Zone 1"), ([[200, 500, 100, 100]], "")])
def test_every_reason_to_stop(boxes, why):
    seen = zones.look(boxes, SIZE, CONFIG)
    assert why in seen["why"] and bool(seen["pick"]) == (not why)
    assert zones.look([[200, 500, 100, 100]], SIZE, {**CONFIG, "zones": []})["why"] == "Chưa vẽ Zone băng nào."


@pytest.mark.parametrize("w, h, shape", [
    (200, 100, "doc"), (110, 100, "doc"), (125, 100, "doc"),  # đọc đúng; đọc nhầm ra vuông; chưa chắc
    (100, 200, "")])                                          # đọc ra hướng ngược lại: dừng và hỏi
def test_only_one_parcel_type_today(w, h, shape):
    seen = zones.look([[700, 500, w, h]], SIZE, {**CONFIG, "only_shape": "doc"})
    assert (seen["shape"], seen["pick"]) == ((shape, "gắp 2") if shape else ("", ""))
    assert ("Xoay lại kiện" in seen["why"]) == (not shape)


BELT = [[.4, .2], [1, .2], [1, .8], [.4, .8]]
BIG = [700, 500, 300, 200, .75]


@pytest.mark.parametrize("extra, count", [
    ([200, 500, 300, 300, .6], 1),    # ngoài băng
    ([600, 500, 80, 180, .28], 1),    # khung thừa nằm trong kiện
    ([600, 500, 80, 180, .6], 2),     # nằm trong nhưng YOLO chắc: có thể là kiện thật
    ([900, 500, 100, 200, .3], 2),    # kiện thật nằm sát bên
    ([700, 230, 100, 200, .8], 2)])   # kiện cao ở mép băng
def test_only_real_boxes_are_counted(extra, count):
    for boxes in ([BIG, extra], [extra, BIG]):
        kept = zones.real_boxes(boxes, SIZE, BELT, .5)
        assert len(kept) == count and BIG in kept
    assert zones.real_boxes([extra], SIZE, [], .5) == [extra]


def test_agreement_restarts_when_a_frame_disagrees():
    agreement = zones.Agreement(3)
    assert [agreement.add(k) for k in ("a", "a", None, "a", "a", "b", "b", "b", "b")] == [False] * 7 + [True, True]


NAMES = ["Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay", "Kẹp"]
CAL = {"min": [0] * 5 + [70], "max": [180] * 5 + [105], "done": [1] * 6}
PICK = [[90, 90, 90, 90, 90, 70], [90, 120, 90, 90, 90, 70], [90, 120, 90, 90, 90, 100], [90, 90, 90, 90, 90, 100], [40, 90, 90, 90, 90, 100]]
DROP = [[30, 90, 90, 90, 90, 100], [30, 120, 90, 90, 90, 100], [30, 120, 90, 90, 90, 70], [30, 90, 90, 90, 90, 70]]


def check(steps, kind="pick", cal=CAL):
    refused = zones.refuse_sequence(steps, kind, cal, NAMES)
    assert not any(w in " ".join(refused) for w in ("nhấc", "mở lại"))  # dáng bài chỉ cảnh báo
    return " ".join(refused + zones.shape_warnings(steps, kind, cal, NAMES))


def test_good_sequences_pass():
    assert check(PICK) == check(DROP, "drop") == ""
    flipped = {**CAL, "done": [1] * 5 + [2]}  # kẹp mở ở góc lớn
    swap = lambda steps: [s[:5] + [175 - s[5]] for s in steps]
    assert check(swap(PICK), cal=flipped) == check(swap(DROP), "drop", flipped) == ""
    assert "đóng kẹp" in check(PICK, cal=flipped)


@pytest.mark.parametrize("steps, why", [
    ([], "chưa có bước"),
    (PICK[:3], "Thiếu bước nhấc"),
    (PICK[:3] + PICK[4:], "Thiếu bước nhấc"),                          # xoay Đế ngay, kéo lê kiện
    (PICK[1:], "Thiếu bước nhấc"),                                     # không có bước đứng trên kiện
    (PICK[:3] + [[90, 150, 90, 90, 90, 100]], "Thiếu bước nhấc"),      # đi xuống thêm
    (PICK[:3] + [[90, 115, 90, 90, 90, 100], PICK[3]], "Thiếu bước nhấc"),  # nhấc quá ít
    (PICK[:2], "Không có bước đóng kẹp"),
    (PICK + [[40, 90, 90, 90, 90, 80]], "Kẹp mở lại"),
    (PICK[:4] + [[200, 90, 90, 90, 90, 106]], "Đế vượt giới hạn 0-180: bước 5 là 200°. Kẹp vượt giới hạn 70-105: bước 5 là 106°."),
])
def test_bad_pick_is_refused_with_a_reason(steps, why):
    assert why in check(steps)


def test_bad_drop_is_refused():
    assert "Thiếu bước nhấc" in check(DROP[:3], "drop")
    assert "Không có bước mở kẹp" in check(DROP[:2], "drop")
    assert "Không có bước mở kẹp" in check([[30, 90, 90, 90, 90, 70]], "drop")
