"""Single-owner asynchronous mentor controller for offline integration.

The caller services the link regularly. There is no background worker or
automatic reconnect. All transport I/O and state transitions share one lock.
The transport must implement the correlated transcript contract, not the frozen
firmware's uncorrelated motion protocol.
"""

from dataclasses import dataclass
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import uuid4

from .mentor_session import MentorSession, ProtocolError, cancel_command, encode_waypoints, job_command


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
