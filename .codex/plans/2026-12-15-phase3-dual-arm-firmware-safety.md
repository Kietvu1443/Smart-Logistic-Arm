C:\Work\Kilo-Arm

# Master Integration Roadmap v2 — Dual-Arm Inspection and Sorting

**Phase 3 — Shared Firmware Safety, Motion Arbitration and HX711 Integration**

## Status

| Status | Value |
|---|---|
| Phase 1 | Accepted — `26a23f6` |
| Phase 2 | Accepted — `0f77929` |
| Revised Phase 3 | **Approved for offline implementation** |
| Implementation | M0 accepted; M0 accepted; M1 through M6 implemented offline; M1 through M6 complete offline; both closure blockers independently reviewed and closed |
| Hardware authorization | None |
| Reasoning effort | Medium |
| Persistence | Authoritative project-local draft saved 2026-12-15 |

## 1. Architectural revision

### Architecture decisions and reasons

The system becomes a **two-arm, sequential parcel inspection and sorting line** controlled by one ESP32-S3 and one PC-based Brain.

The previous Phase 3 safety decisions remain valid. The parcel workflow, motion ownership, evidence requirements and database lifecycle require revision.

### Invalidated assumptions

| Previous assumption | Revised architecture |
|---|---|
| One robotic arm | Two independently configured arms |
| One PCA9685 | Two dedicated PCA9685 modules |
| One pickup-to-placement job | Multiple independent transfer jobs per parcel |
| Weigh before any pickup | Arm 1 performs an initial transfer before weighing |
| Weight required for every PICK | Evidence requirements depend on the transfer |
| One stopped station | Intake, weighing, conveyor inspection and sorting stations |
| One camera | Dedicated QR and damage cameras |
| QR determines destination | Combined inspection results determine A or B |
| Reject is a general fallback | Zone B is exclusively for quality rejection |
| One weight snapshot lasts the entire operation | Immutable measurement record plus fresh local evidence |
| Zone 5 represents the MVP route | Zone 5 remains an offline trajectory reference |
| Job completion ends parcel processing | Parcel completion requires persistence and clearance |

### Preserved decisions

All eleven previously approved grilling decisions remain applicable, with station-specific interpretation:

- Versioned protocol and session replay protection.
- Shared serial ownership and continuous diagnostics.
- Firmware STOP target of 50 ms.
- Simulated starting poses only.
- Bounded motion and scale sampling.
- Supervisory watchdog budgets of 250/500/1,000 ms.
- Explicit RESET, TARE and ARM.
- Immutable weight identity.
- Recoverable holds and latched faults.
- Compile-time physical actuator inhibition.
- Arduino-ESP32 core 3.3.13.

---

## 2. Revised system architecture

```mermaid
flowchart TB
    C1[Camera 1<br/>QR recognition]
    C2[Camera 2<br/>Damage detection]
    DB[(Backend and database)]

    subgraph PC[PC — Kilo Brain]
        FSM[Parcel workflow FSM]
        QR[QR decoder]
        AI[YOLO damage detector]
        FUZZY[Fuzzy assessment]
        RECORD[Parcel record]
        ADAPTER[Mentor adapter]
        SESSION[Shared serial session]
    end

    subgraph MCU[ESP32-S3 — Shared safety controller]
        SAFETY[Safety supervisor<br/>STOP · Watchdog · Fault latch]
        ARBITER[Exclusive motion arbiter]
        ARM1[Arm 1 controller]
        ARM2[Arm 2 controller]
        BELT[Conveyor controller]
        SCALE[Bounded HX711 service]
        EVIDENCE[Station evidence]
    end

    C1 --> QR
    C2 --> AI
    QR --> FSM
    AI --> FSM
    FUZZY --> FSM
    FSM <--> RECORD
    RECORD <--> DB
    FSM <--> ADAPTER
    ADAPTER <--> SESSION
    SESSION <-->|One serial connection| SAFETY
    SAFETY --> ARBITER
    ARBITER --> ARM1
    ARBITER --> ARM2
    ARBITER --> BELT
    SCALE --> EVIDENCE
    EVIDENCE --> SAFETY
    ARM1 --> PCA1[PCA9685 #1]
    ARM2 --> PCA2[PCA9685 #2]
    BELT --> MOTOR[Conveyor and encoder]
    HX[HX711] --> SCALE
```

The diagram represents the intended production architecture. Phase 3 substitutes simulated actuator outputs and injected sensor inputs.

### Responsibility boundaries

| Component | Owns |
|---|---|
| Brain | Parcel lifecycle, vision, inspection, routing and workflow decisions |
| Backend | Persistent parcel records and product reference data |
| Mentor adapter | Job correlation, station evidence and command lifecycle |
| Serial session | Exclusive communication, heartbeat, diagnostics and STOP priority |
| ESP32-S3 | Final execution authorization and shared safety enforcement |
| Arm 1 | Intake-to-scale and scale-to-conveyor transfers |
| Arm 2 | Sorting-station-to-zone transfers |
| Conveyor | Parcel transport and station positioning |
| HX711 | Measurement and scale-specific evidence |

The ESP32-S3 may reject any Brain command that violates a safety invariant.

---

## 3. Hardware audit and I²C topology

### Evidence inspected

- [Existing wiring document](../../docs/So_do_chan_dau_noi_ARM.docx)
- [Frozen mentor firmware](../../hardware/mentor/original/mentor/robot_teaching_web/robot_teaching_web.ino)
- [Frozen staging profile](../../hardware/mentor/profiles/phase1-staging.json)
- Mentor `pca_map.json`.
- Mentor `DAILY_REPORT_2026-12-12.md`.
- Existing arm-control and HX711 bench configurations.

These are documentary and source-code observations. Physical connections have not been verified.

### Wiring findings

| Component | Existing evidence | Status |
|---|---|---|
| White-gripper PCA | SDA GPIO10, SCL GPIO11 | Documented |
| Black-gripper PCA | SDA GPIO8, SCL GPIO9 | Documented |
| Mentor PCA address | `0x40` | Single-board reference |
| HX711 DT | GPIO15 | Confirmed decision |
| HX711 SCK | GPIO16 | Confirmed decision |
| HX711 factor | 99.7130 | Confirmed decision |
| Conveyor RPWM / LPWM | GPIO2 / GPIO4 | Mentor reference |
| Encoder A / B | GPIO5 / GPIO6 | Mentor reference |
| Presence sensor | GPIO19, active LOW | Mentor reference |
| Serial | 115200 baud | Existing protocol baseline |

### Important mapping conflict

Three distinct channel mappings appear in the available sources.

| Source | Logical joints → PCA channels |
|---|---|
| White-gripper wiring document and firmware defaults | `[0,1,8,3,4,5]` |
| Black-gripper wiring document | `[0,1,2,3,4,5]` |
| Mentor saved configuration and historical runtime report | `[0,1,2,3,4,7]` |

The historical report also records a gripper that failed to respond physically despite changing PCA registers.

None of these mappings should be automatically promoted to a commissioned configuration.

### Recommended I²C architecture

**Prefer two independent I²C buses**, preserving the documented GPIO8/9 and GPIO10/11 wiring candidates.

| Option | Assessment |
|---|---|
| Two independent buses | Preferred candidate. Preserves existing wiring patterns and permits independent module addressing |
| One shared bus with distinct addresses | Viable alternative if the installed modules and wiring support it |
| External I²C multiplexer | Defer unless commissioning establishes a need |

The wiring document describes two alternative single-arm configurations. It does not establish that both modules are already connected simultaneously.

For Phase 3:

