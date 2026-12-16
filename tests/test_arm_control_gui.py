"""Kiểm thử GUI với cổng MOCK (firmware mô phỏng), không cần phần cứng."""
import time

import pytest

tk = pytest.importorskip("tkinter")

from tools import arm_control_gui as gui  # noqa: E402
from tools import arm_core as ac  # noqa: E402


@pytest.fixture(scope="module")
def tk_root():
    # Một Tk() cho cả module: tạo/hủy Tk() nhiều lần trong 1 process đôi khi lỗi "tcl_findLibrary" trên Windows.
    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip("không mở được Tk: %s" % e)
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(monkeypatch, tk_root):
    top = tk.Toplevel(tk_root)
    top.withdraw()
    answers = []
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **k: answers.pop(0) if answers else False)
    a = gui.App(top, mock=True)
    a.answers = answers
    yield a
    if a.link:
        a.link.close()
    a.closed = True
    top.destroy()


def pump(app, secs):
    end = time.time() + secs
    while time.time() < end:
        app.root.update()
        time.sleep(0.01)


def until(app, pred, secs=3.0):
    end = time.time() + secs
    while time.time() < end:
        app.root.update()
        if pred():
            return
        time.sleep(0.01)
    raise AssertionError("hết giờ; trạng thái %s, đã gửi %r" % (app.model.state, app.link.sent if app.link else None))


def connect(app):
    app.v_port.set("MOCK - firmware mô phỏng")
    app.toggle_connect()
    until(app, lambda: app.model.state == "DISARMED")


def test_connect_sends_no_motion_and_no_heartbeat(app):
    connect(app)
    pump(app, 1.2)
    assert app.link.sent == ["STATUS"]
    assert not app.hb_on and app.model.state == "DISARMED"
    assert app.link.fw.pca.outputs() == {}
    assert str(app.btn_init["state"]) == "disabled" and str(app.step_btns[0]["state"]) == "disabled"


def prepare(app, j=0):
    app.select(j)
    until(app, lambda: app.model.sel == j)
    for v, x in zip(app.v_lim, ("1000", "2000", "45", "135")):
        v.set(x)
    app.answers.append(True)
    app.confirm_limits()
    until(app, lambda: app.model.joints[j]["lim"])
    app.arm()
    until(app, lambda: app.model.state == "ARMED")


def test_init_requires_confirmation_and_no_default_pulse(app):
    connect(app)
    prepare(app)
    assert app.v_init_us.get() == ""                    # không có xung mặc định
    app.init_joint()
    assert not any(c.startswith("INIT") for c in app.link.sent)
    app.v_init_us.set("1500")
    app.answers.append(False)                           # người dùng bấm Không
    app.init_joint()
    pump(app, 0.2)
    assert not any(c.startswith("INIT") for c in app.link.sent) and app.link.fw.pca.outputs() == {}
    app.answers.append(True)
    app.init_joint()
    until(app, lambda: app.model.joints[0]["init"])
    assert "INIT 0 1500 CONFIRM" in app.link.sent
    app.step(5)
    until(app, lambda: app.model.joints[0]["deg"] == 95.0)
    assert app.rows[0]["cmd"]["text"] == "95.0° (1528 µs)"
    assert app.hb_on


def test_out_of_limit_init_blocked_in_gui(app):
    connect(app)
    prepare(app)
    app.v_init_us.set("2100")
    app.answers.append(True)
    app.init_joint()
    pump(app, 0.2)
    assert not any(c.startswith("INIT") for c in app.link.sent)


def test_stop_latches_and_gui_stops_heartbeat(app):
    connect(app)
    prepare(app)
    app.v_init_us.set("1500")
    app.answers.append(True)
    app.init_joint()
    until(app, lambda: app.model.joints[0]["init"])
    app.stop()
    until(app, lambda: app.model.state == "STOPPED")
    assert not app.hb_on and not app.model.joints[0]["init"]
    assert app.link.fw.pca.outputs() == {}
    n = len(app.link.sent)
    pump(app, 0.6)
    assert "HB" not in app.link.sent[n:]                # không gửi HB sau STOP


def test_gui_freeze_triggers_firmware_watchdog(app):
    connect(app)
    prepare(app)
    app.v_init_us.set("1500")
    app.answers.append(True)
    app.init_joint()
    until(app, lambda: app.model.joints[0]["init"])
    time.sleep(1.4)                                     # luồng Tk "treo": không có HB
    until(app, lambda: app.model.state == "DISARMED")
    assert app.model.reason == "WATCHDOG" and app.link.fw.pca.outputs() == {}


def test_i2c_fault_shown_and_cleared(app):
    connect(app)
    prepare(app)
    app.v_init_us.set("1500")
    app.answers.append(True)
    app.init_joint()
    until(app, lambda: app.model.joints[0]["init"])
    app._inject("#i2c fail")
    app.step(1)
    until(app, lambda: app.model.state == "FAULT")
    assert app.model.out == "UNCONFIRMED" and "CHƯA XÁC NHẬN" in app.v_safety.get()
    assert str(app.btn_arm["state"]) == "disabled" and str(app.btn_clear["state"]) == "normal"
    app._inject("#i2c ok")
    app.clear()
    until(app, lambda: app.model.state == "DISARMED")


def armed_with_init(app):
    connect(app)
    prepare(app)
    app.v_init_us.set("1500")
    app.answers.append(True)
    app.init_joint()
    until(app, lambda: app.model.joints[0]["init"])
    return app.link.fw


def test_cable_pull_then_reconnect_same_board_does_not_resume(app):
    fw = armed_with_init(app)
    app._inject("unplug")                               # rút cáp: GUI KHÔNG gửi DISARM
    assert app.link is None and not app.hb_on
    assert list(fw.pca.outputs()) == [0]                # board vẫn giữ xung cho tới khi watchdog
    time.sleep(1.3)
    connect(app)                                        # cắm lại: cùng board, không reset
    assert app.link.fw is fw
    pump(app, 1.2)
    assert app.link.sent == ["STATUS"] and not app.hb_on
    assert (app.model.state, app.model.reason, app.model.out) == ("DISARMED", "WATCHDOG", "OFF")
    assert fw.pca.outputs() == {} and not any(J["init"] for J in app.model.joints)


def test_disconnect_button_disarms_explicitly(app):
    fw = armed_with_init(app)
    app.answers.append(True)                            # xác nhận ngắt (mất lực giữ)
    app.toggle_connect()
    assert app.link is None
    pump(app, 0.1)
    assert fw.pca.outputs() == {} and fw.logic.st == "DISARMED" and fw.logic.reason == "DISARM"


def test_disconnect_cancel_keeps_connection(app):
    armed_with_init(app)
    app.answers.append(False)
    app.toggle_connect()
    assert app.connected() and app.model.state == "ARMED"


def test_playback_controls_disabled(app):
    assert str(app.btn_play["state"]) == "disabled" and str(app.btn_rec["state"]) == "disabled"
    assert ac.PLAYBACK_ENABLED is False
