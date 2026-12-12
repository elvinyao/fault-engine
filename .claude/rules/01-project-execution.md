# Project Execution Rules (mitmdump-devtest)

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
| UI page tests (Node, on the host; the runner has no Node) | `node --test tests/js/*.test.mjs` |
| run the UI | `bash .agent/run.sh --publish uv run devtest ui --data data --host 0.0.0.0 --listen-host 0.0.0.0` (host ports 8000 and 18000-18099, loopback only) |

The `post_edit_verify` hook is disabled in `.claude/agent-permissions.json` because it would run `ruff`/`pytest` on the host.

## Code Conventions
- Python 3.12, four-space indentation, type annotations, Ruff's 100-character line limit; `snake_case` modules/functions, `PascalCase` classes.
- Keep the engine synchronous on the mitmproxy event loop; execute network awaits only after a decision.
- The UI has no login: keep it and the proxy ports bound to loopback.
