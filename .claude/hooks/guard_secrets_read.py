#!/usr/bin/env python3
"""PreToolUse hook for Read|Grep|Glob: blocks direct agent access to .env and secret files.

Allows `.env.example` / `.env.template` so agents can learn variable names safely while never
seeing secret values. Guides blocked agents to `.claude/tools/run_with_env.py`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    emit_pretool_deny,
    is_allowed_template_file,
    load_secrets_policy,
    match_any_glob,
    normalize_relative_path,
    read_hook_input,
)

DEFAULT_BLOCKED = [
    ".env",
    ".env.*",
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/secrets/**",
    "**/*credentials*",
    "**/.netrc",
    "**/.aws/credentials",
]

SECRET_GLOB_HINT_RE = re.compile(
    r"(?:^|/)\.env(?:\.|$|\*)|\.pem\b|\.key\b|secrets/|credentials|\.netrc", re.IGNORECASE
)


def _check_path_candidate(
    raw_path: str, payload: dict, policy: dict, blocked: list[str], tool_name: str
) -> None:
    if not raw_path:
        return
    rel_path, inside_workspace = normalize_relative_path(raw_path, payload)
    target = rel_path if inside_workspace else Path(raw_path).expanduser().as_posix()

    if is_allowed_template_file(target, policy):
        return

    if match_any_glob(target, blocked):
        emit_pretool_deny(
            f"Blocked {tool_name} on secret file '{raw_path}'. "
            "Agents must NEVER read `.env` or credential files directly. "
            'Inspect `.env.example` for variable names, run `python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --list-vars` '
            "to check [SET]/[UNSET] status, and execute tools needing tokens via `run_with_env.py --group <group> -- <cmd>`."
        )


def main() -> None:
    payload = read_hook_input()
    tool_name = str(payload.get("tool_name", "Read"))
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return

    policy = load_secrets_policy(payload)
    blocked: list[str] = policy.get("blocked_read_paths", DEFAULT_BLOCKED)

    # 1. Check direct path fields (Read.file_path, Grep.path, Glob.path)
    for key in ("file_path", "path", "notebook_path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            _check_path_candidate(val.strip(), payload, policy, blocked, tool_name)

    # 2. For Grep/Glob: block globs/patterns explicitly targeting .env or secret files
    if tool_name in {"Grep", "Glob"}:
        for key in ("glob", "pattern"):
            val = tool_input.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            v = val.strip()
            if is_allowed_template_file(v, policy):
                continue
            if key == "glob" and SECRET_GLOB_HINT_RE.search(v):
                emit_pretool_deny(
                    f"Blocked {tool_name} targeting secret glob '{v}'. "
                    "Use `.env.example` or `run_with_env.py --list-vars` instead of searching secret files."
                )
            if tool_name == "Glob" and key == "pattern" and SECRET_GLOB_HINT_RE.search(v):
                emit_pretool_deny(f"Blocked Glob pattern '{v}' targeting secret files.")


if __name__ == "__main__":
    main()
