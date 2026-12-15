"""Mentor ASCII framing and the correlated protocol used by Phase 2 transcripts.

The frozen firmware emits uncorrelated RUN_START/DONE. Only the offline
contract below supplies tokens. A transport must provide nonblocking read(size)
and bounded write(bytes), and raise OSError when the link is lost.
"""

import re
from dataclasses import dataclass
from threading import Lock
from weakref import WeakValueDictionary


TOKEN = re.compile(r"[0-9a-f]{32}")
GRAMS = re.compile(r"-?[0-9]{1,9}(?:\.[0-9]{1,6})?")
MAX_COMMAND = 600
MAX_LINE = 1024
_owners = WeakValueDictionary()
_owners_lock = Lock()


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class Event:
    kind: str
    token: str = ""
    detail: str = ""


def encode_waypoints(steps, limits):
    if len(limits) != 6 or not 1 <= len(steps) <= 30:
        raise ProtocolError("expected six joint limits and 1–30 waypoints")
    for step in steps:
        if len(step) != 6 or any(
            type(angle) is not int or not lo <= angle <= hi
            for angle, (lo, hi) in zip(step, limits)
        ):
            raise ProtocolError("invalid waypoint or angle outside joint limits")
    return "|".join(",".join(map(str, step)) for step in steps)


def job_command(token, phase, waypoints):
    if not TOKEN.fullmatch(token) or phase not in ("PICK", "PLACE"):
        raise ProtocolError("invalid job token or phase")
    if not re.fullmatch(r"[0-9,|]+", waypoints):
        raise ProtocolError("invalid waypoint wire data")
    cmd = f"JOB:{token}:{phase}:{waypoints}".encode("ascii")
    if len(cmd) > MAX_COMMAND:
        raise ProtocolError("job command exceeds the serial length limit")
    return cmd + b"\n"


def cancel_command(token):
    if not TOKEN.fullmatch(token):
        raise ProtocolError("invalid cancel token")
    return f"CANCEL:{token}\n".encode("ascii")


def parse_event(line):
    kind, sep, tail = line.partition(":")
    if kind in ("ACCEPT", "COMPLETE", "DETECT", "CLEAR", "WEIGHT") and sep:
        token, _, detail = tail.partition(":")
        if not TOKEN.fullmatch(token):
            raise ProtocolError(f"invalid {kind} token")
        suffix = tail[len(token):]
        if kind == "WEIGHT":
            if not GRAMS.fullmatch(detail):
                # Keep the token so the adapter can invalidate that cycle's sample.
                return Event(kind, token)
        elif suffix:
            raise ProtocolError(f"unexpected {kind} payload")
        return Event(kind, token, detail)
    if line in ("RESET", "BOOT") or line.startswith("BOOT:"):
        return Event("RESET", detail=line)
    if kind == "ERROR" or line == "STATE:ERROR_WAITING":
        return Event("ERROR", detail=line)
    if kind in ("DONE", "RUN_START", "RUN_END"):
        return Event("LEGACY_MOTION", detail=line)
    if kind in ("DETECT", "SENSOR"):
        return Event("LEGACY", detail=line)
    if kind in ("ACCEPT", "COMPLETE", "CLEAR", "WEIGHT"):
        raise ProtocolError(f"missing {kind} token")
    return Event("TELEMETRY", detail=line)


class MentorSession:
    """Own the injected stream and its receive buffer. Called by one adapter."""

    def __init__(self, transport):
        with _owners_lock:
            key = id(transport)
            if key in _owners:
                raise ValueError("serial transport already has an owner")
            _owners[key] = self
        self._transport = transport
        self._partial = b""

    def send(self, command):
        if self._transport.write(command) != len(command):
            raise OSError("incomplete serial write")

    def receive(self):
        chunk = self._transport.read(4096)
        lines = (self._partial + chunk).split(b"\n")
        self._partial = lines.pop()
        if len(self._partial) > MAX_LINE or any(len(line) > MAX_LINE for line in lines):
            raise ProtocolError("overlong serial line")
        events = []
        for line in lines:
            line = line.removesuffix(b"\r")
            if line:
                if not all(32 <= value <= 126 for value in line):
                    raise ProtocolError("non-printable serial data")
                events.append(parse_event(line.decode("ascii")))
        return events, not chunk and not self._partial
