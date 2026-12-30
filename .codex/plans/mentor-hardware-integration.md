C:\Work\Kilo-Arm

# Mentor Hardware Integration — Audit and Proposed Plan

## 1. Recommendation and verified findings

Reuse the mentor’s taught motion, conveyor controller, and hardware configuration through one Kilo-Arm hardware adapter. Integrate HX711 into the same ESP32-S3 on DT GPIO15 / SCK GPIO16. Do not implement new inverse kinematics.

A thin Python adapter alone is insufficient for reliable physical operation: the mentor firmware needs focused safety changes before energized integration.

This audit was read-only. No project files were changed, applications started, serial connections opened, or firmware flashed. Static checks parsed 33 Python files and validated all eight saved scenario files against the current disk servo limits. Tests, firmware builds, and physical compatibility were not verified this session.

### Actual runtime architecture

| Project | Runtime path | Consequence |
|---|---|---|
| Kilo-Arm | main.py → injected Brain → YOLO → QR → scale → fuzzy → hardware | Its intelligence can remain the orchestration authority. |
| Kilo-Arm hardware interface | SerialESP32.send(dict) sends JSON and reads one response line | Incompatible with mentor commands and asynchronous telemetry. |
| Kilo-Arm physical cycle | PICK sends the entire pick/place request; PLACE only reports completion | The adapter must finish both taught phases before reporting success. |
| Kilo-Arm scale | main.py injects MockScale() in both simulation and real mode | Existing HX711 bench work is not connected to Brain. |
| Kilo-Arm bench firmware | Guarded single-joint controller with heartbeat, limits and PWM-off startup | Separate from Brain; cannot execute coordinated taught scenarios. |
| Mentor | Flask server owns camera, YOLO, fuzzy/ML decisions, scenario selection and serial | Running this beside Kilo’s controller would create competing authorities. |
| Mentor active motion | Nine image bands → taught pick script → optional taught placement script | Reusable without IK, but script coverage is incomplete. |

Kilo’s checked-in AGENTS.md is stale: firmware now exists. Its bench controller provides useful safety patterns and tests, but enabling its currently disabled playback would create a second motion implementation.

Mentor runtime evidence comes principally from server-detection-2.py (C:/Work/ArmTest/arm_belt_2/server-detection-2.py:2018), serial_utils.py (C:/Work/ArmTest/arm_belt_2/serial_utils.py:735), and robot_teaching_web.ino (C:/Work/ArmTest/arm_belt_2/robot_teaching_web/robot_teaching_web.ino:3334).

### Teaching, scenarios and calibration

- Firmware supports six logical joints: Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper. Base/gripper are declared MG995; the others MG996R.
- Motion uses synchronized quintic S-curve interpolation, nominal 20 ms updates and 120 ms waypoint pauses. Each waypoint currently blocks the main loop.
- RUNHOLD:<six-angle CSV>|... completes a phase and holds the belt; RUN:... completes and automatically resumes the belt.
- Actual saved scripts cover zone2–zone7 picks, plus white/yellow placement. Missing: zone1/8/9 picks, red placement, and a reject placement.
- All eight individual scenario files pass six-angle shape and current disk-limit checks. This establishes numerical consistency only.
- Legacy scenarios.json contains a gripper angle of 30°, outside the current 50–150° disk limit. Startup gives individual scenario files precedence and clears absent legacy targets.
- Active band selection uses a centered 400 × 300 pixel ROI, divided into nine rows and one column. Comments mentioning older layouts are unreliable.
- vision_workspace.py implements homography and robot-coordinate conversion. Saved configuration includes a homography, robot corners and pick height; however, active taught-band execution bypasses dynamic XYZ planning.
- IK execution is explicitly disabled, and legacy robot endpoints return HTTP 410. robot_config.json is therefore not an authoritative source for active joint motion or belt parameters.

The mentor HMI provides serial connection/logging, joint jogging, home, channel mapping, limits, teaching through GETPOS, scenario editing/playback, conveyor controls and calibration views. Position values represent commanded angles, not measured servo feedback.

## 2. Compatibility matrix and blocking risks

