#include "arm_logic.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace arm {

static const char *stateName(State s) {
  switch (s) {
    case ARMED: return "ARMED";
    case STOPPED: return "STOPPED";
    case FAULT: return "FAULT";
    default: return "DISARMED";
  }
}

static const char *outName(Out o) {
  return o == OUT_OFF ? "OFF" : o == OUT_ON ? "ON" : "UNCONFIRMED";
}

int usFromDeg(double deg) { return (int)floor(US_0DEG + deg * (US_180DEG - US_0DEG) / 180.0 + 0.5); }
double degFromUs(int us) { return (us - US_0DEG) * 180.0 / (US_180DEG - US_0DEG); }
// ticks = us * 25 MHz / (prescale + 1) / 1e6, rounded half up (integer only, mirrored in Python)
int ticksFromUs(int us) { return (us * 50 + (PRESCALE_50HZ + 1)) / (2 * (PRESCALE_50HZ + 1)); }

// Strict integer: optional sign, 1..6 digits, inside [lo, hi].
static bool parseInt(const char *s, long lo, long hi, int &out) {
  const char *p = s;
  if (*p == '-' || *p == '+') p++;
  size_t n = strlen(p);
  if (n == 0 || n > 6) return false;
  for (size_t i = 0; i < n; i++)
    if (p[i] < '0' || p[i] > '9') return false;
  long v = strtol(s, nullptr, 10);
  if (v < lo || v > hi) return false;
  out = (int)v;
  return true;
}

void Logic::emit(const char *fmt, ...) {
  char buf[192];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  out_.line(buf);
}

void Logic::status() {
  long age = hbSeen_ ? (long)(uint32_t)(now_ - lastHb_) : -1;
  emit("ST state=%s reason=%s sel=%d active=%d out=%s hb_age=%ld fault=%s spd=%d", stateName(st_), reason_, sel_,
       active_, outName(outs_), age, st_ == FAULT ? faultOp_ : "NONE", speed_);
}

void Logic::jointLine(int j) {
  const Joint &J = j_[j];
  if (J.init)
    emit("J %d ch=%d lim=%d min_us=%d max_us=%d min_deg=%d max_deg=%d init=1 us=%d deg=%.1f tgt=%.1f", j,
         CHANNELS[j], J.lim_ok, J.min_us, J.max_us, J.min_deg, J.max_deg, J.us, J.deg, J.tdeg);
  else
    emit("J %d ch=%d lim=%d min_us=%d max_us=%d min_deg=%d max_deg=%d init=0 us=- deg=-", j, CHANNELS[j],
         J.lim_ok, J.min_us, J.max_us, J.min_deg, J.max_deg);
}

bool Logic::wr1(uint8_t reg, uint8_t v) { return bus_.write(reg, &v, 1); }
bool Logic::rd1(uint8_t reg, uint8_t &v) { return bus_.read(reg, &v, 1); }

// All 16 channels read back FULL_OFF (needs MODE1.AI for the 4-byte reads).
bool Logic::ledsAllOff() {
  for (int c = 0; c < 16; c++) {
    uint8_t b[4];
    if (!bus_.read(REG_LED0 + 4 * c, b, 4) || !(b[3] & LED_FULL)) return false;
  }
  return true;
}

// Force every channel off and the oscillator to sleep; OUT_OFF only if readback confirms it.
Out Logic::allOff() {
  static const uint8_t off[4] = {0, 0, 0, LED_FULL};
  bool ok = wr1(REG_MODE1, MODE1_SAFE);           // first: sets AI so the burst below is not collapsed
  ok = bus_.write(REG_ALL_LED, off, 4) && ok;     // attempted even if the MODE1 write failed
  if (!ok) return OUT_UNCONFIRMED;
  uint8_t m1;
  if (!rd1(REG_MODE1, m1) || (m1 & ~MODE1_RESTART) != MODE1_SAFE) return OUT_UNCONFIRMED;
  return ledsAllOff() ? OUT_OFF : OUT_UNCONFIRMED;
}

