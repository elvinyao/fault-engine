#!/usr/bin/env python3
"""SessionStart hook: injects rolling handoff context, env availability (names only!), and active escalations."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    get_project_root,
    load_secrets_policy,
    read_dotenv_presence,
    read_hook_input,
)


def find_unsummarized_raw_logs(sessions_dir: Path) -> list[str]:
    """Return raw JSONL filenames that do not yet appear in docs/sessions/INDEX.md."""
    raw_dir = sessions_dir / "raw"
    if not raw_dir.is_dir():
        return []

    index_file = sessions_dir / "INDEX.md"
    index_text = (
        index_file.read_text(encoding="utf-8", errors="ignore") if index_file.is_file() else ""
    )

    pending: list[str] = []
    for raw_file in sorted(raw_dir.glob("*.jsonl"), reverse=True):
        stem = raw_file.stem
        short_key = stem.split("_", 1)[1][:12] if "_" in stem else stem[:12]
        if raw_file.name not in index_text and short_key not in index_text:
            pending.append(raw_file.name)
    return pending[:5]


def extract_open_escalations(plan_path: Path) -> str:
    """Extract the Escalation Queue section from PLAN.md if present."""
    if not plan_path.is_file():
        return ""
    lines = plan_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    collecting = False
    collected: list[str] = []
    for line in lines:
        if line.startswith("## ") and ("升级清单" in line or "Escalation" in line):
            collecting = True
            collected.append(line)
            continue
        if collecting:
            if line.startswith("## "):
                break
            collected.append(line)
    return "\n".join(collected).strip()[:1200]


def build_env_inventory_summary(project_root: Path, payload: dict) -> str:
    """Summarize declared env groups with [SET]/[UNSET] presence ONLY (NEVER reads or prints values)."""
    policy = load_secrets_policy(payload)
    env_groups = policy.get("env_groups", {})
    if not env_groups:
        return ""

    default_env = policy.get("broker", {}).get("default_env_file", ".env")
    dotenv_keys = read_dotenv_presence(project_root / default_env)

    lines = [
        "--- Available Env Groups for Skills/Tools (Values Hidden — Use `.claude/tools/run_with_env.py`) ---",
        "NEVER read `.env` directly. Invoke commands needing tokens via:",
        '  `python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --group <group> -- <command>`',
    ]
    for group_name, cfg in env_groups.items():
        items: list[str] = []
        for var_spec in cfg.get("vars", []):
            vname = var_spec["name"]
            in_env = bool(os.environ.get(vname, "").strip())
            status = "SET" if (vname in dotenv_keys or in_env) else "UNSET"
            items.append(f"{vname}[{status}]")
        lines.append(f"- group `{group_name}`: {', '.join(items)}")
    return "\n".join(lines)


def main() -> None:
    payload = read_hook_input()
    project_root = get_project_root(payload)
    sessions_dir = project_root / "docs" / "sessions"
    latest_path = sessions_dir / "LATEST.md"
    plan_path = project_root / "PLAN.md"

    chunks: list[str] = []

    source = payload.get("source") or payload.get("trigger") or "startup"
    chunks.append(
        f"[SessionStart:{source}] Multi-agent workspace loaded. Follow CLAUDE.md orchestration & guardrails."
    )

    env_summary = build_env_inventory_summary(project_root, payload)
    if env_summary:
        chunks.append(env_summary)

    if latest_path.is_file():
        latest_text = latest_path.read_text(encoding="utf-8", errors="ignore").strip()
        if latest_text:
            chunks.append(
                "--- Latest Session Handoff (docs/sessions/LATEST.md) ---\n" + latest_text[:2500]
            )

    pending_raw = find_unsummarized_raw_logs(sessions_dir)
    if pending_raw:
        chunks.append(
            "--- Unsummarized Raw Session Logs ---\n"
            "The following raw hook logs in `docs/sessions/raw/` have not yet been summarized by `scribe`:\n"
            + "\n".join(f"- {name}" for name in pending_raw)
            + "\nRun `/session-log` (or delegate to `scribe`) to archive them into `docs/sessions/`."
        )

    escalations = extract_open_escalations(plan_path)
    if escalations:
        chunks.append("--- Active Escalations (from PLAN.md) ---\n" + escalations)

    output = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "\n\n".join(chunks),
        }
    }
    sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