- Represent each arm with an independent bus and PCA device identity.
- Use simulated identities.
- Do not assign either gripper color to Arm 1 or Arm 2 automatically.
- Do not assume either physical address.
- Reject duplicate physical device identities within one bus.
- Verify dual-bus compilation feasibility without accessing devices.

Final topology selection requires Phase 4 wiring verification.

---

## 4. End-to-end production workflow

```mermaid
flowchart TD
    A[Create persistent parcel ID] --> B[Validate intake eligibility]
    B -->|Unsafe or unknown| H[Manual safety hold]
    B -->|Eligible| C[Arm 1: Intake to scale]
    C --> D[Release and withdraw]
    D --> E[Acquire stable weight]
    E --> F[Persist weight against parcel ID]
    F --> G{Within handling limits?}
    G -->|No| H
    G -->|Yes| I[Arm 1: Scale to conveyor]
    I --> J[Conveyor to Camera 1]
    J --> K[Read QR and associate product]
    K --> L[Verify expected weight and tolerance]
    L --> M[Conveyor to Camera 2]
    M --> N[Inspect visible packaging damage]
    N --> O[Compute inspection outcome]
    O --> P[Conveyor to sorting station]
    P --> Q{Safe to sort?}
    Q -->|No| H
    Q -->|Yes| R{Inspection passed?}
    R -->|Yes| S[Arm 2: Zone A]
    R -->|No| T[Arm 2: Zone B]
    S --> U[Persist final outcome]
    T --> U
    U --> V[Confirm clearance]
    V --> W[Close parcel cycle]
```

### Critical safety issue — initial pickup

The proposed production workflow requires Arm 1 to lift a parcel before HX711 determines its weight.

Consequently, the system cannot use the later weight measurement to authorize that first lift.

**Q12 decision (2026-12-15) — Controlled intake.** Admit only parcels covered by an independently verified and enforced intake mass ceiling within Arm 1's verified lifting limit. The scale reading arrives too late to authorize T1. Missing, invalid or excessive eligibility evidence blocks T1 and requires manual handling. Never route an unsafe parcel to Zone B.

Phase 3 uses simulated controlled-intake evidence only. The actual ceiling, enforcement mechanism and Arm 1 capacity remain uncommissioned. Upstream weighing and per-parcel operator measurement were alternatives, not selected for this MVP.

### Transfer definitions

| Transfer | Owner | Source | Destination |
|---|---|---|---|
| T1 | Arm 1 | Intake | Weighing station |
| T2 | Arm 1 | Weighing station | Conveyor entry |
| T3A | Arm 2 | Sorting station | Zone A |
| T3B | Arm 2 | Sorting station | Zone B |

Each transfer is an independent motion job with correlated PICK and PLACE phases.

The MVP permits exactly one parcel in flight and one motion owner at any time.

---

## 5. Parcel identity and lifecycle

### Identity hierarchy

```text
Parcel ID
├── Intake evidence
├── Job T1 — Arm 1
│   ├── PICK phase
│   └── PLACE phase
├── Weighing cycle
│   └── Weight sample ID
├── Job T2 — Arm 1
├── Camera 1 observation
│   └── Product identity
├── Camera 2 observation
├── Inspection decision
└── Job T3A or T3B — Arm 2
```

| Identity | Lifetime |
|---|---|
| `session_id` | One authenticated-by-challenge control session |
| `parcel_id` | Entire parcel record, including recovery history |
| `station_cycle_id` | One station occupancy |
| `sample_id` | One immutable measurement |
| `job_id` | One complete transfer |
| `phase_token` | One PICK or PLACE execution |
| `arm_id` | Fixed logical arm identity |

The parcel ID is allocated before T1 and remains unchanged after QR recognition. Product identification enriches the existing record.

A reconnect invalidates motion authority while preserving the parcel's historical identity for reconciliation.

### Weight lifetime correction

The original two-second sample lifetime remains appropriate for authorizing pickup from the scale.

It cannot serve as the lifetime of the persisted inspection measurement.

Separate two concepts:

- **Live scale evidence:** Fresh, continuously monitored measurement used to authorize T2.
- **Historical parcel measurement:** Immutable persisted observation used for product comparison and downstream handling decisions.

Arm 2 must verify the persisted measurement belongs to the active parcel, satisfies its own independent capacity limit and has an uninterrupted custody record.

It must also require fresh sorting-station evidence.

### Database record

The later backend integration should support:

- Parcel tracking ID.
- Measurement ID, grams and timestamp.
- Product identity and QR status.
- Expected weight and configured tolerance.
- Weight verification outcome.
- Damage classification and confidence.
- Inspection result and reason codes.
- Requested and confirmed destination.
- Transfer history, fault status and reconciliation outcome.

Require idempotent persistence using the parcel and operation identities.

Recording the weight must succeed before automatically transferring the parcel away from the weighing station. A persistence failure produces a recoverable hold.

Phase 3 uses an in-memory fixture to exercise this boundary. Database implementation is deferred.

---

## 6. Inspection and classification policy

Separate quality decisions from equipment safety decisions.

| Condition | Outcome |
|---|---|
| Valid QR, weight within tolerance, no detected damage | Zone A |
| Invalid or unreadable QR after bounded inspection | Zone B |
| Known product outside configured tolerance | Zone B |
| Confirmed visible damage | Zone B |
| Multiple quality failures | Zone B with all reasons recorded |
| Exceeds either required handling limit | Manual safety hold |
| Missing required capacity configuration | Manual safety hold |
| Lost parcel identity or uncertain custody | Manual hold |
| Camera, model or reference service unavailable | Inspection hold |
| Hardware fault, watchdog or STOP | Latched safety fault |

Unknown product reference data should result in an inspection hold until a specific business policy is approved.

Quality inspection cannot override a lifting restriction.

### Existing fuzzy logic

Preserve fuzzy assessment for risk reporting and future decision support.

The initial MVP uses deterministic inspection rules for A/B classification. Fuzzy grip and speed percentages remain advisory until physically calibrated.

---

## 7. Revised master roadmap

| Phase | Deliverable | Estimated effort | Status |
|---|---|---:|---|
| 1 | Mentor asset freeze and provenance | Completed | Accepted |
| 2 | Offline session, adapter and Brain integration | Completed | Accepted |
| **3** | **Dual-arm firmware safety foundation and bounded HX711** | **9–14 days** | Pending |
| 4 | Physical commissioning and safety validation | 6–12 days | Blocked |
| 5 | Full offline parcel workflow and backend integration | 7–12 days | Future |
| 6 | Supervised physical single-parcel MVP | 5–10 days | Future |
| 7 | Reliability, throughput and production hardening | 5–10 days | Future |

Estimates are engineering days for one engineer. Hardware repairs, additional sensors, dataset collection, model training and external backend development may increase them.

### Phase boundaries

**Phase 3:** Establish safe shared control software and offline evidence.

**Phase 4:** Establish what the actual hardware can safely do.

**Phase 5:** Integrate the complete inspection business workflow using commissioned configuration references and simulated execution.

**Phase 6:** Commission the complete physical sequence under supervision.

**Phase 7:** Improve reliability and throughput after collecting measured evidence.

Simultaneous arm movement, multi-parcel tracking and production optimization remain outside the MVP.

---

# Phase 3 — Detailed Implementation Plan

## 8. Objectives and constraints

### Objectives

1. Shared ESP32-S3 safety controller.
2. Two independent simulated arm controllers.
3. Exclusive motion arbitration.
4. Non-blocking S-curve trajectory execution.
5. Responsive global STOP.
6. Supervisory watchdog and latched faults.
7. Bounded same-S3 HX711 sampling.
8. Versioned host protocol with arm and parcel correlation.
9. Station-specific evidence checks.
10. Native firmware tests and Python integration tests.
11. Successful offline ESP32-S3 compilation.

