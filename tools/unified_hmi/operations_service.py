"""Operations service wrapping fsm/machine.py (Brain) and fuzzy/controller.py under HardwareArbiter."""

from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Event, RLock, Thread
import time

import numpy as np
import requests

from comms.mentor_session import ProtocolError
from comms.scale import MockScale
from config import load_config
from fsm.machine import Brain, State
import fuzzy.controller as fuzzy_ctrl
from qr.decoder import parse_payload, zone_for_origin
from sim.mocks import MockESP32
from tools.unified_hmi.arbiter import OwnerMode, Provenance
from vision.detector import Detection


FIRMWARE_CAPABILITIES = {
    "firmware_profile": "C4 Physical Teaching",
    "conveyor_available": False,
    "real_auto_sort_available": False,
    "reason": "Unavailable on current firmware (C4 Physical Teaching lacks BELT, integrated HX711, and JOB commands).",
}


class _SimParcelFeed:
    """Controllable simulated parcel feed consumed by Brain.step()."""

    def __init__(self):
        self.presets = [
            {"cls": "box", "conf": 0.92, "weight_kg": 0.85, "qr": "P001|HN"},
            {"cls": "bag", "conf": 0.88, "weight_kg": 1.40, "qr": "P002|HCM"},
            {"cls": "box", "conf": 0.90, "weight_kg": 0.65, "qr": "P003|DN"},
            {"cls": "damaged", "conf": 0.81, "weight_kg": 0.95, "qr": "P004|HN"},
        ]
        self.idx = 0
        self.override = None
        self.current = dict(self.presets[0])

    def next_parcel(self):
        if self.override is not None:
            self.current = dict(self.override)
        else:
            self.current = dict(self.presets[self.idx % len(self.presets)])
            self.idx += 1
        return self.current

    def read_frame(self):
        self.next_parcel()
        return np.zeros((480, 640, 3), dtype=np.uint8)

    def detect(self, _frame):
        p = self.current
        return Detection(cls=p["cls"], conf=float(p["conf"]), cx=320.0, cy=240.0, w=120.0, h=100.0)

    def read_kg(self):
        return float(self.current["weight_kg"])

    def decode_qr(self, _frame):
        return self.current["qr"]


