#ifndef MENTOR_CONTROL_CONTROLLER_H
#define MENTOR_CONTROL_CONTROLLER_H

#include "protocol.h"
#include "scale.h"
#include "trajectory.h"

#if defined(MENTOR_ENABLE_PHYSICAL_OUTPUTS)
#error "Phase 3 Mentor firmware supports simulated actuator outputs only"
#endif

namespace mentor {

constexpr size_t kArms = 2;
constexpr uint32_t kWatchdogMs = 1000;

enum class Safety { Disarmed, Taring, ArmedIdle, ArmExecuting, WaitPlace, Conveying, Hold, Fault };
enum class Owner { None, Arm1, Arm2, Conveyor };
enum class Fault { None, Stop, AuthorityLost, Watchdog, Arm, MotionTimeout, Station, Scale };
enum class Station { Intake, Scale, Entry, Camera1, Camera2, Sort, ZoneA, ZoneB, Count };

struct ArmConfig {
    uint8_t bus;
    uint8_t address;
    uint8_t channels[kJoints];
    uint8_t low[kJoints];
    uint8_t high[kJoints];
    uint8_t start[kJoints];
};

struct ArmState {
    ArmConfig config;
    float position[kJoints] = {};
    bool poseValid = false;
    bool executing = false;
    uint32_t simulatedWrites = 0;
};

class Controller {
public:
    using Emit = void (*)(void*, const char*, size_t);
    Controller(const ArmConfig (&profiles)[kArms], Authority::TokenProvider tokens,
               Emit emit, void* context = nullptr);

    void receive(uint8_t byte, uint32_t now);
    void service(uint32_t now);
    void linkLost();
    void armFault();
    void confirmEmptyScale(bool empty);
    void scaleConversion(int32_t raw, uint32_t now);
    bool startWeighing(const char* parcel, const char* cycle, uint32_t now);
    bool recordWeight(const char* parcel, const char* sample, uint32_t now);
    bool beginLift(uint32_t now);
    void confirmGrip(const char* parcel, const char* job, uint32_t now, bool gripping = true);
    void observeIntake(const char* parcel, const char* cycle, unsigned massCeilingGrams, uint32_t now);
    bool recordInspection(const char* parcel, Station station, bool accepted, uint32_t now);
    void observeSortingCustody(const char* parcel, const char* cycle, const char* sample,
                               bool present, uint32_t now);
    bool finishParcel(const char* parcel, bool outcomePersisted, uint32_t now);
    void observeStation(Station station, const char* parcel, const char* cycle,
                        bool ready, bool clear, uint32_t now);
    void observeEncoder(uint32_t count, uint32_t now);

    Safety safety() const { return safety_; }
    Fault fault() const { return fault_; }
    Owner owner() const { return owner_; }
    const ArmState& arm(size_t index) const { return arms_[index]; }
    uint8_t beltForward() const { return beltForward_; }
    uint8_t beltReverse() const { return beltReverse_; }
    bool tareValid() const { return scale_.tareValid(); }
    const char* sampleId() const { return sampleId_; }

private:
    void latch(Fault reason);
    void clearOperationalState();
    void command(const Frame& frame, uint32_t now, uint32_t sequence);
    void send(const char* format, ...) const;
    void status() const;
    void job(const Frame& frame, uint32_t sequence, uint32_t now);
    void belt(const Frame& frame, uint32_t now);
    void motion(uint32_t now);
    bool liftEvidenceExpired(uint32_t now) const;
    void completePick(uint32_t now);
    void phaseEvent(const char* kind, const char* session) const;
    bool sourceEvidence(unsigned transfer, const Frame& frame, uint32_t now) const;
    bool proofMatches(Station station, const char* parcel, const char* cycle, uint32_t now, bool clear) const;

    struct StationProof {
        char parcel[kTokenLength + 1] = {};
        char cycle[kTokenLength + 1] = {};
        bool ready = false;
        bool clear = false;
        uint32_t observed = 0;
    };
    struct Operation {
        unsigned transfer = 0;
        bool place = false;
        size_t armIndex = 0;
        Station station = Station::Intake;
        uint32_t sequence = 0;
        char parcel[kTokenLength + 1] = {};
        char cycle[kTokenLength + 1] = {};
        char job[kTokenLength + 1] = {};
        char token[kTokenLength + 1] = {};
        char sample[kTokenLength + 1] = {};
    };

    Framer framer_;
    Authority authority_;
    Authority::TokenProvider tokens_;
    Emit emit_;
    void* context_;
    ArmState arms_[kArms] = {};
    bool profilesValid_ = false;
    Safety safety_ = Safety::Disarmed;
    Owner owner_ = Owner::None;
    Fault fault_ = Fault::None;
    bool resetDone_ = false;
    bool emptyScale_ = false;
    bool heartbeatSeen_ = false;
    uint32_t heartbeatAt_ = 0;
    uint8_t beltForward_ = 0;
    uint8_t beltReverse_ = 0;
    StationProof stations_[static_cast<size_t>(Station::Count)] = {};
    Operation operation_;
    Trajectory trajectories_[kArms];
    char parcel_[kTokenLength + 1] = {};
    uint8_t completedTransfers_ = 0;
    uint32_t encoder_ = 0;
    uint32_t encoderChanged_ = 0;
    bool encoderKnown_ = false;
    uint32_t beltOrigin_ = 0;
    uint32_t beltTarget_ = 0;
    uint32_t beltStarted_ = 0;
    uint32_t beltTick_ = 0;
    uint32_t beltPrevious_ = 0;
    int beltIntegral_ = 0;
    Scale scale_;
    char weighingCycle_[kTokenLength + 1] = {};
    char sampleId_[kTokenLength + 1] = {};
    char historicalSample_[kTokenLength + 1] = {};
    double historicalGrams_ = 0;
    StationProof intake_;
    unsigned intakeGrams_ = 0;
    bool lift_ = false;
    bool removalSeen_ = false;
    bool grip_ = false;
    bool pickCompletionPending_ = false;
    uint32_t liftStarted_ = 0;
    unsigned beltLeg_ = 0;
    bool qrRecorded_ = false;
    bool inspectionRecorded_ = false;
    bool qualityAccepted_ = false;
    StationProof sortingCustody_;
    char sortingSample_[kTokenLength + 1] = {};
};

extern const ArmConfig kSimulatedProfiles[kArms];

}  // namespace mentor

#endif
