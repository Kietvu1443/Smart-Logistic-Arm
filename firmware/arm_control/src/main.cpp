// arm_control: Phase 2 single-servo control for the 6-DOF arm (ESP32-S3 + PCA9685).
// Arduino glue only; all safety logic is in arm_logic.cpp (host-testable).
// Never moves on boot: all channels FULL_OFF, oscillator asleep, every joint uninitialized.
// GPIO15/16 (HX711) and the conveyor / feeder pins are never touched.
// WARNING: STOP / DISARM / watchdog cut PWM -> servos lose holding torque and the arm may fall.
// Software STOP is not a substitute for a physical emergency power cutoff.

#include <Arduino.h>
#include <Wire.h>

#include "arm_logic.h"

#ifndef I2C_SDA
#define I2C_SDA 10
#endif
#ifndef I2C_SCL
#define I2C_SCL 11
#endif
#ifndef PCA_ADDR
#define PCA_ADDR 0x40
#endif

const uint32_t I2C_FREQ = 100000;
const uint16_t I2C_TIMEOUT_MS = 50;  // bounded transaction time

struct WireBus : arm::Bus {
  bool write(uint8_t reg, const uint8_t *d, uint8_t n) override {
    Wire.beginTransmission(PCA_ADDR);
    Wire.write(reg);
    Wire.write(d, n);
    return Wire.endTransmission() == 0;
  }
  bool read(uint8_t reg, uint8_t *d, uint8_t n) override {
    Wire.beginTransmission(PCA_ADDR);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0) return false;
    if (Wire.requestFrom((uint16_t)PCA_ADDR, n) != n) return false;
    for (uint8_t i = 0; i < n; i++) d[i] = Wire.read();
    return true;
  }
  void delayMs(uint32_t ms) override { delay(ms); }
};

struct SerialSink : arm::Sink {
  void line(const char *s) override { Serial.println(s); }
};

WireBus bus;
SerialSink sink;
arm::Logic logic(bus, sink);
char lineBuf[arm::MAX_LINE + 1];
size_t lineLen = 0;
bool overflow = false;

void setup() {
  Serial.begin(115200);
  delay(300);
  Wire.begin(I2C_SDA, I2C_SCL, I2C_FREQ);  // failure shows up as I2C errors -> latched FAULT
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  logic.begin(millis());
}

void loop() {
  // Bounded read per pass + tick after every line: a continuous serial flood must not starve the watchdog.
  for (int n = 0; n < 128 && Serial.available(); n++) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      if (overflow) {
        logic.lineTooLong();
      } else {
        lineBuf[lineLen] = 0;
        logic.handleLine(lineBuf, millis());
      }
      lineLen = 0;
      overflow = false;
      logic.tick(millis());
    } else if (lineLen < arm::MAX_LINE) {
      lineBuf[lineLen++] = c;
    } else {
      overflow = true;
    }
  }
  logic.tick(millis());
}
