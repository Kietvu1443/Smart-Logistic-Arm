"""Kịch bản an toàn cho firmware/old/arm_control.

Chạy trên 2 backend:
- "py": tools/arm_sim.py (bản dịch Python của arm_logic.cpp), luôn chạy.
- "cpp": firmware/old/arm_control/src/arm_logic.cpp thật, biên dịch cùng test/host_sim.cpp bằng g++/clang++
  (hoặc `python -m ziglang c++`). Bỏ qua nếu máy không có trình biên dịch C++ cho host.
test_backends_identical so sánh từng dòng in ra của hai bản để bắt lệch khi sửa một bên.
"""
import os
import shutil
import subprocess
import sys

import pytest

from tools.arm_sim import MockFirmware, ticks_from_us

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = os.path.join(ROOT, "firmware", "old", "arm_control")


def _compiler():
    for c in ("g++", "clang++"):
        if shutil.which(c):
            return [c]
    try:
        import ziglang  # noqa: F401
        return [sys.executable, "-m", "ziglang", "c++"]
    except ImportError:
        return None


@pytest.fixture(scope="session")
def cpp_exe(tmp_path_factory):
    cc = _compiler()
    if cc is None:
        pytest.skip("không có trình biên dịch C++ cho host (g++/clang++/ziglang): chỉ chạy backend Python")
    exe = str(tmp_path_factory.mktemp("sim") / ("host_sim.exe" if os.name == "nt" else "host_sim"))
    r = subprocess.run(cc + ["-std=c++11", "-O1", "-I", os.path.join(FW, "src"), os.path.join(FW, "test", "host_sim.cpp"),
                             os.path.join(FW, "src", "arm_logic.cpp"), "-o", exe], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return exe


class PyBoard:
    def __init__(self):
        self.fw = MockFirmware()
        self.boot = self.fw.boot_lines

    def send(self, line):
        return self.fw.feed(line)

    def close(self):
        pass


class CppBoard:
    def __init__(self, exe):
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  encoding="utf-8", bufsize=1)
        self.boot = self._read()

    def _read(self):
        out = []
        while True:
            ln = self.p.stdout.readline()
            assert ln, "host_sim thoát bất thường"
            ln = ln.rstrip("\r\n")
            if ln == ".":
                return out
            out.append(ln)

    def send(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        return self._read()

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=5)


@pytest.fixture(params=["py", "cpp"])
def board(request):
    b = PyBoard() if request.param == "py" else CppBoard(request.getfixturevalue("cpp_exe"))
    yield b
    b.close()


# ---- tiện ích ----
def kv(line):
    return dict(t.split("=", 1) for t in line.split()[1:] if "=" in t)


def last(lines, prefix):
    hits = [ln for ln in lines if ln.startswith(prefix)]
    assert hits, "không có dòng '%s' trong %r" % (prefix, lines)
    return hits[-1]


def state(b):
    return kv(last(b.send("STATUS"), "ST "))


def pca(b):
    """(mode1, prescale, {kênh: ticks} các kênh đang xuất PWM) đọc trực tiếp từ PCA9685 giả."""
    d = kv(last(b.send("#dump"), "SIM "))
    on = {} if d["on"] == "-" else {int(a): int(t) for a, t in (x.split(":") for x in d["on"].split(","))}
    return int(d["mode1"], 16), int(d["pre"], 16), on


def armed(b, j=0, lim=(1000, 2000, 45, 135)):
    assert last(b.send("SEL %d" % j), "OK SEL")
    assert last(b.send("LIM %d %d %d %d %d" % ((j,) + lim)), "OK LIM")
    b.send("HB")
    assert b.send("ARM")[0] == "OK ARM"


def settle(b, ms):
    """Cho thời gian trôi mà vẫn giữ heartbeat; trả các dòng in ra."""
    out = []
    while ms > 0:
        out += b.send("HB")
        out += b.send("#t %d" % min(ms, 200))
        ms -= 200
    return out


