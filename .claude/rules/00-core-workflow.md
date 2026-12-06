# Core Multi-Agent Workflow Rules

- **Design, Implement, Verify Separation**: The agent that writes production code (`dev`) must NEVER approve its own work or modify verification tests/snapshots (`qa`). Final PR readiness is judged independently by `reviewer`.
- **Single-Purpose Slices**: Every task / PR must do ONE kind of work (e.g., structural move, behavior/logic change, test addition, or docs/design). Never mix refactoring moves with logic fixes.
- **Evidence Over Assertion**: "I checked it" is not evidence. Every handoff and completion report must paste exact command outputs (`pytest`, `mypy`, `ruff`, `lint-imports`, `git diff --stat`).
- **Respect Path Ownership**: Each subagent may edit ONLY paths declared for its role in `.claude/agent-permissions.json`. When a needed edit falls outside your role, stop and hand it back to the orchestrator.
- **Plan Before Acting**: Before editing code or generating large artifacts, state a concise plan and wait for confirmation (unless explicitly told to proceed autonomously for a pre-approved slice).
- **Record Session State**: At the end of a slice, before `/compact`, or at end of day, invoke `scribe` (via `/session-log`) so decisions, verdicts, and handoff notes are persisted in `docs/sessions/`.
