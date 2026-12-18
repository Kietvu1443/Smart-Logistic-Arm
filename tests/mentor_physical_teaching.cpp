#include "physical_teaching.h"

#include <assert.h>
#include <cstdio>
#include <string>
#include <vector>

#ifdef NDEBUG
#error "Physical teaching checks require active assertions"
#endif

namespace {

const std::string client(32, 'b');

bool token(char (&value)[mentor::kTokenLength + 1]) {
    static unsigned next = 0;
    return std::snprintf(value, sizeof value, "%032x", ++next) == mentor::kTokenLength;
}

void append(void* out, const char* line, size_t size) {
    static_cast<std::string*>(out)->append(line, size);
}

struct FakeOutputDriver final : public physical_teaching::OutputDriver {
    bool probeOk = true;
    bool writeOk = true;
    int probeCalls = 0;
    int inhibitCalls = 0;
    struct Write { uint8_t ch; uint16_t ticks; };
    std::vector<Write> writes;

    bool probe(uint8_t, uint8_t, uint8_t) override {
        ++probeCalls;
        return probeOk;
    }

    void inhibitAll() override {
        ++inhibitCalls;
    }

    bool writeChannel(uint8_t channel, uint16_t ticks) override {
        if (!writeOk) return false;
        writes.push_back({channel, ticks});
        lastTicks[channel] = ticks;
        return true;
    }

    bool readChannelPwm(uint8_t channel, uint16_t& onTick, uint16_t& offTick, uint8_t& prescale) override {
        if (channel >= 16) return false;
        onTick = 0;
        offTick = lastTicks[channel];
        prescale = 131;
        return true;
    }
    uint16_t lastTicks[16] = {4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096,4096};
};

struct Fixture {
    std::string out;
    FakeOutputDriver driver;
    physical_teaching::PhysicalController control{token, append, &out, driver};
    std::string session;
    unsigned sequence = 0;

    void send(const std::string& line, uint32_t now) {
        for (unsigned char byte : line) control.receive(byte, now);
        control.receive('\n', now);
    }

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

std::string packed(unsigned value, size_t width) {
    const char digits[] = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    std::string encoded(width, '0');
    while (width) {
        encoded[--width] = digits[value % 36];
        value /= 36;
    }
    return encoded;
}

std::string timedStep(const unsigned (&angles)[6], unsigned duration, unsigned settle) {
    std::string out;
    for (unsigned a : angles) out += packed(a, 2);
    out += packed(duration, 3) + packed(settle, 3);
    return out;
}

void testBootAndGating() {
    Fixture f;
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(!f.control.i2cVerified() && !f.control.mapVerified());
    assert(f.driver.writes.empty());

    f.connect(0);
    f.command("HB", 0);
    // Cannot authorize physical mode before PROBE and SETMAP
    f.out.clear();
    f.command("AUTH", 0, ":FULL");
    assert(f.out.find("C4:REJECT:") == 0);

    // PROBE fails -> stays unverified
    f.driver.probeOk = false;
    f.out.clear();
    f.command("PROBE", 1);
    assert(f.out.find("C4:PROBE:FAIL:10:11:0x40") == 0);
    assert(!f.control.i2cVerified());

    // PROBE succeeds -> inhibits all
    f.driver.probeOk = true;
    f.out.clear();
    f.command("PROBE", 2);
    assert(f.out.find("C4:PROBE:OK:10:11:0x40") == 0);
    assert(f.control.i2cVerified() && f.driver.inhibitCalls == 1);

    // Invalid maps rejected (duplicate, out of range)
    f.out.clear();
    f.command("SETMAP", 3, ":0,1,2,3,4,4");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.mapVerified());
    f.out.clear();
    f.command("SETMAP", 4, ":0,1,2,3,4,16");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.mapVerified());