def init(b, j, us):
    out = b.send("INIT %d %d CONFIRM" % (j, us))
    assert out[0].startswith("OK INIT j=%d us=%d" % (j, us)), out
    return out


# ---- khởi động ----
def test_startup_outputs_off_50hz_verified(board):
    assert "PCA cfg=OK mode1=0x31 mode2=0x04 prescale=0x79" in board.boot
    st = kv(last(board.boot, "ST "))
    assert (st["state"], st["reason"], st["out"], st["active"]) == ("DISARMED", "BOOT", "OFF", "-1")
    mode1, pre, on = pca(board)
    assert mode1 & 0x10 and pre == 121 and on == {}
    assert all("init=0" in ln and "lim=0" in ln for ln in board.send("LIMITS"))


def test_startup_turns_off_pwm_left_running_before_mcu_reset(board):
    board.send("#pca preset 8 307")
    assert pca(board)[2] == {8: 307}
    out = board.send("#reset")
    assert "PCA cfg=OK mode1=0x31 mode2=0x04 prescale=0x79" in out
    mode1, _, on = pca(board)
    assert on == {} and mode1 & 0x10


def test_startup_i2c_failure_latches_fault_without_claiming_off(board):
    board.send("#i2c fail")
    out = board.send("#reset")
    assert any(ln.startswith("PCA cfg=FAIL") for ln in out)
    assert "EVT FAULT op=BOOT_CFG out=UNCONFIRMED" in out
    board.send("HB")
    assert board.send("ARM")[0] == "ERR ARM FAULT"
    assert "ERR CLEAR I2C out=UNCONFIRMED" in board.send("CLEAR")
    board.send("#i2c ok")
    out = board.send("CLEAR")
    assert "OK CLEAR" in out
    st = state(board)
    assert (st["state"], st["reason"], st["out"]) == ("DISARMED", "FAULT_CLEARED", "OFF")


def test_no_motion_and_no_arm_without_heartbeat(board):
    board.send("SEL 0")
    board.send("LIM 0 1000 2000 45 135")
    assert board.send("ARM")[0] == "ERR ARM NO_HEARTBEAT"
    board.send("HB")
    board.send("#t 1100")
    assert board.send("ARM")[0] == "ERR ARM NO_HEARTBEAT"   # heartbeat cũ quá 1 s
    assert pca(board)[2] == {}


# ---- INIT ----
def test_invalid_init_rejected_and_nothing_moves(board):
    assert board.send("INIT 0 1500 CONFIRM")[0] == "ERR INIT NOT_ARMED"
    board.send("SEL 1")
    board.send("LIM 1 1000 2000 45 135")
    board.send("HB")
    assert board.send("ARM")[0] == "OK ARM"
    assert board.send("INIT 1 1500")[0] == "ERR INIT NO_CONFIRM"
    assert board.send("INIT 1 1500 YES")[0] == "ERR INIT NO_CONFIRM"
    assert board.send("INIT 0 1500 CONFIRM")[0] == "ERR INIT NOT_SELECTED sel=1"
    assert board.send("INIT 9 1500 CONFIRM")[0] == "ERR INIT BAD_JOINT"
    assert board.send("INIT 1 abc CONFIRM")[0] == "ERR INIT BAD_ARGS"
    assert board.send("INIT 1 999 CONFIRM")[0].startswith("ERR INIT OUT_OF_RANGE")
    assert board.send("INIT 1 2001 CONFIRM")[0].startswith("ERR INIT OUT_OF_RANGE")
    board.send("SEL 2")    # khớp chưa xác nhận giới hạn: không có xung mặc định nào được chấp nhận
    assert board.send("INIT 2 1500 CONFIRM")[0] == "ERR INIT LIM_UNCONFIRMED"
    assert pca(board)[2] == {}


def test_init_rejects_pulse_inside_us_range_but_outside_angle_range(board):
    armed(board, 0, (1000, 2000, 80, 100))
    assert board.send("INIT 0 1200 CONFIRM")[0] == "ERR INIT OUT_OF_RANGE us=1200 deg=36.0"
    assert pca(board)[2] == {}


