// Logic an toàn của HMI 2.0, không dùng Arduino: test trên PC biên dịch đúng file này.
// Servo, S-curve và băng tải lấy từ robot_teaching_web.ino của mentor (arm_belt_2).
#pragma once
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

constexpr int kJoints = 6;
constexpr int kMaxSteps = 30;
constexpr size_t kLineMax = 900;  // RUN 30 bước dài khoảng 750 ký tự
constexpr uint32_t kSilentMs = 2000;
constexpr uint32_t kFrameMs = 20;
constexpr uint32_t kSensorMs = 80;  // cảm biến vật phải ổn định chừng này mới tính
constexpr float kMinMoveMs = 320.0f;
constexpr float kMaxSpeed[kJoints] = {80, 45, 45, 70, 100, 55};  // độ/giây

struct Cal {
  uint16_t version;
  uint16_t pmin[kJoints], pmax[kJoints];  // micro giây
  uint8_t map[kJoints], low[kJoints], high[kJoints], home[kJoints], inv[kJoints];
  uint8_t done[kJoints];  // 0 chưa cài đặt, 1 đã cài, 2 đã cài và góc lớn là mở kẹp
};

inline Cal defaultCal() {
  Cal c;
  memset(&c, 0, sizeof c);
  c.version = 2;
  const uint8_t home[kJoints] = {95, 90, 180, 54, 82, 90};
  for (int i = 0; i < kJoints; i++) {
    c.pmin[i] = 1000;
    c.pmax[i] = 2000;
    c.map[i] = i;
    c.high[i] = 180;
    c.home[i] = home[i];
  }
  c.low[5] = 70;
  c.high[5] = 105;
  return c;
}

inline bool validCal(const Cal &c) {
  if (c.version != 2) return false;
  for (int i = 0; i < kJoints; i++) {
    if (c.map[i] > 15 || c.high[i] > 180 || c.low[i] >= c.high[i] || c.home[i] < c.low[i] || c.home[i] > c.high[i] ||
        c.pmin[i] < 500 || c.pmax[i] > 2500 || c.pmin[i] >= c.pmax[i] || c.inv[i] > 1 || c.done[i] > 2)
      return false;
    for (int k = 0; k < i; k++)
      if (c.map[k] == c.map[i]) return false;
  }
  return true;
}

// Phần cứng. main.cpp cài thật, test cài giả.
struct Hal {
  virtual bool pwmStart() = 0;                        // tắt 16 kênh, đặt 50 Hz, đọc lại
  virtual bool allOff() = 0;                          // tắt 16 kênh rồi đọc lại thanh ghi
  virtual bool readChannels(uint16_t &on) = 0;        // chỉ đọc thanh ghi: bit = 1 là kênh chưa tắt
  virtual bool pulse(uint8_t channel, uint16_t ticks) = 0;
  virtual bool save(const Cal &cal) = 0;              // ghi NVS rồi đọc lại
  virtual void beltDuty(uint8_t forward, uint8_t reverse) = 0;
  virtual int32_t encoderDelta() = 0;                 // xung từ lần gọi trước
  virtual bool objectSeen() = 0;                      // cảm biến vật, chưa lọc nhiễu; đứt dây cũng là true
  virtual void print(const char *line) = 0;
};

class Belt {
 public:
  bool running = false, reverse = false;
  bool untilObject = false;  // tự dừng khi cảm biến thấy vật
  int speed = 40;  // %

  void start(uint32_t now) {
    if (running) return;
    running = true;
    // Chờ băng tải dừng hẳn trước khi chạy lại, tránh đảo chiều khi còn quay.
    startAt_ = stoppedOnce_ && now - stoppedAt_ < 800 ? stoppedAt_ + 800 : now;
    duty_ = target_ = 0;
    integral_ = rpm_ = 0;
    rampAt_ = rpmAt_ = now;
    stalling_ = false;
  }

  void stop(Hal &hal, uint32_t now) {
    hal.beltDuty(0, 0);
    if (running) {
      stoppedAt_ = now;
      stoppedOnce_ = true;
    }
    running = untilObject = false;
    duty_ = target_ = rpm_ = 0;
  }

