# Repository Guidelines

## Project Structure & Module Organization

mitmdump-devtest runs standard `mitmdump` with a fault-injection add-on, managed by a small web UI. The design is `docs/specs/2026-12-12-devtest-v2-design.md`.

- `src/devtest/`: rule model and loading (`model.py`, `loader.py`), compiled plans (`plan.py`), decisions (`engine.py`), request and response changes (`effects.py`), mitmproxy internals (`mitm_compat.py`), the add-on (`addon.py`), request log (`reqlog.py`), verify, the mitmdump command line (`launch.py`), process manager (`procman.py`), CLI, and `ui/` (aiohttp API and plain JavaScript pages in `ui/static/`).
- `src/devtest/presets/`: profile templates and built-in snippets. `src/devtest/v1/`: the v1 config reader, used only by `devtest migrate`.
- `addons/fault.py`: entry point for `mitmdump -s`; `devtest` must still be importable (e.g. under `uv run`).
- `tests/`: pytest tests (`test_v2_*.py`), v1 reader tests, and `tests/js/` Node tests for the UI pages.
- `docs/`: usage, rules, clients, development, specs and plans.
- `.agent/`: Docker runner and quality checks. `dist/` contains ignored build artifacts.

## Docker Execution Policy

Use the host only for read-only inspection and source editing through file-editing tools. Do not use host shell redirection for project work. Run every Python dependency, formatting, testing, build, script, and server command through `bash .agent/run.sh`; never invoke project tools or `docker run` directly on the host. The one exception is the UI's Node tests, because the runner image has no Node: `node --test tests/js/*.test.mjs`.

The runner uses `python:3.12-bookworm` and mounts the repository at `/workspace`. Put compound commands inside the container: `bash .agent/run.sh sh -lc 'command1 && command2'`. If Docker or the runner fails, report the failure; never fall back to host execution.

## Build, Test, and Development Commands

- `bash .agent/run.sh uv sync --locked`: install locked dependencies.
- `bash .agent/run.sh --publish uv run devtest ui --data data --host 0.0.0.0 --listen-host 0.0.0.0`: run the UI; host ports are 8000 and 18000-18099 on 127.0.0.1.
- `bash .agent/run.sh uv run pytest tests/test_v2_engine.py -q`: run focused tests.
- `bash .agent/run.sh uv run ruff format .`: format Python files.
- `bash .agent/run.sh bash .agent/check.sh`: verify lockfile, formatting, Ruff lint, ty types, pytest coverage, build, and the isolated wheel smoke test.
- `docker compose up --build`: build and run the product image.

## Coding Style & Naming Conventions

Use Python 3.12, four-space indentation, type annotations, and Ruff's 100-character line limit. Use `snake_case` for modules/functions and `PascalCase` for classes. Keep the engine synchronous on the mitmproxy event loop; network awaits happen after a decision. UI pages are plain JavaScript with no build step; avoid unnecessary secondary descriptions in the UI (spec §8 allows brief guidance only on the requests and proxies pages), but give every field a short Chinese label, and use only the words in the spec's §8.1 glossary (no YAML key names outside the YAML view).

## Testing Guidelines

Use pytest and pytest-asyncio (automatic asyncio mode). Name files `test_<area>.py` and functions `test_<behavior>`. Add regression tests for behavior changes. Preserve real TCP reset assertions (`ECONNRESET`, errno 104) and upstream-call checks. Coverage includes branches and subprocesses; no minimum percentage is enforced. Run the full check and the Node tests before submitting.

## Commit & Pull Request Guidelines

Recent commits use concise `feat: ...` subjects; follow that style with an appropriate change-type prefix. PRs should explain behavior changes, link relevant issues, and report verification results. Update `docs/` when behavior changes.

## Security & Configuration

The UI has no login: keep it and the proxy ports bound to loopback, and preserve loopback-only host port publishing. Use only for development testing.
