"""HMI 2.0: hai tay máy trên cùng bo mạch, chạy với board giả."""
import json

import pytest

from tests.test_hmi2_server import bench, connect, do, hmi, quick, refuse, sent, wait  # noqa: F401 (fixture)


def confirm(app, which):
    do(app, "safe", which=which, sure=True)


@pytest.fixture
def both(hmi, bench):
    """Hai tay đang bật, cùng nằm ở tư thế nghỉ đã dạy."""
    assert connect(hmi, "GIA-HAI-TAY")
    confirm(hmi, 2)
    do(hmi, "power")
    do(hmi, "set_home")
    do(hmi.second, "power")
    do(hmi.second, "set_home")
    hmi.board = bench.boards["GIA-HAI-TAY"]
    return hmi


def still(app):
    wait(lambda: not app.status["busy"])


def test_power_on_is_refused_until_the_other_arm_is_confirmed(hmi, bench):
    connect(hmi, "GIA-HAI-TAY")
    assert hmi.snapshot()["two"] and hmi.second.snapshot()["arm"] == 2
    refuse(hmi, "power", "Tay 2 chưa nằm ở tư thế nghỉ an toàn")
    assert hmi.fix == "safe" and hmi.status["on"] == 0
    refuse(hmi.second, "power", "Tay 1 chưa nằm ở tư thế nghỉ an toàn")
    refuse(hmi, "safe", "nhìn tận nơi", which=2)
    confirm(hmi, 2)
    do(hmi, "power")
    refuse(hmi, "safe", "đang bật", which=1, sure=True)


def test_an_arm_runs_only_while_the_other_rests(both):
    second = both.second
    do(both, "servo", joint=0, angle=60)
    refuse(second, "servo", "đang di chuyển", joint=0, angle=60)
    still(both)
    refuse(second, "servo", "Tay 1 chưa nằm ở tư thế nghỉ", joint=0, angle=60)
    do(both, "home")
    still(both)
    do(second, "nudge", joint=3, delta=-1)
    assert second.status["a"] == [90, 90, 90, 89]
    refuse(both, "home", "Tay 2 chưa nằm ở tư thế nghỉ")


def test_rest_pose_is_remembered_after_reconnect_but_not_after_home_changes(both):
    do(both, "disconnect")
    do(both, "start")
    confirm(both, 2)
    do(both, "power")
    do(both.second, "power")
    do(both.second, "nudge", joint=0, delta=1)
    do(both.second, "home")
    still(both.second)
    do(both.second, "grip_range", open=95, close=105)  # Home của kẹp phải đổi theo
    refuse(both, "nudge", "Tay 2 chưa nằm ở tư thế nghỉ", joint=0, delta=1)
    do(both.second, "home")
    still(both.second)
    do(both.second, "set_home")
    do(both, "nudge", joint=0, delta=1)


def test_cut_turns_off_both_and_parking_turns_off_only_one(both):
    second = both.second
    do(second, "park")
    still(second)
    do(second, "park_off")
    assert second.status["on"] == 0 and second.cut == "parked" and all(both.status["j"])
    confirm(both, 2)
    assert second.cut == "parked"
    do(both, "nudge", joint=0, delta=1)
    do(second, "off")  # nút cắt xung ở trang nào cũng cắt cả hai
    assert both.status["on"] == second.status["on"] == 0 and both.cut == second.cut == "cut"


@pytest.mark.parametrize("which", [1, 2])
def test_a_broken_bus_does_not_block_cutting_the_other_arm(both, which):
    arms = [both, both.second]
    bad, good = arms[which - 1], arms[2 - which]
    (both.board if which == 1 else both.board.other).broken = True
    refuse(good, "off", f"Chưa tắt được tay {which}") if good is both else refuse(both, "off", f"Chưa tắt được tay {which}")
    wait(lambda: good.status["on"] == 0)
    assert bad.status["on"] == 1
    for arm in arms:
        state = arm.snapshot()
        assert state["fix"] == "off" and state["failed"] == which and f"tay {which}" in state["error"]
    confirm(good, which)  # đã ngắt nguồn tay hỏng
    assert good.snapshot()["fix"] == "" and good.snapshot()["failed"] == 0
    do(good, "power")
    do(good, "off")
    assert good.status["on"] == 0


def test_stop_from_either_page_holds_the_moving_arm(both):
    do(both, "servo", joint=0, angle=20)
    assert both.second.snapshot()["other_busy"]
    do(both.second, "stop")
    assert not both.status["busy"] and all(both.status["j"]) and both.status["a"][0] > 20


def test_arm_2_has_its_own_setup_and_sequences(hmi, tmp_path):
    connect(hmi, "GIA-HAI-MOI")
    second = hmi.second
    refuse(second, "power", "chưa cài đặt xong")
    confirm(hmi, 1)
    do(second, "setup_begin")
    do(second, "setup_on")
    assert second.setup["joint"] == 0 and hmi.setup is None and second.status["j"] == [1, 0, 0, 0]
    do(second, "setup_skip")
    do(second, "power")
    do(second, "seq_new")
    do(second, "step_save", name="Bài 1")
    assert json.loads((tmp_path / "bai2.json").read_text(encoding="utf-8"))["items"][0]["steps"] == [[90] * 4]
    assert hmi.sequences == [] and not (tmp_path / "bai.json").exists()
    refuse(second, "seq_import", "mỗi bước 4 góc", name="x", steps=[[90] * 6])
    do(second, "seq_run", name="Bài 1")


def test_without_the_second_board_arm_1_is_unchanged_and_arm_2_says_what_to_check(hmi, bench):
    connect(hmi)
    refuse(hmi.second, "power", "GPIO8")
    refuse(hmi.second, "find", "GPIO8")
    do(hmi, "power")
    do(hmi, "off")
    assert not hmi.snapshot()["two"] and sent(bench)[-1] == "OFF"
