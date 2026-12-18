#include "physical_teaching.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace physical_teaching {
namespace {

// J5 Gripper actual hardware model: MG996R (provisional calibration range 70-105 deg).
constexpr uint8_t kLow[] = {0, 0, 0, 0, 0, 70};
constexpr uint8_t kHigh[] = {180, 180, 180, 180, 180, 105};
constexpr uint8_t kStart[] = {90, 90, 90, 90, 90, 90};
constexpr uint16_t kDefaultMinUs[mentor::kJoints] = {1000, 1000, 1000, 1000, 1000, 500};
constexpr uint16_t kDefaultMaxUs[mentor::kJoints] = {2000, 2000, 2000, 2000, 2000, 2500};
constexpr size_t kTimedPointWidth = 2 * mentor::kJoints + 6;

unsigned roundedAngle(float angle) {
    return static_cast<unsigned>(lroundf(angle));
}

const char* faultName(Fault fault) {
    switch (fault) {
        case Fault::Stop: return "STOP";
        case Fault::Watchdog: return "WATCHDOG";
        case Fault::Authority: return "AUTHORITY";
        case Fault::Timeout: return "TIMEOUT";
        case Fault::Ingress: return "INGRESS";
        case Fault::Hardware: return "HARDWARE";
        case Fault::None: return "NONE";
    }
    return "UNKNOWN";
}

bool parseCsvInts(const char* input, size_t expected, int* out, unsigned maxDigits = 3) {
    if (!input || !*input) return false;
    for (size_t i = 0; i < expected; ++i) {
        if (*input < '0' || *input > '9') return false;
        unsigned value = 0;
        unsigned digits = 0;
        while (*input >= '0' && *input <= '9') {
            if (++digits > maxDigits) return false;
            value = value * 10 + static_cast<unsigned>(*input++ - '0');
        }
        out[i] = static_cast<int>(value);
        if (i + 1 < expected) {
            if (*input++ != ',') return false;
        }
    }
    return *input == '\0';
}

bool readBase36Value(const char*& input, unsigned width, unsigned& result) {
    result = 0;
    while (width--) {
        const char digit = *input++;
        if (digit >= '0' && digit <= '9') result = result * 36 + static_cast<unsigned>(digit - '0');
        else if (digit >= 'A' && digit <= 'Z') result = result * 36 + static_cast<unsigned>(digit - 'A' + 10);
        else return false;
    }
    return true;
}

bool readBase36Pair(const char*& input, uint8_t& result) {
    unsigned value = 0;
    if (!readBase36Value(input, 2, value) || value > 180) return false;
    result = static_cast<uint8_t>(value);
    return true;
}

}  // namespace

uint16_t pulseUsToTicks(uint16_t microseconds) {
    return static_cast<uint16_t>((static_cast<uint32_t>(microseconds) * 4096u + 10000u) / 20000u);
}

PhysicalController::PhysicalController(mentor::Authority::TokenProvider tokens,
                                       mentor::Controller::Emit emit,
                                       void* context,
                                       OutputDriver& driver)
    : authority_(tokens), emit_(emit), context_(context), driver_(driver) {
    memcpy(arm_.config.low, kLow, sizeof kLow);
    memcpy(arm_.config.high, kHigh, sizeof kHigh);
    memcpy(minUs_, kDefaultMinUs, sizeof kDefaultMinUs);
    memcpy(maxUs_, kDefaultMaxUs, sizeof kDefaultMaxUs);
    for (size_t joint = 0; joint < mentor::kJoints; ++joint) arm_.position[joint] = kStart[joint];
}

uint16_t PhysicalController::angleToPulseUs(size_t joint, float angle) const {
    const uint32_t minVal = minUs_[joint];
    const uint32_t maxVal = maxUs_[joint];
    return static_cast<uint16_t>(minVal + roundedAngle(angle) * (maxVal - minVal) / 180u);
}

uint16_t PhysicalController::angleToPcaTicks(size_t joint, float angle) const {
    return pulseUsToTicks(angleToPulseUs(joint, angle));
}

