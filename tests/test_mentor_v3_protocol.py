from contextlib import ExitStack
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from queue import Queue
from shutil import which
import subprocess
import sys
from threading import Event, Thread

import pytest

from comms.mentor_adapter import JobRejected, MentorSupervisor, MentorV3Adapter, TransferPhase
from comms.mentor_session import ProtocolError, v3_frame
from sim.mentor_transcript import MentorTranscript
from tests.test_mentor_brain import make_brain
from fsm.machine import State


CLIENT = "1" * 32
CHALLENGE = "2" * 32
SESSION = "3" * 32
PICK = TransferPhase("T1", "PICK", "4" * 32, "5" * 32, "6" * 32, "7" * 32)
PLACE = replace(PICK, phase="PLACE", station_cycle_id="8" * 32, phase_token="9" * 32)
LIMITS = ((0, 180),) * 6
POSE = ((90,) * 6,)


def connect(adapter, link, *, client=CLIENT, challenge=CHALLENGE, session=SESSION):
    adapter.begin()
    assert link.writes[-1] == v3_frame("HELLO", client)
    reply = v3_frame("CHALLENGE", client, challenge)
    link.feed(reply[:8], reply[8:])
    assert adapter.service() == ([], False)
    assert adapter.service() == ([], False)
    assert link.writes[-1] == v3_frame("SESSION", client, challenge)
    link.feed(v3_frame("SESSION", client, challenge, session))
    assert adapter.service()[0] == [("SESSION", (session,))]


def event(kind, phase, sequence=1, session=SESSION):
    return v3_frame(kind, session, str(sequence), *phase.fields())


def test_correlates_every_identity_and_requires_pick_acceptance():
    link = MentorTranscript()
    adapter = MentorV3Adapter(link, nonce=lambda: CLIENT)
    connect(adapter, link)
    for invalid in (PLACE, replace(PICK, sample_id="a" * 32), replace(PICK, transfer="T2")):
        with pytest.raises(JobRejected):
            adapter.submit(invalid, POSE, LIMITS)
    assert adapter.submit(PICK, POSE, LIMITS) == 1
    with pytest.raises(JobRejected):
        adapter.submit(PICK, POSE, LIMITS)
    good = [SESSION, "1", *PICK.fields()]
    for index, wrong in enumerate(("f" * 32, "2", "T2", "PLACE", "2", "SORT", *("f" * 32,) * 5)):
        fields = good.copy()
        fields[index] = wrong
        link.feed(v3_frame("ACCEPT", *fields))
        adapter.service()
        assert adapter.state == "sent"
    link.feed(b"DONE\n", event("ACCEPT", PICK), event("ACCEPT", PICK), event("COMPLETE", PICK))
    for _ in range(4):
        adapter.service()
    assert adapter.state == "picked"
    for invalid in (replace(PLACE, job_id="a" * 32), replace(PLACE, phase_token=PICK.phase_token)):
        with pytest.raises(JobRejected):
            adapter.submit(invalid, POSE, LIMITS)
    assert adapter.submit(PLACE, POSE, LIMITS) == 2
    link.feed(event("COMPLETE", PICK) + event("ACCEPT", PLACE, 2) + event("COMPLETE", PLACE, 2))
    adapter.service()
    assert adapter.state == "done"
    assert len(link.writes) == 4
    with pytest.raises(JobRejected):
        adapter.submit(PICK, POSE, LIMITS)


def test_reconnect_rejects_stale_challenge_and_events_without_replaying():
    link = MentorTranscript()
    nonces = iter((CLIENT, "a" * 32))
    adapter = MentorV3Adapter(link, nonce=lambda: next(nonces))
    connect(adapter, link)
    adapter.submit(PICK, POSE, LIMITS)
    link.connected = False
    with pytest.raises(OSError):
        adapter.service()
    assert adapter.state == "fault"
    link.connected = True
    connect(adapter, link, client="a" * 32, challenge="b" * 32, session="c" * 32)
    link.feed(event("ACCEPT", PICK), event("COMPLETE", PICK))
    adapter.service()
    adapter.service()
    assert adapter.state == "idle"
    assert sum(frame.startswith(b"V3:JOB:") for frame in link.writes) == 1


