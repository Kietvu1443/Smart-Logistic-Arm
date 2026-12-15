from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from comms.mentor_adapter import JobRejected, MentorAdapter
from sim.mentor_transcript import MentorTranscript


CYCLE = "a" * 32
OTHER = "b" * 32
PICK = ((90, 90, 120, 50, 80, 70),)
PLACE = ((100, 90, 150, 55, 80, 110),)
LIMITS = ((0, 180),) * 5 + ((50, 150),)
REQUEST = {"cycle": CYCLE, "zone": "A", "pixel": (10, 10), "weight_kg": 0.23}


def feed(link, *lines):
    link.feed(("\r\n".join(lines) + "\r\n").encode())


def command_token(link, phase):
    verb, token, actual_phase, _ = link.writes[-1].decode().strip().split(":", 3)
    assert verb == "JOB" and actual_phase == phase
    return token


@pytest.fixture
def controller():
    link = MentorTranscript()
    time = [0.0]
    adapter = MentorAdapter(link, PICK, {"A": PLACE}, LIMITS, (0, 0, 20, 20), 0.5,
                            phase_timeout_s=5, clock=lambda: time[0])
    feed(link, f"DETECT:{CYCLE}", f"WEIGHT:{CYCLE}:230")
    adapter.service()
    assert adapter.claim_detection()
    return adapter, link, time


def test_two_phase_transcript_correlates_each_command_and_consumes_cycle(controller):
    adapter, link, _ = controller
    job = adapter.start(REQUEST)
    pick = command_token(link, "PICK")
    feed(link, f"COMPLETE:{OTHER}", f"ACCEPT:{pick}")
    assert adapter.poll(job).accepted
    assert len(link.writes) == 1
    feed(link, f"COMPLETE:{pick}", f"COMPLETE:{pick}")
    assert adapter.poll(job).phase == "PLACE"
    place = command_token(link, "PLACE")
    assert place != pick
    feed(link, f"COMPLETE:{pick}", f"CLEAR:{CYCLE}", f"ACCEPT:{place}", f"COMPLETE:{place}")
    assert adapter.poll(job).state == "done"
    feed(link, f"DETECT:{CYCLE}", f"COMPLETE:{pick}", f"COMPLETE:{place}")
    adapter.service()
    assert not adapter.claim_detection()
    assert len(link.writes) == 2


@pytest.mark.parametrize("phase", ["PICK", "PLACE"])
@pytest.mark.parametrize("failure", ["timeout", "disconnect", "reset", "ambiguous", "no_accept", "cancel"])
def test_phase_faults_latch_and_never_replay(controller, phase, failure):
    adapter, link, time = controller
    job = adapter.start(REQUEST)
    token = command_token(link, "PICK")
    if phase == "PLACE":
        feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
        adapter.service()
        token = command_token(link, "PLACE")
    count = len(link.writes)
    if failure == "timeout":
        feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
        time[0] = 5.0
        count += 1
    elif failure == "disconnect":
        link.connected = False
    elif failure == "reset":
        feed(link, "RESET")
    elif failure == "ambiguous":
        feed(link, "DONE")
    elif failure == "no_accept":
        feed(link, f"COMPLETE:{token}")
    else:
        feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
        adapter.cancel(job)  # Cancellation wins over unread completion events.
        assert link.writes[-1] == f"CANCEL:{token}\n".encode()
        count += 1
    assert adapter.poll(job).state == "fault"
    if failure == "timeout":
        assert link.writes[-1] == f"CANCEL:{token}\n".encode()
    link.connected = True
    feed(link, f"CLEAR:{CYCLE}", f"DETECT:{OTHER}", f"WEIGHT:{OTHER}:230")
    adapter.service()
    assert not adapter.claim_detection()
    with pytest.raises(JobRejected):
        adapter.start(REQUEST)
    assert len(link.writes) == count


@pytest.mark.parametrize("weight", ["nan", "inf", "0", "-1", "501"])
def test_bad_weight_never_writes_a_pickup(controller, weight):
    adapter, link, _ = controller
    feed(link, f"WEIGHT:{CYCLE}:{weight}")
    with pytest.raises(JobRejected, match="weight"):
        adapter.start(REQUEST)
    assert not link.writes


