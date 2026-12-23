# Known Issues (`KNOWN_ISSUES.md`)

> **Rule**: Never silently fix discovered bugs inside an unrelated slice. Record them here with exact evidence so `pm` can schedule a dedicated `fix:` / `test:` slice. Environment-specific failures are recorded too, so they are not mistaken for regressions.

KI-001 and KI-002 were v1 tests that no longer exist. KI-003 (the wheel check failed with a fresh uv cache) is fixed: the install may use the index, with every version pinned by `uv.lock`.

| Issue ID | Discovered | By | Module / File | Observed Behavior | Expected Behavior | Impact / Severity | Scheduled Slice |
| --- | --- | --- | --- | --- | --- | --- | --- |
| KI-004 | 2026-12-12 | main session | `tests/test_v2_engine.py::test_explain_large_ordinal_is_fast_or_refused` | Failed once with its 2 s limit under full-suite load; passes alone. | Timing check that tolerates a loaded machine. | Low (flaky test) | SLICE-001 |
| KI-005 | 2026-12-12 | main session | `src/devtest/cli.py` (`ui --run-dir`) | The default run dir is a new temp dir per launch, so orphan cleanup never finds proxies left by a crashed UI outside Docker; the next start reports the port as in use. | Stable default run dir. | Low (documented in `docs/usage.md`) | SLICE-002 |
