# Active plan

- Plan: HMI 2.0 one-box sorting flow, in the main folder: `.claude/plans/pasted-content-id-6cd9-this-r-soft-karp-of-bf7ae3ba-802e-4529-9dc1-aef026b7a729.md`. It replaces [the earlier auto-flow plan](plans/2026-12-25-hmi2-auto-flow-sim.md).
- Execution: Built and tested in simulation only, uncommitted on branch `feat/hmi2-auto-flow` (worktree `awesome-blackburn-b8add4`). Firmware 2.7.0 compiled, not flashed.
- Approval: Approved on 2026-12-25 for simulation. No flashing, push or real motion.
- Next action: Bring the work to the main folder (ask first), then follow `hmi2/CHECKLIST_NGAY_MAI.md` on site.

## Prior Vision Camera Discovery & Lifecycle

- Plan: [Unified HMI Vision Camera Discovery, Shared Registry & Lifecycle Management](plans/2026-12-19-vision-camera-discovery-lifecycle.md)
- Execution: **Complete** — Shared camera registry (`tools/unified_hmi/camera_registry.py`), Windows-native DirectShow/MF enumeration, canonical `pnp:` deduplication, async scan skipping active streams, explicit states (`AVAILABLE`/`IN_USE`/`BUSY`/`DISCONNECTED`/`ERROR`), `device_id` persistence, idle 2.5 s hotplug sync, EN/VI translations, and all 9 regression scenarios implemented (uncommitted, not pushed).
- Approval: User requested investigation, fix, and extension into robust camera discovery & lifecycle management on 2026-12-19 (Phase 4 corrective refinement). No new packages; no commit/push; no AI/QR/FSM/firmware/actuation changes.
- Next action: Review changes and run supervised multi-camera physical verification on real USB cameras when ready. Do not push.

## Prior Unified HMI Vision Tab Layout Redesign & Read-Only Status Fields

- Plan: [Unified HMI Vision Tab Layout Redesign & Read-Only Status Fields](plans/2026-12-19-vision-tab-layout-redesign.md)
- Execution: **Complete** — Phase 1 (Commit 1 `4e61a6b`) and Phase 2 (Commit 2) complete (`node --check` exit `0`, offline `pytest` `41 passed`, headless Chrome CDP `ALL_CDP_CHECKS_PASSED` with 4 screenshots inspected; `live_core.py` and `stable_tracker.py` untouched). **SYNTHETIC** verified; **HARDWARE** unverified.
- Approval: Approved on 2026-12-19 for addendum, Option B Cam 2 read-only fields, removal of all 4 duplicate Hardware Profile cards (canonical card in `ws-hardware`), strict 500 ms continuous TTL, and final adjustments. Separate from Phase 4A/4B; no new packages; no hardware actuation/flashing/serial.
- Next action: STOP for review. Do not push or run hardware actions without explicit authorization.

## Prior Dual-Camera Vision Upgrade (Cam 1 Inspection + Cam 2 QR)

- Plan: [Dual-Camera Vision Upgrade (Cam 1 Inspection + Cam 2 QR)](plans/2026-12-19-vision-dual-cam-upgrade.md)
- Execution: **Phase 4A Complete** (Step 3A.1 `e477e49`, Phase 3B `d4a77c6`, Phase 3A `b36bf84`, Phase 2.1 `03ca2bb`, Phase 2 `1d5b5bc`, Phase 1 `021a69e`). Step 0 fixes applied (`_process_frame_sync` off event loop; `time.perf_counter_ns()` clock fixing `frame_age_ms=0.0` -> `5.79 ms`; `method="browser_hint"` + `server_verified=False` + `to_backend_scan()` guard; `dist/qr_hard_unread_contact_sheet.png`). Added `new_label_svg`/`new_labels_pdf` (logo default OFF, legacy reprints preserved), A4 presets `30/40/50 mm` (`42/20/12` per page), frozen `tests/fixtures/qr_print/` (`seed=41029`, `n=108`, `false_accepts=0`, best ECC `M`/`Q`), A4 physical test sheet `dist/kilo-arm-phase4a-physical-test-sheet-a4.pdf` + `tests/fixtures/qr_real/labels.json` (`qr.example.test`, `n=0` real photos), `docs/qr_payload_shortening_proposal.md` (doc only), and provisional `"lean"` default (`full` selectable; matched on `qr_dev` `42/44`, `qr_eval` `44/44`, `qr_hard` `18/30`, `0` diffs, `0` overruns, `0` false accepts). `node --check` exit `0`, Cam 2 gate `preview_ratio=0.968`, desktop `223 passed, 30 deselected`, backend offline QR `12 passed, 2 deselected`, frozen-path diff empty. `test_hx711_weight_window.py` untouched.
- Approval: Approved on 2026-12-19 for frozen Phase 0–4 roadmap, **Phase 2** (`1d5b5bc`), **Phase 2.1** (`03ca2bb`), **Phase 3A** (`b36bf84`), **Step 3A.1** (`e477e49`), **Phase 3B** (`d4a77c6`), and **Phase 4A** (this commit). Phase 4B requires separate explicit approval after physical print/photo capture. No flashing/serial/actuation, no code deletion, no new packages.
- Next action: STOP — print `dist/kilo-arm-phase4a-physical-test-sheet-a4.pdf` at 100%, photograph labels with cam2 into `tests/fixtures/qr_real/`, and await explicit approval before Phase 4B.

