#ifndef MENTOR_CONTROL_TX_QUEUE_H
#define MENTOR_CONTROL_TX_QUEUE_H

#include "protocol.h"

#include <string.h>

namespace mentor {

// Bounded nonblocking egress. Preserve the active frame boundary even when a
// STOP acknowledgement jumps ahead of the pending telemetry.
class TxQueue {
public:
    bool pending() const { return active_.size || count_ || stopPending_; }

    static void emit(void* context, const char* data, size_t size) {
        static_cast<TxQueue*>(context)->enqueue(data, size);
    }

    template<class Writer>
    void service(Writer& writer) {
        if (!active_.size) {
            if (stopPending_) {
                set(active_, "V3:STOPPED\n", 11);
                stopPending_ = false;
            } else if (count_) {
                active_ = pending_[head_];
                head_ = (head_ + 1) % kDepth;
                --count_;
            }
        }
        if (!active_.size) return;
        const int available = writer.availableForWrite();
        if (available <= 0) return;
        size_t size = active_.size - offset_;
        if (size > static_cast<size_t>(available)) size = static_cast<size_t>(available);
        if (size > 64) size = 64;
        const auto written = writer.write(reinterpret_cast<const uint8_t*>(active_.data + offset_), size);
        if (written <= size) offset_ += written;
        if (offset_ == active_.size) {
            active_.size = 0;
            offset_ = 0;
        }
    }

private:
    static constexpr size_t kDepth = 4;
    struct Line {
        char data[kMaxFrame + 1] = {};
        size_t size = 0;
    };

    static void set(Line& line, const char* data, size_t size) {
        memcpy(line.data, data, size);
        line.size = size;
    }

    void enqueue(const char* data, size_t size) {
        if (size == 11 && memcmp(data, "V3:STOPPED\n", 11) == 0) {
            stopPending_ = true;
            count_ = 0;
            if (!offset_) active_.size = 0;
        } else if (size <= kMaxFrame + 1 && count_ < kDepth) {
            set(pending_[(head_ + count_) % kDepth], data, size);
            ++count_;
        }
    }

    Line active_;
    Line pending_[kDepth];
    size_t head_ = 0;
    size_t count_ = 0;
    size_t offset_ = 0;
    bool stopPending_ = false;
};

}  // namespace mentor

#endif