def test_init_and_steps_write_exact_pulses(board):
    armed(board)
    init(board, 0, 1500)
    assert pca(board)[2] == {0: ticks_from_us(1500)}
    assert board.send("STEP 0 5")[0] == "OK STEP j=0 us=1528 deg=95.0"
    assert board.send("STEP 0 -2")[0] == "OK STEP j=0 us=1517 deg=93.0"
    assert board.send("STEP 0 1")[0] == "OK STEP j=0 us=1522 deg=94.0"
    settle(board, 2000)
    assert pca(board)[2] == {0: ticks_from_us(1522)}
    for bad in ("STEP 0 3", "STEP 0 0", "STEP 0 10", "STEP 0 -4", "STEP 0 1.5", "STEP 0 +1x"):
        assert board.send(bad)[0] == "ERR STEP BAD_STEP", bad
    assert board.send("INIT 0 1500 CONFIRM")[0] == "ERR INIT ALREADY_INIT"
    assert pca(board)[2] == {0: ticks_from_us(1522)}


# ---- giới hạn ----
def test_limit_violation_rejected_not_clamped(board):
    armed(board)                                  # 1000-2000 µs, 45-135°
    init(board, 0, 1745)                          # 134.1°
    assert board.send("STEP 0 1")[0] == "ERR STEP OUT_OF_RANGE us=1751 deg=135.1"
    assert board.send("STEP 0 5")[0].startswith("ERR STEP OUT_OF_RANGE")
    assert pca(board)[2] == {0: ticks_from_us(1745)}    # không kẹp, không đổi
    assert board.send("STEP 0 -5")[0].startswith("OK STEP")


def test_pulse_limit_rejected_at_lower_bound(board):
    armed(board, 0, (1100, 2000, 0, 180))
    init(board, 0, 1100)                          # 18.0°: chặn bởi giới hạn µs, góc vẫn hợp lệ
    assert board.send("STEP 0 -1")[0] == "ERR STEP OUT_OF_RANGE us=1094 deg=17.0"
    assert pca(board)[2] == {0: ticks_from_us(1100)}


def test_lim_validation_and_only_when_disarmed(board):
    for bad in ("LIM 0 2000 1000 0 180", "LIM 0 400 2000 0 180", "LIM 0 1000 2600 0 180",
                "LIM 0 1000 2000 90 90", "LIM 0 1000 2000 0 181"):
        assert board.send(bad)[0] == "ERR LIM BAD_LIMITS", bad
    assert board.send("LIM 0 1000 1100 170 180")[0] == "ERR LIM BAD_LIMITS no_overlap"
    assert board.send("LIM 7 1000 2000 0 180")[0] == "ERR LIM BAD_JOINT"
    assert board.send("LIM 0 1000 2000")[0] == "ERR LIM BAD_ARGS"
    armed(board)
    assert board.send("LIM 0 1100 1900 0 180")[0] == "ERR LIM NOT_DISARMED"


# ---- chuyển khớp: chỉ 1 kênh ----
def test_joint_switching_one_channel_at_a_time(board):
    board.send("SEL 1")
    board.send("LIM 1 1000 2000 45 135")
    armed(board, 0)
    init(board, 0, 1500)
    assert board.send("SEL 1")[0] == "ERR SEL BUSY active=0"
    assert board.send("INIT 1 1500 CONFIRM")[0] == "ERR INIT NOT_SELECTED sel=0"
    assert board.send("REL")[0] == "OK REL j=0"
    assert pca(board)[2] == {}
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_INIT"    # REL hủy khởi tạo
    assert board.send("SEL 1")[0] == "OK SEL j=1 ch=1"
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_SELECTED sel=1"
    init(board, 1, 1600)
    assert pca(board)[2] == {1: ticks_from_us(1600)}
    board.send("REL")
    board.send("SEL 2")
    assert board.send("SEL 0")[0] == "OK SEL j=0 ch=0"
    init(board, 0, 1400)
    assert pca(board)[2] == {0: ticks_from_us(1400)}