## Prior Unified HMI Camera Scan Timeout, OpenCV Warning Spam & Client Disconnect Fix

- Plan: [Unified HMI Camera Scan Timeout, OpenCV Warning Spam & Client Disconnect Fix](plans/2026-12-19-unified-hmi-camera-scan-disconnect.md)
- Execution: Complete — committed on `feat/sim-show` as `1aa3a70` (`fix: camera scan timeout and disconnect handling`).
- Approval: User reported runtime traceback on 2026-12-19; commit explicitly authorized under Q1 Option B on 2026-12-19.
- Next action: Superseded by Dual-Camera Vision Upgrade (`feat/vision-dual-cam-upgrade`).

## Prior Persistent Hardware Profiles & Automatic Settings Restoration in Unified HMI

- Plan: [Persistent Hardware Profiles & Automatic Settings Restoration in Unified HMI](plans/2026-12-18-unified-hmi-persistent-profiles.md)
- Execution: Complete — `profile_store.py`, ACK-only persistence, 3-state Saved/Pending/Firmware-Confirmed sync table, "Apply Saved Profile" with readback skip, Export/Import/Reset, Vision/AI model prefs, and safety invariants verified (`17` Unified HMI + `27` frozen commissioning/asset tests + `node --check` + Playwright E2E).
- Approval: User requested implementation on 2026-12-18; formal plan approval none. Flashing, serial access, and hardware actuation remain unauthorized.
- Next action: Physical validation explicitly pending — await separate explicit authorization before flashing COM12 or running supervised hardware validation.

## Prior Expose Existing COMMDIRECTGRIPPER (J5 Motion Mode) in Unified HMI Robot Teaching

- Plan: [Expose Existing COMMDIRECTGRIPPER (J5 Motion Mode) in Unified HMI Robot Teaching](plans/2026-12-18-unified-hmi-j5-direct-gripper.md)
- Execution: Complete — `j5_motion_mode`, `#j5MotionMode` selector (S-Curve default / Direct PWM), badge, gate hint, rollback, `EN/VI` strings, and offline regression tests verified (`node --check` exit 0, Unified HMI `13 passed`, frozen commissioning/asset `27 passed`).
- Approval: User requested implementation on 2026-12-18; formal plan approval none. Flashing, serial access, and hardware actuation remain unauthorized.
- Next action: Physical validation explicitly pending — await separate explicit authorization before flashing COM12 or running supervised hardware validation.

## Prior Self-Contained Arduino IDE 2.3.11 Sketch for Kilo-Arm C4 Physical Teaching Firmware

- Plan: [Self-Contained Arduino IDE 2.3.11 Sketch for Kilo-Arm C4 Physical Teaching Firmware](plans/2026-12-18-arduino-ide-sketch-export.md)
- Execution: Complete — self-contained sketch created at `firmware/kilo_arm_c4_physical_teaching/` (11 byte-for-byte frozen files + `README.md`), verified offline with `arduino-cli compile --fqbn esp32:esp32:esp32s3` (`317,947` bytes flash, `27,960` bytes RAM, SHA-256 `88028DE0539654FA5FB794E28B71550E13EB43BFF6AE0B8831857E0EE0F6B2E3`), native C++ safety suite passed, and `pytest` (`27 passed in 13.11s`).
- Approval: User requested implementation on 2026-12-18; formal plan approval none. Flashing, serial access, and hardware actuation remain unauthorized.
- Next action: Open `firmware/kilo_arm_c4_physical_teaching/kilo_arm_c4_physical_teaching.ino` in Arduino IDE 2.3.11 using the documented settings when ready; await separate explicit authorization before flashing COM12 or running supervised hardware validation.