    // Valid map accepted
    f.out.clear();
    f.command("SETMAP", 5, ":0,1,2,3,4,7");
    assert(f.out.find("C4:MAP:0,1,2,3,4,7") == 0 && f.control.mapVerified());

    // Cannot authorize physical mode before SETPOSE
    f.out.clear();
    f.command("AUTH", 5, ":FULL");
    assert(f.out.find("C4:REJECT:") == 0);

    // Out-of-range SETPOSE rejected
    f.out.clear();
    f.command("SETPOSE", 5, ":90,90,90,90,90,69");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.poseSeeded());

    // Valid SETPOSE accepted with zero PWM writes
    f.out.clear();
    f.command("SETPOSE", 5, ":95,90,180,54,82,90");
    assert(f.out.find("C4:POSE:95,90,180,54,82,90") == 0 && f.control.poseSeeded());
    assert(f.control.arm().position[2] == 180.0f && f.driver.writes.empty());

    // ARM without AUTH remains INHIBITED (virtual only)
    f.arm(6);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    f.command("RUNT", 7, ":" + timedStep({95, 90, 175, 54, 82, 90}, 200, 0));
    for (uint32_t now = 27; now <= 700; now += 20) {
        if (now % 400 == 27) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing && f.driver.writes.empty());
}

void testSingleJointGatingAndIsolation() {
    Fixture f;
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,7");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");
    // Unverified J5 limits and pose block SINGLE,5 and FULL
    f.out.clear();
    f.command("AUTH", 3, ":SINGLE,5");
    assert(f.out.find("C4:REJECT:") == 0);
    f.command("VERIFYGRIPPERLIMITS", 3, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 3, ":90");
    assert(f.control.j5LimitsVerified() && f.control.j5PoseVerified());
    f.command("AUTH", 3, ":SINGLE,5");
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    f.arm(4);
    assert(f.control.outputMode() == physical_teaching::OutputMode::SingleJoint);
    assert(f.driver.writes.empty());  // Zero writes on ARM

    // Rejects moving another joint
    f.out.clear();
    f.command("RUNT", 5, ":" + timedStep({95, 90, 90, 90, 90, 90}, 200, 0));
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.arm().executing);

    // Rejects delta > 15 deg on selected joint
    f.out.clear();
    f.command("RUNT", 6, ":" + timedStep({90, 90, 90, 90, 90, 106}, 400, 0));
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.arm().executing);

    // Accepts <= 15 deg move on joint 5 (mapped to channel 7)
    f.out.clear();
    f.command("RUNT", 7, ":" + timedStep({90, 90, 90, 90, 90, 105}, 400, 100));
    assert(f.control.arm().executing);
    for (uint32_t now = 27; now <= 1200; now += 20) {
        if (now % 400 == 27) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing);
    assert(!f.driver.writes.empty());
    for (const auto& w : f.driver.writes) {
        assert(w.ch == 7);
    }
    f.out.clear();
    f.command("READPWM", 1210, ":7");
    assert(f.out.find("C4:PWM:7:0:") == 0 && f.out.find(":131\n") != std::string::npos);

    // COMMINHIBIT returns to INHIBITED, clears poseSeeded, and calls inhibitAll()
    const int before = f.driver.inhibitCalls;
    f.command("INHIBIT", 1220);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(!f.control.poseSeeded());
    assert(!f.control.arm().poseValid);
    assert(f.driver.inhibitCalls == before + 1);
}

