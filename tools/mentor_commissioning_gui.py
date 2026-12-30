"""Virtual Mentor teaching with the native simulator or isolated ESP32-S3 target."""

import argparse
from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import subprocess
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, ttk
from uuid import uuid4

from comms.mentor_session import TOKEN, ProtocolError, encode_waypoints, v3_frame


JOINTS = ("Base", "Shoulder", "Elbow", "Wrist", "Tool rotation", "Gripper")
LIMITS = ((0, 180),) * 5 + ((50, 150),)
FRESH_SECONDS = 0.75


def scenario_steps(document):
    if not isinstance(document, dict) or document.get("version") != "2.0":
        raise ProtocolError("Choose a Mentor v2 JSON scenario.")
    steps = document.get("steps")
    if not isinstance(steps, list) or any(not isinstance(step, list) for step in steps):
        raise ProtocolError("Each waypoint must contain six joint angles.")
    encode_waypoints(steps, LIMITS)
    return steps


class CommissioningLink:
    def __init__(self, allow_physical=False):
        self.lines = SimpleQueue()
        self.client = self.challenge = self.session = None
        self.sequence = self.last_status = 0
        self.state = "Disconnected"
        self.verified = False
        self.allow_physical = bool(allow_physical)
        self.output_mode = None
        self.probe_result = None
        self.channel_map = None
        self.pose_seeded = None
        self.j5_limits_verified = False
        self.j5_pose_verified = False
        self.last_pwm = None
        self.direct_gripper = False
        self.j5_pulse = {"min_us": 500, "max_us": 2500, "min_ticks": 102, "max_ticks": 512, "confirmed": False}
        self.port = None
        self.baudrate = None
        self.firmware_id = None
        self.logs = deque(maxlen=500)
        self._log_seq = 0
        self.auto_connect = True
        self.fault = "NONE"
        self.angles = None
        self.timed_motion = None
        self.guarded_motion = False
        self.observed = float("-inf")
        self.pending = None
        self.stop_wait = None
        self.last_poll = float("-inf")

    def log(self, level, direction, text, noisy=False):
        self._log_seq += 1
        self.logs.append({
            "id": self._log_seq,
            "ts": datetime.now().strftime("%H:%M:%S.%f")[:-3],
            "level": level,
            "dir": direction,
            "text": text,
            "noisy": bool(noisy),
        })

    def recent_logs(self, since_id=0):
        return [entry for entry in self.logs if entry["id"] > since_id]

    def clear_logs(self):
        self.logs.clear()

    def connect(self):
        self.client, self.challenge, self.session = uuid4().hex, None, None
        self.sequence = self.last_status = 0
        self.pending = None
        self.observed = float("-inf")
        self.timed_motion = None
        self.guarded_motion = False
        self.state = "Connecting"
        self.log("INFO", "SYS", f"Connecting session on {self.port or 'target'}...")
        self.log("INFO", "TX", "V3:COMMHELLO:<client>")
        self._write(v3_frame("COMMHELLO", self.client))

    def command(self, verb, *fields):
        if not self.session:
            raise ProtocolError("Connect to the commissioning target first.")
        sequence = self.sequence + 1
        summary = f"V3:COMM{verb}:#{sequence}" + (f":{':'.join(fields)}" if fields else "")
        self.log("INFO", "TX", summary, noisy=(verb in ("HB", "STATUS")))
        self._write(v3_frame("COMM" + verb, self.session, str(sequence), *fields))
        self.sequence = sequence
        return sequence

    def action(self, verb, *fields):
        expected = {
            "ARM": ("DISARMED",),
            "RESET": ("FAULT",),
            "RUNHOLD": ("READY",),
            "RUNT": ("READY",),
            "PROBE": ("DISARMED",),
            "SETMAP": ("DISARMED",),
            "SETPOSE": ("DISARMED",),
            "SETLIMITS": ("DISARMED",),
            "SETPULSE": ("DISARMED",),
            "VERIFYGRIPPERLIMITS": ("DISARMED",),
            "VERIFYGRIPPERPOSE": ("DISARMED",),
            "DIRECTGRIPPER": ("DISARMED",),
            "READPWM": ("DISARMED", "READY", "RUNNING", "FAULT"),
            "AUTH": ("DISARMED",),
            "INHIBIT": ("DISARMED", "READY", "RUNNING", "FAULT"),
        }
        if self.pending is not None or not self.fresh or self.state not in expected[verb]:
            raise ProtocolError("Current commissioning state does not permit this action.")
        if verb in ("DIRECTGRIPPER", "SETPULSE", "SETLIMITS", "SETPOSE", "VERIFYGRIPPERLIMITS", "VERIFYGRIPPERPOSE") and (
            self.output_mode not in (None, "INHIBITED")
            or (self.timed_motion is not None and self.timed_motion.get("phase") != "IDLE")
        ):
            raise ProtocolError(f"{verb} can only be changed while disarmed, inhibited, and stationary.")
        if verb == "INHIBIT":
            self.pose_seeded = None
            self.j5_pose_verified = False
        if verb in ("ARM", "AUTH"):
            # RESET clears controller heartbeat evidence regardless of the polling cadence.
            self.command("HB")
        self.pending = self.command(verb, *fields)

    @property
    def fresh(self):
        return self.session is not None and monotonic() - self.observed < FRESH_SECONDS

    def stop(self):
        if not self.verified:
            raise ProtocolError("Software STOP requires a verified commissioning target.")
        self.session = self.client = self.challenge = None
        self.pending = None
        self.pose_seeded = None
        self.stop_wait = monotonic()
        self.state = "Software STOP requested"
        self.log("WARN", "TX", "STOP (Software STOP requested)")
        self._write(b"\x00\nSTOP\n")

    def poll(self, keepalive=True):
        for _ in range(32):
            try:
                line = self.lines.get_nowait()
            except Empty:
                break
            self._accept(line.decode("ascii").strip())
        now = monotonic()
        if self.stop_wait is not None and now - self.stop_wait >= FRESH_SECONDS:
            self.stop_wait = None
            self.state = "Software STOP unconfirmed"
        if keepalive and self.session and now - self.last_poll >= 0.2:
            self.command("HB")
            self.command("STATUS")
            self.last_poll = now

    def _accept(self, line):
        fields = line.split(":")
        if fields == ["C4", "BOOT", "INHIBITED"]:
            self.verified = False
            self.session = self.pending = None
            self.timed_motion = None
            self.guarded_motion = False
            self.pose_seeded = None
            self.j5_limits_verified = False
            self.j5_pose_verified = False
            self.direct_gripper = False
            self.firmware_id = "C4 Commissioning (INHIBITED)"
            self.log("INFO", "RX", line)
            self.state = "Commissioning target restarted · connect"
            if self.auto_connect:
                self.connect()
        elif fields == ["V3", "STOPPED"] and self.stop_wait is not None:
            self.stop_wait = None
            self.log("WARN", "RX", line)
            self.state = "Software STOP acknowledged · reconnect to reset"
        elif fields[:2] == ["C4", "FAULT"] and len(fields) == 3:
            self.session = self.pending = None
            self.pose_seeded = None
            self.j5_pose_verified = False
            self.log("ERROR", "RX", line)
            self.state = f"Fault {fields[2]} · reconnect to reset"
        elif fields[:3] == ["C4", "CHALLENGE", self.client] and len(fields) == 4:
            if self.challenge is None and TOKEN.fullmatch(fields[3]):
                self.challenge = fields[3]
                self.log("INFO", "RX", "C4:CHALLENGE:<client>:<challenge>")
                self.log("INFO", "TX", "V3:COMMSESSION:<client>:<challenge>")
                self._write(v3_frame("COMMSESSION", self.client, self.challenge))
        elif fields[:4] == ["C4", "SESSION", self.client, self.challenge] and len(fields) == 5:
            if self.challenge and TOKEN.fullmatch(fields[4]):
                self.session = fields[4]
                self.client = self.challenge = None
                self.last_poll = float("-inf")
                self.log("INFO", "RX", "C4:SESSION:<authenticated>")
        elif fields[:2] == ["C4", "PROBE"] and len(fields) == 6:
            self.probe_result = {
                "ok": fields[2] == "OK",
                "sda": int(fields[3]),
                "scl": int(fields[4]),
                "address": fields[5],
            }
            self.log("INFO" if self.probe_result["ok"] else "ERROR", "RX", line)
        elif fields[:2] == ["C4", "MAP"] and len(fields) == 3:
            self.channel_map = [int(ch) for ch in fields[2].split(",")]
            self.j5_limits_verified = False
            self.j5_pose_verified = False
            self.log("INFO", "RX", line)
        elif fields[:2] == ["C4", "POSE"] and len(fields) == 3:
            self.pose_seeded = [int(a) for a in fields[2].split(",")]
            self.j5_pose_verified = False
            self.log("INFO", "RX", line)
        elif fields[:2] == ["C4", "PWM"] and len(fields) == 6:
            self.last_pwm = {
                "channel": int(fields[2]),
                "on": int(fields[3]),
                "off": int(fields[4]),
                "prescale": int(fields[5]),
            }
            self.log("INFO", "RX", line)
        elif fields[:2] == ["C4", "DIRECTGRIPPER"] and len(fields) == 3 and fields[2] in ("ON", "OFF"):
            self.direct_gripper = (fields[2] == "ON")
            self.log("INFO", "RX", line)
        elif fields[:2] == ["C4", "PULSE"] and len(fields) == 7:
            ch = int(fields[2])
            if ch == 5:
                self.j5_pulse = {
                    "min_us": int(fields[3]),
                    "max_us": int(fields[4]),
                    "min_ticks": int(fields[5]),
                    "max_ticks": int(fields[6]),
                    "confirmed": True,
                }
                self.j5_limits_verified = False
                self.j5_pose_verified = False
            self.log("INFO", "RX", line)
        elif fields[:2] == ["C4", "J5VERIFY"] and len(fields) == 4 and fields[2] in ("0", "1") and fields[3] in ("0", "1"):
            self.j5_limits_verified = (fields[2] == "1")
            self.j5_pose_verified = (fields[3] == "1")
            self.log("INFO", "RX", line)
        elif fields[:4] == ["C4", "BOOT", "PULSE", "CH5"] and len(fields) == 6 and fields[4].endswith("us") and fields[5].endswith("ticks"):
            lo_us, hi_us = map(int, fields[4][:-2].split("-"))
            lo_ticks, hi_ticks = map(int, fields[5][:-5].split("-"))
            self.j5_pulse = {
                "min_us": lo_us,
                "max_us": hi_us,
                "min_ticks": lo_ticks,
                "max_ticks": hi_ticks,
                "confirmed": True,
            }
            self.log("INFO", "RX", line)
        elif self.session and fields[:3] == ["C4", "STATUS", self.session] and (
                len(fields) in (8, 13) or len(fields) == 14 and fields[-1] == "GUARDED"):
            self.guarded_motion = len(fields) == 14
            if self.guarded_motion:
                fields.pop()
            _, _, _, sequence, state, fault, output, angles, *motion = fields
            sequence = int(sequence)
            if not self.last_status < sequence <= self.sequence:
                return
            physical_single = (
                output.startswith("PHYSICAL_SINGLE_")
                and len(output) == len("PHYSICAL_SINGLE_0")
                and output[-1] in "012345"
            )
            output_ok = output == "INHIBITED" or (
                self.allow_physical and (output in ("PHYSICAL_FULL", "PHYSICAL_CALIBRATE_5") or physical_single)
            )
            if not output_ok:
                self.verified = False
                self.session = self.pending = None
                self.output_mode = None
                self.state = "Output inhibition unconfirmed"
                return
            self.output_mode = output
            if motion:
                phase, *numbers = motion
                waypoint, total, duration, delay = map(int, numbers)
                if (phase not in ("IDLE", "MOVING", "SETTLING")
                        or not 0 <= waypoint <= total <= 30 or not 0 <= duration <= 10000
                        or not 0 <= delay <= 10000
                        or (state == "RUNNING") != (phase != "IDLE")):
                    raise ProtocolError("Invalid commissioning trajectory status.")
                self.timed_motion = {"phase": phase, "waypoint": waypoint, "total": total,
                                     "duration_ms": duration, "delay_ms": delay}
            else:
                self.timed_motion = None
            angles = list(map(int, angles.split(",")))
            encode_waypoints([angles], ((0, 180),) * 6 if self.allow_physical else LIMITS)
            self.verified = True
            self.firmware_id = "C4 Guarded" if self.guarded_motion else "C4 Legacy"
            self.log(
                "ERROR" if fault != "NONE" else "INFO",
                "RX",
                f"C4:STATUS:#{sequence}:{state}:{fault}:{output}:{','.join(map(str, angles))}",
                noisy=(fault == "NONE" and state in ("DISARMED", "READY")),
            )
            self.state, self.fault, self.angles = state, fault, angles
            self.observed, self.last_status = monotonic(), sequence
            if self.pending is not None and sequence >= self.pending:
                self.pending = None
        elif self.session and fields[:3] == ["C4", "REJECT", self.session] and len(fields) == 4:
            self.log("WARN", "RX", line)
            if int(fields[3]) == self.pending:
                self.pending = None
                raise ProtocolError("Controller rejected command (check joint limits, or ±15° single-joint step cap).")