### Constraints and explicit exclusions

- Physical actuator support or activation.
- Full production Brain rewrite.
- Live cameras or trained-model execution.
- Database schema migration.
- Product catalog implementation.
- Live serial startup.
- Physical route teaching.
- New inverse kinematics.
- Concurrent robot movement.
- Automatic fault recovery.

---

## 9. Firmware architecture

### Shared and independent state

| Shared controller state | Per-arm state |
|---|---|
| Session authority | Arm identity |
| Global safety state | PCA device reference |
| Fault latch | Logical-to-physical channel map |
| Heartbeat deadline | Joint limits |
| Motion ownership | Calibration |
| Parcel identity | Estimated pose and validity |
| Station evidence | Trajectory progress |
| HX711 service | Current job and phase |
| Conveyor interlocks | Arm-specific capacity |

Implement one reusable arm controller instantiated twice.

Avoid duplicating the mentor firmware for each arm.

### Motion ownership

```text
NONE
ARM_1
ARM_2
CONVEYOR
```

The shared arbiter grants ownership exclusively.

| Current owner | Arm 1 request | Arm 2 request | Conveyor request | STOP |
|---|---|---|---|---|
| NONE | Validate | Validate | Validate | Accept |
| ARM_1 | Current job only | Reject | Reject | Accept |
| ARM_2 | Reject | Current job only | Reject | Accept |
| CONVEYOR | Reject | Reject | Current operation only | Accept |
| FAULT | Reject | Reject | Reject | Accept |

Reject conflicting requests immediately. Do not queue them for automatic execution.

Ownership may be released only after proper completion and relevant simulated clearance evidence.

A zero conveyor command alone does not establish physical station safety.

### Global safety states

| Current state | Event | Next state | Behavior |
|---|---|---|---|
| BOOT | Initialization | DISARMED | Inhibit all outputs |
| DISARMED | Handshake | DISARMED | Establish session |
| DISARMED | Explicit TARE | TARING | Verify empty scale |
| TARING | Successful tare | DISARMED | Record tare validity |
| DISARMED | Explicit ARM | ARMED_IDLE | No movement |
| ARMED_IDLE | Valid arm job | ARM_EXECUTING | Acquire exclusive arm ownership |
| ARM_EXECUTING | PICK completed | WAIT_PLACE | Retain arm reservation |
| WAIT_PLACE | Matching PLACE | ARM_EXECUTING | Continue same transfer |
| ARM_EXECUTING | Transfer completed | ARMED_IDLE | Release after interlock checks |
| ARMED_IDLE | Authorized conveyor operation | CONVEYING | Exclusive belt ownership |
| CONVEYING | Positioning complete | ARMED_IDLE | Require settled evidence |
| Armed state | Recoverable evidence failure | HOLD | Inhibit new motion |
| Any state | STOP or critical fault | FAULT_LATCHED | Halt all motion |
| FAULT_LATCHED | Valid explicit RESET | DISARMED | Require new TARE and ARM |

Station acquisition and inspection states remain separate from this global controller state.

### Global fault response

A single idempotent safety handler must:

1. Set both simulated conveyor PWM channels to zero.
2. Suspend both arm trajectory executors.
3. Retain the last simulated servo commands.
4. Cancel pending execution and invalidate ownership.
5. Invalidate operational evidence and tare.
6. Preserve fault diagnostics.
7. Require deliberate recovery.

A fault on either arm stops the entire shared system.

---

## 10. Protocol v3 revision

Retain the approved ASCII framing and exclusive transport architecture.

### Required additions

| Field | Purpose |
|---|---|
| `arm_id` | Select Arm 1 or Arm 2 explicitly |
| `parcel_id` | Associate work with the active parcel |
| `station_id` | Identify relevant physical evidence |
| `transfer` | Restrict permitted source and destination operations |
| `job_id` | Correlate the complete transfer |
| `phase_token` | Correlate individual commands |
| `sample_id` | Bind scale-dependent operations to their measurement |

### Command families

| Command | Purpose |
|---|---|
| `HELLO`, `CHALLENGE`, `SESSION` | Establish fresh control authority |
| `HB` | Renew supervised authority |
| `STOP` | Independently framed global stop |
| `RESET`, `TARE`, `ARM` | Explicit recovery operations |
| `STATUS` | Shared and per-arm diagnostics |
| `JOB` | Explicit arm, transfer and trajectory selection |
| `CANCEL` | Cancel the correlated active operation |
| `BELT` | Explicit conveyor operation under arbitration |
| `ACCEPT`, `COMPLETE` | Correlated execution events |
| `WEIGHT`, `DETECT`, `CLEAR` | Station-specific evidence |
| `ERROR`, `STOPPED` | Fault and stop reporting |

### Protocol invariants

- One active session.
- Strictly increasing command sequences.
- Fresh challenge on connection renewal.
- Exact global STOP valid without session authority.
- No automatic replay after reconnect.
- No duplicate side effects.
- Reject wrong arm, parcel, station, sample or job identities.
- Reject PLACE without accepted PICK for the same arm and transfer.
- Validate the complete encoded command against the existing 600-byte ceiling.
- Continue reading diagnostics during faults.

T1 uses explicit intake eligibility instead of a fabricated weight-sample identity.

T2 requires live scale evidence.

T3 requires a validated historical measurement reference and current sorting evidence.

---

## 11. Station evidence and interlocks

| Station | Required evidence | Motion authorization |
|---|---|---|
| Intake | Parcel present, eligible mass bound, clear path | Arm 1 T1 |
| Weighing | Arm withdrawn, empty tare valid, stable fresh weight | Arm 1 T2 |
| Conveyor entry | Available surface, Arm 1 clear | Explicit belt operation |
| Camera 1 | Correct parcel position, fresh frame | QR inspection |
| Camera 2 | Correct parcel position, fresh frame | Damage inspection |
| Sorting | Belt stopped, encoder quiet, parcel present, custody valid | Arm 2 T3 |
| Zones A/B | Selected route available, destination accessible | PLACE |
| Cycle completion | Confirmed station clearance and recorded outcome | Next parcel |

### Important sensor limitation

The inspected mentor design documents one LM393 presence sensor and one encoder.

This does not establish independent observability of intake, scale, both camera positions and sorting.

Phase 3 must simulate separate evidence sources without claiming the current physical system provides them.

Phase 4 must determine which stations can be verified through existing sensors, vision, encoder positioning or additional hardware.

### Weight and load transitions

- Arm 1 must release and withdraw before stable weighing.
- The scale cannot infer successful release from a motion completion message.
- T2 requires stable weight until the explicitly simulated lifting stage.
- Expected load removal is permitted only inside the bounded lift window.
- Load removal never proves a successful grasp.
- Arm 2 must use local sorting evidence rather than the obsolete weighing-station occupancy.

---

## 12. Timing and execution requirements

| Requirement | Offline acceptance target |
|---|---:|
| Firmware safety service interval | ≤ 10 ms |
| Nominal trajectory tick | 20 ms |
| Global STOP response | ≤ 50 ms |
| Heartbeat interval | 250 ms |
| Brain health expiry | 500 ms |
| Firmware watchdog expiry | 1,000 ms |
| Live scale evidence lifetime | 2,000 ms |
| Simulated encoder quiet time | 300 ms |
| Simulated acquisition deadline | 3,000 ms |
| Simulated lift transition window | 1,000 ms |
| Conversion silence limit | 500 ms |