void testFullArmStopWatchdogAndHardwareFault() {
    Fixture f;
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,7");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");
    f.command("VERIFYGRIPPERLIMITS", 3, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 3, ":90");
    f.command("AUTH", 3, ":FULL");
    f.arm(4);
    assert(f.control.outputMode() == physical_teaching::OutputMode::FullArm);

    f.command("RUNT", 5, ":" + timedStep({100, 95, 90, 90, 90, 100}, 400, 100));
    assert(f.control.arm().executing);
    f.control.service(25);
    assert(f.driver.writes.size() == 6);  // All 6 mapped channels written

    // STOP freezes writes, clears physical auth, does NOT move to Home
    f.send("STOP", 30);
    const size_t afterStop = f.driver.writes.size();
    f.control.service(45);
    assert(f.control.fault() == physical_teaching::Fault::Stop);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(f.driver.writes.size() == afterStop);

    // Reconnect + RESET preserves position and stays INHIBITED
    f.connect(100);
    f.command("RESET", 100);
    f.arm(101);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(f.control.arm().position[0] > 90.0f && f.control.arm().position[0] < 100.0f);

    // Hardware write failure latches Fault::Hardware and clears physical auth
    f.command("INHIBIT", 110);
    f.command("HB", 111);
    f.command("SETPOSE", 111, ":95,92,90,90,90,95");
    f.command("VERIFYGRIPPERLIMITS", 111, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 111, ":95");
    f.command("AUTH", 111, ":FULL");
    f.arm(112);
    f.driver.writeOk = false;
    f.command("RUNT", 113, ":" + timedStep({100, 95, 90, 90, 90, 100}, 400, 0));
    f.control.service(133);
    assert(f.control.fault() == physical_teaching::Fault::Hardware);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
}

void testPerChannelPulseRangeAndSetPulse() {
    Fixture f;
    // Defaults: CH0-4 = 1000-2000 us (205-410 ticks), CH5 = 500-2500 us (102-512 ticks).
    for (size_t j = 0; j < 5; ++j) {
        assert(f.control.minPulseUs(j) == 1000);
        assert(f.control.maxPulseUs(j) == 2000);
        assert(physical_teaching::pulseUsToTicks(f.control.minPulseUs(j)) == 205);
        assert(physical_teaching::pulseUsToTicks(f.control.maxPulseUs(j)) == 410);
    }
    assert(f.control.minPulseUs(5) == 500);
    assert(f.control.maxPulseUs(5) == 2500);
    assert(physical_teaching::pulseUsToTicks(500) == 102);
    assert(physical_teaching::pulseUsToTicks(2500) == 512);

    // Exact J5 conversion at 70, 90, 105 deg
    assert(f.control.angleToPulseUs(5, 70.0f) == 1277);
    assert(f.control.angleToPcaTicks(5, 70.0f) == 262);
    assert(f.control.angleToPulseUs(5, 90.0f) == 1500);
    assert(f.control.angleToPcaTicks(5, 90.0f) == 307);
    assert(f.control.angleToPulseUs(5, 105.0f) == 1666);
    assert(f.control.angleToPcaTicks(5, 105.0f) == 341);

    // Channels 0-4 unchanged (1000-2000 us)
    assert(f.control.angleToPulseUs(0, 90.0f) == 1500);
    assert(f.control.angleToPcaTicks(0, 90.0f) == 307);
    assert(f.control.angleToPulseUs(0, 100.0f) == 1555);
    assert(f.control.angleToPcaTicks(0, 100.0f) == 318);

    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");

    // Validation rejections
    f.out.clear();
    f.command("SETPULSE", 3, ":6,500,2500");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("SETPULSE", 4, ":5,399,2500");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("SETPULSE", 5, ":5,500,2601");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("SETPULSE", 6, ":5,1500,1500");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("SETPULSE", 7, ":5,2000,1000");
    assert(f.out.find("C4:REJECT:") == 0);

    // Accepts CSV format (:5,600,2400)
    f.out.clear();
    f.command("SETPULSE", 8, ":5,600,2400");
    assert(f.out.find("C4:PULSE:5:600:2400:123:492\n") == 0);
    assert(f.control.minPulseUs(5) == 600 && f.control.maxPulseUs(5) == 2400);

    // Accepts colon-separated format (:5:400:2600)
    f.out.clear();
    f.command("SETPULSE", 9, ":5:400:2600");
    assert(f.out.find("C4:PULSE:5:400:2600:82:532\n") == 0);
    assert(f.control.minPulseUs(5) == 400 && f.control.maxPulseUs(5) == 2600);

    // Restore 500-2500 and verify J5 PWM output during RUNT move to 105 deg
    f.command("SETPULSE", 10, ":5,500,2500");
    f.command("VERIFYGRIPPERLIMITS", 11, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 11, ":90");
    f.command("AUTH", 11, ":SINGLE,5");
    f.arm(12);

    // Rejected while armed (poseValid == true)
    f.out.clear();
    f.command("SETPULSE", 13, ":5,1000,2000");
    assert(f.out.find("C4:REJECT:") == 0);

    f.command("RUNT", 14, ":" + timedStep({90, 90, 90, 90, 90, 105}, 400, 100));
    for (uint32_t now = 34; now <= 1200; now += 20) {
        if (now % 400 == 34) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing);
    assert(!f.driver.writes.empty());
    assert(f.driver.lastTicks[5] == 341);
    for (size_t j = 0; j < 5; ++j) {
        assert(f.control.minPulseUs(j) == 1000 && f.control.maxPulseUs(j) == 2000);
    }
}

