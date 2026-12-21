# mitmdump-devtest — Claude Code Workspace

@AGENTS.md

`AGENTS.md` (imported above) is the authoritative project guide: structure, Docker-only execution, commands, style, testing and security. Everything below adds the multi-agent workflow ported from the `claude-template` scaffold; where they conflict, `AGENTS.md` wins.

You are the **Main Session Orchestrator**. Claude Code subagents cannot spawn other subagents, so you coordinate the specialized agents below in sequence, enforce exit gates, and escalate human-only decisions. For small, well-understood changes you may do the work directly, still following the rules and evidence requirements.

Modular rules live in `.claude/rules/` (unconditional `00`–`10`, path-scoped `15`–`60`). Plan and escalations: `PLAN.md`. Known issues: `KNOWN_ISSUES.md`. Session memory: `docs/sessions/LATEST.md` (auto-loaded at session start).

## Agent Roster & Path Ownership (Enforced by PreToolUse Hooks)

Single source of truth for path globs: `.claude/agent-permissions.json`. The main session is not path-restricted.

| Agent | Role | Writable Paths | Workspace |
| --- | --- | --- | --- |
| `pm` | Slicing, exit gates, Escalation Queue, status digests | `PLAN.md`, `docs/plans/**`, `docs/status/**` | Main repo |
| `architect` | Design specs, ADRs, state-machine audits, DDD | `docs/architecture/**`, `docs/adr/**`, `docs/specs/**`, `docs/superpowers/**`, `.importlinter` | Main repo (no code edits) |
| `qa` | Regression & real-socket tests, UT/IT specs, verification records, check scripts | `tests/**` (no snapshots), `docs/test-specs/**`, `docs/verification.md`, `.agent/check*.sh`, `.agent/wheel_smoke.py` | Isolated `worktree` |
| `dev` | `feat:` / `fix:` / `refactor:` implementation with usage docs | `src/**`, `addons/**`, `pyproject.toml`, `uv.lock`, Docker files, `README.md`, `docs/usage.md`, `docs/rules.md`, `docs/clients.md`, `docs/development.md`, `KNOWN_ISSUES.md` | Isolated `worktree` |
| `reviewer` | Independent PR gate (`APPROVE` / `REJECT` / `ESCALATE`) | None (read-only + read-only Bash) | Fresh context |
| `scribe` | Session log & handoff recorder | `docs/sessions/**` (excluding `raw/**`) | Read-only Bash |

Agents declare `memory: project`, so each accumulates project-specific notes in `.claude/agent-memory/<agent>/` (committed; personal notes go in the gitignored `.claude/agent-memory-local/`).

## Standard Orchestration Flow

1. **`pm`** defines the next small slice in `PLAN.md`: one prefix (`feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`) and a Definition of Done.
2. **`architect`** updates the design spec or drafts a `Proposed` ADR when structure or contracts change (escalate ADRs to the human before coding).
3. **`qa`** confirms the safety net: a failing regression test for `fix:`, coverage for `refactor:`, specs/tests for `feat:`.
4. **`dev`** implements strictly within scope (`<= 300 LOC` target), updates usage docs (`docs/usage.md`, `docs/rules.md`), and returns raw command outputs.
5. **`reviewer`** re-runs checks independently: `APPROVE` → advance via `pm`; `REJECT` → return findings; `ESCALATE` → log options in `PLAN.md` and wait.
6. **`scribe`** (`/session-log`) distills raw hook logs into `docs/sessions/` and refreshes `LATEST.md`.

## Non-Negotiable Guardrails

- **Docker-Only Execution**: Every dependency, format, lint, type, test, build, script and server command runs through `bash .agent/run.sh` (`.claude/rules/01-project-execution.md` maps template commands such as `pytest`/`mypy`/`ruff` onto the runner). If Docker fails, report it; never fall back to the host.
- **Evidence First**: Definition of Done means pasting `git diff --stat` and `bash .agent/run.sh bash .agent/check.sh` output. Distinguish sandbox-caused failures from regressions with a baseline run (see `KNOWN_ISSUES.md`).
- **One Change Type Per Slice**: Never mix `refactor:` with `feat:`/`fix:`.
- **Preserve Hard Assertions**: Keep real TCP reset (`ECONNRESET`, errno 104) and backend-call assertions; never weaken, skip or delete tests to get green.
- **Record Legacy Bugs, Do Not Fix Silently**: Log them in `KNOWN_ISSUES.md` and schedule a `fix:` slice.
- **UI Security**: The UI has no login. Keep it and the proxy ports on loopback, preserve loopback-only host port publishing in `.agent/run.sh`, and keep the UI's Host/Origin guard (`LOCAL_HOSTS` plus `--allow-host`). Changes here require `ESCALATE`.
- **Secrets Blind Execution**: Never read/grep/cat `.env` or dump env vars. Discover names via `.env.example`; run secret-using host tools only via `.claude/tools/run_with_env.py` (policy: `.claude/secrets-policy.json`).
- **Session Continuity**: Raw lifecycle events auto-log to `docs/sessions/raw/` (gitignored). Run `/session-log` at slice completion, before `/compact`, and at end of day.

## Branch Workflow

- Others push to `claude/devtest-v2-impl` too. Fetch the remote head before building on it, push fast-forward only, and push only when the human asks.
- Apply an external patch in a separate worktree with `git am`, which keeps its author, then review and test it there.
- Docs-only commits still run the Node UI tests (`node --test tests/js/*.test.mjs`); anything touching `src/` runs the full check.

## Cloud Sandbox Notes (not part of the repository)

- The Docker daemon may not be running and does not survive container restarts. Start it with `(setsid nohup dockerd > <scratch>/dockerd.log 2>&1 &)`.
- Behind the sandbox's TLS proxy, the runner image must trust `/root/.ccr/ca-bundle.crt`. Build a local `python:3.12-bookworm` on top of the upstream image that adds the CA and sets `SSL_CERT_FILE`, `PIP_CERT` and uv's system-certificate option. Never commit it.
- The secret-guard hook rejects Bash commands whose text contains certificate-file names. Search for those with the Grep tool instead.
- For browser checks:
  - Run `bash .agent/run.sh --publish uv run devtest ui --data <throwaway dir> --host 0.0.0.0 --listen-host 0.0.0.0` and drive it with the preinstalled Playwright from the scratchpad.
  - Stop only the container you started, and delete the throwaway data.

## Available Slash Skills

- `/slice-workflow <goal>` — Full multi-agent orchestration loop.
- `/session-log [note]` — `scribe` records the session log & handoff.
- `/adr <slug>` — `architect` drafts a `Proposed` ADR.
- `/domain-modeling <scope> [step]` — `architect` DDD modeling (fitness gate, glossary, context map, distillation, tactical design).
- `/state-machine-audit <path>` — `architect` finds implicit state machines & partial-failure transitions (useful for `engine.py`, `addon.py`, `procman.py`).
- `/test-case-design <code-path> [all|ut|it]` — Code-driven Unit (单体) & Integration (连接) test specs + pytest suites.

Not ported from the template (bot-refactoring and Jira/Confluence specific): `bot-refactor-*`, `test-data-prep`, `docs/inventory.md`, `docs/test-data/`, CI workflows. Re-syncing with the template's `install_template.py --update` would overwrite the adapted agents, rules, hooks and settings; diff and merge by hand instead (`.claude/.template-meta.json` records the source commit).
