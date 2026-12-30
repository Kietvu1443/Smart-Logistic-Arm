"""HX711 & Simulated Scale service wrapping tools/scale_core.py under HardwareArbiter."""

import io
import csv
from queue import Empty
from threading import RLock
import time

from comms.mentor_session import ProtocolError
from comms.scale import MockScale
from tools.scale_core import (
    BAUD,
    Recorder,
    RollingWindow,
    SerialLink,
    cal_command,
    cal_readiness,
)
from tools.unified_hmi.arbiter import Provenance


class ScaleService:
    """Manages real HX711 serial or simulated scale state with honest provenance."""

    def __init__(self, arbiter):
        self.arbiter = arbiter
        self._lock = RLock()
        self.mode = None          # None | "simulated" | "serial"
        self.port = None
        self.baudrate = BAUD
        self._serial_link = None
        self._mock_scale = None
        self.window = RollingWindow()
        self.recorder = Recorder()

        self.raw = None
        self.grams = None
        self.offset = None
        self.factor = None
        self.factor_state = "unknown"
        self.last_message = ""
        self.error = ""
        self._sim_base_offset = 80000
        self._sim_factor = 420.0

    def _clear_readings(self):
        self.raw = None
        self.grams = None
        self.offset = None
        self.factor = None
        self.factor_state = "unknown"
        self.window.clear()
        self.recorder.stop()

    def connect(self, mode, port=None, baudrate=BAUD, serial_factory=SerialLink):
        if mode not in ("simulated", "serial"):
            raise ProtocolError("Scale mode must be 'simulated' or 'serial'.")
        with self._lock:
            self.disconnect()
            self.error = ""
            if mode == "simulated":
                self.mode = "simulated"
                self.port = "SIMULATED"
                self.baudrate = BAUD
                self._mock_scale = MockScale(kg=0.0)
                self.offset = self._sim_base_offset
                self.factor = self._sim_factor
                self.factor_state = "provisional"
                self.last_message = "Simulated HX711 connected (0.0 g)"
                self.arbiter.set_provenance("scale", Provenance.SIMULATED)
                self._inject_sim_samples(0.0, count=3)
            else:
                if type(baudrate) is not int or baudrate <= 0:
                    raise ProtocolError("Select a valid scale baudrate.")
                locked = self.arbiter.acquire_port(port, "scale")
                link = serial_factory()
                try:
                    link.open(locked, baud=baudrate)
                except Exception as exc:  # noqa: BLE001
                    self.arbiter.release_port("scale")
                    self.arbiter.set_provenance("scale", Provenance.DISCONNECTED)
                    raise ProtocolError(f"Failed to open scale port {locked}: {exc}") from exc
                self._serial_link = link
                self.mode = "serial"
                self.port = locked
                self.baudrate = baudrate
                self.last_message = f"Connected to {locked} @ {baudrate}"
                self.arbiter.set_provenance("scale", Provenance.REAL)
            return self.status()

    def disconnect(self):
        with self._lock:
            if self._serial_link is not None:
                try:
                    self._serial_link.close()
                finally:
                    self._serial_link = None
            self._mock_scale = None
            self.arbiter.release_port("scale")
            self.mode = None
            self.port = None
            self.error = ""
            self.last_message = "Disconnected"
            self._clear_readings()
            self.arbiter.set_provenance("scale", Provenance.DISCONNECTED)
            return self.status()

    def _inject_sim_samples(self, grams, count=1):
        now = time.time()
        self.grams = round(float(grams), 2)
        raw_val = int(round(self.offset + self.grams * self.factor))
        self.raw = raw_val
        for idx in range(count):
            t = now + idx * 0.01
            self.window.add(t, raw_val)
            self.recorder.add(t, raw_val, self.grams)

    def sim_set_load(self, grams):
        with self._lock:
            if self.mode != "simulated":
                raise ProtocolError("Simulated load is only available in SIMULATED scale mode.")
            try:
                g = float(grams)
            except (TypeError, ValueError) as exc:
                raise ProtocolError("Enter a valid load in grams.") from exc
            if g < 0 or g > 50000:
                raise ProtocolError("Simulated load must be between 0 and 50000 g.")
            self._mock_scale.kg = g / 1000.0
            self._inject_sim_samples(g, count=3)
            self.last_message = f"Simulated load: {g:.1f} g"
            return self.status()

    def _drain_serial(self):
        if self.mode != "serial" or self._serial_link is None:
            return
        while True:
            try:
                wall, msg = self._serial_link.q.get_nowait()
            except Empty:
                break
            self.last_message = msg.text or msg.kind
            if msg.kind == "raw":
                self.raw = msg.raw
                self.grams = msg.grams
                self.window.add(wall, msg.raw)
                self.recorder.add(wall, msg.raw, msg.grams)
            elif msg.kind == "tare":
                if msg.value is not None:
                    self.offset = int(msg.value)
            elif msg.kind == "cal":
                self.factor = msg.value
                self.factor_state = "validated"
            elif msg.kind == "cal_warn":
                self.factor = msg.value
                self.factor_state = "provisional"
            elif msg.kind == "factor":
                self.factor = msg.value
                self.factor_state = msg.state
            elif msg.kind == "rejected":
                self.factor = msg.value
                self.error = msg.text
            elif msg.kind == "not_found":
                self.error = msg.text
            elif msg.kind == "error":
                self.error = msg.text
                self.arbiter.log_event("ERROR", "SCALE", msg.text)

    def tare(self):
        with self._lock:
            if self.mode is None:
                raise ProtocolError("Connect the scale before taring.")
            self.error = ""
            if self.mode == "simulated":
                if self.raw is not None:
                    self.offset = self.raw
                self._mock_scale.kg = 0.0
                self._inject_sim_samples(0.0, count=3)
                self.last_message = f"Tared, offset: {self.offset}"
            else:
                self._serial_link.send("t")
                self.last_message = "Sent tare command (t)"
            return self.status()

    def calibrate(self, grams_text):
        with self._lock:
            if self.mode is None:
                raise ProtocolError("Connect the scale before calibrating.")
            self._drain_serial()
            try:
                cmd = cal_command(str(grams_text))
            except ValueError as exc:
                raise ProtocolError(str(exc)) from exc
            ok, delta, spread, reason = cal_readiness(self.offset, self.window.last_values(3), str(grams_text))
            if not ok:
                raise ProtocolError(reason)
            self.error = ""
            if self.mode == "simulated":
                ref_g = float(grams_text)
                self.factor = round(delta / ref_g, 4)
                self.factor_state = "validated"
                self.grams = round(ref_g, 2)
                self.last_message = f"Calibration factor: {self.factor} (validated)"
            else:
                self._serial_link.send(cmd)
                self.last_message = f"Sent calibration command ({cmd})"
            return self.status(cal_grams_text=str(grams_text))

    def set_recording(self, active):
        with self._lock:
            if active:
                if self.mode is None:
                    raise ProtocolError("Connect the scale before recording.")
                self.recorder.start()
                if self.mode == "simulated" and self.raw is not None:
                    self.recorder.add(time.time(), self.raw, self.grams)
            else:
                self.recorder.stop()
            return self.status()

    def export_csv_bytes(self):
        with self._lock:
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(self.recorder.HEADER)
            writer.writerows(self.recorder.rows)
            return buf.getvalue().encode("utf-8")

    def status(self, cal_grams_text="200"):
        with self._lock:
            self._drain_serial()
            provenance = self.arbiter.provenance["scale"]
            if self.mode is None:
                readiness = {"ok": False, "delta": None, "spread": None, "reason": "Scale disconnected"}
            else:
                ok, delta, spread, reason = cal_readiness(
                    self.offset, self.window.last_values(3), str(cal_grams_text or "200")
                )
                readiness = {"ok": ok, "delta": delta, "spread": spread, "reason": reason}
            return {
                "provenance": provenance,
                "connected": self.mode is not None,
                "mode": self.mode,
                "port": self.port,
                "baudrate": self.baudrate if self.mode == "serial" else None,
                "raw": self.raw,
                "grams": self.grams,
                "offset": self.offset,
                "factor": self.factor,
                "factor_state": self.factor_state,
                "window_stats": self.window.stats(),
                "readiness": readiness,
                "recording": self.recorder.active,
                "recorded_rows": len(self.recorder.rows),
                "last_message": self.last_message,
                "error": self.error,
            }