void testDirectPwmJ5Mode() {
    Fixture f;
    assert(!f.control.directPwmJ5());

    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");

    // Configurable and reversible while disarmed; rejects invalid args
    f.out.clear();
    f.command("DIRECTGRIPPER", 3, ":INVALID");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.directPwmJ5());
    f.out.clear();
    f.command("DIRECTGRIPPER", 4, ":ON");
    assert(f.out.find("C4:DIRECTGRIPPER:ON\n") == 0 && f.control.directPwmJ5());
    f.out.clear();
    f.command("DIRECTGRIPPER", 5, ":0");
    assert(f.out.find("C4:DIRECTGRIPPER:OFF\n") == 0 && !f.control.directPwmJ5());
    f.out.clear();
    f.command("DIRECTGRIPPER", 6, ":1");
    assert(f.out.find("C4:DIRECTGRIPPER:ON\n") == 0 && f.control.directPwmJ5());

    // Arm SINGLE,5 (J5)
    f.command("VERIFYGRIPPERLIMITS", 7, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 7, ":90");
    f.command("AUTH", 7, ":SINGLE,5");
    f.arm(8);

    // Rejected while armed
    f.out.clear();
    f.command("DIRECTGRIPPER", 9, ":OFF");
    assert(f.out.find("C4:REJECT:") == 0 && f.control.directPwmJ5());

    // Preserves angle limits, other-joint lock, and <=15 deg step limit
    f.out.clear();
    f.command("RUNT", 10, ":" + timedStep({90, 90, 90, 90, 90, 106}, 400, 0));
    assert(f.out.find("C4:REJECT:") == 0 && f.driver.writes.empty());
    f.out.clear();
    f.command("RUNT", 11, ":" + timedStep({95, 90, 90, 90, 90, 90}, 400, 0));
    assert(f.out.find("C4:REJECT:") == 0 && f.driver.writes.empty());
    f.out.clear();
    f.command("RUNHOLD", 12, ":90,90,90,90,90,69");
    assert(f.out.find("C4:REJECT:") == 0 && f.driver.writes.empty());

    // Single-waypoint RUNT on J5 writes target PWM once and holds constant
    f.out.clear();
    f.command("RUNT", 13, ":" + timedStep({90, 90, 90, 90, 90, 105}, 400, 100));
    assert(f.out.find("C4:STATUS:") == 0);
    assert(!f.control.arm().executing);
    assert(f.control.arm().position[5] == 105.0f);
    assert(f.driver.writes.size() == 1);
    assert(f.driver.writes[0].ch == 5 && f.driver.writes[0].ticks == 341);
    f.control.service(33);
    f.control.service(53);
    assert(f.driver.writes.size() == 1);  // No extra writes; PWM held constant

    // Single-waypoint RUNHOLD on J5 writes target PWM once and holds constant
    f.driver.writes.clear();
    f.out.clear();
    f.command("RUNHOLD", 60, ":90,90,90,90,90,90");
    assert(f.out.find("C4:STATUS:") == 0);
    assert(!f.control.arm().executing);
    assert(f.control.arm().position[5] == 90.0f);
    assert(f.driver.writes.size() == 1);
    assert(f.driver.writes[0].ch == 5 && f.driver.writes[0].ticks == 307);

    // Multi-waypoint scenario playback on J5 still uses S-Curve interpolation
    f.driver.writes.clear();
    f.command("RUNT", 70, ":" + timedStep({90, 90, 90, 90, 90, 95}, 200, 0) + timedStep({90, 90, 90, 90, 90, 100}, 200, 0));
    assert(f.control.arm().executing);
    for (uint32_t now = 90; now <= 1500; now += 20) {
        if (now % 400 == 90) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing);
    assert(f.driver.writes.size() > 2);

    // Hardware write failure in Direct PWM mode latches Fault::Hardware
    f.driver.writeOk = false;
    f.out.clear();
    f.command("RUNHOLD", 1510, ":90,90,90,90,90,95");
    assert(f.out.find("C4:FAULT:HARDWARE\n") == 0);
    assert(f.control.fault() == physical_teaching::Fault::Hardware);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);

    // J0 (SINGLE,0) still uses S-Curve even with DIRECTGRIPPER:ON
    f.driver.writeOk = true;
    f.driver.writes.clear();
    f.connect(1520);
    f.command("RESET", 1520);
    f.command("HB", 1520);
    f.command("SETPOSE", 1521, ":90,90,90,90,90,90");
    f.command("AUTH", 1522, ":SINGLE,0");
    f.arm(1523);
    f.command("RUNT", 1524, ":" + timedStep({100, 90, 90, 90, 90, 90}, 400, 0));
    assert(f.control.arm().executing);
    for (uint32_t now = 1544; now <= 2600; now += 20) {
        if (now % 400 == 344) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing);
    assert(f.driver.writes.size() > 2);

    // Reversing DIRECTGRIPPER:OFF restores S-Curve for J5 single-joint moves
    f.driver.writes.clear();
    f.command("INHIBIT", 2610);
    f.command("HB", 2611);
    f.command("SETPOSE", 2612, ":90,90,90,90,90,90");
    f.command("DIRECTGRIPPER", 2613, ":OFF");
    f.command("VERIFYGRIPPERLIMITS", 2614, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 2614, ":90");
    f.command("AUTH", 2614, ":SINGLE,5");
    f.arm(2615);
    f.command("RUNT", 2616, ":" + timedStep({90, 90, 90, 90, 90, 105}, 400, 0));
    assert(f.control.arm().executing);
    for (uint32_t now = 2636; now <= 3800; now += 20) {
        if (now % 400 == 236) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing);
    assert(f.driver.writes.size() > 2);

    // STOP while armed in DIRECTGRIPPER:ON + SINGLE,5 latches Fault::Stop
    f.driver.writes.clear();
    f.send("STOP", 3810);
    assert(f.control.fault() == physical_teaching::Fault::Stop);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);

    // Watchdog timeout while armed in DIRECTGRIPPER:ON + SINGLE,5 latches Fault::Watchdog
    f.connect(3900);
    f.command("RESET", 3900);
    f.command("HB", 3900);
    f.command("SETPOSE", 3901, ":90,90,90,90,90,90");
    f.command("DIRECTGRIPPER", 3902, ":ON");
    f.command("VERIFYGRIPPERLIMITS", 3903, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 3903, ":90");
    f.command("AUTH", 3903, ":SINGLE,5");
    f.arm(3904);
    f.out.clear();
    f.control.service(4950);
    assert(f.control.fault() == physical_teaching::Fault::Watchdog);
    assert(f.out.find("C4:FAULT:WATCHDOG\n") != std::string::npos);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);

    // Armed without AUTH (Inhibited) with DIRECTGRIPPER:ON produces zero driver writes
    f.connect(5000);
    f.command("RESET", 5000);
    f.command("HB", 5000);
    f.command("SETPOSE", 5001, ":90,90,90,90,90,90");
    f.command("DIRECTGRIPPER", 5002, ":ON");
    f.arm(5003);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    f.driver.writes.clear();
    f.command("RUNT", 5004, ":" + timedStep({90, 90, 90, 90, 90, 100}, 400, 0));
    for (uint32_t now = 5024; now <= 6200; now += 20) {
        if (now % 400 == 24) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing && f.driver.writes.empty());
}

