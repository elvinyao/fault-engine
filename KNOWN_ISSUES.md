# Known Issues (`KNOWN_ISSUES.md`)

> **Rule**: Never silently fix discovered bugs inside an unrelated slice. Record them here with exact evidence so `pm` can schedule a dedicated `fix:` / `test:` slice. Environment-specific failures are recorded too, so they are not mistaken for regressions.

KI-001 and KI-002 were v1 tests that no longer exist.

| Issue ID | Discovered | By | Module / File | Observed Behavior | Expected Behavior | Impact / Severity | Scheduled Slice |
| --- | --- | --- | --- | --- | --- | --- | --- |
| KI-003 | 2026-12-06 | main session | `.agent/check-wheel.sh` | The isolated wheel install uses `uv pip install --offline`. In a fresh uv cache populated only by `uv sync --locked`, resolution can fail because sync does not store index metadata. Warming the cache with one online `uv pip compile` of the exported requirements fixes it. | Check works from a fresh cache, or documents the warm-up step. | Low (fresh environments only) | Unscheduled |
| KI-004 | 2026-12-12 | main session | `tests/test_v2_engine.py::test_explain_large_ordinal_is_fast_or_refused` | Failed once with its 2 s limit under full-suite load; passes alone. | Timing check that tolerates a loaded machine. | Low (flaky test) | SLICE-001 |
| KI-005 | 2026-12-12 | main session | `src/devtest/cli.py` (`ui --run-dir`) | The default run dir is a new temp dir per launch, so orphan cleanup never finds proxies left by a crashed UI outside Docker; the next start reports the port as in use. | Stable default run dir. | Low (documented in `docs/usage.md`) | SLICE-002 |
