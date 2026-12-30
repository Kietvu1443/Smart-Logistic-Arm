#include "commissioning.h"

#include <assert.h>
#include <chrono>
#include <cstdio>
#include <cmath>
#include <condition_variable>
#include <deque>
#include <iostream>
#include <mutex>
#include <random>
#include <string>
#include <thread>

#ifdef _WIN32
#include <windows.h>
#endif

#ifdef NDEBUG
#error "Commissioning checks require active assertions"
#endif

namespace {

const std::string client(32, 'a');

bool token(char (&value)[mentor::kTokenLength + 1]) {
    static unsigned next = 0;
    return std::snprintf(value, sizeof value, "%032x", ++next) == mentor::kTokenLength;
}

void append(void* out, const char* line, size_t size) {
    static_cast<std::string*>(out)->append(line, size);
}

template<class Controller>
void feed(Controller& control, const std::string& input, uint32_t now) {
    for (unsigned char byte : input) control.receive(byte, now);
}

struct Fixture {
    std::string out;
    commissioning::Controller control{token, append, &out};
    std::string session;
    unsigned sequence = 0;

    void send(const std::string& line, uint32_t now) { feed(control, line + '\n', now); }

    void connect(uint32_t now = 0) {
        out.clear();
        send("V3:COMMHELLO:" + client, now);
        assert(out.find("C4:CHALLENGE:" + client + ":") == 0);
        const auto challenge = out.substr(out.size() - 33, 32);
        out.clear();
        send("V3:COMMSESSION:" + client + ":" + challenge, now);
        assert(out.find("C4:SESSION:" + client + ":" + challenge + ":") == 0);
        session = out.substr(out.size() - 33, 32);
        sequence = 0;
    }

    void command(const std::string& verb, uint32_t now, const std::string& payload = "") {
        send("V3:COMM" + verb + ":" + session + ":" + std::to_string(++sequence) + payload, now);
    }