// Sleep + all off, then 50 Hz prescale and MODE2; everything verified by readback. Oscillator stays off.
bool Logic::configure() {
  static const uint8_t off[4] = {0, 0, 0, LED_FULL};
  bool ok = wr1(REG_MODE1, MODE1_SAFE) && bus_.write(REG_ALL_LED, off, 4) &&
            wr1(REG_PRESCALE, PRESCALE_50HZ) && wr1(REG_MODE2, MODE2_CFG);
  uint8_t m1 = 0, m2 = 0, pre = 0;
  ok = ok && rd1(REG_MODE1, m1) && rd1(REG_MODE2, m2) && rd1(REG_PRESCALE, pre);
  ok = ok && (m1 & ~MODE1_RESTART) == MODE1_SAFE && m2 == MODE2_CFG && pre == PRESCALE_50HZ && ledsAllOff();
  emit("PCA cfg=%s mode1=0x%02X mode2=0x%02X prescale=0x%02X", ok ? "OK" : "FAIL", m1, m2, pre);
  return ok;
}

bool Logic::setPulse(int ch, int us) {
  int t = ticksFromUs(us);
  uint8_t d[4] = {0, 0, (uint8_t)(t & 0xFF), (uint8_t)((t >> 8) & 0x0F)};
  uint8_t r[4];
  if (!bus_.write(REG_LED0 + 4 * ch, d, 4) || !bus_.read(REG_LED0 + 4 * ch, r, 4)) return false;
  return memcmp(d, r, 4) == 0;
}

bool Logic::releaseChannel(int ch) {
  static const uint8_t off[4] = {0, 0, 0, LED_FULL};
  uint8_t r[4];
  return bus_.write(REG_LED0 + 4 * ch, off, 4) && bus_.read(REG_LED0 + 4 * ch, r, 4) && (r[3] & LED_FULL);
}

void Logic::invalidate() {
  active_ = -1;
  for (int j = 0; j < NJ; j++) j_[j].init = false;
}

void Logic::fault(const char *op) {
  invalidate();
  st_ = FAULT;
  reason_ = "I2C";
  faultOp_ = op;
  outs_ = allOff();
  emit("EVT FAULT op=%s out=%s", op, outName(outs_));
  status();
}

void Logic::goSafe(State ns, const char *why) {
  invalidate();
  Out o = allOff();
  if (o != OUT_OFF) {
    fault(why);
    return;
  }
  st_ = ns;
  reason_ = why;
  outs_ = OUT_OFF;
  emit("EVT SAFE state=%s reason=%s out=OFF", stateName(st_), why);
  status();
}

void Logic::health() {
  uint8_t m1, m2, pre;
  uint8_t want = st_ == ARMED ? MODE1_RUN : MODE1_SAFE;
  if (!rd1(REG_MODE1, m1) || !rd1(REG_MODE2, m2) || !rd1(REG_PRESCALE, pre) ||
      (m1 & ~MODE1_RESTART) != want || m2 != MODE2_CFG || pre != PRESCALE_50HZ)
    fault("HEALTH");
}

// Non-blocking interpolation of the active joint toward its target at speed_ deg/s (one write per MOVE_MS).
void Logic::motion(uint32_t now) {
  if (st_ != ARMED || active_ < 0) return;
  Joint &J = j_[active_];
  if (J.deg == J.tdeg || (uint32_t)(now - lastMove_) < MOVE_MS) return;
  double stepd = speed_ * (double)(uint32_t)(now - lastMove_) / 1000.0;
  lastMove_ = now;
  double rem = J.tdeg - J.deg;
  if (fabs(rem) <= stepd) J.deg = J.tdeg;
  else J.deg += rem > 0 ? stepd : -stepd;
  bool done = J.deg == J.tdeg;
  int nus = done ? J.tus : usFromDeg(J.deg);
  if (nus != J.us) {
    if (!setPulse(CHANNELS[active_], nus)) return fault("MOVE");
    J.us = nus;
  }
  if (done || (uint32_t)(now - lastPos_) >= POS_MS) {
    lastPos_ = now;
    emit("POS j=%d us=%d deg=%.1f tgt=%.1f done=%d", active_, J.us, J.deg, J.tdeg, done ? 1 : 0);
  }
}

