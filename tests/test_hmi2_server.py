"""HMI 2.0: máy chủ chạy với board giả, không cần phần cứng."""
import json
import threading
import time
from http.client import HTTPConnection

from pathlib import Path

import pytest

from tests.hmi2_fake_board import FakeBench, FakeBoard

import server as hmi2  # hmi2_fake_board đã thêm thư mục hmi2 vào sys.path


@pytest.fixture
def bench():
    return FakeBench()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0)


@pytest.fixture
def hmi(bench, tmp_path):
    app = hmi2.Hmi(tmp_path, bench.opener, bench.ports, bench.flash_cmd)
    yield app
    app.close()


def wait(check, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("hết thời gian chờ")


def do(hmi, action, /, **body):
    assert hmi.act(action, body), (action, body, hmi.error)


def refuse(hmi, action, text, /, **body):
    assert not hmi.act(action, body)
    assert text in hmi.error, hmi.error


def connect(hmi, scenario="GIA-TOT"):
    hmi.list_ports.__self__.only = scenario
    return hmi.act("start", {})


def all_on(hmi):
    assert connect(hmi)
    do(hmi, "power")


def sent(bench, name="GIA-TOT"):
    return [c.split(" ")[1] for c in bench.boards[name].received if " STATUS" not in c]


def test_start_connects_without_motion_and_one_answer_turns_joints_on_one_by_one(hmi, bench):
    assert connect(hmi)
    assert set(sent(bench)) == {"HELLO", "GETCAL"} and hmi.status["on"] == 0
    do(hmi, "power")
    assert sent(bench)[2:] == ["ENABLE"] + [f"SERVO:{j}:{a}:ON" for j, a in enumerate(hmi.cal["home"])]
    assert hmi.status["j"] == [1] * 6 and hmi.snapshot()["at_home"]


def test_power_is_refused_until_setup_is_finished(hmi, bench):
    connect(hmi, "GIA-MOI")
    refuse(hmi, "power", "chưa cài đặt xong")
    assert not any("SERVO" in c or c == "ENABLE" for c in sent(bench, "GIA-MOI"))


def test_cut_while_turning_on_stops_the_remaining_joints(hmi, bench, monkeypatch):
    connect(hmi)
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0.2)
    result = []
    worker = threading.Thread(target=lambda: result.append(hmi.act("power", {})))
    worker.start()
    wait(lambda: hmi.status["j"][1])
    do(hmi, "off")
    worker.join(3)
    assert result == [False] and hmi.error == "" and hmi.status["j"] == [0] * 6
    assert sent(bench)[-1] == "OFF"


@pytest.mark.parametrize("angle", [69, 106, "90", 90.0, True, None])
def test_bad_angles_never_reach_the_board(hmi, bench, angle):
    all_on(hmi)
    count = len(sent(bench))
    assert not hmi.act("servo", {"joint": 5, "angle": angle})
    assert len(sent(bench)) == count


# ---------- cài đặt lần đầu ----------
def begin(hmi, scenario="GIA-MOI"):
    connect(hmi, scenario)
    do(hmi, "setup_begin")
    do(hmi, "setup_on")


def nudge(hmi, *deltas):
    for delta in deltas:
        do(hmi, "setup_nudge", delta=delta)


def test_setup_saves_limits_inside_the_touch_point_without_dropping_the_arm(hmi, bench):
    begin(hmi)
    nudge(hmi, -1, -1, -1, -1, -1, -3, -3)
    assert hmi.status["a"][0] == 84
    do(hmi, "setup_mark")
    assert hmi.cal["min"][0] == hmi.status["a"][0] == 87  # lùi khỏi điểm chạm 3 độ
    nudge(hmi, 1, 1, 1, 1, 1, 3, 3, 3)
    do(hmi, "setup_mark")
    assert hmi.cal["max"][0] == hmi.status["a"][0] == 98 and hmi.cal["done"][0] == 0
    nudge(hmi, -1)
    do(hmi, "setup_mark")
    assert hmi.cal["home"][0] == 97 and hmi.cal["done"][0] == 1 and hmi.status["j"][0] == 1
    do(hmi, "setup_next")
    assert hmi.setup == {"joint": 1, "stage": "on"}
    assert "OFF" not in sent(bench, "GIA-MOI")
    assert "SPEED:25" in sent(bench, "GIA-MOI") and "SPEED:60" not in sent(bench, "GIA-MOI")


def test_big_steps_need_small_ones_first(hmi):
    begin(hmi)
    refuse(hmi, "setup_nudge", "bước nhỏ", delta=-3)
    refuse(hmi, "setup_nudge", "không hợp lệ", delta=-5)
    nudge(hmi, -1, -1, -1, -1, -1, -3)


def test_limits_too_close_are_refused(hmi):
    begin(hmi)
    do(hmi, "setup_mark")
    refuse(hmi, "setup_mark", "gần nhau quá")
    assert hmi.setup["stage"] == "high"