def test_invalid_frames_recover_and_faulted_adapter_keeps_reading():
    link = MentorTranscript()
    adapter = MentorV3Adapter(link, nonce=lambda: CLIENT)
    connect(adapter, link)
    adapter.submit(PICK, POSE, LIMITS)
    link.feed(event("COMPLETE", PICK))
    adapter.service()
    assert adapter.state == "fault" and link.writes[-1] == b"\x00\nSTOP\n"
    link.feed(b"V3:STATUS:" + b"x" * 700, b"V3:STOPPED\nV3:STOPPED\n")
    assert adapter.service() == ([], False)
    assert adapter.service()[0] == [("MALFORMED", ()), ("STOPPED", ())]
    link.feed(v3_frame("STOPSTATUS", CHALLENGE, "FAULT_LATCHED", "0", "0", "0", "0", "0"))
    assert adapter.service()[0] == [("STOPSTATUS", (CHALLENGE, "FAULT_LATCHED", "0", "0", "0", "0", "0"))]
    with pytest.raises(ProtocolError, match="length"):
        v3_frame("JOB", "9" * 594)


def test_supervision_keeps_healthy_asynchronous_waiting_alive_and_prioritizes_stop():
    link = MentorTranscript()
    clock = [0.0]
    adapter = MentorV3Adapter(link, clock=lambda: clock[0], nonce=lambda: CLIENT)
    connect(adapter, link)
    worker = MentorSupervisor(adapter, clock=lambda: clock[0], nonce=lambda: CHALLENGE)
    brain, _ = make_brain()
    brain._supervisor = worker
    worker.tick()
    assert len(link.writes) == 2  # The worker cannot attest startup without a completed step.
    for tick in range(9):
        clock[0] = tick / 8
        brain.step()  # IDLE remains healthy while awaiting an asynchronous detection.
        worker.tick()
    assert [frame.split(b":")[1] for frame in link.writes[2:]] == [b"HB"] * 5
    worker.queue("JOB", PICK, POSE, LIMITS)
    worker.request_stop()
    clock[0] += 0.125
    worker.tick()
    assert b"\x00\nSTOP\n" in link.writes
    assert not any(frame.startswith(b"V3:JOB:") for frame in link.writes)
    clock[0] += 0.125
    link.feed(b"V3:STOPPED\n")
    worker.tick()
    timing = worker.stop_timing
    assert timing.acknowledged_at is None
    clock[0] += 0.125
    link.feed(v3_frame("STOPSTATUS", "f" * 32, "FAULT_LATCHED", "0", "0", "0", "0", "0"))
    worker.tick()
    assert timing.acknowledged_at is None
    clock[0] += 0.125
    link.feed(v3_frame("STOPSTATUS", CHALLENGE, "FAULT_LATCHED", "0", "0", "0", "0", "0"))
    worker.tick()
    assert timing.write_started_at - timing.requested_at == 0.125
    assert timing.write_finished_at == timing.write_started_at
    assert timing.acknowledged_at - timing.write_finished_at == 0.375


@pytest.mark.parametrize("operation", ["vision", "backend"])
def test_blocked_brain_operation_expires_at_deadline(operation):
    link = MentorTranscript()
    clock = [0.0]
    adapter = MentorV3Adapter(link, clock=lambda: clock[0], nonce=lambda: CLIENT)
    connect(adapter, link)
    worker = MentorSupervisor(adapter, clock=lambda: clock[0])
    brain, _ = make_brain()
    brain._supervisor = worker
    brain.step()
    entered, released = Event(), Event()

    def block(*args):
        entered.set()
        assert released.wait(3)
        return None

    if operation == "vision":
        brain.state = State.DETECT
        brain.detector.detect = block
    else:
        brain.backend.poll_manual = block
    running = Thread(target=brain.step)
    running.start()
    try:
        assert entered.wait(3)
        for now in (0, 0.25, 0.499):
            clock[0] = now
            worker.tick()
        assert worker.stop_timing is None
        clock[0] = 0.5
        worker.tick()
        assert worker.stop_timing.requested_at == 0.5
        assert b"\x00\nSTOP\n" in link.writes
    finally:
        released.set()
        running.join(3)
    assert not running.is_alive()
    clock[0] = 0.75
    worker.tick()
    assert not any(frame.startswith(b"V3:HB:") for frame in link.writes[5:])


