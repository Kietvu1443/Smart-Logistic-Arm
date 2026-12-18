#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_PWMServoDriver.h>
#include <esp_arduino_version.h>
#include <esp_system.h>

#include "physical_teaching.h"

namespace {

static_assert(ESP_ARDUINO_VERSION == ESP_ARDUINO_VERSION_VAL(3, 3, 13),
              "Phase 4A requires Arduino-ESP32 3.3.13");

bool newToken(char (&token)[mentor::kTokenLength + 1]) {
    static constexpr char hex[] = "0123456789abcdef";
    uint8_t random[mentor::kTokenLength / 2];
    esp_fill_random(random, sizeof random);
    for (size_t i = 0; i < sizeof random; ++i) {
        token[i * 2] = hex[random[i] >> 4];
        token[i * 2 + 1] = hex[random[i] & 15];
    }
    token[mentor::kTokenLength] = '\0';
    return true;
}

class Esp32Pca9685Driver final : public physical_teaching::OutputDriver {
public:
    bool probe(uint8_t sda, uint8_t scl, uint8_t address) override {
        addr_ = address;
        Wire.begin(sda, scl);
        Wire.setClock(400000);
        Wire.beginTransmission(addr_);
        Wire.write(0x00);
        const bool ok = (Wire.endTransmission() == 0);
        if (ok && pwm_.begin()) {
            pwm_.setOscillatorFrequency(27000000);
            pwm_.setPWMFreq(50);
            delay(100);
            initialized_ = true;
            inhibitAll();
        } else {
            initialized_ = false;
        }
        return initialized_;
    }

    void inhibitAll() override {
        if (!initialized_) return;
        for (uint8_t ch = 0; ch < 16; ++ch) {
            pwm_.setPWM(ch, 0, 4096);
        }
    }

    bool writeChannel(uint8_t channel, uint16_t ticks) override {
        if (!initialized_ || channel >= 16) return false;
        Wire.beginTransmission(addr_);
        if (Wire.endTransmission() != 0) return false;
        pwm_.setPWM(channel, 0, ticks);
        return true;
    }

    bool readChannelPwm(uint8_t channel, uint16_t& onTick, uint16_t& offTick, uint8_t& prescale) override {
        if (!initialized_ || channel >= 16) return false;
        onTick = pwm_.getPWM(channel, false);
        offTick = pwm_.getPWM(channel, true);
        prescale = pwm_.readPrescale();
        return true;
    }

private:
    Adafruit_PWMServoDriver pwm_{physical_teaching::kDefaultPcaAddr};
    uint8_t addr_ = physical_teaching::kDefaultPcaAddr;
    bool initialized_ = false;
};

Esp32Pca9685Driver driver;
mentor::TxQueue responses;
physical_teaching::PhysicalController controller(newToken, mentor::TxQueue::emit, &responses, driver);

}  // namespace

void setup() {
    Serial.setRxBufferSize(mentor::kSerialRxBuffer);
    Serial.begin(115200);
    // Never move to Home or write PWM on startup.
    for (size_t ch = 0; ch < mentor::kJoints; ++ch) {
        const uint16_t loUs = controller.minPulseUs(ch);
        const uint16_t hiUs = controller.maxPulseUs(ch);
        Serial.printf("C4:BOOT:PULSE:CH%u:%u-%uus:%u-%uticks\n",
                      static_cast<unsigned>(ch),
                      static_cast<unsigned>(loUs),
                      static_cast<unsigned>(hiUs),
                      static_cast<unsigned>(physical_teaching::pulseUsToTicks(loUs)),
                      static_cast<unsigned>(physical_teaching::pulseUsToTicks(hiUs)));
    }
    Serial.println("C4:BOOT:WARN:J5 pulse range changed (500-2500us); same angle maps to a different physical position - re-check taught waypoints");
    Serial.println("C4:J5VERIFY:0:0");
    mentor::TxQueue::emit(&responses, physical_teaching::kBoot, sizeof physical_teaching::kBoot - 1);
}

void loop() {
    physical_teaching::servicePort(controller, responses, Serial, millis);
}
