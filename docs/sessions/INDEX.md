# Session Logs Index (`docs/sessions/`)

> Maintained exclusively by the `scribe` agent via `/session-log`.
> Lifecycle hooks automatically write raw JSONL event trails to `docs/sessions/raw/` (gitignored). Once `scribe` summarizes a raw log and records its filename below, `session_context_loader.py` clears the pending alert.

| Date (UTC) | Session ID | Raw Log File | Scenario / Slice | Outcome | Log Link |
| --- | --- | --- | --- | --- | --- |
| 2026-12-06 | `init` | *(none; template port)* | Console P0 + claude-template port | Shipped on branch | [LATEST.md](LATEST.md) |