void PhysicalController::send(const char* format, ...) const {
    char line[160];
    va_list args;
    va_start(args, format);
    const int size = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (size > 0 && size < static_cast<int>(sizeof line)) emit_(context_, line, size);
}

void PhysicalController::emitJ5VerifyState() const {
    send("C4:J5VERIFY:%u:%u\n", j5LimitsVerified_ ? 1u : 0u, j5PoseVerified_ ? 1u : 0u);
}

void PhysicalController::status(uint32_t sequence) const {
    const char* state = "DISARMED";
    if (fault_ != Fault::None) state = "FAULT";
    else if (arm_.executing) state = "RUNNING";
    else if (arm_.poseValid) state = "READY";
    const char* phase = arm_.executing ? (trajectory_.settling() ? "SETTLING" : "MOVING") : "IDLE";

    char outputStr[24] = "INHIBITED";
    if (outputMode_ == OutputMode::FullArm) {
        snprintf(outputStr, sizeof outputStr, "PHYSICAL_FULL");
    } else if (outputMode_ == OutputMode::SingleJoint) {
        snprintf(outputStr, sizeof outputStr, "PHYSICAL_SINGLE_%u", static_cast<unsigned>(activeJoint_));
    } else if (outputMode_ == OutputMode::CalibrateJ5) {
        snprintf(outputStr, sizeof outputStr, "PHYSICAL_CALIBRATE_5");
    }

    send("C4:STATUS:%s:%lu:%s:%s:%s:%u,%u,%u,%u,%u,%u:%s:%u:%u:%lu:%lu:GUARDED\n",
         authority_.session(), static_cast<unsigned long>(sequence), state, faultName(fault_), outputStr,
         roundedAngle(arm_.position[0]), roundedAngle(arm_.position[1]), roundedAngle(arm_.position[2]),
         roundedAngle(arm_.position[3]), roundedAngle(arm_.position[4]), roundedAngle(arm_.position[5]), phase,
         arm_.executing ? static_cast<unsigned>(trajectory_.currentWaypoint()) : 0,
         arm_.executing ? static_cast<unsigned>(trajectory_.waypointCount()) : 0,
         arm_.executing ? static_cast<unsigned long>(trajectory_.moveMs()) : 0,
         arm_.executing ? static_cast<unsigned long>(trajectory_.settleMs()) : 0);
}

void PhysicalController::latch(Fault reason) {
    if (fault_ == Fault::None) fault_ = reason;
    arm_.poseValid = arm_.executing = false;
    authMode_ = OutputMode::Inhibited;
    outputMode_ = OutputMode::Inhibited;
    poseSeeded_ = false;
    j5PoseVerified_ = false;
    heartbeatSeen_ = false;
}

void PhysicalController::checkWatchdog(uint32_t now) {
    if (arm_.poseValid && now - heartbeatAt_ >= mentor::kWatchdogMs) {
        latch(Fault::Watchdog);
        authority_.invalidate();
        send("C4:FAULT:WATCHDOG\n");
    }
}

void PhysicalController::receive(uint8_t byte, uint32_t now) {
    checkWatchdog(now);
    mentor::Frame frame;
    const auto result = framer_.feed(byte, frame);
    if (result == mentor::FrameResult::Stop) {
        latch(Fault::Stop);
        authority_.invalidate();
        send("V3:STOPPED\n");
    } else if (result == mentor::FrameResult::Version3) {
        command(frame, now);
    }
}

bool PhysicalController::validateSingleJointStep(const uint8_t (&step)[mentor::kJoints]) const {
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        const int current = static_cast<int>(roundedAngle(arm_.position[j]));
        const int target = static_cast<int>(step[j]);
        if (j != activeJoint_) {
            if (target != current) return false;
        } else {
            if (abs(target - current) > kSingleJointMaxDeltaDeg) return false;
        }
    }
    return true;
}

bool PhysicalController::validateCalibrateJ5Step(const uint8_t (&step)[mentor::kJoints]) const {
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        const int current = static_cast<int>(roundedAngle(arm_.position[j]));
        const int target = static_cast<int>(step[j]);
        if (j != kGripperJoint) {
            if (target != current) return false;
        } else {
            const int delta = abs(target - current);
            if (delta < 1 || delta > kCalibrateJ5MaxDeltaDeg) return false;
        }
    }
    return true;
}

