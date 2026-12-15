"""Mentor ASCII framing and the correlated protocol used by Phase 2 transcripts.

The frozen firmware emits uncorrelated RUN_START/DONE. Only the offline
contract below supplies tokens. A transport must provide nonblocking read(size)
and bounded write(bytes), and raise OSError when the link is lost.
"""

import re
from dataclasses import dataclass
from threading import Lock
from uuid import uuid4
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


_FIELD = re.compile(r"[A-Za-z0-9_,|.\-]+")
_VERB = re.compile(r"[A-Z]+")


def v3_frame(verb, *fields):
    """Encode a complete v3 frame, counting all bytes before LF."""
    if not _VERB.fullmatch(verb) or not all(_FIELD.fullmatch(field) for field in fields):
        raise ProtocolError("invalid v3 field")
    frame = ":".join(("V3", verb, *fields)).encode("ascii")
    if len(frame) > MAX_COMMAND:
        raise ProtocolError("v3 frame exceeds the serial length limit")
    return frame + b"\n"


class MentorV3Session(MentorSession):
    """Own one offline stream and establish authority explicitly."""

    def __init__(self, transport, *, nonce=lambda: uuid4().hex):
        super().__init__(transport)
        self._nonce = nonce
        self._client = self._challenge = self.session_id = None
        self._seq = 0
        self._discard_line = False

    def invalidate(self):
        self._client = self._challenge = self.session_id = None

    def begin(self):
        self.invalidate()
        client = self._nonce()
        if not TOKEN.fullmatch(client):
            raise ProtocolError("invalid client nonce")
        self.send(v3_frame("HELLO", client))
        self._client = client

    def command(self, verb, *fields):
        if self.session_id is None or self._seq >= 0xFFFFFFFF:
            raise ProtocolError("v3 control authority unavailable")
        if verb not in ("HB", "RESET", "TARE", "ARM", "STATUS", "JOB", "CANCEL", "BELT"):
            raise ProtocolError("invalid v3 command")
        seq = self._seq + 1
        frame = v3_frame(verb, self.session_id, str(seq), *fields)
        try:
            self.send(frame)
        except OSError:
            self.invalidate()
            raise
        self._seq = seq
        return seq

    def stop(self):
        # Poison any partial command before framing the independent STOP.
        self.send(b"\x00\nSTOP\n")

    def receive(self):
        try:
            chunk = self._transport.read(4096)
        except OSError:
            self.invalidate()
            raise
        events = []
        for byte in chunk:
            if byte != 10:
                if not self._discard_line:
                    if len(self._partial) == MAX_COMMAND + 1:
                        self._partial = b""
                        self._discard_line = True
                    else:
                        self._partial += bytes((byte,))
                continue
            if self._discard_line:
                events.append(("MALFORMED", ()))
            elif self._partial:
                events.extend(self._receive_line(self._partial.removesuffix(b"\r")))
            self._partial = b""
            self._discard_line = False
        return events, not chunk and not self._partial and not self._discard_line

    def _receive_line(self, line):
        if line == b"BOOT":
            self.invalidate()
            return [("BOOT", ())]
        if not line.startswith(b"V3:"):
            return [("TELEMETRY", (line,))]
        try:
            _, verb, *fields = line.decode("ascii").split(":")
            v3_frame(verb, *fields)
        except (UnicodeError, ProtocolError):
            return [("MALFORMED", ())]
        if verb == "CHALLENGE":
            if (len(fields) == 2 and self._client is not None and fields[0] == self._client
                    and self._challenge is None and TOKEN.fullmatch(fields[1])):
                self.send(v3_frame("SESSION", *fields))
                self._challenge = fields[1]
        elif verb == "SESSION":
            if (len(fields) == 3 and self._challenge is not None
                    and fields[:2] == [self._client, self._challenge] and TOKEN.fullmatch(fields[2])):
                self.session_id = fields[2]
                self._client = self._challenge = None
                self._seq = 0
                return [("SESSION", (self.session_id,))]
        elif verb == "STOPPED":
            if not fields:
                return [(verb, ())]
        elif verb == "STOPSTATUS":
            if len(fields) == 7 and TOKEN.fullmatch(fields[0]):
                return [(verb, tuple(fields))]
        elif self.session_id is not None and fields and fields[0] == self.session_id:
            return [(verb, tuple(fields[1:]))]
        return []
