#include "controller.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

namespace mentor {
namespace {

constexpr uint32_t kStationFreshMs = 2000;
constexpr uint32_t kEncoderQuietMs = 300;
constexpr uint32_t kBeltDeadlineMs = 10000;
constexpr uint32_t kLiftMs = 1000;
constexpr unsigned kArm1Grams = 500;  // Simulation fixtures only.
constexpr unsigned kArm2Grams = 400;

const char* const kStationNames[] = {"INTAKE", "SCALE", "ENTRY", "CAMERA1", "CAMERA2", "SORT", "A", "B"};
struct Route {
    const char* name;
    size_t arm;
    Station source;
    Station destination;
};
const Route kRoutes[] = {
    {"T1", 0, Station::Intake, Station::Scale},
    {"T2", 0, Station::Scale, Station::Entry},
    {"T3A", 1, Station::Sort, Station::ZoneA},
    {"T3B", 1, Station::Sort, Station::ZoneB},
};
const Station kBeltSources[] = {Station::Entry, Station::Camera1, Station::Camera2};

bool equals(const char* left, const char* right) {
    return strcmp(left, right) == 0;
}

bool validProfile(const ArmConfig& arm) {
    if (arm.bus >= 2 || arm.address < 8 || arm.address > 0x77) return false;
    uint16_t used = 0;
    for (size_t i = 0; i < kJoints; ++i) {
        if (arm.channels[i] >= 16 || arm.high[i] > 180
                || arm.low[i] > arm.start[i] || arm.start[i] > arm.high[i]) return false;
        const uint16_t bit = uint16_t(1) << arm.channels[i];
        if (used & bit) return false;
        used |= bit;
    }
    return true;
}

const char* name(Safety state) {
    switch (state) {
        case Safety::Disarmed: return "DISARMED";
        case Safety::Taring: return "TARING";
        case Safety::ArmedIdle: return "ARMED_IDLE";
        case Safety::ArmExecuting: return "ARM_EXECUTING";
        case Safety::WaitPlace: return "WAIT_PLACE";
        case Safety::Conveying: return "CONVEYING";
        case Safety::Hold: return "HOLD";
        case Safety::Fault: return "FAULT_LATCHED";
    }
    return "UNKNOWN";
}

}  // namespace

// Artificial device identities and starting poses, independent of Mentor wiring.
const ArmConfig kSimulatedProfiles[kArms] = {
    {0, 0x41, {0, 1, 2, 3, 4, 5}, {20, 20, 20, 20, 20, 20},
     {160, 160, 160, 160, 160, 160}, {90, 80, 95, 90, 90, 70}},
    {1, 0x42, {6, 7, 8, 9, 10, 11}, {30, 30, 30, 30, 30, 30},
     {150, 150, 150, 150, 150, 150}, {85, 90, 100, 80, 95, 75}},
};

Controller::Controller(const ArmConfig (&profiles)[kArms], Authority::TokenProvider tokens,
                       Emit emit, void* context)
    : authority_(tokens), tokens_(tokens), emit_(emit), context_(context) {
    for (size_t i = 0; i < kArms; ++i) arms_[i].config = profiles[i];
    profilesValid_ = validProfile(profiles[0]) && validProfile(profiles[1])
        && (profiles[0].bus != profiles[1].bus || profiles[0].address != profiles[1].address);
}

void Controller::send(const char* format, ...) const {
    char output[kMaxFrame + 2];
    va_list args;
    va_start(args, format);
    const int size = vsnprintf(output, sizeof(output), format, args);
    va_end(args);
    if (size > 0 && static_cast<size_t>(size) < sizeof(output)) {
        emit_(context_, output, static_cast<size_t>(size));
    }
}

void Controller::receive(uint8_t byte, uint32_t now) {
    service(now);
    Frame frame;
    switch (framer_.feed(byte, frame)) {
        case FrameResult::Stop:
            latch(Fault::Stop);
            send("V3:STOPPED\n");
            return;
        case FrameResult::Version3:
            break;
        default:
            return;
    }

    if (equals(frame.verb, "STATUS") && frame.count == 1 && validToken(frame.args[0])) {
        send("V3:STOPSTATUS:%s:%s:%u:%u:%u:%u:%u\n", frame.args[0], name(safety_),
             static_cast<unsigned>(arms_[0].executing), static_cast<unsigned>(arms_[1].executing),
             static_cast<unsigned>(beltForward_), static_cast<unsigned>(beltReverse_),
             static_cast<unsigned>(owner_));
        return;
    }
    if (equals(frame.verb, "HELLO") && frame.count == 1 && validToken(frame.args[0])
            && safety_ != Safety::Fault && (safety_ != Safety::Disarmed || resetDone_)) {
        latch(Fault::AuthorityLost);
    }
    uint32_t sequence = 0;
    switch (authority_.handle(frame, sequence)) {
        case AuthorityResult::Revoked:
            latch(Fault::AuthorityLost);
            break;
        case AuthorityResult::Challenge:
            send("V3:CHALLENGE:%s:%s\n", authority_.client(), authority_.challenge());
            break;
        case AuthorityResult::Session:
            send("V3:SESSION:%s:%s:%s\n", authority_.client(), authority_.challenge(), authority_.session());
            break;
        case AuthorityResult::Command:
            command(frame, now, sequence);
            break;
        case AuthorityResult::Rejected:
            break;
    }
}

void Controller::clearOperationalState() {
    beltForward_ = beltReverse_ = 0;
    owner_ = Owner::None;
    emptyScale_ = resetDone_ = heartbeatSeen_ = false;
    operation_ = Operation{};
    parcel_[0] = '\0';
    completedTransfers_ = 0;
    encoderKnown_ = false;
    scale_.clear();
    weighingCycle_[0] = sampleId_[0] = historicalSample_[0] = '\0';
    historicalGrams_ = 0;
    intake_ = StationProof{};
    intakeGrams_ = 0;
    lift_ = removalSeen_ = grip_ = pickCompletionPending_ = false;
    beltLeg_ = 0;
    qrRecorded_ = inspectionRecorded_ = qualityAccepted_ = false;
    sortingCustody_ = StationProof{};
    sortingSample_[0] = '\0';
    for (auto& station : stations_) station = StationProof{};
    for (auto& arm : arms_) arm.executing = arm.poseValid = false;
}

void Controller::latch(Fault reason) {
    clearOperationalState();
    authority_.invalidate();
    if (safety_ != Safety::Fault) fault_ = reason;
    safety_ = Safety::Fault;
}

void Controller::linkLost() {
    authority_.invalidate();
    latch(Fault::AuthorityLost);
}

void Controller::armFault() {
    latch(Fault::Arm);
}

void Controller::confirmEmptyScale(bool empty) {
    // Injected observation, never inferred from reset or completion.
    emptyScale_ = empty;
    if (!empty && safety_ == Safety::Taring) {
        scale_.clear();
        safety_ = Safety::Disarmed;
    }
}

void Controller::scaleConversion(int32_t raw, uint32_t now) {
    if (safety_ == Safety::Fault) return;
    service(now);
    if (safety_ == Safety::Fault) return;
    scale_.conversion(raw, now);
    if (safety_ == Safety::Taring && scale_.tareValid()) {
        safety_ = Safety::Disarmed;
    }
    if (sampleId_[0] && completedTransfers_ == 1 && scale_.latestGrams() <= kStableGrams) {
        if (!lift_ || (!removalSeen_ && now - liftStarted_ >= kLiftMs)) {
            latch(Fault::Scale);
            return;
        }
        removalSeen_ = true;
    }
    if (!sampleId_[0] && weighingCycle_[0] && scale_.live(now)) {
        if (!tokens_(sampleId_) || !validToken(sampleId_)) {
            latch(Fault::Scale);
            return;
        }
        send("V3:WEIGHT:%s:%s:SCALE:%s:%s:%.3f\n", authority_.session(), parcel_, weighingCycle_,
             sampleId_, scale_.grams());
    }
}

bool Controller::proofMatches(Station station, const char* parcel, const char* cycle,
                              uint32_t now, bool clear) const {
    const auto& proof = stations_[static_cast<size_t>(station)];
    return proof.ready && (!clear || proof.clear) && now - proof.observed < kStationFreshMs
        && equals(proof.parcel, parcel) && equals(proof.cycle, cycle);
}

bool Controller::startWeighing(const char* parcel, const char* cycle, uint32_t now) {
    if (safety_ != Safety::ArmedIdle || completedTransfers_ != 1 || historicalSample_[0] || !equals(parcel, parcel_)
            || !proofMatches(Station::Scale, parcel, cycle, now, true) || !scale_.startAcquisition(now)) {
        return false;
    }
    strcpy(weighingCycle_, cycle);
    sampleId_[0] = historicalSample_[0] = '\0';
    historicalGrams_ = 0;
    return true;
}

bool Controller::recordWeight(const char* parcel, const char* sample, uint32_t now) {
    if (!sampleId_[0] || !scale_.live(now) || !equals(parcel, parcel_) || !equals(sample, sampleId_)) return false;
    strcpy(historicalSample_, sampleId_);
    historicalGrams_ = scale_.grams();
    return true;
}

bool Controller::beginLift(uint32_t now) {
    if (safety_ != Safety::ArmExecuting || operation_.transfer != 1 || operation_.place
            || lift_ || !scale_.live(now) || scale_.silent(now)) return false;
    lift_ = true;
    liftStarted_ = now;
    return true;
}

void Controller::confirmGrip(const char* parcel, const char* job, uint32_t now, bool gripping) {
    if ((safety_ == Safety::ArmExecuting || safety_ == Safety::WaitPlace)
            && operation_.transfer == 1 && lift_
            && equals(operation_.parcel, parcel) && equals(operation_.job, job)) {
        if ((gripping && !operation_.place && now - liftStarted_ >= kLiftMs)
                || (!gripping && grip_)) latch(Fault::Scale);
        else grip_ = gripping;
    }
}

bool Controller::liftEvidenceExpired(uint32_t now) const {
    return lift_ && (!removalSeen_ || !grip_) && now - liftStarted_ >= kLiftMs;
}

void Controller::observeIntake(const char* parcel, const char* cycle, unsigned massCeilingGrams, uint32_t now) {
    if (!validToken(parcel) || !validToken(cycle)) return;
    strcpy(intake_.parcel, parcel);
    strcpy(intake_.cycle, cycle);
    intake_.observed = now;
    intakeGrams_ = massCeilingGrams;
}

bool Controller::recordInspection(const char* parcel, Station station, bool accepted, uint32_t now) {
    if (!equals(parcel, parcel_) || safety_ != Safety::ArmedIdle) return false;
    const bool qr = station == Station::Camera1 && beltLeg_ == 1 && !qrRecorded_;
    const bool damage = station == Station::Camera2 && beltLeg_ == 2 && qrRecorded_ && !inspectionRecorded_;
    if (!qr && !damage) return false;
    const auto& proof = stations_[static_cast<size_t>(station)];
    if (!proofMatches(station, parcel, proof.cycle, now, false)) return false;
    if (qr) {
        qrRecorded_ = true;
        qualityAccepted_ = accepted;
    } else {
        inspectionRecorded_ = true;
        qualityAccepted_ = qualityAccepted_ && accepted;
    }
    return true;
}

void Controller::observeSortingCustody(const char* parcel, const char* cycle, const char* sample,
                                       bool present, uint32_t now) {
    sortingCustody_ = StationProof{};
    sortingSample_[0] = '\0';
    if (beltLeg_ != 3 || !present || !validToken(parcel) || !validToken(cycle)
            || !validToken(sample) || !equals(parcel_, parcel) || !equals(historicalSample_, sample)) return;
    strcpy(sortingCustody_.parcel, parcel);
    strcpy(sortingCustody_.cycle, cycle);
    strcpy(sortingSample_, sample);
    sortingCustody_.observed = now;
    sortingCustody_.ready = true;
}

bool Controller::finishParcel(const char* parcel, bool outcomePersisted, uint32_t now) {
    if (!outcomePersisted || safety_ != Safety::ArmedIdle || completedTransfers_ != 3
            || !equals(parcel_, parcel)
            || !proofMatches(operation_.station, parcel, operation_.cycle, now, true)) return false;
    operation_ = Operation{};
    parcel_[0] = weighingCycle_[0] = sampleId_[0] = historicalSample_[0] = '\0';
    historicalGrams_ = 0;
    scale_.invalidateSample();
    completedTransfers_ = beltLeg_ = 0;
    lift_ = removalSeen_ = grip_ = pickCompletionPending_ = false;
    qrRecorded_ = inspectionRecorded_ = qualityAccepted_ = false;
    for (auto& station : stations_) station = StationProof{};
    intake_ = StationProof{};
    intakeGrams_ = 0;
    sortingCustody_ = StationProof{};
    sortingSample_[0] = '\0';
    return true;
}

void Controller::service(uint32_t now) {
    if ((safety_ == Safety::ArmedIdle || safety_ == Safety::ArmExecuting
            || safety_ == Safety::WaitPlace || safety_ == Safety::Conveying
            || safety_ == Safety::Hold) && now - heartbeatAt_ >= kWatchdogMs) {
        latch(Fault::Watchdog);
    }
    if (safety_ == Safety::Taring && (scale_.silent(now) || scale_.timedOut(now))) {
        scale_.clear();
        safety_ = Safety::Disarmed;
    }
    if (scale_.acquiring() && (scale_.silent(now) || scale_.timedOut(now))) {
        scale_.invalidateSample();
        scale_.cancelAcquisition();
        safety_ = Safety::Hold;
    }
    if (scale_.acquiring() && !proofMatches(Station::Scale, parcel_, weighingCycle_, now, true)) {
        scale_.invalidateSample();
        scale_.cancelAcquisition();
    }
    if (safety_ == Safety::ArmedIdle && completedTransfers_ == 1 && scale_.silent(now)) {
        scale_.invalidateSample();
        sampleId_[0] = historicalSample_[0] = '\0';
    }
    if ((safety_ == Safety::ArmExecuting || safety_ == Safety::WaitPlace) && operation_.transfer == 1
            && (scale_.silent(now) || (!lift_ && !scale_.live(now)) || liftEvidenceExpired(now))) {
        latch(Fault::Scale);
    }
    if ((safety_ == Safety::ArmExecuting || safety_ == Safety::WaitPlace)
            && (!encoderKnown_ || now - encoderChanged_ < kEncoderQuietMs)) latch(Fault::Station);
    motion(now);
}

void Controller::status() const {
    send("V3:STATUS:%s:%s:%u:%u:%u:%u:%u:%u\n", authority_.session(), name(safety_),
         static_cast<unsigned>(fault_), static_cast<unsigned>(owner_),
         static_cast<unsigned>(arms_[0].poseValid), static_cast<unsigned>(arms_[1].poseValid),
         static_cast<unsigned>(beltForward_), static_cast<unsigned>(beltReverse_));
}

void Controller::command(const Frame& frame, uint32_t now, uint32_t sequence) {
    if (equals(frame.verb, "JOB")) {
        job(frame, sequence, now);
        return;
    }
    if (equals(frame.verb, "BELT")) {
        belt(frame, now);
        return;
    }
    if (equals(frame.verb, "CANCEL") && frame.count == 4
            && (owner_ == Owner::Arm1 || owner_ == Owner::Arm2)
            && operation_.job[0] && equals(operation_.job, frame.args[2])
            && equals(operation_.token, frame.args[3])) {
        latch(Fault::Stop);
        send("V3:STOPPED\n");
        return;
    }
    if (frame.count != 2) return;
    if (equals(frame.verb, "STATUS")) {
        status();
    } else if (equals(frame.verb, "HB") && safety_ != Safety::Fault) {
        heartbeatSeen_ = true;
        heartbeatAt_ = now;
    } else if (equals(frame.verb, "RESET")
            && (safety_ == Safety::Disarmed || safety_ == Safety::Fault || safety_ == Safety::Hold)) {
        clearOperationalState();
        safety_ = Safety::Disarmed;
        resetDone_ = true;
    } else if (equals(frame.verb, "TARE") && safety_ == Safety::Disarmed && resetDone_ && emptyScale_) {
        scale_.startTare(now);
        safety_ = Safety::Taring;
    } else if (equals(frame.verb, "ARM") && safety_ == Safety::Disarmed && profilesValid_
            && resetDone_ && scale_.tareValid() && heartbeatSeen_ && now - heartbeatAt_ < kWatchdogMs) {
        for (auto& arm : arms_) {
            for (size_t i = 0; i < kJoints; ++i) arm.position[i] = arm.config.start[i];
            arm.poseValid = true;
        }
        safety_ = Safety::ArmedIdle;
    }
}

bool Controller::sourceEvidence(unsigned transfer, const Frame& frame, uint32_t now) const {
    if (transfer == 0) {
        return intakeGrams_ && intakeGrams_ <= kArm1Grams && now - intake_.observed < kStationFreshMs
            && equals(intake_.parcel, frame.args[6]) && equals(intake_.cycle, frame.args[7])
            && proofMatches(Station::Intake, frame.args[6], frame.args[7], now, true);
    }
    if (!historicalSample_[0] || !equals(historicalSample_, frame.args[10])) return false;
    if (transfer == 1) {
        return scale_.live(now) && !scale_.silent(now) && equals(sampleId_, historicalSample_)
            && historicalGrams_ <= kArm1Grams && equals(weighingCycle_, frame.args[7])
            && proofMatches(Station::Scale, frame.args[6], frame.args[7], now, true);
    }
    return beltLeg_ == 3 && inspectionRecorded_ && historicalGrams_ <= kArm2Grams
        && sortingCustody_.ready && now - sortingCustody_.observed < kStationFreshMs
        && equals(sortingCustody_.parcel, frame.args[6]) && equals(sortingCustody_.cycle, frame.args[7])
        && equals(sortingSample_, frame.args[10])
        && (transfer == 2 ? qualityAccepted_ : !qualityAccepted_);
}

void Controller::observeStation(Station station, const char* parcel, const char* cycle,
                                bool ready, bool clear, uint32_t now) {
    if (station >= Station::Count || !validToken(parcel) || !validToken(cycle)) return;
    auto& proof = stations_[static_cast<size_t>(station)];
    strcpy(proof.parcel, parcel);
    strcpy(proof.cycle, cycle);
    proof.ready = ready;
    proof.clear = clear;
    proof.observed = now;
}

void Controller::observeEncoder(uint32_t count, uint32_t now) {
    if (owner_ == Owner::Conveyor && encoderKnown_ && count - encoder_ > 1000) {
        // Reject reverse or implausible jumps without losing a legitimate counter rollover.
        latch(Fault::Station);
        return;
    }
    if (!encoderKnown_ || encoder_ != count) encoderChanged_ = now;
    encoderKnown_ = true;
    encoder_ = count;
}

void Controller::job(const Frame& frame, uint32_t sequence, uint32_t now) {
    // session, seq, transfer, phase, arm, station, parcel, cycle, job, token, sample, waypoints
    if (frame.count != 12 || (safety_ != Safety::ArmedIdle && safety_ != Safety::WaitPlace)
            || !encoderKnown_ || beltForward_ || beltReverse_ || now - encoderChanged_ < kEncoderQuietMs) return;
    unsigned transfer = 0;
    while (transfer < 4 && !equals(frame.args[2], kRoutes[transfer].name)) ++transfer;
    if (transfer == 4) return;
    const bool place = equals(frame.args[3], "PLACE");
    if (!place && !equals(frame.args[3], "PICK")) return;
    const auto& route = kRoutes[transfer];
    const Station station = place ? route.destination : route.source;
    if (!equals(frame.args[4], route.arm == 0 ? "1" : "2")
            || !equals(frame.args[5], kStationNames[static_cast<size_t>(station)])) return;
    for (size_t i = 6; i < 10; ++i) if (!validToken(frame.args[i])) return;
    if (transfer == 0 ? !equals(frame.args[10], "-") : !validToken(frame.args[10])) return;
    const auto& proof = stations_[static_cast<size_t>(station)];
    if (!proof.ready || now - proof.observed >= kStationFreshMs
            || !equals(proof.parcel, frame.args[6]) || !equals(proof.cycle, frame.args[7])) return;
    const auto expectedOwner = route.arm == 0 ? Owner::Arm1 : Owner::Arm2;
    if (place) {
        if (safety_ != Safety::WaitPlace || owner_ != expectedOwner || operation_.transfer != transfer
                || !equals(operation_.parcel, frame.args[6]) || !equals(operation_.job, frame.args[8])
                || equals(operation_.token, frame.args[9]) || !equals(operation_.sample, frame.args[10])) return;
        if (transfer == 1 && (pickCompletionPending_ || !removalSeen_ || !grip_)) return;
    } else {
        const unsigned expectedStages = transfer < 2 ? transfer : 2;
        if (owner_ != Owner::None || completedTransfers_ != expectedStages
                || (parcel_[0] && !equals(parcel_, frame.args[6])) || !sourceEvidence(transfer, frame, now)) return;
    }
    if (!trajectories_[route.arm].start(arms_[route.arm], frame.args[11], now)) return;
    if (place) stations_[static_cast<size_t>(station)].clear = false;
    if (!parcel_[0]) strcpy(parcel_, frame.args[6]);
    owner_ = expectedOwner;
    safety_ = Safety::ArmExecuting;
    operation_.transfer = transfer;
    operation_.armIndex = route.arm;
    operation_.place = place;
    operation_.station = station;
    operation_.sequence = sequence;
    strcpy(operation_.parcel, frame.args[6]);
    strcpy(operation_.cycle, frame.args[7]);
    strcpy(operation_.job, frame.args[8]);
    strcpy(operation_.token, frame.args[9]);
    strcpy(operation_.sample, frame.args[10]);
    phaseEvent("ACCEPT", authority_.session());
}

void Controller::phaseEvent(const char* kind, const char* session) const {
    const auto& op = operation_;
    send("V3:%s:%s:%lu:%s:%s:%u:%s:%s:%s:%s:%s:%s\n", kind, session,
         static_cast<unsigned long>(op.sequence), kRoutes[op.transfer].name, op.place ? "PLACE" : "PICK",
         static_cast<unsigned>(op.armIndex + 1), kStationNames[static_cast<size_t>(op.station)],
         op.parcel, op.cycle, op.job, op.token, op.sample);
}

void Controller::belt(const Frame& frame, uint32_t now) {
    // session, seq, parcel, entry cycle, positive encoder displacement
    uint32_t target = 0;
    if (frame.count != 5 || safety_ != Safety::ArmedIdle || owner_ != Owner::None || completedTransfers_ != 2
            || beltLeg_ >= 3 || (beltLeg_ == 1 && !qrRecorded_) || (beltLeg_ == 2 && !inspectionRecorded_)
            || !equals(frame.args[2], parcel_)
            || !proofMatches(kBeltSources[beltLeg_], frame.args[2], frame.args[3], now, true)
            || !encoderKnown_ || now - encoderChanged_ < kEncoderQuietMs
            || !parseSequence(frame.args[4], target) || target > 1000) return;
    owner_ = Owner::Conveyor;
    safety_ = Safety::Conveying;
    beltOrigin_ = beltPrevious_ = encoder_;
    beltTarget_ = target;
    beltStarted_ = beltTick_ = now;
    beltIntegral_ = 0;
}

void Controller::completePick(uint32_t now) {
    if (operation_.transfer == 1) {
        if (!lift_ || liftEvidenceExpired(now)) {
            latch(Fault::Scale);
            return;
        }
        // Both flags can only be established by evidence received within the lift window.
        if (!removalSeen_ || !grip_) return;
    }
    pickCompletionPending_ = false;
    phaseEvent("COMPLETE", authority_.session());
}

void Controller::motion(uint32_t now) {
    if (safety_ == Safety::WaitPlace && pickCompletionPending_) completePick(now);
    if (safety_ == Safety::ArmExecuting) {
        const auto index = operation_.armIndex;
        const auto result = trajectories_[index].tick(arms_[index], now);
        if (result == Trajectory::Tick::Timeout) {
            latch(Fault::MotionTimeout);
        } else if (result == Trajectory::Tick::Complete) {
            if (operation_.place) {
                const auto& proof = stations_[static_cast<size_t>(operation_.station)];
                if (!proof.clear || now - proof.observed >= kStationFreshMs
                        || !equals(proof.parcel, operation_.parcel) || !equals(proof.cycle, operation_.cycle)) {
                    latch(Fault::Station);
                    return;
                }
                ++completedTransfers_;
                owner_ = Owner::None;
                safety_ = Safety::ArmedIdle;
                phaseEvent("COMPLETE", authority_.session());
            } else {
                safety_ = Safety::WaitPlace;
                pickCompletionPending_ = true;
                completePick(now);
            }
        }
    } else if (safety_ == Safety::Conveying) {
        if (now - beltStarted_ >= kBeltDeadlineMs) {
            latch(Fault::MotionTimeout);
        } else if (encoder_ - beltOrigin_ >= beltTarget_) {
            beltForward_ = beltReverse_ = 0;
            if (now - encoderChanged_ >= kEncoderQuietMs) {
                ++beltLeg_;
                owner_ = Owner::None;
                safety_ = Safety::ArmedIdle;
            }
        } else if (now - beltTick_ >= 20) {
            const int error = static_cast<int>(beltTarget_ - (encoder_ - beltOrigin_));
            beltIntegral_ += error;
            if (beltIntegral_ > 1000) beltIntegral_ = 1000;
            const uint32_t movement = encoder_ - beltPrevious_;
            int target = 2 * error + beltIntegral_ / 10 - static_cast<int>(movement > 100 ? 100 : movement);
            if (target > 100) target = 100;
            if (target < 0) target = 0;
            const int current = beltForward_;
            if (target > current + 10) target = current + 10;
            if (target < current - 10) target = current - 10;
            beltForward_ = static_cast<uint8_t>(target);
            beltPrevious_ = encoder_;
            beltTick_ = now;
        }
    }
}

}  // namespace mentor
