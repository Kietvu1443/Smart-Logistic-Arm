#ifndef MENTOR_CONTROL_PROTOCOL_H
#define MENTOR_CONTROL_PROTOCOL_H

#include <stddef.h>
#include <stdint.h>

namespace mentor {

constexpr size_t kMaxFrame = 600;
constexpr size_t kTokenLength = 32;
constexpr size_t kMaxFields = 14;

enum class FrameResult { Waiting, Malformed, Stop, Version3 };

struct Frame {
    const char* verb = nullptr;
    const char* args[kMaxFields] = {};
    size_t count = 0;
};

// Frame pointers remain valid until the next byte is fed.
class Framer {
public:
    FrameResult feed(uint8_t byte, Frame& frame);

private:
    char buffer_[kMaxFrame + 2] = {};
    size_t length_ = 0;
    bool discard_ = false;
};

bool validToken(const char* value);
bool parseSequence(const char* value, uint32_t& result);

enum class AuthorityResult { Rejected, Revoked, Challenge, Session, Command };

// Entropy is injected. A provider must generate a fresh 32-digit lowercase
// hexadecimal token or report failure. The caller handles authority loss on HELLO.
class Authority {
public:
    using TokenProvider = bool (*)(char (&token)[kTokenLength + 1]);
    explicit Authority(TokenProvider tokens) : tokens_(tokens) {}

    AuthorityResult handle(const Frame& frame, uint32_t& sequence);
    void invalidate();
    const char* client() const { return client_; }
    const char* challenge() const { return challenge_; }
    const char* session() const { return session_; }

private:
    TokenProvider tokens_;
    char client_[kTokenLength + 1] = {};
    char challenge_[kTokenLength + 1] = {};
    char session_[kTokenLength + 1] = {};
    uint32_t latest_ = 0;
};

}  // namespace mentor

#endif