    void arm(uint32_t now = 0) {
        command("HB", now);
        command("ARM", now);
        assert(control.arm().poseValid);
    }
};

const std::string motion = ":91,92,93,94,95,96|96,95,94,93,92,91";

void checkMotion() {
    Fixture f;
    f.connect();
    f.command("ARM", 0);
    assert(!f.control.arm().poseValid);
    f.arm();
    f.command("RUNHOLD", 1, ":91,92,93,94,95,49");
    f.command("RUNHOLD", 1, ":91,92,93,94,95");
    f.command("BELT", 1, ":FORWARD");
    f.command("RUN", 1, motion);
    assert(!f.control.arm().executing && !f.control.arm().simulatedWrites);
    f.command("RUNHOLD", 2, motion);
    assert(f.control.arm().executing);
    f.out.clear();
    f.command("RUNHOLD", 3, ":10,10,10,10,10,50");
    f.command("RESET", 4);
    f.send("RUNHOLD:10,10,10,10,10,50", 5);
    f.send("V3:COMMHB:" + f.session + ":3", 6);
    assert(f.out.find("C4:REJECT:") == 0);
    for (uint32_t now = 22; now <= 942; now += 20) f.control.service(now);
    assert(!f.control.arm().executing && f.control.arm().position[0] == 96);
    assert(f.control.arm().position[5] == 91 && f.control.pulseTicks(0) == 314);
    f.command("STATUS", 949);
    assert(f.out.find(":READY:NONE:INHIBITED:96,95,94,93,92,91:IDLE:0:0:0:0:GUARDED\n") != std::string::npos);
}

std::string packed(unsigned value, size_t width) {
    const char digits[] = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    std::string encoded(width, '0');
    while (width) {
        encoded[--width] = digits[value % 36];
        value /= 36;
    }
    assert(!value);
    return encoded;
}

std::string timedPoint(unsigned base, unsigned grip, unsigned duration, unsigned settle) {
    const auto middle = packed(90, 2);
    return packed(base, 2) + middle + middle + middle + middle + packed(grip, 2)
           + packed(duration, 3) + packed(settle, 3);
}

void checkTimedMotion(bool trace = false) {
    Fixture f;
    f.connect();
    f.arm();
    f.command("RUNT", 0, ":" + timedPoint(140, 50, 99, 500));
    f.command("RUNT", 0, ":" + timedPoint(140, 49, 100, 500));
    assert(!f.control.arm().executing);
    f.command("RUNT", 0, ":" + timedPoint(140, 50, 100, 500) + timedPoint(140, 70, 100, 0));
    assert(f.control.arm().executing);
    assert(f.out.find(":MOVING:1:2:2100:500") != std::string::npos);
    const auto oldSession = f.session;
    float previousBase = 90, previousGrip = 90, previousBaseSpeed = 0, previousGripSpeed = 0;
    if (trace) std::puts("time_ms,base_deg,gripper_deg");
    for (uint32_t now = 20; now <= (trace ? 3760u : 2700u); now += 20) {
        if (now % 400 == 0) f.command("HB", now);
        if (now == 160 || now == 180 || now == 200) {
            f.out.clear();
            f.command("RUNT", now, ":" + timedPoint(20, 110, 100, 0));
            assert(f.out.find("C4:REJECT:") == 0);
        }
        f.control.service(now);
        const float base = f.control.arm().position[0];
        const float grip = f.control.arm().position[5];
        const float baseSpeed = (base - previousBase) / 0.02f;
        const float gripSpeed = (grip - previousGrip) / 0.02f;
        assert(std::fabs(baseSpeed) <= 45.01f && std::fabs(gripSpeed) <= 45.01f);
        assert(std::fabs(baseSpeed - previousBaseSpeed) / 0.02f <= 90.1f);
        assert(std::fabs(gripSpeed - previousGripSpeed) / 0.02f <= 90.1f);
        if (now < 2100) assert(std::fabs((base - 90) / 50 - (90 - grip) / 40) < 0.0001f);
        if (now == 2100) {
            assert(base == 140 && grip == 50);
            f.out.clear();
            f.command("STATUS", now);
            assert(f.out.find(":SETTLING:1:2:2100:500") != std::string::npos);
        }
        if (now >= 2100 && now <= 2600) assert(grip == 50);
        if (now == 2600) {
            f.out.clear();
            f.command("STATUS", now);
            assert(f.out.find(":MOVING:2:2:1140:0") != std::string::npos);
        }
        if (now == 2620) assert(grip > 50 && grip < 51);
        if (trace) std::printf("%lu,%.6f,%.6f\n", static_cast<unsigned long>(now), base, grip);
        previousBase = base;
        previousGrip = grip;
        previousBaseSpeed = baseSpeed;
        previousGripSpeed = gripSpeed;
    }
    if (trace) {
        assert(!f.control.arm().executing && f.control.arm().position[0] == 140 && f.control.arm().position[5] == 70);
        return;
    }
    f.send("STOP", 2701);
    const auto writes = f.control.arm().simulatedWrites;
    f.control.service(2720);
    assert(f.control.fault() == commissioning::Fault::Stop && f.control.arm().simulatedWrites == writes);
    f.connect(2800);
    f.command("RESET", 2800);
    f.arm(2801);
    f.send("V3:COMMRUNT:" + oldSession + ":499:" + timedPoint(80, 90, 500, 0), 2802);
    assert(!f.control.arm().executing && f.control.arm().simulatedWrites == writes);
    f.command("RUNT", 2803, ":" + timedPoint(140, 70, 1250, 500));
    for (uint32_t now = 2823; now <= 4083; now += 20) {
        if ((now - 2803) % 400 == 0) f.command("HB", now);
        f.control.service(now);
    }
    f.out.clear();
    f.command("STATUS", 4083);
    assert(f.out.find(":SETTLING:1:1:1260:500") != std::string::npos);
    f.send("STOP", 4084);
    const auto settledWrites = f.control.arm().simulatedWrites;
    f.control.service(4600);
    assert(f.control.fault() == commissioning::Fault::Stop && !f.control.arm().executing);
    assert(f.control.arm().simulatedWrites == settledWrites);
}

void checkHomeMotion(bool trace = false) {
    Fixture f;
    f.connect();
    f.arm();
    const unsigned home[] = {95, 90, 180, 54, 82, 50};
    std::string packet = ":";
    for (auto angle : home) packet += packed(angle, 2);
    packet += packed(1000, 3) + packed(120, 3);
    f.command("RUNT", 0, packet);
    assert(f.control.arm().executing);
    if (trace) std::puts("time_ms,base_deg,shoulder_deg,elbow_deg,wrist_deg,tool_deg,gripper_deg,phase");
    float previous[mentor::kJoints] = {90, 90, 90, 90, 90, 90};
    float previousSpeed[mentor::kJoints] = {};
    for (uint32_t now = 0; now <= 3880; now += 20) {
        if (now % 400 == 0) f.command("HB", now);
        f.control.service(now);
        const auto& arm = f.control.arm();
        const auto progress = (arm.position[2] - 90) / 90;
        if (trace) std::printf("%lu", static_cast<unsigned long>(now));
        for (size_t j = 0; j < mentor::kJoints; ++j) {
            const auto delta = arm.position[j] - previous[j];
            const auto speed = delta / 0.02f;
            assert(std::fabs(speed) <= 45.01f);
            assert(std::fabs(speed - previousSpeed[j]) / 0.02f <= 90.1f);
            assert(std::fabs(arm.position[j] - (90 + progress * (static_cast<float>(home[j]) - 90))) < 0.0001f);
            previous[j] = arm.position[j];
            previousSpeed[j] = speed;
            if (now >= 3760) assert(arm.position[j] == home[j]);
            if (trace) std::printf(",%.6f", arm.position[j]);
        }
        if (trace) std::printf(",%s\n", !arm.executing ? "IDLE" : now >= 3760 ? "SETTLING" : "MOVING");
    }
    assert(!f.control.arm().executing && f.control.fault() == commissioning::Fault::None);
}

void checkLegacyScenario() {
    Fixture f;
    f.connect();
    f.arm();
    std::string waypoints;
    assert(std::getline(std::cin, waypoints));
    f.command("RUNHOLD", 0, ":" + waypoints);
    assert(f.control.arm().executing);
    uint32_t now = 0;
    for (; f.control.arm().executing && now < 60000; now += 20) {
        if (now % 400 == 0) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing && f.control.fault() == commissioning::Fault::None);
    f.out.clear();
    f.command("STATUS", now);
    std::cout << f.out;
}

void checkDelayedSamples(bool trace = false) {
    Fixture f;
    f.connect();
    f.arm();
    f.command("RUNT", 0, ":" + timedPoint(140, 50, 100, 500));
    float previous = 90;
    double previousSpeed = 0, previousDt = 0.02;
    uint32_t previousActual = 0;
    if (trace) std::puts("time_ms,base_deg,gripper_deg,fault");
    for (uint32_t now = 0; now <= 2940; now += 20) {
        const uint32_t actual = now + (now >= 800 ? 15 : 0);
        if (now % 400 == 0) f.command("HB", actual);
        const auto before = f.control.arm().simulatedWrites;
        f.control.service(actual);
        f.control.service(actual);
        const auto& arm = f.control.arm();
        assert(arm.simulatedWrites - before <= 1);
        assert(std::fabs(arm.position[0] - previous) <= 1.8001f);
        if (now) {
            const double dt = (actual - previousActual) / 1000.0;
            const double speed = (arm.position[0] - previous) / dt;
            assert(std::fabs(speed) <= 45.01);
            assert(std::fabs(speed - previousSpeed) / ((dt + previousDt) / 2) <= 90.1);
            previousSpeed = speed;
            previousDt = dt;
        }
        assert(std::fabs((arm.position[0] - 90) / 50 - (90 - arm.position[5]) / 40) < 0.0001f);
        if (now == 2080) assert(arm.position[0] < 140);
        if (now == 2100) assert(arm.position[0] == 140 && arm.executing);
        if (now == 2580) assert(arm.executing);
        if (now == 2600) assert(!arm.executing);
        if (trace) std::printf("%lu,%.6f,%.6f,NONE\n", static_cast<unsigned long>(actual),
                               arm.position[0], arm.position[5]);
        previous = arm.position[0];
        previousActual = actual;
    }
    for (uint32_t gap : {41u, 100u, 570u}) {
        Fixture stalled;
        stalled.connect();
        stalled.arm();
        stalled.command("RUNT", 0, ":" + timedPoint(110, 70, 100, 0));
        stalled.control.service(20);
        const auto writes = stalled.control.arm().simulatedWrites;
        const auto session = stalled.session;
        stalled.control.service(20 + gap, gap != 100);
        assert(stalled.control.fault() == commissioning::Fault::Timeout);
        assert(stalled.control.arm().simulatedWrites == writes && !stalled.control.arm().poseValid);
        stalled.connect(610);
        stalled.command("RESET", 610);
        stalled.arm(611);
        stalled.send("V3:COMMRUNT:" + session + ":900:" + timedPoint(140, 50, 100, 0), 612);
        stalled.control.service(632);
        assert(!stalled.control.arm().executing && stalled.control.arm().simulatedWrites == writes);
        if (trace) std::fprintf(stderr, "gap_ms=%lu step_deg=0 fault=TIMEOUT\n", static_cast<unsigned long>(gap));
    }
}

struct Port {
    std::string input;
    std::string output;
    size_t consumed = 0;
    int capacity = 0;
    int available() const { return static_cast<int>(input.size() - consumed); }
    unsigned char read() { return input[consumed++]; }
    int availableForWrite() const { return capacity; }
    size_t write(const uint8_t* bytes, size_t size) {
        output.append(reinterpret_cast<const char*>(bytes), size);
        return size;
    }
};

void checkStopPriority() {
    mentor::TxQueue tx;
    commissioning::Controller control(token, mentor::TxQueue::emit, &tx);
    Port port;
    auto service = [&](uint32_t now) { commissioning::servicePort(control, tx, port, [=] { return now; }); };
    port.capacity = 64;
    port.input = "V3:COMMHELLO:" + client + '\n';
    service(0);
    service(0);
    const auto challenge = port.output.substr(port.output.find(':', 13) + 1, 32);
    port.input += "V3:COMMSESSION:" + client + ":" + challenge + '\n';
    port.output.clear();
    service(1);
    service(1);
    const auto session = port.output.substr(port.output.size() - 33, 32);
    feed(control, "V3:COMMHB:" + session + ":1\nV3:COMMARM:" + session + ":2\n", 2);
    feed(control, "V3:COMMRUNHOLD:" + session + ":3" + motion + '\n', 3);
    assert(control.arm().executing);
    service(23);
    const auto writes = control.arm().simulatedWrites;
    assert(writes == 1);
    const auto before = port.output.size();
    port.capacity = 0;
    port.input += std::string(300, 'x') + std::string("\0\nSTOP\n", 7)
                + "V3:COMMRESET:" + session + ":4\n";
    service(43);
    assert(control.arm().executing && control.arm().simulatedWrites == writes);
    service(44);
    service(45);
    assert(control.fault() == commissioning::Fault::Stop && !control.arm().executing);
    assert(control.arm().simulatedWrites == writes && port.output.size() == before);
    port.capacity = 64;
    for (int pass = 0; pass < 6; ++pass) service(46);
    assert(port.output.find("V3:STOPPED\n", before) != std::string::npos);
    assert(port.output.find("C4:STATUS:", before) == std::string::npos);
}

void checkFaults() {
    Fixture f;
    const uint32_t start = UINT32_MAX - 500;
    f.connect(start);
    f.arm(start);
    f.command("RUNHOLD", start, motion);
    f.control.service(start + 20);
    assert(f.control.arm().simulatedWrites == 1);
    f.command("HB", start + mentor::kWatchdogMs);
    f.control.service(start + mentor::kWatchdogMs);
    assert(f.control.fault() == commissioning::Fault::Watchdog && !f.control.arm().poseValid);
    assert(f.control.arm().simulatedWrites == 1);
    f.connect(600);
    f.command("HB", 600);
    f.command("ARM", 600);
    assert(!f.control.arm().poseValid);
    f.command("RESET", 600);
    f.command("ARM", 601);
    assert(!f.control.arm().poseValid);
    f.arm(602);
    f.command("RUNHOLD", 603, motion);
    f.connect(604);
    assert(f.control.fault() == commissioning::Fault::Authority && !f.control.arm().executing);

    Fixture backlog;
    backlog.connect();
    backlog.arm();
    backlog.command("RUNHOLD", 1, motion);
    backlog.control.service(2, false);
    backlog.command("HB", 500);
    backlog.control.service(1002, false);
    assert(backlog.control.fault() == commissioning::Fault::Ingress);
    assert(backlog.control.arm().simulatedWrites == 0);

    Fixture timeout;
    timeout.connect();
    timeout.arm();
    timeout.command("RUNHOLD", 1, ":90,90,90,90,90,90");
    for (uint32_t now = 500; now <= 2500; now += 500) timeout.command("HB", now);
    timeout.control.service(2500);
    assert(timeout.control.fault() == commissioning::Fault::Timeout);
}

void checkIsolation() {
    Fixture f;
    f.send("V3:HELLO:" + client, 0);
    f.send("SERVO:5:100", 0);
    f.send("GETPOS", 0);
    assert(f.out.empty() && !f.control.arm().poseValid);
    f.connect();
    f.send("V3:HB:" + f.session + ":1", 0);
    f.send("V3:ARM:" + f.session + ":2", 0);
    f.send("V3:JOB:" + f.session + ":3:1", 0);
    assert(!f.control.arm().poseValid && !f.control.arm().simulatedWrites);

    std::string productionOutput;
    mentor::Controller production(mentor::kSimulatedProfiles, token, append, &productionOutput);
    feed(production, "V3:COMMHELLO:" + client + '\n', 0);
    assert(productionOutput.find("CHALLENGE") == std::string::npos);
    feed(production, "V3:COMMARM:" + f.session + ":2\n", 0);
    feed(production, "V3:COMMRUNHOLD:" + f.session + ":3" + motion + '\n', 0);
    assert(production.owner() == mentor::Owner::None && production.safety() == mentor::Safety::Disarmed);
}

bool runtimeToken(char (&value)[mentor::kTokenLength + 1]) {
    try {
        std::random_device random;
        std::uniform_int_distribution<unsigned> octet(0, 255);
        constexpr char hex[] = "0123456789abcdef";
        for (size_t index = 0; index < mentor::kTokenLength; index += 2) {
            const auto byte = octet(random);
            value[index] = hex[byte >> 4];
            value[index + 1] = hex[byte & 15];
        }
        value[mentor::kTokenLength] = '\0';
        return true;
    } catch (const std::exception&) {
        return false;
    }
}

// Only I/O workers can block on the pipes. The controller owns the clock,
// framing and transmit queue, just as it does on the ESP32.
struct NativePort {
    std::mutex mutex;
    std::condition_variable changed;
    std::deque<uint8_t> input;
    std::string output;
    bool eof = false;
    bool finished = false;