  int rpm() const { return (int)lroundf(rpm_); }
  int duty() const { return (int)duty_; }

  // Trả về false nếu kẹt; khi đó băng tải đã dừng.
  bool tick(Hal &hal, uint32_t now) {
    if (!running || (int32_t)(now - startAt_) < 0) return true;
    const float goal = speed * 0.6f;  // 100% = 60 vòng/phút
    if (now - rpmAt_ >= 200) {
      // Lấy trị tuyệt đối: chạy lùi cho xung âm nhưng vẫn là cùng một tốc độ.
      rpm_ = fabsf((float)hal.encoderDelta()) / 1320.0f * 60000.0f / (now - rpmAt_);  // 330 xung x4 cạnh
      rpmAt_ = now;
      // Hệ số nhỏ hơn của mentor (1.5 và 0.2 mỗi 100 ms): khi encoder đo đúng, hệ số cũ làm tốc độ dao động.
      const float error = goal - rpm_;
      integral_ = clamp(integral_ + error, -500, 500);
      const float out = 240.0f * goal / 100.0f + (0.3f * error + 0.2f * integral_) * 2.55f;
      target_ = goal <= 0 ? 0 : clamp(out, 0, 240);
    }
    if (now - rampAt_ >= 20) {
      rampAt_ = now;
      duty_ = duty_ < target_ ? fminf(target_, duty_ + 5) : fmaxf(target_, duty_ - 5);
      const uint8_t duty = (uint8_t)duty_;
      hal.beltDuty(reverse ? 0 : duty, reverse ? duty : 0);
    }
    if (duty_ < 50 || rpm_ >= fminf(5, goal / 2)) {
      stalling_ = false;
    } else if (!stalling_) {
      stalling_ = true;
      stallAt_ = now;
    } else if (now - stallAt_ >= 1500) {
      stop(hal, now);
      return false;
    }
    return true;
  }

 private:
  static float clamp(float v, float low, float high) { return v < low ? low : v > high ? high : v; }
  uint32_t startAt_ = 0, stoppedAt_ = 0, rampAt_ = 0, rpmAt_ = 0, stallAt_ = 0;
  float duty_ = 0, target_ = 0, integral_ = 0, rpm_ = 0;
  bool stoppedOnce_ = false, stalling_ = false;
};

class Arm {
 public:
  Arm(Hal &hal) : hal_(hal) {}

  // Gọi sau khi main.cpp đã tắt 16 kênh. Không phát xung nào.
  void begin(const Cal &stored, uint32_t now) {
    cal_ = validCal(stored) ? stored : defaultCal();
    for (int i = 0; i < kJoints; i++) angle_[i] = cal_.home[i];
    lastRx_ = rawAt_ = now;
    hal_.beltDuty(0, 0);
    hal_.print("EVT:BOOT");
  }

  // Nhận từng byte UART. Dòng quá dài bị bỏ nguyên dòng, không chạy phần đầu của nó.
  void feed(char c, uint32_t now) {
    if (c == '\r') return;
    if (c != '\n') {
      if (length_ < kLineMax) line_[length_] = c;
      if (length_ <= kLineMax) length_++;
      return;
    }
    const size_t n = length_;
    length_ = 0;
    if (n == 0) return;
    if (n > kLineMax) {
      hal_.print("ERR:BADCMD");
      return;
    }
    line_[n] = 0;
    if (memchr(line_, 0, n)) {
      hal_.print("ERR:BADCMD");
      return;
    }
    handle(line_, now);
  }

