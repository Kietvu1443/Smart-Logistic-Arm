import csv

import pytest

from tools import scale_core as sc


def test_parse_firmware_lines():
    m = sc.parse_line("raw: -242701  grams: 0.9\r")
    assert (m.kind, m.raw, m.grams) == ("raw", -242701, 0.9)
    m = sc.parse_line("raw: -241665")
    assert (m.kind, m.raw, m.grams) == ("raw", -241665, None)
    assert sc.parse_line("raw: 5  grams: nan").grams != sc.parse_line("raw: 5  grams: nan").grams  # nan
    assert (sc.parse_line("Tared, offset: -241664").kind, sc.parse_line("Tared, offset: -241664").value) == ("tare", -241664)
    assert sc.parse_line("Tared").value is None
    m = sc.parse_line("Calibration factor: 0.6233  (copy into CALIBRATION_FACTOR in platformio.ini)")
    assert (m.kind, m.value) == ("cal", 0.6233)
    m = sc.parse_line("WARNING: calibrationFactor 102.3000 is from the DevKit V1 setup. Recalibrate: t, then c <grams>")
    assert (m.kind, m.value) == ("cal_warn", 102.3)
    m = sc.parse_line("Factor: 102.3000 provisional")
    assert (m.kind, m.value, m.state) == ("factor", 102.3, "provisional")
    assert sc.parse_line("Factor: 98.1200 validated").state == "validated"
    m = sc.parse_line("Calibration rejected: load signal 78 counts < 2000. Factor unchanged: 102.3000")
    assert (m.kind, m.value, m.state) == ("rejected", 102.3, "load signal 78 counts < 2000")
    assert sc.parse_line("Calibration delta: 22800 counts, drift 40").kind == "text"
    assert sc.parse_line("HX711 not found, check wiring").kind == "not_found"
    assert sc.parse_line("Commands:").kind == "text"


def test_cal_command():
    assert sc.cal_command("223") == "c 223"
    assert sc.cal_command(" 1000.5 ") == "c 1000.5"
    for bad in ("0", "-5", "abc", "", "nan", "inf"):
        with pytest.raises(ValueError):
            sc.cal_command(bad)


def test_cal_readiness():
    off = -241664
    assert sc.cal_readiness(off, [off] * 3, "abc")[0] is False
    ok, d, sp, why = sc.cal_readiness(None, [-218850] * 3, "223")
    assert not ok and "tare" in why.lower()
    assert sc.cal_readiness(off, [-218850, -218860], "223")[0] is False           # chưa đủ STABLE_N mẫu
    ok, d, sp, _ = sc.cal_readiness(off, [-241586, -241590, -241580], "223")      # case thực tế: lệch ~80 đếm
    assert not ok and abs(d) < sc.MIN_CAL_DELTA
    ok, d, sp, _ = sc.cal_readiness(off, [-230000, -219500, -218850], "223")      # đang đặt vật: dao động lớn
    assert not ok and sp == 11150
    ok, d, sp, _ = sc.cal_readiness(off, [-200000, -218860, -218850, -218840], "223")  # chỉ xét 3 mẫu cuối
    assert ok and round(d) == 22814 and sp == 20
    # dung sai = max(STABLE_TOL, 1% delta): delta ~100000 -> cho phép dao động 1000
    assert sc.cal_readiness(0, [100000, 100900, 100500], "1000")[0] is True
    assert sc.cal_readiness(0, [100000, 101200, 100500], "1000")[0] is False


def test_rolling_window_stats():
    w = sc.RollingWindow(window_s=60)
    assert w.stats() is None
    for t, v in [(0, 10), (30, 20), (61, 40)]:
        w.add(t, v)
    st = w.stats()                                           # mẫu t=0 rơi khỏi cửa sổ
    assert st == {"n": 2, "min": 20, "max": 40, "mean": 30, "p2p": 20}
    assert w.last_values(1) == [40] and w.last_values(5) == [20, 40]


def test_recorder_csv(tmp_path):
    r = sc.Recorder()
    r.add(100.0, 1, 0.1)                                     # chưa bắt đầu -> bỏ qua
    r.start()
    r.add(100.0, -5, None)
    r.add(101.25, -7, 1.5)
    r.stop()
    r.add(102.0, -9, 2.0)
    p = tmp_path / "x.csv"
    assert r.export(str(p)) == 2
    rows = list(csv.reader(open(p, encoding="utf-8")))
    assert rows[0] == sc.Recorder.HEADER
    assert rows[1][1:] == ["0.0", "-5", ""] and rows[2][1:] == ["1.25", "-7", "1.5"]
