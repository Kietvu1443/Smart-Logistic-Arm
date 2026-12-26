// Logic an toàn của HMI 2.0, không dùng Arduino: test trên PC biên dịch đúng file này.
// Servo, S-curve và băng tải lấy từ robot_teaching_web.ino của mentor (arm_belt_2).
#pragma once
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

constexpr int kJoints = 6;   // tay 1
constexpr int kJoints2 = 4;  // tay 2: đế, vai, khuỷu, kẹp
constexpr int kMaxSteps = 30;
constexpr size_t kLineMax = 900;  // RUN 30 bước dài khoảng 750 ký tự
constexpr uint32_t kSilentMs = 2000;
constexpr uint32_t kFrameMs = 20;
constexpr uint32_t kSensorMs = 80;  // cảm biến IR phải ổn định chừng này mới tính, đổi bằng IR:MS
constexpr uint32_t kCoastMs = 800;  // băng tải còn trôi chừng này sau khi ngắt điện
constexpr uint32_t kWeightSilentMs = 1000;  // HX711 ra số khoảng 100 ms một lần
constexpr float kCountsPerGram = 99.7130f;  // đo ngày 2026-12-11, dùng khi chưa hiệu chỉnh
constexpr float kMinMoveMs = 320.0f;
constexpr float kMaxSpeed[kJoints] = {80, 45, 45, 70, 100, 55};  // độ/giây
constexpr float kMaxSpeed2[kJoints] = {60, 45, 45, 55};  // tay 2: MG996R và kẹp MG90S, chưa đo trên máy thật
constexpr float kSnapSpeed = 300;  // độ/giây, ước lượng để chờ khớp chạy thẳng tới nơi; servo không báo vị trí thật

constexpr int kMaxAngle = 270;  // góc lớn nhất người dùng được đặt cho mọi khớp
constexpr int kPulseLow = 500, kPulseHigh = 2500;  // micro giây, không khớp nào được phát ngoài khoảng này

// pmin..pmax luôn ứng với góc 0..180. Góc trên 180 đi tiếp cùng tỉ lệ, nên góc đã dạy không đổi vị trí.
struct Cal {
  uint16_t version;
  uint16_t pmin[kJoints], pmax[kJoints];  // micro giây
  uint16_t low[kJoints], high[kJoints], home[kJoints];
  uint8_t map[kJoints], inv[kJoints];
  uint8_t done[kJoints];  // 0 chưa cài đặt, 1 đã cài, 2 đã cài và góc lớn là mở kẹp
};

// Bản lưu của phần mềm 2.3 trở về trước: góc chỉ có 8 bit.
struct CalV2 {
  uint16_t version;
  uint16_t pmin[kJoints], pmax[kJoints];
  uint8_t map[kJoints], low[kJoints], high[kJoints], home[kJoints], inv[kJoints];
  uint8_t done[kJoints];
};
static_assert(sizeof(CalV2) != sizeof(Cal), "main.cpp phân biệt hai bản bằng kích thước");

inline Cal upgradeCal(const CalV2 &old) {
  Cal c;
  memset(&c, 0, sizeof c);
  if (old.version != 2) return c;  // version 0: validCal sẽ loại
  c.version = 3;
  for (int i = 0; i < kJoints; i++) {
    c.pmin[i] = old.pmin[i];
    c.pmax[i] = old.pmax[i];
    c.low[i] = old.low[i];
    c.high[i] = old.high[i];
    c.home[i] = old.home[i];
    c.map[i] = old.map[i];
    c.inv[i] = old.inv[i];
    c.done[i] = old.done[i];
  }
  return c;
}

