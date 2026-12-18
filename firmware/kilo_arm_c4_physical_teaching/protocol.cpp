#include "protocol.h"

#include <string.h>

namespace mentor {
namespace {

bool letter(char value) {
    return (value >= 'A' && value <= 'Z') || (value >= 'a' && value <= 'z');
}

bool digit(char value) {
    return value >= '0' && value <= '9';
}

bool fieldByte(char value) {
    return letter(value) || digit(value) || value == '_' || value == ','
        || value == '|' || value == '.' || value == '-';
}

bool equals(const char* left, const char* right) {
    return strcmp(left, right) == 0;
}

}  // namespace

FrameResult Framer::feed(uint8_t byte, Frame& frame) {
    if (byte != '\n') {
        if (length_ == kMaxFrame + 1 || (byte != '\r' && byte != ':'
                && !fieldByte(static_cast<char>(byte)))) {
            discard_ = true;
        }
        if (!discard_) buffer_[length_++] = static_cast<char>(byte);
        return FrameResult::Waiting;
    }

    size_t size = length_;
    const bool discard = discard_;
    length_ = 0;
    discard_ = false;
    frame = Frame{};
    if (discard) return FrameResult::Malformed;
    if (size && buffer_[size - 1] == '\r') --size;
    if (!size) return FrameResult::Waiting;
    if (size > kMaxFrame) return FrameResult::Malformed;
    buffer_[size] = '\0';
    if (equals(buffer_, "STOP")) return FrameResult::Stop;
    if (strncmp(buffer_, "V3:", 3) != 0) return FrameResult::Malformed;

    frame.verb = buffer_ + 3;
    char* field = buffer_ + 3;
    for (char* pos = field; ; ++pos) {
        const char value = *pos;
        if (value == ':' || value == '\0') {
            if (field == pos) return FrameResult::Malformed;
            if (field != frame.verb) {
                if (frame.count == kMaxFields) return FrameResult::Malformed;
                frame.args[frame.count++] = field;
            }
            *pos = '\0';
            if (!value) return FrameResult::Version3;
            field = pos + 1;
        } else if (field == frame.verb ? (value < 'A' || value > 'Z') : !fieldByte(value)) {
            return FrameResult::Malformed;
        }
    }
}

bool validToken(const char* value) {
    for (size_t i = 0; i < kTokenLength; ++i) {
        if (!digit(value[i]) && !(value[i] >= 'a' && value[i] <= 'f')) return false;
    }
    return value[kTokenLength] == '\0';
}

bool parseSequence(const char* value, uint32_t& result) {
    if (*value < '1' || *value > '9') return false;
    uint32_t number = 0;
    for (; *value; ++value) {
        if (!digit(*value)) return false;
        const auto next = static_cast<uint32_t>(*value - '0');
        if (number > (UINT32_MAX - next) / 10) return false;
        number = number * 10 + next;
    }
    result = number;
    return true;
}

void Authority::invalidate() {
    client_[0] = challenge_[0] = session_[0] = '\0';
    latest_ = 0;
}

AuthorityResult Authority::handle(const Frame& frame, uint32_t& sequence) {
    if (equals(frame.verb, "HELLO")) {
        if (frame.count != 1 || !validToken(frame.args[0])) return AuthorityResult::Rejected;
        invalidate();
        if (!tokens_(challenge_) || !validToken(challenge_)) {
            invalidate();
            return AuthorityResult::Revoked;
        }
        memcpy(client_, frame.args[0], sizeof(client_));
        return AuthorityResult::Challenge;
    }
    if (equals(frame.verb, "SESSION")) {
        if (frame.count != 2 || !challenge_[0] || session_[0]
                || !equals(client_, frame.args[0]) || !equals(challenge_, frame.args[1])) {
            return AuthorityResult::Rejected;
        }
        if (!tokens_(session_) || !validToken(session_) || equals(session_, challenge_)) {
            invalidate();
            return AuthorityResult::Revoked;
        }
        return AuthorityResult::Session;
    }
    if (frame.count < 2 || !session_[0] || !equals(session_, frame.args[0])
            || !parseSequence(frame.args[1], sequence) || sequence <= latest_) {
        return AuthorityResult::Rejected;
    }
    latest_ = sequence;
    return AuthorityResult::Command;
}

}  // namespace mentor
