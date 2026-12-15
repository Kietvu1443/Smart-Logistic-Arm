"""Single-owner asynchronous mentor controller for offline integration.

The caller services the link regularly. There is no background worker or
automatic reconnect. All transport I/O and state transitions share one lock.
The transport must implement the correlated transcript contract, not the frozen
firmware's uncorrelated motion protocol.
"""

from collections import deque
from dataclasses import dataclass
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import uuid4

from .mentor_session import (
    TOKEN, MentorSession, MentorV3Session, ProtocolError, cancel_command, encode_waypoints, job_command, v3_frame,
)


class JobRejected(ValueError):
    pass


@dataclass(frozen=True)
class JobStatus:
    state: str
    phase: str
    accepted: bool
    reason: str = ""


@dataclass
class _Job:
    id: str
    place: str
    phase: str = "PICK"
    token: str = ""
    deadline: float = 0.0
    state: str = "running"
    accepted: bool = False


@dataclass(frozen=True)
class ControllerStatus:
    fault: str
    cycle: str | None
    job_id: str | None
    job: JobStatus | None


class MentorAdapter:
    def __init__(self, transport, pickup, destinations, limits, footprint, lifting_limit_kg,
                 *, phase_timeout_s=10.0, weight_max_age_s=2.0, clock=monotonic):
        if not all(type(value) in (int, float) and isfinite(value) and value > 0
                   for value in (lifting_limit_kg, phase_timeout_s, weight_max_age_s)):
            raise ValueError("positive finite lifting limit and timeouts required")
        left, top, right, bottom = footprint
        if not all(isfinite(value) for value in footprint) or not (left < right and top < bottom):
            raise ValueError("invalid pickup footprint")
        if any(type(lo) is not int or type(hi) is not int or not 0 <= lo <= hi <= 180
               for lo, hi in limits):
            raise ValueError("invalid joint limits")

        self._pickup = encode_waypoints(pickup, limits)
        self._destinations = {zone: encode_waypoints(steps, limits) for zone, steps in destinations.items()}
        for script in (self._pickup, *self._destinations.values()):
            job_command("0" * 32, "PLACE", script)  # Reserve space for the longer phase name.
        self._footprint = (left, top, right, bottom)
        self._capacity = lifting_limit_kg
        self._phase_timeout = phase_timeout_s
        self._weight_max_age = weight_max_age_s
        self._clock = clock
        self._session = MentorSession(transport)
        self._lock = RLock()
        self._job = None
        self._fault = ""
        self._cycles_seen = set()
        self._cycle = None
        self._claimed = self._dispatched = False
        self._weight = None
        self._weighed_at = 0.0
        self._last_service = self._clock()
        self._discard_weight = False

    def service(self):
        with self._lock:
            self._service()

    def claim_detection(self):
        with self._lock:
            if self._fault or self._cycle is None or self._claimed or self._running():
                return None
            self._claimed = True
            return self._cycle

    def read_kg(self, cycle):
        with self._lock:
            if (self._fault or not self._claimed or cycle is None or cycle != self._cycle or self._weight is None
                    or self._clock() - self._weighed_at >= self._weight_max_age):
                return None
            return self._weight

    def check_weight(self, weight):
        if type(weight) not in (int, float) or not isfinite(weight) or weight <= 0:
            raise JobRejected("weight unavailable or invalid")
        if weight > self._capacity:
            raise JobRejected("weight exceeds configured lifting limit")

    def start(self, request):
        with self._lock:
            drained = self._service()
            if self._fault:
                raise JobRejected(self._fault)
            if self._running() or self._dispatched:
                raise JobRejected("pickup already dispatched for this cycle")
            if not drained or request["cycle"] != self._cycle:
                raise JobRejected("pickup cycle changed or serial input is pending")
            self.check_weight(self.read_kg(request["cycle"]))
            if request["weight_kg"] != self._weight:
                raise JobRejected("weight changed after decision")
            x, y = request["pixel"]
            left, top, right, bottom = self._footprint
            if not (left <= x < right and top <= y < bottom):
                raise JobRejected("detection outside pickup footprint")
            place = self._destinations.get(request["zone"])
            if place is None:
                raise JobRejected("destination has no taught route")
            self._dispatched = True
            self._job = _Job(uuid4().hex, place)
            self._send_phase(self._pickup)
            return self._job.id

    def poll(self, job_id):
        with self._lock:
            self._get_job(job_id)
            self._service()
            return self._job_status()

    def status(self):
        with self._lock:
            return ControllerStatus(self._fault, self._cycle, self._job.id if self._job else None,
                                    self._job_status() if self._job else None)

    def cancel(self, job_id):
        with self._lock:
            job = self._get_job(job_id)
            if not self._running():
                return
            self._abort(job, "cancel requested")

    def _abort(self, job, reason):
        self._latch(f"{reason}; physical stop unconfirmed")
        try:
            self._session.send(cancel_command(job.token))
        except OSError:
            self._fault += "; cancel delivery failed"

    def _get_job(self, job_id):
        if self._job is None or self._job.id != job_id:
            raise KeyError(job_id)
        return self._job

    def _job_status(self):
        return JobStatus(self._job.state, self._job.phase, self._job.accepted, self._fault)

    def _running(self):
        return self._job is not None and self._job.state in ("running", "between", "finishing")

    def _latch(self, reason):
        self._fault = reason
        self._weight = None
        if self._running():
            self._job.state = "fault"

    def _send_phase(self, script):
        job = self._job
        job.token = uuid4().hex
        job.deadline = self._clock() + self._phase_timeout
        job.state = "running"
        job.accepted = False
        try:
            self._session.send(job_command(job.token, job.phase, script))
        except (OSError, ProtocolError) as exc:
            self._latch(f"phase dispatch failed: {exc}")

    def _service(self):
        if self._fault or self._check_timeout():
            return False
        if self._clock() - self._last_service >= self._weight_max_age:
            self._weight = None
            self._discard_weight = True
        try:
            for _ in range(8):
                events, drained = self._session.receive()
                if self._clock() - self._last_service >= self._weight_max_age:
                    self._weight = None
                    self._discard_weight = True
                self._last_service = self._clock()
                if self._check_timeout():
                    return False
                for event in events:
                    self._event(event)
                    if self._fault or self._check_timeout():
                        return False
                if drained:
                    break
        except (OSError, ProtocolError) as exc:
            self._latch(f"serial session failed: {exc}")
            return False
        if not drained or self._check_timeout():
            return False
        self._discard_weight = False
        # Dispatch commits at the bounded write while this lock is held. A
        # concurrent cancel can prevent it only if cancel obtains the lock first.
        if self._job and self._job.state == "between":
            self._job.phase = "PLACE"
            self._send_phase(self._job.place)
        elif self._job and self._job.state == "finishing":
            self._job.state = "done"
        return True

    def _check_timeout(self):
        if self._running() and self._clock() >= self._job.deadline:
            self._abort(self._job, f"{self._job.phase} timed out; completion unconfirmed")
            return True
        return False

    def _event(self, event):
        if event.kind in ("RESET", "ERROR"):
            self._latch(event.detail)
        elif event.kind == "LEGACY_MOTION" and self._running():
            self._latch(f"ambiguous uncorrelated motion event: {event.detail}")
        elif event.kind == "DETECT" and event.token not in self._cycles_seen:
            if self._cycle is not None or self._running():
                self._latch("new detection before prior cycle cleared")
                return
            self._cycles_seen.add(event.token)
            self._cycle = event.token
            self._claimed = self._dispatched = False
            self._weight = None
        elif event.kind == "CLEAR" and event.token == self._cycle:
            self._cycle = None
            self._weight = None
        elif event.kind == "WEIGHT" and event.token == self._cycle and not self._discard_weight:
            self._weight = float(event.detail) * 0.001 if event.detail else None
            self._weighed_at = self._clock()
        elif (event.kind in ("ACCEPT", "COMPLETE") and self._running()
              and event.token == self._job.token):
            self._phase_event(event.kind)

    def _phase_event(self, kind):
        job = self._job
        if job.state in ("between", "finishing"):
            return  # Duplicate acknowledgement of the completed phase.
        if kind == "ACCEPT":
            job.accepted = True
        elif not job.accepted:
            self._latch(f"{job.phase} completion arrived before acceptance")
        else:
            job.state = "between" if job.phase == "PICK" else "finishing"