    int available() {
        std::lock_guard<std::mutex> lock(mutex);
        return static_cast<int>(input.size());
    }
    int read() {
        std::lock_guard<std::mutex> lock(mutex);
        const int byte = input.front();
        input.pop_front();
        changed.notify_all();
        return byte;
    }
    int availableForWrite() {
        std::lock_guard<std::mutex> lock(mutex);
        return output.empty() ? 64 : 0;
    }
    size_t write(const uint8_t* bytes, size_t size) {
        std::lock_guard<std::mutex> lock(mutex);
        output.assign(reinterpret_cast<const char*>(bytes), size);
        changed.notify_all();
        return size;
    }
};

void simulate() {
    NativePort port;
    std::cin.tie(nullptr);
    mentor::TxQueue responses;
    commissioning::Controller control(runtimeToken, mentor::TxQueue::emit, &responses);
    mentor::TxQueue::emit(&responses, commissioning::kBoot, sizeof commissioning::kBoot - 1);
    std::thread reader([&] {
        for (int byte; (byte = std::cin.get()) != EOF; ) {
            std::unique_lock<std::mutex> lock(port.mutex);
            port.changed.wait(lock, [&] { return port.input.size() < mentor::kMaxFrame + 1; });
            port.input.push_back(static_cast<uint8_t>(byte));
            port.changed.notify_all();
        }
        std::lock_guard<std::mutex> lock(port.mutex);
        port.eof = true;
        port.changed.notify_all();
    });
    std::thread writer([&] {
        for (;;) {
            std::string chunk;
            {
                std::unique_lock<std::mutex> lock(port.mutex);
                port.changed.wait(lock, [&] { return port.finished || !port.output.empty(); });
                if (port.output.empty()) return;
                chunk.swap(port.output);
                port.changed.notify_all();
            }
            std::cout.write(chunk.data(), chunk.size()).flush();
        }
    });
    const auto start = std::chrono::steady_clock::now();
    auto clock = [&] {
        return static_cast<uint32_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - start).count());
    };
