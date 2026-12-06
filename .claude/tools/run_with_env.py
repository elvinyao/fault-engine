#!/usr/bin/env python3
"""Credential Broker for Claude Code skills & tools (stdlib-only).

Allows skills and vetted tools to execute using credentials from `.env` WITHOUT ever exposing
secret values to the agent or LLM context:
  1. `--list-vars` prints ONLY variable names, group, description, and `[SET]`/`[UNSET]` status.
  2. `--group <name>` injects ONLY variables declared for that group (least privilege).
  3. Validates commands against `.claude/secrets-policy.json` (blocks `python -c`, `bash -c`,
     `env`, `printenv`, `echo`, etc., and optionally blocks running dirty/uncommitted scripts with secrets).
  4. Scrubs every loaded secret value (raw, URL-encoded, and Base64-encoded variants) plus regex
     secret patterns from child stdout & stderr before emitting output.

Examples:
  # Discover available env vars and whether they are configured (NEVER prints values):
  python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --list-vars

  # Run staging integration tests with Jira + Proxy env vars injected:
  python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --group jira --group proxy -- pytest -m live_integration

  # Run shadow diff with Mattermost notification token:
  python3 "$CLAUDE_PROJECT_DIR/.claude/tools/run_with_env.py" --group mattermost -- python3 tools/shadow_diff.py
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

HOOKS_DIR = Path(__file__).resolve().parent.parent / "hooks"
if HOOKS_DIR.is_dir():
    sys.path.insert(0, str(HOOKS_DIR))
    from common import (  # type: ignore  # noqa: E402
        get_project_root,
        load_secrets_policy,
        scrub_secrets,
    )
else:

    def get_project_root(payload: dict[str, Any] | None = None) -> Path:  # type: ignore
        return Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()

    def load_secrets_policy(payload: dict[str, Any] | None = None) -> dict[str, Any]:  # type: ignore
        p = get_project_root() / ".claude" / "secrets-policy.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    def scrub_secrets(text: str) -> str:  # type: ignore
        return text


def parse_dotenv(env_path: Path) -> dict[str, str]:
    """Parse a simple .env file (KEY=VALUE, optional quotes/export prefix) without executing shell."""
    parsed: dict[str, str] = {}
    if not env_path.is_file():
        return parsed
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


def is_value_set(val: str | None) -> bool:
    if val is None:
        return False
    cleaned = val.strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if lowered.startswith("replace-with-") or lowered in {"your_token", "changeme", "todo"}:
        return False
    return True


def list_vars(
    policy: dict[str, Any], dotenv_vals: dict[str, str], groups_filter: list[str] | None
) -> int:
    env_groups: dict[str, Any] = policy.get("env_groups", {})
    selected = groups_filter or list(env_groups.keys())

    print("Available Environment Variables (Names & Presence ONLY — Values Never Displayed):")
    for grp in selected:
        if grp not in env_groups:
            sys.stderr.write(
                f"WARNING: Unknown env group '{grp}'. Available: {', '.join(env_groups.keys())}\n"
            )
            continue
        cfg = env_groups[grp]
        print(f"\n[{grp}] {cfg.get('description', '')}")
        for item in cfg.get("vars", []):
            name = item["name"]
            val = dotenv_vals.get(name, os.environ.get(name))
            status = "SET" if is_value_set(val) else "UNSET"
            secret_tag = "secret" if item.get("secret", False) else "config"
            desc = item.get("description", "")
            print(f"  - {name:<28} [{status:<5}] ({secret_tag})  {desc}")
    return 0


def is_script_git_clean(project_root: Path, script_path: Path) -> bool:
    """Return True if script_path is tracked & unmodified in git (or inside .claude/tools/)."""
    try:
        rel = script_path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return False
    if rel.startswith(".claude/tools/"):
        return True
    if not (project_root / ".git").exists():
        # Non-git repo: cannot verify git cleanliness; allow only explicit trusted prefix
        return True
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--", rel],
        cwd=str(project_root),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode != 0:
        return False
    # Empty output means tracked and clean; also verify it is tracked
    if proc.stdout.strip():
        return False
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", rel],
        cwd=str(project_root),
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return tracked.returncode == 0


def validate_command(
    cmd: list[str],
    policy: dict[str, Any],
    project_root: Path,
    *,
    has_secrets: bool,
    allow_dirty: bool,
) -> tuple[bool, str]:
    if not cmd:
        return False, "No command provided after `--`."

    broker_cfg = policy.get("broker", {})
    allowed_execs = set(broker_cfg.get("allowed_executables", ["pytest", "python", "python3"]))
    blocked_flags = set(broker_cfg.get("blocked_inline_flags", ["-c", "-e", "--eval", "-m"]))
    allowed_modules = set(broker_cfg.get("allowed_python_modules", ["pytest", "unittest"]))
    trusted_prefixes = tuple(
        broker_cfg.get("trusted_script_prefixes", [".claude/tools/", "tools/", "bots/", "scripts/"])
    )

    exe_name = Path(cmd[0]).name
    if exe_name not in allowed_execs:
        return False, (
            f"Executable '{exe_name}' is not in broker.allowed_executables ({sorted(allowed_execs)}). "
            "Wrap external API actions inside an allowlisted script under `tools/` or `.claude/tools/`."
        )

    # Check python invocations carefully
    if exe_name in {"python", "python3"}:
        if len(cmd) < 2:
            return False, "Interactive Python shell is blocked by credential broker."
        arg1 = cmd[1]
        if arg1 == "-m":
            if len(cmd) < 3 or cmd[2] not in allowed_modules:
                return (
                    False,
                    f"Only allowlisted `-m` modules ({sorted(allowed_modules)}) may run under the credential broker.",
                )
            return True, ""
        if arg1 in blocked_flags or arg1.startswith("-c"):
            return (
                False,
                f"Inline execution flag '{arg1}' is blocked by credential broker to prevent secret exfiltration.",
            )

        # Verify target script resides in a trusted project directory
        script_path = (
            (project_root / arg1).resolve()
            if not Path(arg1).is_absolute()
            else Path(arg1).resolve()
        )
        try:
            rel = script_path.relative_to(project_root.resolve()).as_posix()
        except ValueError:
            return False, f"Script '{arg1}' must reside inside the project workspace."

        if not rel.startswith(trusted_prefixes):
            return False, (
                f"Script '{rel}' is outside broker.trusted_script_prefixes ({list(trusted_prefixes)}). "
                "Place secret-consuming scripts under an allowlisted directory."
            )

        if (
            has_secrets
            and broker_cfg.get("require_clean_script_for_secrets", True)
            and not allow_dirty
        ):
            if not is_script_git_clean(project_root, script_path):
                return False, (
                    f"Refused to inject secrets into uncommitted/modified script '{rel}'. "
                    "Have a human review & commit the script first, or re-run with `--allow-dirty` after explicit human approval."
                )

    return True, ""


def build_redaction_pairs(
    injected_secrets: dict[str, str], all_injected: dict[str, str]
) -> list[tuple[str, str]]:
    """Build concrete literal + encoded secret variants to redact from subprocess output."""
    pairs: list[tuple[str, str]] = []

    def add_variant(val: str, label: str) -> None:
        if len(val) >= 4:
            pairs.append((val, f"[REDACTED:{label}]"))

    for name, val in injected_secrets.items():
        if not val or len(val) < 4:
            continue
        add_variant(val, name)
        add_variant(quote(val, safe=""), name)
        add_variant(quote_plus(val), name)
        add_variant(base64.b64encode(val.encode("utf-8")).decode("ascii"), name)

        # If value is a URL with embedded credentials (e.g., HTTPS_PROXY=http://<user>:<pass>@proxy.example.invalid)
        m = re.match(r"^(https?://)([^:@/\s]+):([^@/\s]+)@(.+)$", val)
        if m:
            add_variant(m.group(3), f"{name}_PASS")
            add_variant(f"{m.group(2)}:{m.group(3)}", f"{name}_CRED")

    # Also redact HTTP Basic Auth base64("user:token") combinations for Jira/Confluence
    user_vars = [v for k, v in all_injected.items() if k.endswith("_EMAIL") or k.endswith("_USER")]
    for user in user_vars:
        for sec_name, sec_val in injected_secrets.items():
            if user and sec_val:
                combo = f"{user}:{sec_val}"
                add_variant(
                    base64.b64encode(combo.encode("utf-8")).decode("ascii"), f"BASIC_{sec_name}"
                )

    # Sort longest-first to avoid partial replacement artifacts
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return pairs


def redact_output(text: str, redaction_pairs: list[tuple[str, str]]) -> str:
    cleaned = text
    for needle, replacement in redaction_pairs:
        if needle in cleaned:
            cleaned = cleaned.replace(needle, replacement)
    return scrub_secrets(cleaned)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Execute vetted commands with .env secrets injected while keeping secret values hidden from agents."
    )
    parser.add_argument(
        "--list-vars",
        action="store_true",
        help="List available env variable names and [SET]/[UNSET] status (NEVER prints values).",
    )
    parser.add_argument(
        "--group",
        action="append",
        dest="groups",
        default=[],
        help="Env group to inject (repeatable, e.g. --group jira --group proxy).",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to .env file relative to project root (default from secrets-policy.json, usually .env).",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow running a modified/untracked script with secrets (use only after human review).",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to execute after `--` (e.g. `-- pytest -m live_integration`).",
    )
    args = parser.parse_args()

    project_root = get_project_root()
    policy = load_secrets_policy({"cwd": str(project_root)})
    broker_cfg = policy.get("broker", {})
    env_file_rel = args.env_file or broker_cfg.get("default_env_file", ".env")
    env_path = (
        (project_root / env_file_rel).resolve()
        if not Path(env_file_rel).is_absolute()
        else Path(env_file_rel).resolve()
    )
    dotenv_vals = parse_dotenv(env_path)

    if args.list_vars:
        return list_vars(policy, dotenv_vals, args.groups or None)

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    if not args.groups:
        sys.stderr.write(
            "ERROR: Specify at least one `--group <name>` (least privilege), or use `--list-vars` to inspect available groups.\n"
        )
        return 2

    env_groups = policy.get("env_groups", {})
    unknown = [g for g in args.groups if g not in env_groups]
    if unknown:
        sys.stderr.write(
            f"ERROR: Unknown env group(s): {unknown}. Available: {sorted(env_groups.keys())}\n"
        )
        return 2

    # Build least-privilege child environment: strip ALL known secret vars first, then inject ONLY requested groups
    all_secret_names = {
        v["name"]
        for cfg in env_groups.values()
        for v in cfg.get("vars", [])
        if v.get("secret", False)
    }
    child_env = {k: v for k, v in os.environ.items() if k not in all_secret_names}

    injected_secrets: dict[str, str] = {}
    all_injected: dict[str, str] = {}
    missing_required_hints: list[str] = []

    for grp in args.groups:
        for var_spec in env_groups[grp].get("vars", []):
            name = var_spec["name"]
            val = dotenv_vals.get(name, os.environ.get(name, ""))
            if is_value_set(val):
                child_env[name] = val
                all_injected[name] = val
                if var_spec.get("secret", False):
                    injected_secrets[name] = val
            else:
                missing_required_hints.append(name)

    ok, reason = validate_command(
        cmd,
        policy,
        project_root,
        has_secrets=bool(injected_secrets),
        allow_dirty=args.allow_dirty,
    )
    if not ok:
        sys.stderr.write(f"BROKER BLOCKED: {reason}\n")
        return 2

    redaction_pairs = build_redaction_pairs(injected_secrets, all_injected)

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(project_root),
            env=child_env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        sys.stderr.write(f"BROKER ERROR: failed to execute command: {exc}\n")
        return 127

    if proc.stdout:
        sys.stdout.write(redact_output(proc.stdout, redaction_pairs))
    if proc.stderr:
        sys.stderr.write(redact_output(proc.stderr, redaction_pairs))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