def test_stop_retries_transient_failure_without_replaying_queued_motion():
    class ShortStop(MentorTranscript):
        failure = True

        def write(self, data):
            if data == b"\x00\nSTOP\n" and self.failure:
                self.failure = False
                return 3
            return super().write(data)

    link = ShortStop()
    clock = [0.0]
    adapter = MentorV3Adapter(link, clock=lambda: clock[0], nonce=lambda: CLIENT)
    connect(adapter, link)
    worker = MentorSupervisor(adapter, clock=lambda: clock[0])
    worker.queue("JOB", PICK, POSE, LIMITS)
    worker.request_stop()
    worker.tick()
    timing = worker.stop_timing
    assert timing.attempts == 1 and timing.write_finished_at is None
    clock[0] = 0.005
    worker.tick()
    assert timing.attempts == 1
    clock[0] = 0.02
    worker.tick()
    assert timing.attempts == 2 and timing.write_finished_at == 0.02
    assert b"\x00\nSTOP\n" in link.writes
    assert not any(frame.startswith(b"V3:JOB:") for frame in link.writes)


def test_heartbeat_has_margin_under_jitter_and_continuous_ingress():
    link = MentorTranscript()
    clock = [0.0]
    adapter = MentorV3Adapter(link, clock=lambda: clock[0], nonce=lambda: CLIENT)
    connect(adapter, link)
    worker = MentorSupervisor(adapter, clock=lambda: clock[0])
    sent = []
    elapsed_ms = 0
    for step in range(90):
        elapsed_ms += (10, 8, 24, 17, 35)[step % 5]
        clock[0] = elapsed_ms / 1000
        worker.brain_progress()
        link.feed(b"LOG:busy\n" * 100)
        before = len(link.writes)
        worker.tick()
        if len(link.writes) > before:
            assert link.writes[-1].startswith(b"V3:HB:")
            sent.append(clock[0])
    assert len(sent) > 5
    assert all(0.2 <= second - first <= 0.25 for first, second in zip(sent, sent[1:]))