Uncommissioned thresholds are simulation fixtures.

### Trajectory execution

Reuse synchronized quintic S-curve interpolation independently for each arm.

- Validate complete six-joint waypoints before execution.
- Use independent joint limits and starting poses.
- Preserve nominal 20 ms ticks and 120 ms waypoint pauses.
- Calculate duration using the quintic peak velocity factor of 1.875.
- Remove unsafe fixed tick truncation.
- Prevent catch-up command bursts.
- Use calculated phase duration plus a two-second margin and a 60-second offline ceiling.

The original ten-second Phase 2 deadline is insufficient for some reference trajectories under corrected speed calculations.

### STOP and watchdog

Maintain the previously approved measurement boundary from complete firmware STOP reception through both halted arm executors and zero conveyor commands.

Measure host scheduling, transmission and acknowledgment delays separately.

The communication worker must distinguish a healthy Brain waiting asynchronously from a blocked vision or backend operation.

A late heartbeat can never clear a fault.

### HX711

Preserve:

- DT GPIO15 and SCK GPIO16.
- Calibration factor 99.7130.
- Gain 128, channel A.
- Grams-to-kilograms conversion.
- Explicit empty tare.
- At most one ready conversion per service opportunity.
- Immutable sample identity.

Use the existing proposed simulation defaults of ten tare samples, five stability samples and a two-gram peak-to-peak stability window.

No blocking `read_average()`, `tare()` or indefinite readiness waits in the control loop.

---

## 13. Existing component reuse

| Existing component | Phase 3 action | Later integration |
|---|---|---|
| `comms/mentor_session.py` | Extend framing, session authority and diagnostics | Real transport commissioning |
| `comms/mentor_adapter.py` | Add parcel, arm, station and transfer correlation | Production orchestration |
| `fsm/machine.py` | Minimal supervisory and STOP integration | Multi-station lifecycle |
| `sim/mentor_transcript.py` | Extend dual-arm and station fixtures | End-to-end workflow simulation |
| `vision/camera.py` | Preserve | Instantiate separate camera roles |
| `vision/detector.py` | Preserve | Validate damage model |
| `qr/decoder.py` | Preserve decoder | Associate product with parcel |
| `fuzzy/controller.py` | Preserve | Inspection risk reporting |
| `comms/backend.py` | Preserve current behavior | Add acknowledged parcel persistence |
| Mentor firmware | Attributed fork of relevant logic | Commission independent hardware profiles |
| Bench firmware | Preserve independently | Reference existing safety and calibration work |

The current backend client publishes state and polls manual commands. It does not establish durable parcel persistence.

The current QR origin-to-zone mapping and legacy weight-routing rules must remain isolated from the new production classification path.

The existing one-class dataset does not establish packaging damage detection capability.

---

## 14. Phase 3 implementation milestones

| Milestone | Work | Verification | Effort |
|---|---|---|---:|
| M0 | Persist plan, capture baseline, verify toolchain | Checkpoints, hashes and regression baseline | 0.5–1 day |
| M1 | Protocol v3 and host correlation | Replay, identity and malformed-frame tests | 1–2 days |
| M2 | Shared safety controller and dual-arm state | Startup, global faults and output inhibition | 1.5–2 days |
| M3 | Motion arbitration and trajectory execution | Exclusive ownership, independent pose and timing tests | 2–3 days |
| M4 | HX711 and station-specific evidence | Bounded sampling, tare and load-transition tests | 1.5–2 days |
| M5 | Supervisory watchdog and communication stress | Blocked Brain, transport congestion and STOP tests | 1–2 days |
| M6 | Integrated simulation, compilation and handoff | Complete acceptance suite and regression | 1.5–2 days |

**Estimated Phase 3 effort: approximately 9–14 engineering days.**

### Implementation phases

- [x] **M0** — Persist plan, capture baseline, verify toolchain. Verify checkpoints, hashes and regression baseline.
- [x] **M1** — Protocol v3 and host correlation. Verify replay, identity and malformed-frame tests.
- [x] **M2** — Shared safety controller and dual-arm state. Verify startup, global faults and output inhibition.
- [x] **M3** — Motion arbitration and trajectory execution. Verify exclusive ownership, independent pose and timing tests.
- [x] **M4** — HX711 and station-specific evidence. Verify bounded sampling, tare and load-transition tests.
- [x] **M5** — Supervisory watchdog and communication stress. Verify blocked Brain, transport congestion and STOP tests.
- [x] **M6** — Integrated simulation, compilation and handoff. Verify complete acceptance suite and regression.

After each milestone, tick verified work only, append checks, results and blockers, and refresh the active pointer.

### Files to touch

- `.codex/plans/2026-12-15-phase3-dual-arm-firmware-safety.md`
- `.codex/ACTIVE_PLAN.md`
- `firmware/mentor_control/`
- Existing mentor session, adapter and transcript modules.
- Minimal Brain integration.
- Dedicated Python and native firmware test files.

Preserve the master integration plan and all historical approval entries. The [master roadmap](mentor-hardware-integration.md) contains the dated dual-arm amendment. Preserve it and append future decisions.

---

## 15. Offline acceptance criteria

Use deterministic clocks, injected sensor evidence and native tests of actual portable firmware logic.

### Acceptance criteria

### Shared safety

| ID | Test | Pass criterion |
|---|---|---|
| S01 | Boot, reboot, RESET and ARM | Zero physical actuator writes |
| S02 | STOP during Arm 1 motion | Both arms halted and conveyor zero within 50 ms |
| S03 | STOP during Arm 2 motion | Same global response |
| S04 | STOP during conveyor motion | Immediate simulated PWM zero within budget |
| S05 | Watchdog in every armed state | Global latch at 1,000 ms |
| S06 | Late heartbeat after fault | No recovery |
| S07 | Reconnect during execution | No resumed motion |
| S08 | Invalid recovery ordering | No control authorization |

### Motion arbitration

| ID | Test | Pass criterion |
|---|---|---|
| A01 | Arm 2 command while Arm 1 owns motion | Rejected |
| A02 | Conveyor command during arm transfer | Rejected |
| A03 | Arm command during conveyor motion | Rejected |
| A04 | Wrong arm PLACE | Rejected |
| A05 | Independent arm mappings and limits | No cross-arm state mutation |
| A06 | Unknown or invalid starting pose | Execution inhibited |
| A07 | Fault in either arm | Global fault latch |
| A08 | Conflicting deferred operation | Never starts automatically |

### Parcel and station evidence

| ID | Test | Pass criterion |
|---|---|---|
| E01 | T1 without verified intake eligibility | No pickup |
| E02 | Weighing while Arm 1 has not withdrawn | No valid measurement |
| E03 | T2 using stale sample | No pickup |
| E04 | Unexpected scale load removal | Latched fault |
| E05 | Wrong parcel measurement at sorting | No Arm 2 execution |
| E06 | Historical measurement with valid custody | Independent sorting evidence required |
| E07 | Parcel exceeds Arm 2 capacity | Manual hold, never Zone B automatically |
| E08 | Missing station evidence | No movement authorization |
| E09 | Second parcel introduced prematurely | Rejected |
| E10 | Persistence acknowledgment missing | No simulated T2 dispatch |

### Protocol and timing

| ID | Test | Pass criterion |
|---|---|---|
| P01 | Old session, duplicate sequence or wrong job | Zero repeated side effects |
| P02 | Fragmented or oversized command | Safe rejection and framing recovery |
| P03 | Global STOP without session | Accepted |
| P04 | Legacy `DONE` | Cannot advance transfer |
| P05 | Blocked vision or backend | Supervisory expiry at 500 ms |
| P06 | Healthy asynchronous waiting | No false watchdog expiry |
| P07 | Disconnected HX711 and congested serial | STOP budget maintained |
| P08 | Timer rollover and late scheduler ticks | Correct expiry and no motion bursts |