bool Logic::hbFresh() const { return hbSeen_ && (uint32_t)(now_ - lastHb_) <= HB_TIMEOUT_MS; }

void Logic::begin(uint32_t now) {
  now_ = lastHealth_ = lastStatus_ = now;
  for (int j = 0; j < NJ; j++) j_[j] = Joint{US_0DEG, US_180DEG, 0, 180, false, false, 0, 0.0};
  emit("BOOT arm_control v1 ch=0,1,8,3,4,5 hb_timeout_ms=%lu", (unsigned long)HB_TIMEOUT_MS);
  st_ = DISARMED;
  reason_ = "BOOT";
  if (!configure()) {
    fault("BOOT_CFG");
    return;
  }
  outs_ = OUT_OFF;
  status();
}

void Logic::tick(uint32_t now) {
  now_ = now;
  if (st_ == ARMED && !hbFresh()) goSafe(DISARMED, "WATCHDOG");  // checked before any motion step
  motion(now);
  if ((uint32_t)(now - lastHealth_) >= HEALTH_MS) {
    lastHealth_ = now;
    if (st_ != FAULT) health();
  }
  if ((uint32_t)(now - lastStatus_) >= STATUS_MS) {
    lastStatus_ = now;
    status();
  }
}

void Logic::lineTooLong() { emit("ERR ? TOO_LONG max=%u", (unsigned)MAX_LINE); }

void Logic::handleLine(const char *line, uint32_t now) {
  now_ = now;
  size_t n = strlen(line);
  if (n == 0) return;
  if (n > MAX_LINE) {
    lineTooLong();
    return;
  }
  for (size_t i = 0; i < n; i++) {
    if (line[i] < 0x20 || line[i] > 0x7E) {
      emit("ERR ? BAD_CHARS");
      return;
    }
  }
  char buf[MAX_LINE + 1];
  memcpy(buf, line, n + 1);
  char *t[8];
  int nt = 0;
  for (char *p = strtok(buf, " "); p; p = strtok(nullptr, " ")) {
    if (nt == 8) {
      emit("ERR %s BAD_ARGS", t[0]);
      return;
    }
    t[nt++] = p;
  }
  if (nt == 0) return;
  const char *c = t[0];

  if (!strcmp(c, "HB")) {
    if (nt != 1) {
      emit("ERR HB BAD_ARGS");  // malformed: does NOT refresh the watchdog
      return;
    }
    hbSeen_ = true;
    lastHb_ = now;
  } else if (!strcmp(c, "STOP") || !strcmp(c, "DISARM")) {
    bool stop = c[0] == 'S';
    if (nt != 1) {
      // Never ignore a stop request because of extra tokens.
      emit("ERR %s BAD_ARGS (executed anyway)", c);
    }
    if (st_ == FAULT) {
      invalidate();
      outs_ = allOff();
      emit("OK %s state=FAULT out=%s", c, outName(outs_));
      status();
    } else {
      goSafe(stop ? STOPPED : DISARMED, stop ? "STOP" : "DISARM");
      emit("OK %s state=%s out=%s", c, stateName(st_), outName(outs_));
    }
  } else if (!strcmp(c, "ARM")) {
    cmdArm(nt);
  } else if (!strcmp(c, "SEL")) {
    cmdSel(t, nt);
  } else if (!strcmp(c, "LIM")) {
    cmdLim(t, nt);
  } else if (!strcmp(c, "INIT")) {
    cmdInit(t, nt);
  } else if (!strcmp(c, "STEP")) {
    cmdStep(t, nt);
  } else if (!strcmp(c, "REL")) {
    cmdRel(nt);
  } else if (!strcmp(c, "SPD")) {
    cmdSpd(t, nt);
  } else if (!strcmp(c, "CLEAR")) {
    cmdClear(nt);
  } else if (!strcmp(c, "STATUS") && nt == 1) {
    status();
    for (int j = 0; j < NJ; j++) jointLine(j);
  } else if (!strcmp(c, "LIMITS") && nt == 1) {
    for (int j = 0; j < NJ; j++) jointLine(j);
  } else if (!strcmp(c, "HELP")) {
    emit("HELP HB | ARM | DISARM | STOP | STATUS | LIMITS | SEL j | LIM j min_us max_us min_deg max_deg | "
         "INIT j us CONFIRM | STEP j +-1/2/5 | SPD 5..30 | REL | CLEAR");
  } else if (!strcmp(c, "STATUS") || !strcmp(c, "LIMITS")) {
    emit("ERR %s BAD_ARGS", c);
  } else {
    emit("ERR ? UNKNOWN");
  }
}