  void tick(uint32_t now) {
    readSensor(now);
    if (belt_.running && belt_.untilObject && object_) {
      belt_.stop(hal_, now);
      hal_.print("EVT:OBJ");
    }
    if (!belt_.tick(hal_, now)) hal_.print("EVT:STALL");
    if ((moving_ || belt_.running) && now - lastRx_ > kSilentMs) {  // máy tính im lặng: tay giữ tại chỗ, băng tải dừng
      moving_ = false;
      belt_.stop(hal_, now);
      hal_.print("EVT:SILENT");
      return;
    }
    if (!moving_) return;
    if (waiting_) {
      if ((int32_t)(now - waitUntil_) < 0) return;
      nextStep(now);
      return;
    }
    if (now - frameAt_ < kFrameMs) return;
    frameAt_ = now;
    const float t = fminf(1.0f, (now - moveAt_) / moveMs_);
    const float eased = t * t * t * (t * (6 * t - 15) + 10);
    for (int i = 0; i < kJoints; i++) {
      if (goal_[i] == from_[i]) continue;
      angle_[i] = t >= 1 ? goal_[i] : from_[i] + (goal_[i] - from_[i]) * eased;
      if (!write(i)) {
        fault();
        return;
      }
    }
    if (t < 1) return;
    if (gapMs_ && step_ < stepCount_) {
      waiting_ = true;
      waitUntil_ = now + gapMs_;
    } else {
      nextStep(now);
    }
  }

 private:
  Hal &hal_;
  Cal cal_;
  Belt belt_;
  bool on_ = false, moving_ = false, live_[kJoints] = {};
  float angle_[kJoints], from_[kJoints], goal_[kJoints] = {};
  uint8_t steps_[kMaxSteps][kJoints];
  int step_ = 0, stepCount_ = 0;
  uint32_t lastRx_ = 0, frameAt_ = 0, moveAt_ = 0;
  float moveMs_ = 0;
  int speed_ = 100;                                  // % tốc độ tối đa của từng khớp
  uint32_t pauseMs_ = 500, gapMs_ = 0, waitUntil_ = 0;  // nghỉ giữa các bước của RUN
  bool waiting_ = false;
  bool object_ = true, rawObject_ = true;  // coi như có vật cho tới khi cảm biến báo trống
  uint32_t rawAt_ = 0;
  char line_[kLineMax + 1], reply_[420];
  size_t length_ = 0;

  void readSensor(uint32_t now) {
    const bool raw = hal_.objectSeen();
    if (raw != rawObject_) {
      rawObject_ = raw;
      rawAt_ = now;
    } else if (now - rawAt_ >= kSensorMs) {
      object_ = raw;
    }
  }

  // ---------- servo ----------
  bool write(int j) {
    const float a = cal_.inv[j] ? 180 - angle_[j] : angle_[j];
    const float us = cal_.pmin[j] + a * (cal_.pmax[j] - cal_.pmin[j]) / 180.0f;
    return hal_.pulse(cal_.map[j], (uint16_t)lroundf(us * 4096.0f / 20000.0f));
  }

  bool cut() {
    moving_ = false;
    if (!hal_.allOff()) return false;  // chưa chắc đã tắt thì vẫn báo là đang bật
    on_ = false;
    memset(live_, 0, sizeof live_);
    return true;
  }

  void fault() {
    cut();
    hal_.print("EVT:PCA");
  }

  void nextStep(uint32_t now) {
    waiting_ = false;
    if (step_ >= stepCount_) {
      moving_ = false;
      return;
    }
    moveMs_ = kMinMoveMs;
    for (int i = 0; i < kJoints; i++) {
      from_[i] = angle_[i];
      goal_[i] = steps_[step_][i];
      moveMs_ = fmaxf(moveMs_, fabsf(goal_[i] - from_[i]) * 100000 / (kMaxSpeed[i] * speed_));
    }
    step_++;
    moveAt_ = frameAt_ = now;
    moving_ = true;
  }

  void startSteps(int count, uint32_t now, uint32_t gapMs = 0) {
    step_ = 0;
    gapMs_ = gapMs;
    stepCount_ = count;
    nextStep(now);
  }

  // Một khớp tới một góc, các khớp khác đứng yên.
  void singleStep(int index, int joint, int goal) {
    for (int i = 0; i < kJoints; i++) steps_[index][i] = (uint8_t)lroundf(angle_[i]);
    steps_[index][joint] = goal;
  }

  // ---------- đọc lệnh ----------
  // Số nguyên không dấu, tối đa 4 chữ số, phải kết thúc đúng bằng `end`.
  static bool number(const char *&p, char end, int &out) {
    int digits = 0;
    out = 0;
    while (*p >= '0' && *p <= '9' && digits < 5) {
      out = out * 10 + (*p++ - '0');
      digits++;
    }
    if (digits < 1 || digits > 4 || *p != end) return false;
    if (end) p++;
    return true;
  }

