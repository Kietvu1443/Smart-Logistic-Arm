"""Xuất tay 2, Nhập tay 2 và nạp bản dựng sẵn. Không cần phần cứng."""
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from tests.test_hmi2_firmware import SimSerial, exe  # noqa: F401 (fixture)
from tests.test_hmi2_server import bench, connect, do, hmi, quick, refuse, sent  # noqa: F401 (fixture)
from tests.test_hmi2_two_arms import only2, two  # noqa: F401 (fixture)

import nap_san  # thư mục hmi2 đã nằm trong sys.path
import server as hmi2


def taught(app):
    data = json.loads(json.dumps(app.arm2_export()))
    data["cal"] = {"map": [6, 1, 2, 3, 4, 5], "min": [10, 5, 20, 0, 0, 60], "max": [170, 160, 150, 180, 180, 120], "home": [80, 70, 60, 90, 90, 90],
                   "pmin": [600, 1000, 1000, 1000, 1000, 1000], "pmax": [2400, 2000, 2000, 2000, 2000, 2000], "inv": [0, 1, 0, 0, 0, 0], "done": [1, 1, 1, 1, 1, 2]}
    data.update(speed=40, pause=300, smooth=[1, 1, 0, 1, 1, 1], items=[{"name": "Gắp", "steps": [[80, 70, 60, 90, 90, 90], [100, 70, 60, 90, 90, 60]]}, {"name": "Thả", "steps": [[80, 70, 60, 90, 90, 90]], "draft": True}])
    return data


MOTION = ("SERVO", "HOME", "RUN", "TEST", "ENABLE", "BELT")


def test_import_shows_then_changes_only_arm_2_and_never_moves(hmi, bench, tmp_path):
    connect(hmi, "GIA-HAI-TAY")
    do(hmi, "seq_new")
    one, old, data = copy.deepcopy(hmi.cal), copy.deepcopy(hmi.second.cal), taught(hmi)
    (tmp_path / "nghi2.json").write_text(json.dumps(old["home"]))
    refuse(hmi, "arm2_import", "xem lại", data=data, sure=True)  # chưa xem thì không ghi
    do(hmi, "arm2_import", data=data)
    assert ["Đế, Nhỏ nhất", 0, 10] in hmi.snapshot()["changes"] and hmi.second.cal == old
    assert not any("SET" in c for c in sent(bench, "GIA-HAI-TAY"))
    do(hmi, "arm2_import", data=data, sure=True)
    assert hmi.second.cal == bench.boards["GIA-HAI-TAY"].other.cal == data["cal"]
    assert hmi.arm2_export() == data
    assert hmi._read_cal() == one and hmi.sequences == [{"name": "Bài 1", "steps": []}]
    assert not any(c.removeprefix("A2:").startswith(MOTION) for c in sent(bench, "GIA-HAI-TAY"))
    assert not any(c.startswith("SET") for c in sent(bench, "GIA-HAI-TAY"))
    assert not (tmp_path / "nghi2.json").exists()  # tư thế nghỉ mới phải xác nhận lại
    backup = json.loads(next(tmp_path.glob("tay2_truoc_nhap_*.json")).read_text(encoding="utf-8"))
    do(hmi, "arm2_import", data=backup), do(hmi, "arm2_import", data=backup, sure=True)
    assert hmi.second.cal == old
    do(hmi, "arm2_import", data=backup)
    assert hmi.snapshot()["changes"] == []


def test_import_is_refused_while_arm_2_is_on(hmi):
    connect(hmi, "GIA-HAI-TAY")
    data = taught(hmi)
    do(hmi, "safe", which=1, sure=True), do(hmi.second, "power")
    refuse(hmi, "arm2_import", "Tắt tay 2", data=data)
    refuse(hmi.second, "arm2_import", "Tắt tay 2", data=data, sure=True)


@pytest.mark.parametrize("spoil", [
    lambda d: d.update(kind="x"), lambda d: d.pop("cal"), lambda d: d["cal"]["min"].pop(), lambda d: d["cal"].update(map=[1, 1, 2, 3, 4, 5]),
    lambda d: d["cal"]["max"].__setitem__(0, 271), lambda d: d["cal"]["pmax"].__setitem__(0, 2600), lambda d: d["cal"]["home"].__setitem__(0, 1),
    lambda d: d["cal"]["home"].__setitem__(0, "80"), lambda d: d["cal"]["max"].__setitem__(0, 200), lambda d: d["items"][0]["steps"].append([1] * 4),
    lambda d: d["items"].append(d["items"][0]), lambda d: d.update(items=5), lambda d: d.update(items=["x"]), lambda d: d.update(items=[{"name": ["a"], "steps": []}]), lambda d: d.update(fw=3)])
