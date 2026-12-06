#!/usr/bin/env python3
"""PreToolUse hook for Edit|Write|MultiEdit|NotebookEdit:
1. Blocks manual edits to snapshots, `.env` files, keys, and protected paths (while allowing `.env.example`).
2. Scans content being written for hardcoded tokens, private keys, proxy passwords, and custom forbidden patterns.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    emit_pretool_deny,
    extract_target_file_path,
    is_allowed_template_file,
    load_permissions_config,
    load_secrets_policy,
    match_any_glob,
    normalize_relative_path,
    read_hook_input,
    scan_text_for_secrets,
)


def extract_written_text(payload: dict) -> str:
    """Collect text chunks being written by Write, Edit, MultiEdit, or NotebookEdit."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ""
    chunks: list[str] = []
    for key in ("content", "new_string", "new_source"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            chunks.append(val)
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict) and isinstance(item.get("new_string"), str):
                chunks.append(item["new_string"])
    return "\n".join(chunks)


def main() -> None:
    payload = read_hook_input()
    file_path = extract_target_file_path(payload)
    if not file_path:
        return

    perms_cfg = load_permissions_config(payload)
    policy = load_secrets_policy(payload)
    protected = perms_cfg.get(
        "protected_paths",
        ["**/__snapshots__/**", ".env", ".env.*", "**/.env", "**/.env.*"],
    )

    rel_path, inside_workspace = normalize_relative_path(file_path, payload)
    target_for_match = rel_path if inside_workspace else Path(file_path).expanduser().as_posix()

    # 1. Path protection (allow .env.example / .env.template so teams can update variable contracts)
    if not is_allowed_template_file(target_for_match, policy):
        if "/__snapshots__/" in f"/{target_for_match.lstrip('/')}" or match_any_glob(
            target_for_match, protected
        ):
            if "__snapshots__" in target_for_match:
                emit_pretool_deny(
                    f"Blocked edit to snapshot file '{rel_path}'. "
                    "Snapshots are golden-master law and must NEVER be edited manually. "
                    "Escalate to a human; only after explicit approval run `ALLOW_SNAPSHOT_UPDATE=1 pytest --snapshot-update`."
                )
            emit_pretool_deny(
                f"Blocked edit to protected secret file '{rel_path}'. "
                "Do not edit `.env`, private keys, or credentials directly. Update `.env.example` for placeholder names instead."
            )

    # 2. Content secret-leak scan (skip policy definition file itself)
    if target_for_match != ".claude/secrets-policy.json":
        written_text = extract_written_text(payload)
        matched = scan_text_for_secrets(written_text, policy)
        if matched:
            emit_pretool_deny(
                f"Blocked write to '{rel_path}': potential secret detected ({', '.join(matched)}). "
                "Never hardcode tokens, private keys, or proxy passwords in code, tests, fixtures, or docs. "
                "Use environment variables loaded via `.claude/tools/run_with_env.py` and synthetic placeholders in fixtures."
            )


if __name__ == "__main__":
    main()