_TRANSFERS = {
    "T1": ("1", "INTAKE", "SCALE"),
    "T2": ("1", "SCALE", "ENTRY"),
    "T3A": ("2", "SORT", "A"),
    "T3B": ("2", "SORT", "B"),
}


@dataclass(frozen=True)
class TransferPhase:
    transfer: str
    phase: str
    parcel_id: str
    station_cycle_id: str
    job_id: str
    phase_token: str
    sample_id: str = "-"

    def fields(self):
        if self.transfer not in _TRANSFERS or self.phase not in ("PICK", "PLACE"):
            raise JobRejected("invalid transfer or phase")
        ids = (self.parcel_id, self.station_cycle_id, self.job_id, self.phase_token)
        if not all(TOKEN.fullmatch(value) for value in ids):
            raise JobRejected("invalid transfer identity")
        if (self.sample_id != "-" if self.transfer == "T1" else not TOKEN.fullmatch(self.sample_id)):
            raise JobRejected("invalid sample reference for transfer")
        arm, source, destination = _TRANSFERS[self.transfer]
        station = source if self.phase == "PICK" else destination
        return (self.transfer, self.phase, arm, station, *ids, self.sample_id)


class MentorV3Adapter:
    """Correlate explicit simulated transfers on one injected stream."""

    def __init__(self, transport, *, clock=monotonic, **session_options):
        self.session = MentorV3Session(transport, **session_options)
        self._clock = clock
        self._deadline = 0.0
        self._lock = RLock()
        self._phase = None
        self._correlation = ()
        self.state = "idle"
        self._fault = False
        self._used_jobs = set()

    def begin(self):
        with self._lock:
            self._phase = None
            self._correlation = ()
            self.state = "idle"
            self._fault = False
            self._used_jobs.clear()
            self.session.begin()

    def submit(self, phase, steps, limits):
        fields = phase.fields()
        script = encode_waypoints(steps, limits)
        with self._lock:
            if self._fault:
                raise JobRejected("v3 adapter faulted")
            if phase.phase == "PICK":
                if self.state not in ("idle", "done") or phase.job_id in self._used_jobs:
                    raise JobRejected("existing or previously used transfer")
            else:
                pick = self._phase
                if (self.state != "picked" or pick is None or phase.phase_token == pick.phase_token
                        or (phase.transfer, phase.parcel_id, phase.job_id, phase.sample_id)
                        != (pick.transfer, pick.parcel_id, pick.job_id, pick.sample_id)):
                    raise JobRejected("PLACE requires its correlated PICK")
            try:
                seq = self.session.command("JOB", *fields, script)
            except OSError:
                self._latch()
                raise
            self._phase = phase
            self._correlation = (str(seq), *fields)
            self._used_jobs.add(phase.job_id)
            self._deadline = self._clock() + 60.0
            self.state = "sent"
            return seq

    def stop(self):
        with self._lock:
            self._latch()
            self.session.invalidate()
            self.session.stop()

    def service(self):
        """Keep telemetry and STOP acknowledgement available during faults."""
        with self._lock:
            if self.state in ("sent", "accepted") and self._clock() >= self._deadline:
                self.stop()
            try:
                events, drained = self.session.receive()
            except OSError:
                self._latch()
                raise
            diagnostics = []
            for kind, fields in events:
                if kind in ("BOOT", "STOPPED", "ERROR", "MALFORMED"):
                    self._latch()
                if kind not in ("ACCEPT", "COMPLETE"):
                    diagnostics.append((kind, fields))
                elif not self._fault and fields == self._correlation:
                    if kind == "ACCEPT" and self.state == "sent":
                        self.state = "accepted"
                    elif kind == "COMPLETE" and self.state == "accepted":
                        self.state = "picked" if self._phase.phase == "PICK" else "done"
                    elif kind == "COMPLETE" and self.state == "sent":
                        self.stop()
            return diagnostics, drained

    def _latch(self):
        self._fault = True
        self._phase = None
        self._correlation = ()
        self.state = "fault"