### Integration gates

- At least 1,000 seeded fault-injection schedules.
- Zero simultaneous simulated arm/conveyor ownership violations.
- Zero automatic motion after startup, RESET, ARM or reconnect.
- One complete simulated parcel sequence through T1, T2 and T3A.
- One complete simulated rejection sequence through T3B.
- No production camera, database or serial dependencies required.
- Successful pinned ESP32-S3 compilation without upload.
- Desktop regression with zero unexplained failures or skips.
- All 26 frozen snapshots unchanged.
- Staging remains disabled and uncommissioned.

The complete sequence uses scripted inspection outcomes and simulated persistence. It validates the control foundation without implementing the production workflow.

---

## 16. Phase 4 commissioning prerequisites

| Requirement | Evidence required before physical MVP |
|---|---|
| Brain startup readiness | Initialize and exercise the configured fuzzy classifier before requesting ARM. Confirm successful readiness while disarmed and before starting armed heartbeat supervision or accepting live weight evidence. On failure, remain disarmed. Verify cold-start timing separately and preserve the two-second live-weight deadline. |
| Dual PCA topology | Verified bus ownership, addresses and absence of collisions |
| Arm identities | Confirmed black/white gripper assignment |
| Independent channel maps | Verified mapping for every joint of each arm |
| Mechanical limits | Verified travel, pulse ranges and starting poses |
| Gripper functionality | Confirmed operation and holding behavior |
| Shared workspace | Verified clearance and collision boundaries |
| Initial pickup | Independent pre-lift mass eligibility |
| Payload limits | Separate validated capacities for both arms |
| Conveyor | Verified encoder direction, positioning and stopping behavior |
| Presence sensing | Demonstrated station observability |
| Weighing | Empty tare, accuracy, repeatability and mechanical isolation |
| Power and reset | Verified physical safe behavior during loss of control |
| Global STOP | Measured response and independent protective arrangements |
| Cameras | Confirmed placement, lighting and station association |
| Routes | Individually commissioned T1, T2, T3A and T3B |

Physical commissioning requires a separate approved plan. Phase 3 approval cannot authorize these activities.

---

## 17. Progress and approval record

### Progress

- [x] Phase 1 and Phase 2 checkpoint inspection.
- [x] Focused regression — 75 passed.
- [x] Frozen asset integrity verification.
- [x] Existing firmware and host contract inspection.
- [x] Existing wiring document and mentor mapping inspection.
- [x] Original safety decisions Q1–Q11 approved.
- [x] Dual-arm architecture and roadmap revision drafted.
- [x] Q12 resolved — controlled intake.
- [x] Obtain explicit revised plan approval.
- [x] Save the unapproved draft, append the master amendment and update the active pointer.
- [ ] Switch to Sol 6.2 Medium for separately authorized implementation.

### Advisor feedback

Historical Phase 2 Astra feedback remains preserved in the original plan. No new independent Advisor consultation has been performed during this revision.

### Approval decisions (append-only)

The user's previous approvals cover Q1–Q11. The dual-arm scope is a material architectural change and remains unapproved as a complete implementation plan.

Source: 2026-12-15 conversation `01a2797a-17ff-7970-8855-539d4b89fb98`, revised proposal at 11:58:52 UTC (entry 200). This file is self-contained. The conversation is provenance only.

- 2026-12-15, 11:35:53 UTC, entry 118 — “I approve all five recommendations with the following refinements:” (Q1–Q5).
- 2026-12-15, 11:38:19 UTC, entry 143 — “I approve all six recommendations with the following refinements:” (Q6–Q11).
- 2026-12-15, 12:00:41 UTC, entry 209 — “A — Controlled intake” (Q12). “Only planning-related file writes are authorized.” No implementation approval.

- 2026-12-15, current conversation. "Phase 3 offline implementation is explicitly approved." After the required pause, the user said "Keep Sol 6.2 at Medium reasoning effort." and "You are explicitly authorized to begin Phase 3 offline implementation." Applies to M0 through M6. No physical hardware, serial, flashing, commit, push or Phase 4 approval.

- 2026-12-15, current conversation. "M0 is accepted. Proceed with M1–M6 according to the authoritative Phase 3 plan." Offline scope and restrictions reaffirmed.

- 2026-12-15, current conversation. "Phase 3 offline implementation results are provisionally accepted." Closure requires the narrowly scoped independent Astra Medium follow-up, verification for all eight findings and a scoped checkpoint commit. No Phase 4 execution authorized.

- 2026-12-15, current conversation. The user directed resolution of the T2 deadline bypass and native-verification gap under the existing approved plan, followed by targeted Astra Medium review and a scoped local checkpoint only if both close. No Phase 4 implementation or hardware operations authorized.

## Blockers

Physical commissioning requires separate authorization and the evidence in section 16. No physical limits, mapping or starting poses have been established. Preserve all 26 snapshots, the disabled staging profile, bench projects and unrelated changes.

## Open questions

None for the offline intake policy. Physical intake enforcement, bus assignment, station sensing and capacities remain commissioning questions. Product reference failure policy remains open for Phase 5, with inspection hold as the proposed default.

## Historical pre-approval handoff — 2026-12-15

Read `AGENTS.md`, [the active pointer](../ACTIVE_PLAN.md) and this full plan. The accepted baseline is Phase 1 `26a23f6` and Phase 2 `0f77929`. Earlier checks in this conversation recorded 75 focused tests passing with 27 warnings. No Phase 3 implementation or build has run. Advisor starts OFF. Wait for explicit approval. Record any future approval verbatim with date and scope before handoff to Sol 6.2 Medium. Start at M0 only when implementation is authorized. Do not connect to hardware.

### Original decision wording and refinements

The following dated user statements preserve the approved safety requirements. Apply station-specific evidence as revised in sections 4, 5, 10 and 11.

I approve all five recommendations with the following refinements:

**Q1 — Host scope:** Update both host and firmware offline. Introduce explicit session, cycle, job, and weight-sample identity. Keep the serial reader active during latched faults for diagnostics and STOP acknowledgements. Reject stale events and prevent automatic job replay or rearming after reconnect.

**Q2 — STOP timing:** Accept the 50 ms firmware-side target measured from complete STOP frame reception to zero belt commands and halted trajectory execution. Measure host queue delay and end-to-end command latency separately. Prioritize STOP over pending outbound commands wherever possible. Do not claim physical stopping time or emergency-stop compliance.

**Q3 — Initial pose:** Allow simulated starting poses only. Keep physical servo writes inhibited, including automatic HOME and rearm-triggered movement. Rearming must never initiate motion automatically. Physical starting-pose verification belongs to Phase 4.

**Q4 — Station evidence:** Require simulated presence, zero belt command, encoder quiet time, and fresh stable weight associated with the current cycle. Missing, stale, or contradictory evidence must inhibit pickup. Leave physical thresholds uncommissioned.

**Q5 — Build target:** Pin Arduino CLI with Arduino-ESP32 core 3.3.13 and compatible library versions. Preserve the existing PlatformIO bench environment independently.

I approve all six recommendations with the following refinements:

**Q6 — Session and replay protection:** Require the versioned handshake, fresh challenge, session identity, and monotonically increasing command sequences. Reconnection must invalidate previous control authority. Duplicate commands must never repeat side effects. An exact, independently framed global STOP must remain valid regardless of session state.