class Simulator(CommissioningLink):
    def __init__(self, executable, allow_physical=False):
        super().__init__(allow_physical=allow_physical)
        self.port = "simulator"
        self.process = subprocess.Popen([str(Path(executable).resolve()), "--simulate"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)

    def alive(self):
        return self.process.poll() is None

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=1)
        self.process.stdout.close()

    def _write(self, frame):
        self.process.stdin.write(frame)
        self.process.stdin.flush()


class BoardLink(CommissioningLink):
    def __init__(self, port, allow_physical=False, baudrate=115200):
        import serial

        super().__init__(allow_physical=allow_physical)
        self.port = port
        self.baudrate = int(baudrate)
        self.serial = serial.Serial(baudrate=self.baudrate, timeout=0, write_timeout=0.2, exclusive=True)
        self.serial.port = port
        self.serial.dtr = self.serial.rts = False
        self.serial.open()
        self.partial = b""
        self.log("INFO", "SYS", f"Opened {port} @ {self.baudrate} baud (exclusive)")
        self.state = f"{port} open · connect to verify target"

    def alive(self):
        return self.serial.is_open

    def close(self):
        self.serial.close()

    def _write(self, frame):
        if self.serial.write(frame) != len(frame):
            raise OSError("Incomplete commissioning write.")

    def poll(self, keepalive=True):
        if not self.alive():
            return
        try:
            lines = (self.partial + self.serial.read(4096)).split(b"\n")
            self.partial = lines.pop()
            if len(self.partial) > 1024:
                raise OSError("Invalid commissioning line length.")
            for line in lines:
                if line.startswith((b"C4:", b"V3:STOPPED")):
                    self.lines.put(line)
            super().poll(keepalive)
        except OSError:
            self.session = None
            self.verified = False
            self.close()
            raise


