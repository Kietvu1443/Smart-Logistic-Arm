"""Mô phỏng firmware firmware/arm_control (logic an toàn + PCA9685 giả) để test GUI không cần phần cứng.

Bản dịch 1-1 của firmware/arm_control/src/arm_logic.cpp và test/host_sim.cpp: sửa một bên thì sửa cả bên kia.
tests/test_arm_firmware_logic.py chạy cùng kịch bản trên cả hai (bản C++ khi có trình biên dịch).
MockFirmware.feed(line) nhận đúng các dòng như host_sim (lệnh firmware hoặc '#t', '#i2c', '#pca', '#reset', '#dump')
và trả danh sách dòng firmware in ra.
"""
import math

NJ = 6
CHANNELS = (0, 1, 8, 3, 4, 5)
HB_TIMEOUT_MS = 1000
HEALTH_MS = 500
STATUS_MS = 1000
MAX_LINE = 64
MOVE_MS = 20
POS_MS = 200
SPD_MIN, SPD_MAX, SPD_DEFAULT = 5, 30, 5
US_0DEG, US_180DEG = 1000, 2000
PRESCALE_50HZ = 121

REG_MODE1, REG_MODE2, REG_LED0, REG_ALL_LED, REG_PRESCALE = 0x00, 0x01, 0x06, 0xFA, 0xFE
MODE1_RESTART, MODE1_AI, MODE1_SLEEP, MODE1_ALLCALL = 0x80, 0x20, 0x10, 0x01
MODE1_SAFE = MODE1_AI | MODE1_SLEEP | MODE1_ALLCALL
MODE1_RUN = MODE1_AI | MODE1_ALLCALL
MODE2_CFG = 0x04
LED_FULL = 0x10
OFF4 = (0, 0, 0, LED_FULL)


def us_from_deg(deg):
    return int(math.floor(US_0DEG + deg * (US_180DEG - US_0DEG) / 180.0 + 0.5))


def deg_from_us(us):
    return (us - US_0DEG) * 180.0 / (US_180DEG - US_0DEG)


def ticks_from_us(us):
    return (us * 50 + (PRESCALE_50HZ + 1)) // (2 * (PRESCALE_50HZ + 1))


def _parse_int(s, lo, hi):
    p = s[1:] if s[:1] in "+-" else s
    if not 1 <= len(p) <= 6 or not all("0" <= ch <= "9" for ch in p):
        return None
    v = int(s)
    return v if lo <= v <= hi else None


class FakePca:
    def __init__(self):
        self.fail_all = False
        self.fail_next = 0
        self.power_on()

    def power_on(self):
        self.r = [0] * 256
        self.r[REG_MODE1] = 0x11
        self.r[REG_MODE2] = 0x04
        for c in range(16):
            self.r[REG_LED0 + 4 * c + 3] = LED_FULL
        self.r[REG_PRESCALE] = 0x1E

    def _fail(self):
        if self.fail_all:
            return True
        if self.fail_next > 0:
            self.fail_next -= 1
            return True
        return False

    def _put(self, a, v):
        if a == REG_PRESCALE and not self.r[REG_MODE1] & MODE1_SLEEP:
            return
        if REG_ALL_LED <= a <= REG_ALL_LED + 3:
            for c in range(16):
                self.r[REG_LED0 + 4 * c + (a - REG_ALL_LED)] = v
            return
        self.r[a] = v

    def _get(self, a):
        return 0 if REG_ALL_LED <= a <= REG_ALL_LED + 3 else self.r[a]

    def write(self, reg, data):
        if self._fail():
            return False
        ai = self.r[REG_MODE1] & MODE1_AI
        for i, v in enumerate(data):
            self._put((reg + i) & 0xFF if ai else reg, v)
        return True

    def read(self, reg, n):
        """list byte hoặc None khi lỗi bus."""
        if self._fail():
            return None
        ai = self.r[REG_MODE1] & MODE1_AI
        return [self._get((reg + i) & 0xFF if ai else reg) for i in range(n)]

    def outputs(self):
        """{kênh: ticks} các kênh KHÔNG ở FULL_OFF (4096 = FULL_ON)."""
        res = {}
        for c in range(16):
            L = self.r[REG_LED0 + 4 * c: REG_LED0 + 4 * c + 4]
            if not L[3] & LED_FULL:
                res[c] = 4096 if L[1] & LED_FULL else L[2] | ((L[3] & 0x0F) << 8)
        return res

    def dump(self):
        on = ",".join("%d:%d" % kv for kv in sorted(self.outputs().items())) or "-"
        return "SIM mode1=0x%02X mode2=0x%02X pre=0x%02X on=%s" % (
            self.r[REG_MODE1], self.r[REG_MODE2], self.r[REG_PRESCALE], on)