#ifdef _WIN32
    // The default Windows condition-variable timeout can round up to a system tick.
    const HANDLE timer = CreateWaitableTimerExW(nullptr, nullptr, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
                                                 TIMER_MODIFY_STATE | SYNCHRONIZE);
#endif
    for (;;) {
        commissioning::servicePort(control, responses, port, clock);
        std::unique_lock<std::mutex> lock(port.mutex);
        if (port.eof && port.input.empty() && !responses.pending()) {
            port.finished = true;
            port.changed.notify_all();
            break;
        }
        if (port.input.empty()) {
#ifdef _WIN32
            LARGE_INTEGER due;
            due.QuadPart = -10000;  // Relative 1 ms, in 100 ns units.
            if (timer && SetWaitableTimer(timer, &due, 0, nullptr, nullptr, FALSE)) {
                lock.unlock();
                WaitForSingleObject(timer, 2);
                continue;
            }
#endif
            port.changed.wait_for(lock, std::chrono::milliseconds(1));
        }
    }
#ifdef _WIN32
    if (timer) CloseHandle(timer);
#endif
    reader.join();
    writer.join();
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "--simulate") {
        simulate();
        return 0;
    }
    if (argc == 2 && std::string(argv[1]) == "--negative-control") {
        assert(false && "Phase 4A native assertion negative control");
    }
    if (argc == 2 && std::string(argv[1]) == "--trajectory-trace") {
        checkTimedMotion(true);
        return 0;
    }
    if (argc == 2 && std::string(argv[1]) == "--delayed-trace") {
        checkDelayedSamples(true);
        return 0;
    }
    if (argc == 2 && std::string(argv[1]) == "--home-trace") {
        checkHomeMotion(true);
        return 0;
    }
    if (argc == 2 && std::string(argv[1]) == "--legacy-check") {
        checkLegacyScenario();
        return 0;
    }
    checkMotion();
    checkTimedMotion();
    checkDelayedSamples();
    checkHomeMotion();
    checkStopPriority();
    checkFaults();
    checkIsolation();
    std::puts("Phase 4A native safety checks passed");
}
