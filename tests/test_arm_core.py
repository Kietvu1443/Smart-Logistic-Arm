import time

import pytest

from tools import arm_core as ac


def test_parse_lines():
    m = ac.parse_line("ST state=ARMED reason=NONE sel=0 active=0 out=ON hb_age=120 fault=NONE\r")
    assert (m.kind, m.kv["state"], m.kv["out"], m.kv["hb_age"]) == ("st", "ARMED", "ON", "120")
    m = ac.parse_line("J 2 ch=8 lim=1 min_us=1000 max_us=2000 min_deg=45 max_deg=135 init=1 us=1500 deg=90.0")
    assert (m.kind, m.joint, m.kv["ch"], m.kv["deg"]) == ("j", 2, "8", "90.0")
    m = ac.parse_line("ERR STEP OUT_OF_RANGE us=2001 deg=135.1")
    assert (m.kind, m.cmd, m.code, m.kv["us"]) == ("err", "STEP", "OUT_OF_RANGE", "2001")
    assert ac.parse_line("ERR ? UNKNOWN").cmd == "?"
    m = ac.parse_line("OK INIT j=0 us=1500 deg=90.0")
    assert (m.kind, m.cmd, m.kv["j"]) == ("ok", "INIT", "0")
    m = ac.parse_line("EVT FAULT op=STEP out=UNCONFIRMED")
    assert (m.kind, m.cmd, m.kv["out"]) == ("evt", "FAULT", "UNCONFIRMED")
    assert ac.parse_line("BOOT arm_control v1 ch=0,1,8,3,4,5 hb_timeout_ms=1000").kind == "boot"
    assert ac.parse_line("PCA cfg=OK mode1=0x31 mode2=0x04 prescale=0x79").kind == "pca"
    assert ac.parse_line("garbage ===").kind == "text"
    assert ac.parse_line("").kind == "text"


def test_command_builders_validate():
    assert ac.cmd_sel(5) == "SEL 5"
    assert ac.cmd_step(0, -5) == "STEP 0 -5"
    for d in (0, 3, 10, -4, 1.5):
        with pytest.raises(ValueError):
            ac.cmd_step(0, d)
    with pytest.raises(ValueError):
        ac.cmd_sel(6)
    assert ac.cmd_lim(1, "1000", " 2000 ", "45", "135") == "LIM 1 1000 2000 45 135"
    for bad in (("2000", "1000", "0", "180"), ("400", "2000", "0", "180"), ("1000", "2000", "90", "90"),
                ("500", "600", "170", "180"), ("1000", "x", "0", "180")):
        with pytest.raises(ValueError):
            ac.cmd_lim(0, *bad)
    joint = {"lim": True, "min_us": 1000, "max_us": 2000, "min_deg": 45, "max_deg": 135}
    assert ac.cmd_init(0, "1500", joint) == "INIT 0 1500 CONFIRM"
    for us in ("999", "2001", "", "abc", "1500.5"):
        with pytest.raises(ValueError):
            ac.cmd_init(0, us, joint)
    with pytest.raises(ValueError):
        ac.cmd_init(0, "1500", dict(joint, lim=False))


def feed(model, *lines):
    for ln in lines:
        model.apply(ac.parse_line(ln), 0.0)


def test_model_tracks_commanded_and_invalidates():
    md = ac.ArmModel()
    feed(md, "ST state=ARMED reason=NONE sel=0 active=-1 out=OFF hb_age=10 fault=NONE",
         "J 0 ch=0 lim=1 min_us=1000 max_us=2000 min_deg=45 max_deg=135 init=0 us=- deg=-",
         "OK INIT j=0 us=1500 deg=90.0", "OK STEP j=0 us=1528 deg=95.0")
    J = md.joints[0]
    assert (J["init"], J["us"], J["deg"], J["tgt"], md.active) == (True, 1500, 90.0, 95.0, 0)   # chỉ đổi đích
    feed(md, "POS j=0 us=1528 deg=95.0 tgt=95.0 done=1")
    assert (J["us"], J["deg"], J["tgt"]) == (1528, 95.0, 95.0)
    feed(md, "EVT SAFE state=STOPPED reason=STOP out=OFF")
    assert (J["init"], J["deg"], md.active) == (False, None, -1)
    feed(md, "OK INIT j=0 us=1500 deg=90.0", "OK REL j=0")
    assert not J["init"]
    feed(md, "OK INIT j=0 us=1500 deg=90.0", "BOOT arm_control v1")
    assert md.state is None and not md.joints[0]["init"] and not md.joints[0]["lim"] and md.boots == 1