def test_setup_resumes_at_the_first_unfinished_joint(hmi):
    begin(hmi)
    nudge(hmi, -1, -1, -1, -1, -1, -3, -3)
    do(hmi, "setup_mark")
    nudge(hmi, 1, 1, 1, 1, 1, 3, 3, 3)
    do(hmi, "setup_mark"), do(hmi, "setup_mark"), do(hmi, "setup_next")
    do(hmi, "setup_on")
    do(hmi, "setup_leave")
    assert hmi.setup is None and hmi.status["on"] == 0
    do(hmi, "disconnect")
    connect(hmi, "GIA-MOI")
    do(hmi, "setup_begin")
    assert hmi.setup["joint"] == 1
    do(hmi, "setup_on")
    assert hmi.status["j"] == [1, 1, 0, 0, 0, 0]  # khớp đã xong được bật lại trước


def test_no_way_around_the_joint_setup(hmi, bench):
    """Chưa cài đặt xong thì không nút nào khác bật được khớp, hay đánh dấu khớp là đã cài."""
    connect(hmi, "GIA-MOI")
    do(hmi, "seq_import", name="A", steps=[[95, 90, 180, 54, 82, 90]])
    moves = [("power", {}), ("home", {}), ("park", {}), ("servo", {"joint": 0, "angle": 95}), ("nudge", {"joint": 0, "delta": 1}),
             ("gripper", {"open": True}), ("grip_range", {"open": 70, "close": 90}), ("seq_run", {"name": "A"}), ("step_go", {"name": "A", "index": 0})]
    for action, body in moves:
        refuse(hmi, action, "chưa có cài đặt", **body)
    refuse(hmi, "setup_skip", "xác nhận")
    assert hmi.cal["done"] == [0] * 6
    bench.boards["GIA-MOI"].cal["done"] = [1] * 5 + [0]
    hmi._read_cal()
    begin(hmi)
    assert hmi.status["j"] == [1] * 6  # mọi khớp đang có điện, bo mạch sẽ nhận lệnh; máy chủ vẫn phải từ chối
    for action, body in moves:
        refuse(hmi, action, "5/6 khớp", **body)
    assert hmi.cal["done"] == [1] * 5 + [0]


# ---------- cài đặt tay khác với số gợi ý ----------
GUIDE = Path(hmi2.__file__).with_name("goi_y1.json")


@pytest.fixture
def black(bench, tmp_path):
    (tmp_path / "goi_y1.json").write_bytes(GUIDE.read_bytes())
    app = hmi2.Hmi(tmp_path, bench.opener, bench.ports, bench.flash_cmd)
    connect(app, "GIA-MOI")
    yield app
    app.close()


def probe(app, start, down, up, back):
    """Dò một khớp chưa rõ servo tới trước bước đo góc."""
    do(app, "setup_on", start=start)
    nudge(app, 1, 1), do(app, "setup_dir", same=True)
    nudge(app, *[-1] * down), do(app, "setup_mark")
    nudge(app, *[1] * up), do(app, "setup_mark")
    nudge(app, *[-1] * back), do(app, "setup_mark")


def test_suggestions_are_never_used_as_settings(black, bench):
    assert black.snapshot()["guide"]["unknown_servo"] == [0, 1]
    assert black.cal["home"] != black.guide["home"] and black.cal["done"] == [0] * 6
    refuse(black, "power", "chưa có cài đặt")
    do(black, "setup_begin")
    for start in (None, 499, 2501, "1500"):
        refuse(black, "setup_on", "Xung bắt đầu", start=start)
    assert not any(c == "ENABLE" for c in sent(bench, "GIA-MOI"))


def test_unknown_servo_is_probed_in_small_pulse_steps_and_measured(black, bench, tmp_path):
    do(black, "setup_begin"), do(black, "setup_on", start=1500)
    assert black.status["j"] == [1, 0, 0, 0, 0, 0] and black.status["a"][0] == 135  # 135 đơn vị dò = 1500 µs
    assert (black.cal["pmin"][0], black.cal["pmax"][0], black.cal["max"][0], black.cal["done"][0]) == (500, 1833, 270, 0)
    refuse(black, "setup_dir", "Nhích thử", same=True)
    do(black, "off")
    probe(black, 1500, 30, 50, 24)
    assert black.setup["stage"] == "travel" and black.cal["done"][0] == 0
    refuse(black, "setup_nudge", "đã qua", delta=1)
    for degrees in (0, 300, 11.5, None):
        assert not black.act("setup_travel", {"degrees": degrees}) and black.cal["done"][0] == 0
    low, high = (hmi2.wide_us(u) for u in black.setup["touch"])
    degrees, home = round((high - low) * 0.09), hmi2.wide_us(black.cal["home"][0])
    do(black, "setup_travel", degrees=degrees)
    cal = {k: v[0] for k, v in black.cal.items()}
    assert cal["done"] == 1 and cal["home"] == 103 and cal["inv"] == 0 and black.status["on"] == 0
    assert abs(cal["pmax"] - cal["pmin"] - 1000) < 40  # servo giống tay trắng thì ra đúng thang của tay trắng
    pulse = lambda a: cal["pmin"] + a * (cal["pmax"] - cal["pmin"]) / 180
    assert abs(pulse(cal["home"]) - home) < 4 and low < pulse(cal["min"]) < pulse(cal["max"]) < high
    row = json.loads((tmp_path / "do_khop1.json").read_text(encoding="utf-8"))
    assert row["degrees"] == degrees and row["same_home"] and abs(row["us_per_degree"] - 11.1) < 0.5
    do(black, "setup_next"), do(black, "setup_on", start=1300)
    assert black.setup["joint"] == 1 and black.status["j"] == [1, 1, 0, 0, 0, 0] and black.status["a"][0] == 103


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("per", [5.5, 7.4, 11.1, 14.8])
def test_measured_scale_keeps_every_pulse_inside_the_touch_points(flip, per):
    touch = [90, 190]
    low, high = map(hmi2.wide_us, touch)
    found, _ = hmi2.scale_joint(93, 187, 140, touch, round((high - low) / per), 103, flip)
    pulse = lambda a: found["pmin"] + (180 - a if flip else a) * (found["pmax"] - found["pmin"]) / 180
    ends = sorted((pulse(found["min"]), pulse(found["max"])))
    assert low < ends[0] < ends[1] < high and 500 <= found["pmin"] < found["pmax"] <= 2500
    assert found["home"] == 103 and abs(pulse(103) - hmi2.wide_us(140)) < 5
    assert (pulse(110) > pulse(100)) != flip