| Area | Mentor implementation | Kilo-Arm implementation | Assessment |
|---|---|---|---|
| I2C | SDA10, SCL11, address 0x40, 400 kHz | Current bench firmware: same pins/address, 100 kHz | Source-level pin agreement; bus reliability still requires commissioning. |
| PCA mapping | Firmware default [0,1,8,3,4,5]; disk [0,1,2,3,4,7] | Bench firmware [0,1,8,3,4,5] | Elbow and gripper conflict. Do not choose from defaults silently. |
| Servo pulses | 1000–2000 µs, 50 Hz; declared oscillator 27 MHz | Current bench: same pulse range, nominal 25 MHz calculation | Preserve mentor timing initially; measure actual pulses. |
| Older bench script | — | arm_test.py: GPIO8/9, address 0x70, 500–2500 µs | Different hardware assumptions; exclude from integrated runtime. |
| Home | [95,90,180,54,82,50], delay 0 | Same values shown as unverified references | Matching numbers do not establish safe physical home. |
| Limits | Disk: joints0–4 0–180°, gripper50–150° | Bench requires explicitly confirmed limits | Mentor playback does not enforce disk limits. |
| Serial | 115200; ASCII commands/events, ERROR: | Brain JSON; expects DONE or ERR: | Baud agrees; protocol does not. |
| Conveyor | BTS7960 RPWM2/LPWM4; 5 kHz, 8-bit | Current bench leaves conveyor untouched | Reuse mentor implementation. |
| Encoder | GPIO5/6, hardware PCNT, configured330 PPR | Older bench script assigns sensor/feeder5/6 | Older assignments conflict. Encoder scaling still needs physical verification. |
| Object sensor | LM393 GPIO19, active LOW, 80 ms debounce | Older bench sensorGPIO5 | Use commissioned mentor wiring. |
| HX711 | No integration | Tested S3 build DT15/SCK16, factor99.7130 | No conflict with mentor’s normal fixed assignments. |
| Alternate HX711 build | — | DevKit defaults DT18/SCK19, factor102.3 | Wrong profile; SCK19 conflicts with mentor sensor. |
| Emergency stop | STOP cancels sequence flags | Brain estop changes Python state; bench STOP cuts PWM | Three materially different behaviors; none establishes a complete physical estop. |
| Communication loss | Detection timeout holds belt; no general host heartbeat watchdog | Bench has1 s heartbeat; Brain serial timeout10 s | Integrated firmware needs explicit loss behavior. |

Important runtime configuration defect: mentor startup reads map/home files, but the serial-connect handler does not call their synchronization functions. Comments promising synchronization on connection do not match that path.

SETMAP also leaves old PCA channels producing their previous pulses. Remapping must happen while disarmed, with old outputs disabled and readback verified.

### Safety blockers

1. Boot motion: mentor firmware immediately writes home PWM using its default map, then starts the conveyor at target60 RPM.
2. Incomplete STOP: the HMI emergency button sends only STOP. Its handler neither stops belt output nor disables servo PWM, and blocking waypoints delay command processing.
3. Playback validation: firmware tolerates incomplete waypoint values and limits angles only to the general0–180° range. It does not enforce calibrated joint limits. The command buffer also has a600-character cap despite allowing30 steps.
4. No complete watchdog: host loss during execution or between phases lacks a general latched recovery policy.
5. Stall reporting: conveyor stall detection sets a flag/log; it does not itself establish a protective shutdown.
6. Physical gripper: the December12 report (C:/Work/ArmTest/arm_belt_2/docs/DAILY_REPORT_2026-12-12.md) records five joints passing but physical gripper failure despite changing PCA registers. Physical home remained pending. These are historical observations, not verification today.
7. Brain recovery: hardware errors return to IDLE; backend estop cannot interrupt blocking send(). Damaged parcels bypass weighing, and overweight parcels are routed toward REJECT—neither is sufficient protection against lifting beyond the arm’s real capacity.

### Updated HX711 conclusion

The S3 build profile (firmware/hx711_test/platformio.ini) confirms DT15 / SCK16 / factor99.7130. The README records calibration using a230 g reference; the user confirms successful hardware testing.

Same-S3 integration is preferred, subject to these conditions:

- Preserve factor99.7130, existing gain/channel and grams-to-kilograms conversion. Do not substitute102.3.
- Preserve the bench sketch unchanged. Its tare offset is runtime state, so the integrated controller needs deliberate empty-platform tare after startup; never automatically tare a parcel.
- Do not copy read_average(10), tare(10) or readiness waits into the control loop. They block; the installed HX7110.7.5 library’s read() itself calls an indefinite readiness wait.
- Use a bounded, ready-only single-conversion reader and accumulate samples across loop iterations. Sample while the station is stationary before grasping; keep STOP, heartbeat and belt service responsive.
- Restrict raw diagnostics: PCA:PINS accepts arbitrary pins and could seize15/16.
- Source assignments are conflict-free; physical wiring, power integrity and loaded-cell interference still require supervised checks.

## 3. Proposed integration boundary and component ownership

Kilo YOLO → QR → real scale → existing fuzzy → Brain
                                                │
                                  Mentor hardware adapter
                                  one serial owner + job state
                                                │
                         ESP32-S3: taught motion + belt + HX711

