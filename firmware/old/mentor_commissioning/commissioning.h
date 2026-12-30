#ifndef MENTOR_COMMISSIONING_H
#define MENTOR_COMMISSIONING_H

#include "controller.h"
#include "serial_service.h"

#if defined(MENTOR_COMMISSIONING_ENABLE_PHYSICAL_OUTPUTS)
#error "Phase 4A commissioning supports simulated outputs only"
#endif

namespace commissioning {

constexpr char kBoot[] = "C4:BOOT:INHIBITED\n";

enum class Fault { None, Stop, Watchdog, Authority, Timeout, Ingress };

class Controller {
public:
    Controller(mentor::Authority::TokenProvider tokens, mentor::Controller::Emit emit, void* context);
    void receive(uint8_t byte, uint32_t now);
    void service(uint32_t now, bool inputDrained = true);

    const mentor::ArmState& arm() const { return arm_; }
    Fault fault() const { return fault_; }
    uint16_t pulseTicks(size_t joint) const { return pulses_[joint]; }

private:
    void command(const mentor::Frame& frame, uint32_t now);
    void checkWatchdog(uint32_t now);
    void latch(Fault reason);
    void status(uint32_t sequence) const;
    void send(const char* format, ...) const;

    mentor::Framer framer_;
    mentor::Authority authority_;
    mentor::Controller::Emit emit_;
    void* context_;
    mentor::ArmState arm_{};
    mentor::Trajectory trajectory_;
    uint16_t pulses_[mentor::kJoints] = {};
    Fault fault_ = Fault::None;
    bool heartbeatSeen_ = false;
    bool inputBacklogged_ = false;
    uint32_t heartbeatAt_ = 0;
    uint32_t backlogAt_ = 0;
};

template<class Port, class Clock>
void servicePort(Controller& controller, mentor::TxQueue& responses, Port& port, Clock clock) {
    for (size_t budget = 0; budget < mentor::kSerialRxBudget && port.available() > 0; ++budget) {
        const int byte = port.read();
        if (byte < 0) break;
        controller.receive(static_cast<uint8_t>(byte), clock());
    }
    controller.service(clock(), port.available() == 0);
    responses.service(port);
}

}  // namespace commissioning

#endif
