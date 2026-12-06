"""Shared utilities for Claude Code hook scripts (stdlib-only)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer|basic|token)\s+[A-Za-z0-9._\-+/=]+"),
        r"\1\2 [REDACTED]",
    ),
    (
        re.compile(r"(?i)(proxy-authorization\s*[:=]\s*)(basic|bearer)\s+[A-Za-z0-9._\-+/=]+"),
        r"\1\2 [REDACTED]",
    ),
    (re.compile(r"(?i)(cookie\s*[:=]\s*)[^\r\n;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(https?://)([^:/@\s'\"]{2,}):([^/@\s'\"]{4,})@"), r"\1\2:[REDACTED]@"),
    (re.compile(r"\bATATT[A-Za-z0-9_\-=]{20,}\b"), "[REDACTED_ATLASSIAN_TOKEN]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|access[_-]?token|bot[_-]?token|secret|password|passwd|token)\s*[:=]\s*['\"]?)([^\s'\",;}{]{8,})"
        ),
        r"\1[REDACTED]",
    ),
]

DEFAULT_ALLOWED_TEMPLATE_FILES = [
    ".env.example",
    ".env.template",
    ".env.sample",
    "**/.env.example",
    "**/.env.template",
    "**/.env.sample",
]


def read_hook_input() -> dict[str, Any]:
    """Read and parse JSON payload from stdin. Returns empty dict on empty/invalid input."""
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def get_project_root(payload: dict[str, Any] | None = None) -> Path:
    """Resolve the primary project root directory."""
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_dir:
        return Path(env_dir).resolve()
    if payload and payload.get("cwd"):
        return Path(str(payload["cwd"])).resolve()
    return Path.cwd().resolve()


def get_active_workspace_root(payload: dict[str, Any] | None = None) -> Path:
    """Resolve the active workspace root (may be a git worktree when subagent uses isolation: worktree)."""
    if payload and payload.get("cwd"):
        return Path(str(payload["cwd"])).resolve()
    return get_project_root(payload)


def _load_claude_json(filename: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    candidates = [
        get_active_workspace_root(payload) / ".claude" / filename,
        get_project_root(payload) / ".claude" / filename,
        Path(__file__).resolve().parent.parent / filename,
    ]
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                return {}
    return {}


def load_permissions_config(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load .claude/agent-permissions.json from active workspace or project root."""
    return _load_claude_json("agent-permissions.json", payload)


def load_secrets_policy(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load .claude/secrets-policy.json from active workspace or project root."""
    return _load_claude_json("secrets-policy.json", payload)


def extract_target_file_path(payload: dict[str, Any]) -> str:
    """Extract target file path from PreToolUse/PostToolUse tool_input."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ""
    for key in ("file_path", "notebook_path", "path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def normalize_relative_path(
    file_path: str, payload: dict[str, Any] | None = None
) -> tuple[str, bool]:
    """Convert an absolute or relative path into a POSIX project-relative path.

    Returns (normalized_path, inside_workspace).
    """
    if not file_path:
        return "", False

    raw_path = Path(file_path).expanduser()
    workspace_root = get_active_workspace_root(payload)
    project_root = get_project_root(payload)

    if not raw_path.is_absolute():
        resolved = (workspace_root / raw_path).resolve()
    else:
        resolved = raw_path.resolve()

    for base in (workspace_root, project_root):
        try:
            rel = resolved.relative_to(base)
            return rel.as_posix(), True
        except ValueError:
            continue

    return resolved.as_posix(), False


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a POSIX glob pattern with ** support into a compiled regex."""
    pattern = pattern.strip().lstrip("./")
    i = 0
    n = len(pattern)
    out = ["^"]
    while i < n:
        if pattern[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def match_any_glob(rel_path: str, patterns: list[str]) -> bool:
    """Return True if rel_path matches any glob pattern."""
    clean = rel_path.lstrip("./")
    for pat in patterns:
        if not pat:
            continue
        if glob_to_regex(pat).match(clean):
            return True
    return False


def is_allowed_template_file(rel_or_abs_path: str, policy: dict[str, Any]) -> bool:
    """Return True if path is an explicitly allowed non-secret env template (e.g. .env.example)."""
    allowed = policy.get("allowed_template_files", DEFAULT_ALLOWED_TEMPLATE_FILES)
    return match_any_glob(rel_or_abs_path, allowed)


def scan_text_for_secrets(text: str, policy: dict[str, Any]) -> list[str]:
    """Return list of rule names matched in text (respecting safe_placeholder_markers per line)."""
    if not text:
        return []
    safe_markers: list[str] = policy.get("safe_placeholder_markers", [])
    rule_defs = list(policy.get("secret_content_patterns", [])) + list(
        policy.get("custom_forbidden_patterns", [])
    )
    matched_rules: list[str] = []

    for rule in rule_defs:
        name = str(rule.get("name", "unnamed_secret_rule"))
        regex = rule.get("regex", "")
        if not regex:
            continue
        try:
            compiled = re.compile(regex)
        except re.error:
            continue
        for line in text.splitlines():
            if any(marker in line for marker in safe_markers):
                continue
            if compiled.search(line):
                matched_rules.append(name)
                break
    return matched_rules


def read_dotenv_presence(env_path: Path) -> set[str]:
    """Return ONLY the set of non-placeholder variable NAMES defined in a .env file (never returns values)."""
    present: set[str] = set()
    if not env_path.is_file():
        return present
    try:
        lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return present
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        lowered = val.lower()
        if (
            key
            and val
            and not lowered.startswith("replace-with-")
            and lowered not in {"your_token", "changeme", "todo"}
        ):
            present.add(key)
    return present


def emit_pretool_deny(reason: str) -> None:
    """Output official Claude Code PreToolUse structured deny JSON and exit 0."""
    response = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
    sys.exit(0)


def scrub_secrets(text: str) -> str:
    """Redact common tokens, Authorization headers, proxy credentials, and API keys from text."""
    result = text
    for pattern, replacement in SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result
