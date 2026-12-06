#!/usr/bin/env python3
"""PreToolUse hook: enforces per-agent writable path boundaries from .claude/agent-permissions.json.

Works both as:
1. A global PreToolUse hook (reads `agent_type` from Claude Code stdin JSON), AND
2. An agent-scoped frontmatter PreToolUse hook (`--agent <name>`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    emit_pretool_deny,
    extract_target_file_path,
    load_permissions_config,
    match_any_glob,
    normalize_relative_path,
    read_hook_input,
)


def resolve_agent_name(cli_agent: str | None, payload: dict) -> str:
    """Resolve normalized agent name from --agent flag or stdin payload's agent_type."""
    if cli_agent:
        return cli_agent.strip().lower()
    raw_type = payload.get("agent_type")
    if isinstance(raw_type, str) and raw_type.strip():
        # Strip optional namespace prefix (e.g., "plugin:dev" -> "dev")
        return raw_type.strip().split(":")[-1].lower()
    return ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Guard agent writable file paths.")
    parser.add_argument(
        "--agent", default=None, help="Explicit subagent name (from agent frontmatter hook)."
    )
    args, _ = parser.parse_known_args()

    payload = read_hook_input()
    file_path = extract_target_file_path(payload)
    if not file_path:
        return

    agent_name = resolve_agent_name(args.agent, payload)
    if not agent_name:
        # Main session orchestrator: universal guard_protected_files.py still applies.
        return

    config = load_permissions_config(payload)
    agents_cfg = config.get("agents", {})
    if agent_name not in agents_cfg:
        # Built-in agents (Explore, Plan, general-purpose) or unregistered agents: do not block unexpectedly.
        return

    rules = agents_cfg[agent_name]
    writable: list[str] = rules.get("writable", [])
    denied: list[str] = rules.get("denied", [])

    rel_path, inside_workspace = normalize_relative_path(file_path, payload)
    if not inside_workspace:
        emit_pretool_deny(
            f"Agent '{agent_name}' cannot write outside the project workspace: '{file_path}'."
        )

    if denied and match_any_glob(rel_path, denied):
        emit_pretool_deny(
            f"Agent '{agent_name}' is explicitly denied from modifying '{rel_path}'. "
            f"Allowed writable paths for '{agent_name}': {writable or ['(read-only)']}."
        )

    if not writable or not match_any_glob(rel_path, writable):
        allowed_desc = ", ".join(writable) if writable else "(none — read-only agent)"
        emit_pretool_deny(
            f"Agent '{agent_name}' does not have write permission for '{rel_path}'. "
            f"Allowed writable paths: {allowed_desc}. "
            "Hand this change off to the owning agent instead."
        )


if __name__ == "__main__":
    main()