Brain owns decisions. The adapter owns hardware transactions. Firmware owns actuator timing and interlocks.

Preserve existing YOLO weights/dataset tooling, QR payloads, fuzzy calculations, FSM states and simulation interfaces.

### Recommended interface

Keep send(dict) -> (ok, reason) for existing mocks and legacy tests. Add an asynchronous interface for the integrated hardware path:

start(request) -> job_id
poll(job_id) -> status
cancel(job_id) -> None
status() -> controller_snapshot

scale.read_kg() -> float

- PICK starts and polls the complete pick-plus-place job across successive Brain.step() calls. PLACE remains reporting-only.
- One shared session handles receive parsing, heartbeat, weight snapshots, commands and cancellation. Scale must not open another connection.
- Add correlated job/phase acknowledgments to the firmware protocol. Acceptance, trajectory completion and physical grasp success remain distinct.
- Reboot, disconnect, timeout or ambiguous completion latch the hardware controller fault. No automatic replay or belt restart.
- Keep legacy simulation behavior where practical; add physical-path tests for the stronger fault rules.

### Fastest physical MVP

Start with one commissioned stopped station and one taught pick band. Accept detections only inside its verified pickup footprint.

Each sensor DETECT creates one cycle. Wait for belt settling, capture a fresh frame, retain its association through QR and weighing, and consume it once. Require object clearance before another cycle.

Map QR destinations A/B/C/REJECT to explicitly commissioned placement scripts. White/yellow names do not prove destination equivalence. Missing scripts inhibit the corresponding operation.

Fuzzy grip and speed remain calculated and reported, but percentages must not be treated as servo angles or measured force. Initially execute validated fixed motion/gripper profiles and expose that limitation. Continuous grip/speed adaptation follows physical calibration.

Enforce the arm’s commissioned lifting limit before every pickup, including damaged and rejected parcels. Unsafe weight means hold for operator handling, not automatically lift to REJECT.

### Proposed files and reuse inventory

comms/
  mentor_adapter.py          # New asynchronous Brain bridge
  mentor_session.py          # Adapted serial transport, codec and job tracking
hardware/mentor/
  original/                 # Unmodified selected source/config snapshots
  profiles/                 # Separately commissioned configuration
firmware/mentor_control/
  mentor_control.ino        # Attributed mentor fork with focused safety/HX711 work
tests/
  test_mentor_adapter.py
  test_mentor_protocol.py
  test_mentor_firmware.py

| Action | Components |
|---|---|
| Copy with provenance | Mentor sketch, required serial helper portions, map/home/limits, selected scenarios; calibration JSON as reference |
| Adapt | Serial transport, firmware safety/execution loop, HX711 sampling, scenario validation, Brain hardware path and main.py wiring |
| Retain | Kilo intelligence, simulation, tests, dataset/model pipeline, existing bench firmware and GUIs |
| Reuse selectively later | Mentor teaching/HMI controls through the same hardware owner |
| Exclude from integrated execution | Mentor YOLO/fuzzy/ML controller and standalone server; Kilo legacy bench controllers |
| Retain as historical alternatives | Existing JSON SerialESP32, older firmware and tools; delete nothing |

The standalone mentor HMI must not run concurrently against the same port. Teaching and automatic operation are mutually exclusive modes of the shared controller. Full HMI migration is deferred until the first physical cycle works.

Record original paths, file hashes, inherited versions and local changes. Identify mentor motion/belt/teaching code, Kilo intelligence, bogde HX711 code, and newly written integration/safety logic separately. Check licensing before redistribution.

## 4. Migration phases, dependencies and effort

No implementation begins during this audit phase.

| Phase | Work | Verify before advancing |
|---|---|---|
| 1. Freeze selected assets | Snapshot provenance; select one pickup script; create separate deployment profile | Source assets unchanged; selected scripts pass limits, mapping and length checks |
| 2. Offline adapter | Single serial session, event parser, job correlation, transcript simulator, async Brain path | Existing behavior preserved; stale events and failures cannot launch another cycle |
| 3. Firmware safety and HX711 | Disarmed boot; bounded motion ticks retaining S-curve; strict waypoint validation; latched STOP/watchdog; bounded scale sampling | Host tests and firmware compile pass; no automatic outputs or restart |
| 4. Commission hardware | Repair gripper; verify map, pulses, home, limits, sensor, encoder and scale location | Outputs-disconnected checks first; then supervised individual mechanisms |
| 5. Physical MVP | One band, one approved destination, real QR/weight/fuzzy decisions | Repeatable supervised cycles and fault tests |
| 6. Expand | Commission remaining destinations/bands; add teaching UI through shared owner | Each route separately accepted |