def test_a_bad_file_changes_nothing(hmi, bench, spoil):
    connect(hmi, "GIA-HAI-TAY")
    data = taught(hmi)
    spoil(data)
    for body in ({"data": data}, {"data": data, "sure": True}, {"data": None}, {"data": []}):
        assert not hmi.act("arm2_import", body) and hmi.error
    assert not any("SET" in c for c in sent(bench, "GIA-HAI-TAY")) and hmi.second.sequences == []


def test_a_failed_import_puts_the_old_settings_back(hmi, monkeypatch):
    connect(hmi, "GIA-HAI-TAY")
    data, old = taught(hmi), copy.deepcopy(hmi.second.cal)
    do(hmi, "arm2_import", data=data)

    def full(*_):
        raise OSError("disk full")
    monkeypatch.setattr(hmi.second, "_store", full)
    refuse(hmi, "arm2_import", "giữ cài đặt cũ", data=data, sure=True)
    assert hmi.second._read_cal() == old


def test_export_needs_arm_2(hmi):
    connect(hmi)
    with pytest.raises(hmi2.Refused, match="GPIO10"):
        hmi.arm2_export()


def test_import_through_the_real_firmware_logic_sends_no_pulse(two, tmp_path):
    lines, plain = [], two.do
    two.do = lambda text: [lines.append(line) or line for line in plain(text)]
    app = hmi2.Hmi(tmp_path, lambda port: SimSerial(two), lambda: [{"device": "COM9", "description": "", "arm": True}])
    try:
        do(app, "start")
        one, data = copy.deepcopy(app.cal), taught(app)
        do(app, "arm2_import", data=data), do(app, "arm2_import", data=data, sure=True)
        assert app.second._read_cal() == data["cal"] and app._read_cal() == one
        assert not [line for line in lines if line.startswith("P")] and "SAVED2" in lines and "SAVED" not in lines
    finally:
        app.close()


def test_arm_2_can_be_set_up_and_taught_with_no_arm_1_and_no_camera(only2, tmp_path):
    """Máy của bạn cùng nhóm: bo mới, chỉ có tay 2, chạy với logic firmware thật."""
    app = hmi2.Hmi(tmp_path, lambda port: SimSerial(only2), lambda: [{"device": "COM9", "description": "", "arm": True}])
    arm = app.second
    try:
        do(app, "start")
        if not all(arm.cal["done"]):
            do(arm, "setup_begin")
        for joint in range(6):
            if arm.cal["done"][joint]:
                do(arm, "setup_begin", joint=joint)
            do(arm, "setup_on")
            for delta in [-1] * 5 + [-3]:
                do(arm, "setup_nudge", delta=delta)
            do(arm, "setup_mark")
            for delta in [1] * 5 + [3] * 4:
                do(arm, "setup_nudge", delta=delta)
            do(arm, "setup_mark"), do(arm, "setup_mark"), do(arm, "setup_next")
        do(arm, "seq_new"), do(arm, "step_save", name="Bài 1")
        do(arm, "nudge", joint=0, delta=-3), do(arm, "step_save", name="Bài 1")
        do(arm, "seq_run", name="Bài 1"), arm._settle(app.off_gen)
        do(arm, "home"), arm._settle(app.off_gen), do(arm, "set_home")
        assert all(app.arm2_export()["cal"]["done"]) and len(app.arm2_export()["items"][0]["steps"]) == 2
        do(arm, "off")
        assert arm.status["on"] == 0
    finally:
        app.close()


def test_prebuilt_firmware_is_checked_before_it_is_written(tmp_path, monkeypatch, capsys):
    table = b"\xaa\x50\x01\x03" + (0x10000).to_bytes(4, "little") + (0x3F0000).to_bytes(4, "little") + bytes(20)
    files = {"bootloader.bin": bytes([0xE9, 3, 2, 0x2F]), "partitions.bin": table, "boot_app0.bin": b"a", "firmware.bin": b"b"}
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    (tmp_path / "SHA256.txt").write_text("".join(f"{hashlib.sha256(c).hexdigest()}  {n}\n" for n, c in files.items()))
    monkeypatch.setattr(nap_san, "FOLDER", tmp_path)
    calls, size = [], ["4MB"]

    def run(command, **_):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=f"Detected flash size: {size[0]}")
    ports = [("COM9", "USB VID:PID=1A86:55D3")]
    assert nap_san.main("COM9", run, ports) == 0
    assert "write_flash" in calls[1] and [a for a in calls[1] if a.startswith("0x")] == ["0x0", "0x8000", "0xe000", "0x10000"]
    size[0] = "2MB"
    assert nap_san.main("COM9", run, ports) == 1 and "write_flash" not in calls[-1]
    (tmp_path / "firmware.bin").write_bytes(b"c")
    before = len(calls)
    assert nap_san.main("COM9", run, ports) == 1 and nap_san.main("COM9", run, []) == 1 and len(calls) == before
