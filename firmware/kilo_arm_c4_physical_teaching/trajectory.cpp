#include "controller.h"

#include <math.h>
#include <string.h>

namespace mentor {
namespace {

// Timing and quintic curve adapted from the frozen Mentor
// robot_teaching_web.ino trajectory executor.
constexpr uint32_t kTickMs = 20;
// Commissioning tolerates one nominal interval of service jitter.
constexpr uint32_t kMaxUpdateGapMs = 2 * kTickMs;
constexpr uint32_t kPauseMs = 120;
constexpr uint32_t kMarginMs = 2000;
constexpr uint32_t kLimitMs = 60000;
constexpr float kDegreesPerSecond = 45.0f;
constexpr float kMaxVirtualStep = kDegreesPerSecond * kMaxUpdateGapMs / 1000.0f;
// The timed profile exercises limits in the inhibited simulator. These are not physical ratings.
constexpr float kVirtualAcceleration = 90.0f;
constexpr size_t kTimedPointWidth = 2 * kJoints + 6;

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

bool readBase36(const char*& input, unsigned width, unsigned& result) {
    result = 0;
    while (width--) {
        const char digit = *input++;
        if (digit >= '0' && digit <= '9') result = result * 36 + digit - '0';
        else if (digit >= 'A' && digit <= 'Z') result = result * 36 + digit - 'A' + 10;
        else return false;
    }
    return true;
}

}  // namespace

bool Trajectory::start(ArmState& arm, const char* waypoints, uint32_t now, bool guardUpdates) {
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
        durations_[count_] = (ticks ? ticks : 1) * kTickMs;
        delays_[count_] = kPauseMs;
        total += durations_[count_++] + kPauseMs;
        if (total > kLimitMs) return false;
        if (!*waypoints) break;
        if (*waypoints++ != '|') return false;
    } while (true);

    begin(arm, now, total, guardUpdates);
    return true;
}

bool Trajectory::startTimedVirtual(ArmState& arm, const char* waypoints, uint32_t now) {
    const size_t length = strlen(waypoints);
    if (!arm.poseValid || arm.executing || !length || length % kTimedPointWidth ||
        length / kTimedPointWidth > kWaypoints) return false;
    count_ = length / kTimedPointWidth;
    uint32_t total = kMarginMs;
    for (size_t point = 0; point < count_; ++point) {
        float minimumMs = kTickMs;
        for (size_t joint = 0; joint < kJoints; ++joint) {
            unsigned angle;
            if (!readBase36(waypoints, 2, angle) ||
                angle < arm.config.low[joint] || angle > arm.config.high[joint]) return false;
            const float prior = point ? points_[point - 1][joint] : arm.position[joint];
            const float distance = fabsf(angle - prior);
            // Peaks of the quintic's first and second derivatives on [0, 1].
            minimumMs = fmaxf(minimumMs, 1875.0f * distance / kDegreesPerSecond);
            minimumMs = fmaxf(minimumMs, 1000.0f * sqrtf(5.773503f * distance / kVirtualAcceleration));
            points_[point][joint] = static_cast<uint8_t>(angle);
        }
        unsigned duration, delay;
        if (!readBase36(waypoints, 3, duration) || !readBase36(waypoints, 3, delay) ||
            duration < 100 || duration > 10000 || delay > 10000) return false;
        durations_[point] = static_cast<uint32_t>(ceilf(fmaxf(minimumMs, duration) / kTickMs)) * kTickMs;
        delays_[point] = delay;
        total += durations_[point] + delay + kTickMs;
        if (total > kLimitMs) return false;
    }
    begin(arm, now, total, true);
    return true;
}

void Trajectory::begin(ArmState& arm, uint32_t now, uint32_t total, bool guardUpdates) {
    for (size_t j = 0; j < kJoints; ++j) origin_[j] = arm.position[j];
    point_ = 0;
    started_ = segment_ = lastWrite_ = now;
    deadline_ = total;
    pausing_ = false;
    guardUpdates_ = guardUpdates;
    arm.executing = true;
}

bool Trajectory::missedUpdate(uint32_t now) const {
    return guardUpdates_ && (pausing_ ? now - segment_ > delays_[point_] + kMaxUpdateGapMs
                                     : now - lastWrite_ > kMaxUpdateGapMs);
}

Trajectory::Tick Trajectory::tick(ArmState& arm, uint32_t now) {
    if (now - started_ >= deadline_ || missedUpdate(now)) return Tick::Timeout;
    const uint32_t elapsed = now - segment_;
    if (pausing_) {
        if (elapsed < delays_[point_]) return Tick::Running;
        if (guardUpdates_) deadline_ += elapsed - delays_[point_];
        if (++point_ == count_) {
            arm.executing = false;
            return Tick::Complete;
        }
        for (size_t j = 0; j < kJoints; ++j) origin_[j] = arm.position[j];
        segment_ = now;
        if (guardUpdates_) lastWrite_ = now;
        pausing_ = false;
        return Tick::Running;
    }
    if (now - lastWrite_ < kTickMs) return Tick::Running;
    const bool end = elapsed >= durations_[point_];
    const float t = end ? 1.0f : static_cast<float>(elapsed) / durations_[point_];
    const float blend = t * t * t * (10.0f + t * (-15.0f + 6.0f * t));
    float next[kJoints];
    for (size_t j = 0; j < kJoints; ++j) {
        next[j] = origin_[j] + blend * (points_[point_][j] - origin_[j]);
        if (guardUpdates_ && fabsf(next[j] - arm.position[j]) > kMaxVirtualStep + 0.0001f) {
            return Tick::Timeout;
        }
    }
    for (size_t j = 0; j < kJoints; ++j) arm.position[j] = next[j];
    ++arm.simulatedWrites;
    lastWrite_ = now;
    if (end) {
        if (guardUpdates_) deadline_ += elapsed - durations_[point_];
        segment_ = now;
        pausing_ = true;
    }
    return Tick::Running;
}

}  // namespace mentor
