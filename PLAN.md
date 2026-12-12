# Project Execution Plan (`PLAN.md`)

> Maintained by the `pm` agent. Do not check off exit criteria without verifiable evidence (command output, reviewer `APPROVE`, or human sign-off).

## 1. Project Overview

- **Project**: mitmdump-devtest — standard `mitmdump` with a fault-injection add-on and a web UI, for development testing (see `README.md`, `AGENTS.md`, `docs/specs/2026-12-12-devtest-v2-design.md`).
- **Primary Owner (Human)**: repository owner.
- **Workflow**: `/slice-workflow` with conventional prefixes (`.claude/rules/10-change-classification.md`); all Python commands via `bash .agent/run.sh`.

---

## 2. Human Escalation Queue (升级清单)

> Only items requiring a human decision belong here. AI agents MUST pause on blocking escalations.

| ID | Date | Workstream | Category | Decision Needed & Options | Recommended | Blocking? | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ESC-003 | 2026-12-12 | v2 | Release | Merge `claude/devtest-v2-impl` into `main` (removes the v1 runtime; `devtest migrate` reads v1 files). Owner chose to keep it unmerged for now. | — | No | `Open` |
| ESC-004 | 2026-12-12 | v2 | Tooling | The spec's browser walkthrough record needs Playwright browsers, which are not in `uv.lock`; installing them needs the owner's yes. | — | Yes, for the walkthrough | `Open` |

ESC-001 and ESC-002 (the v1 browser console) are closed: the v2 spec decided not to merge that console, and the v2 UI replaces it.

---

## 3. Active Workstreams & Exit Gates

### 3.1 v2 (spec `docs/specs/2026-12-12-devtest-v2-design.md`)

| Slice | Scope | Status |
| --- | --- | --- |
| M0 | Technical spike (slow body, truncation, TCP RST, multi-mode, hot reload) | Done |
| S1–S6 | Rule model, engine, add-on, request log, CLI, presets and process manager | Done |
| S7–S8 | UI API and the seven plain-JavaScript pages | Done |
| S9 | Single Docker image, Chinese docs, v1 runtime removed | Done |
| Walkthrough | Real-browser walkthrough record | Todo (ESC-004) |

Evidence (2026-12-12, branch `claude/devtest-v2-impl`): `bash .agent/run.sh bash .agent/check.sh` green (407 passed, 3 skipped, coverage 93%, wheel smoke passed); `node --test tests/js/*.test.mjs` 38 passed; image built and run by hand.

---

## 4. Next Planned Slices

| Slice ID | Prefix | Target | Owner Agent | Prerequisite | Definition of Done | Status |
| --- | --- | --- | --- | --- | --- | --- |
| SLICE-001 | `test:` | Make `test_v2_engine::test_explain_large_ordinal_is_fast_or_refused` robust under load (KI-004) | `qa` | — | 20 consecutive full-suite runs green | `Todo` |
| SLICE-002 | `feat:` | Stable default for `devtest ui --run-dir` so orphan cleanup works outside Docker (KI-005) | `dev` | — | Orphans from a crashed UI are stopped on the next start | `Todo` |