  static const char *after(const char *text, const char *prefix) {
    const size_t n = strlen(prefix);
    return strncmp(text, prefix, n) == 0 ? text + n : nullptr;
  }

  bool inLimits(int j, int a) const { return a >= cal_.low[j] && a <= cal_.high[j]; }

  // joint < 0: cần cả 6 khớp.
  const char *motionReady(int joint, bool first) const {
    if (!on_) return "ERR:OFF";
    if (moving_) return "ERR:BUSY";
    if (joint >= 0) return live_[joint] || first ? nullptr : "ERR:NOT_ON";
    for (int i = 0; i < kJoints; i++)
      if (!live_[i]) return "ERR:NOT_ALL";
    return nullptr;
  }

  void handle(char *text, uint32_t now) {
    lastRx_ = now;
    unsigned id = 0;
    bool tagged = false;
    if (*text == '@') {
      char *end;
      id = strtoul(text + 1, &end, 10);
      if (end == text + 1 || *end != ' ') {
        hal_.print("ERR:BADCMD");
        return;
      }
      tagged = true;
      text = end + 1;
    }
    const char *result = command(text, now);
    if (!tagged) {
      hal_.print(result);
      return;
    }
    char out[sizeof reply_ + 16];
    snprintf(out, sizeof out, "@%u %s", id, result);
    hal_.print(out);
  }

  const char *command(const char *c, uint32_t now) {
    const char *p;
    if (!strcmp(c, "OFF")) {
      belt_.stop(hal_, now);
      return cut() ? "OK" : "ERR:PCA";
    }
    if (!strcmp(c, "STOP")) {
      moving_ = false;
      return "OK";
    }
    if (!strcmp(c, "STATUS")) return status();
    if (!strcmp(c, "HELLO")) return "HELLO:HMI2:2.1.1";
    if (!strcmp(c, "GETCAL")) return calText();
    if (!strcmp(c, "CHANNELS")) return channels();
    if (!strcmp(c, "ENABLE")) {
      if (on_) return "OK";
      if (!hal_.pwmStart()) return "ERR:PCA";
      on_ = true;
      return "OK";
    }
    if (!strcmp(c, "HOME")) {
      if (const char *why = motionReady(-1, false)) return why;
      memcpy(steps_[0], cal_.home, kJoints);
      startSteps(1, now);
      return "OK";
    }
    if ((p = after(c, "SERVO:"))) return servo(p, now);
    if ((p = after(c, "TEST:"))) return test(p, now);
    if ((p = after(c, "RUN:"))) return run(p, now);
    if ((p = after(c, "SETMAP:"))) return setMap(p);
    if ((p = after(c, "SETCAL:"))) return setCal(p);
    if ((p = after(c, "BELT:"))) return belt(p, now);
    if ((p = after(c, "SPEED:"))) return setNumber(p, 25, 100, speed_);
    if ((p = after(c, "PAUSE:"))) {
      int ms = 0;
      const char *result = setNumber(p, 0, 3000, ms);
      if (!strcmp(result, "OK")) pauseMs_ = ms;
      return result;
    }
    return "ERR:BADCMD";
  }

  static const char *setNumber(const char *p, int low, int high, int &out) {
    int value;
    if (!number(p, 0, value) || value < low || value > high) return "ERR:BADNUM";
    out = value;
    return "OK";
  }

  // SERVO:<khớp>:<góc>[:ON]
  const char *servo(const char *p, uint32_t now) {
    int j, a;
    if (!number(p, ':', j) || j >= kJoints) return "ERR:BADNUM";
    const char *tail = strchr(p, ':');
    const bool first = tail && !strcmp(tail, ":ON");
    if (tail && !first) return "ERR:BADCMD";
    if (!number(p, first ? ':' : 0, a)) return "ERR:BADNUM";
    if (!inLimits(j, a)) return "ERR:LIMIT";
    if (const char *why = motionReady(j, first)) return why;
    if (!live_[j]) return firstPulse(j, a);
    singleStep(0, j, a);
    startSteps(1, now);
    return "OK";
  }

