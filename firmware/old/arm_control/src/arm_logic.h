// arm_control: safety logic, independent of Arduino (also builds on the host via test/host_sim.cpp).
// Protocol: see README.md. Mirror for GUI tests: tools/arm_sim.py (keep both in sync).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace arm {

const int NJ = 6;
const uint8_t CHANNELS[NJ] = {0, 1, 8, 3, 4, 5};  // joint -> PCA9685 channel (white/silver gripper arm)
const uint32_t HB_TIMEOUT_MS = 1000;  // watchdog: only the exact "HB" line refreshes it
const uint32_t HEALTH_MS = 500;       // periodic PCA9685 register readback
const uint32_t STATUS_MS = 1000;      // periodic ST line
const size_t MAX_LINE = 64;
const uint32_t MOVE_MS = 20;          // interpolation update period (one PWM frame)
const uint32_t POS_MS = 200;          // POS report period while moving
const int SPD_MIN = 5, SPD_MAX = 30, SPD_DEFAULT = 5;  // deg/s

// Reference servo map from the original white-gripper firmware: 1000..2000 us = 0..180 deg (all six servos).
// Not a safe range: only bounds what LIM may accept. Reference home values live in the GUI, never applied here.
const int US_0DEG = 1000, US_180DEG = 2000;
const uint8_t PRESCALE_50HZ = 121;  // round(25 MHz / (4096 * 50 Hz)) - 1; real osc may differ a few %

// PCA9685 registers / bits
const uint8_t REG_MODE1 = 0x00, REG_MODE2 = 0x01, REG_LED0 = 0x06, REG_ALL_LED = 0xFA, REG_PRESCALE = 0xFE;
const uint8_t MODE1_RESTART = 0x80, MODE1_AI = 0x20, MODE1_SLEEP = 0x10, MODE1_ALLCALL = 0x01;
const uint8_t MODE1_SAFE = MODE1_AI | MODE1_SLEEP | MODE1_ALLCALL;  // 0x31: oscillator off
const uint8_t MODE1_RUN = MODE1_AI | MODE1_ALLCALL;                 // 0x21
const uint8_t MODE2_CFG = 0x04;                                     // totem-pole outputs
const uint8_t LED_FULL = 0x10;                                      // bit 4 of LEDn_ON_H / LEDn_OFF_H

struct Bus {
  virtual bool write(uint8_t reg, const uint8_t *d, uint8_t n) = 0;  // false = NACK / timeout
  virtual bool read(uint8_t reg, uint8_t *d, uint8_t n) = 0;
  virtual void delayMs(uint32_t ms) = 0;
  virtual ~Bus() {}
};

struct Sink {
  virtual void line(const char *s) = 0;
  virtual ~Sink() {}
};

enum State { DISARMED, ARMED, STOPPED, FAULT };
enum Out { OUT_OFF, OUT_ON, OUT_UNCONFIRMED };  // OFF/ON only when confirmed by readback

struct Joint {
  int min_us, max_us, min_deg, max_deg;
  bool lim_ok;  // limits confirmed by the host (LIM) since boot
  bool init;    // initial pulse confirmed (INIT) and still valid
  int us;        // pulse currently output (commanded)
  double deg;    // angle currently output (commanded, interpolated)
  int tus;       // target pulse
  double tdeg;   // target angle (STEP moves this; tick() moves deg toward it)
};

int usFromDeg(double deg);
double degFromUs(int us);
int ticksFromUs(int us);

class Logic {
 public:
  Logic(Bus &bus, Sink &sink) : bus_(bus), out_(sink) {}
  void begin(uint32_t now);
  void handleLine(const char *line, uint32_t now);  // one line, without '\r' / '\n'
  void lineTooLong();
  void tick(uint32_t now);

 private:
  Bus &bus_;
  Sink &out_;
  State st_ = DISARMED;
  const char *reason_ = "BOOT";
  const char *faultOp_ = "NONE";
  Out outs_ = OUT_UNCONFIRMED;
  int sel_ = -1, active_ = -1;
  Joint j_[NJ];
  bool hbSeen_ = false;
  uint32_t lastHb_ = 0, lastHealth_ = 0, lastStatus_ = 0, now_ = 0, lastMove_ = 0, lastPos_ = 0;
  int speed_ = SPD_DEFAULT;

  void emit(const char *fmt, ...);
  void status();
  void jointLine(int j);
  bool wr1(uint8_t reg, uint8_t v);
  bool rd1(uint8_t reg, uint8_t &v);
  bool ledsAllOff();
  Out allOff();
  bool configure();
  bool setPulse(int ch, int us);
  bool releaseChannel(int ch);
  void invalidate();
  void goSafe(State ns, const char *why);
  void fault(const char *op);
  void health();
  void motion(uint32_t now);
  bool hbFresh() const;

  void cmdArm(int nt);
  void cmdLim(char **t, int nt);
  void cmdSel(char **t, int nt);
  void cmdInit(char **t, int nt);
  void cmdStep(char **t, int nt);
  void cmdRel(int nt);
  void cmdSpd(char **t, int nt);
  void cmdClear(int nt);
};

}  // namespace arm
