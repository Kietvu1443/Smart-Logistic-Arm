// Host simulator for arm_logic (fake PCA9685 + fake clock), driven over stdin/stdout.
// Not part of the firmware build (PlatformIO only builds src/). Used by tests/test_arm_firmware_logic.py.
// Build: g++ -std=c++11 -I../src host_sim.cpp ../src/arm_logic.cpp -o host_sim
// Input lines: firmware commands, or
//   #t <ms>               advance clock in 10 ms ticks
//   #i2c fail|ok          every transaction fails / works
//   #i2c failnext <n>     the next n transactions fail
//   #pca reset            PCA9685 power cycle (registers back to defaults)
//   #pca preset <ch> <t>  PCA left running from before: awake, 50 Hz, channel ch OFF=t
//   #reset                MCU reset (PCA9685 keeps its registers)
//   #dump                 SIM line with PCA9685 state
// After each input line a single "." line is printed.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "arm_logic.h"

using namespace arm;

struct FakePca : Bus {
  uint8_t r[256];
  bool failAll = false;
  int failNext = 0;
  FakePca() { powerOn(); }
  void powerOn() {
    memset(r, 0, sizeof r);
    r[REG_MODE1] = 0x11;
    r[REG_MODE2] = 0x04;
    for (int c = 0; c < 16; c++) r[REG_LED0 + 4 * c + 3] = LED_FULL;
    r[REG_PRESCALE] = 0x1E;
  }
  bool fail() {
    if (failAll) return true;
    if (failNext > 0) {
      failNext--;
      return true;
    }
    return false;
  }
  void put(uint8_t a, uint8_t v) {
    if (a == REG_PRESCALE && !(r[REG_MODE1] & MODE1_SLEEP)) return;  // blocked while awake
    if (a >= REG_ALL_LED && a <= REG_ALL_LED + 3) {
      for (int c = 0; c < 16; c++) r[REG_LED0 + 4 * c + (a - REG_ALL_LED)] = v;
      return;
    }
    r[a] = v;
  }
  uint8_t get(uint8_t a) { return (a >= REG_ALL_LED && a <= REG_ALL_LED + 3) ? 0 : r[a]; }
  bool write(uint8_t reg, const uint8_t *d, uint8_t n) override {
    if (fail()) return false;
    bool ai = r[REG_MODE1] & MODE1_AI;  // AI as it was at the start of the transaction
    for (uint8_t i = 0; i < n; i++) put(ai ? (uint8_t)(reg + i) : reg, d[i]);
    return true;
  }
  bool read(uint8_t reg, uint8_t *d, uint8_t n) override {
    if (fail()) return false;
    bool ai = r[REG_MODE1] & MODE1_AI;
    for (uint8_t i = 0; i < n; i++) d[i] = get(ai ? (uint8_t)(reg + i) : reg);
    return true;
  }
  void delayMs(uint32_t) override {}
  void dump() {
    printf("SIM mode1=0x%02X mode2=0x%02X pre=0x%02X on=", r[REG_MODE1], r[REG_MODE2], r[REG_PRESCALE]);
    int k = 0;
    for (int c = 0; c < 16; c++) {
      const uint8_t *L = &r[REG_LED0 + 4 * c];
      if (L[3] & LED_FULL) continue;
      printf("%s%d:%d", k++ ? "," : "", c, (L[1] & LED_FULL) ? 4096 : (L[2] | ((L[3] & 0x0F) << 8)));
    }
    printf("%s\n", k ? "" : "-");
  }
};

struct StdoutSink : Sink {
  void line(const char *s) override { printf("%s\n", s); }
};

int main() {
  setvbuf(stdout, nullptr, _IONBF, 0);
  FakePca pca;
  StdoutSink sink;
  uint32_t now = 0;
  Logic *L = new Logic(pca, sink);
  L->begin(now);
  printf(".\n");
  char line[512];
  while (fgets(line, sizeof line, stdin)) {
    size_t n = strlen(line);
    while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
    if (line[0] == '#') {
      char a[32] = "", b[32] = "";
      int x = 0, y = 0;
      if (sscanf(line, "#t %d", &x) == 1) {
        while (x > 0) {
          int s = x < 10 ? x : 10;
          now += s;
          x -= s;
          L->tick(now);
        }
      } else if (sscanf(line, "#i2c %31s %d", a, &x) >= 1) {
        if (!strcmp(a, "fail")) pca.failAll = true;
        else if (!strcmp(a, "ok")) pca.failAll = false, pca.failNext = 0;
        else if (!strcmp(a, "failnext")) pca.failNext = x;
      } else if (sscanf(line, "#pca %31s %d %d", b, &x, &y) >= 1) {
        if (!strcmp(b, "reset")) pca.powerOn();
        else if (!strcmp(b, "preset")) {
          pca.r[REG_MODE1] = MODE1_RUN;
          pca.r[REG_PRESCALE] = PRESCALE_50HZ;
          uint8_t *R = &pca.r[REG_LED0 + 4 * x];
          R[0] = R[1] = 0;
          R[2] = y & 0xFF;
          R[3] = (y >> 8) & 0x0F;
        }
      } else if (!strcmp(line, "#reset")) {
        delete L;
        L = new Logic(pca, sink);
        L->begin(now);
      } else if (!strcmp(line, "#dump")) {
        pca.dump();
      }
    } else if (n > MAX_LINE) {
      L->lineTooLong();
    } else {
      L->handleLine(line, now);
    }
    printf(".\n");
  }
  delete L;
  return 0;
}
