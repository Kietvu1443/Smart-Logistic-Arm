#include "scale.h"

#include <math.h>

namespace mentor {

void Scale::clear() {
    *this = Scale{};
}

void Scale::startTare(uint32_t now) {
    clear();
    taring_ = true;
    started_ = last_ = now;
}

bool Scale::startAcquisition(uint32_t now) {
    if (!tareValid_ || acquiring_ || live(now)) return false;
    acquiring_ = true;
    stable_ = publishedValid_ = false;
    count_ = next_ = 0;
    started_ = now;
    return true;
}

bool Scale::silent(uint32_t now) const {
    return now - last_ >= kConversionSilenceMs;
}

bool Scale::timedOut(uint32_t now) const {
    return (taring_ || acquiring_) && now - started_ >= kAcquisitionMs;
}

bool Scale::live(uint32_t now) const {
    return publishedValid_ && now - publishedAt_ < kSampleLifetimeMs;
}

void Scale::conversion(int32_t raw, uint32_t now) {
    // Accept at most one ready channel-A conversion in each service opportunity.
    if ((hasConversion_ && now == last_) || raw < -8388608 || raw > 8388607) return;
    last_ = now;
    hasConversion_ = true;
    if (taring_) {
        if (!count_ || raw < lowestTare_) lowestTare_ = raw;
        if (!count_ || raw > highestTare_) highestTare_ = raw;
        sum_ += raw;
        if (++count_ == kTareReads) {
            if ((highestTare_ - lowestTare_) / kCountsPerGram > kStableGrams) {
                count_ = 0;
                sum_ = 0;
                return;
            }
            offset_ = static_cast<double>(sum_) / kTareReads;
            taring_ = false;
            tareValid_ = true;
            count_ = 0;
        }
        return;
    }
    if (!tareValid_) return;
    latest_ = (raw - offset_) / kCountsPerGram;
    window_[next_] = latest_;
    next_ = (next_ + 1) % kStableReads;
    if (count_ < kStableReads) ++count_;
    if (count_ != kStableReads) return;
    double low = window_[0], high = window_[0], sum = 0;
    for (double weight : window_) {
        if (weight < low) low = weight;
        if (weight > high) high = weight;
        sum += weight;
    }
    stable_ = high - low <= kStableGrams;
    if (publishedValid_ && (!stable_ || fabs(latest_ - published_) > kStableGrams)) {
        publishedValid_ = false;
    }
    if (acquiring_ && stable_ && low > kStableGrams) {
        published_ = sum / kStableReads;
        publishedAt_ = now;
        publishedValid_ = true;
        acquiring_ = false;
    }
}

}  // namespace mentor
