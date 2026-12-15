#ifndef MENTOR_CONTROL_SERIAL_SERVICE_H
#define MENTOR_CONTROL_SERIAL_SERVICE_H

#include "controller.h"
#include "tx_queue.h"

namespace mentor {

constexpr size_t kSerialRxBuffer = 256;
constexpr size_t kSerialRxBudget = 128;

template<class Port, class Clock>
void serviceSerial(Controller& controller, TxQueue& responses, Port& port, Clock clock) {
    controller.service(clock());
    for (size_t budget = 0; budget < kSerialRxBudget && port.available() > 0; ++budget) {
        const int byte = port.read();
        if (byte < 0) break;
        controller.receive(static_cast<uint8_t>(byte), clock());
    }
    responses.service(port);
}

}  // namespace mentor

#endif
