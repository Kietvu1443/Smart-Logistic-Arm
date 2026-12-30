// Chạy arm_logic.h thật trên PC. Đọc lệnh từ stdin, in kết quả, kết thúc mỗi lượt bằng ".".
//   > dòng UART | t mili giây | fail off|start|pulse|save|read 0|1 | jam 0|1 | ir1 0|1 | ir2 0|1 | boot  (ir là mức điện, 1 là HIGH)
//   scale ok|off|stuck | raw số đếm của HX711 | fail2 ... như fail, cho tay 2
// Tham số "two": có cả hai mạch servo. "only2": chỉ có mạch của tay 2. Không có tham số: chỉ có mạch của tay 1.
// xung của nó in là "P2".
#include <iostream>
#include <memory>
#include <sstream>
#include <string>

#include "arm_logic.h"

struct SimHal : Hal {
  bool second = false, present = true;
  uint32_t now = 0, encoderAt = 0;
  bool failOff = false, failStart = false, failPulse = false, failSave = false, failRead = false;
  uint16_t channels = 0;  // thanh ghi PCA9685: giữ nguyên khi chỉ ESP32 khởi động lại
  bool ir[2] = {true, true};  // LM393: HIGH là trống
  int pull[2] = {-1, -1};
  bool jam = false;  // băng tải kẹt: có công suất nhưng không quay
  Cal nvs = {};
  float nvsScale = 0;
  std::string scale = "ok";
  int32_t raw = 1000;
  uint32_t weighedAt = 0;
  int forward = -1, reverse = -1;
  bool allOff() override {
    if (!present) return false;
    printf("%s%s\n", failOff ? "OFF-FAIL" : "ALLOFF", second ? "2" : "");
    if (!failOff) channels = 0;
    return !failOff;
  }
  bool pwmStart() override { return present && !failStart && allOff(); }
  bool readChannels(uint16_t &on) override {
    on = channels;
    return !failRead;
  }
  bool pulse(uint8_t channel, uint16_t ticks) override {
    printf("P%s %d %d\n", second ? "2" : "", channel, ticks);
    if (!failPulse) channels |= 1 << channel;
    return !failPulse;
  }
  bool save(const Cal &cal) override {
    if (failSave) return false;
    nvs = cal;
    puts(second ? "SAVED2" : "SAVED");
    return true;
  }
  void beltDuty(uint8_t f, uint8_t r) override {
    if (f != forward || r != reverse) printf("B %d %d\n", f, r);
    forward = f;
    reverse = r;
  }
  int32_t encoderDelta() override {
    const float rpm = jam ? 0 : 0.4f * (forward + reverse);
    const float delta = rpm * 1320 / 60000 * (now - encoderAt);
    encoderAt = now;
    return (int32_t)(reverse > 0 ? -delta : delta);
  }
  bool irHigh(int n) override { return ir[n]; }
  void irPull(int n, bool up) override { pull[n] = up; }
  bool weightReady() override { return scale == "stuck" || (scale == "ok" && now - weighedAt >= 100); }
  int32_t weightRead() override {
    weighedAt = now;
    return raw;
  }
  bool saveScale(float factor) override {
    if (!failSave) nvsScale = factor;
    return !failSave;
  }
  void print(const char *line) override { printf("< %s\n", line); }
};

int main(int argc, char **argv) {
  SimHal hal, hal2;
  hal2.second = true;
  const std::string boards = argc > 1 ? argv[1] : "";
  hal.present = boards != "only2";
  hal2.present = boards != "";
  std::unique_ptr<Arm> arm, arm2;
  auto boot = [&] {
    arm.reset(new Arm(hal));
    arm2.reset(new Arm(hal2, true));
    arm->pair(*arm2);
    arm2->begin(hal2.nvs, 0, hal.now, hal2.present && !hal2.failOff);
    arm->begin(hal.nvs, hal.nvsScale, hal.now, hal.present && !hal.failOff);
  };
  boot();
  puts(".");
  fflush(stdout);
  std::string line;
  while (std::getline(std::cin, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    std::istringstream in(line);
    std::string op, what;
    in >> op;
    if (op == ">") {
      for (char c : line.substr(2)) arm->feed(c, hal.now);
      arm->feed('\n', hal.now);
    } else if (op == "t") {
      uint32_t ms;
      in >> ms;
      for (uint32_t i = 0; i < ms; i++) {
        hal.now++;
        arm->tick(hal.now);
        arm2->tick(hal.now);
      }
    } else if (op == "fail" || op == "fail2") {
      bool on;
      SimHal &one = op == "fail2" ? hal2 : hal;
      in >> what >> on;
      (what == "off" ? one.failOff : what == "start" ? one.failStart : what == "pulse" ? one.failPulse : what == "read" ? one.failRead : one.failSave) = on;
    } else if (op == "jam") {
      in >> hal.jam;
    } else if (op == "ir1" || op == "ir2") {
      in >> hal.ir[op == "ir2"];
    } else if (op == "pull") {
      printf("%d %d\n", hal.pull[0], hal.pull[1]);
    } else if (op == "scale") {
      in >> hal.scale;
    } else if (op == "raw") {
      in >> hal.raw;
    } else if (op == "nvs") {  // nạp nguyên bộ cài đặt đọc từ bo thật, dạng hex
      std::string hex;
      in >> hex;
      if (hex.size() != 2 * sizeof hal.nvs) return 1;
      for (size_t i = 0; i < sizeof hal.nvs; i++) ((uint8_t *)&hal.nvs)[i] = (uint8_t)std::stoi(hex.substr(2 * i, 2), nullptr, 16);
    } else if (op == "nvs2") {  // như trên, bản lưu cũ của phần mềm 2.3
      std::string hex;
      in >> hex;
      CalV2 old;
      if (hex.size() != 2 * sizeof old) return 1;
      for (size_t i = 0; i < sizeof old; i++) ((uint8_t *)&old)[i] = (uint8_t)std::stoi(hex.substr(2 * i, 2), nullptr, 16);
      hal.nvs = upgradeCal(old);
    } else if (op == "boot") {
      boot();
    }
    puts(".");
    fflush(stdout);
  }
}
