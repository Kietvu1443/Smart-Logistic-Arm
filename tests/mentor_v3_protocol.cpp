#include "controller.h"
#include "serial_service.h"

#ifdef NDEBUG
#error "Mentor v3 native checks require active assertions"
#endif
#include <assert.h>
#include <string>
#include <string.h>

using mentor::AuthorityResult;
using mentor::FrameResult;

namespace {

unsigned nonce = 1;
const char hex[] = "0123456789abcdef";

bool nextToken(char (&token)[mentor::kTokenLength + 1]) {
    memset(token, '0', mentor::kTokenLength);
    unsigned value = nonce++;
    for (size_t i = mentor::kTokenLength; value && i; value /= 16) token[--i] = hex[value % 16];
    token[mentor::kTokenLength] = '\0';
    return true;
}

std::string token(unsigned number) {
    std::string result(32, '0');
    for (size_t i = result.size(); number && i; number /= 16) result[--i] = hex[number % 16];
    return result;
}

FrameResult feed(mentor::Framer& reader, mentor::Frame& frame, const std::string& text) {
    FrameResult result = FrameResult::Waiting;
    for (const unsigned char byte : text) result = reader.feed(byte, frame);
    return result;
}

void output(void* context, const char* line, size_t size) {
    static_cast<std::string*>(context)->append(line, size);
}

void receive(mentor::Controller& controller, const std::string& text, uint32_t now) {
    for (const unsigned char byte : text) {
        controller.receive(byte, now);
        using mentor::Owner;
        const auto owner = controller.owner();
        assert(!controller.arm(0).executing || owner == Owner::Arm1);
        assert(!controller.arm(1).executing || owner == Owner::Arm2);
        assert(!(controller.beltForward() || controller.beltReverse()) || owner == Owner::Conveyor);
    }
}

std::string handshake(mentor::Controller& controller, uint32_t now) {
    const std::string client(32, 'c');
    const auto challenge = token(nonce);
    const auto session = token(nonce + 1);
    receive(controller, "V3:HELLO:" + client + "\n", now);
    receive(controller, "V3:SESSION:" + client + ":" + challenge + "\n", now);
    return session;
}

void command(mentor::Controller& controller, const char* verb, const std::string& sid,
             unsigned sequence, uint32_t now) {
    receive(controller, std::string("V3:") + verb + ":" + sid + ":"
            + std::to_string(sequence) + "\n", now);
}

void tare(mentor::Controller& controller, uint32_t now) {
    for (uint32_t i = 0; i < 10; ++i) controller.scaleConversion(1000, now + i);
}

void safetyChecks() {
    using mentor::Fault;
    using mentor::Owner;
    using mentor::Safety;
    std::string replies;
    mentor::Controller controller(mentor::kSimulatedProfiles, nextToken, output, &replies);
    assert(controller.safety() == Safety::Disarmed);
    assert(!controller.arm(0).poseValid && !controller.arm(1).poseValid);
    const auto sid = handshake(controller, 100);
    command(controller, "HB", sid, 1, 100);
    controller.confirmEmptyScale(true);
    command(controller, "TARE", sid, 2, 100);
    assert(controller.safety() == Safety::Disarmed && !controller.tareValid());
    command(controller, "RESET", sid, 3, 100);
    command(controller, "TARE", sid, 4, 100);
    assert(controller.safety() == Safety::Disarmed);
    controller.confirmEmptyScale(true);
    command(controller, "TARE", sid, 5, 100);
    assert(controller.safety() == Safety::Taring);
    command(controller, "ARM", sid, 6, 100);
    assert(controller.safety() == Safety::Taring);
    tare(controller, 100);
    command(controller, "ARM", sid, 7, 109);
    assert(controller.safety() == Safety::Disarmed);
    command(controller, "HB", sid, 8, 110);
    command(controller, "ARM", sid, 9, 110);
    assert(controller.safety() == Safety::ArmedIdle && controller.owner() == Owner::None);
    assert(controller.arm(0).poseValid && controller.arm(1).poseValid);
    assert(controller.arm(0).position[0] != controller.arm(1).position[0]);
    assert(controller.arm(0).simulatedWrites == 0 && controller.arm(1).simulatedWrites == 0);
    controller.service(1109);
    assert(controller.safety() == Safety::ArmedIdle);
    command(controller, "HB", sid, 10, 1110);
    assert(controller.safety() == Safety::Fault && controller.fault() == Fault::Watchdog);
    assert(!controller.arm(0).poseValid && !controller.arm(1).poseValid && !controller.tareValid());
    assert(controller.beltForward() == 0 && controller.beltReverse() == 0);
    receive(controller, "STOP\n", 1111);
    assert(replies.find("V3:STOPPED\n") != std::string::npos);
    assert(controller.fault() == Fault::Watchdog);  // Preserve first cause.
    for (const char* verb : {"RESET", "HB", "TARE", "ARM"}) {
        command(controller, verb, sid, 11, 1150);
        assert(controller.safety() == Safety::Fault);
    }
    const auto newSid = handshake(controller, 1200);
    command(controller, "RESET", sid, 11, 1200);
    assert(controller.safety() == Safety::Fault);
    command(controller, "RESET", newSid, 1, 1200);
    assert(controller.safety() == Safety::Disarmed && !controller.tareValid());
    controller.armFault();
    assert(controller.safety() == Safety::Fault && controller.fault() == Fault::Arm);
    assert(controller.arm(0).simulatedWrites == 0 && controller.arm(1).simulatedWrites == 0);
}

void trajectoryChecks() {
    using mentor::Trajectory;
    mentor::ArmState arm;
    arm.config = mentor::kSimulatedProfiles[0];
    arm.poseValid = true;
    for (size_t i = 0; i < mentor::kJoints; ++i) arm.position[i] = arm.config.start[i];
    Trajectory trajectory;
    const uint32_t start = UINT32_MAX - 30;
    assert(!trajectory.start(arm, "135,80,95,90,90,70|90,80,95,90,90,0", start));
    assert(arm.simulatedWrites == 0 && !arm.executing);
    assert(trajectory.start(arm, "135,80,95,90,90,70", start));
    assert(trajectory.tick(arm, start + 19) == Trajectory::Tick::Running);
    assert(arm.simulatedWrites == 0);
    assert(trajectory.tick(arm, start + 1000) == Trajectory::Tick::Running);
    assert(arm.simulatedWrites == 1 && arm.position[0] > 110 && arm.position[0] < 117);
    trajectory.tick(arm, start + 1000);
    assert(arm.simulatedWrites == 1);
    trajectory.tick(arm, start + 1880);
    assert(arm.position[0] == 135 && arm.executing);
    assert(trajectory.tick(arm, start + 1999) == Trajectory::Tick::Running);
    assert(trajectory.tick(arm, start + 2000) == Trajectory::Tick::Complete);
}

struct CongestedWriter {
    int budget = 0;
    std::string bytes;
    std::string incoming;
    size_t offset = 0;
    int available() const { return static_cast<int>(incoming.size() - offset); }
    int read() { return offset < incoming.size() ? static_cast<unsigned char>(incoming[offset++]) : -1; }
    int availableForWrite() const { return budget; }
    size_t write(const uint8_t* data, size_t size) {
        bytes.append(reinterpret_cast<const char*>(data), size);
        return size;
    }
};

enum class ParcelCase {
    StopArm1, StopArm2, StopBelt, CongestedScale, UnexpectedRemoval, StaleWeight,
    ExcessArm2, Watchdog, Reconnect, AfterWeightReconnect, ReverseEncoder, Silence,
    RemovalOnly, GripOnly, GripLoss, GripBeforeDeadline, GripAtDeadline, GripAfterDeadline, Pass, Rejection
};

uint32_t randomStep(uint32_t& seed) {
    seed ^= seed << 13;
    seed ^= seed >> 17;
    seed ^= seed << 5;
    return seed;
}

void arbitrationChecks(ParcelCase fixture, uint32_t seed = 17) {
    using mentor::Owner;
    using mentor::Safety;
    using mentor::Station;
    std::string replies;
    mentor::TxQueue tx;
    const bool congested = fixture == ParcelCase::CongestedScale;
    mentor::Controller controller(mentor::kSimulatedProfiles, nextToken,
                                  congested ? mentor::TxQueue::emit : output,
                                  congested ? static_cast<void*>(&tx) : static_cast<void*>(&replies));
    const auto sid = handshake(controller, 0);
    unsigned sequence = 0;
    command(controller, "RESET", sid, ++sequence, 0);
    controller.confirmEmptyScale(true);
    command(controller, "TARE", sid, ++sequence, 0);
    tare(controller, 0);
    command(controller, "HB", sid, ++sequence, 10);
    command(controller, "ARM", sid, ++sequence, 10);
    const auto parcel = token(70);
    const auto intake = token(71);
    const auto scale = token(72);
    const auto entry = token(73);
    const auto sorting = token(74);
    const auto camera1 = token(75);
    const auto camera2 = token(76);
    std::string sample;
    controller.observeEncoder(0, 10);
    auto job = [&](const char* phase, const std::string& cycle, unsigned jobId, unsigned phaseId,
                   const std::string& measured, const char* pose, uint32_t now) {
        receive(controller, "V3:JOB:" + sid + ":" + std::to_string(++sequence) + ":" + phase
                + ":" + parcel + ":" + cycle + ":" + token(jobId) + ":" + token(phaseId)
                + ":" + measured + ":" + pose + "\n", now);
    };
    auto belt = [&](const std::string& cycle, uint32_t now) {
        receive(controller, "V3:BELT:" + sid + ":" + std::to_string(++sequence) + ":" + parcel
                + ":" + cycle + ":20\n", now);
    };
    const char* pose1 = "92,80,95,90,90,70";
    const char* pose2 = "87,90,100,80,95,75";
    controller.observeStation(Station::Intake, parcel.c_str(), intake.c_str(), true, true, 310);
    job("T1:PICK:1:INTAKE", intake, 80, 81, "-", pose1, 310);
    assert(controller.owner() == Owner::None);
    controller.observeIntake(parcel.c_str(), intake.c_str(), 500, 310);
    job("T1:PICK:1:INTAKE", intake, 80, 81, "-", pose1, 310);
    assert(controller.owner() == Owner::Arm1 && controller.arm(0).executing);
    job("T3A:PICK:2:SORT", sorting, 82, 83, token(77), pose2, 320);
    belt(entry, 340);
    assert(controller.owner() == Owner::Arm1 && !controller.arm(1).executing);
    if (fixture == ParcelCase::Watchdog || fixture == ParcelCase::Reconnect) {
        if (fixture == ParcelCase::Reconnect) handshake(controller, 341 + randomStep(seed) % 19);
        else command(controller, "HB", sid, ++sequence, 1010 + randomStep(seed) % 100);
        assert(controller.safety() == Safety::Fault && controller.owner() == Owner::None);
        assert(!controller.arm(0).executing && !controller.arm(1).executing);
        assert(controller.beltForward() == 0 && controller.beltReverse() == 0);
        return;
    }
    if (fixture == ParcelCase::StopArm1) {
        const uint32_t stopAt = 341 + randomStep(seed) % 70;
        receive(controller, std::string(randomStep(seed) % 610, 'x') + "\n", stopAt);
        receive(controller, "ST", stopAt);
        assert(controller.safety() != Safety::Fault);
        receive(controller, "OP\n", stopAt);
        assert(controller.safety() == Safety::Fault && !controller.arm(0).executing);
        return;
    }
    for (uint32_t now = 360; now <= 540; now += 20) controller.service(now);
    assert(controller.safety() == Safety::WaitPlace && controller.owner() == Owner::Arm1);
    controller.observeStation(Station::Scale, parcel.c_str(), scale.c_str(), true, true, 540);
    job("T1:PLACE:2:SCALE", scale, 80, 84, "-", pose1, 540);
    assert(controller.safety() == Safety::WaitPlace);
    job("T1:PLACE:1:SCALE", scale, 80, 84, "-", pose1, 540);
    controller.service(560);
    controller.observeStation(Station::Scale, parcel.c_str(), scale.c_str(), true, true, 560);
    controller.service(680);
    assert(controller.safety() == Safety::ArmedIdle && controller.arm(1).simulatedWrites == 0);
    controller.observeStation(Station::Scale, parcel.c_str(), scale.c_str(), true, false, 680);
    assert(!controller.startWeighing(parcel.c_str(), scale.c_str(), 680));
    controller.observeStation(Station::Scale, parcel.c_str(), scale.c_str(), true, true, 680);
    const int reading = fixture == ParcelCase::ExcessArm2 ? 45871 : 23934;
    controller.scaleConversion(reading, 680);
    assert(controller.startWeighing(parcel.c_str(), scale.c_str(), 680));
    for (uint32_t now = 690; now <= 730; now += 10) controller.scaleConversion(reading, now);
    sample = controller.sampleId();
    assert(mentor::validToken(sample.c_str()));
    job("T2:PICK:1:SCALE", scale, 85, 86, sample, pose1, 730);
    assert(controller.owner() == Owner::None);
    assert(!controller.recordWeight(token(99).c_str(), sample.c_str(), 730));
    assert(controller.recordWeight(parcel.c_str(), sample.c_str(), 730));
    if (fixture == ParcelCase::AfterWeightReconnect) {
        const auto newSession = handshake(controller, 740);
        assert(controller.safety() == Safety::Fault && controller.sampleId()[0] == '\0');
        command(controller, "RESET", sid, ++sequence, 740);
        assert(controller.safety() == Safety::Fault);
        command(controller, "RESET", newSession, 1, 740);
        assert(controller.safety() == Safety::Disarmed);
        assert(!controller.recordWeight(parcel.c_str(), sample.c_str(), 740));
        job("T2:PICK:1:SCALE", scale, 85, 86, sample, pose1, 740);
        assert(controller.owner() == Owner::None);
        return;
    }
    if (fixture == ParcelCase::StaleWeight) {
        for (uint32_t now = 750; now <= 2730; now += 20) {
            if (now % 100 == 50) command(controller, "HB", sid, ++sequence, now);
            controller.scaleConversion(reading, now);
        }
        controller.observeStation(Station::Scale, parcel.c_str(), scale.c_str(), true, true, 2730);
        job("T2:PICK:1:SCALE", scale, 85, 86, sample, pose1, 2730);
        assert(controller.owner() == Owner::None && controller.safety() == Safety::ArmedIdle);
        return;
    }
    if (fixture == ParcelCase::UnexpectedRemoval) {
        controller.scaleConversion(1000, 740);
        assert(controller.safety() == Safety::Fault && controller.fault() == mentor::Fault::Scale);
        return;
    }
    if (fixture == ParcelCase::Silence) {
        command(controller, "HB", sid, ++sequence, 900);
        command(controller, "HB", sid, ++sequence, 1100);
        controller.service(1230);
        controller.scaleConversion(reading, 1231);
        assert(!controller.recordWeight(parcel.c_str(), sample.c_str(), 1231));
        job("T2:PICK:1:SCALE", scale, 85, 86, sample, pose1, 1231);
        assert(controller.owner() == Owner::None);
        assert(controller.startWeighing(parcel.c_str(), scale.c_str(), 1231));
        for (uint32_t now = 1240; now <= 1280; now += 10) controller.scaleConversion(reading, now);
        const std::string renewed = controller.sampleId();
        assert(!renewed.empty() && renewed != sample);
        assert(controller.recordWeight(parcel.c_str(), renewed.c_str(), 1280));
        return;
    }
    job("T2:PICK:1:SCALE", scale, 85, 86, sample, congested ? "135,80,95,90,90,70" : pose1, 730);
    assert(controller.beginLift(740));
    if (congested) {
        CongestedWriter writer;
        tx.service(writer);
        assert(writer.bytes.empty());
        command(controller, "HB", sid, ++sequence, 900);
        command(controller, "HB", sid, ++sequence, 1100);
        assert(controller.arm(0).executing);
        constexpr uint32_t arrivedAt = 1170;
        writer.incoming = std::string(mentor::kSerialRxBuffer + 127, 'x') + "\nSTOP\n";
        uint32_t haltedAt = 0;
        for (uint32_t now = arrivedAt; now <= arrivedAt + 50; now += 10) {
            mentor::serviceSerial(controller, tx, writer, [now] { return now; });
            if (controller.safety() == Safety::Fault) {
                haltedAt = now;
                break;
            }
        }
        assert(haltedAt && haltedAt - arrivedAt <= 50 && controller.fault() == mentor::Fault::Stop);
        assert(writer.offset == writer.incoming.size());
        assert(controller.safety() == Safety::Fault && controller.owner() == Owner::None);
        assert(!controller.arm(0).executing && !controller.arm(1).executing && controller.beltForward() == 0);
        writer.budget = 3;
        for (unsigned i = 0; i < 4; ++i) tx.service(writer);
        assert(writer.bytes == "V3:STOPPED\n");
        const auto probe = token(97);
        receive(controller, "V3:STATUS:" + probe + "\n", haltedAt);
        writer.budget = 64;
        tx.service(writer);
        const auto expected = "V3:STOPPED\nV3:STOPSTATUS:" + probe + ":FAULT_LATCHED:0:0:0:0:0\n";
        assert(writer.bytes == expected.substr(0, 11 + 64));
        tx.service(writer);
        assert(writer.bytes == expected);
        return;
    }
    const bool gripBoundary = fixture == ParcelCase::GripBeforeDeadline || fixture == ParcelCase::GripAtDeadline
        || fixture == ParcelCase::GripAfterDeadline;
    if (gripBoundary || fixture == ParcelCase::RemovalOnly || fixture == ParcelCase::GripOnly
            || fixture == ParcelCase::GripLoss) {
        if (fixture == ParcelCase::GripOnly || fixture == ParcelCase::GripLoss) {
            controller.confirmGrip(parcel.c_str(), token(85).c_str(), 740);
        }
        const int liveLoad = fixture == ParcelCase::GripOnly ? reading : 1000;
        controller.scaleConversion(liveLoad, 750);
        if (fixture == ParcelCase::GripLoss) {
            controller.confirmGrip(parcel.c_str(), token(85).c_str(), 750, false);
        } else {
            for (uint32_t now = 760; now < 1740; now += 20) {
                if (now % 100 == 60) command(controller, "HB", sid, ++sequence, now);
                controller.scaleConversion(liveLoad, now);
            }
            assert(controller.safety() == Safety::WaitPlace);
            if (gripBoundary) {
                const uint32_t receivedAt = fixture == ParcelCase::GripBeforeDeadline ? 1739
                    : fixture == ParcelCase::GripAtDeadline ? 1740 : 1741;
                const size_t previousReplies = replies.size();
                // Ingest before calling the controller service for this time.
                controller.confirmGrip(parcel.c_str(), token(85).c_str(), receivedAt);
                if (fixture == ParcelCase::GripBeforeDeadline) {
                    assert(controller.safety() == Safety::WaitPlace && replies.size() == previousReplies);
                    controller.service(1740);
                    assert(controller.safety() == Safety::WaitPlace);
                    assert(replies.find("V3:COMPLETE:", previousReplies) == previousReplies);
                    assert(replies.find(":T2:PICK:1:SCALE:", previousReplies) != std::string::npos);
                    return;
                }
                assert(controller.safety() == Safety::Fault && controller.fault() == mentor::Fault::Scale);
                controller.service(receivedAt);
                controller.observeStation(Station::Entry, parcel.c_str(), entry.c_str(), true, true, receivedAt);
                job("T2:PLACE:1:ENTRY", entry, 85, 87, sample, pose1, receivedAt);
                assert(replies.find("V3:COMPLETE:", previousReplies) == std::string::npos);
                assert(replies.find("V3:ACCEPT:", previousReplies) == std::string::npos);
            } else {
                controller.service(1740);
            }
        }
        assert(controller.safety() == Safety::Fault && controller.fault() == mentor::Fault::Scale);
        assert(replies.find(":T2:PICK:1:SCALE:", replies.find("V3:COMPLETE", replies.find(":T2:PICK:1:SCALE:")))
               == std::string::npos);
        return;
    }
    controller.scaleConversion(1000, 750);
    controller.service(750);
    controller.service(870);
    assert(controller.safety() == Safety::WaitPlace);
    controller.observeStation(Station::Entry, parcel.c_str(), entry.c_str(), true, true, 870);
    job("T2:PLACE:1:ENTRY", entry, 85, 87, sample, pose1, 870);
    assert(controller.safety() == Safety::WaitPlace);  // Removal did not confirm grip.
    controller.confirmGrip(parcel.c_str(), token(85).c_str(), 870);
    job("T2:PLACE:1:ENTRY", entry, 85, 87, sample, pose1, 870);
    command(controller, "HB", sid, ++sequence, 870);
    controller.service(890);
    controller.observeStation(Station::Entry, parcel.c_str(), entry.c_str(), true, true, 890);
    controller.service(1010);
    assert(controller.safety() == Safety::ArmedIdle);
    belt(entry, 1010);
    controller.service(1030);
    assert(controller.owner() == Owner::Conveyor && controller.beltForward() == 10);
    receive(controller, "V3:CANCEL:" + sid + ":" + std::to_string(++sequence) + ":"
            + token(85) + ":" + token(87) + "\n", 1030);
    assert(controller.owner() == Owner::Conveyor);  // A completed arm job cannot cancel the belt.
    if (fixture == ParcelCase::ReverseEncoder) {
        controller.observeEncoder(UINT32_MAX, 1031);
        assert(controller.safety() == Safety::Fault && controller.fault() == mentor::Fault::Station);
        assert(controller.beltForward() == 0);
        return;
    }
    if (fixture == ParcelCase::StopBelt) {
        const uint32_t stopAt = 1031 + randomStep(seed) % 50;
        receive(controller, "STOP\r", stopAt);
        assert(controller.owner() == Owner::Conveyor);
        receive(controller, "\n", stopAt);
        assert(controller.safety() == Safety::Fault && controller.owner() == Owner::None);
        assert(controller.beltForward() == 0 && controller.beltReverse() == 0);
        return;
    }
    controller.observeStation(Station::Sort, parcel.c_str(), sorting.c_str(), true, true, 1030);
    job("T3A:PICK:2:SORT", sorting, 88, 89, sample, pose2, 1030);
    assert(controller.owner() == Owner::Conveyor && controller.arm(1).simulatedWrites == 0);
    controller.observeEncoder(20, 1040);
    controller.service(1040);
    assert(controller.beltForward() == 0 && controller.owner() == Owner::Conveyor);
    controller.service(1340);
    assert(controller.owner() == Owner::None);
    assert(!controller.arm(1).executing);  // Rejected command never runs later.
    job("T3A:PICK:2:SORT", sorting, 88, 89, sample, pose2, 1340);
    assert(controller.owner() == Owner::None);
    controller.observeStation(Station::Camera1, parcel.c_str(), camera1.c_str(), true, true, 1340);
    assert(controller.recordInspection(parcel.c_str(), Station::Camera1, true, 1340));
    belt(camera1, 1340);
    controller.observeEncoder(40, 1370);
    controller.service(1670);
    controller.observeStation(Station::Camera2, parcel.c_str(), camera2.c_str(), true, true, 1670);
    assert(controller.recordInspection(parcel.c_str(), Station::Camera2, fixture != ParcelCase::Rejection, 1670));
    belt(camera2, 1670);
    command(controller, "HB", sid, ++sequence, 1670);
    controller.observeEncoder(60, 1700);
    controller.service(2000);
    job("T3A:PICK:2:SORT", sorting, 88, 89, token(99), pose2, 2000);
    assert(controller.owner() == Owner::None);
    const bool reject = fixture == ParcelCase::Rejection;
    const char* pickPhase = reject ? "T3B:PICK:2:SORT" : "T3A:PICK:2:SORT";
    job(pickPhase, sorting, 88, 89, sample, pose2, 2000);
    assert(controller.owner() == Owner::None);  // Ready station with no confirmed custody.
    controller.observeSortingCustody(parcel.c_str(), scale.c_str(), sample.c_str(), true, 2000);
    job(pickPhase, sorting, 88, 89, sample, pose2, 2000);
    assert(controller.owner() == Owner::None);  // Wrong custody cycle.
    controller.observeSortingCustody(parcel.c_str(), sorting.c_str(), sample.c_str(), true, 0);
    job(pickPhase, sorting, 88, 89, sample, pose2, 2000);
    assert(controller.owner() == Owner::None);  // Exact custody expiry boundary.
    controller.observeSortingCustody(parcel.c_str(), sorting.c_str(), sample.c_str(), true, 2000);
    if (fixture == ParcelCase::ExcessArm2) {
        job("T3A:PICK:2:SORT", sorting, 88, 89, sample, pose2, 2000);
        job("T3B:PICK:2:SORT", sorting, 88, 89, sample, pose2, 2000);
        assert(controller.owner() == Owner::None);
        return;
    }
    job(reject ? "T3A:PICK:2:SORT" : "T3B:PICK:2:SORT", sorting, 88, 89, sample, pose2, 2000);
    assert(controller.owner() == Owner::None);
    job(reject ? "T3B:PICK:2:SORT" : "T3A:PICK:2:SORT", sorting, 88, 89, sample, pose2, 2000);
    assert(controller.owner() == Owner::Arm2);
    if (fixture == ParcelCase::StopArm2) {
        const uint32_t stopAt = 2001 + randomStep(seed) % 80;
        receive(controller, "V3:JOB:unfinished" + std::string("\0\nSTOP\n", 7), stopAt);
        assert(controller.safety() == Safety::Fault && controller.owner() == Owner::None);
        assert(!controller.arm(0).executing && !controller.arm(1).executing);
        assert(controller.beltForward() == 0 && controller.beltReverse() == 0);
        return;
    }
    for (uint32_t now = 2020; now <= 2240; now += 20) controller.service(now);
    const auto destination = token(90);
    controller.observeStation(reject ? Station::ZoneB : Station::ZoneA,
                              parcel.c_str(), destination.c_str(), true, true, 2240);
    job(reject ? "T3B:PLACE:2:B" : "T3A:PLACE:2:A", destination, 88, 91, sample, pose2, 2240);
    controller.service(2260);
    controller.observeStation(reject ? Station::ZoneB : Station::ZoneA,
                              parcel.c_str(), destination.c_str(), true, true, 2260);
    controller.service(2380);
    assert(!controller.finishParcel(parcel.c_str(), false, 2380));
    assert(controller.finishParcel(parcel.c_str(), true, 2380));
    assert(controller.safety() == Safety::ArmedIdle && controller.owner() == Owner::None);
}

void scaleChecks() {
    mentor::Scale scale;
    scale.startTare(100);
    for (uint32_t now = 100; now < 109; ++now) {
        scale.conversion(1000, now);
        scale.conversion(1000, now);
    }
    assert(!scale.tareValid());
    scale.conversion(1000, 109);
    assert(scale.tareValid());
    assert(scale.startAcquisition(110));
    for (uint32_t now = 110; now < 115; ++now) scale.conversion(23934, now);
    const double grams = scale.grams();
    assert(scale.live(114) && grams > 229 && grams < 231);
    scale.conversion(23950, 400);
    assert(!scale.silent(899) && scale.silent(900));
    assert(scale.grams() == grams && scale.live(2113) && !scale.live(2114));
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && strcmp(argv[1], "--negative-control") == 0) {
        assert(false && "Mentor v3 native assertion negative control");
        return 0;
    }
    mentor::Framer reader;
    mentor::Frame frame;
    mentor::Authority authority(nextToken);
    uint32_t seq = 0;
    const std::string client(32, 'a');
    const std::string newClient(32, 'b');
    const auto firstChallenge = token(1);
    const auto firstSession = token(2);
    assert(feed(reader, frame, "V3:HEL") == FrameResult::Waiting);
    assert(feed(reader, frame, "LO:" + client + "\r\n") == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Challenge);
    assert(authority.challenge() == firstChallenge);
    const auto confirmation = "V3:SESSION:" + client + ":" + firstChallenge + "\n";
    assert(feed(reader, frame, confirmation) == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Session);
    assert(authority.session() == firstSession);
    assert(authority.handle(frame, seq) == AuthorityResult::Rejected);