**Q7 — Watchdog ownership:** Accept the 250/500/1,000 ms budgets for offline verification. Supervisory freshness must represent meaningful Brain health, not merely serial activity or an unconditional background timer. Healthy asynchronous waiting must remain distinguishable from a blocked Brain. Use monotonic clocks and test deadline boundaries, delayed heartbeats, blocked vision/backend calls, and serial congestion. A delayed heartbeat must never clear a latched fault.

**Q8 — Recovery:** Preserve diagnostics only. Invalidate all operational state and tare validity. Require explicit RESET, empty-station confirmation, deliberate TARE, and separate ARM. None of these operations may initiate motion or resume an interrupted job.

**Q9 — Weight identity:** Accept the immutable sample ID and two-second expiration budget. New conversions may invalidate the published sample but must never silently replace or refresh it. Validate session, cycle, sample identity, freshness, stability, and payload limits atomically before accepting PICK.

**Q10 — Fault severity:** Distinguish acquisition waits, recoverable cycle holds, and latched faults. Define phase-specific evidence requirements. Expected load removal is permitted only within an explicitly defined lifting stage and bounded transition window. Sensor health, belt interlocks, and watchdog requirements remain active throughout execution. Do not assume that load removal proves a successful grasp.

**Q11 — Output boundary:** Approve compile-time inhibition of physical servo and conveyor actuation. No runtime command or configuration may bypass this restriction. Exercise motion, ramp, PID, STOP, and watchdog logic through simulated outputs.

### M0 handoff after offline implementation approval

- M0 remains unchecked. Both accepted checkpoints are ancestors of HEAD; HEAD is 0f77929. The tracked Mentor tree and Phase 2 host and test files match that checkpoint.
- All 11 Mentor asset tests passed, including 26 SHA-256 checks and disabled, uncommissioned staging assertions.
- First desktop run: 143 passed, 10 Tk initialization skips and 44 setup errors caused by access to the shared pytest temp directory. Retrying with an isolated base temp exposed a missing parent and a subsequent attempt to create the parent under the existing .pytest_cache was denied. No complete desktop baseline.
- Focused baseline: 65 passed, one failed at tests/test_mentor_brain.py::test_stopped_cycle_captures_once_and_reports_after_both_phases; an isolated rerun reproduced it. Diagnostic: 2.648 s elapsed before dispatch, then ERROR with 'weight unavailable or invalid' and zero writes. A cold-process run of that test with an injected deterministic adapter clock passed. No production thresholds or test files changed. Resume by making the baseline fixture deterministic within scope and running desktop tests with a fresh writable temporary root.
- Arduino CLI 1.6.0, Arduino-ESP32 3.3.13 platform files, the ESP32S3 Dev Module board definition and the frozen HX711 0.7.5 metadata were observed. CLI package initialization failed with access denied under Arduino15, so CLI toolchain readiness and build evidence remain open. Verify from a permitted build environment using compile only.
- Only the two planning files changed. No hardware or serial access, flash, commit, push, or Phase 4 work. Astra was not called because M0 encountered baseline and environment issues, and the final review depends on completed offline verification.

### M0 resolution and verification (2026-12-15)

- **pytest temporary files.** TEMP and TMP selected the normal per-user Windows Temp directory. The repository pytest configuration only sets testpaths; no environment override from PYTEST was present. The same path could be enumerated with narrow execution approval and was denied under the default sandbox. The earlier isolated retry first lacked a parent directory and then could not create that directory under the pre-existing .pytest_cache. The verified invocation used fresh existing parents under a unique temporary directory, explicit --basetemp for each suite, and isolated Zig caches. No Windows ACL, system environment or pytest configuration was changed.
- **Tk skips.** Default-sandbox Tk initialization raised TclError about init.tcl even though the file existed. The same interpreter, with approved execution and no Tcl environment overrides, initialized Tk 8.6.15. All GUI tests ran in the full suite. The previous skips were execution-environment artifacts.
- **Functional clock and separate latency evidence.** tests/test_mentor_brain.py now uses the adapter's existing deterministic clock injection, while the adapter tests continue exercising the two-second deadline. In the historical real-clock observation, dispatch failed after 2.648 s. A separate instrumented cold run identified DECIDE as the slow state (2.209 s), with skfuzzy import 0.787 s, skfuzzy.control import 1.405 s and fuzzy rule construction 0.013 s. QR decoding was 0.024 s. The adapter transitioned to ERROR with 'weight unavailable or invalid' and zero writes. This offline result is separate latency evidence. The runtime expiry and safety behavior are unchanged.
- **Desktop checks.** Focused pytest (Mentor assets, protocol, adapter and Brain) returned 66 passed, zero failures/skips, 9 warnings. Full pytest returned 197 passed, zero failures/skips, 54 existing scikit-fuzzy NumPy deprecation warnings, including Tk and native C++ regression. The asset tests cover all 26 frozen hashes and disabled, uncommissioned staging.
- **Arduino setup and compile.** Default-sandbox Arduino initialization could not traverse the installed package tree and treated existing builtin tools as missing; its subsequent attempts to create extraction directories under Arduino15 were denied. All reported builtin versions were already present. With narrow execution approval, Arduino CLI 1.6.0 compiled and linked an inert temporary BuildProbe sketch for esp32:esp32:esp32s3 with the existing Arduino-ESP32 3.3.13 core and frozen HX711 0.7.5 library. The probe asserted the exact core version and at least two I2C controllers, and linked Wire, Wire1 and HX711 without starting either bus or reading the scale. Exit 0; 287,479 bytes flash; 23,264 bytes static RAM; ELF SHA-256 4406309ed3a3ed9e97fb10e830e482606edde775521324d3fe6baef582263399. No install, upgrade, upload, device discovery command or serial access was used. This verifies the M0 toolchain, with the Phase 3 application compile reserved for M6.

M0 acceptance gates satisfied. Next milestone is M1 protocol v3 framing and host correlation. No Astra invocation, hardware access, flash, commit, push or Phase 4 work during M0.

### M1 start

- M0 accepted. Begin M1 by extending the offline Mentor boundary with explicit protocol v3 framing and correlation. Preserve the Phase 2 transcript path and existing Brain and intelligence behavior. Verify malformed frames, replay rejection and exact correlation before M2.
- Known latency issue: cold fuzzy-library imports can consume the live two-second evidence window. Preserve the fail-closed behavior. Evaluate pre-ARM initialization in offline verification, including its effect on readiness and watchdog scheduling, without changing production classification.

### M1 verification

- Added parallel offline v3 support in the existing Mentor session and adapter, preserving the Phase 2 and Brain entry points. V3 uses colon-delimited ASCII, a 600-byte pre-LF ceiling, client/challenge/session tokens, canonical increasing uint32 command sequences, and full identity matching on JOB acceptance and completion. A non-printable byte invalidates any unfinished command before the independent STOP frame. Legacy DONE cannot advance a v3 job.
- Added the portable firmware framer and session authority for use by M2. Native assertions cover split frames, replay, old sessions, numeric overflow, exact STOP, poisoned partial commands and recovery after oversize input. Host tests exercise wrong correlation fields, explicit matching PLACE, reconnect without replay, and diagnostics while faulted.
- Verified with the focused offline pytest suite under approved execution: 70 passed, 9 existing scikit-fuzzy warnings, zero failures/skips. No application firmware upload or hardware access.
- Next: connect the verified protocol gate to the single shared M2 safety controller. Motion execution, physical simulation evidence and supervision remain in their assigned milestones.

### M2 verification