def test_skip_needs_a_yes_turns_off_first_and_keeps_a_limit_already_found(black, bench):
    do(black, "setup_begin"), do(black, "setup_on", start=1572), nudge(black, 1, 1), do(black, "setup_dir", same=True)
    nudge(black, *[-1] * 40), do(black, "setup_mark")
    touched = hmi2.wide_us(black.setup["touch"][0])
    count = len(sent(bench, "GIA-MOI"))
    refuse(black, "setup_skip", "xác nhận")
    do(black, "setup_skip", sure=True)
    after = sent(bench, "GIA-MOI")[count:]
    assert after[0].endswith("OFF") and not any(c.startswith(("SERVO", "ENABLE", "HOME", "RUN")) for c in after)
    assert black.status["on"] == 0 and black.setup is None and black.cal["done"] == [1] * 6
    assert black.cal["home"] == black.guide["home"] and black.cal["max"] == black.guide["max"]
    assert 1000 + black.cal["min"][0] * 1000 / 180 > touched and black.cal["min"][1:] == [0] * 5
    do(black, "power")
    do(black, "setup_begin", joint=2), do(black, "setup_on", start=90)  # làm lại một khớp đang bật
    assert black.setup["stage"] == "dir" and black.status["a"][2] == 90 and black.cal["done"][2] == 0


def test_reversed_joint_is_turned_around_with_the_power_cut(black, bench):
    bench.boards["GIA-MOI"].cal["done"] = [1, 1, 0, 0, 0, 0]
    black._read_cal()
    do(black, "setup_begin"), do(black, "setup_on", start=81)
    nudge(black, 1, 1)
    do(black, "setup_dir", same=False)
    assert black.status["on"] == 0 and black.cal["inv"][2] == 1 and black.setup == {"joint": 2, "stage": "on", "start": 97}
    do(black, "setup_on", start=97), nudge(black, 1, 1), do(black, "setup_dir", same=True)
    assert black.setup["stage"] == "low" and black.cal["done"][2] == 0


def test_gripper_starts_where_the_user_says_inside_the_suggested_range(black, bench):
    bench.boards["GIA-MOI"].cal["done"] = [1] * 5 + [0]
    black._read_cal()
    do(black, "setup_begin"), do(black, "setup_on", start=10)
    assert black.setup["stage"] == "low" and (black.cal["min"][5], black.cal["max"][5], black.status["a"][5]) == (0, 50, 10)


def test_draft_moves_go_one_step_at_a_time_without_a_box(black, bench):
    board = bench.boards["GIA-MOI"]
    board.cal["done"] = [1] * 6
    black._read_cal()
    steps = [[95, 90, 180, 54, 82, 90], [100, 90, 170, 54, 82, 90]]
    do(black, "seq_import", name="Nháp", steps=steps)
    assert black.sequences[0]["draft"] and "nháp" in black.flow.refusals("Nháp", "pick")[0]
    do(black, "power")
    refuse(black, "seq_run", "bài nháp", name="Nháp")
    refuse(black, "step_go", "lấy hết hộp", name="Nháp", index=0)
    board.stuck = [1, 1]  # cảm biến rút dây đọc thành "có vật": xác nhận của người vận hành là đủ
    do(black, "step_go", name="Nháp", index=0, empty=True)
    assert black.status["ir"] == [1, 1] and "SPEED:25" in sent(bench, "GIA-MOI") and not any(c.startswith("RUN") and "|" in c for c in sent(bench, "GIA-MOI"))
    refuse(black, "seq_approve", "bước 2", name="Nháp", sure=True)
    do(black, "step_go", name="Nháp", index=1, empty=True)
    do(black, "step_set", name="Nháp", index=0, angles=[96, 90, 180, 54, 82, 90])  # sửa rồi thì phải đi thử lại
    refuse(black, "seq_approve", "bước 1", name="Nháp", sure=True)
    do(black, "step_go", name="Nháp", index=0, empty=True)
    refuse(black, "seq_approve", "xác nhận", name="Nháp")
    do(black, "seq_approve", name="Nháp", sure=True)
    do(black, "seq_run", name="Nháp")
    assert "draft" not in black.sequences[0]