void testJ0ToJ4DefaultsAndPwmParity() {
    Fixture f;
    for (size_t j = 0; j < 5; ++j) {
        assert(f.control.arm().config.low[j] == 0);
        assert(f.control.arm().config.high[j] == 180);
        assert(f.control.minPulseUs(j) == 1000);
        assert(f.control.maxPulseUs(j) == 2000);
        for (unsigned angle = 0; angle <= 180; ++angle) {
            const uint16_t expectedUs = static_cast<uint16_t>(1000u + angle * 1000u / 180u);
            const uint16_t expectedTicks = static_cast<uint16_t>((static_cast<uint32_t>(expectedUs) * 4096u + 10000u) / 20000u);
            assert(f.control.angleToPulseUs(j, static_cast<float>(angle)) == expectedUs);
            assert(f.control.angleToPcaTicks(j, static_cast<float>(angle)) == expectedTicks);
        }
    }

    // J0-J4 single-joint mode remains operable even while J5 limits and pose are unverified,
    // and never touches J5's channel.
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");
    assert(!f.control.j5LimitsVerified() && !f.control.j5PoseVerified());
    f.command("AUTH", 3, ":SINGLE,0");
    f.arm(4);
    assert(f.control.outputMode() == physical_teaching::OutputMode::SingleJoint);
    f.command("RUNT", 5, ":" + timedStep({100, 90, 90, 90, 90, 90}, 400, 0));
    for (uint32_t now = 25; now <= 1200; now += 20) {
        if (now % 400 == 25) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing && !f.driver.writes.empty());
    for (const auto& w : f.driver.writes) {
        assert(w.ch == 0);
    }
    assert(f.driver.lastTicks[5] == 4096);
}

