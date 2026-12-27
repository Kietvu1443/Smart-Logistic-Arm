"""Board giả cho HMI 2.0: nói đúng giao thức dự kiến, không cần phần cứng.

Mở trang thử:  .venv\\Scripts\\python.exe tests\\hmi2_fake_board.py [GIA-MOI]
"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hmi2"))

SPEED = [80, 45, 45, 70, 100, 55]  # độ/giây, lấy từ firmware của mentor
MAX_ANGLE = 270
SPEED_2 = [60, 45, 45, 55]
SCENARIOS = {
    "GIA-TOT": "Board giả, đã cài đặt xong",
    "GIA-MOI": "Board giả, chưa cài đặt khớp nào",
    "GIA-HAI-TAY": "Board giả, hai tay đã cài đặt xong",
    "GIA-HAI-MOI": "Board giả, tay 2 chưa cài đặt",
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

    def __init__(self, scenario="GIA-TOT", clock=time.monotonic, first=None):
        self.scenario, self.clock = scenario, clock
        self.first, self.n, self.max_speed = first, 4 if first else 6, SPEED_2 if first else SPEED
        self.broken = False  # bus I2C của tay này đứt: không cắt được, không bật được
        self.lock = threading.RLock()
        self.received = []
        self.cal = {"map": [0, 1, 2, 3, 4, 5], "min": [0, 0, 0, 0, 0, 70], "max": [180] * 5 + [105],
                    "home": [95, 90, 180, 54, 82, 90], "pmin": [1000] * self.n, "pmax": [2000] * self.n, "inv": [0] * self.n,
                    "done": [0 if scenario == "GIA-MOI" else 1] * self.n}
        if first:
            self.cal = {"map": [0, 1, 2, 3], "min": [0, 0, 0, 70], "max": [180] * 3 + [105], "home": [90] * 4,
                        "pmin": [1000] * 4, "pmax": [2000] * 4, "inv": [0] * 4, "done": [int(scenario != "GIA-HAI-MOI")] * 4}
        self.unplugged = False
        self.box = None         # kiện giả, xem put_box()
        self.stuck = [None, None]  # ép một cảm biến IR luôn báo có vật (True) hoặc luôn trống (False)
        self.silent_s = 2.0     # test chạy đồng hồ nhanh thì phải tăng theo
        self.clash = False      # đã có lúc nào băng tải và tay máy cùng chạy chưa
        self.dropped = []       # kiện đã thả: (kiện, góc các khớp lúc thả)
        self.other = first or FakeBoard(scenario, clock, self)
        if first:
            self.broken = not scenario.startswith("GIA-HAI")  # không cắm mạch của tay 2
        self.scale_health, self.factor, self.calibrated = "ok", 99.713, 0
        self.reboot()

    def reboot(self):
        self.rest = self.safe = self.lost = 0
        self.seen = not self.broken
        if not self.first:
            self.other.reboot()
        self.booted, self.zero_at, self.had_zero = self.clock(), None, 0
        self.on = False
        self.live = [False] * self.n
        self.angles = [float(a) for a in self.cal["home"]]
        self.belt = {"run": 0, "dir": "FWD", "spd": 40, "rpm": 0, "duty": 0, "goal": 0, "why": ""}
        self.belt_until = self.belt_tail = 0.0
        self.belt_stopped, self.met, self.left_at, self.ticked = None, False, None, self.clock()
        self.ir_high, self.ir_ms = [0, 0], 80
        self.speed, self.pause, self.gap, self.resume_at = 100, 0.5, 0, None
        self.path, self.move, self.total = [], None, 0
        self.smooth = [1] * self.n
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

    # ----- kiện giả -----
    IR = (30.0, 60.0)  # cm tính từ đầu băng

    def put_box(self, grams=100.0, slip=False):
        """Đặt một kiện lên cân. slip: kẹp sẽ gắp trượt."""
        with self.lock:
            self.box = {"at": "scale", "g": grams, "front": 0.0, "slip": slip, "since": self.clock()}

    def move_to_belt(self):
        with self.lock:
            self.box.update(at="belt", front=15.0)

    def take_box(self):
        with self.lock:
            self.box = None

    @property
    def ir(self):
        """Kiện dài 10 cm; cảm biến thấy phần nào của kiện cũng là có vật."""
        on = self.box and self.box["at"] == "belt"
        return [int(on and self.box["front"] - 10 <= place <= self.box["front"]) if forced is None else int(forced)
                for place, forced in zip(self.IR, self.stuck)] if on else [int(bool(forced)) for forced in self.stuck]

    SIDES = {"vuong": (200, 200), "doc": (300, 180), "ngang": (180, 300)}  # pixel trong hình 1280x720

    def view(self, shape="vuong"):
        """Camera YOLO giả phía trên IR 2 thấy khung kiện nào; kiện đang cầm mà tay chưa xoay đi thì vẫn thấy."""
        with self.lock:
            box = self.box
            if box and box["at"] == "belt" and 45 < box["front"] < 75:
                return [[640 + (box["front"] - 60) * 20, 360, *self.SIDES[shape]]]
            if box and box["at"] == "held" and abs(self.angles[0] - box["base"]) < 15:
                return [[640, 360, *self.SIDES[shape]]]
            return []

    def _carry(self):
        """Kẹp đóng khi kiện ở chỗ gắp thì cầm kiện lên; kẹp mở thì thả."""
        closing = (self.angles[5] - self.cal["min"][5]) / (self.cal["max"][5] - self.cal["min"][5])
        closing = 1 - closing if self.cal["done"][5] == 2 else closing
        box = self.box
        if not box or not self.live[5]:
            return
        if box["at"] == "belt" and closing > 0.5 and self.ir[1] and self.angles[1] > 100 and not box["slip"]:
            box.update(at="held", base=self.angles[0])
        elif box["at"] == "held" and closing < 0.2:
            self.dropped.append((box, [round(a) for a in self.angles]))
            self.box = None

    # ----- chuyển động -----
    def _start(self, targets, gap=0):
        self.gap, self.resume_at = gap, None
        self.path, self.total = [list(map(float, t)) for t in targets], len(targets)
        self._next(self.clock())

    def _next(self, now):
        if not self.path:
            self.move = None
            return
        target = self.path.pop(0)
        need = max(abs(t - a) / (s * self.speed / 100 if m else 300)
                   for t, a, s, m in zip(target, self.angles, self.max_speed, self.smooth))
        self.move = (list(self.angles), target, now, max(0.32, need))

    def _tick(self):
        if not self.first:
            self.other.last_rx = self.last_rx
            self.other._tick()
            self.out, self.other.out = self.out + self.other.out, b""
        now = self.clock()
        passed, self.ticked = now - self.ticked, now
        if self.belt["run"]:
            self.clash |= bool(self.move or self.other and self.other.move)
            self.belt["rpm"], self.belt["duty"] = round(self.belt["spd"] * 0.6), round(self.belt["spd"] * 1.5)
            if self.box and self.box["at"] == "belt":
                self.box["front"] += passed * self.belt["spd"] / 4 * (1 if self.belt["dir"] == "FWD" else -1)
            if now - self.last_rx > self.silent_s:
                self._stop_belt("SILENT")
                self.out += b"EVT:SILENT\n"
            elif self.belt["goal"]:
                self._watch_belt(now)
        if not self.first:
            self._carry()
        while self.move:
            start, target, began, length = self.move
            # Máy tính im lặng 2 giây khi đang chạy: dừng tại chỗ và giữ.
            silent = now - self.last_rx > self.silent_s
            t = min(1.0, ((self.last_rx + self.silent_s if silent else now) - began) / length)
            eased = t * t * t * (t * (t * 6 - 15) + 10)
            self.angles = [a + (b - a) * (eased if m else 1) for a, b, m in zip(start, target, self.smooth)]
            if self.scenario == "GIA-RUT-CAP" and now - began > 0.3:
                self.unplugged = True
            if t < 1:
                if silent:
                    self._halt()
                    self.out += b"EVT:SILENT\n"
                return
            if self.path and self.gap:
                if now < began + length + self.gap:
                    return
                length += self.gap
            self._next(began + length)

    def _halt(self):
        self.path, self.move = [], None

    def _watch_belt(self, now):
        goal, ir = self.belt["goal"], self.ir
        if goal == 3:
            if ir[0]:
                self.met, self.left_at = True, None
            elif self.met and self.left_at is None:
                self.left_at = now
            if self.left_at is not None and now - self.left_at >= self.belt_tail:
                return self._stop_belt("BACK")
        elif ir[1]:
            return self._stop_belt("IR2")
        elif goal == 1 and ir[0]:
            return self._stop_belt("IR1")
        if now >= self.belt_until:
            self._stop_belt("TIME")

    def _stop_belt(self, why="STOP"):
        if self.belt["run"]:
            self.belt["why"], self.belt_stopped = why, self.clock()
            if self.belt["goal"] == 3:
                self.belt["dir"] = "FWD"
        self.belt.update(run=0, rpm=0, duty=0, goal=0)

    def _start_belt(self, goal=0):
        if self.move or self.other and self.other.move:
            raise Reject("BUSY")
        if not self.belt["run"]:
            self.belt.update(run=1, goal=goal, why="")

    def _cut(self):
        self._halt()
        self.lost = int(self.broken or self.scenario == "GIA-LOI-CAT")
        if self.lost:
            return False
        self.seen = True
        self.on, self.live = False, [False] * self.n
        return True

    def _clear(self):
        """Tay này không cản tay kia: đã xác nhận an toàn, hoặc đứng yên ở tư thế nghỉ."""
        return not self.seen or self.safe or (self.on and not self.move and not self.lost and self.rest and all(self.live)
                             and [round(a) for a in self.angles] == self.cal["home"])

    def _check_other(self):
        if self.other.move:
            raise Reject("BUSY")
        if not self.other._clear():
            raise Reject("OTHER")

    def _scale(self):
        """Cân giả: đặt về 0 xong thì cứ 10 giây trống lại 14 giây có kiện 500 g."""
        now = self.clock()
        health = "starting" if now - self.booted < 1 else self.scale_health
        since = -1 if self.zero_at is None else now - self.zero_at - 1
        zeroing = self.zero_at is not None and since < 0
        zero = int(self.had_zero or since >= 0)
        phase = since % 24
        counts, still = (500 * 99.713, phase - 10) if phase >= 10 else (0, phase)
        if self.box or self.dropped:  # đang tập luồng tự động: cân đúng kiện giả
            on = self.box and self.box["at"] == "scale"
            counts, still = (self.box["g"] * 99.713, now - self.box["since"] + 3) if on else (0, 9)
        good = health == "ok" and zero and not zeroing
        return {"health": health, "zero": zero, "zeroing": int(zeroing), "stable": int(good and still >= 5),
                "cal": self.calibrated, "factor": round(self.factor, 4),
                "g": round(counts / self.factor, 1) if good else None}, counts

    # ----- lệnh -----
    def _line(self, line):
        self.last_rx = self.clock()
        self.received.append(line)
        if self.scenario == "GIA-FW-CU":
            self.out += b"ERROR:Unknown command\n"
            return
        prefix, _, command = line.partition(" ") if line.startswith("@") else ("", "", line)
        try:
            if command.startswith("A2:"):
                prefix += " A2:"
                reply = self.other._command(command[3:]) or "OK"
            elif command == "OFF":
                self._stop_belt()
                results = [arm._cut() or arm.safe or not arm.seen for arm in (self, self.other)]
                if not all(results):
                    raise Reject("PCA2" if results[0] else "PCA")
                reply = "OK"
            else:
                reply = self._command(command.removeprefix("A1:")) or "OK"
        except Reject as exc:
            reply = f"ERR:{exc}"
        if prefix.endswith("A2:"):
            prefix, reply = prefix[:-4], "A2:" + reply
        self.out += f"{prefix} {reply}\n".lstrip().encode("utf-8")

    def _motion_ready(self, joint=None, first=False):
        if not self.on:
            raise Reject("OFF")
        station = self.first or self
        if station.belt["run"] or station.belt_stopped is not None and self.clock() - station.belt_stopped < 0.8:
            raise Reject("BELT_ON")
        if self.move:
            raise Reject("BUSY")
        self._check_other()
        if joint is None:
            if not all(self.live):
                raise Reject("NOT_ALL")
        elif not self.live[joint] and not first:
            raise Reject("NOT_ON")

    def _angle(self, joint, text):
        return number(text, self.cal["min"][joint], self.cal["max"][joint], "LIMIT")

    def _command(self, command):
        name, *args = command.split(":")
        if self.first and name in ("HELLO", "SCALE", "BELT", "IR"):
            raise Reject("BADCMD")
        if command == "HELLO":
            return "HELLO:HMI2:2.7.2-gia"
        if command == "STATUS":
            moving = [bool(self.move) and abs(self.move[1][i] - self.move[0][i]) >= 0.5 for i in range(self.n)]
            joints = [0 if not live else 2 if m else 1 for live, m in zip(self.live, moving)]
            step = self.total - len(self.path) if self.move else 0
            station = {} if self.first else {"two": int(self.other.seen), "belt": self.belt, "ir": self.ir, "irraw": self.ir,
                                                "irhigh": self.ir_high, "irms": self.ir_ms}
            return "STATUS:" + json.dumps({
                "rest": self.rest, "safe": self.safe, "on": int(self.on), "busy": int(bool(self.move)), "j": joints, "a": [round(a) for a in self.angles],
                "run": [step, self.total if self.move else 0], **station})
        if command in ("REST:0", "REST:1"):
            self.rest = int(command[5])
            return
        if command == "SAFE":
            if self.on and not self.lost:
                raise Reject("ON")
            self.on, self.live, self.safe = False, [False] * self.n, 1
            return
        if command == "GETCAL":
            return "CAL:" + json.dumps(self.cal)
        if command == "CHANNELS":
            on = {self.cal["map"][j] for j in range(self.n) if self.live[j]}
            return "CHANNELS:" + "".join(str(int(c in on)) for c in range(16))
        if name == "SCALE":
            scale, counts = self._scale()
            if not args:
                return "SCALE:" + json.dumps(scale)
            if args == ["ZERO"]:
                if scale["health"] != "ok":
                    raise Reject("SCALE_FAULT")
                self.had_zero, self.zero_at = scale["zero"], self.clock()
                return
            if len(args) != 2 or args[0] != "CAL":
                raise Reject("BADCMD")
            grams = number(args[1], 1, 9999)
            for wrong, code in ((self.move or self.other and self.other.move, "BUSY"), (scale["health"] != "ok", "SCALE_FAULT"), (scale["g"] is None, "SCALE_ZERO"),
                                (not scale["stable"], "SCALE_MOVE"), (counts < 2000, "SCALE_LIGHT"),
                                (not 50 <= counts / grams <= 200, "SCALE_WEIGHT")):
                if wrong:
                    raise Reject(code)
            self.factor, self.calibrated = counts / grams, 1
            return
        if command == "OFF":
            self._stop_belt()
            self.other._halt()
            if not self._cut() and not self.safe and self.seen:
                raise Reject("PCA2" if self.first else "PCA")
            return
        if command == "STOP":
            (self.first or self)._stop_belt()
            self._halt()
            self.other._halt()
            return
        if command == "ENABLE":
            if self.on:
                return
            self._check_other()
            if self.broken:
                raise Reject("PCA")
            self.on, self.safe, self.lost, self.seen = True, 0, 0, True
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
            joint = number(args[0], 0, self.n - 1)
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
            if len(steps) > 30 or any(len(s) != self.n for s in steps):
                raise Reject("BADNUM")
            targets = [[self._angle(i, a) for i, a in enumerate(s)] for s in steps]
            self._motion_ready()
            self._start(targets, self.pause)
            return
        if name == "SMOOTH" and len(args) == 1:
            smooth = [number(v, 0, 1) for v in args[0].split(",")]
            if len(smooth) != self.n:
                raise Reject("BADNUM")
            if self.move:
                raise Reject("BUSY")
            self.smooth = smooth
            return
        if name == "SETMAP" and len(args) == 1:
            channels = [number(c, 0, 15) for c in args[0].split(",")]
            if len(channels) != self.n:
                raise Reject("BADNUM")
            if len(set(channels)) != self.n:
                raise Reject("DUP")
            if self.other and self.other.move:
                raise Reject("BUSY")
            self._cut()
            for i in range(self.n):
                if channels[i] != self.cal["map"][i]:
                    self.cal["done"][i] = 0
            self.cal["map"] = channels
            return
        if name == "SETCAL" and len(args) == 8:
            joint = number(args[0], 0, self.n - 1)
            low, high = number(args[1], 0, MAX_ANGLE), number(args[2], 0, MAX_ANGLE)
            home = number(args[3], low, high)
            pmin, pmax = number(args[4], 500, 2500), number(args[5], 500, 2500)
            inv, done = number(args[6], 0, 1), number(args[7], 0, 2)
            ends = [180 - a if inv else a for a in (low, high)]
            if low >= high or pmin >= pmax or any(not 500 * 180 <= pmin * 180 + a * (pmax - pmin) <= 2500 * 180 for a in ends):
                raise Reject("BADNUM")
            if self.other and self.other.move:
                raise Reject("BUSY")
            if [self.cal[k][joint] for k in ("pmin", "pmax", "inv")] != [pmin, pmax, inv]:
                self._cut()
            elif self.move:
                raise Reject("BUSY")
            elif self.live[joint] and not low <= self.angles[joint] <= high:
                raise Reject("LIMIT")
            if home != self.cal["home"][joint]:
                self.rest = 0
            for key, value in zip(("min", "max", "home", "pmin", "pmax", "inv", "done"), (low, high, home, pmin, pmax, inv, done)):
                self.cal[key][joint] = value
            if not self.live[joint]:
                self.angles[joint] = float(home)
            return
        if name == "BELT":
            if args == ["START"]:
                self._start_belt()
            elif args[0] in ("TO", "BACK"):
                if len(args) != 3:
                    raise Reject("BADNUM")
                which = number(args[1], 1, 2) if args[0] == "TO" else 3
                limit = number(args[2 if which < 3 else 1], 1, 60)
                tail = number(args[2], 0, 100) / 10 if which == 3 else 0
                if self.belt["run"]:
                    raise Reject("BELT_RUN")
                if self.move or self.other and self.other.move:
                    raise Reject("BUSY")
                ir = self.ir
                if which < 3 and (ir[1] or which == 1 and ir[0]):
                    raise Reject("OBJ")
                self._start_belt(which)
                self.belt["dir"] = "REV" if which == 3 else "FWD"
                self.belt_until, self.belt_tail = self.clock() + limit, tail
                self.met, self.left_at = bool(ir[0]), None
            elif args == ["STOP"]:
                self._stop_belt()
            elif args in (["DIR", "FWD"], ["DIR", "REV"]):
                if self.belt["run"]:
                    raise Reject("BELT_RUN")
                self.belt["dir"] = args[1]
            elif len(args) == 2 and args[0] == "SPEED":
                self.belt["spd"] = number(args[1], 0, 100)
            else:
                raise Reject("BADCMD")
            return
        if name == "IR":
            if len(args) != 2:
                raise Reject("BADNUM")
            if args[0] == "MS":
                self.ir_ms = number(args[1], 10, 500)
                return
            which, level = number(args[0], 1, 2), number(args[1], 0, 1)
            if self.belt["run"]:
                raise Reject("BELT_RUN")
            self.ir_high = [level if n == which - 1 else old for n, old in enumerate(self.ir_high)]
            return
        if name in ("SPEED", "PAUSE") and len(args) == 1:
            if name == "SPEED":
                self.speed = number(args[0], 25, 100, "BADNUM")
            else:
                self.pause = number(args[0], 0, 3000, "BADNUM") / 1000
            return
        raise Reject("BADCMD")


class FakeBench:
    """Tập các cổng giả cùng lệnh nạp firmware giả, truyền vào Hmi thay cho phần cứng."""

    def __init__(self, only="GIA-TOT"):
        self.only = only  # cổng đang cắm; None là không cắm gì
        self.boards = {name: FakeBoard(name) for name in SCENARIOS}

    def opener(self, port):
        return self.boards[port].open()

    def ports(self):
        return [{"device": self.only, "description": SCENARIOS[self.only], "arm": True}] if self.only else []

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
    bench = FakeBench(*sys.argv[1:2])
    with tempfile.TemporaryDirectory() as folder:
        serve(Hmi(folder, bench.opener, bench.ports, bench.flash_cmd))