def test_wrong_joint_swaps_channels_and_both_need_setup(hmi, bench):
    bench.boards["GIA-MOI"].cal["done"] = [1, 0, 0, 1, 0, 0]
    begin(hmi)
    assert hmi.setup["joint"] == 1
    do(hmi, "setup_swap", moved=3)
    assert hmi.cal["map"] == [0, 3, 2, 1, 4, 5] and hmi.cal["done"] == [1, 0, 0, 0, 0, 0]
    assert hmi.status["on"] == 0 and hmi.setup == {"joint": 1, "stage": "on"}


def test_other_socket_skips_used_channels(hmi):
    begin(hmi)
    for expected in (6, 7):
        do(hmi, "setup_socket")
        assert hmi.cal["map"] == [expected, 1, 2, 3, 4, 5]
    do(hmi, "setup_on"), do(hmi, "setup_wiggle")
    assert hmi.status["j"][0] == 1


@pytest.fixture
def gripper(hmi, bench):
    bench.boards["GIA-MOI"].cal["done"] = [1] * 5 + [0]
    begin(hmi)
    assert hmi.setup["joint"] == 5 and hmi.status["a"][5] == 90
    return hmi


def test_gripper_extends_one_degree_at_a_time(gripper):
    refuse(gripper, "setup_extend", "chưa cần nới")
    nudge(gripper, *[-1] * 5, *[-3] * 6)
    assert gripper.status["a"][5] == 70  # nút nhích không vượt khoảng khởi điểm
    do(gripper, "setup_extend"), do(gripper, "setup_extend")
    assert gripper.status["a"][5] == gripper.cal["min"][5] == 68
    do(gripper, "setup_mark")
    nudge(gripper, *[1] * 5, *[3] * 8)
    do(gripper, "setup_mark"), do(gripper, "setup_mark"), do(gripper, "setup_next")
    assert (gripper.cal["min"][5], gripper.cal["max"][5], gripper.cal["done"][5]) == (71, 97, 1)
    assert gripper.setup is None and gripper.status["j"] == [1] * 6


def test_reversed_gripper_opens_the_right_way_without_invert(gripper, bench):
    nudge(gripper, 1, 1, 1, 1, 1, 3, 3)
    do(gripper, "setup_mark")
    nudge(gripper, *[-1] * 5, *[-3] * 4)
    do(gripper, "setup_mark"), do(gripper, "setup_mark")
    assert gripper.cal["done"][5] == 2 and gripper.cal["inv"][5] == 0
    assert "OFF" not in sent(bench, "GIA-MOI")
    do(gripper, "gripper", open=True)
    wait(lambda: not gripper.status["busy"])
    assert gripper.status["a"][5] == gripper.cal["max"][5]


def test_joint_left_near_its_end_is_backed_off_once(hmi, monkeypatch):
    monkeypatch.setattr(hmi2, "HOLD_S", 0.6)
    begin(hmi)
    time.sleep(1)
    assert hmi.status["a"][0] == 95  # chưa đi đâu thì không lùi
    nudge(hmi, *[-1] * 5, -3, -3)
    wait(lambda: hmi.setup["relieved"])
    assert hmi.status["a"][0] == 89
    time.sleep(1)
    assert hmi.status["a"][0] == 89


def test_cut_during_setup_returns_to_turning_the_joint_on(hmi):
    begin(hmi)
    do(hmi, "off")
    assert hmi.setup == {"joint": 0, "stage": "on"} and hmi.status["on"] == 0
    refuse(hmi, "setup_mark", "đã qua")


def test_board_reset_during_setup_is_noticed(hmi, bench):
    begin(hmi)
    bench.boards["GIA-MOI"].reboot()
    wait(lambda: hmi.setup["stage"] == "on")


def test_redo_one_joint_only(hmi, bench):
    all_on(hmi)
    do(hmi, "setup_begin", joint=2), do(hmi, "setup_on")
    assert hmi.cal["done"] == [1, 1, 0, 1, 1, 1] and hmi.status["j"] == [1] * 6
    assert "OFF" not in sent(bench)