def test_channel_mapping_uses_ch8_for_joint2(board):
    board.send("SEL 2")
    board.send("LIM 2 1000 2000 45 135")
    board.send("HB")
    board.send("ARM")
    init(board, 2, 1500)
    assert pca(board)[2] == {8: ticks_from_us(1500)}


# ---- heartbeat ----
def test_heartbeat_loss_disarms_and_invalidates(board):
    armed(board)
    init(board, 0, 1500)
    board.send("#t 600")
    for bad in ("hb", "HB 1", "HBB", "HB HB", "STATUS", "LIMITS", "HELP"):
        board.send(bad)                       # không lệnh nào trong đây được làm mới watchdog
    out = board.send("#t 450")
    assert "EVT SAFE state=DISARMED reason=WATCHDOG out=OFF" in out
    mode1, _, on = pca(board)
    assert on == {} and mode1 & 0x10
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_ARMED"
    board.send("HB")
    assert board.send("ARM")[0] == "OK ARM"
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_INIT"


def test_regular_heartbeat_keeps_armed(board):
    armed(board)
    init(board, 0, 1500)
    for _ in range(10):
        board.send("#t 400")
        board.send("HB")
    st = state(board)
    assert (st["state"], st["active"], st["out"]) == ("ARMED", "0", "ON")


# ---- lệnh sai ----
def test_malformed_commands_change_nothing(board):
    armed(board)
    init(board, 0, 1500)
    before = (state(board), pca(board))
    cases = {"arm": "ERR ? UNKNOWN", "X" * 65: "ERR ? TOO_LONG max=64", "ARM\x01": "ERR ? BAD_CHARS",
             "STEP 0 5é": "ERR ? BAD_CHARS", "STEP 0": "ERR STEP BAD_ARGS", "SEL -1": "ERR SEL BAD_JOINT",
             "SEL": "ERR SEL BAD_ARGS", "A B C D E F G H I": "ERR A BAD_ARGS", "STATUS 1": "ERR STATUS BAD_ARGS",
             "REL now": "ERR REL BAD_ARGS", "CLEAR": "ERR CLEAR NOT_FAULT", "ARM": "ERR ARM ALREADY_ARMED"}
    for line, want in cases.items():
        board.send("HB")
        assert board.send(line)[0] == want, line
    assert board.send("") == []
    after = (state(board), pca(board))
    assert before[1] == after[1]
    assert before[0]["state"] == after[0]["state"] == "ARMED" and after[0]["active"] == "0"


# ---- lỗi I2C ----
def test_i2c_failure_during_step_latches_fault_outputs_confirmed_off(board):
    armed(board)
    init(board, 0, 1500)
    board.send("STEP 0 1")
    board.send("HB")
    board.send("#i2c failnext 1")
    out = board.send("#t 100")                     # lỗi ghi xung khi đang nội suy
    assert "EVT FAULT op=MOVE out=OFF" in out
    assert pca(board)[2] == {}
    board.send("HB")
    assert board.send("ARM")[0] == "ERR ARM FAULT"
    assert board.send("STEP 0 1")[0] == "ERR STEP FAULT"
    assert board.send("SEL 1")[0] == "ERR SEL FAULT"
    board.send("#t 3000")
    assert state(board)["state"] == "FAULT"          # chốt, không tự xóa
    assert "OK CLEAR" in board.send("CLEAR")
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_ARMED"


def test_i2c_bus_dead_reports_unconfirmed(board):
    armed(board)
    init(board, 0, 1500)
    board.send("STEP 0 1")
    board.send("HB")
    board.send("#i2c fail")
    out = board.send("#t 100")
    assert "EVT FAULT op=MOVE out=UNCONFIRMED" in out
    assert state(board)["out"] == "UNCONFIRMED"
    assert board.send("STOP")[0] == "OK STOP state=FAULT out=UNCONFIRMED"   # không nói dối là đã tắt
    board.send("#i2c ok")
    assert board.send("STOP")[0] == "OK STOP state=FAULT out=OFF"
    assert pca(board)[2] == {}


