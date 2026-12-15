#ifndef MENTOR_CONTROL_TRAJECTORY_H
#define MENTOR_CONTROL_TRAJECTORY_H

#include <stddef.h>
#include <stdint.h>

namespace mentor {

constexpr size_t kWaypoints = 30;
constexpr size_t kJoints = 6;
struct ArmState;

class Trajectory {
public:
    enum class Tick { Running, Complete, Timeout };

    bool start(ArmState& arm, const char* waypoints, uint32_t now);
    Tick tick(ArmState& arm, uint32_t now);

private:
    uint8_t points_[kWaypoints][kJoints] = {};
    uint32_t durations_[kWaypoints] = {};
    float origin_[kJoints] = {};
    size_t count_ = 0;
    size_t point_ = 0;
    uint32_t started_ = 0;
    uint32_t segment_ = 0;
    uint32_t lastWrite_ = 0;
    uint32_t deadline_ = 0;
    bool pausing_ = false;
};

}  // namespace mentor

#endif