# ---------- tắt đúng cách ----------
def test_parking_is_slow_and_only_a_supported_cut_at_home_counts(hmi, bench, tmp_path):
    all_on(hmi)
    assert hmi.snapshot()["may_jump"]
    do(hmi, "servo", joint=0, angle=80)
    wait(lambda: not hmi.status["busy"])
    do(hmi, "park")
    assert sent(bench)[-2:] == ["SPEED:25", "HOME"]
    refuse(hmi, "park_off", "chưa về tới")
    wait(lambda: hmi.snapshot()["at_home"] and not hmi.status["busy"])
    do(hmi, "park"), wait(lambda: not hmi.status["busy"])
    do(hmi, "park_off")
    assert hmi.cut == "parked" and hmi.status["on"] == 0 and not hmi.snapshot()["may_jump"]
    do(hmi, "power")
    assert not (tmp_path / "rest.json").exists()  # mất điện từ đây thì lần sau phải cảnh báo
    do(hmi, "off")
    assert hmi.cut == "cut" and hmi.snapshot()["may_jump"]


def test_changed_home_makes_the_old_parking_invalid(hmi):
    all_on(hmi)
    do(hmi, "park"), wait(lambda: not hmi.status["busy"]), do(hmi, "park_off")
    assert not hmi.snapshot()["may_jump"]
    do(hmi, "cal", joint=0, min=0, max=180, home=90, pmin=1000, pmax=2000, inv=False)
    assert hmi.snapshot()["may_jump"]


def test_off_works_mid_move(hmi):
    all_on(hmi)
    assert hmi.act("servo", {"joint": 2, "angle": 0})
    assert hmi.status["j"][2] == 2
    began = time.monotonic()
    assert hmi.act("off", {})
    assert time.monotonic() - began < 0.5
    assert hmi.status["on"] == 0 and hmi.status["j"] == [0] * 6
    assert 0 < hmi.status["a"][2] <= 180


def test_stop_holds_position(hmi):
    all_on(hmi)
    hmi.act("servo", {"joint": 2, "angle": 0})
    time.sleep(1)
    assert hmi.act("stop", {})
    assert hmi.status["on"] == 1 and hmi.status["j"] == [1] * 6
    assert 0 < hmi.status["a"][2] < 180


def test_off_skips_the_queue_and_cancels_waiting_commands(hmi, bench):
    connect(hmi)
    result = []
    with hmi.cmd_lock:  # một lệnh lưu đang chạy
        waiting = threading.Thread(target=lambda: result.append(hmi.act("power", {})))
        waiting.start()
        time.sleep(0.05)
        assert hmi.act("off", {})
    waiting.join(2)
    assert result == [False]
    assert "ENABLE" not in sent(bench)


def test_failed_off_stays_visible_until_off_succeeds(hmi, bench):
    connect(hmi, "GIA-LOI-CAT")
    hmi.act("power", {})
    assert not hmi.act("off", {})
    assert hmi.fix == "off" and hmi.error == hmi2.OFF_FAILED
    assert hmi.act("belt", {"op": "STOP"})
    assert hmi.error == hmi2.OFF_FAILED
    bench.boards["GIA-LOI-CAT"].scenario = "GIA-TOT"
    assert hmi.act("off", {})
    assert hmi.error == ""


def test_failed_off_does_not_trap_the_port(hmi):
    connect(hmi, "GIA-LOI-CAT")
    hmi.act("power", {})
    assert not hmi.act("disconnect", {}) and hmi.link is not None
    assert hmi.act("disconnect", {}) and hmi.link is None
    assert hmi.error == hmi2.OFF_FAILED
    assert connect(hmi) and hmi.error == ""


def test_map_rejects_duplicates_and_cuts_before_saving(hmi, bench):
    all_on(hmi)
    assert not hmi.act("map", {"joint": 0, "channel": 1})
    assert "Vai" in hmi.error and hmi.status["on"] == 1
    assert hmi.act("map", {"joint": 0, "channel": 6})
    assert hmi.cal["map"] == [6, 1, 2, 3, 4, 5]
    assert hmi.status["on"] == 0
    bench.boards["GIA-TOT"].reboot()
    assert hmi._read_cal()["map"][0] == 6


def test_cal_validation_and_save(hmi):
    connect(hmi)
    good = {"joint": 5, "min": 75, "max": 110, "home": 90, "pmin": 1000, "pmax": 2000, "inv": True}
    for bad in ({"min": 110}, {"home": 60}, {"pmax": 900}, {"max": None}):
        assert not hmi.act("cal", {**good, **bad})
    assert hmi.cal["min"][5] == 70
    assert hmi.act("cal", good)
    assert (hmi.cal["min"][5], hmi.cal["max"][5], hmi.cal["inv"][5], hmi.cal["done"][5]) == (75, 110, 1, 0)  # đảo chiều: phải tìm lại giới hạn


def test_gripper_open_is_min_and_close_is_max(hmi):
    all_on(hmi)
    for is_open, angle in ((True, 70), (False, 105)):
        assert hmi.act("gripper", {"open": is_open})
        wait(lambda: not hmi.status["busy"])
        assert hmi.status["a"][5] == angle