def test_pca_power_loss_detected_by_health_check(board):
    armed(board)
    init(board, 0, 1500)
    board.send("#pca reset")
    out = board.send("#t 600")
    assert "EVT FAULT op=HEALTH out=OFF" in out
    assert state(board)["state"] == "FAULT"


def test_i2c_failure_on_arm_latches_fault(board):
    board.send("HB")
    board.send("#i2c failnext 1")
    out = board.send("ARM")
    assert "EVT FAULT op=ARM out=OFF" in out


# ---- STOP ----
def test_stop_latches_and_requires_rearm_and_reinit(board):
    armed(board)
    init(board, 0, 1500)
    out = board.send("STOP")
    assert "EVT SAFE state=STOPPED reason=STOP out=OFF" in out and out[-1] == "OK STOP state=STOPPED out=OFF"
    mode1, _, on = pca(board)
    assert on == {} and mode1 & 0x10
    for line, want in (("STEP 0 1", "ERR STEP NOT_ARMED"), ("INIT 0 1500 CONFIRM", "ERR INIT NOT_ARMED")):
        assert board.send(line)[0] == want
    for _ in range(5):
        board.send("HB")
        board.send("#t 500")
    assert state(board)["state"] == "STOPPED"        # heartbeat không tự bỏ chốt
    board.send("HB")
    assert board.send("ARM")[0] == "OK ARM"
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_INIT"


def test_stop_with_garbage_still_stops(board):
    armed(board)
    init(board, 0, 1500)
    out = board.send("STOP now please")
    assert out[0] == "ERR STOP BAD_ARGS (executed anyway)" and out[-1] == "OK STOP state=STOPPED out=OFF"
    assert pca(board)[2] == {}


def test_disarm_invalidates(board):
    armed(board)
    init(board, 0, 1500)
    assert board.send("DISARM")[-1] == "OK DISARM state=DISARMED out=OFF"
    board.send("HB")
    board.send("ARM")
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_INIT"


# ---- kết nối lại ----
def test_reconnect_does_not_resume_motion(board):
    armed(board)
    init(board, 0, 1500)
    out = board.send("#t 1100")                     # host biến mất
    assert "EVT SAFE state=DISARMED reason=WATCHDOG out=OFF" in out
    for _ in range(4):                              # host nối lại, gửi HB, không ARM
        board.send("HB")
        board.send("#t 300")
    st = state(board)
    assert (st["state"], st["active"], st["out"]) == ("DISARMED", "-1", "OFF")
    assert pca(board)[2] == {}
    assert board.send("STEP 0 1")[0] == "ERR STEP NOT_ARMED"


def test_mcu_reset_forgets_limits_and_init(board):
    armed(board)
    init(board, 0, 1500)
    board.send("#reset")
    assert pca(board)[2] == {}
    board.send("SEL 0")
    board.send("HB")
    assert board.send("ARM")[0] == "OK ARM"
    assert board.send("INIT 0 1500 CONFIRM")[0] == "ERR INIT LIM_UNCONFIRMED"


# ---- chuyển động chậm (nội suy) ----
def test_step_interpolates_at_default_speed(board):
    armed(board)
    init(board, 0, 1500)
    assert board.send("STEP 0 5")[0] == "OK STEP j=0 us=1528 deg=95.0"
    assert pca(board)[2] == {0: ticks_from_us(1500)}          # chưa nhảy tới đích
    out = settle(board, 600)
    mid = pca(board)[2][0]
    assert ticks_from_us(1500) < mid < ticks_from_us(1528)
    assert not any("done=1" in ln for ln in out)
    assert any(ln.startswith("POS j=0") and "tgt=95.0 done=0" in ln for ln in out)
    out = settle(board, 600)                                  # 5° ở 5°/s = 1.0 s
    assert "POS j=0 us=1528 deg=95.0 tgt=95.0 done=1" in out
    assert pca(board)[2] == {0: ticks_from_us(1528)}