    const auto prefix = "V3:HB:" + firstSession + ":";
    assert(feed(reader, frame, prefix + "3\n") == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Command && seq == 3);
    assert(authority.handle(frame, seq) == AuthorityResult::Rejected);
    for (const auto invalid : {"2", "03", "0", "4294967296"}) {
        assert(feed(reader, frame, prefix + invalid + "\n") == FrameResult::Version3);
        assert(authority.handle(frame, seq) == AuthorityResult::Rejected);
    }
    assert(feed(reader, frame, prefix + "4294967295\n") == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Command && seq == UINT32_MAX);
    assert(feed(reader, frame, "V3:HELLO:" + newClient + "\n") == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Challenge);
    assert(feed(reader, frame, confirmation) == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Rejected);
    assert(feed(reader, frame, prefix + "4\n") == FrameResult::Version3);
    assert(authority.handle(frame, seq) == AuthorityResult::Rejected);

    assert(feed(reader, frame, std::string(601, 'x') + "STOP\n") == FrameResult::Malformed);
    assert(feed(reader, frame, "STOP\r\n") == FrameResult::Stop);
    assert(feed(reader, frame, "STOP:extra\n") == FrameResult::Malformed);
    assert(feed(reader, frame, prefix + "5") == FrameResult::Waiting);
    assert(feed(reader, frame, std::string("\0\n", 2)) == FrameResult::Malformed);
    assert(feed(reader, frame, "STOP\n") == FrameResult::Stop);
    safetyChecks();
    trajectoryChecks();
    scaleChecks();
    arbitrationChecks(ParcelCase::StopArm1);
    arbitrationChecks(ParcelCase::StopArm2);
    arbitrationChecks(ParcelCase::StopBelt);
    arbitrationChecks(ParcelCase::CongestedScale);
    arbitrationChecks(ParcelCase::UnexpectedRemoval);
    arbitrationChecks(ParcelCase::StaleWeight);
    arbitrationChecks(ParcelCase::ExcessArm2);
    arbitrationChecks(ParcelCase::ReverseEncoder);
    arbitrationChecks(ParcelCase::Silence);
    arbitrationChecks(ParcelCase::AfterWeightReconnect);
    arbitrationChecks(ParcelCase::RemovalOnly);
    arbitrationChecks(ParcelCase::GripOnly);
    arbitrationChecks(ParcelCase::GripLoss);
    arbitrationChecks(ParcelCase::GripBeforeDeadline);
    arbitrationChecks(ParcelCase::GripAtDeadline);
    arbitrationChecks(ParcelCase::GripAfterDeadline);
    arbitrationChecks(ParcelCase::Pass);
    arbitrationChecks(ParcelCase::Rejection);
    const ParcelCase faultCases[] = {
        ParcelCase::StopArm1, ParcelCase::StopArm2, ParcelCase::StopBelt, ParcelCase::CongestedScale,
        ParcelCase::UnexpectedRemoval, ParcelCase::StaleWeight, ParcelCase::Watchdog, ParcelCase::Reconnect,
    };
    for (uint32_t seed = 1; seed <= 1000; ++seed) {
        uint32_t selection = seed * 0x9e3779b9u;
        arbitrationChecks(faultCases[randomStep(selection) % 8], selection);
    }
}