def test_grip_range_sets_both_buttons_and_moves_only_when_outside(hmi, bench):
    all_on(hmi)
    count = len(sent(bench))
    do(hmi, "grip_range", open=60, close=120)
    assert not any(c.startswith("SERVO") for c in sent(bench)[count:])
    do(hmi, "gripper", open=False)
    wait(lambda: not hmi.status["busy"])
    assert hmi.status["a"][5] == 120
    do(hmi, "grip_range", open=100, close=80)  # góc mở lớn hơn góc đóng; đang ở 120 nên phải đi vào 100
    assert hmi.status["a"][5] == 100 and "OFF" not in sent(bench)
    assert (hmi.cal["min"][5], hmi.cal["max"][5], hmi.cal["done"][5]) == (80, 100, 2)
    do(hmi, "gripper", open=False)
    wait(lambda: not hmi.status["busy"])
    assert hmi.status["a"][5] == 80


@pytest.mark.parametrize("opened, closed", [(90, 93), (-1, 90), (70, 271), (None, 90)])
def test_bad_grip_range_never_reaches_the_board(hmi, bench, opened, closed):
    all_on(hmi)
    count = len(sent(bench))
    assert not hmi.act("grip_range", {"open": opened, "close": closed})
    assert len(sent(bench)) == count


def test_smooth_choice_is_saved_and_park_is_always_smooth(hmi, bench, tmp_path):
    all_on(hmi)
    do(hmi, "servo", joint=5, angle=80)
    assert "SMOOTH:1,1,1,1,1,1" in sent(bench)
    hmi._settle(hmi.off_gen)
    do(hmi, "smooth", joint=1, on=False), do(hmi, "smooth", joint=5, on=True)
    do(hmi, "servo", joint=1, angle=80)
    assert "SMOOTH:1,0,1,1,1,1" in sent(bench)
    hmi._settle(hmi.off_gen)
    do(hmi, "park")
    assert sent(bench)[-3:] == ["SMOOTH:1,1,1,1,1,1", "SPEED:25", "HOME"]
    assert not hmi.act("smooth", {"joint": 6, "on": True})
    again = hmi2.Hmi(tmp_path, bench.opener, bench.ports)
    assert again.smooth == [1, 0, 1, 1, 1, 1]
    again.close()


def test_set_home_saves_the_current_pose_without_motion(hmi, bench):
    connect(hmi)
    refuse(hmi, "set_home", "Chưa bật đủ")
    do(hmi, "power")
    do(hmi, "nudge", joint=0, delta=5), do(hmi, "nudge", joint=1, delta=-5)
    count = len(sent(bench))
    do(hmi, "set_home")
    assert hmi.cal["home"] == [100, 85, 180, 54, 82, 90] and all(hmi.cal["done"])
    assert all(c.startswith(("SETCAL", "GETCAL")) for c in sent(bench)[count:])
    do(hmi, "nudge", joint=0, delta=5), do(hmi, "home")
    assert hmi._settle(hmi.off_gen)["a"] == hmi.cal["home"]


def test_steps_can_be_typed_copied_inserted_and_visited(hmi, bench):
    all_on(hmi)
    first, second = [95, 90, 170, 54, 82, 90], [90, 90, 170, 54, 82, 50]
    do(hmi, "seq_import", name="A", steps=[first, second])
    count = len(sent(bench))
    do(hmi, "step_copy", name="A", index=0)
    typed = [80, 90, 170, 54, 82, 100]
    do(hmi, "step_set", name="A", index=1, angles=typed)
    assert hmi.sequences[0]["steps"] == [first, typed, second] and len(sent(bench)) == count
    for angles in (None, typed[:5], typed[:5] + [106], typed[:5] + ["90"]):
        assert not hmi.act("step_set", {"name": "A", "index": 1, "angles": angles})
    refuse(hmi, "step_go", "Bước 3 vượt giới hạn của Kẹp", name="A", index=2)
    refuse(hmi, "step_go", "Bước", name="A", index=3)
    do(hmi, "step_go", name="A", index=1)
    assert hmi._settle(hmi.off_gen)["a"] == typed
    do(hmi, "step_save", name="A", after=0)
    assert hmi.sequences[0]["steps"] == [first, typed, typed, second]
    do(hmi, "seq_import", name="B", steps=[first] * 30)
    refuse(hmi, "step_copy", "đủ 30", name="B", index=0)
    refuse(hmi, "step_save", "đủ 30", name="B", after=0)


def test_import_adds_sequences_without_motion_and_run_still_checks_limits(hmi, bench):
    all_on(hmi)
    count, step = len(sent(bench)), [95, 90, 180, 54, 82, 120]
    do(hmi, "seq_import", name="Pick_A", steps=[step])
    do(hmi, "seq_import", name="Pick_A", steps=[step])
    assert [i["name"] for i in hmi.sequences] == ["Pick_A", "Pick_A 2"] and len(sent(bench)) == count
    refuse(hmi, "seq_run", "vượt giới hạn của Kẹp", name="Pick_A")
    do(hmi, "seq_delete", name="Pick_A")
    assert [i["name"] for i in hmi.sequences] == ["Pick_A 2"]


