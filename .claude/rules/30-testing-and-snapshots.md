---
paths:
  - "tests/**"
  - "docs/test-specs/**"
  - "docs/verification.md"
  - ".agent/**"
---

# Testing & Verification Rules

- **Real Behavior Over Mocks**: This is a network tool. Verify through real sockets, real `mitmdump` processes (`running()` and the `upstream` fixture in `tests/test_v2_proxy.py`; `tests/test_v2_ui.py` imports them) and real backends. Mock only at external boundaries, never internal helpers.
- **Preserve Hard Assertions**: Keep real TCP reset assertions (`ECONNRESET`, errno 104) and backend-call checks (`upstream.calls`). Never replace them with status-only or timing-only checks.
- **Never Weaken Assertions**: Never loosen, skip, xfail or delete a test just to make a change pass. Doing so requires `ESCALATE`.
- **Regression First for Fixes**: A `fix:` starts with a failing test; paste the red output, then the green output after the fix.
- **Mutation Self-Check for New Suites**: Temporarily break the behavior under test, confirm RED, revert to GREEN, paste both.
- **Naming**: Files `tests/test_<area>.py`, functions `test_<behavior>`; pytest-asyncio runs in automatic mode.
- **Coverage**: Branch and subprocess coverage are collected by `.agent/check.sh`; no minimum percentage is enforced, but new code paths need tests.
- **Environment-Dependent Failures**: Distinguish failures caused by the sandbox (no IPv6, port races, offline caches) from regressions: compare against a baseline run on the unchanged tree and record known ones in `KNOWN_ISSUES.md` instead of disabling tests.
- **Snapshots Are Law**: If snapshot files (`**/__snapshots__/**`) are ever introduced, never edit them by hand; updates need explicit human approval (`ALLOW_SNAPSHOT_UPDATE=1`).
- **UT vs IT Clarity**:
  - **Unit Tests (单体测试 / UT)**: Fast, deterministic, no sockets: config validation, plan compilation, engine decisions and sampling, journal semantics, guard helpers.
  - **Integration Tests (连接测试 / IT)**: Real listeners end to end: client → mitmdump with the devtest add-on → upstream, the UI API and CLI, SSE, resets and timeouts.
- **Traceability**: Record what each verification proves (and what it does not) in `docs/verification.md`.
