"""Board giả cho HMI 2.0: nói đúng giao thức dự kiến, không cần phần cứng.

Mở trang thử:  .venv\\Scripts\\python.exe tests\\hmi2_fake_board.py
"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))

SPEED = [80, 45, 45, 70, 100, 55]  # độ/giây, lấy từ firmware của mentor
SCENARIOS = {
    "GIA-TOT": "Board giả, chạy bình thường",
    "GIA-LOI-CAT": "Board giả, cắt xung bị lỗi",
    "GIA-RUT-CAP": "Board giả, rút cáp khi đang chạy",
    "GIA-FW-CU": "Board giả, firmware cũ",
    "GIA-BAN": "Cổng giả đang bận",
}


class Reject(Exception):
    pass


def number(text, low, high, code="BADNUM"):
    if not (text.isascii() and text.isdigit() and len(text) <= 4):
        raise Reject("BADNUM")
    if not low <= int(text) <= high:
        raise Reject(code)
    return int(text)


class FakeBoard:
    """Giống pyserial ở read/write/flush/close. Cài đặt được giữ qua lần khởi động lại, như NVS."""

    def __init__(self, scenario="GIA-TOT", clock=time.monotonic):
        self.scenario, self.clock = scenario, clock
        self.lock = threading.RLock()
        self.received = []
        self.cal = {"map": [0, 1, 2, 3, 4, 5], "min": [0, 0, 0, 0, 0, 70], "max": [180] * 5 + [105],
                    "home": [95, 90, 180, 54, 82, 90], "pmin": [1000] * 6, "pmax": [2000] * 6, "inv": [0] * 6}
        self.unplugged = False
        self.reboot()

    def reboot(self):
        self.on = False
        self.live = [False] * 6
        self.angles = [float(a) for a in self.cal["home"]]
        self.belt = {"run": 0, "dir": "FWD", "spd": 40}
        self.path, self.move, self.total = [], None, 0
        self.last_rx = self.clock()
        self.out, self.inbox = b"", b""

    # ----- giao diện pyserial -----
    def open(self):
        if self.scenario == "GIA-BAN":
            raise OSError("Access is denied")
        self.unplugged = False
        self.out = self.inbox = b""
        return self

    def close(self):
        pass

    def flush(self):
        pass

    def write(self, data):
        with self.lock:
            if self.unplugged:
                raise OSError("device disconnected")
            self._tick()
            self.inbox += data
            *lines, self.inbox = self.inbox.split(b"\n")
            for line in lines:
                self._line(line.decode("utf-8"))

    def read(self, _size):
        with self.lock:
            self._tick()
            if self.unplugged:
                raise OSError("device disconnected")
            data, self.out = self.out, b""
        if not data:
            time.sleep(0.01)
        return data

    # ----- chuyển động -----
    def _start(self, targets):
        self.path, self.total = [list(map(float, t)) for t in targets], len(targets)
        self._next(self.clock())

    def _next(self, now):
        if not self.path:
            self.move = None
            return
        target = self.path.pop(0)
        need = max(abs(t - a) / s for t, a, s in zip(target, self.angles, SPEED))
        self.move = (list(self.angles), target, now, max(0.32, need))

    def _tick(self):
        now = self.clock()
        while self.move:
            start, target, began, length = self.move
            # Máy tính im lặng 2 giây khi đang chạy: dừng tại chỗ và giữ.
            silent = now - self.last_rx > 2
            t = min(1.0, ((self.last_rx + 2 if silent else now) - began) / length)
            eased = t * t * t * (t * (t * 6 - 15) + 10)
            self.angles = [a + (b - a) * eased for a, b in zip(start, target)]
            if self.scenario == "GIA-RUT-CAP" and now - began > 0.3:
                self.unplugged = True
            if t < 1:
                if silent:
                    self._halt()
                    self.out += b"EVT:SILENT\n"
                return
            self._next(began + length)

    def _halt(self):
        self.path, self.move = [], None

    def _cut(self):
        self._halt()
        self.on, self.live = False, [False] * 6

    # ----- lệnh -----
    def _line(self, line):
        self.last_rx = self.clock()
        self.received.append(line)
        if self.scenario == "GIA-FW-CU":
            self.out += b"ERROR:Unknown command\n"
            return
        prefix, _, command = line.partition(" ") if line.startswith("@") else ("", "", line)
        try:
            reply = self._command(command) or "OK"
        except Reject as exc:
            reply = f"ERR:{exc}"
        self.out += f"{prefix} {reply}\n".lstrip().encode("utf-8")

    def _motion_ready(self, joint=None, first=False):
        if not self.on:
            raise Reject("OFF")
        if self.move:
            raise Reject("BUSY")
        if joint is None:
            if not all(self.live):
                raise Reject("NOT_ALL")
        elif not self.live[joint] and not first:
            raise Reject("NOT_ON")

    def _angle(self, joint, text):
        return number(text, self.cal["min"][joint], self.cal["max"][joint], "LIMIT")

    def _command(self, command):
        name, *args = command.split(":")
        if command == "HELLO":
            return "HELLO:HMI2:2.0-gia"
        if command == "STATUS":
            moving = [bool(self.move) and abs(self.move[1][i] - self.move[0][i]) >= 0.5 for i in range(6)]
            joints = [0 if not live else 2 if m else 1 for live, m in zip(self.live, moving)]
            step = self.total - len(self.path) if self.move else 0
            return "STATUS:" + json.dumps({
                "on": int(self.on), "busy": int(bool(self.move)), "j": joints, "a": [round(a) for a in self.angles],
                "run": [step, self.total if self.move else 0], "belt": self.belt})
        if command == "GETCAL":
            return "CAL:" + json.dumps(self.cal)
        if command == "OFF":
            self._halt()
            self.belt["run"] = 0
            if self.scenario == "GIA-LOI-CAT":
                raise Reject("PCA")
            self._cut()
            return
        if command == "STOP":
            self._halt()
            return
        if command == "ENABLE":
            self.on = True
            return
        if command == "HOME":
            self._motion_ready()
            self._start([self.cal["home"]])
            return
        if name in ("SERVO", "TEST"):
            first = args[-1:] == ["ON"]
            args = args[:-1] if first else args
            if len(args) != (2 if name == "SERVO" else 1):
                raise Reject("BADCMD")
            joint = number(args[0], 0, 5)
            goal = self._angle(joint, args[1]) if name == "SERVO" else round(self.angles[joint])
            self._motion_ready(joint, first)
            fresh = not self.live[joint]
            self.live[joint] = True
            if name == "TEST":
                away = goal + 5 if goal + 5 <= self.cal["max"][joint] else max(goal - 5, self.cal["min"][joint])
                goals = [away, goal]
            else:
                goals = [goal]
                if fresh:  # chưa biết vị trí thật nên xung đầu tiên đặt thẳng góc này
                    self.angles[joint] = float(goal)
                    return
            self._start([[g if i == joint else a for i, a in enumerate(self.angles)] for g in goals])
            return
        if name == "RUN" and len(args) == 1:
            steps = [s.split(",") for s in args[0].split("|")]
            if len(steps) > 30 or any(len(s) != 6 for s in steps):
                raise Reject("BADNUM")
            targets = [[self._angle(i, a) for i, a in enumerate(s)] for s in steps]
            self._motion_ready()
            self._start(targets)
            return
        if name == "SETMAP" and len(args) == 1:
            channels = [number(c, 0, 15) for c in args[0].split(",")]
            if len(channels) != 6:
                raise Reject("BADNUM")
            if len(set(channels)) != 6:
                raise Reject("DUP")
            self._cut()
            self.cal["map"] = channels
            return
        if name == "SETCAL" and len(args) == 7:
            joint = number(args[0], 0, 5)
            low, high = number(args[1], 0, 180), number(args[2], 0, 180)
            home = number(args[3], low, high)
            pmin, pmax = number(args[4], 500, 2500), number(args[5], 500, 2500)
            inv = number(args[6], 0, 1)
            if low >= high or pmin >= pmax:
                raise Reject("BADNUM")
            self._cut()
            for key, value in zip(("min", "max", "home", "pmin", "pmax", "inv"), (low, high, home, pmin, pmax, inv)):
                self.cal[key][joint] = value
            self.angles[joint] = float(home)
            return
        if name == "BELT":
            if args == ["START"]:
                self.belt["run"] = 1
            elif args == ["STOP"]:
                self.belt["run"] = 0
            elif args in (["DIR", "FWD"], ["DIR", "REV"]):
                if self.belt["run"]:
                    raise Reject("BELT_RUN")
                self.belt["dir"] = args[1]
            elif len(args) == 2 and args[0] == "SPEED":
                self.belt["spd"] = number(args[1], 0, 100)
            else:
                raise Reject("BADCMD")
            return
        raise Reject("BADCMD")


class FakeBench:
    """Tập các cổng giả cùng lệnh nạp firmware giả, truyền vào Hmi thay cho phần cứng."""

    def __init__(self):
        self.boards = {name: FakeBoard(name) for name in SCENARIOS}

    def opener(self, port):
        return self.boards[port].open()

    def ports(self):
        return [{"device": k, "description": v} for k, v in SCENARIOS.items()]

    def flash_cmd(self, port):
        """Nạp giả: cổng GIA-BAN thất bại, các cổng khác thành công và board khởi động lại."""
        if port != "GIA-BAN":
            self.boards[port].reboot()
        return [sys.executable, "-u", __file__, "--fake-upload", port]


def fake_upload(port):
    print("Nạp giả, không ghi vào phần cứng")
    for percent in range(0, 101, 10):
        if port == "GIA-BAN" and percent == 30:
            print("A fatal error occurred: could not open port")
            return 1
        print(f"Writing at 0x0001{percent:04x}... ({percent} %)")
        time.sleep(0.15)
    print("Hard resetting via RTS pin...")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["--fake-upload"]:
        sys.exit(fake_upload(sys.argv[2]))
    from server import Hmi, serve
    bench = FakeBench()
    with tempfile.TemporaryDirectory() as folder:
        serve(Hmi(Path(folder) / "poses.json", bench.opener, bench.ports, bench.flash_cmd))