def test_speed_command(board):
    assert board.send("SPD 4")[0] == "ERR SPD BAD_SPEED min=5 max=30"
    assert board.send("SPD 31")[0] == "ERR SPD BAD_SPEED min=5 max=30"
    assert board.send("SPD x")[0] == "ERR SPD BAD_SPEED min=5 max=30"
    assert board.send("SPD")[0] == "ERR SPD BAD_ARGS"
    assert state(board)["spd"] == "5"
    assert board.send("SPD 30")[0] == "OK SPD dps=30"
    armed(board)
    init(board, 0, 1500)
    board.send("STEP 0 5")
    out = settle(board, 200)                                  # 5° ở 30°/s ≈ 0.17 s
    assert "POS j=0 us=1528 deg=95.0 tgt=95.0 done=1" in out


def test_stop_and_watchdog_during_motion(board):
    armed(board)
    init(board, 0, 1500)
    board.send("STEP 0 5")
    settle(board, 400)
    out = board.send("STOP")
    assert out[-1] == "OK STOP state=STOPPED out=OFF"
    board.send("#t 2000")
    assert pca(board)[2] == {}                                # không còn ghi xung sau STOP
    board.send("HB")
    board.send("ARM")
    init(board, 0, 1500)
    board.send("STEP 0 5")
    board.send("STEP 0 5")
    out = board.send("#t 1100")                               # không HB trong lúc đang chạy
    assert "EVT SAFE state=DISARMED reason=WATCHDOG out=OFF" in out
    board.send("#t 1000")
    assert pca(board)[2] == {}


def test_i2c_fault_during_motion(board):
    armed(board)
    init(board, 0, 1500)
    board.send("STEP 0 5")
    board.send("HB")
    board.send("#i2c failnext 1")
    out = board.send("#t 100")
    assert "EVT FAULT op=MOVE out=OFF" in out
    assert pca(board)[2] == {}


def test_target_limit_checked_while_moving(board):
    armed(board)                                              # 45-135°
    init(board, 0, 1500)
    for _ in range(9):
        assert board.send("STEP 0 5")[0].startswith("OK STEP")   # đích 135°
    assert board.send("STEP 0 1")[0] == "ERR STEP OUT_OF_RANGE us=1756 deg=136.0"
    out = settle(board, 9400)
    assert "POS j=0 us=1750 deg=135.0 tgt=135.0 done=1" in out
    assert pca(board)[2] == {0: ticks_from_us(1750)}


# ---- hai backend phải in giống hệt nhau ----
SCRIPT = ["STATUS", "SEL 0", "LIM 0 1000 2000 45 135", "ARM", "HB", "ARM", "INIT 0 1500 CONFIRM", "STEP 0 5",
          "HB", "#t 333", "SPD 17", "STEP 0 -2", "HB", "#t 517", "HB", "#t 401", "SPD 5",
          "STEP 0 -1", "STEP 0 2", "SEL 1", "#t 700", "HB", "#t 700", "STEP 0 1", "#t 600", "HB", "ARM", "STEP 0 1",
          "#i2c failnext 2", "INIT 0 1200 CONFIRM", "CLEAR", "#i2c fail", "STOP", "CLEAR", "#i2c ok", "CLEAR",
          "#pca preset 3 200", "#t 600", "CLEAR", "#reset", "LIMITS", "xyz", "X" * 70, "#dump", "#t 2000"]


def test_backends_identical(cpp_exe):
    py, cpp = PyBoard(), CppBoard(cpp_exe)
    try:
        assert py.boot == cpp.boot
        for line in SCRIPT:
            assert py.send(line) == cpp.send(line), line
    finally:
        cpp.close()