void testSetPoseNeverVerifiesJ5AndBlocksUnverifiedArming() {
    Fixture f;
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");

    // Seeding 90 deg must NEVER mark J5 physical position verified.
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");
    assert(f.control.poseSeeded());
    assert(!f.control.j5PoseVerified());
    assert(!f.control.j5LimitsVerified());
    assert(f.driver.writes.empty());

    // AUTH FULL and AUTH SINGLE,5 rejected when unverified; ARM stays Inhibited.
    f.out.clear();
    f.command("AUTH", 3, ":FULL");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("AUTH", 4, ":SINGLE,5");
    assert(f.out.find("C4:REJECT:") == 0);
    f.arm(5);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(f.driver.writes.empty());
    f.command("INHIBIT", 6);

    // Mismatched VERIFYGRIPPERLIMITS rejected; exact match accepted with zero writes.
    f.command("HB", 7);
    f.command("SETPOSE", 7, ":90,90,90,90,90,90");
    f.out.clear();
    f.command("VERIFYGRIPPERLIMITS", 8, ":70,106,500,2500");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.j5LimitsVerified());
    f.out.clear();
    f.command("VERIFYGRIPPERLIMITS", 9, ":70,105,500,2500");
    assert(f.out.find("C4:J5VERIFY:1:0\n") == 0 && f.control.j5LimitsVerified());
    assert(!f.control.j5PoseVerified());
    assert(f.driver.writes.empty());

    // Limits verified alone still blocks FULL and SINGLE,5 while J5 pose is unverified.
    f.out.clear();
    f.command("AUTH", 10, ":FULL");
    assert(f.out.find("C4:REJECT:") == 0);
    f.out.clear();
    f.command("AUTH", 11, ":SINGLE,5");
    assert(f.out.find("C4:REJECT:") == 0);

    // Mismatched VERIFYGRIPPERPOSE rejected; exact match accepted.
    f.out.clear();
    f.command("VERIFYGRIPPERPOSE", 12, ":91");
    assert(f.out.find("C4:REJECT:") == 0 && !f.control.j5PoseVerified());
    f.out.clear();
    f.command("VERIFYGRIPPERPOSE", 13, ":90");
    assert(f.out.find("C4:J5VERIFY:1:1\n") == 0 && f.control.j5PoseVerified());
    assert(f.driver.writes.empty());

    // Stale auth invalidation: AUTH FULL, then SETLIMITS (accepted config) -> clears authMode_ & j5LimitsVerified_.
    f.command("AUTH", 14, ":FULL");
    assert(f.control.authMode() == physical_teaching::OutputMode::FullArm);
    f.command("SETLIMITS", 15, ":0,180,0,180,0,180,0,180,0,180,100,130");
    assert(!f.control.j5LimitsVerified());
    assert(!f.control.j5PoseVerified());
    assert(!f.control.poseSeeded());  // Old 90 deg is outside [100, 130], cleared without rejecting SETLIMITS.
    assert(f.control.authMode() == physical_teaching::OutputMode::Inhibited);
    assert(f.driver.writes.empty());
    f.arm(16);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
    assert(f.driver.writes.empty());

    // Re-seed inside [100, 130], verify both, then SETPULSE on J5 invalidates both.
    f.command("INHIBIT", 17);
    f.command("HB", 18);
    f.command("SETPOSE", 18, ":90,90,90,90,90,110");
    f.command("VERIFYGRIPPERLIMITS", 19, ":100,130,500,2500");
    f.command("VERIFYGRIPPERPOSE", 20, ":110");
    assert(f.control.j5LimitsVerified() && f.control.j5PoseVerified());
    f.command("SETPULSE", 21, ":5,600,2400");
    assert(!f.control.j5LimitsVerified() && !f.control.j5PoseVerified());
    assert(f.driver.writes.empty());

    // INHIBIT and STOP clear j5PoseVerified_ so re-arming requires fresh J5 physical position verification.
    f.command("VERIFYGRIPPERLIMITS", 22, ":100,130,600,2400");
    f.command("VERIFYGRIPPERPOSE", 23, ":110");
    f.command("AUTH", 24, ":SINGLE,5");
    f.arm(25);
    assert(f.control.outputMode() == physical_teaching::OutputMode::SingleJoint);
    f.send("STOP", 26);
    assert(!f.control.j5PoseVerified());
}