class Joint:
    def __init__(self):
        self.min_us, self.max_us, self.min_deg, self.max_deg = US_0DEG, US_180DEG, 0, 180
        self.lim_ok = False
        self.init = False
        self.us = 0
        self.deg = 0.0
        self.tus = 0
        self.tdeg = 0.0


class Logic:
    def __init__(self, bus, emit):
        self.bus, self._emit = bus, emit
        self.st, self.reason, self.fault_op, self.outs = "DISARMED", "BOOT", "NONE", "UNCONFIRMED"
        self.sel = self.active = -1
        self.j = [Joint() for _ in range(NJ)]
        self.hb_seen = False
        self.last_hb = self.last_health = self.last_status = self.now = 0
        self.last_move = self.last_pos = 0
        self.speed = SPD_DEFAULT

    def emit(self, s):
        self._emit(s)

    def status(self):
        age = (self.now - self.last_hb) & 0xFFFFFFFF if self.hb_seen else -1
        self.emit("ST state=%s reason=%s sel=%d active=%d out=%s hb_age=%d fault=%s spd=%d" % (
            self.st, self.reason, self.sel, self.active, self.outs, age,
            self.fault_op if self.st == "FAULT" else "NONE", self.speed))

    def joint_line(self, j):
        J = self.j[j]
        head = "J %d ch=%d lim=%d min_us=%d max_us=%d min_deg=%d max_deg=%d" % (
            j, CHANNELS[j], J.lim_ok, J.min_us, J.max_us, J.min_deg, J.max_deg)
        self.emit(head + (" init=1 us=%d deg=%.1f tgt=%.1f" % (J.us, J.deg, J.tdeg) if J.init else " init=0 us=- deg=-"))

    # ---- PCA9685 ----
    def leds_all_off(self):
        for c in range(16):
            b = self.bus.read(REG_LED0 + 4 * c, 4)
            if b is None or not b[3] & LED_FULL:
                return False
        return True

    def all_off(self):
        ok = self.bus.write(REG_MODE1, [MODE1_SAFE])
        ok = self.bus.write(REG_ALL_LED, OFF4) and ok
        if not ok:
            return "UNCONFIRMED"
        m1 = self.bus.read(REG_MODE1, 1)
        if m1 is None or m1[0] & ~MODE1_RESTART != MODE1_SAFE:
            return "UNCONFIRMED"
        return "OFF" if self.leds_all_off() else "UNCONFIRMED"

    def configure(self):
        b = self.bus
        ok = (b.write(REG_MODE1, [MODE1_SAFE]) and b.write(REG_ALL_LED, OFF4)
              and b.write(REG_PRESCALE, [PRESCALE_50HZ]) and b.write(REG_MODE2, [MODE2_CFG]))
        m1 = m2 = pre = 0
        if ok:
            r1 = b.read(REG_MODE1, 1)
            r2 = b.read(REG_MODE2, 1) if r1 is not None else None
            r3 = b.read(REG_PRESCALE, 1) if r2 is not None else None
            if r1 is not None:
                m1 = r1[0]
            if r2 is not None:
                m2 = r2[0]
            if r3 is not None:
                pre = r3[0]
            ok = r3 is not None
        ok = ok and m1 & ~MODE1_RESTART == MODE1_SAFE and m2 == MODE2_CFG and pre == PRESCALE_50HZ \
            and self.leds_all_off()
        self.emit("PCA cfg=%s mode1=0x%02X mode2=0x%02X prescale=0x%02X" % ("OK" if ok else "FAIL", m1, m2, pre))
        return ok

    def set_pulse(self, ch, us):
        t = ticks_from_us(us)
        d = [0, 0, t & 0xFF, (t >> 8) & 0x0F]
        if not self.bus.write(REG_LED0 + 4 * ch, d):
            return False
        r = self.bus.read(REG_LED0 + 4 * ch, 4)
        return r == d

    def release_channel(self, ch):
        if not self.bus.write(REG_LED0 + 4 * ch, OFF4):
            return False
        r = self.bus.read(REG_LED0 + 4 * ch, 4)
        return r is not None and bool(r[3] & LED_FULL)

    # ---- trạng thái ----
    def invalidate(self):
        self.active = -1
        for J in self.j:
            J.init = False

    def fault(self, op):
        self.invalidate()
        self.st, self.reason, self.fault_op = "FAULT", "I2C", op
        self.outs = self.all_off()
        self.emit("EVT FAULT op=%s out=%s" % (op, self.outs))
        self.status()

    def go_safe(self, ns, why):
        self.invalidate()
        o = self.all_off()
        if o != "OFF":
            self.fault(why)
            return
        self.st, self.reason, self.outs = ns, why, "OFF"
        self.emit("EVT SAFE state=%s reason=%s out=OFF" % (ns, why))
        self.status()

    def health(self):
        want = MODE1_RUN if self.st == "ARMED" else MODE1_SAFE
        r1 = self.bus.read(REG_MODE1, 1)
        r2 = self.bus.read(REG_MODE2, 1) if r1 is not None else None
        r3 = self.bus.read(REG_PRESCALE, 1) if r2 is not None else None
        if r3 is None or r1[0] & ~MODE1_RESTART != want or r2[0] != MODE2_CFG or r3[0] != PRESCALE_50HZ:
            self.fault("HEALTH")

    def motion(self, now):
        if self.st != "ARMED" or self.active < 0:
            return
        J = self.j[self.active]
        if J.deg == J.tdeg or ((now - self.last_move) & 0xFFFFFFFF) < MOVE_MS:
            return
        stepd = self.speed * float((now - self.last_move) & 0xFFFFFFFF) / 1000.0
        self.last_move = now
        rem = J.tdeg - J.deg
        if abs(rem) <= stepd:
            J.deg = J.tdeg
        else:
            J.deg += stepd if rem > 0 else -stepd
        done = J.deg == J.tdeg
        nus = J.tus if done else us_from_deg(J.deg)
        if nus != J.us:
            if not self.set_pulse(CHANNELS[self.active], nus):
                return self.fault("MOVE")
            J.us = nus
        if done or ((now - self.last_pos) & 0xFFFFFFFF) >= POS_MS:
            self.last_pos = now
            self.emit("POS j=%d us=%d deg=%.1f tgt=%.1f done=%d" % (self.active, J.us, J.deg, J.tdeg, 1 if done else 0))

    def hb_fresh(self):
        return self.hb_seen and ((self.now - self.last_hb) & 0xFFFFFFFF) <= HB_TIMEOUT_MS

    def begin(self, now):
        self.now = self.last_health = self.last_status = now
        self.j = [Joint() for _ in range(NJ)]
        self.emit("BOOT arm_control v1 ch=0,1,8,3,4,5 hb_timeout_ms=%d" % HB_TIMEOUT_MS)
        self.st, self.reason = "DISARMED", "BOOT"
        if not self.configure():
            self.fault("BOOT_CFG")
            return
        self.outs = "OFF"
        self.status()

    def tick(self, now):
        self.now = now
        if self.st == "ARMED" and not self.hb_fresh():
            self.go_safe("DISARMED", "WATCHDOG")
        self.motion(now)
        if now - self.last_health >= HEALTH_MS:
            self.last_health = now
            if self.st != "FAULT":
                self.health()
        if now - self.last_status >= STATUS_MS:
            self.last_status = now
            self.status()

    def line_too_long(self):
        self.emit("ERR ? TOO_LONG max=%d" % MAX_LINE)

    def handle_line(self, line, now):
        self.now = now
        if not line:
            return
        if len(line) > MAX_LINE:
            return self.line_too_long()
        if any(not 0x20 <= ord(ch) <= 0x7E for ch in line):
            return self.emit("ERR ? BAD_CHARS")
        t = line.split()   # strtok(" "): chuỗi chỉ còn ký tự in được nên split() tương đương
        if len(t) > 8:
            return self.emit("ERR %s BAD_ARGS" % t[0])
        if not t:
            return
        c, nt = t[0], len(t)
        if c == "HB":
            if nt != 1:
                return self.emit("ERR HB BAD_ARGS")
            self.hb_seen, self.last_hb = True, now
        elif c in ("STOP", "DISARM"):
            if nt != 1:
                self.emit("ERR %s BAD_ARGS (executed anyway)" % c)
            if self.st == "FAULT":
                self.invalidate()
                self.outs = self.all_off()
                self.emit("OK %s state=FAULT out=%s" % (c, self.outs))
                self.status()
            else:
                self.go_safe("STOPPED" if c == "STOP" else "DISARMED", c)
                self.emit("OK %s state=%s out=%s" % (c, self.st, self.outs))
        elif c == "ARM":
            self.cmd_arm(nt)
        elif c == "SEL":
            self.cmd_sel(t)
        elif c == "LIM":
            self.cmd_lim(t)
        elif c == "INIT":
            self.cmd_init(t)
        elif c == "STEP":
            self.cmd_step(t)
        elif c == "REL":
            self.cmd_rel(nt)
        elif c == "SPD":
            self.cmd_spd(t)
        elif c == "CLEAR":
            self.cmd_clear(nt)
        elif c == "STATUS" and nt == 1:
            self.status()
            for j in range(NJ):
                self.joint_line(j)
        elif c == "LIMITS" and nt == 1:
            for j in range(NJ):
                self.joint_line(j)
        elif c == "HELP":
            self.emit("HELP HB | ARM | DISARM | STOP | STATUS | LIMITS | SEL j | LIM j min_us max_us min_deg max_deg | "
                      "INIT j us CONFIRM | STEP j +-1/2/5 | SPD 5..30 | REL | CLEAR")
        elif c in ("STATUS", "LIMITS"):
            self.emit("ERR %s BAD_ARGS" % c)
        else:
            self.emit("ERR ? UNKNOWN")

    def cmd_arm(self, nt):
        if nt != 1:
            return self.emit("ERR ARM BAD_ARGS")
        if self.st == "FAULT":
            return self.emit("ERR ARM FAULT")
        if self.st == "ARMED":
            return self.emit("ERR ARM ALREADY_ARMED")
        if not self.hb_fresh():
            return self.emit("ERR ARM NO_HEARTBEAT")
        if not self.bus.write(REG_MODE1, [MODE1_RUN]):
            return self.fault("ARM")
        m1 = self.bus.read(REG_MODE1, 1)
        if m1 is None or m1[0] & ~MODE1_RESTART != MODE1_RUN or not self.leds_all_off():
            return self.fault("ARM")
        self.st, self.reason, self.outs = "ARMED", "NONE", "OFF"
        self.emit("OK ARM")
        self.status()

    def cmd_lim(self, t):
        if len(t) != 6:
            return self.emit("ERR LIM BAD_ARGS")
        j = _parse_int(t[1], 0, NJ - 1)
        if j is None:
            return self.emit("ERR LIM BAD_JOINT")
        a = _parse_int(t[2], US_0DEG, US_180DEG)
        b = _parse_int(t[3], US_0DEG, US_180DEG) if a is not None else None
        ok = a is not None and b is not None and a < b
        c = _parse_int(t[4], 0, 180) if ok else None
        d = _parse_int(t[5], 0, 180) if c is not None else None
        if not ok or c is None or d is None or c >= d:
            return self.emit("ERR LIM BAD_LIMITS")
        if max(a, us_from_deg(c)) > min(b, us_from_deg(d)):
            return self.emit("ERR LIM BAD_LIMITS no_overlap")
        if self.st == "FAULT":
            return self.emit("ERR LIM FAULT")
        if self.st == "ARMED":
            return self.emit("ERR LIM NOT_DISARMED")
        J = self.j[j]
        J.min_us, J.max_us, J.min_deg, J.max_deg, J.lim_ok = a, b, c, d, True
        self.emit("OK LIM j=%d" % j)
        self.joint_line(j)

    def cmd_sel(self, t):
        if len(t) != 2:
            return self.emit("ERR SEL BAD_ARGS")
        j = _parse_int(t[1], 0, NJ - 1)
        if j is None:
            return self.emit("ERR SEL BAD_JOINT")
        if self.st == "FAULT":
            return self.emit("ERR SEL FAULT")
        if self.active >= 0 and self.active != j:
            return self.emit("ERR SEL BUSY active=%d" % self.active)
        self.sel = j
        self.emit("OK SEL j=%d ch=%d" % (j, CHANNELS[j]))

    def cmd_init(self, t):
        nt = len(t)
        if nt == 3:
            return self.emit("ERR INIT NO_CONFIRM")
        if nt != 4:
            return self.emit("ERR INIT BAD_ARGS")
        if t[3] != "CONFIRM":
            return self.emit("ERR INIT NO_CONFIRM")
        j = _parse_int(t[1], 0, NJ - 1)
        if j is None:
            return self.emit("ERR INIT BAD_JOINT")
        us = _parse_int(t[2], 0, 100000)
        if us is None:
            return self.emit("ERR INIT BAD_ARGS")
        if self.st == "FAULT":
            return self.emit("ERR INIT FAULT")
        if self.st != "ARMED":
            return self.emit("ERR INIT NOT_ARMED")
        if j != self.sel:
            return self.emit("ERR INIT NOT_SELECTED sel=%d" % self.sel)
        J = self.j[j]
        if not J.lim_ok:
            return self.emit("ERR INIT LIM_UNCONFIRMED")
        if self.active == j:
            return self.emit("ERR INIT ALREADY_INIT")
        if self.active >= 0:
            return self.emit("ERR INIT BUSY active=%d" % self.active)
        deg = deg_from_us(us)
        if us < J.min_us or us > J.max_us or deg < J.min_deg or deg > J.max_deg:
            return self.emit("ERR INIT OUT_OF_RANGE us=%d deg=%.1f" % (us, deg))
        if not self.set_pulse(CHANNELS[j], us):
            return self.fault("INIT")
        J.init, J.us, J.tus, J.deg, J.tdeg = True, us, us, deg, deg   # nhảy: không giới hạn tốc độ được
        self.active, self.outs = j, "ON"
        self.emit("OK INIT j=%d us=%d deg=%.1f" % (j, us, deg))
        self.status()

    def cmd_step(self, t):
        if len(t) != 3:
            return self.emit("ERR STEP BAD_ARGS")
        j = _parse_int(t[1], 0, NJ - 1)
        if j is None:
            return self.emit("ERR STEP BAD_JOINT")
        d = _parse_int(t[2], -5, 5)
        if d is None or abs(d) not in (1, 2, 5):
            return self.emit("ERR STEP BAD_STEP")
        if self.st == "FAULT":
            return self.emit("ERR STEP FAULT")
        if self.st != "ARMED":
            return self.emit("ERR STEP NOT_ARMED")
        if j != self.sel:
            return self.emit("ERR STEP NOT_SELECTED sel=%d" % self.sel)
        J = self.j[j]
        if not J.init:
            return self.emit("ERR STEP NOT_INIT")
        nd = J.tdeg + d
        nus = us_from_deg(nd)
        if nd < J.min_deg or nd > J.max_deg or nus < J.min_us or nus > J.max_us:
            return self.emit("ERR STEP OUT_OF_RANGE us=%d deg=%.1f" % (nus, nd))
        if J.deg == J.tdeg:
            self.last_move = self.last_pos = self.now
        J.tus, J.tdeg = nus, nd
        self.emit("OK STEP j=%d us=%d deg=%.1f" % (j, nus, nd))

    def cmd_spd(self, t):
        if len(t) != 2:
            return self.emit("ERR SPD BAD_ARGS")
        v = _parse_int(t[1], SPD_MIN, SPD_MAX)
        if v is None:
            return self.emit("ERR SPD BAD_SPEED min=%d max=%d" % (SPD_MIN, SPD_MAX))
        self.speed = v
        self.emit("OK SPD dps=%d" % v)

    def cmd_rel(self, nt):
        if nt != 1:
            return self.emit("ERR REL BAD_ARGS")
        if self.active < 0:
            return self.emit("OK REL none")
        j = self.active
        if not self.release_channel(CHANNELS[j]):
            return self.fault("REL")
        self.j[j].init = False
        self.active, self.outs = -1, "OFF"
        self.emit("OK REL j=%d" % j)
        self.status()

    def cmd_clear(self, nt):
        if nt != 1:
            return self.emit("ERR CLEAR BAD_ARGS")
        if self.st != "FAULT":
            return self.emit("ERR CLEAR NOT_FAULT")
        if not self.configure():
            self.outs = self.all_off()
            self.emit("ERR CLEAR I2C out=%s" % self.outs)
            return self.status()
        self.st, self.reason, self.outs = "DISARMED", "FAULT_CLEARED", "OFF"
        self.emit("OK CLEAR")
        self.status()