  // Chưa biết vị trí thật của khớp, nên xung đầu tiên đặt thẳng góc này.
  const char *firstPulse(int j, int a) {
    angle_[j] = a;
    live_[j] = true;
    if (write(j)) return "OK";
    cut();
    return "ERR:PCA";
  }

  // TEST:<khớp>[:ON]: nhích 5 độ rồi về, luôn trong giới hạn
  const char *test(const char *p, uint32_t now) {
    int j;
    const bool first = strchr(p, ':') != nullptr;
    if (!number(p, first ? ':' : 0, j) || j >= kJoints) return "ERR:BADNUM";
    if (first && strcmp(p, "ON")) return "ERR:BADCMD";
    if (const char *why = motionReady(j, first)) return why;
    const int a = (int)lroundf(angle_[j]);
    if (!inLimits(j, a)) return "ERR:LIMIT";
    if (!live_[j]) {
      const char *result = firstPulse(j, a);
      if (strcmp(result, "OK")) return result;
    }
    const int away = a + 5 <= cal_.high[j] ? a + 5 : a - 5 >= cal_.low[j] ? a - 5 : cal_.low[j];
    singleStep(0, j, away);
    singleStep(1, j, a);
    startSteps(2, now);
    return "OK";
  }

  // RUN:a0,..,a5|a0,..,a5: kiểm tra hết mọi bước trước khi chạy bước đầu
  const char *run(const char *p, uint32_t now) {
    if (const char *why = motionReady(-1, false)) return why;
    int count = 0;
    for (;; count++) {
      if (count >= kMaxSteps) return "ERR:BADNUM";
      bool last = false;
      for (int j = 0; j < kJoints; j++) {
        int a;
        char end = ',';
        if (j == kJoints - 1) {
          last = strchr(p, '|') == nullptr;
          end = last ? 0 : '|';
        }
        if (!number(p, end, a)) return "ERR:BADNUM";
        if (!inLimits(j, a)) return "ERR:LIMIT";
        steps_[count][j] = a;
      }
      if (last) break;
    }
    startSteps(count + 1, now, pauseMs_);
    return "OK";
  }

  // ---------- cài đặt: lưu rồi đọc lại; cắt xung trước nếu đổi kênh, xung hoặc chiều ----------
  const char *store(const Cal &next, bool cutFirst) {
    if (!validCal(next)) return "ERR:BADNUM";
    if (cutFirst && !cut()) return "ERR:PCA";
    if (!hal_.save(next)) {
      hal_.save(cal_);  // trả lại bản cũ, để NVS và RAM giống nhau
      return "ERR:SAVE";
    }
    cal_ = next;
    return "OK";
  }

  const char *setMap(const char *p) {
    Cal next = cal_;
    for (int i = 0; i < kJoints; i++) {
      int channel;
      if (!number(p, i < kJoints - 1 ? ',' : 0, channel) || channel > 15) return "ERR:BADNUM";
      for (int k = 0; k < i; k++)
        if (next.map[k] == channel) return "ERR:DUP";
      next.map[i] = channel;
      if (channel != cal_.map[i]) next.done[i] = 0;  // servo khác thì giới hạn cũ không còn đúng
    }
    return store(next, true);
  }

  // SETCAL:khớp:min:max:home:xung_min:xung_max:đảo:đã_cài
  // Chỉ đổi giới hạn, Home, đã_cài thì xung phát ra không đổi, nên không cần cắt.
  const char *setCal(const char *p) {
    int v[8];
    for (int i = 0; i < 8; i++)
      if (!number(p, i < 7 ? ':' : 0, v[i])) return "ERR:BADNUM";
    const int j = v[0];
    if (j >= kJoints || v[1] > 180 || v[2] > 180 || v[3] > 180 || v[6] > 1 || v[7] > 2) return "ERR:BADNUM";
    Cal next = cal_;
    next.low[j] = v[1];
    next.high[j] = v[2];
    next.home[j] = v[3];
    next.pmin[j] = v[4];
    next.pmax[j] = v[5];
    next.inv[j] = v[6];
    next.done[j] = v[7];
    const bool samePulse = next.pmin[j] == cal_.pmin[j] && next.pmax[j] == cal_.pmax[j] && next.inv[j] == cal_.inv[j];
    if (samePulse && validCal(next)) {
      if (moving_) return "ERR:BUSY";
      if (live_[j] && (angle_[j] < next.low[j] || angle_[j] > next.high[j])) return "ERR:LIMIT";
    }
    const char *result = store(next, !samePulse);
    if (!strcmp(result, "OK") && !live_[j]) angle_[j] = next.home[j];
    return result;
  }