@pytest.fixture(scope="module")
def native_build(tmp_path_factory):
    compiler_path = which("g++") or which("clang++")
    if compiler_path:
        compiler = [compiler_path]
    else:
        assert find_spec("ziglang") is not None, "Native verification requires g++, clang++, or ziglang"
        compiler = [sys.executable, "-m", "ziglang", "c++"]
    root = Path(__file__).resolve().parents[1]
    protocol = root / "firmware" / "old" / "mentor_control"
    directory = tmp_path_factory.mktemp("mentor-v3")

    def build(program):
        executable = directory / f"{program}.exe"
        sources = [str(protocol / source) for source in ("protocol.cpp", "controller.cpp",
                                                         "trajectory.cpp", "scale.cpp")]
        result = subprocess.run(compiler + ["-std=c++11", "-O1", "-UNDEBUG", "-I", str(protocol), *sources,
                                           str(root / "tests" / f"{program}.cpp"),
                                           "-o", str(executable)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return executable

    return build


@pytest.fixture(scope="module")
def protocol_executable(native_build):
    return native_build("mentor_v3_protocol")


def test_native_authority_and_framer(protocol_executable):
    result = subprocess.run([str(protocol_executable)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_native_negative_control_fails(protocol_executable):
    result = subprocess.run([str(protocol_executable), "--negative-control"],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "Mentor v3 native assertion negative control" in result.stderr


@pytest.fixture(scope="module")
def transcript_executable(native_build):
    return native_build("mentor_v3_transcript")


@pytest.mark.parametrize("reject", [False, True])
def test_host_and_native_firmware_complete_parcel(transcript_executable, reject):
    with subprocess.Popen([str(transcript_executable)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="ascii") as process, ExitStack() as cleanup:
        cleanup.callback(process.stdin.close)
        output = Queue()

        def read_output():
            for line in process.stdout:
                output.put(line)
            output.put(None)

        reader = Thread(target=read_output, daemon=True)
        reader.start()
        now = 0
        parcel = f"{77:032x}"
        cycles = [f"{90 + index:032x}" for index in range(8)]
        persisted = {}

        def exchange(command):
            process.stdin.write(f"{now} {command}\n")
            process.stdin.flush()
            events = []
            while (line := output.get(timeout=5)) != ".\n":
                assert line is not None, f"native fixture failed at {now}: {command}"
                events.append(line.encode("ascii"))
            return events

        link = MentorTranscript(on_write=lambda payload: exchange(f"RX {payload.hex()}"))
        adapter = MentorV3Adapter(link, clock=lambda: now / 1000, nonce=lambda: CLIENT)

        def fixture(at, command):
            nonlocal now
            assert at >= now
            now = at
            link.feed(*exchange(command))

        def station(index, clear=1):
            fixture(now, f"STATION {index} {parcel} {cycles[index]} 1 {clear}")

        def phase(transfer, place, index, sample="-"):
            arm1 = transfer in ("T1", "T2")
            pose = (90, 80, 95, 90, 90, 70) if arm1 else (85, 90, 100, 80, 95, 75)
            job_id = f"{100 + int(transfer[1]):032x}"
            token = f"{110 + 2 * int(transfer[1]) + place:032x}"
            adapter.submit(TransferPhase(transfer, "PLACE" if place else "PICK", parcel,
                                         cycles[index], job_id, token, sample), (pose,), LIMITS)
            adapter.service()
            assert adapter.state == "accepted"
            return job_id

        def finish_phase(index=None):
            start = now
            fixture(start + 20, "SERVICE")
            if index is not None:
                station(index)
            fixture(start + 140, "SERVICE")
            adapter.service()
            assert adapter.state == ("done" if index is not None else "picked")

        adapter.begin()
        adapter.service()
        adapter.service()
        assert adapter.session.session_id
        adapter.session.command("RESET")
        fixture(now, "EMPTY")
        adapter.session.command("TARE")
        for tick in range(1, 11):
            fixture(tick, "SCALE 1000")
        adapter.session.command("HB")
        adapter.session.command("ARM")
        fixture(10, "ENCODER 0")
        fixture(320, f"INTAKE {parcel} {cycles[0]} 500")
        station(0)
        phase("T1", False, 0)
        finish_phase()
        station(1, clear=0)
        phase("T1", True, 1)
        finish_phase(1)
        fixture(now, "SCALE 23934")  # Independent ready conversion before acquisition.
        fixture(now, f"WEIGH {parcel} {cycles[1]}")
        for tick in range(610, 651, 10):
            fixture(tick, "SCALE 23934")
        events = []
        while not (drained := adapter.service())[1]:
            events.extend(drained[0])
        [(kind, weight)] = events
        assert kind == "WEIGHT" and weight[:3] == (parcel, "SCALE", cycles[1])
        sample = weight[3]
        persisted[(parcel, sample)] = float(weight[4])
        assert 229 < persisted[(parcel, sample)] < 231
        fixture(now, f"PERSIST {parcel} {sample}")
        job_id = phase("T2", False, 1, sample)
        fixture(now, "LIFT")
        start = now
        fixture(start + 10, "SCALE 1000")
        fixture(now, f"GRIP {parcel} {job_id}")
        fixture(start + 20, "SERVICE")
        fixture(start + 140, "SERVICE")
        adapter.service()
        assert adapter.state == "picked"
        adapter.session.command("HB")
        station(2, clear=0)
        phase("T2", True, 2, sample)
        finish_phase(2)

        for leg in range(3):
            if leg:
                station(leg + 2)
                fixture(now, f"INSPECT {leg + 2} {parcel} {int(leg != 2 or not reject)}")
            adapter.session.command("HB")
            adapter.session.command("BELT", parcel, cycles[leg + 2], "20")
            start = now
            fixture(start + 20, f"ENCODER {(leg + 1) * 20}")
            fixture(start + 320, "SERVICE")
        station(5)
        fixture(now, f"CUSTODY {parcel} {cycles[5]} {sample}")
        adapter.session.command("HB")
        route = "T3B" if reject else "T3A"
        phase(route, False, 5, sample)
        finish_phase()
        destination = 7 if reject else 6
        station(destination, clear=0)
        phase(route, True, destination, sample)
        finish_phase(destination)
        persisted[parcel] = route
        fixture(now, f"FINISH {parcel}")
        assert persisted[parcel] == route and adapter.state == "done"
        process.stdin.close()
        assert process.wait(timeout=5) == 0
        reader.join(timeout=5)
