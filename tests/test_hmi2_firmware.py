"""HMI 2.0: test logic firmware thật (arm_logic.h, biên dịch bằng ziglang) và đường nạp với pio giả."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.hmi2_fake_board import FakeBench, FakeBoard

import server as hmi2

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "hmi2" / "firmware"


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    path = tmp_path_factory.mktemp("hmi2") / "sim.exe"
    result = subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++11", "-O1", "-Wall", "-Werror",
                             "-I", str(FIRMWARE / "src"), str(ROOT / "tests" / "hmi2_firmware_sim.cpp"), "-o", str(path)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return str(path)


class Board:
    def __init__(self, exe, *args):
        self.process = subprocess.Popen([exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.boot = self._read()

    def _read(self):
        lines = []
        while (line := self.process.stdout.readline().rstrip("\r\n")) != ".":
            assert self.process.poll() is None or line, "chương trình giả lập dừng bất thường"
            lines.append(line)
        return lines

    def do(self, text):
        self.process.stdin.write(text + "\n")
        self.process.stdin.flush()
        return self._read()

    def send(self, command):
        """Trả về câu trả lời của board."""
        return [line[2:] for line in self.do("> " + command) if line.startswith("< ")][-1]

    def run(self, ms):
        """Chạy ms mili giây với nhịp STATUS như máy tính thật; trả về mọi dòng in ra."""
        lines = []
        while ms > 0:
            lines += self.do(f"t {min(ms, 250)}")
            self.send("STATUS")
            ms -= 250
        return lines

    @property
    def status(self):
        return json.loads(self.send("STATUS")[7:])

    @property
    def cal(self):
        return json.loads(self.send("GETCAL")[4:])

    def all_on(self):
        assert self.send("ENABLE") == "OK"
        for joint, angle in enumerate([95, 90, 180, 54, 82, 90]):
            assert self.send(f"SERVO:{joint}:{angle}:ON") == "OK"

    def close(self):
        self.process.stdin.close()
        self.process.wait(5)
        self.process.stdout.close()


@pytest.fixture
def board(exe):
    b = Board(exe)
    yield b
    b.close()


@pytest.fixture
def two(exe):
    """Bo mạch có cả hai mạch servo."""
    b = Board(exe, "two")
    yield b
    b.close()


HOME_1, HOME_2 = [95, 90, 180, 54, 82, 90], [90, 90, 90, 90]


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
    lines = two.do("> A2:SERVO:0:60") + two.do("> A2:HOME") + two.do("> A2:RUN:80,80,80,80") + two.do("> A2:TEST:1")
    assert [line for line in lines if line.startswith("<")] == ["< A2:ERR:OTHER"] * 4 and not any(line.startswith("P") for line in lines)
    assert two.send("HOME") == "OK"
    two.run(3000)
    assert two.send("A2:SERVO:0:60") == "A2:OK"
    lines = two.run(3000)
    assert any(line.startswith("P2 0 ") for line in lines) and not pulses(lines)
    assert two_status(two)["a"] == [60, 90, 90, 90]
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


def test_arm_2_keeps_its_own_calibration_and_has_four_joints(two):
    before = two.cal
    assert "SAVED2" in two.do("> A2:SETCAL:3:75:100:80:1000:2000:0:1")
    assert two.cal == before
    two.do("boot")
    cal = json.loads(two.send("A2:GETCAL").split("CAL:")[1])
    assert cal["map"] == [0, 1, 2, 3] and (cal["min"][3], cal["max"][3], cal["home"][3]) == (75, 100, 80)
    for bad in ("SERVO:4:90", "SETMAP:0,1,2,3,4,5", "SMOOTH:1,1,1,1,1,1", "RUN:90,90,90,90,90,90"):
        assert two.send("A2:" + bad) == "A2:ERR:BADNUM", bad
    for shared in ("HELLO", "SCALE", "BELT:START"):
        assert two.send("A2:" + shared) == "A2:ERR:BADCMD"


def test_silence_stops_arm_2(two):
    both_at_rest(two)
    two.send("A2:SPEED:25")
    two.send("A2:SERVO:0:0")
    assert "< EVT:SILENT" in two.do("t 2500")
    assert two_status(two)["busy"] == 0 and two_status(two)["j"] == [1] * 4


def pulses(lines):
    return [tuple(map(int, line.split()[1:])) for line in lines if line.startswith("P ")]


def test_boot_and_enable_send_no_pulse_and_belt_stays_off(board):
    lines = board.boot + board.run(3000) + board.do("> ENABLE") + board.run(3000)
    assert pulses(lines) == []
    assert [line for line in lines if line.startswith("B")] == ["B 0 0"]
    assert board.status["j"] == [0] * 6


def test_channels_reads_the_chip_and_changes_nothing(board):
    assert board.send("CHANNELS") == "CHANNELS:" + "0" * 16
    board.send("ENABLE")
    assert board.send("CHANNELS") == "CHANNELS:" + "0" * 16
    assert board.send("SERVO:2:180:ON") == "OK"
    before = board.status
    assert board.do("> CHANNELS") == ["< CHANNELS:0010000000000000"]  # không ghi gì ra phần cứng
    assert board.status == before
    board.do("boot")  # máy giả bỏ qua bước tắt kênh của main.cpp: CHANNELS phải tố cáo kênh còn bật
    assert board.status["on"] == 0 and board.send("CHANNELS") == "CHANNELS:0010000000000000"
    assert board.send("OFF") == "OK" and board.send("CHANNELS") == "CHANNELS:" + "0" * 16
    board.do("fail read 1")
    assert board.send("CHANNELS") == "ERR:PCA"


def test_boot_turns_pwm_off_before_anything_else():
    code = (FIRMWARE / "src" / "main.cpp").read_text(encoding="utf-8")
    setup = code[code.index("void setup()"):]
    order = [setup.index(s) for s in ("Wire.begin(", "Wire1.begin(", "hal.allOff()", "hal2.allOff()", "setupBelt()", "Serial.begin(", "arm.begin(")]
    assert order == sorted(order)
    assert "pwm." not in setup


def test_first_pulse_needs_confirm_and_touches_one_channel(board):
    assert board.send("SERVO:0:90:ON") == "ERR:OFF"
    board.send("ENABLE")
    assert board.send("SERVO:0:90") == "ERR:NOT_ON"
    assert board.send("TEST:1") == "ERR:NOT_ON"
    assert pulses(board.do("> SERVO:0:90:ON")) == [(0, 307)]  # 1500 us
    assert board.status["j"] == [1, 0, 0, 0, 0, 0]
    assert board.send("HOME") == board.send("RUN:95,90,180,54,82,90") == "ERR:NOT_ALL"


def test_move_is_smooth_and_only_moves_its_joint(board):
    board.all_on()
    assert board.send("SERVO:2:0") == "OK"
    assert board.status["j"] == [1, 1, 2, 1, 1, 1]
    assert board.send("SERVO:0:90") == "ERR:BUSY"
    sent = pulses(board.run(4500))
    assert {channel for channel, _ in sent} == {2}
    ticks = [t for _, t in sent]
    assert ticks == sorted(ticks, reverse=True) and ticks[-1] == 205
    assert max(a - b for a, b in zip(ticks, ticks[1:])) <= 3  # không có bước nhảy
    assert board.status["a"][2] == 0 and board.status["busy"] == 0


def test_joint_without_smoothing_jumps_in_one_pulse_while_others_stay_smooth(board):
    board.all_on()
    assert board.send("SMOOTH:1,1,1,1,1,0") == "OK"
    assert board.send("SERVO:5:70") == "OK" and board.send("SMOOTH:1,1,1,1,1,1") == "ERR:BUSY"
    assert {t for _, t in pulses(board.run(1000))} == {284}  # 70 độ, không có góc trung gian
    assert board.status["a"][5] == 70 and board.status["busy"] == 0
    assert board.send("RUN:50,90,180,54,82,105") == "OK"
    sent = pulses(board.run(3000))
    assert {t for c, t in sent if c == 5} == {324}
    base = [t for c, t in sent if c == 0]
    assert len(set(base)) > 10 and max(a - b for a, b in zip(base, base[1:])) <= 4
    assert board.send("SMOOTH:1,1,1,1,1,1") == "OK" and board.send("SERVO:5:70") == "OK"
    assert len({t for _, t in pulses(board.run(2000))}) > 10


def test_off_mid_move_stops_everything(board):
    board.all_on()
    board.send("BELT:START")
    board.send("SERVO:2:0")
    board.run(1000)
    lines = board.do("> OFF")
    assert "ALLOFF" in lines and "B 0 0" in lines and "< OK" in lines
    assert pulses(board.run(3000)) == []
    assert board.status["on"] == 0 and board.status["j"] == [0] * 6 and board.status["belt"]["run"] == 0


def test_off_reports_failure_when_registers_are_not_off(board):
    board.all_on()
    board.send("SERVO:2:0")
    board.do("fail off 1")
    assert board.send("OFF") == "ERR:PCA"
    assert board.status["on"] == 1  # không được nói là đã tắt
    assert pulses(board.run(1000)) == []
    board.do("fail off 0")
    assert board.send("OFF") == "OK" and board.status["on"] == 0


def test_stop_holds_and_allows_new_move(board):
    board.all_on()
    board.send("RUN:0,90,180,54,82,90|95,90,180,54,82,90")
    assert board.status["run"] == [1, 2]
    board.run(500)
    assert board.send("STOP") == "OK"
    held = board.status["a"]
    assert 0 < held[0] < 95 and board.status["j"] == [1] * 6
    assert pulses(board.run(2000)) == [] and board.status["a"] == held
    assert board.send("SERVO:0:95") == "OK"


def test_pc_silence_stops_the_move(board):
    board.all_on()
    board.send("SERVO:2:0")
    assert "< EVT:SILENT" in board.do("t 3000")
    held = board.status["a"][2]
    assert 0 < held < 180
    assert pulses(board.do("t 3000")) == [] and board.status["a"][2] == held


def test_run_and_home_reach_every_pose(board):
    board.all_on()
    assert board.send("RUN:90,80,170,60,90,70|100,90,180,54,82,105") == "OK"
    board.run(3000)
    assert board.status["a"] == [100, 90, 180, 54, 82, 105]
    assert board.send("HOME") == "OK"
    board.run(1500)
    assert board.status["a"] == [95, 90, 180, 54, 82, 90]


def test_test_command_stays_inside_limits(board):
    board.all_on()  # J2 đang ở 180, giới hạn trên
    board.do("> TEST:2")
    sent = [t for c, t in pulses(board.run(1500)) if c == 2]
    assert min(sent) < 410 and max(sent) == 410 and board.status["a"][2] == 180


@pytest.mark.parametrize("command,reply", [
    ("SERVO:5:69", "LIMIT"), ("SERVO:5:106", "LIMIT"), ("SERVO:0:181", "LIMIT"), ("SERVO:0:9999", "LIMIT"),
    ("SERVO:0:", "BADNUM"), ("SERVO:0:9x", "BADNUM"), ("SERVO:0:-5", "BADNUM"), ("SERVO:0: 5", "BADNUM"),
    ("SERVO:0:99999999999", "BADNUM"), ("SERVO:6:90", "BADNUM"), ("SERVO::90", "BADNUM"), ("SERVO:0:90:X", "BADCMD"),
    ("SERVO:0", "BADNUM"), ("TEST:9", "BADNUM"), ("TEST:0:X", "BADCMD"),
    ("RUN:", "BADNUM"), ("RUN:1,2,3", "BADNUM"), ("RUN:95,90,180,54,82,90|", "BADNUM"),
    ("RUN:95,90,180,54,82,90|95,90,180,54,82,50", "LIMIT"), ("RUN:" + "|".join(["95,90,180,54,82,90"] * 31), "BADNUM"),
    ("SETMAP:0,1,2,3,4,4", "DUP"), ("SETMAP:0,1,2,3,4,16", "BADNUM"), ("SETMAP:0,1,2", "BADNUM"),
    ("SETMAP:0,1,2,3,4,5,6", "BADNUM"), ("SETCAL:5:90:80:85:1000:2000:0:1", "BADNUM"),
    ("SETCAL:5:70:105:60:1000:2000:0:1", "BADNUM"), ("SETCAL:5:70:105:90:400:2000:0:1", "BADNUM"),
    ("SETCAL:5:70:105:90:1000:2000:2:1", "BADNUM"), ("SETCAL:5:70:105:90:1000:2000:0:3", "BADNUM"),
    ("SETCAL:5:70:105:90:1000:2000:0", "BADNUM"), ("SETCAL:5:95:105:100:1000:2000:0:1", "LIMIT"),
    ("SMOOTH:1,1,1,1,1", "BADNUM"), ("SMOOTH:1,1,1,1,1,2", "BADNUM"), ("SMOOTH:1,1,1,1,1,1,1", "BADNUM"), ("SPEED:24", "BADNUM"), ("SPEED:101", "BADNUM"), ("PAUSE:3001", "BADNUM"), ("PAUSE:", "BADNUM"), ("BELT:START:X", "BADCMD"), ("SETCAL:5:326:361:346:1000:2000:0:1", "BADNUM"),
    ("BELT:SPEED:101", "BADNUM"), ("BELT:GO", "BADCMD"), ("servo:0:90", "BADCMD"), ("", None), ("@x OFF", "BADCMD"),
    ("HOMEX", "BADCMD"), ("OFFX", "BADCMD"), ("SERVO:0:90" + " " * 2000, "BADCMD")])
def test_damaged_commands_change_nothing(board, command, reply):
    board.all_on()
    before = board.status, board.cal
    lines = board.do("> " + command)
    assert lines == ([f"< ERR:{reply}"] if reply else [])
    assert (board.status, board.cal) == before


def test_longest_run_fits(board):
    board.all_on()
    assert board.send("@4294967 RUN:" + "|".join(["100,100,100,100,100,100"] * 30)) == "@4294967 OK"


def test_settings_cut_pwm_first_save_and_survive_reboot(board):
    board.all_on()
    lines = board.do("> SETMAP:6,1,2,3,4,5")
    assert lines == ["ALLOFF", "SAVED", "< OK"]
    assert board.status["on"] == 0
    assert board.do("> SETCAL:5:75:110:90:900:2100:1:2") == ["ALLOFF", "SAVED", "< OK"]
    saved = board.cal
    board.do("boot")
    assert board.cal == saved and saved["map"][0] == 6
    assert [saved[k][5] for k in ("min", "max", "home", "pmin", "pmax", "inv", "done")] == [75, 110, 90, 900, 2100, 1, 2]
    board.send("ENABLE")
    # Đảo chiều: góc 75 phát xung của góc 105
    assert pulses(board.do("> SERVO:5:75:ON")) == [(5, round((900 + 105 * 1200 / 180) * 4096 / 20000))]


def test_limits_and_home_save_without_cutting_a_still_arm(board):
    board.all_on()
    assert board.do("> SETCAL:0:80:120:100:1000:2000:0:1") == ["SAVED", "< OK"]
    assert board.status["j"] == [1] * 6 and board.status["a"][0] == 95  # góc đang giữ không đổi
    assert board.send("SERVO:0:79") == "ERR:LIMIT"
    board.send("SERVO:0:120")
    assert board.do("> SETCAL:0:80:130:100:1000:2000:0:1") == ["< ERR:BUSY"]
    board.run(1500)
    assert board.do("> SETCAL:0:80:119:100:1000:2000:0:1") == ["< ERR:LIMIT"]


def test_done_flags_start_empty_survive_reboot_and_reset_with_the_channel(board):
    assert board.cal["done"] == [0] * 6
    for joint, home in enumerate(board.cal["home"]):
        low, high = (70, 105) if joint == 5 else (0, 180)
        assert board.send(f"SETCAL:{joint}:{low}:{high}:{home}:1000:2000:0:1") == "OK"
    board.do("boot")
    assert board.cal["done"] == [1] * 6
    assert board.send("SETMAP:1,0,2,3,4,5") == "OK"
    assert board.cal["done"] == [0, 0, 1, 1, 1, 1]


def test_speed_and_pause_slow_the_run_down(board):
    def length(command):
        board.send(command)
        ms = 0
        while board.status["busy"]:
            board.do("t 20")
            ms += 20
        return ms
    board.all_on()
    board.send("PAUSE:0")
    fast = length("SERVO:0:55")
    board.send("SPEED:25")
    assert length("SERVO:0:95") == pytest.approx(fast * 4, rel=0.05)
    board.send("SPEED:100")
    path = "RUN:55,90,180,54,82,90|95,90,180,54,82,90"
    without = length(path)
    board.send("PAUSE:1000")
    assert length(path) == pytest.approx(without + 1000, abs=60)  # nghỉ giữa hai bước, không nghỉ sau bước cuối


def test_stop_during_a_pause_cancels_the_next_step(board):
    board.all_on()
    board.send("PAUSE:2000")
    board.send("RUN:90,90,180,54,82,90|0,90,180,54,82,90")
    board.run(1000)
    assert board.status["busy"] == 1 and board.status["a"][0] == 90
    board.send("STOP")
    assert pulses(board.run(3000)) == []


def test_sensor_is_debounced_and_counts_as_blocked_until_seen_clear(board):
    assert board.status["obj"] == 1
    board.do("t 100")
    assert board.status["obj"] == 0
    board.do("obj 1"), board.do("t 60"), board.do("obj 0"), board.do("t 60")
    assert board.status["obj"] == 0
    board.do("obj 1"), board.do("t 100")
    assert board.status["obj"] == 1


def test_auto_belt_stops_itself_at_the_object(board):
    assert board.send("BELT:START:AUTO") == "ERR:OBJ"
    board.do("t 100")
    board.all_on()
    board.send("SERVO:0:60")
    assert board.send("BELT:START:AUTO") == "ERR:BUSY"
    board.run(1500)
    assert board.send("BELT:START:AUTO") == "OK"
    board.run(1000)
    assert board.status["belt"]["rpm"] > 0 and board.status["belt"]["duty"] > 0
    board.do("obj 1")
    lines = board.do("t 100")
    assert "< EVT:OBJ" in lines and belt_duties(lines)[-1] == (0, 0)
    assert board.status["belt"]["run"] == 0
    board.send("BELT:START")  # chạy tay thì cảm biến không dừng băng tải
    board.run(500)
    assert board.status["belt"]["run"] == 1


def test_pc_silence_stops_the_belt(board):
    board.send("BELT:START")
    lines = board.do("t 3000")
    assert "< EVT:SILENT" in lines and belt_duties(lines)[-1] == (0, 0)


def test_failed_cut_or_save_keeps_old_settings(board):
    old = board.cal
    board.do("fail save 1")
    assert board.send("SETMAP:6,1,2,3,4,5") == "ERR:SAVE"
    board.do("fail save 0")
    board.do("fail off 1")
    assert board.do("> SETMAP:6,1,2,3,4,5") == ["OFF-FAIL", "< ERR:PCA"]
    assert board.cal == old


def test_pca_failures_are_reported_and_stop_motion(board):
    board.do("fail start 1")
    assert board.send("ENABLE") == "ERR:PCA" and board.status["on"] == 0
    board.do("fail start 0")
    board.all_on()
    board.send("SERVO:2:0")
    board.do("fail pulse 1")
    lines = board.do("t 100")
    assert "< EVT:PCA" in lines and "ALLOFF" in lines and len(pulses(lines)) == 1
    assert board.status["on"] == 0


def belt_duties(lines):
    return [tuple(map(int, line.split()[1:])) for line in lines if line.startswith("B ")]


@pytest.mark.parametrize("direction,side", [("FWD", 0), ("REV", 1)])
def test_belt_ramps_and_reaches_a_steady_speed(board, direction, side):
    board.send("BELT:SPEED:100")
    assert board.send(f"BELT:DIR:{direction}") == "OK"
    board.send("BELT:START")
    duties = belt_duties(board.run(4000))
    assert all(d[1 - side] == 0 for d in duties)
    values = [d[side] for d in duties]
    assert max(b - a for a, b in zip(values, values[1:])) <= 5
    # 100% = 60 vòng/phút, động cơ giả quay 0,4 vòng/phút mỗi nấc. Chạy lùi không được vọt lên tối đa.
    assert abs(values[-1] * 0.4 - 60) < 3 and board.status["belt"]["run"] == 1


def test_belt_stall_stops_it(board):
    board.do("jam 1")
    board.send("BELT:START")
    lines = board.run(4000)
    assert "< EVT:STALL" in lines and belt_duties(lines)[-1] == (0, 0)
    assert board.status["belt"]["run"] == 0


def test_belt_direction_needs_stop_and_waits_before_reversing(board):
    board.send("BELT:START")
    board.run(1000)
    assert board.send("BELT:DIR:REV") == "ERR:BELT_RUN"
    board.send("BELT:STOP")
    assert board.send("BELT:DIR:REV") == "OK"
    board.send("BELT:START")
    assert belt_duties(board.run(750)) == []
    assert belt_duties(board.run(500))[-1][1] > 0


# ---------- cân ----------
def scale(board):
    return json.loads(board.send("SCALE")[6:])


def zeroed(board):
    board.run(1500)
    assert board.send("SCALE:ZERO") == "OK" and scale(board)["zeroing"] == 1 and scale(board)["g"] is None
    board.run(1500)


def test_scale_weighs_only_after_zero_and_settles(board):
    assert scale(board)["health"] == "starting"
    board.run(1500)
    assert scale(board) == {"health": "ok", "zero": 0, "zeroing": 0, "stable": 0, "cal": 0, "factor": 99.713, "g": None}
    zeroed(board)
    board.run(5000)
    assert scale(board)["g"] == 0 and scale(board)["stable"] == 1
    board.do(f"raw {1000 + 49857}")
    board.run(2500)
    assert scale(board)["g"] == 500 and scale(board)["stable"] == 0  # vừa đặt lên
    board.run(5000)
    assert scale(board)["g"] == 500 and scale(board)["stable"] == 1
    board.do("raw -98713")
    board.run(3000)
    assert scale(board)["g"] == -1000


@pytest.mark.parametrize("fault,health", [("scale off", "timeout"), ("scale stuck", "stuck"),
                                          ("raw 8388607", "saturated"), ("raw -8388608", "saturated")])
def test_scale_faults_hide_the_number_and_recover(board, fault, health):
    zeroed(board)
    board.do(fault)
    board.run(1500)
    assert scale(board)["health"] == health and scale(board)["g"] is None and scale(board)["stable"] == 0
    assert board.send("SCALE:ZERO") == board.send("SCALE:CAL:500") == "ERR:SCALE_FAULT"
    board.do("scale ok"), board.do("raw 1000")
    board.run(2500)
    assert scale(board)["health"] == "ok" and scale(board)["g"] == 0


def test_scale_calibration_is_guarded_and_survives_a_reset(board):
    board.run(1500)
    assert board.send("SCALE:CAL:500") == "ERR:SCALE_ZERO"
    zeroed(board)
    assert board.send("SCALE:CAL:500") == "ERR:SCALE_MOVE"
    board.run(5000)
    assert board.send("SCALE:CAL:500") == "ERR:SCALE_LIGHT"
    board.do("raw 51798")  # 500 g với hệ số 101,596
    board.run(7000)
    assert board.send("SCALE:CAL:50") == board.send("SCALE:CAL:5000") == "ERR:SCALE_WEIGHT"
    board.do("fail save 1")
    assert board.send("SCALE:CAL:500") == "ERR:SAVE" and scale(board)["cal"] == 0
    board.do("fail save 0")
    before = board.cal
    assert board.send("SCALE:CAL:500") == "OK"
    assert scale(board)["g"] == 500 and scale(board)["factor"] == 101.596 and board.cal == before
    board.do("boot")
    assert scale(board)["factor"] == 101.596 and scale(board)["cal"] == 1 and scale(board)["zero"] == 0


def test_scale_never_touches_servos_or_belt(board):
    lines = board.do("> SCALE") + board.run(1500) + board.do("> SCALE:ZERO") + board.run(7000)
    board.do("raw 50857")
    lines += board.run(7000) + board.do("> SCALE:CAL:500") + board.run(500)
    assert not [line for line in lines if line.startswith(("P ", "B ", "ALLOFF", "SAVED"))]
    board.all_on()
    assert board.send("SERVO:0:60") == "OK" and board.send("SCALE:CAL:500") == "ERR:BUSY"


def test_broken_scale_does_not_slow_motion_or_the_cut(board):
    board.all_on()
    times = []
    for mode in ("ok", "off", "stuck"):
        board.do("scale " + mode)
        board.run(1500)
        assert board.send("SERVO:0:60") == "OK"
        ms = 0
        while board.status["busy"]:
            board.do("t 10")
            ms += 10
        times.append(ms)
        assert board.send("SERVO:0:95") == "OK"
        board.run(3000)
    assert max(times) - min(times) <= 10
    assert board.send("OFF") == "OK" and board.send("CHANNELS") == "CHANNELS:" + "0" * 16


def test_scale_pins():
    code = (FIRMWARE / "src" / "main.cpp").read_text(encoding="utf-8")
    assert "kScaleDt = 15, kScaleSck = 16" in code and "INPUT_PULLUP" in code


def test_fake_board_answers_like_the_firmware(board):
    fake = FakeBoard("GIA-MOI")
    fake.read(1000)
    board.do("t 100")
    for command in ["SCALE", "SCALE:ZERO", "SCALE:CAL:500", "SCALE:CAL:0", "SCALE:CAL:99999", "SCALE:X", "STATUS", "GETCAL", "SERVO:0:90", "ENABLE", "SERVO:0:90", "TEST:1", "HOME", "SERVO:0:181:ON",
                    "SERVO:0:90:ON", "BELT:START", "BELT:DIR:REV", "BELT:SPEED:55", "STATUS", "OFF", "STATUS", "BELT:DIR:REV",
                    "SETMAP:0,0,2,3,4,5", "SETMAP:7,1,2,3,4,5", "ENABLE", "CHANNELS", "SERVO:0:90:ON", "CHANNELS", "OFF", "CHANNELS", "SETCAL:5:75:110:90:1000:2000:1:1", "SETCAL:5:75:110:95:1000:2000:1:2",
                    "SETCAL:5:75:110:120:1000:2000:1:2", "SPEED:50", "SPEED:20", "SMOOTH:1,1,1,1,1,0", "SMOOTH:1,1", "PAUSE:100", "PAUSE:9999", "GETCAL", "STATUS",
                    "STOP", "XYZ", "SERVO:9:1", "BELT:GO"]:
        fake.write(b"@7 " + command.encode() + b"\n")
        fake_reply, real = fake.read(1000).decode().strip(), board.send("@7 " + command)
        if "{" in real:
            fake_reply, real = (json.loads(r.split(":", 1)[1]) for r in (fake_reply, real))
            for reply in (fake_reply, real):  # số đo của động cơ phụ thuộc thời gian chạy
                if "belt" in reply:
                    assert reply["belt"].pop("rpm") >= 0 and reply["belt"].pop("duty") >= 0
        assert fake_reply == real, command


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


# ---------- máy chủ nói chuyện với firmware thật ----------
class SimSerial:
    """arm_logic.h thật sau giao diện pyserial, chạy theo đồng hồ thật."""

    def __init__(self, board):
        self.board, self.lock, self.out, self.last = board, threading.Lock(), b"", time.monotonic()

    def _do(self, text):
        for line in self.board.do(text):
            if line.startswith("< "):
                self.out += line[2:].encode() + b"\r\n"

    def _advance(self):
        ms = int((time.monotonic() - self.last) * 1000)
        if ms:
            self.last += ms / 1000
            self._do(f"t {ms}")

    def write(self, data):
        with self.lock:
            self._advance()
            self._do("> " + data.decode().rstrip("\n"))

    def read(self, _size):
        with self.lock:
            self._advance()
            data, self.out = self.out, b""
        if not data:
            time.sleep(0.01)
        return data

    def flush(self):
        pass

    def close(self):
        pass


def test_server_drives_the_real_firmware_logic(board, tmp_path, monkeypatch):
    """Cài đặt cả 6 khớp, dạy, chạy rồi tắt, qua đúng logic firmware thật."""
    monkeypatch.setattr(hmi2, "JOINT_GAP_S", 0)
    app = hmi2.Hmi(tmp_path, lambda port: SimSerial(board), lambda: [{"device": "COM9", "description": "", "arm": True}])

    def do(action, /, **body):
        assert app.act(action, body), (action, body, app.error)
    try:
        do("start")
        assert app.fw == "2.4.0" and app.cal["done"] == [0] * 6
        do("setup_begin")
        for joint in range(6):
            do("setup_on")
            for delta in [-1] * 5 + [-3] * (8 if joint == 2 else 1):  # J2 bắt đầu ở 180, cuối hành trình
                do("setup_nudge", delta=delta)
            do("setup_mark")
            for delta in [1] * 5 + [3] * 3:
                do("setup_nudge", delta=delta)
            do("setup_mark")
            do("setup_mark")
            assert app.cal["done"][joint] == 1 and app.status["j"][:joint + 1] == [1] * (joint + 1)
            do("setup_next")
        assert app.setup is None and app.snapshot()["at_home"]
        do("seq_new"), do("step_save", name="Bài 1")
        do("nudge", joint=0, delta=-5), do("step_save", name="Bài 1")
        do("seq_run", name="Bài 1")
        assert app.status["busy"] == 1
        do("stop"), do("park")
        app._settle(app.off_gen)
        do("park_off")
        assert app.status["on"] == 0 and not app.snapshot()["may_jump"]
        do("map", joint=0, channel=9)
        assert app.cal["map"][0] == 9 and app.cal["done"] == [0, 1, 1, 1, 1, 1]
        do("belt", op="START"), do("belt", op="STOP")
        app.watch_scale(), do("scale_zero")
        assert app.scale["zeroing"] == 1
        board.do("fail off 1")
        assert not app.act("off", {}) and app.error == hmi2.OFF_FAILED
    finally:
        app.close()


# ---------- nạp firmware ----------
@pytest.fixture
def detect():
    spec = importlib.util.spec_from_file_location("detect_port", FIRMWARE / "detect_port.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_detect_port_picks_exactly_one_ch343(detect):
    board = ("COM12", "USB VID:PID=1A86:55D3 SER=1")
    bluetooth = ("COM3", "BTHENUM\\{00001101}")
    assert detect.pick_port([bluetooth, board]) == ("COM12", "")
    assert detect.pick_port([bluetooth])[0] is None
    assert detect.pick_port([board, ("COM13", board[1])])[0] is None
    assert detect.pick_port([board, ("COM13", board[1])], "COM13") == ("COM13", "")
    assert detect.pick_port([bluetooth, board], "COM3")[0] is None


def test_upload_never_erases_and_never_writes_nvs():
    text = "".join(p.read_text(encoding="utf-8").lower() for p in
                   (FIRMWARE / "platformio.ini", FIRMWARE / "detect_port.py", ROOT / "hmi2" / "flash.bat"))
    assert "erase" not in text
    command = hmi2.pio_upload("COM9")
    assert command[1:] == ["run", "-d", str(FIRMWARE), "-t", "upload", "--upload-port", "COM9"]


@pytest.mark.parametrize("output,code,expected", [
    ("Writing at 0x00000000... (100 %)\nWriting at 0x00010000... (40 %)\nWriting at 0x00020000... (100 %)", 0, ""),
    ("A fatal error occurred: Could not open port COM9, the port is busy", 2, "Cổng đang bận"),
    ("A fatal error occurred: Failed to connect to ESP32-S3: No serial data received.", 2, "Giữ nút BOOT"),
    ("LỖI: COM9 không phải mạch CH343", 1, "không phải mạch CH343")])
def test_hmi_flash_reports_pio_results(tmp_path, output, code, expected):
    bench = FakeBench()
    script = f"import sys; print({output!r}); sys.exit({code})"
    app = hmi2.Hmi(tmp_path, bench.opener, bench.ports, lambda port: [sys.executable, "-c", script])
    try:
        app.act("start", {})
        assert app.act("flash", {"vplus_off": True})
        deadline = time.monotonic() + 10
        while app.flash["running"] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert app.flash["result"] == ("fail" if code else "ok")
        assert expected in app.error if expected else app.error == "" and app.fw and app.flash["pct"] == 100
    finally:
        app.close()


@pytest.mark.skipif(os.name != "nt", reason="flash.bat chỉ chạy trên Windows")
@pytest.mark.parametrize("answer,code,expected,called", [
    ("C", 0, "NẠP THÀNH CÔNG", True), ("C", 1, "THẤT BẠI", True), ("", 0, "Đã hủy", False)])
def test_flash_bat_with_fake_pio(tmp_path, answer, code, expected, called):
    fake, log = tmp_path / "pio.bat", tmp_path / "log.txt"
    fake.write_text(f'@echo off\r\necho %*>"{log}"\r\nexit /b {code}\r\n', encoding="ascii")
    result = subprocess.run(["cmd", "/c", str(ROOT / "hmi2" / "flash.bat")], input=f"{answer}\r\n\r\n".encode(),
                            env={**os.environ, "PIO": str(fake)}, capture_output=True, timeout=20)
    assert expected in result.stdout.decode("utf-8", "replace")
    assert result.returncode == (0 if called and not code else 1)
    assert log.exists() == called
    if called:
        assert log.read_text().split() == ["run", "-d", "firmware", "-t", "upload"]
