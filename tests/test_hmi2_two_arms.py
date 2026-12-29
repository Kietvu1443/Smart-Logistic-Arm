"""HMI 2.0: hai tay máy trên cùng bo mạch, chạy với board giả và với arm_logic.h thật."""
import json
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import time

import pytest

from tests.hmi2_fake_board import FakeBoard
from tests.test_hmi2_firmware import Board, SimSerial, board, exe, pulses  # noqa: F401 (fixture)
from tests.test_hmi2_server import bench, connect, do, hmi, quick, refuse, sent, wait  # noqa: F401 (fixture)
import server  # noqa: E402  (sau test_hmi2_server: nó thêm hmi2 vào sys.path)


def finish(arm):
    """Coi như người dùng đã cài đặt xong mọi khớp của tay này."""
    for joint in range(arm.n):
        arm._save_cal(joint, None, done=1)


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
    assert second.status["a"] == [90, 90, 90, 89, 90, 90]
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
    assert second.setup["joint"] == 0 and hmi.setup is None and second.status["j"] == [1, 0, 0, 0, 0, 0]
    do(second, "setup_leave"), finish(second)
    do(second, "power")
    do(second, "seq_new")
    do(second, "step_save", name="Bài 1")
    assert json.loads((tmp_path / "bai2.json").read_text(encoding="utf-8"))["items"][0]["steps"] == [[90] * 6]
    assert hmi.sequences == [] and not (tmp_path / "bai.json").exists()
    refuse(second, "seq_import", "mỗi bước 6 góc", name="x", steps=[[90] * 4])
    do(second, "seq_run", name="Bài 1")


def test_without_the_second_board_arm_1_is_unchanged_and_arm_2_says_what_to_check(hmi, bench):
    connect(hmi)
    refuse(hmi.second, "power", "GPIO10")
    refuse(hmi.second, "find", "GPIO10")
    do(hmi, "power")
    do(hmi, "off")
    assert not hmi.snapshot()["two"] and sent(bench)[-1] == "OFF"