bool PhysicalController::validateSingleJointLegacy(const char* waypoints) const {
    if (!waypoints || !*waypoints) return false;
    const char* cursor = waypoints;
    size_t count = 0;
    while (true) {
        if (count == mentor::kWaypoints) return false;
        uint8_t step[mentor::kJoints] = {};
        for (size_t j = 0; j < mentor::kJoints; ++j) {
            if (*cursor < '0' || *cursor > '9') return false;
            unsigned value = 0;
            unsigned digits = 0;
            while (*cursor >= '0' && *cursor <= '9') {
                if (++digits > 3) return false;
                value = value * 10 + static_cast<unsigned>(*cursor++ - '0');
            }
            if (value > 180) return false;
            step[j] = static_cast<uint8_t>(value);
            if (j + 1 < mentor::kJoints && *cursor++ != ',') return false;
        }
        if (!validateSingleJointStep(step)) return false;
        ++count;
        if (*cursor == '\0') return true;
        if (*cursor++ != '|') return false;
    }
}

bool PhysicalController::validateSingleJointTimed(const char* waypoints) const {
    if (!waypoints || !*waypoints) return false;
    const size_t len = strlen(waypoints);
    if (len % kTimedPointWidth != 0) return false;
    const size_t count = len / kTimedPointWidth;
    if (count == 0 || count > mentor::kWaypoints) return false;
    for (size_t i = 0; i < count; ++i) {
        const char* cursor = waypoints + i * kTimedPointWidth;
        uint8_t step[mentor::kJoints] = {};
        for (size_t j = 0; j < mentor::kJoints; ++j) {
            if (!readBase36Pair(cursor, step[j])) return false;
        }
        if (!validateSingleJointStep(step)) return false;
    }
    return true;
}

bool PhysicalController::parseSingleWaypointLegacy(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const {
    if (!waypoints || !*waypoints || strchr(waypoints, '|') != nullptr) return false;
    int parsed[mentor::kJoints] = {};
    if (!parseCsvInts(waypoints, mentor::kJoints, parsed)) return false;
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        if (parsed[j] < arm_.config.low[j] || parsed[j] > arm_.config.high[j]) return false;
        step[j] = static_cast<uint8_t>(parsed[j]);
    }
    return validateSingleJointStep(step);
}

bool PhysicalController::parseSingleWaypointTimed(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const {
    if (!waypoints || strlen(waypoints) != kTimedPointWidth) return false;
    const char* cursor = waypoints;
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        if (!readBase36Pair(cursor, step[j])) return false;
        if (step[j] < arm_.config.low[j] || step[j] > arm_.config.high[j]) return false;
    }
    unsigned duration = 0;
    unsigned delay = 0;
    if (!readBase36Value(cursor, 3, duration) || !readBase36Value(cursor, 3, delay)) return false;
    if (duration < 100 || duration > 10000 || delay > 10000) return false;
    return validateSingleJointStep(step);
}

bool PhysicalController::parseCalibrateJ5Legacy(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const {
    if (!waypoints || !*waypoints || strchr(waypoints, '|') != nullptr) return false;
    int parsed[mentor::kJoints] = {};
    if (!parseCsvInts(waypoints, mentor::kJoints, parsed)) return false;
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        if (parsed[j] < arm_.config.low[j] || parsed[j] > arm_.config.high[j]) return false;
        step[j] = static_cast<uint8_t>(parsed[j]);
    }
    return validateCalibrateJ5Step(step);
}

bool PhysicalController::parseCalibrateJ5Timed(const char* waypoints, uint8_t (&step)[mentor::kJoints]) const {
    if (!waypoints || strlen(waypoints) != kTimedPointWidth) return false;
    const char* cursor = waypoints;
    for (size_t j = 0; j < mentor::kJoints; ++j) {
        if (!readBase36Pair(cursor, step[j])) return false;
        if (step[j] < arm_.config.low[j] || step[j] > arm_.config.high[j]) return false;
    }
    unsigned duration = 0;
    unsigned delay = 0;
    if (!readBase36Value(cursor, 3, duration) || !readBase36Value(cursor, 3, delay)) return false;
    if (duration < 100 || duration > 10000 || delay > 10000) return false;
    return validateCalibrateJ5Step(step);
}

