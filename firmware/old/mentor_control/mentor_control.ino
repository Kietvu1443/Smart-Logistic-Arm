#include <Arduino.h>
#include <esp_arduino_version.h>
#include <esp_system.h>

#include "serial_service.h"

namespace {

static_assert(ESP_ARDUINO_VERSION == ESP_ARDUINO_VERSION_VAL(3, 3, 13),
              "Phase 3 requires Arduino-ESP32 3.3.13");

bool newToken(char (&token)[mentor::kTokenLength + 1]) {
    static constexpr char hex[] = "0123456789abcdef";
    uint8_t raw[mentor::kTokenLength / 2];
    esp_fill_random(raw, sizeof(raw));
    for (size_t i = 0; i < sizeof(raw); ++i) {
        token[2 * i] = hex[raw[i] >> 4];
        token[2 * i + 1] = hex[raw[i] & 15];
    }
    token[mentor::kTokenLength] = '\0';
    return true;
}

mentor::TxQueue responses;
mentor::Controller controller(mentor::kSimulatedProfiles, newToken, mentor::TxQueue::emit, &responses);

}  // namespace

void setup() {
    Serial.setRxBufferSize(mentor::kSerialRxBuffer);
    Serial.begin(115200);
    mentor::TxQueue::emit(&responses, "BOOT\n", 5);
}

void loop() {
    mentor::serviceSerial(controller, responses, Serial, millis);
}