void testRestrictedJ5CalibrationMode() {
    Fixture f;
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");
    f.command("SETPOSE", 2, ":90,90,90,90,90,90");
    assert(!f.control.j5LimitsVerified() && !f.control.j5PoseVerified());

    // CALIBRATE only permitted for J5.
    f.out.clear();
    f.command("AUTH", 3, ":CALIBRATE,0");
    assert(f.out.find("C4:REJECT:") == 0);

    // AUTH CALIBRATE,5 succeeds even when J5 limits and pose are unverified.
    f.command("AUTH", 4, ":CALIBRATE,5");
    f.arm(5);
    assert(f.control.outputMode() == physical_teaching::OutputMode::CalibrateJ5);
    assert(f.driver.writes.empty());  // Zero writes on ARM.

    // Reject 0 deg no-op, >=3 deg steps, multi-waypoint, and any J0-J4 delta.
    for (const std::string& bad : {
        timedStep({90, 90, 90, 90, 90, 90}, 200, 0),
        timedStep({90, 90, 90, 90, 90, 93}, 200, 0),
        timedStep({90, 90, 90, 90, 90, 85}, 200, 0),
        timedStep({91, 90, 90, 90, 90, 91}, 200, 0),
        timedStep({90, 90, 90, 90, 90, 91}, 200, 0) + timedStep({90, 90, 90, 90, 90, 92}, 200, 0),
    }) {
        f.out.clear();
        f.command("RUNT", 6, ":" + bad);
        assert(f.out.find("C4:REJECT:") == 0 && f.driver.writes.empty());
    }

    // Accepts +1 deg and +2 deg in S-Curve mode, writing ONLY CH5.
    f.command("RUNT", 7, ":" + timedStep({90, 90, 90, 90, 90, 91}, 200, 0));
    for (uint32_t now = 27; now <= 500; now += 20) {
        if (now % 400 == 27) f.command("HB", now);
        f.control.service(now);
    }
    assert(!f.control.arm().executing && !f.driver.writes.empty());
    for (const auto& w : f.driver.writes) assert(w.ch == 5);
    assert(f.control.arm().position[5] == 91.0f);

    // Direct PWM + CalibrateJ5 enforces 1-2 deg and writes CH5 once.
    f.command("INHIBIT", 510);
    f.command("HB", 511);
    f.command("SETPOSE", 511, ":90,90,90,90,90,91");
    f.command("DIRECTGRIPPER", 512, ":ON");
    f.command("AUTH", 513, ":CALIBRATE,5");
    f.arm(514);
    f.driver.writes.clear();
    f.out.clear();
    f.command("RUNHOLD", 515, ":90,90,90,90,90,94");
    assert(f.out.find("C4:REJECT:") == 0 && f.driver.writes.empty());
    f.command("RUNHOLD", 516, ":90,90,90,90,90,93");
    assert(f.driver.writes.size() == 1 && f.driver.writes[0].ch == 5);
    assert(f.control.arm().position[5] == 93.0f);

    // Watchdog timeout from CalibrateJ5 returns to Inhibited.
    f.control.service(1600);
    assert(f.control.fault() == physical_teaching::Fault::Watchdog);
    assert(f.control.outputMode() == physical_teaching::OutputMode::Inhibited);
}