bool PhysicalController::applyDirectJ5(uint8_t targetAngle) {
    pulses_[kGripperJoint] = angleToPcaTicks(kGripperJoint, static_cast<float>(targetAngle));
    if (!driver_.writeChannel(channels_[kGripperJoint], pulses_[kGripperJoint])) {
        latch(Fault::Hardware);
        authority_.invalidate();
        send("C4:FAULT:HARDWARE\n");
        return false;
    }
    arm_.position[kGripperJoint] = static_cast<float>(targetAngle);
    ++arm_.simulatedWrites;
    return true;
}

void PhysicalController::command(const mentor::Frame& frame, uint32_t now) {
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
    bool emitJ5AfterStatus = false;
    if (strcmp(verb, "STATUS") == 0 && scoped.count == 2) {
        accepted = true;
    } else if (strcmp(verb, "RESET") == 0 && scoped.count == 2 && !arm_.poseValid) {
        fault_ = Fault::None;
        authMode_ = OutputMode::Inhibited;
        outputMode_ = OutputMode::Inhibited;
        j5PoseVerified_ = false;
        heartbeatSeen_ = false;
        accepted = true;
    } else if (strcmp(verb, "INHIBIT") == 0 && scoped.count == 2) {
        authMode_ = OutputMode::Inhibited;
        outputMode_ = OutputMode::Inhibited;
        poseSeeded_ = false;
        j5PoseVerified_ = false;
        arm_.poseValid = arm_.executing = false;
        driver_.inhibitAll();
        emitJ5AfterStatus = true;
        accepted = true;
    } else if (strcmp(verb, "READPWM") == 0 && scoped.count == 3) {
        int ch = -1;
        if (parseCsvInts(scoped.args[2], 1, &ch) && ch >= 0 && ch <= 15) {
            uint16_t onTick = 0;
            uint16_t offTick = 4096;
            uint8_t prescale = 0;
            if (driver_.readChannelPwm(static_cast<uint8_t>(ch), onTick, offTick, prescale)) {
                send("C4:PWM:%d:%u:%u:%u\n", ch, static_cast<unsigned>(onTick),
                     static_cast<unsigned>(offTick), static_cast<unsigned>(prescale));
                accepted = true;
            }
        }
    } else if (strcmp(verb, "PROBE") == 0 && scoped.count == 2 && !arm_.poseValid && fault_ == Fault::None) {
        const bool ok = driver_.probe(kDefaultSda, kDefaultScl, kDefaultPcaAddr);
        i2cVerified_ = ok;
        authMode_ = OutputMode::Inhibited;
        if (ok) driver_.inhibitAll();
        send("C4:PROBE:%s:%u:%u:0x%02x\n", ok ? "OK" : "FAIL",
             static_cast<unsigned>(kDefaultSda), static_cast<unsigned>(kDefaultScl),
             static_cast<unsigned>(kDefaultPcaAddr));
        accepted = true;
    } else if (strcmp(verb, "SETMAP") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None) {
        int parsed[mentor::kJoints] = {};
        if (parseCsvInts(scoped.args[2], mentor::kJoints, parsed)) {
            bool seen[16] = {};
            bool valid = true;
            for (size_t j = 0; j < mentor::kJoints; ++j) {
                if (parsed[j] < 0 || parsed[j] > 15 || seen[parsed[j]]) {
                    valid = false;
                    break;
                }
                seen[parsed[j]] = true;
            }
            if (valid) {
                for (size_t j = 0; j < mentor::kJoints; ++j) channels_[j] = static_cast<uint8_t>(parsed[j]);
                mapVerified_ = true;
                authMode_ = OutputMode::Inhibited;
                j5LimitsVerified_ = false;
                j5PoseVerified_ = false;
                emitJ5AfterStatus = true;
                send("C4:MAP:%u,%u,%u,%u,%u,%u\n",
                     channels_[0], channels_[1], channels_[2], channels_[3], channels_[4], channels_[5]);
                accepted = true;
            }
        }
    } else if (strcmp(verb, "SETLIMITS") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None) {
        int parsed[mentor::kJoints * 2] = {};
        if (parseCsvInts(scoped.args[2], mentor::kJoints * 2, parsed)) {
            bool valid = true;
            for (size_t j = 0; j < mentor::kJoints; ++j) {
                const int lo = parsed[j * 2];
                const int hi = parsed[j * 2 + 1];
                if (lo < 0 || hi > 180 || lo > hi) {
                    valid = false;
                    break;
                }
            }
            if (valid) {
                bool poseStillInBounds = true;
                for (size_t j = 0; j < mentor::kJoints; ++j) {
                    arm_.config.low[j] = static_cast<uint8_t>(parsed[j * 2]);
                    arm_.config.high[j] = static_cast<uint8_t>(parsed[j * 2 + 1]);
                    const int pos = static_cast<int>(roundedAngle(arm_.position[j]));
                    if (pos < arm_.config.low[j] || pos > arm_.config.high[j]) {
                        poseStillInBounds = false;
                    }
                }
                if (!poseStillInBounds) {
                    poseSeeded_ = false;
                }
                // Accepted configuration is distinct from physically verified mechanical limits.
                j5LimitsVerified_ = false;
                j5PoseVerified_ = false;
                authMode_ = OutputMode::Inhibited;
                emitJ5AfterStatus = true;
                accepted = true;
            }
        }
    } else if (strcmp(verb, "SETPULSE") == 0 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None) {
        int parsed[3] = {};
        bool parsedOk = false;
        if (scoped.count == 3) {
            parsedOk = parseCsvInts(scoped.args[2], 3, parsed, 4);
        } else if (scoped.count == 5) {
            parsedOk = parseCsvInts(scoped.args[2], 1, &parsed[0], 4)
                    && parseCsvInts(scoped.args[3], 1, &parsed[1], 4)
                    && parseCsvInts(scoped.args[4], 1, &parsed[2], 4);
        }
        if (parsedOk && parsed[0] >= 0 && parsed[0] < static_cast<int>(mentor::kJoints)
                && parsed[1] >= kPulseUsMinAllowed && parsed[2] <= kPulseUsMaxAllowed
                && parsed[1] < parsed[2]) {
            const size_t ch = static_cast<size_t>(parsed[0]);
            minUs_[ch] = static_cast<uint16_t>(parsed[1]);
            maxUs_[ch] = static_cast<uint16_t>(parsed[2]);
            authMode_ = OutputMode::Inhibited;
            if (ch == kGripperJoint) {
                j5LimitsVerified_ = false;
                j5PoseVerified_ = false;
                emitJ5AfterStatus = true;
            }
            send("C4:PULSE:%d:%u:%u:%u:%u\n",
                 parsed[0],
                 static_cast<unsigned>(minUs_[ch]),
                 static_cast<unsigned>(maxUs_[ch]),
                 static_cast<unsigned>(pulseUsToTicks(minUs_[ch])),
                 static_cast<unsigned>(pulseUsToTicks(maxUs_[ch])));
            accepted = true;
        }
    } else if (strcmp(verb, "SETPOSE") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None) {
        int parsed[mentor::kJoints] = {};
        if (parseCsvInts(scoped.args[2], mentor::kJoints, parsed)) {
            bool valid = true;
            for (size_t j = 0; j < mentor::kJoints; ++j) {
                if (parsed[j] < arm_.config.low[j] || parsed[j] > arm_.config.high[j]) {
                    valid = false;
                    break;
                }
            }
            if (valid) {
                for (size_t j = 0; j < mentor::kJoints; ++j) arm_.position[j] = static_cast<float>(parsed[j]);
                poseSeeded_ = true;
                j5PoseVerified_ = false;
                authMode_ = OutputMode::Inhibited;
                emitJ5AfterStatus = true;
                send("C4:POSE:%d,%d,%d,%d,%d,%d\n",
                     parsed[0], parsed[1], parsed[2], parsed[3], parsed[4], parsed[5]);
                accepted = true;
            }
        }
    } else if (strcmp(verb, "VERIFYGRIPPERLIMITS") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None
            && i2cVerified_ && mapVerified_) {
        int parsed[4] = {};
        if (parseCsvInts(scoped.args[2], 4, parsed, 4)
                && parsed[0] == arm_.config.low[kGripperJoint]
                && parsed[1] == arm_.config.high[kGripperJoint]
                && parsed[2] == static_cast<int>(minUs_[kGripperJoint])
                && parsed[3] == static_cast<int>(maxUs_[kGripperJoint])) {
            j5LimitsVerified_ = true;
            authMode_ = OutputMode::Inhibited;
            emitJ5VerifyState();
            accepted = true;
        }
    } else if (strcmp(verb, "VERIFYGRIPPERPOSE") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None
            && poseSeeded_) {
        int angle = -1;
        if (parseCsvInts(scoped.args[2], 1, &angle)
                && angle == static_cast<int>(roundedAngle(arm_.position[kGripperJoint]))
                && angle >= arm_.config.low[kGripperJoint]
                && angle <= arm_.config.high[kGripperJoint]) {
            j5PoseVerified_ = true;
            authMode_ = OutputMode::Inhibited;
            emitJ5VerifyState();
            accepted = true;
        }
    } else if (strcmp(verb, "AUTH") == 0 && scoped.count == 3 && !arm_.poseValid && fault_ == Fault::None
            && i2cVerified_ && mapVerified_ && poseSeeded_
            && heartbeatSeen_ && now - heartbeatAt_ < mentor::kWatchdogMs) {
        const char* modeArg = scoped.args[2];
        if (strcmp(modeArg, "FULL") == 0 && j5LimitsVerified_ && j5PoseVerified_) {
            authMode_ = OutputMode::FullArm;
            accepted = true;
        } else if (strncmp(modeArg, "SINGLE,", 7) == 0 && modeArg[7] >= '0' && modeArg[7] <= '5' && modeArg[8] == '\0') {
            const uint8_t joint = static_cast<uint8_t>(modeArg[7] - '0');
            if (joint != kGripperJoint || (j5LimitsVerified_ && j5PoseVerified_)) {
                authMode_ = OutputMode::SingleJoint;
                activeJoint_ = joint;
                accepted = true;
            }
        } else if (strcmp(modeArg, "CALIBRATE,5") == 0) {
            authMode_ = OutputMode::CalibrateJ5;
            activeJoint_ = kGripperJoint;
            accepted = true;
        }
    } else if (strcmp(verb, "DIRECTGRIPPER") == 0 && scoped.count == 3 && !arm_.poseValid
            && !arm_.executing && outputMode_ == OutputMode::Inhibited && fault_ == Fault::None) {
        const char* modeArg = scoped.args[2];
        if (strcmp(modeArg, "ON") == 0 || strcmp(modeArg, "1") == 0) {
            directPwmJ5_ = true;
            authMode_ = OutputMode::Inhibited;
            send("C4:DIRECTGRIPPER:ON\n");
            accepted = true;
        } else if (strcmp(modeArg, "OFF") == 0 || strcmp(modeArg, "0") == 0) {
            directPwmJ5_ = false;
            authMode_ = OutputMode::Inhibited;
            send("C4:DIRECTGRIPPER:OFF\n");
            accepted = true;
        }
    } else if (strcmp(verb, "ARM") == 0 && scoped.count == 2 && !arm_.poseValid
            && fault_ == Fault::None && heartbeatSeen_ && now - heartbeatAt_ < mentor::kWatchdogMs) {
        const bool requiresJ5Verified =
            (authMode_ == OutputMode::FullArm) ||
            (authMode_ == OutputMode::SingleJoint && activeJoint_ == kGripperJoint);
        if (requiresJ5Verified && (!i2cVerified_ || !mapVerified_ || !poseSeeded_ || !j5LimitsVerified_ || !j5PoseVerified_)) {
            accepted = false;
        } else if (authMode_ == OutputMode::CalibrateJ5 && (!i2cVerified_ || !mapVerified_ || !poseSeeded_)) {
            accepted = false;
        } else {
            arm_.poseValid = true;
            outputMode_ = authMode_;
            accepted = true;
        }
    } else if (strcmp(verb, "RUNHOLD") == 0 && scoped.count == 3 && fault_ == Fault::None
            && arm_.poseValid && !arm_.executing) {
        if (outputMode_ == OutputMode::CalibrateJ5) {
            uint8_t step[mentor::kJoints] = {};
            if (parseCalibrateJ5Legacy(scoped.args[2], step)) {
                if (directPwmJ5_) {
                    if (!applyDirectJ5(step[kGripperJoint])) return;
                    accepted = true;
                } else {
                    accepted = trajectory_.start(arm_, scoped.args[2], now, true);
                }
            }
        } else if (directPwmJ5_ && outputMode_ == OutputMode::SingleJoint
                && activeJoint_ == kGripperJoint && strchr(scoped.args[2], '|') == nullptr) {
            uint8_t step[mentor::kJoints] = {};
            if (parseSingleWaypointLegacy(scoped.args[2], step)) {
                if (!applyDirectJ5(step[kGripperJoint])) return;
                accepted = true;
            }
        } else if (outputMode_ != OutputMode::SingleJoint || validateSingleJointLegacy(scoped.args[2])) {
            accepted = trajectory_.start(arm_, scoped.args[2], now, true);
        }
    } else if (strcmp(verb, "RUNT") == 0 && scoped.count == 3 && fault_ == Fault::None
            && arm_.poseValid && !arm_.executing) {
        if (outputMode_ == OutputMode::CalibrateJ5) {
            uint8_t step[mentor::kJoints] = {};
            if (parseCalibrateJ5Timed(scoped.args[2], step)) {
                if (directPwmJ5_) {
                    if (!applyDirectJ5(step[kGripperJoint])) return;
                    accepted = true;
                } else {
                    accepted = trajectory_.startTimedVirtual(arm_, scoped.args[2], now);
                }
            }
        } else if (directPwmJ5_ && outputMode_ == OutputMode::SingleJoint
                && activeJoint_ == kGripperJoint && strlen(scoped.args[2]) == kTimedPointWidth) {
            uint8_t step[mentor::kJoints] = {};
            if (parseSingleWaypointTimed(scoped.args[2], step)) {
                if (!applyDirectJ5(step[kGripperJoint])) return;
                accepted = true;
            }
        } else if (outputMode_ != OutputMode::SingleJoint || validateSingleJointTimed(scoped.args[2])) {
            accepted = trajectory_.startTimedVirtual(arm_, scoped.args[2], now);
        }
    }

    if (accepted) {
        status(sequence);
        if (emitJ5AfterStatus) emitJ5VerifyState();
    } else {
        send("C4:REJECT:%s:%lu\n", authority_.session(), static_cast<unsigned long>(sequence));
    }
}

