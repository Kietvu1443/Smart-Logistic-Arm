#ifndef MENTOR_PHYSICAL_TEACHING_H
#define MENTOR_PHYSICAL_TEACHING_H

#include "controller.h"
#include "serial_service.h"

namespace physical_teaching {

constexpr char kBoot[] = "C4:BOOT:INHIBITED\n";
constexpr uint8_t kDefaultSda = 10;
constexpr uint8_t kDefaultScl = 11;
constexpr uint8_t kDefaultPcaAddr = 0x40;
constexpr int kSingleJointMaxDeltaDeg = 15;
constexpr int kCalibrateJ5MaxDeltaDeg = 2;
constexpr uint8_t kGripperJoint = 5;
constexpr uint16_t kPulseUsMinAllowed = 400;
constexpr uint16_t kPulseUsMaxAllowed = 2600;

uint16_t pulseUsToTicks(uint16_t microseconds);

enum class OutputMode { Inhibited, SingleJoint, FullArm, CalibrateJ5 };
enum class Fault { None, Stop, Watchdog, Authority, Timeout, Ingress, Hardware };

struct OutputDriver {
    virtual ~OutputDriver() = default;
    virtual bool probe(uint8_t sda, uint8_t scl, uint8_t address) = 0;
    virtual void inhibitAll() = 0;
    virtual bool writeChannel(uint8_t channel, uint16_t ticks) = 0;
    virtual bool readChannelPwm(uint8_t channel, uint16_t& onTick, uint16_t& offTick, uint8_t& prescale) {
        (void)channel;
        onTick = 0;
        offTick = 4096;
        prescale = 0;
        return false;
    }
};

class PhysicalController {
public:
    PhysicalController(mentor::Authority::TokenProvider tokens,
                       mentor::Controller::Emit emit,
                       void* context,
                       OutputDriver& driver);

    void receive(uint8_t byte, uint32_t now);
    void service(uint32_t now, bool inputDrained = true);

    const mentor::ArmState& arm() const { return arm_; }
    Fault fault() const { return fault_; }
    OutputMode outputMode() const { return outputMode_; }
    OutputMode authMode() const { return authMode_; }
    uint8_t activeJoint() const { return activeJoint_; }
    bool i2cVerified() const { return i2cVerified_; }
    bool mapVerified() const { return mapVerified_; }
    bool poseSeeded() const { return poseSeeded_; }
    bool j5LimitsVerified() const { return j5LimitsVerified_; }
    bool j5PoseVerified() const { return j5PoseVerified_; }
    bool directPwmJ5() const { return directPwmJ5_; }
    uint8_t channel(size_t joint) const { return channels_[joint]; }
    uint16_t pulseTicks(size_t joint) const { return pulses_[joint]; }
    uint16_t minPulseUs(size_t joint) const { return minUs_[joint]; }
    uint16_t maxPulseUs(size_t joint) const { return maxUs_[joint]; }
    uint16_t angleToPulseUs(size_t joint, float angle) const;
    uint16_t angleToPcaTicks(size_t joint, float angle) const;

private:
    void command(const mentor::Frame& frame, uint32_t now);
    void checkWatchdog(uint32_t now);
    void latch(Fault reason);
    void status(uint32_t sequence) const;
    void emitJ5VerifyState() const;
    void send(const char* format, ...) const;
    bool validateSingleJointLegacy(const char* waypoints) const;
    bool validateSingleJointTimed(const char* waypoints) const;
    bool validateSingleJointStep(const uint8_t (&step)[mentor::kJoints]) const;
    bool validateCalibrateJ5Step(const uint8_t (&step)[mentor::kJoints]) const;
    bool parseSingleWaypointLegacy(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const;
    bool parseSingleWaypointTimed(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const;
    bool parseCalibrateJ5Legacy(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const;
    bool parseCalibrateJ5Timed(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const;
    bool applyDirectJ5(uint8_t targetAngle);

    mentor::Framer framer_;
    mentor::Authority authority_;
    mentor::Controller::Emit emit_;
    void* context_;
    OutputDriver& driver_;
    mentor::ArmState arm_{};
    mentor::Trajectory trajectory_;
    uint8_t channels_[mentor::kJoints] = {};
    uint16_t pulses_[mentor::kJoints] = {};
    uint16_t minUs_[mentor::kJoints] = {};
    uint16_t maxUs_[mentor::kJoints] = {};
    Fault fault_ = Fault::None;
    OutputMode authMode_ = OutputMode::Inhibited;
    OutputMode outputMode_ = OutputMode::Inhibited;
    uint8_t activeJoint_ = 0;
    bool i2cVerified_ = false;
    bool mapVerified_ = false;
    bool poseSeeded_ = false;
    bool j5LimitsVerified_ = false;
    bool j5PoseVerified_ = false;
    bool directPwmJ5_ = false;
    bool heartbeatSeen_ = false;
    bool inputBacklogged_ = false;
    uint32_t heartbeatAt_ = 0;
    uint32_t backlogAt_ = 0;
};

template<class Port, class Clock>
void servicePort(PhysicalController& controller, mentor::TxQueue& responses, Port& port, Clock clock) {
    for (size_t budget = 0; budget < mentor::kSerialRxBudget && port.available() > 0; ++budget) {
        const int byte = port.read();
        if (byte < 0) break;
        controller.receive(static_cast<uint8_t>(byte), clock());
    }
    controller.service(clock(), port.available() == 0);
    responses.service(port);
}

}  // namespace physical_teaching

#endif