Firmware STOP should immediately zero both belt outputs and halt trajectory advancement, retaining the last servo command to avoid deliberately dropping the arm. Physical power cutoff and mechanical support remain necessary. Reset and rearm must be separate deliberate actions.

Remove implicit belt restart after DONE; require host authorization after completion and reconciliation. Restrict configuration changes and diagnostics to disarmed maintenance mode.

Dependencies:

- Existing Kilo Python dependencies suffice for the initial adapter; Flask is needed only if the teaching HMI is migrated.
- Mentor report identifies ESP32 Arduino core3.3.13, Adafruit PWM Servo Driver3.0.3 and BusIO1.17.4 as its successful historical build combination. Preserve this baseline pending a fresh build.
- Installed HX711 source is0.7.5. Pin the integrated dependency.
- Avoid broad toolchain upgrades: the mentor uses legacy driver/pcnt.h, documented as failing with core4.0.0.

Planning estimate: approximately 6–10 engineering days, excluding gripper repair, hardware availability and teaching additional routes. Same-S3 weighing is a modest addition; responsive motion cancellation and safety verification account for most firmware work.

## 5. Verification and acceptance

Offline

- Retain the existing suite; add adapter and firmware tests with no serial access.
- Validate every selected waypoint on host and firmware before any execution; reject malformed, truncated, oversized and out-of-limit scripts atomically.
- Inject duplicate/stale completion events, reset, disconnect, timeout and cancellation during every phase.
- Verify one serial owner, no replay after reconnect, no premature phase completion and no automatic belt restart.
- Verify missing route, invalid weight and excess lifting weight inhibit pickup.

Simulation

- Keep --sim hardware-free.
- Add a transcript-backed mentor simulator covering sensor, motion and scale events.
- Verify fresh stopped-frame selection, one-cycle consumption, QR failure handling and complete two-phase execution.

Outputs disconnected

- Verify disarmed startup, safe remapping, STOP, watchdog and deliberate rearm.
- Test HX711 absent/not-ready/disconnected without delaying control service.
- Preserve calibration factor; test empty tare, stability, freshness and correct kilogram conversion.
- Measure control-loop timing and STOP response with HX711 active. Target command-to-belt-zero/trajectory-halt within50 ms, subject to measured validation.

Supervised hardware

- Confirm physical DT15/SCK16 and the load path: the parcel must actually load the scale before weighing.
- Resolve gripper failure before pickup testing.
- Verify each joint/channel and safe travel without a parcel; establish safe home and mechanical support.
- Measure conveyor stopping distance, sensor behavior, encoder direction/scaling and scale stability under motor interference.
- Complete ten consecutive successful lightweight cycles on the first approved route, then test cancellation and communication loss.
- Add A/B/C/REJECT routes individually; do not claim complete sorting coverage before all required routes pass.

No new tests or builds ran during this phase; the completed checks were source tracing, Python syntax parsing and saved-scenario validation. Astra independently reviewed the architecture and safety boundaries; its earlier separate-scale recommendation was superseded by the user’s confirmed same-S3 hardware information.

DONE: Read-only comparative audit and proposed integration plan completed; no project files changed. Implementation awaits approval.
 
For the physical MVP, where should weighing run? The mentor firmware has no HX711 support. I recommend a separate scale controller initially to avoid changing its motion timing.

- Separate scale controller; retain real weighing
- Same ESP32-S3; add HX711 support before MVP
- Defer physical weighing; explicitly use mock weight for initial motion demo

---

## Status
- Approval: APPROVED for Phase 1 only by the user on 2026-12-13. Phases 2–6 are not approved.
- Execution: Phase 1 asset freeze completed; broader regression verification PARTIAL due to missing test dependencies. Stopped before Phase 2. The original audit above is preserved as historical text; the decision and execution record below supersede its pending-approval wording and separate-scale question.

## Objectives
Phase 1 only: freeze selected mentor assets with provenance, select one pickup script, create a separate non-operational deployment profile, and validate snapshot integrity, script limits, mappings and command lengths offline.

## Architecture decisions
- Final user decision: same ESP32-S3 HX711, DT GPIO15, SCK GPIO16, calibration factor 99.7130. Preserve gain/channel and grams-to-kilograms behavior; no implementation of HX711 sampling in Phase 1.
- Stage `zone5_pick_v2026-11-05.json` as the single candidate pickup: zone5 is the middle of the nine taught bands. Selection is for offline staging only, not proof of a commissioned pickup footprint.
- Snapshot all eight individual scenarios for reference; exclude legacy `scenarios.json` from executable selection because of its known out-of-limit gripper angle.
- Record firmware and disk channel maps separately. Leave the commissioned map and A/B/C/REJECT routes unset; do not resolve hardware conflicts by assumption.
- Preserve original source bytes separately from the deployment profile. Profile remains disabled and uncommissioned; no application integration, adapter or firmware fork in Phase 1.

