"""HMI 2.0: máy chủ chạy với board giả, không cần phần cứng."""
import json
import threading
import time
from http.client import HTTPConnection

import pytest

from tests.hmi2_fake_board import FakeBench, FakeBoard

import server as hmi2  # hmi2_fake_board đã thêm thư mục hmi2 vào sys.path


@pytest.fixture
def bench():
    return FakeBench()


@pytest.fixture
def hmi(bench, tmp_path):
    app = hmi2.Hmi(tmp_path / "poses.json", bench.opener, bench.ports, bench.flash_cmd)
    yield app
    app.close()


def wait(check, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("hết thời gian chờ")


def connect(hmi, port="GIA-TOT"):
    return hmi.act("connect", {"port": port})


def all_on(hmi):
    assert connect(hmi) and hmi.act("enable", {})
    for joint, angle in enumerate([95, 90, 180, 54, 82, 90]):
        assert hmi.act("servo", {"joint": joint, "angle": angle, "confirm": True}), hmi.error


def test_connect_sends_no_motion_and_starts_off(hmi, bench):
    assert connect(hmi)
    assert hmi.snapshot()["status"]["on"] == 0
    assert {c.split(" ")[1] for c in bench.boards["GIA-TOT"].received} <= {"HELLO", "GETCAL", "STATUS"}


def test_enable_sends_no_pulse_and_first_move_needs_confirm(hmi):
    connect(hmi)
    assert not hmi.act("servo", {"joint": 0, "angle": 90})
    assert "BẬT SERVO" in hmi.error
    hmi.act("enable", {})
    assert hmi.status["j"] == [0] * 6
    assert not hmi.act("servo", {"joint": 0, "angle": 90})
    assert hmi.act("servo", {"joint": 0, "angle": 90, "confirm": True})
    assert hmi.status["j"] == [1, 0, 0, 0, 0, 0]
    assert not hmi.act("home", {})
    assert "6 khớp" in hmi.error


@pytest.mark.parametrize("angle", [69, 106, "90", 90.0, True, None])
def test_bad_angles_never_reach_the_board(hmi, bench, angle):
    connect(hmi)
    hmi.act("enable", {})
    assert not hmi.act("servo", {"joint": 5, "angle": angle, "confirm": True})
    assert not any("SERVO" in c for c in bench.boards["GIA-TOT"].received)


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
        waiting = threading.Thread(target=lambda: result.append(hmi.act("enable", {})))
        waiting.start()
        time.sleep(0.05)
        assert hmi.act("off", {})
    waiting.join(2)
    assert result == [False]
    assert not any("ENABLE" in c for c in bench.boards["GIA-TOT"].received)


def test_failed_off_stays_visible_until_off_succeeds(hmi, bench):
    connect(hmi, "GIA-LOI-CAT")
    hmi.act("enable", {})
    assert not hmi.act("off", {})
    assert hmi.error == hmi2.OFF_FAILED
    assert hmi.act("belt", {"op": "STOP"})
    assert hmi.error == hmi2.OFF_FAILED
    bench.boards["GIA-LOI-CAT"].scenario = "GIA-TOT"
    assert hmi.act("off", {})
    assert hmi.error == ""


def test_failed_off_does_not_trap_the_port(hmi):
    connect(hmi, "GIA-LOI-CAT")
    hmi.act("enable", {})
    assert not hmi.act("disconnect", {}) and hmi.link is not None
    assert hmi.act("disconnect", {}) and hmi.link is None
    assert hmi.error == hmi2.OFF_FAILED
    assert connect(hmi) and hmi.error == ""


def test_map_rejects_duplicates_and_cuts_before_saving(hmi, bench):
    all_on(hmi)
    assert not hmi.act("map", {"joint": 0, "channel": 1})
    assert "J1 Vai" in hmi.error and hmi.status["on"] == 1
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
    assert (hmi.cal["min"][5], hmi.cal["max"][5], hmi.cal["inv"][5]) == (75, 110, 1)


def test_gripper_open_is_min_and_close_is_max(hmi):
    all_on(hmi)
    for is_open, angle in ((True, 70), (False, 105)):
        assert hmi.act("gripper", {"open": is_open})
        wait(lambda: not hmi.status["busy"])
        assert hmi.status["a"][5] == angle


def test_poses_save_run_delete_and_persist(hmi, tmp_path):
    connect(hmi)
    hmi.act("enable", {})
    assert not hmi.act("pose_save", {"name": "nghỉ"})  # khớp chưa bật thì góc không có nghĩa
    hmi.act("disconnect", {})
    all_on(hmi)
    assert hmi.act("pose_save", {"name": " nghỉ "})
    hmi.act("servo", {"joint": 0, "angle": 100})
    wait(lambda: not hmi.status["busy"])
    assert hmi.act("pose_save", {"name": "lấy"})
    assert hmi2.Hmi(tmp_path / "poses.json").poses == hmi.poses
    assert hmi.act("pose_run", {})
    assert hmi.status["run"] == [1, 2]
    wait(lambda: not hmi.status["busy"])
    assert hmi.status["a"][0] == 100
    hmi.cal["max"][0] = 98
    assert not hmi.act("pose_run", {"name": "lấy"})
    assert "lấy" in hmi.error
    assert hmi.act("pose_delete", {"name": "lấy"})
    assert [p["name"] for p in hmi.poses] == ["nghỉ"]


def test_broken_pose_file_is_kept(bench, tmp_path):
    path = tmp_path / "poses.json"
    path.write_text("{hỏng", encoding="utf-8")
    app = hmi2.Hmi(path, bench.opener, bench.ports)
    assert "poses.json" in app.error
    assert not app.act("pose_delete", {"name": "x"})
    assert path.read_text(encoding="utf-8") == "{hỏng"
    app.close()


def test_belt_direction_only_when_stopped_and_off_stops_it(hmi):
    connect(hmi)
    assert hmi.act("belt", {"op": "speed", "value": 55})
    assert hmi.act("belt", {"op": "START"})
    assert not hmi.act("belt", {"op": "DIR:REV"})
    assert hmi.act("off", {})
    assert hmi.status["belt"] == {"run": 0, "dir": "FWD", "spd": 55}
    assert hmi.act("belt", {"op": "DIR:REV"})


def test_lost_cable_old_firmware_and_busy_port(hmi):
    assert not connect(hmi, "GIA-BAN")
    assert "Không mở được" in hmi.error and hmi.link is None
    assert not connect(hmi, "GIA-FW-CU")
    assert hmi.error == hmi2.WRONG_FW
    assert not hmi.act("enable", {})
    hmi.act("disconnect", {})
    assert connect(hmi, "GIA-RUT-CAP")
    hmi.act("enable", {})
    hmi.act("test", {"joint": 0, "confirm": True})
    wait(lambda: hmi.link is None)
    assert hmi.error == hmi2.LOST


def test_flash_releases_port_reports_and_reconnects(hmi, bench):
    connect(hmi)
    assert not hmi.act("flash", {"vplus_off": False})
    seen = []
    command = hmi.flash_cmd
    hmi.flash_cmd = lambda port: (seen.append(hmi.link), command(port))[1]
    assert hmi.act("flash", {"vplus_off": True})
    assert not hmi.act("enable", {})
    wait(lambda: not hmi.flash["running"], 15)
    assert seen == [None]
    assert hmi.flash["result"] == "ok" and hmi.fw and hmi.status["on"] == 0
    assert bench.boards["GIA-TOT"].received.index(next(
        c for c in bench.boards["GIA-TOT"].received if c.endswith(" OFF"))) > 0


def test_flash_failure_is_reported(hmi):
    assert hmi.act("flash", {"vplus_off": True, "port": "GIA-BAN"})
    wait(lambda: not hmi.flash["running"], 15)
    assert hmi.flash["result"] == "fail" and "thất bại" in hmi.error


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
        assert request("POST", "/api/connect", "[]", **good)[0] == 400
        status, body = request("POST", "/api/connect", '{"port": "GIA-TOT"}', **good)
        assert status == 200 and json.loads(body)["ok"] is True
    finally:
        web.shutdown()
        web.server_close()
