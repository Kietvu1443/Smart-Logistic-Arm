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

    bool start(ArmState& arm, const char* waypoints, uint32_t now, bool guardUpdates = false);
    bool startTimedVirtual(ArmState& arm, const char* waypoints, uint32_t now);
    Tick tick(ArmState& arm, uint32_t now);
    bool missedUpdate(uint32_t now) const;
    bool settling() const { return pausing_; }
    size_t currentWaypoint() const { return point_ + 1; }
    size_t waypointCount() const { return count_; }
    uint32_t moveMs() const { return durations_[point_]; }
    uint32_t settleMs() const { return delays_[point_]; }

private:
    void begin(ArmState& arm, uint32_t now, uint32_t total, bool guardUpdates);
    uint8_t points_[kWaypoints][kJoints] = {};
    uint32_t durations_[kWaypoints] = {};
    uint32_t delays_[kWaypoints] = {};
    float origin_[kJoints] = {};
    size_t count_ = 0;
    size_t point_ = 0;
    uint32_t started_ = 0;
    uint32_t segment_ = 0;
    uint32_t lastWrite_ = 0;
    uint32_t deadline_ = 0;
    bool pausing_ = false;
    bool guardUpdates_ = false;
};

}  // namespace mentor

#endif
