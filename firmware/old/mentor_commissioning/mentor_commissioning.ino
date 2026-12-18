#include <Arduino.h>
#include <esp_arduino_version.h>
#include <esp_system.h>

#include "commissioning.h"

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

mentor::TxQueue responses;
commissioning::Controller controller(newToken, mentor::TxQueue::emit, &responses);

}  // namespace

void setup() {
    Serial.setRxBufferSize(mentor::kSerialRxBuffer);
    Serial.begin(115200);
    mentor::TxQueue::emit(&responses, commissioning::kBoot, sizeof commissioning::kBoot - 1);
}

void loop() {
    commissioning::servicePort(controller, responses, Serial, millis);
}
