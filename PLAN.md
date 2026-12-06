# Project Execution Plan (`PLAN.md`)

> Maintained by the `pm` agent. Do not check off exit criteria without verifiable evidence (command output, reviewer `APPROVE`, or human sign-off).

## 1. Project Overview

- **Project**: Fault Engine — mitmproxy-based reverse proxy for deterministic development fault testing (see `README.md`, `AGENTS.md`).
- **Primary Owner (Human)**: repository owner.
- **Workflow**: `/slice-workflow` with conventional prefixes (`.claude/rules/10-change-classification.md`); all commands via `bash .agent/run.sh`.

---

## 2. Human Escalation Queue (升级清单)

> Only items requiring a human decision belong here. AI agents MUST pause on blocking escalations.

| ID | Date | Workstream | Category | Decision Needed & Options | Recommended | Blocking? | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ESC-001 | 2026-12-06 | Console P0 (`c41a440`) | Admin security / behavior change | The admin Host guard now returns 403 for host names other than IP literals, `localhost`, `host.docker.internal` and `admin.allowed_hosts` (`/health` exempt). Options: (A) accept as shipped and document; (B) default `allowed_hosts` to permissive and make the guard opt-in. | A | No (shipped on branch, awaiting review) | `Open` |
| ESC-002 | 2026-12-06 | Console P1 | Product scope | Runtime controls need an engine change: per-rule enable/disable and temporary per-scope overrides ("next N requests to /x return 503"). Options: (A) runtime override layer consulted before rules; (B) only enable/disable. | A | Yes, for P1 | `Open` |

---

## 3. Active Workstreams & Exit Gates

### 3.1 Browser Console Roadmap

| Phase | Scope | Status | Evidence |
| --- | --- | --- | --- |
| P0 | `/ui` read-only dashboard + one-click actions, `/events` SSE, `/services`, `/state?preview=next`, Host/Origin guard | Done (branch `claude/focused-shannon-7jafz1`, `c41a440`) | `docs/verification.md` 2026-12-06; 625/626 tests (IPv6 sandbox failure, see KI-001) |
| P1 | Rule enable/disable, temporary per-scope overrides, online `explain` | Todo (blocked on ESC-002) | — |
| P2 | Schema-driven rule editor with YAML diff, validated hot reload (atomic plan swap, counter semantics on replace) | Todo | — |
| P3 | Export verify command / pytest snippet for CI | Partly done (verify form emits CLI command) | — |

Exit gate per phase: design spec in `docs/superpowers/specs/`, `qa` regression tests, usage docs updated, full container check green, browser walkthrough recorded in `docs/verification.md`, reviewer `APPROVE` + human sign-off.

### 3.2 Fault Pattern Roadmap (from `docs/fault-patterns.md`)

| Item | Status |
| --- | --- |
| Finer client acceptance (backoff after response, Idempotency-Key summary, post-cancel observation window) | Todo |
| Time-based recovery windows (circuit breaker open/half-open/close) | Todo |
| Partial response patch (missing field, wrong type, Retry-After) | Todo |
| Streaming slow-send / mid-body truncation | Todo |
| Cross-request state machines (async job, token refresh) | Todo |

---

## 4. Next Planned Slices

| Slice ID | Prefix | Target | Owner Agent | Prerequisite | Definition of Done | Status |
| --- | --- | --- | --- | --- | --- | --- |
| SLICE-001 | `test:` | Remove the port race in `test_failed_cleanup_retains_resource_and_ownership_for_retry` (KI-002) | `qa` | — | Test reserves ports without colliding with ephemeral binds; 20 consecutive full-suite runs green | `Todo` |
| SLICE-002 | `docs:` | Design spec for console P1 runtime overrides | `architect` | ESC-002 decided | Spec in `docs/superpowers/specs/` with Design-It-Twice comparison | `Todo` |

---

## 5. Daily / Milestone Status Digest

### 2026-12-06
- **Completed**: Console P0 shipped on branch; ported the `claude-template` generic core (rules, agents with project memory, hooks, skills, session logs) adapted to `AGENTS.md`.
- **Blocked**: None.
- **Human Decisions Needed**: ESC-001, ESC-002.
- **Next Step**: Review the branch; decide ESC-001/ESC-002; then SLICE-001.
