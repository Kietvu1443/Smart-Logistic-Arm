# arm_test.py - bench test tung kenh servo (PCA9685) + bang tai / feeder / cam bien.
# MicroPython (ESP32-S3). Doc lap, KHONG import gi tu firmware robot.
# Hang so lay tu WritingEX/Robot/firmware/config.py (I2C :39-48, kenh :68-82, gripper :86-87).
# Chua kiem chung tren phan cung.
import time
import machine
from machine import Pin, SoftI2C

# ---- Cau hinh (sua neu can) ----
I2C_SDA, I2C_SCL, I2C_FREQ = 8, 9, 100000
PCA_ADDR = 0x70
PWM_FREQ = 50
PULSE_MIN_US, PULSE_MAX_US = 500, 2500   # = 0..180 do
ANGLE_MIN, ANGLE_MAX = 5, 175            # clamp servo
HOME = 90
MAX_DEV = 10                             # bien do test +/- do quanh HOME
STEP_DELAY_MS = 30
JOINT_NAMES = ["Base", "Vai", "Khuyu", "Co tay", "Xoay tay", "Kep"]

PIN_RELAY = 17      # bang tai
PIN_FEEDER = 6
PIN_SENSOR = 5      # E18, pull-up, active-low
PIN_BTN_YELLOW, PIN_BTN_RED, PIN_BTN_GREEN = 16, 7, 15

# Cuc tinh relay CHUA xac nhan. Dung lenh 'p' / 'p f' de xem LED relay roi sua.
RELAY_ACTIVE_LOW = False
FEEDER_ACTIVE_LOW = False

# ---- Relay / feeder ----
_relay = Pin(PIN_RELAY, Pin.OUT)
_feeder = Pin(PIN_FEEDER, Pin.OUT)


def out_set(pin, active_low, on):
    pin.value((0 if on else 1) if active_low else (1 if on else 0))


def outputs_off():
    out_set(_relay, RELAY_ACTIVE_LOW, False)
    out_set(_feeder, FEEDER_ACTIVE_LOW, False)


outputs_off()  # truoc moi thu khac


# ---- PCA9685 toi thieu ----
class PCA9685:
    def __init__(self, i2c, addr):
        self.i2c, self.addr = i2c, addr

    def _w(self, reg, data):
        self.i2c.writeto_mem(self.addr, reg, bytes(data))

    def init(self, freq):
        prescale = int(25000000 / (4096 * freq) + 0.5) - 1
        self._w(0x00, [0x10])        # sleep
        self._w(0xFE, [prescale])
        self._w(0x01, [0x04])        # MODE2 totem pole
        self._w(0x00, [0x00])        # wake
        time.sleep_ms(5)
        self._w(0x00, [0xA0])        # restart + auto-increment

    def pulse_us(self, ch, us):
        ticks = int(us * 4096 * PWM_FREQ / 1000000)
        on = (ch * 682) % 4096
        off = (on + ticks) % 4096
        self._w(0x06 + 4 * ch, [on & 0xFF, on >> 8, off & 0xFF, off >> 8])

    def release(self, ch):
        self._w(0x06 + 4 * ch, [0, 0, 0, 0x10])  # FULL_OFF

    def release_all(self):
        self._w(0xFA, [0, 0, 0, 0x10])           # ALL_LED_OFF


def clamp(a):
    return max(ANGLE_MIN, min(ANGLE_MAX, a))


def angle_to_us(a):
    return PULSE_MIN_US + (PULSE_MAX_US - PULSE_MIN_US) * a / 180


pca = None
last = {}  # ch -> goc lenh cuoi


def move_to(ch, target):
    """Ramp 1 do/buoc toi target (da clamp). Chi kenh nay."""
    target = clamp(int(target))
    cur = last.get(ch, target if ch not in last else None)
    if cur is None:
        cur = target
    step = 1 if target >= cur else -1
    a = cur
    while a != target:
        a += step
        pca.pulse_us(ch, angle_to_us(a))
        last[ch] = a
        time.sleep_ms(STEP_DELAY_MS)
    pca.pulse_us(ch, angle_to_us(target))
    last[ch] = target


def release_all():
    if pca:
        try:
            pca.release_all()
        except Exception as e:
            print("release loi:", e)
    last.clear()


