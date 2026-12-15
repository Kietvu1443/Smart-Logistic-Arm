#include "controller.h"

#include <math.h>

namespace mentor {
namespace {

// Timing and quintic curve adapted from the frozen Mentor
// robot_teaching_web.ino trajectory executor.
constexpr uint32_t kTickMs = 20;
constexpr uint32_t kPauseMs = 120;
constexpr uint32_t kMarginMs = 2000;
constexpr uint32_t kLimitMs = 60000;
constexpr float kDegreesPerSecond = 45.0f;

bool readAngle(const char*& input, uint8_t low, uint8_t high, uint8_t& result) {
    unsigned value = 0;
    unsigned digits = 0;
    while (*input >= '0' && *input <= '9') {
        if (++digits > 3) return false;
        value = value * 10 + static_cast<unsigned>(*input++ - '0');
    }
    if (!digits || value < low || value > high) return false;
    result = static_cast<uint8_t>(value);
    return true;
}

}  // namespace

bool Trajectory::start(ArmState& arm, const char* waypoints, uint32_t now) {
    if (!arm.poseValid || arm.executing) return false;
    uint32_t total = kMarginMs;
    count_ = 0;
    do {
        if (count_ == kWaypoints) return false;
        float distance = 0.0f;
        for (size_t j = 0; j < kJoints; ++j) {
            auto& angle = points_[count_][j];
            if (!readAngle(waypoints, arm.config.low[j], arm.config.high[j], angle)) return false;
            if (j + 1 < kJoints && *waypoints++ != ',') return false;
            const float prior = count_ ? points_[count_ - 1][j] : arm.position[j];
            const float delta = fabsf(prior - angle);
            if (delta > distance) distance = delta;
        }
        const auto ticks = static_cast<uint32_t>(ceilf(distance * 1875.0f / (kDegreesPerSecond * kTickMs)));
        durations_[count_++] = (ticks ? ticks : 1) * kTickMs;
        total += durations_[count_ - 1] + kPauseMs;
        if (total > kLimitMs) return false;
        if (!*waypoints) break;
        if (*waypoints++ != '|') return false;
    } while (true);

    for (size_t j = 0; j < kJoints; ++j) origin_[j] = arm.position[j];
    point_ = 0;
    started_ = segment_ = lastWrite_ = now;
    deadline_ = total;
    pausing_ = false;
    arm.executing = true;
    return true;
}

Trajectory::Tick Trajectory::tick(ArmState& arm, uint32_t now) {
    if (now - started_ >= deadline_) return Tick::Timeout;
    const uint32_t elapsed = now - segment_;
    if (pausing_) {
        if (elapsed < kPauseMs) return Tick::Running;
        if (++point_ == count_) {
            arm.executing = false;
            return Tick::Complete;
        }
        for (size_t j = 0; j < kJoints; ++j) origin_[j] = arm.position[j];
        segment_ = now;
        pausing_ = false;
        return Tick::Running;
    }
    if (now - lastWrite_ < kTickMs) return Tick::Running;
    const bool end = elapsed >= durations_[point_];
    const float t = end ? 1.0f : static_cast<float>(elapsed) / durations_[point_];
    const float blend = t * t * t * (10.0f + t * (-15.0f + 6.0f * t));
    for (size_t j = 0; j < kJoints; ++j) {
        arm.position[j] = origin_[j] + blend * (points_[point_][j] - origin_[j]);
    }
    ++arm.simulatedWrites;
    lastWrite_ = now;
    if (end) {
        segment_ = now;
        pausing_ = true;
    }
    return Tick::Running;
}

}  // namespace mentor
