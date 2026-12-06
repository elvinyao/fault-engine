---
name: state-machine-audit
description: >
  Find all implicit state machines across an application or module (scattered boolean flags,
  nullable lifecycle fields, external status+label combinations, multi-step partial-failure states,
  and UI mode clusters). Use during Phase 0 discovery, before UT/IT test design, or Phase 5 DDD modeling.
argument-hint: "<target-path-or-module> [optional: --save docs/architecture/state-machines.md]"
context: fork
agent: architect
---

# Implicit State Machine Audit

Target: `$ARGUMENTS`

You are auditing the codebase to **find all of the implicit state machines in the app** — places where lifecycle states and transitions exist in practice without being explicitly modeled as a state machine.

## Where Implicit State Machines Hide

Search systematically across the target path for:
1. **Boolean / Flag Clusters**: 2+ flags whose combinations encode mutually exclusive or ordered modes (e.g., `is_synced`, `has_notified`, `is_dirty`, `is_loading`, `retry_count`).
2. **Nullable Lifecycle Fields**: Sequences of fields that transition from `None` -> populated in a fixed order (e.g., `jira_key`, `confluence_page_id`, `approved_at`, `published_at`).
3. **External System State Combos**: States split across external tools (e.g., Jira `status` + `labels` + `customfield_*`, Confluence page existence + `version.number`, Mattermost notification sent).
4. **Multi-Step Workflow / Partial-Failure Intermediate States**: Side-effecting pipelines (e.g., Jira create -> Confluence update -> Mattermost notify) where step `k` succeeds and step `k+1` fails or times out, leaving a half-completed state on retry.
5. **String / Dict Status Dispatch**: Ad-hoc `if status == ...` or `if "key" in payload:` branches scattered across multiple functions.
6. **UI Component Lifecycle Clusters** *(if frontend files are in scope)*: `loading` / `error` / `editing` / `submitting` / `modalOpen` combinations that permit impossible states.

## Required Audit Output

For **each** implicit state machine discovered, report:

1. **Name & Location**: Exact `file:line` references for every variable/branch participating in the state machine.
2. **State Variables & Implicit States**: Table mapping variable combinations -> implied state name, flagging **impossible / contradictory combinations** the code does not prevent.
3. **Transition Diagram**: Concise Mermaid `stateDiagram-v2` showing observed transitions (including error/retry/partial-failure paths).
4. **Risk & Edge-Case Table**:
   - Missing or illegal transitions (e.g., jumping directly to `Published` without `Approved`)
   - Partial-failure / non-idempotent re-entry risks
   - Race conditions / optimistic-lock conflicts (e.g., Confluence `409 Conflict`)
5. **Actionable Handoffs**:
   - **For `qa` (`/test-case-design`)**: Exact state-transition UT cases and partial-failure/re-entry IT cases to add.
   - **For `architect` / Phase 5**: Whether this machine should remain as-is (simple plumbing) or be refactored into an explicit `Enum` / state-transition table after safety nets stabilize (draft a `Proposed` ADR only if requested).

If `--save <path>` under `docs/architecture/` is specified, write the report there (within `architect` writable paths); otherwise return the report directly without modifying files.