def test_gates_follow_firmware_state():
    md = ac.ArmModel()
    g = ac.gates(md, False)
    assert not any(v for v in g.values())
    g = ac.gates(md, True)          # đã nối nhưng chưa có ST
    assert g["stop"] and g["disarm"] and not g["arm"] and not g["init"] and not g["step"]
    feed(md, "ST state=DISARMED reason=BOOT sel=0 active=-1 out=OFF hb_age=-1 fault=NONE")
    g = ac.gates(md, True)
    assert g["arm"] and g["lim"] and g["sel"] and not g["init"] and not g["step"]
    feed(md, "ST state=ARMED reason=NONE sel=0 active=-1 out=OFF hb_age=5 fault=NONE")
    assert not ac.gates(md, True)["init"]          # giới hạn chưa xác nhận
    feed(md, "J 0 ch=0 lim=1 min_us=1000 max_us=2000 min_deg=45 max_deg=135 init=0 us=- deg=-")
    g = ac.gates(md, True)
    assert g["init"] and not g["step"] and not g["lim"] and not g["arm"]
    feed(md, "OK INIT j=0 us=1500 deg=90.0", "ST state=ARMED reason=NONE sel=0 active=0 out=ON hb_age=5 fault=NONE")
    g = ac.gates(md, True)
    assert g["step"] and g["rel"] and not g["init"] and not g["sel"]
    feed(md, "EVT FAULT op=STEP out=UNCONFIRMED",
         "ST state=FAULT reason=I2C sel=0 active=-1 out=UNCONFIRMED hb_age=5 fault=STEP")
    g = ac.gates(md, True)
    assert g["clear"] and g["stop"] and not g["arm"] and not g["step"] and not g["sel"]
    assert not g["record"] and not g["playback"]


def test_pose_library_roundtrip_and_playback_disabled(tmp_path):
    md = ac.ArmModel()
    with pytest.raises(ValueError):
        ac.capture_pose(md, "p0")
    feed(md, "OK INIT j=2 us=1500 deg=90.0")
    p = ac.capture_pose(md, "p1")
    assert p.joints == {2: 90.0} and p.note == "commanded"
    lib = ac.PoseLibrary()
    lib.add(p)
    path = tmp_path / "poses.json"
    lib.save(path)
    back = ac.PoseLibrary.load(path)
    assert back.poses[0].joints == {2: 90.0} and back.poses[0].name == "p1"
    assert ac.PLAYBACK_ENABLED is False
    with pytest.raises(RuntimeError):
        ac.start_playback(lib)


def _wait(link, pred, timeout=3.0):
    got = []
    end = time.time() + timeout
    while time.time() < end:
        try:
            got.append(link.q.get(timeout=0.05)[1])
        except Exception:  # noqa: BLE001 - queue.Empty
            pass
        if pred(got):
            return got
    raise AssertionError("hết giờ chờ, đã nhận: %r" % [m.text for m in got])


def test_simlink_realtime_watchdog():
    link = ac.SimLink()
    link.open()
    try:
        _wait(link, lambda g: any(m.kind == "st" for m in g))
        for c in ("SEL 0", "LIM 0 1000 2000 45 135", "HB", "ARM", "INIT 0 1500 CONFIRM"):
            link.send(c)
        _wait(link, lambda g: any(m.kind == "ok" and m.cmd == "INIT" for m in g))
        assert list(link.fw.pca.outputs()) == [0]
        # không gửi HB nữa -> watchdog thời gian thực trong khoảng 1-1.5 s
        t0 = time.time()
        _wait(link, lambda g: any(m.kind == "evt" and m.kv.get("reason") == "WATCHDOG" for m in g), timeout=3)
        assert 0.8 < time.time() - t0 < 2.0
        assert link.fw.pca.outputs() == {}
    finally:
        link.close()