## Constraints
Preserve all existing changes and all original audit findings, safety blockers and acceptance criteria above. No Astra consultation, physical hardware access, serial connections, server startup, firmware builds/uploads or Phase 2 implementation. No redistribution until licensing/permission is established.

## Files to touch
This plan, `.codex/ACTIVE_PLAN.md`, append-only recovery handoff, `hardware/mentor/original/` selected snapshots, `hardware/mentor/profiles/phase1-staging.json`, provenance/validation records and a README under `hardware/mentor/`, and `tests/test_mentor_assets.py` for offline asset checks. No existing application or bench code changes.

## Implementation phases
- [x] Phase 1: freeze selected assets -> 26 source/snapshot SHA-256 pairs match; 11 asset tests pass (eight scenarios, logical limits, mapping candidates, protocol size, disabled profile and HX711 settings). Existing suite run: 137 passed, 1 failed (missing SciPy), 4 errors (missing requests_mock fixture). Full regression verification remains PARTIAL; no application/dependency changes made.
- [ ] Phase 2: offline adapter -> NOT APPROVED; original phase criteria above apply.
- [ ] Phase 3: firmware safety and HX711 -> NOT APPROVED; original phase criteria above apply.
- [ ] Phase 4: commissioning -> NOT APPROVED; physical access prohibited this session.
- [ ] Phase 5: physical MVP -> NOT APPROVED.
- [ ] Phase 6: expansion -> NOT APPROVED.

## Acceptance criteria
All original acceptance criteria remain preserved above. Phase 1 completion requires unchanged source assets, attributable snapshots, a single selected pickup whose waypoints pass current disk limits and protocol length checks, explicit mapping conflict/uncommissioned status, and a separate disabled profile. Numerical consistency is not hardware safety certification. Stop after Phase 1.

## Advisor feedback
The original audit records Astra review as completed. No new consultation is authorized or needed; preserve its recorded findings and the user's superseding same-S3 decision.

## Progress
- 2026-12-13: Read the entire restored plan and project AGENTS.md. Located mentor source at `C:/Work/ArmTest/arm_belt_2`. Confirmed source JSON map `[0,1,2,3,4,7]` differs from firmware default `[0,1,8,3,4,5]`; bench S3 profile records DT15/SCK16/factor99.7130. These are file observations only. Next: snapshot selected sources and validate offline.
- 2026-12-13: Froze 26 files under `hardware/mentor/original/`, with SHA-256, source path, ownership, inherited versions and license notes in `provenance.json`. All 26 live source files and copies match. Verified 101 pre-existing files outside approved plan/pointer/handoff updates against the preservation baseline, including `.claude/`; original audit prefix retained unchanged.
- 2026-12-13: Selected zone5 pickup for offline staging only; all eight scenario files pass logical-joint limit/shape and 30-step/600-byte checks. RUNHOLD commands are 101–129 bytes before newline. Both candidate maps are structurally valid but differ; commissioned map, destinations, footprint and capacity remain unset. Profile is disabled. HX711 decision recorded as same-S3 DT15/SCK16/factor99.7130, gain128/channelA and grams-to-kg conversion0.001; integration is not implemented in Phase 1.
- 2026-12-13: `python -m pytest tests/test_mentor_assets.py -q` -> 11 passed, with a pytest-cache permission warning. Root `python -m pytest -q -p no:cacheprovider` -> collection error in existing MicroPython `firmware/arm_test/arm_test.py` (`No module named 'machine'`). Investigated with systematic-debugging; no source fix attempted. Scoped desktop run in sandbox -> 83 passed, 10 skipped, 1 failed, 48 errors, predominantly temporary-directory permissions. Authorized unsandboxed `python -m pytest tests/ -q -p no:cacheprovider --tb=short` -> 137 passed, 1 failed (`test_engine_reported`: `No module named 'scipy'`), 4 backend setup errors (`fixture 'requests_mock' not found`). No dependencies installed. Desktop host firmware-logic tests ran; no embedded firmware build/upload or hardware access occurred.
- 2026-12-13: Stopped after Phase 1. No Astra invoked, no serial opened, no application/bench code modified, no Phase 2 work started. Next action: await explicit Phase 2 approval; regression dependencies remain a reported limitation.

## Blockers
All original safety blockers remain open. Physical map, home, gripper, destination routes, capacity, scale load path and wiring remain uncommissioned. Licensing/redistribution permission is unverified. These block deployment, not a disabled offline asset freeze.
- Regression verification: current Python environment lacks SciPy and the requests_mock fixture; full desktop suite is not green. Root test discovery also collects a MicroPython-only bench script. These are reported without changing existing code or dependency state.

