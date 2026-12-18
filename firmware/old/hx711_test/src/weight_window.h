#pragma once

#include <stddef.h>
#include <stdint.h>

enum class AutoTareResult { None, Applied, Cancelled };

template <size_t Samples>
class WeightWindow {
 public:
  static_assert(Samples >= 2 && Samples <= 60, "Use 2 to 60 averaged samples");

  void reset() {
    count_ = 0;
    next_ = 0;
    emptyConfirmed_ = false;
  }

  size_t count() const { return count_; }
  bool pending() const { return emptyConfirmed_; }

  bool stable(float countsPerGram, float spanG) const {
    return count_ == Samples && withinSpan(countsPerGram, spanG);
  }

  bool confirmEmpty(long offset, long manualOffset, float countsPerGram,
                    float spanG, float maxAdjustmentG) {
    if (!stable(countsPerGram, spanG) ||
        !nearZero(offset, manualOffset, countsPerGram, maxAdjustmentG)) {
      return false;
    }
    reset();
    emptyConfirmed_ = true;
    return true;
  }

  AutoTareResult add(long raw, float countsPerGram, float spanG,
                     float maxAdjustmentG, long manualOffset, long &offset) {
    readings_[next_] = raw;
    next_ = (next_ + 1) % Samples;
    if (count_ < Samples) ++count_;

    if (!emptyConfirmed_) return AutoTareResult::None;
    if (!withinSpan(countsPerGram, spanG) ||
        !nearZero(offset, manualOffset, countsPerGram, maxAdjustmentG)) {
      emptyConfirmed_ = false;
      return AutoTareResult::Cancelled;
    }
    if (count_ < Samples) return AutoTareResult::None;

    int64_t sum = 0;
    for (size_t i = 0; i < count_; ++i) sum += readings_[i];
    offset = static_cast<long>(sum / static_cast<int64_t>(count_));
    emptyConfirmed_ = false;
    return AutoTareResult::Applied;
  }

 private:
  bool withinSpan(float countsPerGram, float spanG) const {
    long low = readings_[0];
    long high = low;
    for (size_t i = 1; i < count_; ++i) {
      if (readings_[i] < low) low = readings_[i];
      if (readings_[i] > high) high = readings_[i];
    }
    return high - low <= countsPerGram * spanG;
  }

  bool nearZero(long offset, long manualOffset, float countsPerGram,
                float maxAdjustmentG) const {
    const float limit = countsPerGram * maxAdjustmentG;
    for (size_t i = 0; i < count_; ++i) {
      const long change = readings_[i] - offset;
      const long total = readings_[i] - manualOffset;
      if (change < -limit || change > limit || total < -limit || total > limit) return false;
    }
    return true;
  }

  long readings_[Samples] = {};
  size_t count_ = 0;
  size_t next_ = 0;
  bool emptyConfirmed_ = false;
};