def test_channel(ch):
    if ch == 6:
        print("CANH BAO: CH6 khong co trong config.py. Dung khoang an toan %d..%d." % (HOME - MAX_DEV, HOME + MAX_DEV))
    name = JOINT_NAMES[ch] if ch < len(JOINT_NAMES) else "?? (khong co trong config)"
    print("Kenh %d = %s. Servo chua cap lai vi tri: buoc dau ve %d do se GIAT." % (ch, name, HOME))
    if input("Da do tay cho canh tay, E-STOP trong tam tay? (y/N): ").strip().lower() != "y":
        print("Huy.")
        return
    # nha cac kenh khac
    for k in list(last):
        if k != ch:
            pca.release(k)
            del last[k]
    for tgt in (HOME, HOME + MAX_DEV, HOME - MAX_DEV, HOME):
        print("->", clamp(tgt))
        move_to(ch, tgt)
        time.sleep_ms(400)
    print("Xong kenh %d (dang giu o %d). Dung 'r' de nha." % (ch, HOME))


def timed_out(pin, active_low, secs, label):
    print("%s BAT %.1fs..." % (label, secs))
    try:
        out_set(pin, active_low, True)
        time.sleep_ms(int(secs * 1000))
    finally:
        out_set(pin, active_low, False)
        print("%s TAT" % label)


def sensor_cmd(poll):
    s = Pin(PIN_SENSOR, Pin.IN, Pin.PULL_UP)
    def show():
        raw = s.value()
        print("GPIO%d raw=%d triggered=%s (active-low)" % (PIN_SENSOR, raw, "YES" if raw == 0 else "no"))
    show()
    if poll:
        prev, end = s.value(), time.ticks_add(time.ticks_ms(), 10000)
        print("Poll 10s...")
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            v = s.value()
            if v != prev:
                prev = v
                show()
            time.sleep_ms(20)


def buttons_cmd():
    pins = [("vang", PIN_BTN_YELLOW), ("do", PIN_BTN_RED), ("xanh", PIN_BTN_GREEN)]
    ps = [(n, p, Pin(p, Pin.IN, Pin.PULL_UP)) for n, p in pins]
    prev = [x[2].value() for x in ps]
    print("Bam nut trong 10s (active-low)...")
    end = time.ticks_add(time.ticks_ms(), 10000)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        for i, (n, p, pin) in enumerate(ps):
            v = pin.value()
            if v != prev[i]:
                prev[i] = v
                print("%s (GPIO%d): %s" % (n, p, "NHAN" if v == 0 else "nha"))
        time.sleep_ms(20)


HELP = """Lenh: t N (kenh 0-6) | a | r | c [s] | f [s] | p | p f | s | s w | b | q"""


def main():
    global pca
    i2c = SoftI2C(sda=Pin(I2C_SDA, Pin.PULL_UP), scl=Pin(I2C_SCL, Pin.PULL_UP), freq=I2C_FREQ)
    found = i2c.scan()
    print("I2C:", [hex(a) for a in found])
    if PCA_ADDR not in found:
        print("Khong thay PCA9685 @0x%02X. Kiem tra day SDA/SCL, nguon. Thoat." % PCA_ADDR)
        return
    pca = PCA9685(i2c, PCA_ADDR)
    pca.init(PWM_FREQ)
    pca.release_all()
    print("Neu servo khong dong: kiem tra nut E-STOP (cat OE).")
    print(HELP)
    try:
        while True:
            parts = input("> ").strip().split()
            if not parts:
                continue
            cmd, args = parts[0].lower(), parts[1:]
            try:
                if cmd == "t":
                    ch = int(args[0])
                    if not 0 <= ch <= 6:
                        print("Kenh 0-6.")
                        continue
                    test_channel(ch)
                elif cmd == "a":
                    for ch in range(7):
                        n = JOINT_NAMES[ch] if ch < 6 else "CH6"
                        print("CH%d %s: %s" % (ch, n, last.get(ch)))
                elif cmd == "r":
                    release_all()
                    print("Da nha tat ca kenh.")
                elif cmd == "c":
                    timed_out(_relay, RELAY_ACTIVE_LOW, float(args[0]) if args else 2, "Bang tai")
                elif cmd == "f":
                    timed_out(_feeder, FEEDER_ACTIVE_LOW, float(args[0]) if args else 2, "Feeder")
                elif cmd == "p":
                    if args and args[0] == "f":
                        timed_out(_feeder, FEEDER_ACTIVE_LOW, 0.5, "Feeder (pulse)")
                    else:
                        timed_out(_relay, RELAY_ACTIVE_LOW, 0.5, "Relay (pulse)")
                elif cmd == "s":
                    sensor_cmd(bool(args and args[0] == "w"))
                elif cmd == "b":
                    buttons_cmd()
                elif cmd == "q":
                    break
                else:
                    print(HELP)
            except (ValueError, IndexError):
                print("Sai tham so.")
    finally:
        outputs_off()
        release_all()
        print("Da tat bang tai/feeder, nha servo.")


try:
    main()
except KeyboardInterrupt:
    outputs_off()
    release_all()
    print("\nNgat: da don dep.")