class OperationsService:
    """Manages Simulated Operations (Brain + Fuzzy + Stats) and honest firmware gating."""

    def __init__(self, arbiter, root_dir=None, cfg=None, enable_backend_probe=False):
        self.arbiter = arbiter
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parents[2]
        self.cfg = cfg or load_config(self.root_dir / "config.yaml")
        self.enable_backend_probe = bool(enable_backend_probe)
        self._lock = RLock()

        self._feed = _SimParcelFeed()
        self._sim_esp32 = MockESP32()
        self._sim_scale = MockScale(kg=0.85)
        self._sim_scale.read_kg = self._feed.read_kg

        class _SimCamera:
            def __init__(self, feed):
                self._feed = feed
            def read(self):
                return self._feed.read_frame()

        class _SimDetector:
            def __init__(self, feed):
                self._feed = feed
            def detect(self, frame):
                return self._feed.detect(frame)

        # Patch qr_decoder inside fsm.machine only via Brain instance? Brain imports decode_qr directly.
        # Keep Brain unmodified: we inject a camera/detector and wrap decode_qr only on the instance step if needed,
        # or render a tiny QR in _SimParcelFeed.read_frame()! Rendering real OpenCV QR in read_frame() means
        # Brain calls the unmodified qr.decoder.decode_qr()!
        self._camera = _SimCamera(self._feed)
        self._detector = _SimDetector(self._feed)
        self._make_qr_frame()

        self.brain = Brain(self.cfg, self._camera, self._detector, self._sim_scale, self._sim_esp32, backend=None)
        self.auto_running = False
        self._thread = None
        self._stop_event = Event()
        self._last_step_ts = None
        self.stats = {"total": 0, "A": 0, "B": 0, "C": 0, "REJECT": 0, "errors": 0}
        self.last_decision = None
        self.recent_history = deque(maxlen=50)
        self.backend_status = {"reachable": False, "url": self.cfg.get("inspection", {}).get("api_base_url", ""), "checked_at": None}

        self.arbiter.register_stop_callback("operations", self.emergency_stop)

    def _make_qr_frame(self):
        feed = self._feed

        def read_with_qr():
            p = feed.next_parcel()
            img = np.full((320, 320, 3), 255, dtype=np.uint8)
            try:
                qr = cv2.QRCodeEncoder_create().encode(p["qr"])
                if qr is not None and qr.size:
                    qr_bgr = cv2.cvtColor(qr, cv2.COLOR_GRAY2BGR)
                    qr_big = cv2.resize(qr_bgr, (220, 220), interpolation=cv2.INTER_NEAREST)
                    img[50:270, 50:270] = qr_big
            except Exception:
                pass
            return img

        self._camera.read = read_with_qr

    def set_sim_parcel(self, *, weight_kg=None, conf=None, cls=None, qr=None, use_cycle=False):
        with self._lock:
            if use_cycle:
                self._feed.override = None
                return self.status()
            cur = dict(self._feed.override or self._feed.current)
            if weight_kg is not None:
                w = float(weight_kg)
                if not 0.0 <= w <= 10.0:
                    raise ProtocolError("Simulated weight_kg must be in 0.0..10.0 kg.")
                cur["weight_kg"] = w
            if conf is not None:
                c = float(conf)
                if not 0.05 <= c <= 1.0:
                    raise ProtocolError("Simulated confidence must be in 0.05..1.0.")
                cur["conf"] = c
            if cls is not None:
                if cls not in ("box", "bag", "damaged"):
                    raise ProtocolError("Simulated class must be box, bag, or damaged.")
                cur["cls"] = cls
            if qr is not None:
                cur["qr"] = str(qr)
            self._feed.override = cur
            return self.status()

    def _record_cycle_completion(self):
        zone = self.brain.zone or "REJECT"
        self.stats["total"] += 1
        if zone in self.stats:
            self.stats[zone] += 1
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "parcel_id": self.brain.parcel_id or "—",
            "qr_text": self.brain.qr_text or self._feed.current["qr"],
            "cls": self.brain.det.cls if self.brain.det else "—",
            "conf": round(float(self.brain.det.conf), 2) if self.brain.det else 0.0,
            "weight_kg": round(float(self.brain.weight), 2),
            "risk": round(float(self.brain.risk), 1) if self.brain.risk is not None else 0.0,
            "grip": round(float(self.brain.grip), 1),
            "speed": round(float(self.brain.speed), 1),
            "engine": fuzzy_ctrl.engine,
            "zone": zone,
        }
        self.last_decision = entry
        self.recent_history.appendleft(entry)

    def _advance_once(self):
        before = self.brain.state
        self.brain.step()
        after = self.brain.state
        self._last_step_ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        if before == State.PICK and after == State.PLACE:
            self._record_cycle_completion()
        elif after == State.ERROR and before != State.ERROR:
            self.stats["errors"] += 1

    def start_auto(self, mode="simulated", step_interval_s=0.3):
        if mode != "simulated":
            raise ProtocolError(FIRMWARE_CAPABILITIES["reason"])
        with self._lock:
            if self.brain.estopped:
                raise ProtocolError("Brain is E-STOPPED. Clear STOP / reset before starting.")
            self.arbiter.claim_owner(OwnerMode.AUTO_OPERATIONS)
            self.arbiter.set_provenance("operations", Provenance.SIMULATED)
            self.arbiter.set_provenance("conveyor", Provenance.SIMULATED)
            if self.brain.state == State.MANUAL:
                self.brain._reset()
                self.brain.state = State.IDLE
            if self.auto_running:
                return self.status()
            self.auto_running = True
            self._stop_event.clear()
            interval = max(0.05, min(float(step_interval_s), 2.0))
            self._thread = Thread(target=self._loop, args=(interval,), daemon=True)
            self._thread.start()
            return self.status()

    def _loop(self, interval):
        while not self._stop_event.wait(interval):
            with self._lock:
                if not self.auto_running or self.brain.estopped or self.arbiter.owner == OwnerMode.FAULT_STOP:
                    self.auto_running = False
                    break
                self._advance_once()

    def stop_auto(self):
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self.auto_running = False
        if thread is not None:
            thread.join(timeout=1.5)
        with self._lock:
            self.arbiter.release_owner(OwnerMode.AUTO_OPERATIONS)
            self.arbiter.set_provenance("operations", Provenance.DISCONNECTED)
            self.arbiter.set_provenance("conveyor", Provenance.DISCONNECTED)
            return self.status()

    def single_step(self):
        with self._lock:
            if self.brain.estopped:
                raise ProtocolError("Brain is E-STOPPED. Clear STOP / reset before stepping.")
            was_offline = self.arbiter.owner == OwnerMode.OFFLINE
            self.arbiter.claim_owner(OwnerMode.AUTO_OPERATIONS)
            self.arbiter.set_provenance("operations", Provenance.SIMULATED)
            self.arbiter.set_provenance("conveyor", Provenance.SIMULATED)
            try:
                if self.brain.state == State.MANUAL:
                    self.brain._reset()
                    self.brain.state = State.IDLE
                self._advance_once()
            finally:
                if was_offline and not self.auto_running:
                    self.arbiter.release_owner(OwnerMode.AUTO_OPERATIONS)
            return self.status()

    def set_manual(self, enabled):
        with self._lock:
            if enabled:
                self.stop_auto()
                self.brain.state = State.MANUAL
            else:
                if self.brain.estopped:
                    raise ProtocolError("Clear Software STOP before leaving MANUAL/E-STOP state.")
                self.brain._reset()
                self.brain.state = State.IDLE
            return self.status()

    def conveyor_command(self, mode="real", action="start"):
        if mode == "real":
            raise ProtocolError(FIRMWARE_CAPABILITIES["reason"])
        return self.status()

    def emergency_stop(self, _reason="Software STOP"):
        with self._lock:
            self._stop_event.set()
            self.auto_running = False
            self.brain.estopped = True
            self.brain.state = State.MANUAL
            self.arbiter.set_provenance("operations", Provenance.DISCONNECTED)
            self.arbiter.set_provenance("conveyor", Provenance.DISCONNECTED)

    def clear_estop(self):
        with self._lock:
            self.brain.estopped = False
            self.brain._reset()
            self.brain.state = State.IDLE
            return self.status()

    def reset_stats(self):
        with self._lock:
            self.stats = {"total": 0, "A": 0, "B": 0, "C": 0, "REJECT": 0, "errors": 0}
            self.recent_history.clear()
            self.last_decision = None
            return self.status()

    def probe_backend(self, force=False):
        if not self.enable_backend_probe and not force:
            return self.backend_status
        base = self.cfg.get("inspection", {}).get("api_base_url", "http://127.0.0.1:8000/api/v1").rstrip("/")
        checked = datetime.now().strftime("%H:%M:%S")
        try:
            resp = requests.get(f"{base}/health/live", timeout=0.35, allow_redirects=False)
            reachable = resp.status_code == 200
        except requests.RequestException:
            reachable = False
        with self._lock:
            self.backend_status = {"reachable": reachable, "url": base, "checked_at": checked}
            self.arbiter.set_provenance("backend", Provenance.REAL if reachable else Provenance.DISCONNECTED)
            return dict(self.backend_status)

    def status(self):
        with self._lock:
            return {
                "provenance": self.arbiter.provenance["operations"],
                "conveyor_provenance": self.arbiter.provenance["conveyor"],
                "auto_running": self.auto_running,
                "fsm_state": self.brain.state.name,
                "estopped": self.brain.estopped,
                "hw_error": self.brain.hw_error,
                "parcel_id": self.brain.parcel_id,
                "qr_text": self.brain.qr_text,
                "zone": self.brain.zone,
                "weight_kg": round(float(self.brain.weight), 3),
                "risk": round(float(self.brain.risk), 1) if self.brain.risk is not None else None,
                "grip": round(float(self.brain.grip), 1),
                "speed": round(float(self.brain.speed), 1),
                "fuzzy_engine": fuzzy_ctrl.engine,
                "last_step_ts": self._last_step_ts,
                "stats": dict(self.stats),
                "last_decision": self.last_decision,
                "recent_history": list(self.recent_history),
                "sim_parcel": dict(self._feed.override or self._feed.current),
                "sim_cycling": self._feed.override is None,
                "capabilities": dict(FIRMWARE_CAPABILITIES),
                "backend": dict(self.backend_status),
            }


import cv2  # noqa: E402
