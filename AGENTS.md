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

Use Python 3.12, four-space indentation, type annotations, and Ruff's 100-character line limit. Use `snake_case` for modules/functions and `PascalCase` for classes. Keep the engine synchronous on the mitmproxy event loop; network awaits happen after a decision. UI pages are plain JavaScript with no build step. No page has subtitles, step bars or description paragraphs (spec §8, decision 14), but every input, select and toggle has a short label with units; use only the words in the spec's §8.1 glossary, and keep YAML key names, snippet paths and internal state words (`repeat_last`, `timeout`) to the YAML view, raw logs and CLI commands. The Chinese text passed to `t()` is the message key: add its Japanese and English to `ui/static/messages.js` (Japanese is the default language). Do not assume the UI's port (`--port`) or the client's OS; build UI addresses from `location.origin`.

## Behavior Worth Knowing

- Request phase (spec §3.3): every matching enabled rule counts, and the first terminal action (`respond`, `redirect`, `timeout`, `disconnect`) wins. `passthrough` is not terminal: once a rule's sequence passes requests through, a later matching rule still answers.
- Each request log entry names in `rule` the rule whose terminal action won (else the first triggered rule), puts that terminal action first in `actions`, and lists in `shadowed` the rules whose terminal action lost.
- The request page's scene sentence rewrites only a rule that `sceneOf` (`ui/static/lib.js`) reads back in full; a rule refined on the rules page is never overwritten. A new scene rule goes first in its list.
- A request log line is written when its request ends, or when its client leaves during an injected wait (`client_left`); readers order entries by `ts`, never by position. A response that no rule can change is streamed (`responseheaders` in `addon.py`), so a new response-changing action must count in `Mod.changes_response`.
- A retry round starts at the `at` that the control socket's `POST /reset` returns (`{removed, at}`): the proxy's clock in the request log's `ts` format, not the browser's. Retesting resets every scope of the scene's rule.
- The built-in demo is the `devtest-demo` proxy in front of the UI's own `/demo/orders`; it is accepted over either loopback family (`127.0.0.1` or `[::1]`) on the UI's port.

## Testing Guidelines

Use pytest and pytest-asyncio (automatic asyncio mode). Name files `test_<area>.py` and functions `test_<behavior>`. Add regression tests for behavior changes. Preserve real TCP reset assertions (`ECONNRESET`, errno 104) and upstream-call checks. Coverage includes branches and subprocesses; no minimum percentage is enforced. Run the full check and the Node tests before submitting; `.github/workflows/ci.yml` runs both, and the image, on every push.

- For a `fix:`, show that the regression test fails without the fix (for example `git stash push -- src`, run it, `git stash pop`) and passes with it.
- The runner has no Node, so the Node-backed checks in `tests/test_v2_ui_static.py` are skipped there; `node --test tests/js/*.test.mjs` on the host is the UI's real test run.
- The UI tests run the pages on a stand-in DOM (`tests/js/fakedom.mjs`). An input's `value` keeps the type it was given, where a browser returns a string, so compare with `String(...)`. `location.origin` is `http://127.0.0.1:8123` on purpose, so an assumed port 8000 shows. Tests in one file share module state (the selected proxy in `localStorage`, in-memory rounds), so restore what a test changes in `finally`.
- A request's log line may not be written yet when its client has the response; poll `/api/requests` (or `wait_for_requests` in `test_v2_proxy.py`) rather than reading it right after a request.
- Some tests compare API or control-socket answers as whole dictionaries. When you add a field, update them to check it rather than loosening them.

## Commit & Pull Request Guidelines

Recent commits use concise `feat: ...` subjects; follow that style with an appropriate change-type prefix. PRs should explain behavior changes, link relevant issues, and report verification results. Update `docs/` when behavior changes.

## Security & Configuration

The UI has no login: keep it and the proxy ports bound to loopback, and preserve loopback-only host port publishing. Use only for development testing.
