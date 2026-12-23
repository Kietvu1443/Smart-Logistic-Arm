// HMI 2.0 cho tay máy kẹp trắng, ESP32-S3. Logic an toàn nằm trong arm_logic.h.
#include <Adafruit_PWMServoDriver.h>
#include <Arduino.h>
#include <Preferences.h>
#include <Wire.h>
#include <driver/pcnt.h>

#include "arm_logic.h"

constexpr uint8_t kSda = 10, kScl = 11, kPca = 0x40;
constexpr uint8_t kBeltForward = 2, kBeltReverse = 4;  // BTS7960 RPWM, LPWM
constexpr uint8_t kEncoderA = 5, kEncoderB = 6;
constexpr uint8_t kSensor = 19;  // LM393, LOW = có vật
constexpr uint8_t kScaleDt = 15, kScaleSck = 16;  // HX711, cấp nguồn 3V3
constexpr uint8_t kLed0 = 0x06, kAllLedOffH = 0xFD, kFullOff = 0x10;

Adafruit_PWMServoDriver pwm(kPca);
portMUX_TYPE scaleLock = portMUX_INITIALIZER_UNLOCKED;

// Bit "full off" của ALL_LED tắt cả 16 kênh. Chỉ ghi một thanh ghi, vì auto-increment còn tắt khi mới cấp nguồn.
bool cutAllChannels() {
  Wire.beginTransmission(kPca);
  Wire.write(kAllLedOffH);
  Wire.write(kFullOff);
  return Wire.endTransmission() == 0;
}

struct BoardHal : Hal {
  bool allOff() override {
    for (int attempt = 0; attempt < 3; attempt++)
      if (cutAllChannels() && channelsAreOff()) return true;
    return false;
  }

  bool pwmStart() override {
    if (!allOff() || !pwm.begin()) return false;
    pwm.setOscillatorFrequency(27000000);
    pwm.setPWMFreq(50);
    return pwm.readPrescale() == 131 && allOff();  // 27 MHz / 4096 / 50 Hz
  }

  bool readChannels(uint16_t &on) override {
    on = 0;
    for (uint8_t channel = 0; channel < 16; channel++) {
      Wire.beginTransmission(kPca);
      Wire.write((uint8_t)(kLed0 + 4 * channel + 3));  // LEDn_OFF_H
      if (Wire.endTransmission() != 0 || Wire.requestFrom(kPca, (uint8_t)1) != 1) return false;
      if (!(Wire.read() & kFullOff)) on |= 1 << channel;
    }
    return true;
  }

  bool pulse(uint8_t channel, uint16_t ticks) override { return pwm.setPWM(channel, 0, ticks) == 0; }

  bool save(const Cal &cal) override {
    Preferences store;
    if (!store.begin("hmi2", false)) return false;
    Cal check;
    const bool ok = store.putBytes("cal", &cal, sizeof cal) == sizeof cal &&
                    store.getBytes("cal", &check, sizeof check) == sizeof check &&
                    memcmp(&cal, &check, sizeof cal) == 0;
    store.end();
    return ok;
  }

  void beltDuty(uint8_t forward, uint8_t reverse) override {
    ledcWrite(0, forward);
    ledcWrite(1, reverse);
  }

  int32_t encoderDelta() override {
    int16_t count = 0;
    pcnt_get_counter_value(PCNT_UNIT_0, &count);
    pcnt_counter_clear(PCNT_UNIT_0);
    return count;
  }

  bool objectSeen() override { return digitalRead(kSensor) == LOW; }

  bool weightReady() override { return digitalRead(kScaleDt) == LOW; }

  // Khoảng 50 micro giây. Chặn ngắt vì SCK ở mức cao quá 60 micro giây thì HX711 tự tắt.
  int32_t weightRead() override {
    uint32_t raw = 0;
    portENTER_CRITICAL(&scaleLock);
    for (int i = 0; i < 25; i++) {  // xung thứ 25 chọn kênh A, khuếch đại 128
      digitalWrite(kScaleSck, HIGH);
      delayMicroseconds(1);
      if (i < 24) raw = raw << 1 | digitalRead(kScaleDt);
      digitalWrite(kScaleSck, LOW);
      delayMicroseconds(1);
    }
    portEXIT_CRITICAL(&scaleLock);
    return (int32_t)(raw << 8) >> 8;
  }

  bool saveScale(float factor) override {
    Preferences store;
    if (!store.begin("hmi2", false)) return false;
    const bool ok = store.putFloat("scale", factor) == sizeof factor && store.getFloat("scale", 0) == factor;
    store.end();
    return ok;
  }

  void print(const char *line) override { Serial.println(line); }

 private:
  bool channelsAreOff() {
    uint16_t on;
    return readChannels(on) && !on;
  }
} hal;

Arm arm(hal);

void setupBelt() {
  ledcSetup(0, 5000, 8);
  ledcSetup(1, 5000, 8);
  ledcAttachPin(kBeltForward, 0);
  ledcAttachPin(kBeltReverse, 1);
  hal.beltDuty(0, 0);
}

// Hai kênh đếm ngược dấu nhau. Bản của mentor đặt giống nhau nên xung A và B triệt tiêu, RPM luôn gần 0.
void setupEncoder() {
  for (int i = 0; i < 2; i++) {
    pcnt_config_t config = {};
    config.pulse_gpio_num = i ? kEncoderB : kEncoderA;
    config.ctrl_gpio_num = i ? kEncoderA : kEncoderB;
    config.lctrl_mode = PCNT_MODE_REVERSE;
    config.hctrl_mode = PCNT_MODE_KEEP;
    config.pos_mode = i ? PCNT_COUNT_INC : PCNT_COUNT_DEC;
    config.neg_mode = i ? PCNT_COUNT_DEC : PCNT_COUNT_INC;
    config.counter_h_lim = 32767;
    config.counter_l_lim = -32768;
    config.unit = PCNT_UNIT_0;
    config.channel = i ? PCNT_CHANNEL_1 : PCNT_CHANNEL_0;
    pcnt_unit_config(&config);
  }
  pcnt_counter_pause(PCNT_UNIT_0);
  pcnt_counter_clear(PCNT_UNIT_0);
  pcnt_counter_resume(PCNT_UNIT_0);
}

void setup() {
  // Việc đầu tiên trên I2C là tắt cả 16 kênh: PCA9685 giữ xung cũ khi chỉ ESP32 khởi động lại.
  Wire.begin(kSda, kScl, 400000);
  Wire.setTimeOut(20);
  hal.allOff();
  setupBelt();
  setupEncoder();
  pinMode(kSensor, INPUT_PULLDOWN);  // đứt dây thì đọc LOW, coi như có vật nên băng tải không tự chạy
  digitalWrite(kScaleSck, LOW);
  pinMode(kScaleSck, OUTPUT);
  pinMode(kScaleDt, INPUT_PULLUP);  // chưa cắm cân thì đọc HIGH, không ra số
  Serial.setRxBufferSize(1024);  // phải gọi trước begin()
  Serial.begin(115200);
  Cal stored = {};
  float scaleFactor = 0;
  Preferences store;
  if (store.begin("hmi2", true)) {
    if (store.getBytesLength("cal") == sizeof stored) store.getBytes("cal", &stored, sizeof stored);
    scaleFactor = store.getFloat("scale", 0);
    store.end();
  }
  arm.begin(stored, scaleFactor, millis());
}

void loop() {
  while (Serial.available()) arm.feed((char)Serial.read(), millis());
  arm.tick(millis());
  delay(1);
}