# ---------- logic firmware thật ----------
class TwoBoard(Board):
    def __init__(self, exe, boards="two"):
        self.process = subprocess.Popen([exe, boards], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.boot = self._read()


@pytest.fixture
def two(exe):
    """Bo mạch có cả hai mạch servo."""
    b = TwoBoard(exe)
    yield b
    b.close()


@pytest.fixture
def only2(exe):
    """Mạch servo của tay 1 không trả lời."""
    b = TwoBoard(exe, "only2")
    yield b
    b.close()


HOME_1, HOME_2 = [95, 90, 180, 54, 82, 90], [90] * 6


def arm_on(board, prefix, home):
    assert board.send(prefix + "ENABLE") == prefix + "OK"
    for joint, angle in enumerate(home):
        assert board.send(f"{prefix}SERVO:{joint}:{angle}:ON") == prefix + "OK"


def both_at_rest(board):
    """Bật tay 1 khi tay 2 đã được xác nhận an toàn, rồi bật tay 2 khi tay 1 ở tư thế nghỉ."""
    assert board.send("A2:SAFE") == "A2:OK"
    arm_on(board, "", HOME_1)
    assert board.send("REST:1") == "OK"
    arm_on(board, "A2:", HOME_2)
    assert board.send("A2:REST:1") == "A2:OK"


def two_status(board, prefix="A2:"):
    return json.loads(board.send(prefix + "STATUS").split("STATUS:")[1])


def test_two_arms_send_no_pulse_at_boot_and_refuse_until_the_other_is_safe(two):
    assert not [line for line in two.boot + two.run(1000) if line.startswith("P")]
    assert two.status["two"] == 1
    assert two.send("ENABLE") == "ERR:OTHER" and two.send("A2:ENABLE") == "A2:ERR:OTHER"
    both_at_rest(two)
    assert two.send("SAFE") == "ERR:ON"  # đang bật thì không được khai là an toàn


def test_only_one_arm_moves_and_only_while_the_other_is_at_its_taught_rest(two):
    both_at_rest(two)
    assert two.send("SERVO:0:60") == "OK"
    assert two.send("A2:SERVO:0:60") == "A2:ERR:BUSY"
    two.run(3000)
    lines = two.do("> A2:SERVO:0:60") + two.do("> A2:HOME") + two.do("> A2:RUN:80,80,80,80,80,80") + two.do("> A2:TEST:1")
    assert [line for line in lines if line.startswith("<")] == ["< A2:ERR:OTHER"] * 4 and not any(line.startswith("P") for line in lines)
    assert two.send("HOME") == "OK"
    two.run(3000)
    assert two.send("A2:SERVO:0:60") == "A2:OK"
    lines = two.run(3000)
    assert any(line.startswith("P2 0 ") for line in lines) and not pulses(lines)
    assert two_status(two)["a"] == [60, 90, 90, 90, 90, 90]
    assert two.send("SERVO:0:60") == "ERR:OTHER"


def test_rest_must_be_taught_again_after_home_changes_or_reboot(two):
    both_at_rest(two)
    assert two.send("A2:SETCAL:0:0:180:90:1000:2000:0:1") == "A2:OK" and two.send("SERVO:0:94") == "OK"  # Home giữ nguyên
    two.run(1000)
    two.send("HOME")
    two.run(1000)
    assert two.send("A2:SETCAL:0:0:180:91:1000:2000:0:1") == "A2:OK"
    assert two.send("SERVO:0:60") == "ERR:OTHER"
    two.do("boot")
    assert two_status(two)["rest"] == two_status(two)["safe"] == two.status["rest"] == 0


@pytest.mark.parametrize("command", ["STOP", "A2:STOP"])
def test_stop_holds_whichever_arm_is_moving(two, command):
    both_at_rest(two)
    for move, prefix in (("A2:SERVO:0:20", "A2:"), ("SERVO:0:20", "")):
        two.send("A2:HOME")
        two.run(3000)
        assert two.send(move).endswith("OK")
        two.run(500)
        two.send(command)
        status = two_status(two, prefix)
        assert status["busy"] == 0 and all(status["j"]) and 20 < status["a"][0] < 90 + 5
        assert not [line for line in two.run(1000) if line.startswith("P")]


def test_off_cuts_both_and_one_broken_bus_never_blocks_the_other(two):
    both_at_rest(two)
    lines = two.do("> OFF")
    assert "ALLOFF" in lines and "ALLOFF2" in lines and lines[-1] == "< OK"
    for broken, code in (("fail", "PCA"), ("fail2", "PCA2")):
        both_at_rest(two)
        two.do(f"{broken} off 1")
        lines = two.do("> OFF")
        assert lines[-1] == f"< ERR:{code}"
        first, second = two.status["on"], two_status(two)["on"]
        assert (first, second) == ((1, 0) if broken == "fail" else (0, 1))  # chỉ tay hỏng còn báo bật
        two.do(f"{broken} off 0")
        assert two.send("OFF") == "OK"


def test_a_bus_that_dies_while_moving_cuts_that_arm_and_locks_the_other_until_confirmed(two):
    both_at_rest(two)
    two.send("A2:SERVO:0:20")
    two.do("fail2 pulse 1")
    two.do("fail2 off 1")
    lines = two.run(500)
    assert "< EVT:PCA2" in lines and "< EVT:PCA" not in lines
    assert two.status["j"] == [1] * 6 and two.send("SERVO:0:60") == "ERR:OTHER"
    assert two.send("A2:SAFE") == "A2:OK"  # người dùng đã ngắt nguồn tay 2 và nhìn tận nơi
    assert two.send("SERVO:0:60") == "OK"
    two.run(3000)
    assert two.send("OFF") == "OK" and two.status["on"] == 0


def test_cutting_one_arm_stops_the_other_and_leaves_its_servos_holding(two):
    both_at_rest(two)
    two.send("SERVO:0:20")
    two.run(300)
    lines = two.do("> A2:OFF")
    assert "ALLOFF2" in lines and "ALLOFF" not in lines
    status = two.status
    assert status["busy"] == 0 and status["j"] == [1] * 6
    assert two.send("HOME") == "ERR:OTHER" and two.send("A2:SAFE") == "A2:OK" and two.send("HOME") == "OK"
    two.run(3000)
    lines = two.do("> A1:OFF")
    assert "ALLOFF" in lines and "ALLOFF2" not in lines


def test_arm_1_works_alone_without_the_second_board(board):
    assert board.status["two"] == 0
    assert board.send("SAFE") == "OK" and board.send("A2:ENABLE") == "A2:ERR:PCA"
    board.all_on()
    assert board.send("SERVO:0:60") == "OK"
    board.run(3000)
    assert board.status["a"][0] == 60 and board.send("A2:STOP") == "A2:OK" and board.send("OFF") == "OK"


def test_arm_2_keeps_its_own_calibration_and_has_six_joints(two):
    before = two.cal
    assert "SAVED2" in two.do("> A2:SETCAL:3:75:100:80:1000:2000:0:1")
    assert two.cal == before
    two.do("boot")
    cal = json.loads(two.send("A2:GETCAL").split("CAL:")[1])
    assert cal["map"] == [0, 1, 2, 3, 4, 5] and (cal["min"][3], cal["max"][3], cal["home"][3]) == (75, 100, 80)
    both_at_rest(two)  # RUN chỉ được đọc khi tay đang bật, giống tay 1
    for bad in ("SERVO:6:90", "SETMAP:0,1,2,3", "SMOOTH:1,1,1,1", "RUN:90,90,90,90"):
        assert two.send("A2:" + bad) == "A2:ERR:BADNUM", bad
    for shared in ("HELLO", "SCALE", "BELT:START"):
        assert two.send("A2:" + shared) == "A2:ERR:BADCMD"


def test_silence_stops_arm_2(two):
    both_at_rest(two)
    two.send("A2:SPEED:25")
    two.send("A2:SERVO:0:0")
    assert "< EVT:SILENT" in two.do("t 2500")
    assert two_status(two)["busy"] == 0 and two_status(two)["j"] == [1] * 6


def outputs(lines):
    """Xung servo của cả hai tay."""
    return [line for line in lines if line.startswith("P")]


def belt_runs(board):
    assert board.send("BELT:START") == "OK"
    board.run(2000)
    assert board.status["belt"]["run"] == 1 and board.status["belt"]["duty"] > 0


@pytest.mark.parametrize("command", ["STOP", "A2:STOP"])
def test_stop_holds_either_arm_and_stops_the_belt(two, command):
    both_at_rest(two)
    for prefix, home in (("", 95), ("A2:", 90)):
        belt_runs(two)
        assert two.send(prefix + "SERVO:0:20") == prefix + "ERR:BELT_ON"
        lines = two.do("> " + command)
        assert "B 0 0" in lines and not outputs(lines)
        two.run(1000)
        assert two.send(prefix + "SERVO:0:20") == prefix + "OK"
        assert two.send("BELT:START") == "ERR:BUSY"
        two.run(500)
        assert not outputs(two.do("> " + command))
        assert outputs(two.run(1500)) == []
        assert two.status["belt"]["run"] == two.status["belt"]["duty"] == 0
        status = two_status(two, prefix)
        assert status["busy"] == 0 and all(status["j"]) and 20 < status["a"][0] < home
        assert all(two.status["j"]) and all(two_status(two)["j"])  # cả hai tay vẫn giữ
        assert two.send(prefix + "HOME") == prefix + "OK"
        two.run(4000)


def test_stop_and_off_with_arm_2_board_missing(board):
    board.all_on()
    belt_runs(board)
    assert "B 0 0" in board.do("> STOP")
    board.run(1000)
    board.send("SERVO:0:20")
    board.run(500)
    board.send("STOP")
    status = board.status
    assert (status["busy"], status["belt"]["run"], status["j"]) == (0, 0, [1] * 6) and 20 < status["a"][0] < 95
    belt_runs(board)
    lines = board.do("> OFF")
    assert "B 0 0" in lines and "ALLOFF" in lines and lines[-1] == "< OK" and board.status["on"] == 0


def test_stop_and_off_with_arm_1_board_missing(only2):
    assert only2.send("ENABLE") == "ERR:OTHER" and only2.send("A2:SAFE") == "A2:OK" and only2.send("ENABLE") == "ERR:PCA"
    arm_on(only2, "A2:", HOME_2)
    belt_runs(only2)
    assert "B 0 0" in only2.do("> STOP")
    only2.run(1000)
    assert only2.send("A2:SERVO:0:20") == "A2:OK"
    only2.run(500)
    only2.send("STOP")
    status = two_status(only2)
    assert (status["busy"], only2.status["belt"]["run"], status["j"]) == (0, 0, [1] * 6) and 20 < status["a"][0] < 90
    belt_runs(only2)
    lines = only2.do("> OFF")
    assert "B 0 0" in lines and "ALLOFF2" in lines and lines[-1] == "< OK" and two_status(only2)["on"] == 0


def test_nothing_resumes_after_a_reset(two):
    both_at_rest(two)
    assert two.send("A2:RUN:80,80,80,80,80,80|60,60,60,80,80,80") == "A2:OK"
    two.run(300)
    lines = two.do("boot") + two.run(5000)
    assert outputs(lines) == [] and [line for line in lines if line.startswith("B")] == []
    belt_runs(two)
    lines = two.do("boot") + two.run(5000)
    assert outputs(lines) == [] and [line for line in lines if line.startswith("B")] == ["B 0 0"]
    assert two.status["on"] == two_status(two)["on"] == two.status["belt"]["run"] == 0
    for command in ("SERVO:0:90:ON", "HOME", "A2:SERVO:0:90:ON", "A2:HOME", "A2:RUN:80,80,80,80,80,80"):
        lines = two.do("> " + command)
        assert lines[-1].endswith("ERR:OFF") and not outputs(lines)
    assert two.send("A2:SAFE") == "A2:OK"
    assert outputs(two.do("> ENABLE") + two.run(1000)) == []  # bật mạch mà chưa bật khớp thì vẫn chưa có xung
    lines = two.do("> SERVO:0:95:ON")
    assert [line.split()[0:2] for line in outputs(lines)] == [["P", "0"]]


def test_fake_board_answers_like_the_firmware_with_two_arms(two):
    fake = FakeBoard("GIA-HAI-MOI")
    fake.read(1000)
    two.do("t 100")
    rest = [f"SERVO:{j}:{a}:ON" for j, a in enumerate(HOME_1)]
    rest2 = [f"A2:SERVO:{j}:{a}:ON" for j, a in enumerate(HOME_2)]
    for command in ["STATUS", "A2:STATUS", "A2:GETCAL", "ENABLE", "A2:ENABLE", "A2:HELLO", "A2:SCALE", "A2:BELT:START", "SAFE", "A2:SAFE",
                    "A2:STATUS", "ENABLE", "SAFE", *rest, "A2:ENABLE", "REST:1", "A2:ENABLE", *rest2, "A2:REST:1", "STATUS", "A2:STATUS", "A2:CHANNELS",
                    "SERVO:0:20", "A2:SERVO:0:20", "A2:ENABLE", "A2:SETCAL:0:0:180:80:1000:2000:0:1", "A2:SETMAP:3,2,1,0", "SCALE:CAL:500", "A2:STOP",
                    "A2:SERVO:0:20", "A2:HOME", "A2:SERVO:4:20", "A2:SERVO:3:20", "A1:OFF", "A2:SERVO:0:20", "SAFE", "A2:SERVO:0:20", "STOP", "A2:SETCAL:0:0:180:80:1000:2000:0:1",
                    "ENABLE", "OFF", "STATUS", "A2:STATUS", "A2:SMOOTH:1,1,1,0", "A2:SMOOTH:1,1,1,1,1,0", "A2:SETMAP:3,2,1,0", "A2:GETCAL", "A2:OFF", "A2:XYZ"]:
        fake.write(b"@7 " + command.encode() + b"\n")
        replies = [fake.read(1000).decode().strip(), two.send("@7 " + command)]
        if "{" in replies[1]:
            replies = [json.loads("{" + r.split("{", 1)[1]) for r in replies]
            for reply in replies:
                if "belt" in reply:
                    reply["belt"].pop("rpm"), reply["belt"].pop("duty")
        assert replies[0] == replies[1], command


@pytest.mark.parametrize("prefix, home", [("", 95), ("A2:", 90)])
def test_fake_board_and_firmware_reach_exactly_the_same_angle(two, prefix, home):
    """Board giả từng dùng số khớp làm hệ số của đường cong, nên tay 2 đi 91 độ lại ra 89."""
    now = [0.0]
    fake = FakeBoard("GIA-HAI-TAY", clock=lambda: now[0])
    fake.cal["done"] = [0] * 6

    def both_boards(command):
        fake.write(b"@7 " + command.encode() + b"\n")
        return fake.read(1000).decode().strip(), two.send("@7 " + command)

    def angles():
        return [json.loads(r.split("STATUS:")[1])["a"] for r in both_boards(prefix + "STATUS")]
    both_boards("SAFE" if prefix else "A2:SAFE")
    both_boards(prefix + "ENABLE")
    for joint, angle in enumerate(HOME_2 if prefix else HOME_1):
        both_boards(f"{prefix}SERVO:{joint}:{angle}:ON")
    for speed in (100, 25):
        both_boards(f"{prefix}SPEED:{speed}")
        for goal in (home + 1, home - 1, home - 40, home):
            assert both_boards(f"{prefix}SERVO:0:{goal}") == (f"@7 {prefix}OK",) * 2
            for _ in range(25):
                now[0] += 0.2
                two.do("t 200")
                angles()
            fake_angles, real = angles()
            assert fake_angles[0] == real[0] == goal


# ---------- máy chủ ----------
@pytest.mark.parametrize("page", [1, 2])
def test_stop_button_stops_belt_and_arm_from_either_page(both, page):
    app = both if page == 1 else both.second
    for arm in (both, both.second):
        do(both, "belt", op="START")
        do(app, "stop")
        time.sleep(0.9)  # băng tải hết trôi thì tay máy mới được chạy
        do(arm, "servo", joint=0, angle=20)
        do(app, "stop")
        assert both.status["belt"]["run"] == 0 and not arm.status["busy"] and arm.status["a"][0] > 20
        assert all(both.status["j"]) and all(both.second.status["j"])
        do(arm, "home")
        still(arm)


def test_stop_cancels_the_joints_that_are_still_waiting_to_turn_on(hmi, bench, monkeypatch):
    import server
    connect(hmi, "GIA-HAI-TAY")
    confirm(hmi, 1)
    monkeypatch.setattr(server, "JOINT_GAP_S", 0.2)
    result = []
    worker = threading.Thread(target=lambda: result.append(hmi.second.act("power", {})))
    worker.start()
    wait(lambda: hmi.second.status["j"][1])
    do(hmi, "stop")
    worker.join(3)
    assert result == [False] and hmi.second.status["j"][3] == 0


def test_stop_holds_the_gripper_of_arm_2_by_default(both):
    second = both.second
    assert second.smooth == [1] * 6 and both.smooth == [1] * 6
    do(second, "gripper", open=True)
    do(both, "stop")
    assert 70 < second.status["a"][3] <= 90 and second.status["j"][3] and both.snapshot()["other_on"]


def test_after_a_board_reset_the_server_turns_nothing_on(both):
    do(both, "belt", op="START")
    board = both.board
    count = len(board.received)
    board.reboot()
    board.out += b"EVT:BOOT\n"
    wait(lambda: both.status["on"] == 0 and both.second.status["on"] == 0)
    wait(lambda: len(board.received) > count + 8)
    assert all("STATUS" in line for line in board.received[count:])
    assert both.status["belt"]["run"] == 0


def test_arm_2_runs_when_arm_1_board_is_missing(hmi, bench):
    board = bench.boards["GIA-HAI-TAY"]
    board.broken = True
    board.reboot()
    connect(hmi, "GIA-HAI-TAY")
    second = hmi.second
    do(second, "power")
    do(hmi, "belt", op="START")
    refuse(second, "servo", "Băng tải đang chạy", joint=0, angle=20)
    do(hmi, "stop")
    time.sleep(0.9)
    do(second, "servo", joint=0, angle=20)
    do(hmi, "stop")
    assert not second.status["busy"] and hmi.status["belt"]["run"] == 0
    do(hmi, "off")
    assert second.status["on"] == 0


def test_server_drives_two_real_firmware_arms(two, tmp_path):
    """Nút bấm -> máy chủ -> arm_logic.h thật."""
    import server
    app = server.Hmi(tmp_path, lambda port: SimSerial(two), lambda: [{"device": "COM9", "description": "", "arm": True}])
    try:
        do(app, "start")
        for arm in (app, app.second):
            confirm(app, 3 - arm.number)
            finish(arm)
            if arm is app.second:
                do(app, "power")
                do(app, "set_home")
            do(arm, "power")
            do(arm, "set_home")
            do(arm, "nudge", joint=0, delta=1)
            do(arm, "home")
            still(arm)
            if arm is app:
                do(app, "off")
        assert app.snapshot()["at_home"] and app.second.snapshot()["at_home"]
        do(app, "off")
        assert app.status["on"] == app.second.status["on"] == 0
    finally:
        app.close()


# ---------- cài đặt có sẵn trên bo của tay 1, khớp Xoay 270 độ ----------
# NVS "cal" đọc từ bản sao lưu flash ngày 2026-12-24 (phần mềm 2.4.0)
BOARD_CAL = ("0300" + "e803" * 6 + "d007" * 6 + "0000" * 6 + "b400b400b400b4000e015000" + "68005100b40036005e005000"
             + "000102030405" + "00" * 6 + "01" * 6)


def test_the_settings_already_on_the_board_are_kept(two):
    two.do("nvs " + BOARD_CAL)
    two.do("boot")
    assert two.cal == {"map": [0, 1, 2, 3, 4, 5], "min": [0] * 6, "max": [180, 180, 180, 180, 270, 80], "home": [104, 81, 180, 54, 94, 80],
                       "pmin": [1000] * 6, "pmax": [2000] * 6, "inv": [0] * 6, "done": [1] * 6}
    assert json.loads(two.send("A2:GETCAL").split("CAL:")[1])["done"] == [0] * 6


def test_settings_from_firmware_2_3_are_upgraded(two):
    old = struct.pack("<13H36B", 2, *[1000] * 6, *[2000] * 6, *range(6), *[0] * 5, 70, *[180] * 5, 105, 95, 90, 180, 54, 82, 90, *[0] * 6, *[1] * 6)
    two.do("nvs2 " + old.hex())
    two.do("boot")
    assert two.cal["home"] == [95, 90, 180, 54, 82, 90] and two.cal["max"] == [180] * 5 + [105] and two.cal["done"] == [1] * 6


def test_every_joint_can_be_set_to_270(two):
    two.do("nvs " + BOARD_CAL)
    two.do("boot")
    assert two.send("A2:SAFE") == "A2:OK"
    arm_on(two, "", two.cal["home"])
    assert two.send("SERVO:4:271") == "ERR:LIMIT" and two.send("RUN:104,81,180,54,270,80") == "OK"
    lines = two.run(4000)
    assert pulses(lines)[-1] == (4, 512) and max(ticks for _, ticks in pulses(lines)) == 512  # 2500 µs
    assert two.status["a"][4] == 270
    assert two.send("SETCAL:4:0:271:94:1000:2000:0:1") == "ERR:BADNUM"
    assert two.send("SETCAL:4:0:270:94:1000:2100:0:1") == "ERR:BADNUM"  # sẽ vượt 2500 µs
    for joint in range(6):
        assert two.send(f"SETCAL:{joint}:0:271:80:1000:2000:0:1") == "ERR:BADNUM"
    for joint in range(6):
        assert two.send(f"A2:SETCAL:{joint}:0:271:80:1000:2000:0:1") == "A2:ERR:BADNUM"
    fake = FakeBoard("GIA-HAI-TAY")
    for command in ("SETCAL:4:0:271:94:1000:2000:0:1", "SETCAL:4:0:270:94:1000:2100:0:1", "SETCAL:4:0:270:94:1000:2000:0:1",
                    "SETCAL:4:0:270:94:1000:2000:1:1", "SETCAL:0:0:271:80:1000:2000:0:1", "A2:SETCAL:0:0:271:80:1000:2000:0:1",
                    "SETCAL:0:0:270:80:1000:2000:0:1", "A2:SETCAL:1:0:270:80:1000:2000:0:1", "A2:SETCAL:3:0:270:80:1000:2100:0:1"):
        fake.write(b"@7 " + command.encode() + b"\n")
        assert fake.read(1000).decode().strip() == two.send("@7 " + command), command


def test_server_accepts_270_for_every_joint(both):
    values = {"min": 0, "home": 82, "pmin": 1000, "pmax": 2000, "inv": False}
    do(both, "cal", joint=4, max=270, **values)
    do(both, "servo", joint=4, angle=200)
    still(both)
    assert both.status["a"][4] == 200
    refuse(both, "cal", "tới 225", joint=4, max=270, **{**values, "pmax": 2125, "pmin": 625})
    refuse(both, "cal", "đến 270", joint=3, max=271, **values)
    refuse(both.second, "cal", "đến 270", joint=2, max=271, **{**values, "home": 90})
    before = both.cal
    for joint in range(6):
        do(both.second, "cal", joint=joint, max=270, **{**values, "home": 90})
    assert both.second.cal["max"] == [270] * 6 and both.cal == before
    do(both, "seq_import", name="x", steps=[[90, 90, 90, 90, 270, 90]])
    do(both.second, "seq_import", name="x", steps=[[90, 270, 90, 90, 90, 90]])
    refuse(both.second, "seq_import", "đến 270", name="y", steps=[[90, 90, 90, 271, 90, 90]])


def test_setting_up_the_gripper_again_keeps_the_saved_range(both):
    both.second.act("off", {})
    do(both, "safe", which=1, sure=True)
    do(both.second, "cal", joint=3, min=0, max=30, home=30, pmin=1000, pmax=2000, inv=False)
    assert both.second.cal["home"][3] == 30
    do(both.second, "setup_begin", joint=3)
    do(both.second, "setup_on")
    assert both.second.status["a"][3] == 30 and both.second.cal["min"][3] == 0


def test_server_still_works_with_the_one_arm_firmware_on_the_board(hmi, bench, monkeypatch):
    original = FakeBoard._command

    def old(self, command):
        if command == "HELLO":
            return "HELLO:HMI2:2.4.0"
        reply = original(self, command)
        if command == "STATUS":
            status = json.loads(reply[7:])
            return "STATUS:" + json.dumps({k: v for k, v in status.items() if k not in ("two", "rest", "safe")})
        return reply
    monkeypatch.setattr(FakeBoard, "_command", old)
    assert connect(hmi) and hmi.fw == "2.4.0" and hmi.snapshot()["old_fw"]
    do(hmi, "power")
    do(hmi, "set_home")
    do(hmi, "stop")
    do(hmi, "off")
    assert not any("A2" in c or "REST" in c or "A1" in c for c in sent(bench))


def test_new_arm_2_is_not_set_up_and_old_4_joint_sequences_are_kept_aside(bench, tmp_path):
    old = {"speed": 60, "pause": 500, "smooth": [1, 1, 1, 0], "items": [{"name": "Bài 1", "steps": [[0, 175, 18, 180]]}]}
    (tmp_path / "bai2.json").write_text(json.dumps(old), encoding="utf-8")
    app = server.Hmi(tmp_path, lambda _: bench.boards["GIA-HAI-MOI"].open(), lambda: [{"device": "GIA", "description": "Bo mạch giả", "arm": True}])
    try:
        do(app, "start")
        second = app.second
        assert second.sequences == [] and not second.seq_broken and second.n == 6 and second.cal["done"] == [0] * 6
        assert json.loads((tmp_path / "bai2_tay_cu_4_khop.json").read_text(encoding="utf-8")) == old
        confirm(app, 1)
        refuse(second, "power", "chưa cài đặt xong")
        refuse(second, "setup_skip", "goi_y2", sure=True)  # thư mục này không có số gợi ý
        assert second.cal["done"] == [0] * 6 and app.cal["done"] == [1] * 6
    finally:
        app.close()


def test_one_press_takes_the_devkit_numbers_for_arm_2_without_moving_it(bench, tmp_path):
    shutil.copy(Path(server.__file__).with_name("goi_y2.json"), tmp_path)
    app = server.Hmi(tmp_path, lambda _: bench.boards["GIA-HAI-MOI"].open(), lambda: [{"device": "GIA", "description": "Bo mạch giả", "arm": True}])
    try:
        do(app, "start")
        second, black = app.second, dict(app.cal)
        confirm(app, 1)
        do(second, "setup_skip", sure=True)
        assert second.cal["done"] == [1] * 6 and second.cal["home"] == [103, 103, 115, 89, 44, 0]
        assert second.cal["max"] == [180, 180, 180, 180, 270, 110] and second.cal["min"] == [0] * 6
        assert not any(second.status["j"]) and app.cal == black
        do(second, "power")
        assert all(second.status["j"]) and second.status["a"] == second.cal["home"]
    finally:
        app.close()


def test_old_firmware_with_a_4_joint_arm_2_only_locks_arm_2(hmi, bench):
    other = bench.boards["GIA-HAI-TAY"].other
    other.n = 4
    other.cal = {k: v[:4] for k, v in other.cal.items()}
    assert connect(hmi, "GIA-HAI-TAY")
    assert hmi.snapshot()["flash2"]
    refuse(hmi.second, "power", "4 khớp")
    confirm(hmi, 2)
    do(hmi, "power")
    assert hmi.status["on"]
