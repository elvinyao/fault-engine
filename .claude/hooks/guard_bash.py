#!/usr/bin/env python3
"""PreToolUse hook for Bash:
1. Blocks dangerous commands (`rm -rf /`, force push, hard reset, snapshot tampering).
2. Gates `--snapshot-update` behind `ALLOW_SNAPSHOT_UPDATE=1`.
3. Blocks secret exfiltration via shell (`env`, `printenv`, `cat .env`, `echo $JIRA_API_TOKEN`, inline `os.environ` dumps, `curl -v`).
4. Enforces strict read-only bash mode for `reviewer` and `scribe`.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import emit_pretool_deny, read_hook_input  # noqa: E402

DANGEROUS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)"),
        "Destructive `rm -rf /` is prohibited.",
    ),
    (
        re.compile(r"\bgit\s+push\s+(?:--force|-f)\b"),
        "Force-pushing is prohibited by repository policy.",
    ),
    (
        re.compile(r"\bgit\s+reset\s+--hard\b"),
        "`git reset --hard` is prohibited without manual execution by a human.",
    ),
    (
        re.compile(r">\s*[^\s]*__snapshots__"),
        "Direct shell redirection into `__snapshots__` is prohibited.",
    ),
    (
        re.compile(r"\b(?:rm|mv|cp|sed\s+-i|tee)\b[^\n]*__snapshots__"),
        "Modifying or deleting `__snapshots__` via shell is prohibited.",
    ),
]

SECRET_EXFIL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?:^|[;&|]\s*)(?:env|printenv)(?:\s|$|[;&|])"),
        "Dumping environment variables via `env` / `printenv` is blocked. Use `.claude/tools/run_with_env.py --list-vars` instead.",
    ),
    (
        re.compile(
            r"(?:^|[;&|]\s*)(?:export\s+-p|declare\s+-[a-zA-Z]*x|typeset\s+-[a-zA-Z]*x)(?:\s|$|[;&|])"
        ),
        "Listing exported environment variables is blocked to protect secrets.",
    ),
    (
        re.compile(r"(?:^|[;&|]\s*)set\s*(?:$|[;&|])"),
        "Dumping shell variables via bare `set` is blocked to protect secrets.",
    ),
    (
        re.compile(
            r"(?:^|[;&|]\s*)(?:cat|head|tail|less|more|bat|nl|od|xxd|hexdump|strings|grep|rg|awk|sed|cut|sort|base64|source|\.)\b[^\n]*(?:^|[\s/'\"])\.env(?:\.(?!example\b|template\b|sample\b)[A-Za-z0-9._-]+)?(?:$|[\s'\"&|;])"
        ),
        "Reading or sourcing `.env` in Bash is blocked. Inspect `.env.example` or execute tools via `.claude/tools/run_with_env.py --group <group> -- <cmd>`.",
    ),
    (
        re.compile(
            r"(?:^|[;&|]\s*)(?:cat|head|tail|less|more|grep|rg|awk|sed|base64)\b[^\n]*(?:\.pem\b|\.key\b|\.netrc\b|\.aws/credentials|id_rsa\b|id_ed25519\b)"
        ),
        "Reading private key or credential files via Bash is blocked.",
    ),
    (
        re.compile(
            r"\b(?:echo|printf)\b[^\n]*\$\{?[A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|WEBHOOK_URL|HTTPS_PROXY|HTTP_PROXY)\}?"
        ),
        "Printing secret environment variables in Bash is blocked.",
    ),
    (
        re.compile(r"\b(?:python|python3)\b[^\n]*-c\b[^\n]*(?:environ|getenv|\.env\b)"),
        "Inline Python inspection of environment variables or `.env` is blocked. Use `.claude/tools/run_with_env.py`.",
    ),
    (
        re.compile(r"\b(?:node|ruby|perl)\b[^\n]*-e\b[^\n]*(?:process\.env|ENV\b|\.env\b)"),
        "Inline script inspection of environment variables or `.env` is blocked.",
    ),
    (
        re.compile(
            r"\bcurl\b[^\n]*(?:--verbose|-v\b|--trace)[^\n]*(?:Authorization|Bearer|Basic|TOKEN|PROXY|\$)"
        ),
        "Verbose `curl` with auth/proxy tokens risks leaking credentials into stdout/stderr.",
    ),
]

READONLY_BLOCK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"(?:^|[;&|]\s*)(?:rm|mv|cp|mkdir|rmdir|touch|chmod|chown|truncate|tee)\b"),
        "File-mutating command is blocked in read-only mode.",
    ),
    (
        re.compile(r"(?:^|[^0-9])>{1,2}\s*(?!/dev/null\b)"),
        "Shell output redirection to files is blocked in read-only mode.",
    ),
    (re.compile(r"\bsed\s+-i\b"), "In-place `sed -i` editing is blocked in read-only mode."),
    (
        re.compile(
            r"\bgit\s+(?:add|commit|push|merge|rebase|checkout|switch|reset|revert|cherry-pick|stash\s+(?:drop|pop|apply)|clean)\b"
        ),
        "Mutating git operation is blocked in read-only mode.",
    ),
    (
        re.compile(
            r"\b(?:ruff\s+format|ruff\s+check\s+--fix|black\b(?!.*--check)|isort\b(?!.*--check))"
        ),
        "Auto-formatting / mutating linter flags are blocked in read-only mode.",
    ),
    (re.compile(r"--snapshot-update\b"), "`--snapshot-update` is blocked in read-only mode."),
]

READONLY_AGENTS = {"reviewer", "scribe"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Guard Bash tool calls.")
    parser.add_argument(
        "--readonly",
        action="store_true",
        help="Enforce strict read-only bash mode (for reviewer/scribe).",
    )
    args, _ = parser.parse_known_args()

    payload = read_hook_input()
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    command = str(tool_input.get("command", "")).strip()
    if not command:
        return

    # 1. Universal dangerous command checks
    for pattern, reason in DANGEROUS_PATTERNS:
        if pattern.search(command):
            emit_pretool_deny(f"Bash command blocked: {reason}")

    # 2. Secret exfiltration checks (always allow run_with_env.py --list-vars)
    if "run_with_env.py" not in command:
        for pattern, reason in SECRET_EXFIL_PATTERNS:
            if pattern.search(command):
                emit_pretool_deny(f"Secret guard blocked Bash command: {reason}")

    # 3. Gate --snapshot-update behind explicit human opt-in env var
    if re.search(r"--snapshot-update\b", command):
        has_inline_allow = bool(re.search(r"\bALLOW_SNAPSHOT_UPDATE=1\b", command))
        has_env_allow = os.environ.get("ALLOW_SNAPSHOT_UPDATE") == "1"
        if not (has_inline_allow or has_env_allow):
            emit_pretool_deny(
                "Blocked `--snapshot-update`: snapshots require explicit human approval. "
                "Stop, present the diff and justification to the human, and only after approval run with `ALLOW_SNAPSHOT_UPDATE=1`."
            )

    # 4. Read-only enforcement for reviewer / scribe (via CLI flag or stdin agent_type)
    raw_agent = str(payload.get("agent_type", "")).strip().split(":")[-1].lower()
    if args.readonly or raw_agent in READONLY_AGENTS:
        for pattern, reason in READONLY_BLOCK_PATTERNS:
            if pattern.search(command):
                emit_pretool_deny(
                    f"Read-only Bash guard ({raw_agent or 'readonly'}): {reason} "
                    "Use read-only inspection/verification commands only (e.g., git diff, pytest, mypy, ruff check, lint-imports)."
                )


if __name__ == "__main__":
    main()
