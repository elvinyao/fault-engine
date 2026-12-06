#!/usr/bin/env python3
"""Lifecycle hook: deterministically captures session & subagent events to docs/sessions/raw/*.jsonl.

Wired to: SubagentStart, SubagentStop, Stop, PreCompact, SessionEnd.
Never blocks execution; always redacts secrets before writing.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    get_active_workspace_root,
    get_project_root,
    read_hook_input,
    scrub_secrets,
)


def get_git_brief(cwd: Path) -> dict[str, object]:
    """Collect lightweight git branch and modified file count without failing outside git repos."""
    info: dict[str, object] = {}
    try:
        branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if branch.returncode == 0:
            info["branch"] = branch.stdout.strip()

        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if status.returncode == 0:
            lines = [line for line in status.stdout.splitlines() if line.strip()]
            info["dirty_files_count"] = len(lines)
            info["dirty_files_sample"] = lines[:15]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return info


def main() -> None:
    payload = read_hook_input()
    if not payload:
        return

    # Guard against recursive stop-hook invocations
    if payload.get("stop_hook_active") is True:
        return

    project_root = get_project_root(payload)
    workspace_root = get_active_workspace_root(payload)

    raw_dir = project_root / "docs" / "sessions" / "raw"
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return

    now = datetime.now(UTC)
    date_str = now.strftime("%Y-%m-%d")
    session_id = str(payload.get("session_id") or "unknown").strip()
    safe_session_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:48]
    event_name = str(payload.get("hook_event_name") or "UnknownEvent")

    last_msg = payload.get("last_assistant_message")
    excerpt = ""
    if isinstance(last_msg, str) and last_msg.strip():
        excerpt = scrub_secrets(last_msg.strip()[:1200])

    record: dict[str, object] = {
        "timestamp_utc": now.isoformat(),
        "event": event_name,
        "session_id": session_id,
        "cwd": str(workspace_root),
        "transcript_path": payload.get("transcript_path", ""),
    }

    for optional_key in ("agent_id", "agent_type", "agent_transcript_path", "trigger", "reason"):
        val = payload.get(optional_key)
        if val:
            record[optional_key] = val

    if excerpt:
        record["last_assistant_message_excerpt"] = excerpt

    if event_name in {"SubagentStop", "PreCompact", "SessionEnd"}:
        git_brief = get_git_brief(workspace_root)
        if git_brief:
            record["git"] = git_brief

    log_file = raw_dir / f"{date_str}_{safe_session_id}.jsonl"
    try:
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        return

    # On PreCompact, advise Claude to keep handoff state tidy (non-blocking)
    if event_name == "PreCompact":
        sys.stderr.write(
            f"[session-logger] Saved PreCompact checkpoint to {log_file.relative_to(project_root)}. "
            "After compaction, invoke `scribe` (or `/session-log`) if significant decisions were made.\n"
        )


if __name__ == "__main__":
    main()
