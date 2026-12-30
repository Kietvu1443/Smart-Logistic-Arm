# Project instructions

Smart-Logistic-Arm "brain": YOLO finds parcels → QR picks the drop zone → fuzzy logic rates risk/grip → FSM runs the cycle → commands go to an ESP32-S3 over serial and state is reported to a REST backend. README.md (Vietnamese) holds the full config, serial and REST protocol details. ESP32 firmware is in `firmware/` and the FastAPI/PostgreSQL backend is in `backend/`. Offline tests do not verify the physical arm; `.codex/ACTIVE_PLAN.md` records what has been checked on hardware.

## Commands
- Install: `pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121` first (otherwise ultralytics pulls CPU torch), then `pip install -r requirements.txt`.
- Tests: `pytest -q`; single test: `pytest tests/test_fsm.py::test_name -q`.
- Run sim (image-folder camera, mock scale/ESP32, no backend): `python main.py --sim [--show]`. Needs `models/best.pt` or it exits. `--show` opens a cv2 debug overlay (q quits). Real run: `python main.py`.
- Train: `python train.py` (YOLOv8n → `models/best.pt`); Colab path: `python tools/pack_dataset.py` then `colab/train_yolo_colab_boxes.ipynb`.
- Dataset tools (Tkinter GUIs): `python tools/capture_gui.py`, `python -m tools.label_gui`.

## Graphify (development only)

- From the repo root, query the existing graph before broad repository exploration. Use `graphify query "<question>" --budget <tokens>` with a focused question and a small budget. Use `graphify explain "<symbol>"`, `graphify path "<from>" "<to>" --undirected`, and `graphify affected "<symbol>"` for targeted navigation and impact analysis.
- Verify every inferred relationship you rely on and every safety-critical relationship against the source. For safety-critical paths, trace the actual conditions and call sites and check the relevant tests.
- Run `graphify update .` for local structural updates after major code milestones. Never run a full rebuild automatically. Run semantic document updates only when architectural documentation changes materially. Skip semantic extraction for minor documentation edits and get explicit user approval before spawning any Graphify semantic workers.
- Prefer deterministic local processing over LLM calls. Avoid repeated help commands, large graph dumps, and redundant validation.
- Keep `graphify-out/` local. Before building or sharing, review `.graphifyignore` and check the graph, report, HTML and cache for secrets, private paths, and captured data. Keep Git ignore rules enabled during extraction.
- The initial Kilo-Arm build skipped `docs/So_do_chan_dau_noi_ARM.docx` because Office conversion was unavailable, and partially parsed the vendored `HX711.cpp`. Unresolved edge references and collapsed relationships can leave gaps in dependency paths.

## Architecture
- `main.py` wires config + modules and loops `Brain.step()`. `--sim` swaps in `ImageFolderCamera`, `sim/mocks.py:MockESP32`, `MockScale`, no backend.
- `fsm/machine.py` `Brain`: one `step()` per call through IDLE→DETECT→SCAN→WEIGH→DECIDE→PICK→PLACE, plus ERROR and MANUAL (manual/estop commands arrive from backend polling). Hardware is injected (camera, detector, scale, esp32, backend), which is how tests use fakes.
- `vision/` (camera, detector wrapping ultralytics, `coords.px_to_mm` linear px→mm), `qr/decoder.py` (payload `P001|HN` → zone via `origin_to_zone`), `fuzzy/controller.py` (scikit-fuzzy with hand-written fallback; `engine` var says which runs), `comms/` (serial ESP32 JSON-line protocol, scale, HTTP backend; backend errors are logged only).
- `config.py` + `config.yaml`: zones, thresholds, coords, serial, backend, yolo (`device: auto|cpu|cuda:0`), camera source (folder path for sim, int for webcam).
- `tools/*_core.py` hold testable logic; `*_gui.py` are thin Tkinter wrappers. Labeling writes `dataset/labeled/<class>/<name>.txt`; an empty .txt means confirmed background. Export overwrites `dataset/data.yaml`.
- Dataset is currently 1-class (see `tools/pack_dataset.py` label check: class must be `0`), while `train.py` help text and README still mention 4 classes (box/bag/damaged/no_code).

## Notes
- `thresholds.max_weight_kg` (2.0) is a placeholder, not the arm's real limit.
- Repo text/comments/README are mostly Vietnamese; match existing style.

## Persistent planning workflow
- Use project-local `.codex/plans/` as the authoritative storage for implementation plans; create it when absent. This replaces the home-directory plan lookup for this project. Keep each plan in a separate descriptive Markdown file, preferably `YYYY-MM-DD-topic.md`; never overwrite an unrelated or historical plan.
- Maintain `.codex/ACTIVE_PLAN.md` as a lightweight relative link to the current plan, with its status and next action. Keep objectives, decisions, approval evidence, and detailed progress in the linked plan.
- At the start of every new session, after switching models, and before resuming implementation, read `.codex/ACTIVE_PLAN.md` and its linked plan. This explicit startup rule applies even when no request says to load a plan. If either is missing or the link is broken, report it and inspect project-local plans; do not silently choose a plan or invent context. Switching to a different task requires updating the pointer while preserving the previous plan.
- Before implementation, persist the plan with the project path on the first line and these sections: Status (execution and approval separately), Objectives, Architecture decisions (with reasons), Constraints, Files to touch, Implementation phases (checkboxes and a verification check per phase), Acceptance criteria, Advisor feedback, Progress, Blockers, Approval decisions, and Open questions. Use explicit `none` or `unknown` entries instead of omitting sections. Advisor starts OFF; do not fabricate feedback.
- After each implementation phase, tick only verified completed work, record checks and their results, update blockers and next actions in the plan, and refresh the active pointer. Also persist a handoff before ending a session or switching models. Distinguish observations, historical claims, assumptions, and unverified work.
- Never mark a plan approved without explicit user approval of that plan and scope. Record the user's wording, date, and available message reference in an append-only Approval decisions log. A request to implement work, advisor feedback, an existing implementation, or elapsed time is not proof of plan approval. Preserve rejections, revisions, withdrawn approvals, and previous approval scope; material scope changes require new explicit approval before calling the revised scope approved. This tracking rule does not create an extra confirmation gate for work the user already authorized.
- Preserve historical plans and approval decisions. Append dated progress/decision entries; do not erase prior decisions when changing current status. On completion or cancellation, keep the plan and point to the next current plan, or retain the finished plan with its terminal status if no successor exists.
- If Plan Mode prohibits file writes, keep the draft in conversation, then persist it and the pointer immediately upon entering execution mode, before any implementation changes. Never claim an in-memory draft is persisted.
- Preserve `.claude/` files and unrelated repository changes. When recovering an older plan, cite its source, retain recorded decisions verbatim or clearly attributed, and label unavailable context, approval, feedback, and completion as unknown. Related plans alone do not establish the missing plan's identity or authorize hardware work.