void testAllConfigChangesNonActuating() {
    Fixture f;
    f.connect(0);
    f.command("HB", 0);
    f.command("PROBE", 1);
    f.command("SETMAP", 2, ":0,1,2,3,4,5");
    f.command("SETLIMITS", 3, ":0,180,0,180,0,180,0,180,0,180,70,105");
    f.command("SETPULSE", 4, ":5,500,2500");
    f.command("SETPOSE", 5, ":90,90,90,90,90,90");
    f.command("DIRECTGRIPPER", 6, ":ON");
    f.command("DIRECTGRIPPER", 7, ":OFF");
    f.command("VERIFYGRIPPERLIMITS", 8, ":70,105,500,2500");
    f.command("VERIFYGRIPPERPOSE", 9, ":90");
    f.command("AUTH", 10, ":FULL");
    f.arm(11);
    assert(f.driver.writes.empty());
}

}  // namespace

int main() {
    testBootAndGating();
    testSingleJointGatingAndIsolation();
    testFullArmStopWatchdogAndHardwareFault();
    testPerChannelPulseRangeAndSetPulse();
    testDirectPwmJ5Mode();
    testJ0ToJ4DefaultsAndPwmParity();
    testSetPoseNeverVerifiesJ5AndBlocksUnverifiedArming();
    testRestrictedJ5CalibrationMode();
    testAllConfigChangesNonActuating();
    std::puts("Phase 4A physical teaching native safety checks passed");
    return 0;
}
