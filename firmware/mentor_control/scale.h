#ifndef MENTOR_CONTROL_SCALE_H
#define MENTOR_CONTROL_SCALE_H

#include "protocol.h"

namespace mentor {

constexpr uint8_t kHx711Dt = 15;
constexpr uint8_t kHx711Sck = 16;
constexpr uint8_t kHx711Gain = 128;  // Channel A
constexpr double kCountsPerGram = 99.7130;
constexpr uint32_t kSampleLifetimeMs = 2000;
constexpr uint32_t kConversionSilenceMs = 500;
constexpr uint32_t kAcquisitionMs = 3000;
constexpr double kStableGrams = 2.0;

class Scale {
public:
    void clear();
    void startTare(uint32_t now);
    bool startAcquisition(uint32_t now);
    void conversion(int32_t raw, uint32_t now);
    bool silent(uint32_t now) const;
    bool timedOut(uint32_t now) const;
    bool tareValid() const { return tareValid_; }
    bool acquiring() const { return acquiring_; }
    void cancelAcquisition() { acquiring_ = false; }
    bool live(uint32_t now) const;
    double grams() const { return published_; }
    double latestGrams() const { return latest_; }
    bool stable() const { return stable_; }
    void invalidateSample() { publishedValid_ = false; }

private:
    static constexpr size_t kTareReads = 10;
    static constexpr size_t kStableReads = 5;
    double window_[kStableReads] = {};
    size_t count_ = 0;
    size_t next_ = 0;
    int64_t sum_ = 0;
    int32_t lowestTare_ = 0;
    int32_t highestTare_ = 0;
    double offset_ = 0;
    double latest_ = 0;
    double published_ = 0;
    uint32_t started_ = 0;
    uint32_t last_ = 0;
    uint32_t publishedAt_ = 0;
    bool hasConversion_ = false;
    bool taring_ = false;
    bool tareValid_ = false;
    bool acquiring_ = false;
    bool stable_ = false;
    bool publishedValid_ = false;
};

}  // namespace mentor

#endif
