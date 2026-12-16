C:\Work\Kilo-Arm

# Persistent project planning workflow

## Status
- Implementation: completed (documentation workflow); mentor recovery remains blocked in its separate plan.
- Approval: no explicit approval of this plan recorded. The user's 2026-12-13 request authorizes the documentation changes; it is not approval of a generated plan.

## Objectives
Persist project plans, an active pointer, session handoff instructions, and honest recovery of available hardware planning context.

## Architecture decisions
- Store one descriptive Markdown file per plan in `.codex/plans/` so history survives sessions.
- Use `.codex/ACTIVE_PLAN.md` only as a relative link and short handoff summary; the linked plan is authoritative.
- Preserve `.claude/` as original evidence rather than rewriting historical plans.

## Constraints
Documentation only. Preserve unrelated changes. Do not modify application code, access hardware, or infer approvals or missing mentor requirements.

## Files to touch
`AGENTS.md`, `.codex/ACTIVE_PLAN.md`, this plan, and `.codex/plans/2026-12-13-mentor-hardware-integration-recovery.md`.

## Implementation phases
- [x] Inspect project instructions and available historical plans -> verify source files and record recovery limits.
- [x] Persist workflow instructions and recovery record -> Python validation passed for both plan schemas, all source/pointer links, and key enforcement clauses.
- [x] Validate preservation and finish handoff -> all eight `.claude/` SHA-256 hashes match baseline; repository status retains prior unrelated entries; handoff updated.

## Acceptance criteria
- Project-local storage exists, plans have all required sections, and the pointer resolves.
- Instructions require startup/model-switch reads, phase updates, explicit approval evidence, historical preservation, and persistence immediately after leaving write-prohibited Plan Mode.
- Missing mentor context is reported without inventing scope; `.claude/` and unrelated files remain unchanged.

## Advisor feedback
Advisor OFF. No advisor review requested or performed.

## Progress
- 2026-12-13: Validation passed via a Python documentation check (required sections, project paths, links, workflow clauses). All eight `.claude/` files match baseline SHA-256 hashes. `git diff --check` exited 0; new untracked documentation was checked directly by Python. Git emitted permission warnings for the global ignore file; repository status remained readable. No application tests needed for documentation-only changes; no hardware accessed. Workflow complete; active pointer retains the blocked mentor recovery as the next outstanding task.
- 2026-12-13: Added project workflow rules, a blocked recovery record with historical source links, and the active pointer. Next: validate required sections, links, and preservation.
- 2026-12-13: Read `AGENTS.md` and eight historical `.claude/plans/` files. Found related scale, standalone bench-test, and I2C bring-up plans; no identifiable mentor integration plan or mentor approval record.
- Existing unrelated work includes firmware, tools, tests, notebooks, and a hardware document; preserve it.

## Blockers
Exact mentor integration scope, decisions, feedback, approval, and progress are unavailable in the inspected context. This does not block the planning workflow changes.

## Approval decisions (append-only)
- 2026-12-13: User requested implementation of the persistent planning workflow. No generated plan marked approved.

## Open questions
Where is the original mentor hardware integration plan or conversation? Recovery remains blocked until that context is available.