## Prior Kilo-Arm Unified Operational HMI Redesign

- Plan: [Kilo-Arm Unified Operational HMI Redesign](plans/2026-12-18-kilo-arm-unified-hmi.md)
- Execution: Offline & simulated implementation complete in `tools/unified_hmi/` (`42` Unified HMI + domain tests passed, `39` frozen J5/commissioning regressions passed, browser E2E `E2E_ALL_5_WORKSPACES_PASSED`, legacy HMI verified independently on HTTP 200, frozen SHA-256 verified).
- Approval: Explicitly approved on 2026-12-18 for isolated offline/simulated implementation and browser E2E verification; flashing, serial access, and hardware actuation remain unauthorized.
- Next action: Physical validation explicitly pending — await separate explicit authorization before flashing COM12 or running supervised hardware validation.

## Completed J5 MG996R Gripper Calibration Safety & Verification Hardening (Frozen Baseline)

- Plan: [J5 MG996R Gripper Calibration Safety & Verification Hardening (Offline Only)](plans/2026-12-18-j5-gripper-calibration-safety.md)
- Execution: Offline implementation, regression testing (`39 passed in 33.08s`), JS syntax checks, and ESP32-S3 compile-only check (`317,943` bytes flash, SHA-256 `1F4AED1ECD9AF7C0280913596A9B8D511A71282AC761F8CCB98F9409001273C7`) complete. Recoverable checkpoint saved at `dist/checkpoints/2026-12-18-j5-frozen-pre-unified-hmi/`.
- Approval: Explicitly approved on 2026-12-18 for offline implementation, regression testing, and compile-only checks; flashing, serial access, and hardware actuation remain unauthorized.
- Next action: Await separate explicit authorization before flashing COM12 and running supervised hardware validation.

## Prior Phase 4A physical commissioning and Teaching Studio handoff

- Plan: [Phase 4A physical commissioning and Teaching Studio](plans/2026-12-16-phase4a-physical-commissioning-demo.md)
- Execution: Restored Mentor's provisional J5 Gripper (actual model **MG996R**) range **`[70°, 105°]`** across UI, `.mentor-hmi/scenarios.hardware.json`, server (`PHYSICAL_DEFAULT_LIMITS` + auto `COMMSETLIMITS` on connect), and firmware (`kLow[5]=70, kHigh[5]=105`, compiled SHA-256 `E490400C874710A45BD1E68A9160787521E422B4F9936A75DE0E7DABB6E53726`). Live HMI is running at `http://127.0.0.1:8765/` (`--port COM12 --allow-physical`).
- Next action: Operator to refresh (`Ctrl+F5`) `http://127.0.0.1:8765/`, run supervised unloaded J5 opening/closing validation within `70°–105°`, and verify J2 physical wiring on `CH2` before updating the channel map from `[0,1,8,3,4,5]` to `[0,1,2,3,4,5]`.

## Prior QR pilot named camera picker handoff

- Plan: [QR pilot named camera picker](plans/2026-12-17-qr-pilot-camera-picker.md)
- Approval: User requested a fix. Formal plan approval none.
- Execution: Complete. Focused API tests, JavaScript syntax and Playwright synthetic camera switching passed. Restart the regular QR pilot and verify the physical webcams.

## Prior camera selection handoff

- Plan: [QR pilot camera selection](plans/2026-12-17-qr-pilot-camera-selection.md)
- Approval: User requested implementation. Formal plan approval none.
- Execution: Complete. Fake-camera test and JavaScript syntax check passed. Next action is to restart the QR pilot and try both physical webcams.

## Completed full A4 QR pilot handoff