- Added one shared controller with independent simulated arm profiles, explicit RESET, empty-scale fixture, TARE and ARM ordering, watchdog, global STOP and diagnostics. ARM only initializes estimates. Invalid or duplicate arm profiles inhibit ARM.
- `pytest tests/test_mentor_v3_protocol.py` returned 4 passed, including the native protocol/controller assertions. A compile with `MENTOR_ENABLE_PHYSICAL_OUTPUTS` was explicitly rejected by the compile-time guard. No physical outputs or physical runtime entry points were exercised.

### M3 verification

- Added exclusive arm/conveyor arbitration, independent arm limits and poses, correlated PLACE reservation, and simulated belt ramp/PID. Conflicting commands are dropped. The trajectory reuses the frozen Mentor quintic curve, nominal 20 ms ticks and 120 ms pauses, with 1.875 peak velocity scaling, calculated deadlines, and no catch-up writes.
- Native tests cover wrong-arm PLACE, all arm/conveyor overlap directions, independent writes, rejection of a partially invalid script, elapsed time and rollover, no deferred start, and global STOP during Arm 2. M3 focused suite returned 4 passed. M3's station observations are injected fixtures; scale, intake eligibility, custody and interlock enforcement are M4 work.

### M4 verification

- Added the bounded injected HX711 channel-A/gain-128 service using the committed GPIO15/16 and 99.7130 calibration constants, stable ten-reading tare, five-reading/two-gram acquisition, silence and acquisition deadlines, immutable sample identity and strict two-second live window. The fixture consumes at most one conversion per service time and never waits on readiness.
- Added fresh validated intake eligibility, explicit arm withdrawal, persisted-weight acknowledgement, T2 load-transition and independent grip evidence, staged conveyor custody and separate sorting capacity, station freshness and quality interlocks. A placement requires an independent clearance observation after dispatch. Intake ceiling and arm capacities are simulated fixtures.
- Focused offline pytest returned 4 passed. The native cases cover no eligibility/withdrawal/persistence, stale or wrong sample, unexpected removal, Arm 2 overload, independent grip confirmation, and complete accept/reject controller sequences. The HX711 is driven by injected readings only.

### M5 verification

- Added a bounded supervisory worker with one Phase 3 transport owner, STOP before pending dispatch, separate queue/write/observed acknowledgement timestamps, 250 ms heartbeats only after completed Brain steps, and 500 ms expiry even when vision or backend calls block. The existing Brain gets optional health and E-stop hooks; normal Kilo entry points do not activate Mentor staging.
- The ESP32-S3 loop bounds receive/egress work and uses a nonblocking bounded diagnostic queue with a reserved STOP acknowledgement. Firmware watchdog uses unsigned monotonic deltas and checks before command handling, so a late HB cannot clear a latch.
- Focused regression returned 32 passed, 27 existing warnings. Native tests cover STOP during each arm and conveyor, scale silence with congested egress, exact framing and timing boundaries. Host tests cover healthy asynchronous waiting, blocked vision/backend, STOP queue priority and separated software timing.
- Pre-ARM fuzzy readiness evaluation used a separate cold process and no production edits: warm-up 1.965 s before simulated authority; warm DECIDE rounded below 1 ms; 24 ms from weight receipt through successful Phase 2 simulated dispatch. Keep cold startup out of the armed timing window during future integration. The two-second freshness check remains unchanged.

### M6 offline verification

- The host v3 adapter and real portable controller completed one parcel through T1/T2/T3A and one through T1/T2/T3B over the in-memory transcript with scripted station and inspection observations and acknowledged in-memory persistence. The native controller also passed 1,000 seeded fault schedules with no concurrent arm/conveyor ownership violations. The STOP tests measure the state at the terminating firmware byte using a deterministic clock, not wall-clock hardware latency.
- Desktop regression, including both transcript tests, 1,000 native schedules, bench C++, Tk, and the 26 frozen snapshot hashes: 206 passed, zero failures or skips, and 54 pre-existing scikit-fuzzy NumPy deprecation warnings. Resolved the initial native transcript test harness CRLF and missing ready-conversion fixture errors without relaxing production safety checks.
- Arduino CLI 1.6.0 compile only with core 3.3.13 and FQBN esp32:esp32:esp32s3: 282,055 bytes flash and 27,536 bytes static RAM. Verified ELF SHA-256 bc1952f5f0d2d391a79f283a3bcf445a94547f50003a901f5fe0704402f47ec5. A stale arm CANCEL cannot affect a later conveyor operation; contradictory encoder direction latches a fault. Regression and compilation include both guards.
- Frozen Mentor assets, the disabled staging profile, vision, QR, fuzzy, and backend implementation match the preserved checkpoint. Existing Kilo Brain changes are limited to opt-in supervisory reporting and an E-stop signal. No hardware, serial, flash, git write or Phase 4 work.
- Astra High review requested once after these checks using the installed isolated Advisor runner. Record its response or exact blocker before closing M6.

### M6 independent review and final closure (2026-12-15)

Astra High completed one independent static review of screened source excerpts after the first successful M6 tests and compile. It initially recommended stopping Phase 3 over four critical gaps and four high-severity findings. Implementation remained within Phase 3 while the findings were addressed.

| Review finding | Change and post-review evidence |
|---|---|
| STOP retained authority | All fault paths revoke command authority. Recovery requires fresh HELLO/challenge/session and explicit RESET. Native tests reject queued old-session RESET, HB, TARE and ARM after STOP/fault and invalidate the old persisted weight reference on reconnect. |
| A STOP write failure could suppress retries | Added three prioritized attempts at most, spaced at least 10 ms, with ordinary traffic cleared. A short-write/recovery test verified retry and suppression of queued JOB. |
| T2 lift completion could outlive missing grip | Removal and independent grip are required before PICK completion and bounded by the 1,000 ms lift window. Native tests cover removal-only, grip-only, delayed confirmation and grip loss. |
| T3 could infer local custody from station readiness | Added separately injected local custody bound to parcel, sorting cycle and historical sample. Native tests deny ready-only, wrong-cycle and stale custody, and retain the independent Arm 2 capacity gate. |
| Silence could revive an old sample | Qualifying conversion silence clears the live publication and operational persistence reference. An identical recovered reading cannot revive either. Native tests require distinct reacquisition and a new persistence acknowledgement. |
| Old STOPPED could be counted as confirmation | Treat STOPPED as diagnostic only. The worker records confirmation only from a fresh read-only STATUS nonce that returns latched fault, no owner, halted arms and zero belt commands. Tests reject stale STOPPED and mismatched probe replies. |
| Heartbeats had no scheduling margin | Schedule at 200 ms for the 250 ms target. The deterministic jitter and continuous-ingress test shows intervals at or below 250 ms, while the 500/1,000 ms expiry gates remain fixed. |
| Saturated STOP latency was insufficiently tested | Extracted the real bounded serial service loop and set a bounded receive buffer. With blocked egress, a simulated driver/FIFO rx backlog and a 10 ms service clock, the native test halted on complete STOP within 50 ms from its modeled arrival. Physical UART latency and physical stopping remain unverified. |

Final post-review checks: focused closure suite 36 passed. Full regression 208 passed, zero failures/skips, 54 existing warnings. Includes 1,000 seeded native schedules, both end-to-end host/native parcel routes, and all 26 frozen asset hashes with staging disabled. Pinned compile-only application build exited zero with Arduino CLI 1.6.0 and ESP32 core 3.3.13 (esp32:esp32:esp32s3), 282,603 bytes flash, 27,640 bytes static RAM, ELF SHA-256 278eddd1ecee929ef7a6629a695897da60f68891ae1ba4cc4de2280eaa000418.