## Approval decisions (append-only)
- 2026-12-13, latest user message: "My final decision is to integrate HX711 into the same ESP32-S3 using DT GPIO15, SCK GPIO16, and calibration factor 99.7130."
- 2026-12-13, same message: "Phase 1 is approved. Execute Phase 1 only, following the original plan and existing AGENTS.md rules." Also: "Do not invoke Astra, access physical hardware, or proceed to Phase 2." Message identifier unavailable. This approves Phase 1 only, not commissioning or later implementation.

## Open questions
Before energized integration: resolve the original safety blockers and physical mapping, commission pickup/destination profiles, confirm licensing, and obtain subsequent phase approval. No additional answer is required for offline Phase 1 asset staging.

## Phase 2 execution handoff (2026-12-15)

### Status
- Approval: Phases 1 and 2 accepted. Phase 2 approval covered offline implementation only and a scoped checkpoint. Phases 3–6 remain unapproved.
- Execution: Phase 2 offline work complete at `0f77929`. The original Phase 1 status above is retained as history.

### Objectives and architecture decisions
- A single injected serial transport owns reads and writes. Test both through a transcript transport.
- Keep the existing simulation and legacy interface. Exercise the asynchronous Brain path through a separate offline entry point.
- Legacy firmware can emit uncorrelated events. Require explicit job/phase correlation in offline transcripts and never advance jobs on legacy completion lines. Firmware support remains Phase 3 work.

### Constraints and files
- Keep Phase 1 bytes and profile disabled. No serial ports, firmware changes, flashing or physical access.
- Touch desktop test setup, `comms/mentor_session.py`, `comms/mentor_adapter.py`, Brain, offline simulator wiring, tests, plan and pointer.

### Implementation and acceptance checks
- [x] Desktop collection and baseline → virtualenv root pytest; capture pre-existing failures/skips.
- [x] Session and protocol → verified strict encoding, receive fragmentation and legacy/correlated event separation.
- [x] Async adapter → verified two phases, one active job, cancellation, timeout, stale events and no replay.
- [x] Brain → verified sensor and weight gating, latched faults and legacy simulation compatibility.
- [x] Regression and transcript suite → verified baseline and end-to-end offline cycle.
- [x] Astra review → independent static review returned; confirmed host-side findings addressed and focused tests passed.

### Advisor feedback, blockers and open questions
- 2026-12-15: Astra (`gpt-6.3-astra`, Medium) completed one isolated, static review of the session, adapter and Brain. It identified queued/fragmented input before dispatch, deadline races, Boolean cycle claims, unexpected legacy motion, duplicate transport owners, silent abandoned parcels, buffered weights, repeated reads of the same QR frame, and timeout cancellation. Its review did not run tests.
- Confirmed host findings addressed: bounded receive draining before writes and terminal completion, post-receive expiry checks and one best-effort timeout cancellation, exclusive ownership of each injected transport, exact cycle identity through capture/weigh/dispatch, latched unexpected legacy motion, operator hold through clearance, stale buffered-weight invalidation after service gaps, and one QR decode of the captured stopped-frame. The tested cancellation guarantee is lock ordering: cancel before write prevents dispatch, cancel after dispatch targets the current phase. The adapter's explicitly supplied limit is authoritative for the mentor path. The legacy 2 kg placeholder applies only to the legacy path.
- Offline wire contract uses `DETECT:<cycle>`, `WEIGHT:<cycle>:<grams>`, `CLEAR:<cycle>`, `JOB:<phase-token>:<phase>:<waypoints>`, matching `ACCEPT` and `COMPLETE`, and best-effort `CANCEL:<phase-token>`. The frozen firmware cannot run this protocol. No automatic belt command, replay, port factory or recovery path is enabled. Physical STOP, settled-station detection, device-side freshness and calibration, restart/session handshake, heartbeat/watchdog, grasp verification, and commissioning remain open. A host timestamp only bounds time since receipt, subject to the service-gap guard.
- Phases 3–6 remain unapproved. The commissioning and licensing blockers above remain open.

### Approval decisions (append-only)
- 2026-12-15: User accepted Phase 1 and stated "Phase 2 offline implementation is explicitly approved." They approved the Phase 1 commit provided it contains only verified Phase 1 changes and excludes unrelated work. They selected the current model and Medium effort and requested an independent Astra review. Message identifier unavailable.
- 2026-12-15: User stated "Phase 2 offline implementation is accepted." They requested a scoped Phase 2 checkpoint and final handoff, and explicitly prohibited starting Phase 3, invoking Astra again, or accessing physical hardware. Message identifier unavailable.