inline Cal defaultCal() {
  Cal c;
  memset(&c, 0, sizeof c);
  c.version = 3;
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

// Tay 2 dùng kênh 0 đến 3. Góc Home chỉ là chỗ bắt đầu, phải cài đặt rồi mới bật cả tay.
inline Cal defaultCal2() {
  Cal c = defaultCal();
  for (int i = 0; i < kJoints2; i++) {
    c.low[i] = i == kJoints2 - 1 ? 70 : 0;
    c.high[i] = i == kJoints2 - 1 ? 105 : 180;
    c.home[i] = 90;
  }
  return c;
}

// Xung ở góc a có nằm trong khoảng cho phép không. Nhân 180 để tính bằng số nguyên.
inline bool safePulse(const Cal &c, int j, int a) {
  const int32_t us180 = c.pmin[j] * 180 + (c.inv[j] ? 180 - a : a) * (c.pmax[j] - c.pmin[j]);
  return us180 >= kPulseLow * 180 && us180 <= kPulseHigh * 180;
}

inline bool validCal(const Cal &c, int joints = kJoints) {
  if (c.version != 3) return false;
  for (int i = 0; i < joints; i++) {
    if (c.map[i] > 15 || c.high[i] > kMaxAngle || c.low[i] >= c.high[i] || c.home[i] < c.low[i] || c.home[i] > c.high[i] ||
        c.pmin[i] < kPulseLow || c.pmax[i] > kPulseHigh || c.pmin[i] >= c.pmax[i] || c.inv[i] > 1 || c.done[i] > 2 ||
        !safePulse(c, i, c.low[i]) || !safePulse(c, i, c.high[i]))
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
  virtual bool irHigh(int n) = 0;                     // mức điện của cảm biến IR thứ n (0, 1), chưa lọc nhiễu
  virtual void irPull(int n, bool up) = 0;            // kéo chân về mức "có vật", để đứt dây thì băng tải không chạy
  virtual bool weightReady() = 0;                     // HX711 có số mới
  virtual int32_t weightRead() = 0;                   // đọc 24 bit, chỉ gọi khi weightReady
  virtual bool saveScale(float factor) = 0;           // ghi NVS rồi đọc lại
  virtual void print(const char *line) = 0;
};

// Cân HX711. Mỗi lần tick đọc nhiều nhất một số đã sẵn sàng, không bao giờ chờ.
class Weigher {
 public:
  const char *health = "starting";  // starting, ok, timeout, stuck, saturated
  bool zeroed = false, zeroing = false, calibrated = false;
  float factor = kCountsPerGram;  // số đếm trên mỗi gam

  void begin(float stored, uint32_t now) {
    calibrated = validFactor(stored);
    if (calibrated) factor = stored;
    lastAt_ = now;
  }

  void tick(Hal &hal, uint32_t now) {
    if (!hal.weightReady()) {
      if (now - lastAt_ >= kWeightSilentMs) fail("timeout");
      return;
    }
    // Vừa đọc xong đã lại sẵn sàng nhiều lần liền: dây DT bị chập xuống GND.
    if (now - lastAt_ >= 5) quick_ = 0;
    else if (quick_ < 5) quick_++;
    lastAt_ = now;
    const int32_t raw = hal.weightRead();
    if (quick_ >= 5) return fail("stuck");
    if (raw == 8388607 || raw == -8388608) return fail("saturated");
    sum_ += raw;
    if (++reads_ < 10) return;
    const int32_t average = sum_ / 10;
    sum_ = reads_ = 0;
    health = "ok";
    if (zeroing) {
      zeroing = false;
      zeroed = true;
      offset_ = average;
    }
    latest_ = window_[next_] = average;
    next_ = (next_ + 1) % kWindow;
    if (count_ < kWindow) count_++;
  }

  bool ok() const { return !strcmp(health, "ok"); }
  bool hasGrams() const { return ok() && zeroed && !zeroing; }
  float grams() const { return (latest_ - offset_) / factor; }

  bool stable() const {  // 5 số trung bình liên tiếp lệch nhau không quá 2 g
    if (!hasGrams() || count_ < kWindow) return false;
    int32_t low = window_[0], high = low;
    for (int32_t v : window_) {
      if (v < low) low = v;
      if (v > high) high = v;
    }
    return high - low <= 2 * fabsf(factor);
  }

  const char *zero() {
    if (!ok()) return "ERR:SCALE_FAULT";
    zeroing = true;
    restart();
    return "OK";
  }

  const char *calibrate(Hal &hal, int grams) {
    if (!ok()) return "ERR:SCALE_FAULT";
    if (!hasGrams()) return "ERR:SCALE_ZERO";
    if (!stable()) return "ERR:SCALE_MOVE";
    float delta = 0;
    for (int32_t v : window_) delta += (float)(v - offset_) / kWindow;
    if (fabsf(delta) < 2000) return "ERR:SCALE_LIGHT";
    const float next = delta / grams;
    if (!validFactor(next)) return "ERR:SCALE_WEIGHT";
    if (!hal.saveScale(next)) return "ERR:SAVE";
    factor = next;
    calibrated = true;
    return "OK";
  }

 private:
  static constexpr int kWindow = 5;
  // Cân 20 kg này cho khoảng 100. Lệch quá xa là gõ nhầm số gam. Số âm là hai dây tín hiệu đảo nhau.
  static bool validFactor(float f) { return fabsf(f) >= 50 && fabsf(f) <= 200; }

  void restart() { sum_ = reads_ = count_ = next_ = 0; }

  void fail(const char *why) {
    health = why;
    zeroing = false;
    restart();
  }

  int32_t window_[kWindow] = {}, sum_ = 0, latest_ = 0, offset_ = 0;
  int reads_ = 0, count_ = 0, next_ = 0, quick_ = 0;
  uint32_t lastAt_ = 0;
};

class Belt {
 public:
  bool running = false, reverse = false;
  enum Goal { kNone, kIr1, kIr2, kBack };
  Goal goal = kNone;      // tự dừng ở đâu; kNone là chạy tay
  const char *why = "";   // vì sao lần chạy gần nhất dừng: IR1, IR2, BACK, TIME, STALL, SILENT, STOP
  int speed = 40;  // %

  void start(uint32_t now) {
    if (running) return;
    running = true;
    // Chờ băng tải dừng hẳn trước khi chạy lại, tránh đảo chiều khi còn quay.
    startAt_ = stoppedOnce_ && now - stoppedAt_ < kCoastMs ? stoppedAt_ + kCoastMs : now;
    why = "";
    duty_ = target_ = 0;
    integral_ = rpm_ = 0;
    rampAt_ = rpmAt_ = now;
    stalling_ = false;
  }

  // Chạy tới đích rồi tự dừng; quá hạn cũng tự dừng. tailMs: chạy lùi thêm chừng này sau khi vật rời IR 1.
  void startTo(Goal to, uint32_t limitMs, uint32_t tailMs, bool atIr1, uint32_t now) {
    reverse = to == kBack;
    start(now);
    goal = to;
    goalAt_ = now;
    limitMs_ = limitMs;
    tailMs_ = tailMs;
    met_ = atIr1;
    leaving_ = false;
  }

  // Gọi mỗi nhịp với hai cảm biến đã lọc nhiễu.
  void watch(Hal &hal, uint32_t now, bool ir1, bool ir2) {
    if (!running || goal == kNone) return;
    if (goal == kBack) {
      if (ir1) {
        met_ = true;
        leaving_ = false;
      } else if (met_ && !leaving_) {
        leaving_ = true;
        leftAt_ = now;
      }
      if (leaving_ && now - leftAt_ >= tailMs_) return stop(hal, now, "BACK");
    } else if (ir2) {  // đi tới IR 1 mà IR 2 thấy vật là IR 1 đã bỏ sót: cũng dừng
      return stop(hal, now, "IR2");
    } else if (goal == kIr1 && ir1) {
      return stop(hal, now, "IR1");
    }
    if (now - goalAt_ >= limitMs_) stop(hal, now, "TIME");
  }

  // Đang chạy hoặc còn trôi: tay máy chưa được động.
  bool turning(uint32_t now) const { return running || (stoppedOnce_ && now - stoppedAt_ < kCoastMs); }

  void stop(Hal &hal, uint32_t now, const char *reason = "STOP") {
    hal.beltDuty(0, 0);
    if (running) {
      stoppedAt_ = now;
      stoppedOnce_ = true;
      why = reason;
      if (goal == kBack) reverse = false;  // lần chạy sau lại đi tới
    }
    running = false;
    goal = kNone;
    duty_ = target_ = rpm_ = 0;
  }

  int rpm() const { return (int)lroundf(rpm_); }
  int duty() const { return (int)duty_; }

  // Trả về false nếu kẹt; khi đó băng tải đã dừng.
  bool tick(Hal &hal, uint32_t now) {
    if (!running || (int32_t)(now - startAt_) < 0) return true;
    const float wanted = speed * 0.6f;  // 100% = 60 vòng/phút
    if (now - rpmAt_ >= 200) {
      // Lấy trị tuyệt đối: chạy lùi cho xung âm nhưng vẫn là cùng một tốc độ.
      rpm_ = fabsf((float)hal.encoderDelta()) / 1320.0f * 60000.0f / (now - rpmAt_);  // 330 xung x4 cạnh
      rpmAt_ = now;
      // Hệ số nhỏ hơn của mentor (1.5 và 0.2 mỗi 100 ms): khi encoder đo đúng, hệ số cũ làm tốc độ dao động.
      const float error = wanted - rpm_;
      integral_ = clamp(integral_ + error, -500, 500);
      const float out = 240.0f * wanted / 100.0f + (0.3f * error + 0.2f * integral_) * 2.55f;
      target_ = wanted <= 0 ? 0 : clamp(out, 0, 240);
    }
    if (now - rampAt_ >= 20) {
      rampAt_ = now;
      duty_ = duty_ < target_ ? fminf(target_, duty_ + 5) : fmaxf(target_, duty_ - 5);
      const uint8_t duty = (uint8_t)duty_;
      hal.beltDuty(reverse ? 0 : duty, reverse ? duty : 0);
    }
    if (duty_ < 50 || rpm_ >= fminf(5, wanted / 2)) {
      stalling_ = false;
    } else if (!stalling_) {
      stalling_ = true;
      stallAt_ = now;
    } else if (now - stallAt_ >= 1500) {
      stop(hal, now, "STALL");
      return false;
    }
    return true;
  }

 private:
  static float clamp(float v, float low, float high) { return v < low ? low : v > high ? high : v; }
  uint32_t startAt_ = 0, stoppedAt_ = 0, rampAt_ = 0, rpmAt_ = 0, stallAt_ = 0;
  float duty_ = 0, target_ = 0, integral_ = 0, rpm_ = 0;
  uint32_t goalAt_ = 0, limitMs_ = 0, tailMs_ = 0, leftAt_ = 0;
  bool stoppedOnce_ = false, stalling_ = false, met_ = false, leaving_ = false;
};

class Arm {
 public:
  // second: tay 2, có 4 khớp và không có băng tải, cảm biến, cân.
  Arm(Hal &hal, bool second = false)
      : hal_(hal), second_(second), joints_(second ? kJoints2 : kJoints), maxSpeed_(second ? kMaxSpeed2 : kMaxSpeed) {}

  // Hai tay biết nhau để mỗi lúc chỉ một tay chạy. Không gọi thì chạy như chỉ có một tay.
  void pair(Arm &other) {
    other_ = &other;
    other.other_ = this;
  }

  // Gọi sau khi main.cpp đã tắt 16 kênh. Không phát xung nào.
  // seen: mạch servo của tay này có trả lời trên bus riêng của nó lúc khởi động.
  void begin(const Cal &stored, float scaleFactor, uint32_t now, bool seen = true) {
    seen_ = seen;
    if (!second_) scale_.begin(scaleFactor, now);
    cal_ = validCal(stored, joints_) ? stored : second_ ? defaultCal2() : defaultCal();
    for (int i = 0; i < joints_; i++) angle_[i] = cal_.home[i];
    lastRx_ = now;
    if (second_) return;
    for (int n = 0; n < 2; n++) setLevel(n, false, now);  // LM393: LOW là có vật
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
    if (!second_) tickStation(now);
    tickMotion(now);
  }

 private:
  void tickStation(uint32_t now) {
    readSensors(now);
    scale_.tick(hal_, now);
    belt_.watch(hal_, now, ir_[0].seen, ir_[1].seen);
    if (!belt_.tick(hal_, now)) hal_.print("EVT:STALL");
  }

  void tickMotion(uint32_t now) {
    if ((moving_ || belt_.running) && now - lastRx_ > kSilentMs) {  // máy tính im lặng: tay giữ tại chỗ, băng tải dừng
      moving_ = false;
      belt_.stop(hal_, now, "SILENT");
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
    for (int i = 0; i < joints_; i++) {
      if (goal_[i] == from_[i]) continue;
      angle_[i] = t >= 1 || !smooth_[i] ? goal_[i] : from_[i] + (goal_[i] - from_[i]) * eased;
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

  Hal &hal_;
  const bool second_;
  const int joints_;
  const float *const maxSpeed_;
  Arm *other_ = nullptr;
  bool seen_ = true;   // mạch servo đã từng trả lời
  bool lost_ = false;  // lần cắt gần nhất không chắc đã tắt
  bool rest_ = false;  // máy tính báo Home là tư thế nghỉ đã dạy
  bool safe_ = false;  // người dùng xác nhận tay đang tắt nằm ở chỗ an toàn
  Cal cal_;
  Belt belt_;
  Weigher scale_;
  bool on_ = false, moving_ = false, live_[kJoints] = {};
  float angle_[kJoints] = {}, from_[kJoints] = {}, goal_[kJoints] = {};
  uint16_t steps_[kMaxSteps][kJoints];
  int step_ = 0, stepCount_ = 0;
  uint32_t lastRx_ = 0, frameAt_ = 0, moveAt_ = 0;
  float moveMs_ = 0;
  bool smooth_[kJoints] = {true, true, true, true, true, true};  // false: phát thẳng góc đích, không nội suy
  int speed_ = 100;                                  // % tốc độ tối đa của từng khớp
  uint32_t pauseMs_ = 500, gapMs_ = 0, waitUntil_ = 0;  // nghỉ giữa các bước của RUN
  bool waiting_ = false;
  struct Eye {
    bool seen, raw, activeHigh;
    uint32_t at;
  } ir_[2] = {};
  int sensorMs_ = kSensorMs;
  char line_[kLineMax + 1], reply_[480];
  size_t length_ = 0;

  // Mức nào là có vật. Đổi xong thì coi như có vật cho tới khi cảm biến báo trống đủ lâu.
  void setLevel(int n, bool activeHigh, uint32_t now) {
    ir_[n] = {true, true, activeHigh, now};
    hal_.irPull(n, activeHigh);
  }

  void readSensors(uint32_t now) {
    for (int n = 0; n < 2; n++) {
      Eye &eye = ir_[n];
      const bool raw = hal_.irHigh(n) == eye.activeHigh;
      if (raw != eye.raw) {
        eye.raw = raw;
        eye.at = now;
      } else if (now - eye.at >= (uint32_t)sensorMs_) {
        eye.seen = raw;
      }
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
    lost_ = !hal_.allOff();
    if (lost_) return false;  // chưa chắc đã tắt thì vẫn báo là đang bật
    seen_ = true;
    on_ = false;
    memset(live_, 0, sizeof live_);
    return true;
  }

  void fault() {
    cut();
    hal_.print(second_ ? "EVT:PCA2" : "EVT:PCA");
  }

  // Cắt để tắt máy. Mạch chưa từng thấy, hoặc người dùng đã xác nhận ngắt nguồn, thì không tính là lỗi.
  bool turnOff() { return cut() || !seen_ || safe_; }

  // Tắt cả hai tay. Luôn thử cả hai: bus này hỏng không cản việc cắt tay kia.
  const char *offAll(uint32_t now) {
    belt_.stop(hal_, now);
    const bool first = turnOff(), second = !other_ || other_->turnOff();
    return !first ? "ERR:PCA" : !second ? "ERR:PCA2" : "OK";
  }

  bool atRest() const {
    if (!on_ || moving_ || !rest_ || lost_) return false;  // mất liên lạc thì không biết tay đang ở đâu
    for (int i = 0; i < joints_; i++)
      if (!live_[i] || lroundf(angle_[i]) != cal_.home[i]) return false;
    return true;
  }

  // Tay này có đang nằm yên ở chỗ không cản tay kia không.
  bool clear() const { return !seen_ || safe_ || atRest(); }

  bool otherMoving() const { return other_ && other_->moving_; }

  const Belt &sharedBelt() const { return second_ && other_ ? other_->belt_ : belt_; }

  void nextStep(uint32_t now) {
    waiting_ = false;
    if (step_ >= stepCount_) {
      moving_ = false;
      return;
    }
    moveMs_ = kMinMoveMs;
    for (int i = 0; i < joints_; i++) {
      from_[i] = angle_[i];
      goal_[i] = steps_[step_][i];
      moveMs_ = fmaxf(moveMs_, fabsf(goal_[i] - from_[i]) * 1000 / (smooth_[i] ? maxSpeed_[i] * speed_ / 100 : kSnapSpeed));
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
    for (int i = 0; i < joints_; i++) steps_[index][i] = (uint16_t)lroundf(angle_[i]);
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
  const char *motionReady(int joint, bool first, uint32_t now) const {
    if (!on_) return "ERR:OFF";
    if (sharedBelt().turning(now)) return "ERR:BELT_ON";  // băng tải và tay máy không bao giờ chạy cùng lúc
    if (moving_ || otherMoving()) return "ERR:BUSY";
    if (other_ && !other_->clear()) return "ERR:OTHER";
    if (joint >= 0) return live_[joint] || first ? nullptr : "ERR:NOT_ON";
    for (int i = 0; i < joints_; i++)
      if (!live_[i]) return "ERR:NOT_ALL";
    return nullptr;
  }

  void handle(char *text, uint32_t now) {
    lastRx_ = now;
    if (other_) other_->lastRx_ = now;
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
    // "A2:<lệnh>" cho tay 2, trả lời cũng có "A2:". "A1:OFF" chỉ tắt tay 1. OFF và STOP không tiền tố là cả hai tay.
    const char *own = after(text, "A2:");
    const char *result;
    if (own) result = other_ ? other_->command(own, now) : "ERR:BADCMD";
    else if (const char *first = after(text, "A1:")) result = command(first, now);
    else if (!strcmp(text, "OFF")) result = offAll(now);
    else result = command(text, now);
    char out[sizeof reply_ + 20];
    if (tagged) snprintf(out, sizeof out, "@%u %s%s", id, own ? "A2:" : "", result);
    else snprintf(out, sizeof out, "%s%s", own ? "A2:" : "", result);
    hal_.print(out);
  }

  const char *command(const char *c, uint32_t now) {
    const char *p;
    if (!strcmp(c, "OFF")) {
      if (!second_) belt_.stop(hal_, now);
      if (other_) other_->moving_ = false;  // tay này sắp rơi khỏi chỗ nghỉ, nên tay kia đứng lại
      return turnOff() ? "OK" : second_ ? "ERR:PCA2" : "ERR:PCA";
    }
    if (!strcmp(c, "STOP")) {  // Dừng: băng tải đứng, cả hai tay giữ tại chỗ. Không cần mạch servo nào trả lời.
      Arm &station = second_ && other_ ? *other_ : *this;
      station.belt_.stop(station.hal_, now);
      moving_ = false;
      if (other_) other_->moving_ = false;
      return "OK";
    }
    if (!strcmp(c, "STATUS")) return status();
    if (!strcmp(c, "REST:0") || !strcmp(c, "REST:1")) {
      rest_ = c[5] == '1';
      return "OK";
    }
    if (!strcmp(c, "SAFE")) {  // người dùng xác nhận: tay này đã tắt và nằm ở chỗ an toàn
      if (on_ && !lost_) return "ERR:ON";
      on_ = false;
      memset(live_, 0, sizeof live_);
      safe_ = true;
      return "OK";
    }
    if (!strcmp(c, "GETCAL")) return calText();
    if (!strcmp(c, "CHANNELS")) return channels();
    if (second_ && (after(c, "HELLO") || after(c, "SCALE") || after(c, "BELT:") || after(c, "IR:"))) return "ERR:BADCMD";
    if (!strcmp(c, "HELLO")) return "HELLO:HMI2:2.7.1";
    if (!strcmp(c, "SCALE")) return scaleText();
    if (!strcmp(c, "SCALE:ZERO")) return scale_.zero();
    if ((p = after(c, "SCALE:CAL:"))) {
      int grams;
      if (!number(p, 0, grams) || grams < 1) return "ERR:BADNUM";
      return moving_ || otherMoving() ? "ERR:BUSY" : scale_.calibrate(hal_, grams);  // ghi flash làm khựng chuyển động
    }
    if (!strcmp(c, "ENABLE")) {
      if (on_) return "OK";
      if (otherMoving()) return "ERR:BUSY";
      if (other_ && !other_->clear()) return "ERR:OTHER";
      if (!hal_.pwmStart()) return "ERR:PCA";
      seen_ = true;
      lost_ = safe_ = false;
      on_ = true;
      return "OK";
    }
    if (!strcmp(c, "HOME")) {
      if (const char *why = motionReady(-1, false, now)) return why;
      memcpy(steps_[0], cal_.home, sizeof steps_[0]);
      startSteps(1, now);
      return "OK";
    }
    if ((p = after(c, "SERVO:"))) return servo(p, now);
    if ((p = after(c, "TEST:"))) return test(p, now);
    if ((p = after(c, "RUN:"))) return run(p, now);
    if ((p = after(c, "SETMAP:"))) return setMap(p);
    if ((p = after(c, "SETCAL:"))) return setCal(p);
    if ((p = after(c, "BELT:"))) return belt(p, now);
    if ((p = after(c, "IR:MS:"))) return setNumber(p, 10, 500, sensorMs_);
    if ((p = after(c, "IR:"))) return irLevel(p, now);
    if ((p = after(c, "SPEED:"))) return setNumber(p, 25, 100, speed_);
    if ((p = after(c, "SMOOTH:"))) return setSmooth(p);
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

  // SMOOTH:s0,..,s5: 1 là nội suy theo SPEED, 0 là chạy thẳng tới góc
  const char *setSmooth(const char *p) {
    int v[kJoints];
    for (int i = 0; i < joints_; i++)
      if (!number(p, i < joints_ - 1 ? ',' : 0, v[i]) || v[i] > 1) return "ERR:BADNUM";
    if (moving_) return "ERR:BUSY";
    for (int i = 0; i < joints_; i++) smooth_[i] = v[i];
    return "OK";
  }

  // SERVO:<khớp>:<góc>[:ON]
  const char *servo(const char *p, uint32_t now) {
    int j, a;
    if (!number(p, ':', j) || j >= joints_) return "ERR:BADNUM";
    const char *tail = strchr(p, ':');
    const bool first = tail && !strcmp(tail, ":ON");
    if (tail && !first) return "ERR:BADCMD";
    if (!number(p, first ? ':' : 0, a)) return "ERR:BADNUM";
    if (!inLimits(j, a)) return "ERR:LIMIT";
    if (const char *why = motionReady(j, first, now)) return why;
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
    if (!number(p, first ? ':' : 0, j) || j >= joints_) return "ERR:BADNUM";
    if (first && strcmp(p, "ON")) return "ERR:BADCMD";
    if (const char *why = motionReady(j, first, now)) return why;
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
    if (const char *why = motionReady(-1, false, now)) return why;
    int count = 0;
    for (;; count++) {
      if (count >= kMaxSteps) return "ERR:BADNUM";
      bool last = false;
      for (int j = 0; j < joints_; j++) {
        int a;
        char end = ',';
        if (j == joints_ - 1) {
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
    if (!validCal(next, joints_)) return "ERR:BADNUM";
    if (otherMoving()) return "ERR:BUSY";
    if (cutFirst && !cut()) return "ERR:PCA";
    if (!hal_.save(next)) {
      hal_.save(cal_);  // trả lại bản cũ, để NVS và RAM giống nhau
      return "ERR:SAVE";
    }
    if (memcmp(cal_.home, next.home, sizeof cal_.home)) rest_ = false;  // Home mới chưa chắc là tư thế nghỉ đã dạy
    cal_ = next;
    return "OK";
  }

  const char *setMap(const char *p) {
    Cal next = cal_;
    for (int i = 0; i < joints_; i++) {
      int channel;
      if (!number(p, i < joints_ - 1 ? ',' : 0, channel) || channel > 15) return "ERR:BADNUM";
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
    if (j >= joints_ || v[1] > kMaxAngle || v[2] > kMaxAngle || v[3] > kMaxAngle || v[6] > 1 || v[7] > 2) return "ERR:BADNUM";
    Cal next = cal_;
    next.low[j] = v[1];
    next.high[j] = v[2];
    next.home[j] = v[3];
    next.pmin[j] = v[4];
    next.pmax[j] = v[5];
    next.inv[j] = v[6];
    next.done[j] = v[7];
    const bool samePulse = next.pmin[j] == cal_.pmin[j] && next.pmax[j] == cal_.pmax[j] && next.inv[j] == cal_.inv[j];
    if (samePulse && validCal(next, joints_)) {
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
      if (moving_ || otherMoving()) return "ERR:BUSY";
      belt_.start(now);
      return "OK";
    }
    // TO:<1|2>:<hạn giây>: đi tới tới khi cảm biến đó thấy vật. BACK:<hạn giây>:<trễ x0,1 giây>: chạy lùi tới khi
    // vật rời IR 1 rồi thêm một đoạn. Bo mạch tự dừng, không chờ máy tính.
    const char *to = after(p, "TO:"), *back = after(p, "BACK:");
    if (to || back) {
      int which = 0, limit, tail = 0;
      if (to && (!number(to, ':', which) || which < 1 || which > 2 || !number(to, 0, limit))) return "ERR:BADNUM";
      if (back && (!number(back, ':', limit) || !number(back, 0, tail) || tail > 100)) return "ERR:BADNUM";
      if (limit < 1 || limit > 60) return "ERR:BADNUM";
      if (belt_.running) return "ERR:BELT_RUN";
      if (moving_ || otherMoving()) return "ERR:BUSY";
      if (to && (ir_[1].seen || (which == 1 && ir_[0].seen))) return "ERR:OBJ";
      belt_.startTo(back ? Belt::kBack : which == 1 ? Belt::kIr1 : Belt::kIr2, limit * 1000, tail * 100, ir_[0].seen, now);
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

  // IR:<1|2>:<mức có vật: 0|1>. Không lưu trên bo mạch: máy tính gửi lại mỗi lần kết nối.
  const char *irLevel(const char *p, uint32_t now) {
    int n, level;
    if (!number(p, ':', n) || n < 1 || n > 2 || !number(p, 0, level) || level > 1) return "ERR:BADNUM";
    if (belt_.running) return "ERR:BELT_RUN";
    setLevel(n - 1, level, now);
    return "OK";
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
    for (int i = 0; i < joints_; i++) n = add(n, "%s%d", i ? "," : "", (int)values[i]);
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
    for (int i = 0; i < joints_; i++) {
      light[i] = !live_[i] ? 0 : moving_ && goal_[i] != from_[i] ? 2 : 1;
      angle[i] = (int)lroundf(angle_[i]);
    }
    size_t n = add(0, "STATUS:{\"on\":%d,\"busy\":%d,", on_, moving_);
    n = addList(n, "j", light);
    n = add(n, ",");
    n = addList(n, "a", angle);
    n = add(n, ",\"run\":[%d,%d],\"rest\":%d,\"safe\":%d", moving_ ? step_ : 0, moving_ ? stepCount_ : 0, rest_, safe_);
    if (second_) {
      add(n, "}");
      return reply_;
    }
    add(n, ",\"two\":%d,\"belt\":{\"run\":%d,\"dir\":\"%s\",\"spd\":%d,\"rpm\":%d,\"duty\":%d,\"goal\":%d,\"why\":\"%s\"},"
           "\"ir\":[%d,%d],\"irraw\":[%d,%d],\"irhigh\":[%d,%d],\"irms\":%d}",
        other_ && other_->seen_, belt_.running, belt_.reverse ? "REV" : "FWD", belt_.speed,
        belt_.rpm(), belt_.duty(), belt_.goal, belt_.why, ir_[0].seen, ir_[1].seen, ir_[0].raw, ir_[1].raw,
        ir_[0].activeHigh, ir_[1].activeHigh, sensorMs_);
    return reply_;
  }

  const char *scaleText() {
    size_t n = add(0, "SCALE:{\"health\":\"%s\",\"zero\":%d,\"zeroing\":%d,\"stable\":%d,\"cal\":%d,\"factor\":%.4f,\"g\":",
                   scale_.health, scale_.zeroed, scale_.zeroing, scale_.stable(), scale_.calibrated, scale_.factor);
    if (scale_.hasGrams()) add(n, "%.1f}", scale_.grams());
    else add(n, "null}");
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
