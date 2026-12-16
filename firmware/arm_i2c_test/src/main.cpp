// Phase 1 arm bring-up: READ-ONLY I2C scan + PCA9685 register dump (ESP32-S3).
// Bus traffic is limited to address probes (empty write) and register-pointer write + read.
// No register is ever written: no PWM, no MODE change, no servo motion.
// GPIO15/16 (HX711) are reserved and never configured here.
// Repeats every 5 s so wiring can be re-checked (unplug USB before touching wires).

#include <Arduino.h>
#include <Wire.h>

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
const uint16_t I2C_TIMEOUT_MS = 50;      // bounded transaction time
const unsigned long PERIOD_MS = 5000;
const uint8_t REG_MODE1 = 0x00, REG_MODE2 = 0x01, REG_PRESCALE = 0xFE;
const uint8_t SERVO_CH[] = {0, 1, 8, 3, 4, 5};  // expected joint -> PCA channel mapping

bool readReg(uint8_t reg, uint8_t &val) {
  Wire.beginTransmission(PCA_ADDR);
  Wire.write(reg);  // register pointer only
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint16_t)PCA_ADDR, (uint8_t)1) != 1) return false;
  val = Wire.read();
  return true;
}

int scan(bool &pcaSeen) {
  int n = 0;
  pcaSeen = false;
  Serial.print("I2C scan:");
  for (uint8_t a = 0x01; a < 0x7F; a++) {  // skip 0x00 (general call / SWRST)
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.printf(" 0x%02X", a);
      if (a == PCA_ADDR) pcaSeen = true;
      n++;
    }
  }
  Serial.printf("  (%d device(s))\n", n);
  if (n == 0) Serial.println("  none: check SDA/SCL wiring, pull-ups, PCA9685 VCC and common GND");
  Wire.beginTransmission(0x70);
  if (Wire.endTransmission() == 0)
    Serial.println("  note: 0x70 may be the PCA9685 ALLCALL response, not a separate device");
  return n;
}

void report() {
  Serial.println("----");
  bool pcaSeen;
  scan(pcaSeen);
  if (!pcaSeen) {
    Serial.printf("RESULT: FAIL (no ACK at 0x%02X)\n", PCA_ADDR);
    return;
  }
  uint8_t m1, m2, pre;
  if (!readReg(REG_MODE1, m1) || !readReg(REG_MODE2, m2)) {
    Serial.println("RESULT: FAIL (MODE1/MODE2 read error)");
    return;
  }
  Serial.printf("MODE1=0x%02X  RESTART=%d AI=%d SLEEP=%d ALLCALL=%d  (power-on default 0x11)\n", m1,
                (m1 >> 7) & 1, (m1 >> 5) & 1, (m1 >> 4) & 1, m1 & 1);
  Serial.printf("MODE2=0x%02X  INVRT=%d OUTDRV=%d  (power-on default 0x04)\n", m2, (m2 >> 4) & 1,
                (m2 >> 2) & 1);
  if (readReg(REG_PRESCALE, pre))
    Serial.printf("PRE_SCALE=0x%02X (%d)  (default 0x1E; ~0x79 = 50 Hz)\n", pre, pre);
  if (m1 & 0x10)
    Serial.println("Oscillator: SLEEP (outputs not running)");
  else
    Serial.println("WARNING: oscillator RUNNING, outputs may be driving PWM (chip configured since power-up)");

  // Read each LED byte individually (works with AI on or off).
  for (uint8_t ch : SERVO_CH) {
    uint8_t b[4];
    bool ok = true;
    for (uint8_t i = 0; i < 4 && ok; i++) ok = readReg(0x06 + 4 * ch + i, b[i]);
    if (!ok) {
      Serial.printf("CH%-2d read error\n", ch);
      continue;
    }
    uint16_t on = b[0] | ((b[1] & 0x0F) << 8), off = b[2] | ((b[3] & 0x0F) << 8);
    bool fullOn = b[1] & 0x10, fullOff = b[3] & 0x10;
    Serial.printf("CH%-2d ON=%4u OFF=%4u FULL_ON=%d FULL_OFF=%d\n", ch, on, off, fullOn, fullOff);
  }
  Serial.println("RESULT: PCA9685 OK (register reads succeeded)");
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("\narm_i2c_test: READ-ONLY, no register writes, no PWM. SDA=GPIO%d SCL=GPIO%d %lu Hz, PCA 0x%02X\n",
                I2C_SDA, I2C_SCL, (unsigned long)I2C_FREQ, PCA_ADDR);
  Serial.println("GPIO15/16 reserved (HX711), not touched.");
  if (!Wire.begin(I2C_SDA, I2C_SCL, I2C_FREQ)) Serial.println("Wire.begin failed");
  Wire.setTimeOut(I2C_TIMEOUT_MS);
}

void loop() {
  static unsigned long last = 0;
  if (last == 0 || millis() - last >= PERIOD_MS) {
    last = millis() | 1;
    report();
  }
}