### Progress
- 2026-12-15: Read AGENTS.md, active pointer and full mentor plan. Inspected the existing worktree and staged only the Phase 1 checkpoint assets and asset tests. Verified all 26 staged blobs preserve raw file bytes and all current source hashes match provenance. Added `-text` for frozen assets to prevent Git newline conversion.
- 2026-12-15: Phase 1 checkpoint `26a23f6`, limited to `hardware/mentor/` and `tests/test_mentor_assets.py`. Installed SciPy 1.18.1 and requests-mock 1.12.1 in `.venv`. Configured desktop test discovery under `tests/` and added SciPy to requirements. Sandbox run: 88 passed, 10 skipped, 44 setup errors (temporary-directory access denied). Authorized desktop run: 142 passed, 45 warnings, no test failures. No adapter code was present in the baseline.
- 2026-12-15: Protocol and asset checks: 19 passed. Session/adapter checks: 28 passed, including simultaneous starts, faults in both phases, and no replay after disconnect. The injected transport is serviced by the Brain loop, with a lock across reads, writes and state transitions. No real serial factory was added. PICK and PLACE use separate tokens and neither enables the belt. No claim of physical grasp or physical STOP follows a protocol acknowledgement or host cancellation.
- 2026-12-15: Brain, legacy FSM, protocol, adapter and frozen assets: 61 passed. Brain consumes one frame per correlated detection, rechecks same-cycle fresh weight at dispatch, and blocks unsafe weight for all routes, including rejects. Legacy `--sim` and live entry-point wiring are unchanged. The new path is exercised by injecting the controller and transcript into the same Brain used by `main.py`. Phase 3 must supply real transport wiring, heartbeat/watchdog, settled-station detection and actual scale/trajectory semantics before use.
- 2026-12-15: Authorized `.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=line -rs --disable-warnings` → 183 passed, 54 warnings. Compared to the verified 142-test baseline, 41 tests cover Phase 2. `git diff --check` passed; no changes relative to the checkpoint under `hardware/mentor/` or in the integrity test, and the index is empty. Selected Astra Medium for the requested consultation; selection alone did not invoke inference.
- 2026-12-15: Astra consultation completed. Post-review focused regression: 75 passed, including 14 additional tests. Revalidated all 26 raw checkpoint blobs and live source/snapshot hashes.
- 2026-12-15: Final desktop regression with the documented command → 197 passed, 54 warnings, zero failures or skips. `git diff --check` passed and the Phase 1 assets/tests have no changes relative to the checkpoint. Phase 2 remains uncommitted. No serial ports, hardware, firmware or mentor source modifications. Next action: wait for explicit Phase 3 approval.
- 2026-12-15: Warning-enabled rerun (`.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider --tb=line -rs`) → 197 passed, 54 warnings in 17.61 s. All 54 are one `DeprecationWarning` from scikit-fuzzy 0.5.0, `control/controlsystem.py:682`, with NumPy 2.5.5. It supplies the output array as a third positional argument to `np.maximum`; the supported form names `out=`. Counts: 18 legacy FSM, 27 fuzzy, nine mentor Brain. The 45 legacy occurrences match the baseline warning count. No test warning reported a safety or concurrency issue. This is a dependency compatibility issue for future upgrades, since an exception in the fuzzy engine can activate Kilo's existing fallback and change decision outputs.
- 2026-12-15: Phase 2 checkpoint `0f77929` includes exactly nine files: session/codec, adapter, Brain, transcript transport, three mentor test modules, `pytest.ini` and `requirements.txt`. The plan and pointer are workspace handoff records. Other workspace changes were excluded. No push, second Astra review, firmware work or hardware access.

## Phase 3 handoff for a fresh conversation

1. Open `C:\Work\Kilo-Arm`, read `AGENTS.md`, `.codex/ACTIVE_PLAN.md` and this plan. Verify current Git state, including existing unrelated changes, and wait for explicit Phase 3 approval. Phase 1 `26a23f6`; accepted offline Phase 2 `0f77929`. The staging profile remains disabled. Advisor starts OFF in a fresh session.
2. If Phase 3 is approved, start with host tests and a new attributed firmware fork. Preserve the 26 frozen snapshots and use the Phase 2 transcript tests as the initial wire contract. Specify the restart/session handshake and heartbeat, job/phase acknowledgement semantics, disarmed boot, bounded S-curve ticks, strict waypoint validation, latched STOP/watchdog, and deliberate rearm. Verify the behavior offline before any separately authorized hardware work.
3. Use same-S3 HX711 DT GPIO15 / SCK GPIO16, factor 99.7130, gain 128/channel A. Verify bounded ready-only sampling, explicit empty tare, freshness at the controller, and interaction with STOP and watchdog before commissioning. The host `CANCEL` is a best-effort request and physical actuation has no verification.
4. Carry forward open commissioning items: conflicting channel maps, historical gripper failure, safe home/pulses/travel, stable stopped pickup and scale load path, destinations, lifting capacity, and physical fault response. Zone 5 remains an offline candidate. Keep commissioning, physical MVP, expansion, and redistribution subject to their separate approvals or permissions.