void Logic::cmdArm(int nt) {
  if (nt != 1) return emit("ERR ARM BAD_ARGS");
  if (st_ == FAULT) return emit("ERR ARM FAULT");
  if (st_ == ARMED) return emit("ERR ARM ALREADY_ARMED");
  if (!hbFresh()) return emit("ERR ARM NO_HEARTBEAT");
  // Wake the oscillator with every channel still FULL_OFF; verify before reporting ARMED.
  uint8_t m1;
  if (!wr1(REG_MODE1, MODE1_RUN)) return fault("ARM");
  bus_.delayMs(1);  // >= 500 us oscillator start-up
  if (!rd1(REG_MODE1, m1) || (m1 & ~MODE1_RESTART) != MODE1_RUN || !ledsAllOff()) return fault("ARM");
  st_ = ARMED;
  reason_ = "NONE";
  outs_ = OUT_OFF;
  emit("OK ARM");
  status();
}

void Logic::cmdLim(char **t, int nt) {
  int j, a, b, c, d;
  if (nt != 6) return emit("ERR LIM BAD_ARGS");
  if (!parseInt(t[1], 0, NJ - 1, j)) return emit("ERR LIM BAD_JOINT");
  if (!parseInt(t[2], US_0DEG, US_180DEG, a) || !parseInt(t[3], US_0DEG, US_180DEG, b) || a >= b ||
      !parseInt(t[4], 0, 180, c) || !parseInt(t[5], 0, 180, d) || c >= d)
    return emit("ERR LIM BAD_LIMITS");
  // Both ranges must overlap, otherwise no pulse could ever satisfy them.
  int lo = a > usFromDeg(c) ? a : usFromDeg(c), hi = b < usFromDeg(d) ? b : usFromDeg(d);
  if (lo > hi) return emit("ERR LIM BAD_LIMITS no_overlap");
  if (st_ == FAULT) return emit("ERR LIM FAULT");
  if (st_ == ARMED) return emit("ERR LIM NOT_DISARMED");
  Joint &J = j_[j];
  J.min_us = a;
  J.max_us = b;
  J.min_deg = c;
  J.max_deg = d;
  J.lim_ok = true;
  emit("OK LIM j=%d", j);
  jointLine(j);
}

void Logic::cmdSel(char **t, int nt) {
  int j;
  if (nt != 2) return emit("ERR SEL BAD_ARGS");
  if (!parseInt(t[1], 0, NJ - 1, j)) return emit("ERR SEL BAD_JOINT");
  if (st_ == FAULT) return emit("ERR SEL FAULT");
  if (active_ >= 0 && active_ != j) return emit("ERR SEL BUSY active=%d", active_);  // one channel at a time
  sel_ = j;
  emit("OK SEL j=%d ch=%d", j, CHANNELS[j]);
}

