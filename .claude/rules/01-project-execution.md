# Project Execution Rules (Fault Engine)

`AGENTS.md` is the authoritative project guide; where any agent, skill or template text conflicts with it, `AGENTS.md` wins.

## Docker-Only Execution
- The host is for read-only inspection and source editing through file-editing tools. Do not use host shell redirection for project work.
- Run every dependency, format, lint, type, test, build, script and server command through `bash .agent/run.sh` (image `python:3.12-bookworm`, repository mounted at `/workspace`). Put compound commands inside the container: `bash .agent/run.sh sh -lc 'cmd1 && cmd2'`.
- If Docker or the runner fails, report the failure. Never fall back to host execution.
- The `.claude/hooks/*.py` guards are Claude Code harness infrastructure (stdlib-only `python3`), not project commands; they are the only Python that runs on the host.

## Evidence Command Mapping
Template text asks for `pytest`, `mypy`, `ruff`, `lint-imports` evidence. In this repository use:

| Template wording | Command to run and paste |
| --- | --- |
| install / sync | `bash .agent/run.sh uv sync --locked` |
| focused `pytest` | `bash .agent/run.sh uv run pytest tests/test_<area>.py -q` |
| `ruff format` | `bash .agent/run.sh uv run ruff format .` |
| `ruff check` | `bash .agent/run.sh uv run ruff check .` |
| `mypy` | `bash .agent/run.sh uv run ty check` (this project uses ty, not mypy) |
| `lint-imports` | N/A unless an `.importlinter` contract is added |
| full gate / Definition of Done | `bash .agent/run.sh bash .agent/check.sh` (lockfile, format, Ruff, ty, pytest with branch+subprocess coverage, build, isolated wheel smoke) |
| hook tests | `bash .agent/run.sh uv run pytest tests/hooks -q` |
| demo | `bash .agent/run.sh --publish uv run python examples/demo.py` (host ports 18080, 18081, admin 19090, loopback only) |

The `post_edit_verify` hook is disabled in `.claude/agent-permissions.json` because it would run `ruff`/`pytest` on the host.

## Code Conventions
- Python 3.12, four-space indentation, type annotations, Ruff's 100-character line limit; `snake_case` modules/functions, `PascalCase` classes.
- Keep `Engine.decide()` synchronous within one event loop; execute network awaits only after selecting a decision.
- Admin tokens come from `admin.token_env` (default `FAULT_ADMIN_TOKEN`); never commit real tokens. Demo/test tokens (`local-demo-token`, `test-token`) are fixtures, not secrets.