- Plan: [Full A4 QR pilot sheet](plans/2026-12-17-full-a4-qr-pilot-sheet.md)
- Approval: Approved with isolated test registration, durable retry keys and IDs, and delivery only after registered-label validation.
- Execution: Complete. 42 registered labels exported and decoded, and 143 backend tests passed on fresh PostgreSQL. Next physical step is to print `dist/kilo-arm-qr-pilot-42-labels-a4.pdf` at 100% and run the operator webcam pilot.

## Pending PatchCore handoff

- Plan: [PatchCore visual anomaly detection milestone](plans/2026-12-16-patchcore-anomaly-detection.md)
- Approval: Approved on 2026-12-16 for Phases 1–3 with 7 adjustments (separate crop failure/ambiguity reporting & E2E inclusion, descriptive bootstrap CIs, no physical-object independence or cross-size generalization claims, no test/unsupported val size-specific calibration, exact standalone export parity, preserve existing models/config/handoffs, keep experimental). No commit, push, or production Brain integration.
- Execution: Phases 1–3 complete (4/4 pytest tests pass; `dist/patchcore_dataset.zip` 56.97 MB ready; `models/best.pt` & `models/best_v2.pt` untouched). Stopped at Colab training handoff: upload `dist/patchcore_dataset.zip` to Google Drive and run `colab/train_patchcore_colab.ipynb`, then place exported artifacts in `models/patchcore/` to resume Phase 4.
- Completed prerequisite: [YOLO V2 fine-tuning milestone](plans/2026-12-16-yolo-v2-finetuning.md) (`models/best_v2.pt` benchmarked against `models/best.pt` on locked 75-image test set; `models/best.pt` preserved; awaiting explicit user decision on promoting `models/best_v2.pt`).

## Pending Local QR parcel pilot handoff

- Plan: [Local QR parcel pilot](plans/2026-12-16-local-qr-parcel-pilot.md)
- Approval: Implementation approved on 2026-12-16 with test namespace, A4 preview and pilot-first verification. No commit or push approval.
- Execution: Development is at `0006` after a verified backup and restore rehearsal. The updated app is open at `http://127.0.0.1:8766/` with Product Management and Admin-only edits. Re-exported the nine existing parcels to `dist/kilo-arm-qr-pilot-nine-labels-with-skus.pdf` with three validated labels per SKU. Real weights and tolerances are unset.
- Next action: print the A4 PDF at 100% and run the operator webcam pilot. The larger physical scan matrix follows a successful initial pilot. Specifications are required before quality approval or sorting.

## Prior Phase 4A commissioning handoff

- Plan: [Phase 4A — Physical feasibility and supervised demonstration](plans/2026-12-16-phase4a-physical-commissioning-demo.md)
- Approval: Phase 4A, G0 and offline implementation authorized. The operator separately confirmed isolation and authorized the COM12 upload and USB-only verification. Physical output inhibition remains required.
- Execution: The reused Mentor Web HMI is primary at `http://127.0.0.1:8765/`. COM12 reported fresh inhibited status with Software STOP latched. Browser tests and 216 desktop regressions passed. The desktop GUI is retained as a fallback.
- Next action: stop at the physical approval gate. Powered work remains blocked until the independent E-STOP and power-loss protection are installed and verified, with separate approval for any powered activity.
- Boundaries: Flashing, energization, movement, commits, pushes and deployment require separate authorization. Phase 5B remains future work.
- Baseline: [Phase 3 offline handoff](plans/2026-12-15-phase3-dual-arm-firmware-safety.md) at checkpoint `d2cff12`. [Master integration roadmap](plans/mentor-hardware-integration.md).
- Updated: 2026-12-16.

## Pending Phase 5A handoff

- [Phase 5A — Database, Backend and Dynamic QR Foundation](plans/2026-12-16-phase5a-database-backend-dynamic-qr.md), approved for persistence with the adjustments in §16.
- M0–M6 complete offline and M1–M5 accepted. All seven final-review remediations were verified. Migration `0006` upgraded, downgraded and re-upgraded with legacy records. Final recorded runs passed 136 PostgreSQL backend tests and 209 desktop tests with zero skips. Alembic reported no schema drift. See §11.
- Next action on resumption: independent re-review of the remediation, then separate checkpoint approval.

Workflow implementation history: [Persistent project planning workflow](plans/2026-12-13-persistent-planning-workflow.md).

Completed standalone bench work: [HX711 finalization](plans/2026-12-16-standalone-hx711-finalization.md).