def test_stale_weight_and_missing_route_and_footprint(controller):
    adapter, link, time = controller
    with pytest.raises(JobRejected, match="route"):
        adapter.start(dict(REQUEST, zone="REJECT"))
    with pytest.raises(JobRejected, match="footprint"):
        adapter.start(dict(REQUEST, pixel=(20, 10)))
    time[0] = 2.0
    with pytest.raises(JobRejected, match="weight"):
        adapter.start(REQUEST)
    assert not link.writes


def test_concurrent_starts_dispatch_once(controller):
    adapter, link, _ = controller
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=3)
        try:
            return adapter.start(REQUEST)
        except JobRejected:
            return None

    with ThreadPoolExecutor(2) as pool:
        jobs = list(pool.map(lambda _: attempt(), range(2)))
    assert sum(job is not None for job in jobs) == 1
    assert len(link.writes) == 1


def test_second_adapter_cannot_take_the_same_transport(controller):
    _, link, _ = controller
    with pytest.raises(ValueError, match="already has an owner"):
        MentorAdapter(link, PICK, {"A": PLACE}, LIMITS, (0, 0, 20, 20), 0.5)


def test_claim_token_binds_the_decision_even_if_replacement_weight_matches(controller):
    adapter, link, _ = controller
    feed(link, f"CLEAR:{CYCLE}", f"DETECT:{OTHER}", f"WEIGHT:{OTHER}:230")
    adapter.service()
    assert adapter.claim_detection() == OTHER
    assert adapter.read_kg(CYCLE) is None
    with pytest.raises(JobRejected, match="cycle changed"):
        adapter.start(REQUEST)
    assert not link.writes


def test_fragmented_queued_clear_blocks_dispatch(controller):
    adapter, link, _ = controller
    link.feed(b"LOG:pad\n" * 512, f"CLEAR:{CYCLE}".encode())
    with pytest.raises(JobRejected, match="serial input is pending"):
        adapter.start(REQUEST)
    link.feed(b"\n")
    with pytest.raises(JobRejected, match="cycle changed"):
        adapter.start(REQUEST)
    assert not link.writes


@pytest.mark.parametrize("phase", ["PICK", "PLACE"])
def test_queued_reset_wins_over_completion_across_read_boundaries(controller, phase):
    adapter, link, _ = controller
    job = adapter.start(REQUEST)
    token = command_token(link, "PICK")
    if phase == "PLACE":
        feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
        adapter.service()
        token = command_token(link, "PLACE")
    count = len(link.writes)
    feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
    link.feed(b"LOG:pad\n" * 512, b"RE", b"SET\n")
    assert adapter.poll(job).state == "fault"
    assert len(link.writes) == count


@pytest.mark.parametrize("event", ["RUN_START:1", "RUN_END", "DONE:extra"])
def test_unexpected_legacy_motion_cannot_complete_a_job(controller, event):
    adapter, link, _ = controller
    job = adapter.start(REQUEST)
    feed(link, event)
    assert adapter.poll(job).state == "fault"
    assert len(link.writes) == 1


def test_deadline_can_expire_while_receiving(controller):
    adapter, link, time = controller
    job = adapter.start(REQUEST)
    token = command_token(link, "PICK")
    feed(link, f"ACCEPT:{token}", f"COMPLETE:{token}")
    read = link.read

    def delayed_read(size):
        time[0] = 5.0
        return read(size)

    link.read = delayed_read
    assert adapter.poll(job).state == "fault"
    assert link.writes[1:] == [f"CANCEL:{token}\n".encode()]


def test_timeout_cancel_failure_preserves_fault(controller):
    adapter, link, time = controller
    job = adapter.start(REQUEST)
    link.connected = False
    time[0] = 5.0
    result = adapter.poll(job)
    assert result.state == "fault"
    assert "timed out" in result.reason and "cancel delivery failed" in result.reason
    link.connected = True
    adapter.cancel(job)
    assert len(link.writes) == 1


def test_buffered_weight_after_service_gap_needs_a_new_sample(controller):
    adapter, link, time = controller
    feed(link, f"WEIGHT:{CYCLE}:230")
    time[0] = 2.0
    with pytest.raises(JobRejected, match="weight"):
        adapter.start(REQUEST)
    assert not link.writes
    feed(link, f"WEIGHT:{CYCLE}:230")
    assert adapter.start(REQUEST)
