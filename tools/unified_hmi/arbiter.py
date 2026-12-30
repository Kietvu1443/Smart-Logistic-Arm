"""Shared hardware ownership, COM port locking, provenance, and global STOP arbitration."""

from collections import deque
from datetime import datetime
from threading import RLock
from time import monotonic

from comms.mentor_session import ProtocolError


class OwnerMode:
    OFFLINE = "OFFLINE"
    MANUAL_TEACHING = "MANUAL_TEACHING"
    AUTO_OPERATIONS = "AUTO_OPERATIONS"
    FAULT_STOP = "FAULT_STOP"


class Provenance:
    REAL = "REAL"
    SIMULATED = "SIMULATED"
    DISCONNECTED = "DISCONNECTED"


VALID_OWNERS = {
    OwnerMode.OFFLINE,
    OwnerMode.MANUAL_TEACHING,
    OwnerMode.AUTO_OPERATIONS,
    OwnerMode.FAULT_STOP,
}
VALID_PROVENANCE = {Provenance.REAL, Provenance.SIMULATED, Provenance.DISCONNECTED}
SUBSYSTEMS = ("arm", "scale", "vision", "operations", "conveyor", "backend")


class HardwareArbiter:
    """Coordinates exclusive hardware ownership, COM ports, provenance, and Software STOP."""

    def __init__(self):
        self._lock = RLock()
        self.owner = OwnerMode.OFFLINE
        self.stop_reason = None
        self.stop_timestamp = None
        self.com_ports = {}
        self.provenance = {name: Provenance.DISCONNECTED for name in SUBSYSTEMS}
        self._stop_callbacks = {}
        self._events = deque(maxlen=300)
        self._event_seq = 0

    def _record(self, level, source, message):
        self._event_seq += 1
        self._events.append({
            "id": self._event_seq,
            "ts": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "level": level,
            "source": source,
            "message": message,
        })

    def claim_owner(self, mode):
        if mode not in (OwnerMode.MANUAL_TEACHING, OwnerMode.AUTO_OPERATIONS):
            raise ProtocolError("Invalid hardware owner mode.")
        with self._lock:
            if self.owner == OwnerMode.FAULT_STOP:
                raise ProtocolError("Software STOP is latched. Clear STOP / reset fault before resuming.")
            if self.owner not in (OwnerMode.OFFLINE, mode):
                raise ProtocolError(f"Hardware is currently owned by {self.owner}. Stop or release it first.")
            if self.owner != mode:
                self.owner = mode
                self._record("INFO", "ARBITER", f"Owner claimed: {mode}")
            return self.owner

    def release_owner(self, mode):
        with self._lock:
            if self.owner == mode:
                self.owner = OwnerMode.OFFLINE
                self._record("INFO", "ARBITER", f"Owner released: {mode}")
            return self.owner

    def acquire_port(self, port, holder):
        if not isinstance(port, str) or not port.strip():
            raise ProtocolError("Select a valid COM port.")
        if holder not in ("arm", "scale"):
            raise ProtocolError("Invalid COM port holder.")
        normalized = port.strip().upper()
        with self._lock:
            existing = self.com_ports.get(normalized)
            if existing is not None and existing != holder:
                raise ProtocolError(f"COM port {port.strip()} is already locked by {existing}.")
            self.release_port(holder)
            self.com_ports[normalized] = holder
            self._record("INFO", "ARBITER", f"Locked {normalized} for {holder}")
            return normalized

    def release_port(self, holder):
        with self._lock:
            removed = [p for p, owner in self.com_ports.items() if owner == holder]
            for p in removed:
                del self.com_ports[p]
                self._record("INFO", "ARBITER", f"Released {p} from {holder}")
            return removed

    def set_provenance(self, subsystem, value):
        if subsystem not in self.provenance:
            raise ProtocolError(f"Unknown subsystem: {subsystem}")
        if value not in VALID_PROVENANCE:
            raise ProtocolError(f"Invalid provenance value: {value}")
        with self._lock:
            if self.provenance[subsystem] != value:
                self.provenance[subsystem] = value
                self._record("INFO", subsystem.upper(), f"Provenance -> {value}")

    def register_stop_callback(self, name, fn):
        with self._lock:
            self._stop_callbacks[name] = fn

    def emergency_stop(self, reason="Software STOP"):
        with self._lock:
            self.owner = OwnerMode.FAULT_STOP
            self.stop_reason = str(reason or "Software STOP")
            self.stop_timestamp = monotonic()
            self._record("WARN", "STOP", f"Global emergency STOP: {self.stop_reason}")
            callbacks = list(self._stop_callbacks.items())
        results = {}
        for name, fn in callbacks:
            try:
                fn(self.stop_reason)
                results[name] = {"ok": True, "error": None}
            except Exception as exc:  # noqa: BLE001 - every stop callback must still run
                results[name] = {"ok": False, "error": str(exc)}
                with self._lock:
                    self._record("ERROR", "STOP", f"{name} stop callback error: {exc}")
        snap = self.snapshot()
        snap["stop_callbacks"] = results
        return snap

    def clear_stop(self, can_clear=True, reason=None):
        with self._lock:
            if not can_clear:
                raise ProtocolError(reason or "Reset latched controller fault before clearing Software STOP.")
            if self.owner == OwnerMode.FAULT_STOP:
                self.owner = OwnerMode.OFFLINE
                self.stop_reason = None
                self.stop_timestamp = None
                self._record("INFO", "ARBITER", "Software STOP cleared -> OFFLINE")
            return self.snapshot()

    def log_event(self, level, source, message):
        with self._lock:
            self._record(level, source, message)

    def recent_events(self, since_id=0):
        with self._lock:
            return [e for e in self._events if e["id"] > since_id]

    def snapshot(self):
        with self._lock:
            return {
                "owner": self.owner,
                "stop_reason": self.stop_reason,
                "com_ports": dict(self.com_ports),
                "provenance": dict(self.provenance),
                "recent_events": list(self._events)[-25:],
            }