@dataclass
class StopTiming:
    requested_at: float
    write_started_at: float | None = None
    write_finished_at: float | None = None
    acknowledged_at: float | None = None
    delivery_error: str = ""
    attempts: int = 0
    last_attempt_at: float | None = None


class MentorSupervisor:
    """Run tick on the communication worker, independently of Brain.step."""

    def __init__(self, adapter, *, clock=monotonic, nonce=lambda: uuid4().hex):
        self.adapter = adapter
        self._clock = clock
        self._lock = RLock()
        self._pending = deque()
        self._healthy_at = clock()
        self._completed_step = False
        self._nonce = nonce
        self._stop_probe = None
        self._probe_attempts = 0
        self._probe_at = None
        self._heartbeat_at = None
        self._expired = False
        self.stop_timing = None

    def brain_progress(self):
        with self._lock:
            now = self._clock()
            if now - self._healthy_at >= 0.5:
                self._expired = True
            self._healthy_at = now
            self._completed_step = True

    def request_stop(self):
        with self._lock:
            if self.stop_timing is None:
                self.stop_timing = StopTiming(self._clock())
            self._pending.clear()

    def queue(self, verb, *args):
        if verb not in ("BEGIN", "RESET", "TARE", "ARM", "STATUS", "BELT", "CANCEL", "JOB"):
            raise ValueError("unsupported supervised operation")
        with self._lock:
            if self._expired or self.stop_timing is not None or len(self._pending) >= 16:
                raise JobRejected("supervisory queue unavailable")
            self._pending.append((verb, args))

    def _service_stop(self):
        with self._lock:
            now = self._clock()
            if self._expired or now - self._healthy_at >= 0.5:
                self._expired = True
                self.request_stop()
            stop = self.stop_timing
            if stop is None:
                return False
            if (stop.write_finished_at is not None or stop.attempts >= 3
                    or (stop.last_attempt_at is not None and now - stop.last_attempt_at < 0.01)):
                return True
            if stop.write_started_at is None:
                stop.write_started_at = now
            stop.attempts += 1
            stop.last_attempt_at = now
        try:
            self.adapter.stop()
        except OSError as exc:
            stop.delivery_error = str(exc)
        else:
            stop.write_finished_at = self._clock()
        return True

    def _confirm_stop(self, diagnostics):
        timing = self.stop_timing
        if timing.write_finished_at is None or timing.acknowledged_at is not None:
            return
        if self._stop_probe is not None:
            expected = (self._stop_probe, "FAULT_LATCHED", "0", "0", "0", "0", "0")
            if ("STOPSTATUS", expected) in diagnostics:
                timing.acknowledged_at = self._clock()
                return
        now = self._clock()
        if self._probe_attempts >= 3 or (self._probe_at is not None and now - self._probe_at < 0.05):
            return
        if self._stop_probe is None:
            self._stop_probe = self._nonce()
        self._probe_at = now
        self._probe_attempts += 1
        try:
            self.adapter.session.send(v3_frame("STATUS", self._stop_probe))
        except OSError:
            pass  # Retain the independently measured STOP write and retry only the diagnostic.

    def tick(self):
        stopped = self._service_stop()
        try:
            diagnostics, drained = self.adapter.service()
        except OSError:
            self.request_stop()
            self._service_stop()
            return []
        if stopped:
            self._confirm_stop(diagnostics)
            return diagnostics
        if self._service_stop():
            return diagnostics
        if self.adapter.state == "fault":
            self.request_stop()
            self._service_stop()
            return diagnostics
        now = self._clock()
        session = self.adapter.session
        if (self._completed_step and session.session_id is not None
                and (self._heartbeat_at is None or now - self._heartbeat_at >= 0.20)):
            try:
                session.command("HB")
            except (OSError, ProtocolError):
                self.request_stop()
                self._service_stop()
                return diagnostics
            self._heartbeat_at = now
        if drained:
            with self._lock:
                command = self._pending.popleft() if self._pending and self.stop_timing is None else None
            if command is not None and not self._service_stop():
                verb, args = command
                try:
                    if verb == "BEGIN":
                        self.adapter.begin()
                        self._heartbeat_at = None
                    elif verb == "JOB":
                        self.adapter.submit(*args)
                    else:
                        session.command(verb, *args)
                except (OSError, ProtocolError, JobRejected):
                    self.request_stop()
                    self._service_stop()
        return diagnostics

    def run(self, shutdown):
        """Serve an injected nonblocking transport until the caller stops the worker."""
        try:
            while not shutdown.is_set():
                self.tick()
                shutdown.wait(0.01)
        finally:
            self.request_stop()
            self._service_stop()