@pytest.mark.parametrize("steps", [None, [], [[1, 2, 3]], [[90] * 5 + [271]], [[90] * 5 + ["90"]], [[90] * 6] * 31])
def test_bad_import_stores_nothing(hmi, steps):
    assert not hmi.act("seq_import", {"name": "x", "steps": steps})
    assert hmi.sequences == []


def test_teach_save_edit_delete_run_and_persist(hmi, bench, tmp_path):
    connect(hmi)
    do(hmi, "seq_new")
    refuse(hmi, "step_save", "Chưa bật đủ", name="Bài 1")  # khớp chưa bật thì góc không có nghĩa
    refuse(hmi, "seq_run", "chưa có bước", name="Bài 1")
    do(hmi, "power")
    do(hmi, "step_save", name="Bài 1")
    do(hmi, "nudge", joint=0, delta=5), do(hmi, "step_save", name="Bài 1")
    do(hmi, "nudge", joint=0, delta=5), do(hmi, "step_save", name="Bài 1", index=0)
    do(hmi, "seq_rename", name="Bài 1", new=" Gắp hộp ")
    assert [s[0] for s in hmi.sequences[0]["steps"]] == [105, 100] and hmi.sequences[0]["name"] == "Gắp hộp"
    do(hmi, "prefs", speed=100, pause=0)
    again = hmi2.Hmi(tmp_path)
    assert (again.sequences, again.speed, again.pause) == (hmi.sequences, 100, 0)
    again.close()
    do(hmi, "seq_run", name="Gắp hộp")
    assert hmi.status["run"] == [1, 2]
    wait(lambda: not hmi.status["busy"])
    assert hmi.status["a"][0] == 100
    hmi.cal["max"][0] = 102
    refuse(hmi, "seq_run", "Bước 1 vượt giới hạn của Đế", name="Gắp hộp")
    refuse(hmi, "step_delete", "Bước", name="Gắp hộp", index=2)
    do(hmi, "step_delete", name="Gắp hộp", index=0)
    assert len(hmi.sequences[0]["steps"]) == 1
    do(hmi, "seq_new")
    refuse(hmi, "seq_rename", "Đã có bài", name="Bài 1", new="Gắp hộp")
    do(hmi, "seq_delete", name="Gắp hộp")
    assert [s["name"] for s in hmi.sequences] == ["Bài 1"]


def test_broken_sequence_file_is_kept(bench, tmp_path):
    path = tmp_path / "bai.json"
    path.write_text("{hỏng", encoding="utf-8")
    app = hmi2.Hmi(tmp_path, bench.opener, bench.ports)
    assert "bai.json" in app.error
    assert not app.act("seq_new", {})
    assert path.read_text(encoding="utf-8") == "{hỏng"
    app.close()


def test_belt_direction_only_when_stopped_and_off_stops_it(hmi):
    connect(hmi)
    assert hmi.act("belt", {"op": "speed", "value": 55})
    assert hmi.act("belt", {"op": "START"})
    assert not hmi.act("belt", {"op": "DIR:REV"})
    assert hmi.act("off", {})
    assert hmi.status["belt"] == {"run": 0, "dir": "FWD", "spd": 55, "rpm": 0, "duty": 0, "goal": 0, "why": "STOP"}
    assert hmi.act("belt", {"op": "DIR:REV"})


def test_belt_runs_to_ir2_by_hand_and_refuses_when_something_is_there(hmi, bench):
    connect(hmi)
    board = bench.boards["GIA-TOT"]
    assert hmi.act("belt", {"op": "IR2"})
    assert hmi.status["belt"]["run"] == 1 and hmi.status["belt"]["spd"] == hmi.flow.config["belt_speed"]
    assert hmi.act("belt", {"op": "STOP"})
    board.stuck = [None, 1]
    assert not hmi.act("belt", {"op": "IR2"})
    assert hmi.status["belt"]["run"] == 0


def test_every_start_problem_has_one_sentence_and_one_button(hmi):
    for scenario, sentence, button in ((None, "Chưa thấy bo mạch", "start"), ("GIA-BAN", "Chương trình khác", "start"),
                                       ("GIA-FW-CU", hmi2.WRONG_FW, "flash")):
        assert not connect(hmi, scenario)
        assert sentence in hmi.error and hmi.fix == button and hmi.link is None
    assert not hmi.act("power", {})
    assert connect(hmi, "GIA-RUT-CAP") and hmi.error == ""
    do(hmi, "power")
    hmi.act("servo", {"joint": 0, "angle": 20})
    wait(lambda: hmi.link is None)
    assert hmi.error == hmi2.LOST and hmi.fix == "start"


def test_start_skips_other_boards_but_flash_refuses_to_guess(hmi, bench):
    hmi.list_ports = lambda: [{"device": d, "description": "", "arm": a} for d, a in
                              (("GIA-BAN", False), ("GIA-FW-CU", True), ("GIA-TOT", True))]
    refuse(hmi, "flash", "nhiều bo mạch", vplus_off=True)
    do(hmi, "start")
    assert hmi.port == "GIA-TOT"