class TeachingWindow:
    def __init__(self, root, simulator):
        self.root, self.simulator = root, simulator
        self.document = {"version": "2.0", "name": "commissioning-preview", "steps": []}
        self.status, self.message = tk.StringVar(), tk.StringVar()
        self.commanded = [tk.StringVar(value="—") for _ in JOINTS]
        self.targets = [tk.StringVar(value="90") for _ in JOINTS]
        root.title("Mentor Robot Teaching · virtual commissioning")
        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text="Virtual commissioning · physical outputs inhibited").grid(row=0, columnspan=3, sticky="w")
        ttk.Label(frame, textvariable=self.status).grid(row=1, columnspan=2, sticky="w")
        self.stop = tk.Button(frame, text="Software STOP", bg="#a52525", fg="white",
                              command=lambda: self._attempt(simulator.stop))
        self.stop.grid(row=1, column=2, padx=3, pady=3, sticky="ew")
        ttk.Label(frame, text="Independent physical E-STOP required for live operation").grid(row=2, columnspan=3, sticky="w")
        for col, text in enumerate(("Joint", "Commanded angle (°)", "Virtual target (°)")):
            ttk.Label(frame, text=text).grid(row=3, column=col, sticky="w", pady=(8, 0))
        for i, (joint, limits) in enumerate(zip(JOINTS, LIMITS)):
            ttk.Label(frame, text=joint).grid(row=i + 4, column=0, sticky="w")
            ttk.Label(frame, textvariable=self.commanded[i]).grid(row=i + 4, column=1, sticky="w")
            ttk.Spinbox(frame, from_=limits[0], to=limits[1], width=9,
                        textvariable=self.targets[i]).grid(row=i + 4, column=2, sticky="w")
        ttk.Label(frame, text="Physical positions unverified").grid(row=10, columnspan=3, sticky="w")
        self.connect = self._button(frame, "Connect", simulator.connect, 11, 0)
        self.arm = self._button(frame, "Arm simulation", lambda: simulator.action("ARM"), 11, 1)
        self.reset = self._button(frame, "Reset fault", lambda: simulator.action("RESET"), 11, 2)
        self.move = self._button(frame, "Apply virtual target", self._move, 12, 0)
        self.capture = self._button(frame, "Capture waypoint", self._capture, 12, 1)
        self.preview = self._button(frame, "Preview scenario", self._preview, 12, 2)
        self.waypoints = tk.Listbox(frame, height=5)
        self.waypoints.grid(row=13, columnspan=3, sticky="ew", pady=6)
        self.waypoints.bind("<<ListboxSelect>>", self._select_waypoint)
        self._button(frame, "Load script", self._load, 14, 0)
        self._button(frame, "Save script", self._save, 14, 1)
        self._button(frame, "Clear waypoints", self._clear, 14, 2)
        self._button(frame, "Replace selected waypoint", self._replace_waypoint, 15, 0)
        ttk.Label(frame, textvariable=self.message, wraplength=420).grid(row=16, columnspan=3, sticky="w")
        root.protocol("WM_DELETE_WINDOW", self._close)
        self._refresh()

    def _button(self, parent, label, action, row, col):
        button = ttk.Button(parent, text=label, command=lambda: self._attempt(action))
        button.grid(row=row, column=col, padx=3, pady=3, sticky="ew")
        return button

    def _attempt(self, action):
        try:
            action()
            self.message.set("")
        except (OSError, ValueError) as exc:
            self.message.set(str(exc))

    def _move(self):
        angles = [int(item.get()) for item in self.targets]
        self.simulator.action("RUNHOLD", encode_waypoints([angles], LIMITS))

    def _capture(self):
        sim = self.simulator
        if not sim.fresh or sim.pending is not None or sim.state != "READY":
            raise ProtocolError("Wait for a fresh, stationary simulated pose.")
        steps = self.document["steps"] + [list(sim.angles)]
        encode_waypoints(steps, LIMITS)
        self.document["steps"] = steps
        self._render_steps()

    def _preview(self):
        self.simulator.action("RUNHOLD", encode_waypoints(scenario_steps(self.document), LIMITS))

    def _select_waypoint(self, _event=None):
        selected = self.waypoints.curselection()
        if selected:
            for field, angle in zip(self.targets, self.document["steps"][selected[0]]):
                field.set(angle)

    def _replace_waypoint(self):
        selected = self.waypoints.curselection()
        if not selected:
            raise ProtocolError("Select a waypoint first.")
        steps = self.document["steps"].copy()
        steps[selected[0]] = [int(field.get()) for field in self.targets]
        encode_waypoints(steps, LIMITS)
        self.document["steps"] = steps
        self._render_steps()
        self.waypoints.selection_set(selected[0])

    def _load(self):
        file = filedialog.askopenfilename(filetypes=[("Mentor scenarios", "*.json")])
        if file:
            document = json.loads(Path(file).read_text(encoding="utf-8-sig"))
            scenario_steps(document)
            self.document = document
            self._render_steps()

    def _save(self):
        scenario_steps(self.document)
        file = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Mentor scenarios", "*.json")])
        if file:
            Path(file).write_text(json.dumps(self.document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _clear(self):
        self.document = {"version": "2.0", "name": "commissioning-preview", "steps": []}
        self._render_steps()

    def _render_steps(self):
        self.waypoints.delete(0, tk.END)
        for step in self.document["steps"]:
            self.waypoints.insert(tk.END, "   ".join(f"{angle:3d}°" for angle in step))

    def _refresh(self):
        sim = self.simulator
        try:
            sim.poll()
        except (OSError, ValueError) as exc:
            self.message.set(str(exc))
        alive = sim.alive()
        usable = alive and sim.fresh and sim.pending is None
        self.status.set((sim.state if not sim.session or sim.fresh else "Commissioning status stale")
                        if alive else "Commissioning link disconnected")
        if sim.fresh and sim.state == "FAULT":
            self.status.set(f"Fault {sim.fault}")
        self.stop.config(state="normal" if alive and sim.verified else "disabled")
        for field, angle in zip(self.commanded, sim.angles if sim.fresh else ("—",) * len(JOINTS)):
            field.set(angle)
        for button, enabled in ((self.connect, alive and not sim.fresh and sim.stop_wait is None),
                                (self.arm, usable and sim.state == "DISARMED"),
                                (self.reset, usable and sim.state == "FAULT"),
                                (self.move, usable and sim.state == "READY"),
                                (self.capture, usable and sim.state == "READY"),
                                (self.preview, usable and sim.state == "READY" and self.document["steps"])):
            button.config(state="normal" if enabled else "disabled")
        self.root.after(50, self._refresh)

    def _close(self):
        self.simulator.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", nargs="?", type=Path, help="path to the native commissioning runner")
    parser.add_argument("--port", help="isolated Phase 4A firmware serial port")
    args = parser.parse_args()
    if bool(args.simulator) == bool(args.port):
        parser.error("provide either the native runner or --port")
    root = tk.Tk()
    TeachingWindow(root, BoardLink(args.port) if args.port else Simulator(args.simulator))
    root.mainloop()


if __name__ == "__main__":
    main()