  // ---------- băng tải ----------
  const char *belt(const char *p, uint32_t now) {
    if (!strcmp(p, "START")) {
      belt_.start(now);
      return "OK";
    }
    if (!strcmp(p, "START:AUTO")) {  // chạy tới khi cảm biến thấy vật; bo mạch tự dừng, không chờ máy tính
      if (belt_.running) return "ERR:BELT_RUN";
      if (moving_) return "ERR:BUSY";
      if (object_) return "ERR:OBJ";
      belt_.start(now);
      belt_.untilObject = true;
      return "OK";
    }
    if (!strcmp(p, "STOP")) {
      belt_.stop(hal_, now);
      return "OK";
    }
    if (!strcmp(p, "DIR:FWD") || !strcmp(p, "DIR:REV")) {
      if (belt_.running) return "ERR:BELT_RUN";
      belt_.reverse = p[4] == 'R';
      return "OK";
    }
    if (const char *value = after(p, "SPEED:")) {
      int speed;
      if (!number(value, 0, speed) || speed > 100) return "ERR:BADNUM";
      belt_.speed = speed;
      return "OK";
    }
    return "ERR:BADCMD";
  }

  // ---------- trả lời JSON ----------
  size_t add(size_t n, const char *format, ...) {
    va_list args;
    va_start(args, format);
    const int written = vsnprintf(reply_ + n, sizeof reply_ - n, format, args);
    va_end(args);
    return n + written < sizeof reply_ ? n + written : sizeof reply_ - 1;
  }

  template <typename T>
  size_t addList(size_t n, const char *key, const T *values) {
    n = add(n, "\"%s\":[", key);
    for (int i = 0; i < kJoints; i++) n = add(n, "%s%d", i ? "," : "", (int)values[i]);
    return add(n, "]");
  }

  // CHANNELS:<16 chữ số>, kênh 0 trước; 0 là tắt, 1 là chưa tắt. Đọc từ PCA9685, không đổi gì.
  const char *channels() {
    uint16_t on = 0;
    if (!hal_.readChannels(on)) return "ERR:PCA";
    size_t n = add(0, "CHANNELS:");
    for (int i = 0; i < 16; i++) n = add(n, "%d", on >> i & 1);
    return reply_;
  }

  const char *status() {
    int light[kJoints], angle[kJoints];
    for (int i = 0; i < kJoints; i++) {
      light[i] = !live_[i] ? 0 : moving_ && goal_[i] != from_[i] ? 2 : 1;
      angle[i] = (int)lroundf(angle_[i]);
    }
    size_t n = add(0, "STATUS:{\"on\":%d,\"busy\":%d,", on_, moving_);
    n = addList(n, "j", light);
    n = add(n, ",");
    n = addList(n, "a", angle);
    add(n, ",\"run\":[%d,%d],\"belt\":{\"run\":%d,\"dir\":\"%s\",\"spd\":%d,\"rpm\":%d,\"duty\":%d},\"obj\":%d}",
        moving_ ? step_ : 0, moving_ ? stepCount_ : 0, belt_.running, belt_.reverse ? "REV" : "FWD", belt_.speed,
        belt_.rpm(), belt_.duty(), object_);
    return reply_;
  }

  const char *calText() {
    size_t n = add(0, "CAL:{");
    n = addList(n, "map", cal_.map);
    n = addList(add(n, ","), "min", cal_.low);
    n = addList(add(n, ","), "max", cal_.high);
    n = addList(add(n, ","), "home", cal_.home);
    n = addList(add(n, ","), "pmin", cal_.pmin);
    n = addList(add(n, ","), "pmax", cal_.pmax);
    n = addList(add(n, ","), "inv", cal_.inv);
    n = addList(add(n, ","), "done", cal_.done);
    add(n, "}");
    return reply_;
  }
};
