// HMI 2.0 cho hai tay máy, ESP32-S3. Mỗi tay một mạch PCA9685 0x40 trên bus I2C riêng. Logic an toàn nằm trong arm_logic.h.
#include <Adafruit_PWMServoDriver.h>
#include <Arduino.h>
#include <Preferences.h>
#include <Wire.h>
#include <driver/pcnt.h>
#include <soc/usb_serial_jtag_struct.h>

#include "arm_logic.h"

// constexpr uint8_t kSda = 10, kScl = 11, kPca = 0x40;  // tay 1 trắng
constexpr uint8_t kSda = 8, kScl = 9, kPca = 0x40;  // tay 1 đen
// constexpr uint8_t kSda2 = 8, kScl2 = 9;               // tay 2 trắng
constexpr uint8_t kSda2 = 10, kScl2 = 11;               // tay 2 đen
constexpr uint8_t kBeltForward = 2, kBeltReverse = 4;  // BTS7960 RPWM, LPWM
constexpr uint8_t kEncoderA = 5, kEncoderB = 6;
constexpr uint8_t kIr[2] = {20, 19};  // IR 1 dừng để quét QR, IR 2 dừng ở chỗ gắp. Là chân USB riêng của chip, xem releaseUsbPins()
constexpr uint8_t kScaleDt = 15, kScaleSck = 16;  // HX711, cấp nguồn 3V3
constexpr uint8_t kLed0 = 0x06, kAllLedOffH = 0xFD, kFullOff = 0x10;

portMUX_TYPE scaleLock = portMUX_INITIALIZER_UNLOCKED;

// Bit "full off" của ALL_LED tắt cả 16 kênh. Chỉ ghi một thanh ghi, vì auto-increment còn tắt khi mới cấp nguồn.
bool cutAllChannels(TwoWire &bus) {
  bus.beginTransmission(kPca);
  bus.write(kAllLedOffH);
  bus.write(kFullOff);
  return bus.endTransmission() == 0;
}

struct BoardHal : Hal {
  BoardHal(TwoWire &bus, const char *calKey) : bus_(bus), calKey_(calKey), pwm(kPca, bus) {}

  bool allOff() override {
    for (int attempt = 0; attempt < 3; attempt++)
      if (cutAllChannels(bus_) && channelsAreOff()) return true;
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
      bus_.beginTransmission(kPca);
      bus_.write((uint8_t)(kLed0 + 4 * channel + 3));  // LEDn_OFF_H
      if (bus_.endTransmission() != 0 || bus_.requestFrom(kPca, (uint8_t)1) != 1) return false;
      if (!(bus_.read() & kFullOff)) on |= 1 << channel;
    }
    return true;
  }

  bool pulse(uint8_t channel, uint16_t ticks) override { return pwm.setPWM(channel, 0, ticks) == 0; }

  bool save(const Cal &cal) override {
    Preferences store;
    if (!store.begin("hmi2", false)) return false;
    Cal check;
    const bool ok = store.putBytes(calKey_, &cal, sizeof cal) == sizeof cal &&
                    store.getBytes(calKey_, &check, sizeof check) == sizeof check &&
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

  bool irHigh(int n) override { return digitalRead(kIr[n]) == HIGH; }
  void irPull(int n, bool up) override { pinMode(kIr[n], up ? INPUT_PULLUP : INPUT_PULLDOWN); }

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
  TwoWire &bus_;
  const char *const calKey_;
  Adafruit_PWMServoDriver pwm;

  bool channelsAreOff() {
    uint16_t on;
    return readChannels(on) && !on;
  }
};

BoardHal hal(Wire, "cal"), hal2(Wire1, "cal2x6");  // "cal2" là bản cài của tay 4 khớp cũ: không đọc, không xóa
Arm arm(hal), arm2(hal2, true);

Cal loadCal(Preferences &store, const char *key) {
  Cal cal = {};
  CalV2 old = {};
  const size_t size = store.getBytesLength(key);
  if (size == sizeof cal) store.getBytes(key, &cal, sizeof cal);
  else if (size == sizeof old && store.getBytes(key, &old, sizeof old) == sizeof old) cal = upgradeCal(old);
  return cal;
}

// Chân 19, 20 (D-, D+) mặc định thuộc USB của chip, D+ còn có điện trở kéo lên làm dây đứt đọc thành "trống".
// Trả về làm chân thường: cổng USB riêng của chip không dùng được nữa, chỉ còn cổng UART.
void releaseUsbPins() {
  USB_SERIAL_JTAG.conf0.usb_pad_enable = 0;
  USB_SERIAL_JTAG.conf0.pad_pull_override = 1;
  USB_SERIAL_JTAG.conf0.dp_pullup = 0;
  USB_SERIAL_JTAG.conf0.dp_pulldown = 0;
  USB_SERIAL_JTAG.conf0.dm_pullup = 0;
  USB_SERIAL_JTAG.conf0.dm_pulldown = 0;
}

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
  // Việc đầu tiên trên I2C là tắt cả 16 kênh của hai mạch: PCA9685 giữ xung cũ khi chỉ ESP32 khởi động lại.
  Wire.begin(kSda, kScl, 400000);
  Wire1.begin(kSda2, kScl2, 400000);
  Wire.setTimeOut(20);  // bus hỏng chỉ làm chậm chừng này, không treo việc cắt tay kia
  Wire1.setTimeOut(20);
  const bool seen = hal.allOff(), seen2 = hal2.allOff();
  releaseUsbPins();  // trước khi đặt chân IR làm ngõ vào
  setupBelt();
  setupEncoder();
  digitalWrite(kScaleSck, LOW);
  pinMode(kScaleSck, OUTPUT);
  pinMode(kScaleDt, INPUT_PULLUP);  // chưa cắm cân thì đọc HIGH, không ra số
  Serial.setRxBufferSize(1024);  // phải gọi trước begin()
  Serial.begin(115200);
  Cal stored = {}, stored2 = {};
  float scaleFactor = 0;
  Preferences store;
  if (store.begin("hmi2", true)) {
    stored = loadCal(store, "cal");
    stored2 = loadCal(store, "cal2x6");
    scaleFactor = store.getFloat("scale", 0);
    store.end();
  }
  arm.pair(arm2);
  arm2.begin(stored2, 0, millis(), seen2);
  arm.begin(stored, scaleFactor, millis(), seen);
}

void loop() {
  while (Serial.available()) arm.feed((char)Serial.read(), millis());
  arm.tick(millis());
  arm2.tick(millis());
  delay(1);
}
