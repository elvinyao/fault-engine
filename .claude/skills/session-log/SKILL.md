---
name: session-log
description: >
  Synthesize the current or unsummarized session's raw hook logs, git state, agent verdicts, and
  decisions into a structured log under docs/sessions/, and update LATEST.md and INDEX.md.
argument-hint: "[optional-session-id-or-note]"
context: fork
agent: scribe
---

# Record Structured Session Log

Optional focus / note from user: `$ARGUMENTS`

## Live Context Snapshot
- Raw logs currently in `docs/sessions/raw/`:
!`ls -lt docs/sessions/raw/*.jsonl 2>/dev/null | head -n 10 || echo "(no raw jsonl logs yet)"`
- Current git branch & status:
!`git rev-parse --abbrev-ref HEAD 2>/dev/null && git status -s 2>/dev/null || echo "(not a git repo)"`
- Recent commits:
!`git log -n 8 --oneline 2>/dev/null || echo "(no git commits)"`

## Instructions for `scribe`
1. Identify the target session log(s) in `docs/sessions/raw/*.jsonl` that are not yet indexed in `docs/sessions/INDEX.md` (or match `$ARGUMENTS`). If no raw log exists yet (e.g., first run in a fresh repo), build the session log from git state, `PLAN.md`, and `$ARGUMENTS`.
2. Read the relevant raw JSONL events, `PLAN.md`, and `docs/sessions/INDEX.md`. Inspect targeted lines of `transcript_path` / `agent_transcript_path` only if needed to clarify key decisions or verdicts.
3. Write or update `docs/sessions/YYYY-MM-DD-<short-session-id>.md` using your standard structured template.
4. Refresh `docs/sessions/LATEST.md` (concise < 60 lines) so the next `SessionStart` hook injects crisp handoff context.
5. Update `docs/sessions/INDEX.md` including the raw JSONL filename so `session_context_loader.py` marks it summarized.
6. Confirm zero secrets/tokens/PII exist in all written files, and reply with the paths written plus a 3-bullet summary.