class MockFirmware:
    """Board giả: Logic + FakePca + đồng hồ giả. feed() nhận dòng giống host_sim, trả các dòng in ra."""

    def __init__(self):
        self.pca = FakePca()
        self.now = 0
        self._out = []
        self.logic = Logic(self.pca, self._out.append)
        self.logic.begin(self.now)
        self.boot_lines = self._take()

    def _take(self):
        out, self._out[:] = list(self._out), []
        return out

    def feed(self, line):
        line = line.rstrip("\r\n")
        if line.startswith("#"):
            p = line.split()
            if p[0] == "#t" and len(p) == 2:
                ms = int(p[1])
                while ms > 0:
                    s = min(ms, 10)
                    self.now += s
                    ms -= s
                    self.logic.tick(self.now)
            elif p[0] == "#i2c" and len(p) >= 2:
                if p[1] == "fail":
                    self.pca.fail_all = True
                elif p[1] == "ok":
                    self.pca.fail_all, self.pca.fail_next = False, 0
                elif p[1] == "failnext":
                    self.pca.fail_next = int(p[2])
            elif p[0] == "#pca" and len(p) >= 2:
                if p[1] == "reset":
                    self.pca.power_on()
                elif p[1] == "preset":
                    ch, t = int(p[2]), int(p[3])
                    self.pca.r[REG_MODE1] = MODE1_RUN
                    self.pca.r[REG_PRESCALE] = PRESCALE_50HZ
                    self.pca.r[REG_LED0 + 4 * ch: REG_LED0 + 4 * ch + 4] = [0, 0, t & 0xFF, (t >> 8) & 0x0F]
            elif line == "#reset":
                self.logic = Logic(self.pca, self._out.append)
                self.logic.begin(self.now)
            elif line == "#dump":
                self._out.append(self.pca.dump())
        elif len(line) > MAX_LINE:
            self.logic.line_too_long()
        else:
            self.logic.handle_line(line, self.now)
        return self._take()
