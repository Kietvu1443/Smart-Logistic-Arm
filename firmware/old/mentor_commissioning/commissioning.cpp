#include "commissioning.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

namespace commissioning {
namespace {

// Offline joint limits from Mentor's servo_limits.json. No PCA channel is assigned.
constexpr uint8_t kLow[] = {0, 0, 0, 0, 0, 50};
constexpr uint8_t kHigh[] = {180, 180, 180, 180, 180, 150};
constexpr uint8_t kStart[] = {90, 90, 90, 90, 90, 90};

unsigned roundedAngle(float angle) {
    return static_cast<unsigned>(lroundf(angle));
}

uint16_t nominalPcaTicks(float angle) {
    // Mentor MG995 / MG996R: 1000–2000 us at 50 Hz, 12-bit PCA9685.
    const unsigned microseconds = 1000 + roundedAngle(angle) * 1000 / 180;
    return static_cast<uint16_t>((microseconds * 4096 + 10000) / 20000);
}

const char* faultName(Fault fault) {
    switch (fault) {
        case Fault::Stop: return "STOP";
        case Fault::Watchdog: return "WATCHDOG";
        case Fault::Authority: return "AUTHORITY";
        case Fault::Timeout: return "TIMEOUT";
        case Fault::Ingress: return "INGRESS";
        case Fault::None: return "NONE";
    }
    return "UNKNOWN";
}

}  // namespace

Controller::Controller(mentor::Authority::TokenProvider tokens, mentor::Controller::Emit emit, void* context)
    : authority_(tokens), emit_(emit), context_(context) {
    memcpy(arm_.config.low, kLow, sizeof kLow);
    memcpy(arm_.config.high, kHigh, sizeof kHigh);
    for (size_t joint = 0; joint < mentor::kJoints; ++joint) arm_.position[joint] = kStart[joint];
}

void Controller::send(const char* format, ...) const {
    char line[160];
    va_list args;
    va_start(args, format);
    const int size = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (size > 0 && size < static_cast<int>(sizeof line)) emit_(context_, line, size);
}

void Controller::status(uint32_t sequence) const {
    const char* state = "DISARMED";
    if (fault_ != Fault::None) state = "FAULT";
    else if (arm_.executing) state = "RUNNING";
    else if (arm_.poseValid) state = "READY";
    const char* phase = arm_.executing ? (trajectory_.settling() ? "SETTLING" : "MOVING") : "IDLE";
    send("C4:STATUS:%s:%lu:%s:%s:INHIBITED:%u,%u,%u,%u,%u,%u:%s:%u:%u:%lu:%lu:GUARDED\n",
         authority_.session(), static_cast<unsigned long>(sequence), state, faultName(fault_),
         roundedAngle(arm_.position[0]), roundedAngle(arm_.position[1]), roundedAngle(arm_.position[2]),
         roundedAngle(arm_.position[3]), roundedAngle(arm_.position[4]), roundedAngle(arm_.position[5]), phase,
         arm_.executing ? static_cast<unsigned>(trajectory_.currentWaypoint()) : 0,
         arm_.executing ? static_cast<unsigned>(trajectory_.waypointCount()) : 0,
         arm_.executing ? static_cast<unsigned long>(trajectory_.moveMs()) : 0,
         arm_.executing ? static_cast<unsigned long>(trajectory_.settleMs()) : 0);
}

void Controller::latch(Fault reason) {
    if (fault_ == Fault::None) fault_ = reason;
    arm_.poseValid = arm_.executing = false;
    heartbeatSeen_ = false;
}

void Controller::checkWatchdog(uint32_t now) {
    if (arm_.poseValid && now - heartbeatAt_ >= mentor::kWatchdogMs) {
        latch(Fault::Watchdog);
        authority_.invalidate();
        send("C4:FAULT:WATCHDOG\n");
    }
}

void Controller::receive(uint8_t byte, uint32_t now) {
    checkWatchdog(now);
    mentor::Frame frame;
    const auto result = framer_.feed(byte, frame);
    if (result == mentor::FrameResult::Stop) {
        latch(Fault::Stop);
        authority_.invalidate();
        // The shared TxQueue gives this out-of-band acknowledgment priority.
        send("V3:STOPPED\n");
    } else if (result == mentor::FrameResult::Version3) {
        command(frame, now);
    }
}

void Controller::command(const mentor::Frame& frame, uint32_t now) {
    if (strncmp(frame.verb, "COMM", 4) != 0) return;
    mentor::Frame scoped = frame;
    scoped.verb += 4;
    uint32_t sequence = 0;
    const auto result = authority_.handle(scoped, sequence);
    if (result == mentor::AuthorityResult::Challenge || result == mentor::AuthorityResult::Revoked) {
        if (arm_.poseValid) latch(Fault::Authority);
        heartbeatSeen_ = false;
        if (result == mentor::AuthorityResult::Challenge) {
            send("C4:CHALLENGE:%s:%s\n", authority_.client(), authority_.challenge());
        }
        return;
    }
    if (result == mentor::AuthorityResult::Session) {
        send("C4:SESSION:%s:%s:%s\n", authority_.client(), authority_.challenge(), authority_.session());
        return;
    }
    if (result != mentor::AuthorityResult::Command) return;

    const char* verb = scoped.verb;
    if (strcmp(verb, "HB") == 0 && scoped.count == 2) {
        heartbeatSeen_ = true;
        heartbeatAt_ = now;
        return;
    }
    bool accepted = false;
    if (strcmp(verb, "STATUS") == 0 && scoped.count == 2) {
        accepted = true;
    } else if (strcmp(verb, "RESET") == 0 && scoped.count == 2 && !arm_.poseValid) {
        fault_ = Fault::None;
        heartbeatSeen_ = false;
        accepted = true;
    } else if (strcmp(verb, "ARM") == 0 && scoped.count == 2 && !arm_.poseValid
            && fault_ == Fault::None && heartbeatSeen_ && now - heartbeatAt_ < mentor::kWatchdogMs) {
        arm_.poseValid = true;
        accepted = true;
    } else if (strcmp(verb, "RUNHOLD") == 0 && scoped.count == 3 && fault_ == Fault::None
            && arm_.poseValid && !arm_.executing) {
        accepted = trajectory_.start(arm_, scoped.args[2], now, true);
    } else if (strcmp(verb, "RUNT") == 0 && scoped.count == 3 && fault_ == Fault::None
            && arm_.poseValid && !arm_.executing) {
        accepted = trajectory_.startTimedVirtual(arm_, scoped.args[2], now);
    }
    if (accepted) status(sequence);
    else send("C4:REJECT:%s:%lu\n", authority_.session(), static_cast<unsigned long>(sequence));
}

void Controller::service(uint32_t now, bool inputDrained) {
    checkWatchdog(now);
    if (inputDrained) inputBacklogged_ = false;
    if (!arm_.executing) return;
    if (!inputDrained) {
        // Do not write a trajectory sample ahead of a waiting STOP frame.
        if (!inputBacklogged_) backlogAt_ = now;
        inputBacklogged_ = true;
        if (now - backlogAt_ >= mentor::kWatchdogMs) {
            latch(Fault::Ingress);
            authority_.invalidate();
            send("C4:FAULT:INGRESS\n");
        }
        if (!arm_.executing || !trajectory_.missedUpdate(now)) return;
    }
    const auto writes = arm_.simulatedWrites;
    if (trajectory_.tick(arm_, now) == mentor::Trajectory::Tick::Timeout) {
        latch(Fault::Timeout);
        authority_.invalidate();
        send("C4:FAULT:TIMEOUT\n");
    }
    if (arm_.simulatedWrites != writes) {
        for (size_t joint = 0; joint < mentor::kJoints; ++joint) {
            pulses_[joint] = nominalPcaTicks(arm_.position[joint]);
        }
    }
}

}  // namespace commissioning