void PhysicalController::service(uint32_t now, bool inputDrained) {
    checkWatchdog(now);
    if (inputDrained) inputBacklogged_ = false;
    if (!arm_.executing) return;
    if (!inputDrained) {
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
        return;
    }
    if (arm_.simulatedWrites != writes) {
        for (size_t joint = 0; joint < mentor::kJoints; ++joint) {
            pulses_[joint] = angleToPcaTicks(joint, arm_.position[joint]);
        }
        bool ok = true;
        if (outputMode_ == OutputMode::SingleJoint) {
            ok = driver_.writeChannel(channels_[activeJoint_], pulses_[activeJoint_]);
        } else if (outputMode_ == OutputMode::CalibrateJ5) {
            ok = driver_.writeChannel(channels_[kGripperJoint], pulses_[kGripperJoint]);
        } else if (outputMode_ == OutputMode::FullArm) {
            for (size_t joint = 0; joint < mentor::kJoints; ++joint) {
                if (!driver_.writeChannel(channels_[joint], pulses_[joint])) {
                    ok = false;
                    break;
                }
            }
        }
        if (!ok) {
            latch(Fault::Hardware);
            authority_.invalidate();
            send("C4:FAULT:HARDWARE\n");
        }
    }
}

}  // namespace physical_teaching
