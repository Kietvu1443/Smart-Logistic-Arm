import pytest

from comms.mentor_adapter import MentorAdapter
from config import load_config
from fsm.machine import Brain, State
from sim.mentor_transcript import MentorTranscript
from tests.test_fsm import BLANK, FakeBackend, FakeCam, FakeDet, run
from tests.test_mentor_adapter import CYCLE, LIMITS, OTHER, PICK, PLACE, command_token, feed
from tests.test_qr import make_qr
from vision.detector import Detection


class CountingCamera(FakeCam):
    reads = 0

    def read(self):
        self.reads += 1
        return super().read()


def make_brain(frame=None, *, label="box", routes=None):
    cfg = load_config()
    cfg["backend"]["poll_interval_s"] = 0
    link = MentorTranscript()
    adapter = MentorAdapter(link, PICK, routes if routes is not None else {"A": PLACE},
                            LIMITS, (0, 0, 20, 20), 0.5, clock=lambda: 0.0)
    camera = CountingCamera(make_qr("P001|HN") if frame is None else frame)
    backend = FakeBackend()
    brain = Brain(cfg, camera, FakeDet(Detection(label, 0.95, 10, 10)), adapter, adapter, backend)
    return brain, link


def test_stopped_cycle_captures_once_and_reports_after_both_phases():
    brain, link = make_brain()
    feed(link, "SENSOR:BLOCK", "DETECT")
    brain.step()
    assert brain.camera.reads == 0
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    run(brain, State.PICK)
    assert brain.camera.reads == 1 and not link.writes
    brain.step()
    pick = command_token(link, "PICK")
    feed(link, f"ACCEPT:{pick}", f"COMPLETE:{pick}")
    brain.step()
    assert brain.state == State.PICK and "PLACE" not in brain.backend.states
    place = command_token(link, "PLACE")
    feed(link, f"ACCEPT:{place}", f"COMPLETE:{place}")
    run(brain, State.PLACE)
    for _ in range(4):
        brain.step()
    assert brain.state == State.IDLE and brain.camera.reads == 1
    feed(link, f"CLEAR:{CYCLE}", f"DETECT:{CYCLE}")
    brain.step()
    assert brain.camera.reads == 1
    feed(link, f"DETECT:{OTHER}")
    brain.step()
    assert brain.camera.reads == 2
    assert brain.backend.states.count("PLACE") == 1
    assert len(link.writes) == 2


@pytest.mark.parametrize("label,frame", [("box", None), ("damaged", None), ("box", BLANK)])
@pytest.mark.parametrize("weight", [None, "nan", "501"])
def test_no_pickup_without_safe_weight_including_rejects(label, frame, weight):
    brain, link = make_brain(frame, label=label, routes={"A": PLACE, "REJECT": PLACE})
    feed(link, f"DETECT:{CYCLE}")
    if weight is not None:
        feed(link, f"WEIGHT:{CYCLE}:{weight}")
    run(brain, State.ERROR)
    assert "weight" in brain.hw_error
    assert not link.writes
    assert brain.camera.reads == 1


def test_bad_qr_without_reject_route_holds_parcel():
    brain, link = make_brain(BLANK)
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    run(brain, State.ERROR)
    assert brain.qr_fails == 1 and brain.zone == "REJECT"
    assert "taught route" in brain.hw_error and not link.writes


def test_estop_is_processed_before_pending_pick_completion():
    brain, link = make_brain()
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    run(brain, State.PICK)
    brain.step()
    pick = command_token(link, "PICK")
    feed(link, f"ACCEPT:{pick}", f"COMPLETE:{pick}")
    brain.backend.cmds = [{"cmd": "estop"}, {"cmd": "manual_off"}]
    brain.step()
    assert brain.state == State.ERROR and "physical stop unconfirmed" in brain.hw_error
    brain.step()
    assert brain.state == State.ERROR
    assert link.writes[1:] == [f"CANCEL:{pick}\n".encode()]


def test_weight_change_between_decision_and_dispatch_holds_parcel():
    brain, link = make_brain()
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    run(brain, State.PICK)
    feed(link, f"WEIGHT:{CYCLE}:240")
    run(brain, State.ERROR)
    assert "weight changed" in brain.hw_error and not link.writes


@pytest.mark.parametrize("failure", ["camera", "detector", "manual"])
def test_interrupted_claim_stays_in_operator_hold_until_clear(failure):
    brain, link = make_brain()
    if failure == "camera":
        brain.camera.frame = None
    elif failure == "detector":
        brain.detector.det = None
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    if failure == "manual":
        run(brain, State.DETECT)
        brain.backend.cmds = [{"cmd": "manual_on"}, {"cmd": "manual_off"}]
    run(brain, State.ERROR)
    for _ in range(3):
        brain.step()
    assert brain.state == State.ERROR and not link.writes
    feed(link, f"CLEAR:{CYCLE}")
    run(brain, State.IDLE)