void Logic::cmdInit(char **t, int nt) {
  int j, us;
  if (nt == 3) return emit("ERR INIT NO_CONFIRM");
  if (nt != 4) return emit("ERR INIT BAD_ARGS");
  if (strcmp(t[3], "CONFIRM")) return emit("ERR INIT NO_CONFIRM");
  if (!parseInt(t[1], 0, NJ - 1, j)) return emit("ERR INIT BAD_JOINT");
  if (!parseInt(t[2], 0, 100000, us)) return emit("ERR INIT BAD_ARGS");
  if (st_ == FAULT) return emit("ERR INIT FAULT");
  if (st_ != ARMED) return emit("ERR INIT NOT_ARMED");
  if (j != sel_) return emit("ERR INIT NOT_SELECTED sel=%d", sel_);
  Joint &J = j_[j];
  if (!J.lim_ok) return emit("ERR INIT LIM_UNCONFIRMED");
  if (active_ == j) return emit("ERR INIT ALREADY_INIT");
  if (active_ >= 0) return emit("ERR INIT BUSY active=%d", active_);
  double deg = degFromUs(us);
  if (us < J.min_us || us > J.max_us || deg < J.min_deg || deg > J.max_deg)
    return emit("ERR INIT OUT_OF_RANGE us=%d deg=%.1f", us, deg);
  if (!setPulse(CHANNELS[j], us)) return fault("INIT");
  J.init = true;
  J.us = J.tus = us;  // the first pulse is a jump: position unknown before INIT, cannot be speed-limited
  J.deg = J.tdeg = deg;
  active_ = j;
  outs_ = OUT_ON;
  emit("OK INIT j=%d us=%d deg=%.1f", j, us, deg);
  status();
}

void Logic::cmdStep(char **t, int nt) {
  int j, d;
  if (nt != 3) return emit("ERR STEP BAD_ARGS");
  if (!parseInt(t[1], 0, NJ - 1, j)) return emit("ERR STEP BAD_JOINT");
  if (!parseInt(t[2], -5, 5, d) || (abs(d) != 1 && abs(d) != 2 && abs(d) != 5)) return emit("ERR STEP BAD_STEP");
  if (st_ == FAULT) return emit("ERR STEP FAULT");
  if (st_ != ARMED) return emit("ERR STEP NOT_ARMED");
  if (j != sel_) return emit("ERR STEP NOT_SELECTED sel=%d", sel_);
  Joint &J = j_[j];
  if (!J.init) return emit("ERR STEP NOT_INIT");
  double nd = J.tdeg + d;  // steps accumulate on the target; motion() moves toward it at speed_
  int nus = usFromDeg(nd);
  // Reject, never clamp (checked on the target; intermediate points lie between two valid positions).
  if (nd < J.min_deg || nd > J.max_deg || nus < J.min_us || nus > J.max_us)
    return emit("ERR STEP OUT_OF_RANGE us=%d deg=%.1f", nus, nd);
  if (J.deg == J.tdeg) lastMove_ = lastPos_ = now_;  // start timing from now, not from the last move
  J.tus = nus;
  J.tdeg = nd;
  emit("OK STEP j=%d us=%d deg=%.1f", j, nus, nd);
}

void Logic::cmdSpd(char **t, int nt) {
  int v;
  if (nt != 2) return emit("ERR SPD BAD_ARGS");
  if (!parseInt(t[1], SPD_MIN, SPD_MAX, v)) return emit("ERR SPD BAD_SPEED min=%d max=%d", SPD_MIN, SPD_MAX);
  speed_ = v;
  emit("OK SPD dps=%d", v);
}

void Logic::cmdRel(int nt) {
  if (nt != 1) return emit("ERR REL BAD_ARGS");
  if (active_ < 0) return emit("OK REL none");
  int j = active_;
  if (!releaseChannel(CHANNELS[j])) return fault("REL");
  j_[j].init = false;
  active_ = -1;
  outs_ = OUT_OFF;
  emit("OK REL j=%d", j);
  status();
}

void Logic::cmdClear(int nt) {
  if (nt != 1) return emit("ERR CLEAR BAD_ARGS");
  if (st_ != FAULT) return emit("ERR CLEAR NOT_FAULT");
  if (!configure()) {
    outs_ = allOff();
    emit("ERR CLEAR I2C out=%s", outName(outs_));
    return status();
  }
  st_ = DISARMED;
  reason_ = "FAULT_CLEARED";
  outs_ = OUT_OFF;
  emit("OK CLEAR");
  status();
}

}  // namespace arm