def test_flash_releases_port_reports_and_reconnects(hmi, bench):
    connect(hmi)
    assert not hmi.act("flash", {"vplus_off": False})
    seen = []
    command = hmi.flash_cmd
    hmi.flash_cmd = lambda port: (seen.append(hmi.link), command(port))[1]
    assert hmi.act("flash", {"vplus_off": True})
    assert not hmi.act("power", {})
    wait(lambda: not hmi.flash["running"], 15)
    assert seen == [None]
    assert hmi.flash["result"] == "ok" and hmi.fw and hmi.status["on"] == 0
    assert bench.boards["GIA-TOT"].received.index(next(
        c for c in bench.boards["GIA-TOT"].received if c.endswith(" OFF"))) > 0


def test_flash_failure_is_reported(hmi, bench):
    bench.only = "GIA-BAN"
    assert hmi.act("flash", {"vplus_off": True})
    wait(lambda: not hmi.flash["running"], 15)
    assert hmi.flash["result"] == "fail" and "Chưa cài được" in hmi.error and hmi.fix == "flash"


def test_board_stops_when_pc_goes_silent():
    now = [0.0]
    board = FakeBoard(clock=lambda: now[0])
    board.on, board.live = True, [True] * 6
    board.write(b"SERVO:2:0\n")
    now[0] = 3.0
    assert b"EVT:SILENT" in board.read(256)
    held = board.angles[2]
    now[0] = 10.0
    board.write(b"STATUS\n")
    assert board.angles[2] == held and 0 < held < 180


@pytest.mark.parametrize("command", ["SERVO:0:", "SERVO:0:9x", "SERVO:0:-5", "SERVO:0:181", "SERVO:6:90",
                                     "SETMAP:0,0,2,3,4,5", "SETMAP:0,1,2", "RUN:1,2,3", "XYZ"])
def test_board_rejects_damaged_commands(command):
    board = FakeBoard()
    board.on, board.live = True, [True] * 6
    before = json.dumps(board.cal), list(board.angles)
    board.write(command.encode() + b"\n")
    assert board.read(256).startswith(b"ERR:")
    assert (json.dumps(board.cal), board.angles) == before


def test_http_rejects_other_websites(hmi):
    web = hmi2.make_server(hmi, 0)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    port = web.server_address[1]

    def request(method, path, body=None, **headers):
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        response = conn.getresponse()
        return response.status, response.read()

    good = {"Content_Type": "application/json", "Origin": f"http://127.0.0.1:{port}"}
    try:
        assert web.server_address[0] == "127.0.0.1"
        assert request("GET", "/")[0] == 200
        assert request("GET", "/api/state", Host="evil.example")[0] == 403
        assert request("POST", "/api/off", "{}", **{**good, "Origin": "http://evil.example"})[0] == 403
        assert request("POST", "/api/off", "{}", Content_Type="text/plain")[0] == 403
        assert request("POST", "/api/start", "[]", **good)[0] == 400
        status, body = request("POST", "/api/start", "{}", **good)
        assert status == 200 and json.loads(body)["ok"] is True
    finally:
        web.shutdown()
        web.server_close()


# ---------- cân ----------
class Clock:
    """Đồng hồ giả của board: tua nhanh để không phải chờ cân đứng yên."""

    def __init__(self):
        self.ahead = 0

    def __call__(self):
        return time.monotonic() + self.ahead


def test_scale_is_polled_only_while_watched_and_without_the_arm_on(hmi, bench):
    board, clock = bench.boards["GIA-TOT"], Clock()
    board.clock = clock
    assert connect(hmi)
    time.sleep(0.4)
    assert hmi.scale is None and not any("SCALE" in c for c in board.received)
    clock.ahead += 2
    hmi.watch_scale()
    wait(lambda: hmi.scale and hmi.scale["health"] == "ok")
    assert hmi.scale["zero"] == 0 and hmi.scale["g"] is None
    do(hmi, "scale_zero")
    assert hmi.scale["zeroing"] == 1
    refuse(hmi, "scale_cal", "chưa được đặt về 0", grams=500)
    clock.ahead += 18  # kiện 500 g đã nằm yên
    refuse(hmi, "scale_cal", "không khớp", grams=50)
    refuse(hmi, "scale_cal", "số nguyên", grams="500")
    do(hmi, "scale_cal", grams=510)
    assert (hmi.scale["g"], hmi.scale["cal"], hmi.scale["stable"]) == (510, 1, 1)
    assert hmi.snapshot()["scale"] == hmi.scale and hmi.status["on"] == 0
    assert not any("SCALE:{" in line for line in hmi.log)
    hmi.scale_until = 0
    wait(lambda: hmi.scale is None)


def test_scale_needs_the_board_and_forgets_the_number_when_unplugged(hmi, bench):
    refuse(hmi, "scale_zero", "Chưa kết nối")
    assert connect(hmi)
    hmi.watch_scale()
    wait(lambda: hmi.scale)
    bench.boards["GIA-TOT"].unplugged = True
    wait(lambda: hmi.link is None)
    assert hmi.snapshot()["scale"] is None
