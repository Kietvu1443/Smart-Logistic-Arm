import numpy as np
import pytest
from fsm.machine import Brain, State
from sim.mocks import MockESP32
from comms.scale import MockScale
from config import load_config
from vision.detector import Detection
from tests.test_qr import make_qr


class FakeCam:
    def __init__(self, frame):
        self.frame = frame

    def read(self):
        return self.frame


class FakeDet:
    def __init__(self, det):
        self.det = det

    def detect(self, frame):
        return self.det


class FakeBackend:
    def __init__(self):
        self.states, self.cmds = [], []

    def publish_state(self, state, **info):
        self.states.append(state)

    def poll_manual(self):
        return self.cmds.pop(0) if self.cmds else None


@pytest.fixture
def cfg():
    c = load_config()
    c["backend"]["poll_interval_s"] = 0
    return c


def make(cfg, frame, det, kg=1.0, esp=None, be=None):
    return Brain(cfg, FakeCam(frame), FakeDet(det), MockScale(kg), esp or MockESP32(), be)


def run(b, until, limit=20):
    for _ in range(limit):
        b.step()
        if b.state == until:
            return
    raise AssertionError("stuck in %s" % b.state)


GOOD = Detection("box", 0.95, 100, 200)
BLANK = np.full((200, 200), 255, np.uint8)


def test_happy_path(cfg):
    esp = MockESP32()
    b = make(cfg, make_qr("P001|HCM"), GOOD, 0.5, esp)
    run(b, State.PLACE)
    assert esp.sent[0]["zone"] == "B" and esp.sent[0]["x"] == 50.0 and esp.sent[0]["y"] == 100.0
    b.step()
    assert b.state == State.IDLE


def test_three_qr_failures_reject(cfg):
    esp = MockESP32()
    b = make(cfg, BLANK, GOOD, 0.5, esp)
    run(b, State.ERROR)
    assert b.qr_fails == 3
    run(b, State.PLACE)
    assert esp.sent[0]["zone"] == "REJECT"


def test_unknown_origin_counts_as_failure(cfg):
    b = make(cfg, make_qr("P001|XX"), GOOD)
    run(b, State.ERROR)


def test_damaged_rejects(cfg):
    esp = MockESP32()
    b = make(cfg, make_qr("P001|HN"), Detection("damaged", 0.9, 10, 10), 0.5, esp)
    run(b, State.PLACE)
    assert esp.sent[0]["zone"] == "REJECT"


def test_overweight_rejects(cfg):
    esp = MockESP32()
    b = make(cfg, make_qr("P001|HN"), GOOD, 4.0, esp)
    run(b, State.PLACE)
    assert esp.sent[0]["zone"] == "REJECT"


def test_esp_error_goes_idle(cfg):
    b = make(cfg, make_qr("P001|HN"), GOOD, 0.5, MockESP32("stall"))
    run(b, State.ERROR)
    b.step()
    assert b.state == State.IDLE


def test_no_detection_stays_idle(cfg):
    b = make(cfg, make_qr("P001|HN"), None)
    run(b, State.DETECT)
    b.step()
    assert b.state == State.IDLE


@pytest.mark.parametrize("cmd", ["manual_on", "estop"])
def test_manual_and_estop(cfg, cmd):
    be = FakeBackend()
    be.cmds = [{"cmd": cmd}]
    b = make(cfg, make_qr("P001|HN"), GOOD, 0.5, be=be)
    b.step()
    assert b.state == State.MANUAL
    be.cmds = [{"cmd": "pick", "x": 1, "y": 2, "zone": "A"}]
    b.step()
    assert len(b.esp32.sent) == (0 if cmd == "estop" else 1)
    be.cmds = [{"cmd": "manual_off"}]
    b.step()
    assert b.state == State.IDLE
    assert "MANUAL" in be.states
