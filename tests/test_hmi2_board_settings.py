"""Lưu và so cài đặt bo mạch, qua đúng logic arm_logic.h, không mở cổng COM."""
import json

import pytest

from tests.test_hmi2_firmware import SimSerial, board, exe  # noqa: F401 (fixture)

import cai_dat_bo_mach as tool

PORTS = lambda: [{"device": "COM9", "description": "", "arm": True}]


def test_save_then_compare_both_arms_without_moving_anything(board, tmp_path, capsys):
    sent = []

    class Port(SimSerial):
        def write(self, data):
            sent.append(data.decode().split(" ", 1)[1].strip())
            super().write(data)
    run = lambda mode: tool.run(mode, tmp_path, lambda _: Port(board), PORTS)
    with pytest.raises(tool.Failed, match="Chưa có file"):
        run("so")
    board.do("> @90 SETCAL:1:20:150:90:1000:2000:0:1")
    board.do("> @91 A2:SETCAL:0:10:170:80:1000:2000:0:1")
    (tmp_path / "bai.json").write_text(json.dumps({"items": [{"name": "x", "steps": [[90, 151, 90, 90, 90, 80]]}]}), encoding="utf-8")
    before = (tmp_path / "bai.json").read_bytes()
    assert run("luu") and "x, bước 1, Vai: 151° ngoài 20-150" in capsys.readouterr().out
    assert (tmp_path / "bai.json").read_bytes() == before
    [path] = tmp_path.glob("cai_dat_2*.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["arm1"]["max"][1] == 150 and saved["arm2"]["home"][0] == 80 and saved["fw"] == "2.8.0"
    assert run("so") and "GIỐNG HẾT" in capsys.readouterr().out
    board.do("> @92 A2:SETCAL:0:10:171:80:1000:2000:0:1")
    assert not run("so")
    assert "Tay 2, Đế, Lớn nhất: trước 170, sau 171" in capsys.readouterr().out
    assert set(sent) == {"HELLO", "GETCAL", "A2:GETCAL", "SCALE"}


def test_incomplete_answer_is_an_error_and_saves_nothing(tmp_path):
    class Mute:
        out = b""
        def write(self, data):
            number, command = data.decode().split()
            self.out += {"HELLO": f"{number} HELLO:HMI2:2.6.0\r\n", "GETCAL": f"{number} CAL:{{}}\r\n"}.get(command, f"{number} ERR:BADCMD\r\n").encode()
        def read(self, _):
            data, self.out = self.out, b""
            return data
        flush = close = lambda self: None
    with pytest.raises(tool.Failed, match="A2:GETCAL"):
        tool.run("luu", tmp_path, lambda _: Mute(), PORTS)
    assert not list(tmp_path.iterdir())


def test_arm_2_changed_from_4_to_6_joints_is_not_an_alarm_but_arm_1_still_is():
    cal = lambda n: {k: list(range(n)) for k in ("map", "min", "max", "home", "pmin", "pmax", "inv", "done")}
    old = {"arm1": cal(6), "arm2": cal(4), "scale": {"cal": 1, "factor": 99.0}}
    new = {"arm1": cal(6), "arm2": cal(6), "scale": {"cal": 1, "factor": 99.0}}
    assert tool.differences(old, new) == []
    new["arm1"]["home"][1] = 99
    assert any(line.startswith("Tay 1, Vai") for line in tool.differences(old, new))