## 2026-12-15 — Dual-arm master roadmap amendment (current draft)

[Authoritative Phase 3 plan and handoff](2026-12-15-phase3-dual-arm-firmware-safety.md). This amendment supersedes the earlier single-arm design and future phase numbering for planning only. All earlier decisions and checkpoint records above remain historical evidence. Phase 1 `26a23f6` and Phase 2 `0f77929` remain accepted. Phases 3–7 await separate approval. Execution has not started for Phase 3.

- Use one PC Brain, one serial session and one shared ESP32-S3 safety supervisor with independent Arm 1 and Arm 2 controllers, dedicated PCA9685 modules, one conveyor and same-S3 HX711 (DT15/SCK16, factor 99.7130, A/128). Keep both physical bus assignments, mappings and capacities unset. Two separate buses are candidates only.
- Process one parcel at a time. Grant exclusive motion ownership to Arm 1, Arm 2 or the conveyor. Global STOP and watchdog halt all three. Keep physical actuation compiled out in Phase 3 and staging disabled.
- Q12, 2026-12-15, user entry 209 in the linked plan's source conversation — “A — Controlled intake”. Require independently verified mass eligibility before Arm 1 lifts. Missing evidence or unsafe load requires manual hold.
- Create a persistent parcel ID before T1. Arm 1 transfers to scale, releases and withdraws. Persist stable weight before T2 to conveyor. Camera 1 links QR identity and expected-weight tolerance. Camera 2 inspects visible damage. Arm 2 sorts at the stopped station to A for pass or B for quality failure only. Record outcome, reasons and destination and confirm clearance before the next parcel.
- Separate parcel, station cycle, sample, job and phase identities. Validate local evidence at each transfer. Preserve the measurement for inspection without extending live pickup authority. Reuse the accepted adapter, Brain, transcript tests and frozen mentor references. Zone 5 is an offline reference only.

### Revised phases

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

#### Phase boundaries

**Phase 3:** Establish safe shared control software and offline evidence.

**Phase 4:** Establish what the actual hardware can safely do.

**Phase 5:** Integrate the complete inspection business workflow using commissioned configuration references and simulated execution.

**Phase 6:** Commission the complete physical sequence under supervision.

**Phase 7:** Improve reliability and throughput after collecting measured evidence.

Simultaneous arm movement, multi-parcel tracking and production optimization remain outside the MVP.

### Current handoff

Planning writes only. Q1–Q12 settled. Wait for explicit revised plan approval before implementation. No Advisor, hardware, commit or push authorized by this update.


## 2026-12-16 — Current execution roadmap

This update supersedes the execution status and Phase 5 grouping in the 2026-12-15 amendment. The historical checkpoints and decisions above remain in place.

| Phase | Deliverable | Current status |
|---|---|---|
| 1 | Mentor asset freeze and provenance | Accepted at `26a23f6` |
| 2 | Offline session, adapter and Brain integration | Accepted at `0f77929` |
| 3 | Dual-arm firmware safety foundation and bounded HX711 | Complete offline at `d2cff12`. [Phase 3 handoff](2026-12-15-phase3-dual-arm-firmware-safety.md) |
| 4 | Physical commissioning and safety validation | Pending separate authorization |
| 5A | [Database, backend and dynamic QR foundation](2026-12-16-phase5a-database-backend-dynamic-qr.md) | M0–M6 complete offline. Independent final review and checkpoint approval pending |
| 5B | Full offline inspection workflow and Brain integration | Pending separate authorization. Start with the Phase 5A handoff and simulated evidence |
| 6 | Supervised physical single-parcel MVP | Future |
| 7 | Reliability, throughput and production hardening | Future |

Phase 5A completed offline independently of Phase 4. Verified on PostgreSQL 17.12 with 56/56 acceptance scenarios, 109 backend tests, 209 desktop regressions, zero skips and no schema drift. See the [backend runbook](../../backend/README.md) and §15 of the Phase 5A plan for commissioning gates and the Phase 5B starting point. The Phase 5A plan records login throttling and revocation enforcement for subsequent requests, irreversible sorting authorization invalidation, physical evidence isolation with explicit provenance, and incremental Graphify rules. Phase 5B inherits the documented race between backend authorization revalidation and physical dispatch. Phase 4 retains commissioning and startup safety prerequisites.
