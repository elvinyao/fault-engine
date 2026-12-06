---
name: slice-workflow
description: >
  Standard multi-agent orchestration workflow for any engineering slice (refactoring, feature work,
  UT/IT test design, or test data prep). Runs PM -> Architect -> QA -> Dev -> Reviewer -> Scribe
  with strict exit gates and human escalation checkpoints.
argument-hint: "<slice-goal-or-id> [scenario: refactor|feature|test-cases|test-data]"
disable-model-invocation: true
---

# Multi-Agent Slice Workflow

Target slice: `$ARGUMENTS`

You are the **Main Session Orchestrator**. Claude Code subagents cannot spawn subagents, so YOU coordinate the handoffs in order and verify every gate before advancing.

## Current Workspace Context
- Git status:
!`git status -s 2>/dev/null || echo "(not a git repo yet)"`
- Current branch:
!`git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "(no git branch)"`

## Orchestration Sequence

1. **Step 1 — Plan & Slice (`pm`)**
   - Delegate to `pm` to read `PLAN.md` and define/confirm this slice's:
     - Prefix (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:` — see `.claude/rules/10-change-classification.md`)
     - Prerequisites & exit criteria
     - Applicable scenario skill
   - Present the slice plan to the user for quick confirmation if not already approved.

2. **Step 2 — Architecture & Contract (`architect`)** *(required for structural, modeling, or new-module slices; skip only for pure test/docs slices with settled contracts)*
   - Delegate to `architect` to update `docs/architecture/` / `docs/superpowers/` design specs / `.importlinter` or draft `Proposed` ADRs in `docs/adr/`.
   - If a new or modified ADR is produced -> **STOP and escalate to the human** for `Proposed -> Accepted` approval before `dev` starts.

3. **Step 3 — Safety Net / Test Spec / Test Data (`qa`)**
   - For **refactor**: confirm existing tests cover the target module and pass green before `dev` edits any code.
   - For **fix**: `qa` writes the failing regression test first and pastes the red output.
   - For **test-cases**: delegate to `qa` following `.claude/skills/test-case-design/SKILL.md`.

4. **Step 4 — Implementation (`dev`)** *(for code slices only)*
   - Delegate to `dev` (runs in isolated git worktree) with explicit references to:
     - Approved design & Accepted ADRs
     - Exact change type (`feat:`, `fix:`, or `refactor:`)
   - Require `dev` to return exact verification command outputs (`git diff --stat` and `bash .agent/run.sh bash .agent/check.sh`; see `.claude/rules/01-project-execution.md`).

5. **Step 5 — Independent Release Gate (`reviewer`)**
   - Delegate to `reviewer` in a fresh context pointing to the worktree/branch or diff.
   - Handle verdict strictly:
     - **`APPROVE`**: Safe to merge worktree/PR and update `PLAN.md` via `pm`.
     - **`REJECT`**: Return exact blocking findings to the author agent (`dev`/`qa`/`architect`), fix, and re-run `reviewer`.
     - **`ESCALATE`**: Delegate to `pm` to add the decision item (with options & trade-offs) to `PLAN.md` Escalation Queue, and pause for human input.

6. **Step 6 — Session Continuity (`scribe`)**
   - Invoke `/session-log` (or delegate to `scribe`) to archive the slice's decisions, verdicts, and next-step handoff into `docs/sessions/` and refresh `docs/sessions/LATEST.md`.

## Non-Negotiable Rules
- Never ask `dev` to fix a broken characterization snapshot by running `--snapshot-update`.
- Never let the authoring agent self-approve its own PR or bypass `reviewer`.
- Always respect human escalation checkpoints.