The single review examined the pre-fix implementation. Closure was verified by the main agent, without a second Advisor consultation. Advisor was restored to OFF. Phase 3 ends offline. Keep staging disabled and physical outputs compiled out. No hardware, serial access, upload, commit, push or Phase 4 execution occurred. Commissioning prerequisites in section 16 remain open. The Phase 3 executable has no physical actuator or real sensor I/O path; injected observation fixtures exercise the portable controller. The fuzzy cold-import latency remains documented as a production-readiness issue.

### Provisional acceptance and closure check (2026-12-15)

- Keep Phase 3 open until the narrowly scoped Astra Medium follow-up and the regression evidence establish closure of all four critical and four high-severity findings. The user authorized a Phase 3-only checkpoint after successful verification. Preserve unrelated tracked, untracked, and historical planning files.
- Phase 4 startup requires a successful fuzzy warm-up and readiness check while disarmed, before ARM, armed heartbeat supervision or evidence acquisition. The offline cold run took 1.965 s to warm up and 24 ms from weight receipt to simulated dispatch afterward. Phase 4 target timing and readiness remain to be verified; no initialization or production deployment was started here.

### Scoped Astra Medium follow-up and closure blockers (2026-12-15)

- The independent follow-up reviewed only the eight Astra High findings. It judged findings 1, 2, 4, 5, 6, 7 and 8 closed on the presented excerpts and left finding 3 open at critical severity. It reported no other open high-severity finding in its static scope and did not rerun the regression. Advisor was restored to OFF.
- Finding 3 is reproduced on the unchanged portable controller in an isolated native fixture compiled with assertions enabled. Lift starts at 740 ms; load removal is observed at 750 ms; fresh simulated heartbeats and conversions are maintained; positive grip arrives at 1740 ms before the next controller service. The controller stays in WaitPlace, records no fault and emits a correlated T2 PICK COMPLETE. The grip acceptance entry point has no observation timestamp or deadline check. No fix was made under the user's stop instruction.
- The fresh desktop suite reported 208 passes and 54 warnings, but subsequent compiler inspection showed the installed Zig C++ invocation with -O1 defines NDEBUG=1 and expands assert to a no-op. The native test uses assertions both for checks and for some calls with side effects. Its reported pass, including the 1000 seeded schedules, therefore does not establish native safety coverage. The Python regressions and host/native transcript tests still ran, and the earlier compile-only evidence remains build evidence. In a temporary native build with -UNDEBUG, the congestion fixture failed at the assertion that Arm 1 was still executing before STOP. The fixture's heartbeat at 1100 ms follows the last renewal at 10 ms, so watchdog expiry precedes the intended congestion check. Do not claim the modeled 50 ms congestion result until that fixture runs and passes with assertions active.
- Evidence status: Python coverage for STOP retry, nonce-bound STOP status and heartbeat jitter/500 ms expiry was exercised. Assert-based evidence for old-session authority, sorting custody, scale silence/reconnect, the exact firmware watchdog boundary, native STOP-status response, modeled congestion timing, and the seeded schedules must be revalidated with checks active. Regression coverage for late grip must explicitly include 1739 ms, 1740 ms, and 1741 ms with a 740 ms lift start, including grip arriving before service.
- Phase closure and the checkpoint are blocked. No production or test sources were modified during this follow-up. Preserve the provisional acceptance and M0 through M5 records while reopening the M6 closure gate.

### Fresh-conversation handoff toward Phase 4

1. Read the active pointer and this plan. HEAD remains 0f77929. The Phase 3 implementation and these planning updates are present in the working tree without a checkpoint commit.
2. Resolve Phase 3 closure before starting Phase 4. Make grip acceptance clock-aware and enforce the 1,000 ms boundary at ingestion. Make the native compiler invocation prove assertions are enabled and remove dependence on assertion side effects where needed. Correct the congestion test setup, rerun all native schedules and desktop regression, compile without upload, and verify the original eight closure items. Commit only the verified Phase 3 files after the gate is met.
3. For a separately approved Phase 4 plan, make successful fuzzy warm-up and Brain readiness prerequisites to any ARM request, armed supervision or live evidence acquisition. Keep the two-second live-weight threshold. Section 16 lists the remaining physical prerequisites. Physical outputs stay compiled out and staging stays disabled. No hardware, serial ports, flashing, push or Phase 4 work was authorized in this follow-up.

### M6 blocker remediation authorized (2026-12-15)

- Validate the timestamp at grip ingestion and the evidence gate before T2 PICK completion. Verify 999, 1000 and 1001 ms with grip delivered before any periodic tick at the boundary.
- Fail closed if native checks are compiled out, run the harness negative control, and use fresh simulated heartbeat evidence in the congestion fixture. Verify the actual serial service under the existing 50 ms modeled budget and rerun all seeded schedules.
- Run desktop regression and the pinned ESP32-S3 compile only, then request the narrow independent Astra Medium review. A checkpoint remains conditional on both blockers closing.

### Final M6 closure and checkpoint handoff (2026-12-15)

- The T2 grip entry point now receives the controller monotonic timestamp and rejects positive grip at or after the unchanged 1000 ms lift deadline before setting evidence. Immediate and deferred PICK completion use the same evidence gate. Native regression accepts grip at 999 ms and permits deferred reporting of that valid evidence. At 1000 and 1001 ms before any service tick, it requires the Scale fault and no PICK COMPLETE or PLACE acceptance.
- The optimized native harness builds with -UNDEBUG and fails compilation if NDEBUG survives. The same executable's negative-control invocation emitted the expected assertion diagnostic and exited nonzero. Validated all 1000 seeded schedules and the portable serial congestion case with checks active. Fixture heartbeats arrive before watchdog expiry. The congestion run checks halted motion within the modeled 50 ms, both belt directions zero, and exact reconstruction of the status reply across bounded writes. The scale-silence fixture also maintains heartbeat so the intended scale gate is exercised.
- Offline verification on this checkpoint: focused 12 passed, full desktop 209 passed with no skips or failures and 54 existing scikit-fuzzy warnings. Full suite includes accept/reject transcript paths and all 26 frozen snapshot hashes. Arduino CLI 1.6.0 compile only, Arduino-ESP32 core 3.3.13, FQBN esp32:esp32:esp32s3, exit zero. Flash 282,667 bytes, static RAM 27,640 bytes. ELF SHA-256 6ad9beff838334ecffd6ac1b49765feeaeea4a5dc1dc27fc25e2564840c159f6. No hardware timing is established.
- Independent Astra Medium follow-up, limited to the T2 deadline and native verification gaps: both CLOSED, no critical or high finding remaining in scope. It reviewed code and regression evidence as provided and did not rerun the tests independently. Advisor restored to OFF.
- Scoped local checkpoint subject: "Complete Phase 3 offline arm safety". Locate the checkpoint for this handoff with git log -1 -- .codex/plans/2026-12-15-phase3-dual-arm-firmware-safety.md. This handoff and the active pointer are part of the checkpoint. Phase 2 parent was 0f77929.
- Fresh conversation: read AGENTS.md, the active pointer, and section 16 above. Start Phase 4 only after a distinct commissioning plan is approved. Keep staging disabled and actuator output inhibition intact. Require successful fuzzy warm-up and Brain readiness before ARM or collecting live evidence. Keep the two-second live-weight deadline. Next verify wiring/routes, motion limits, grip/payload, intake, scale, conveyor/sensing, and physical STOP and power behavior under that future plan. No Phase 4 work, hardware or serial access, flashing, or push occurred here.
