#!/usr/bin/env python3
"""PostToolUse hook: runs lightweight lint & characterization tests after source edits.

Designed to be scaffold-safe:
- Skips non-code files (docs, markdown, JSON configs, etc.).
- Skips characterization pytest gracefully until the test directory actually exists and has tests.
- Exits 2 with concise stderr feedback when lint or characterization tests fail.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    extract_target_file_path,
    get_active_workspace_root,
    load_permissions_config,
    normalize_relative_path,
    read_hook_input,
)


def has_test_files(test_dir: Path) -> bool:
    if not test_dir.is_dir():
        return False
    return any(test_dir.rglob("test_*.py")) or any(test_dir.rglob("*_test.py"))


def run_cmd(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode, output
    except subprocess.TimeoutExpired:
        return 124, f"Command timed out after {timeout}s: {' '.join(cmd)}"
    except OSError as exc:
        return 0, f"Skipped unavailable command {cmd[0]}: {exc}"


def main() -> None:
    payload = read_hook_input()
    file_path = extract_target_file_path(payload)
    if not file_path:
        return

    config = load_permissions_config(payload)
    verify_cfg = config.get("post_edit_verify", {})
    if not verify_cfg.get("enabled", True):
        return

    code_exts = tuple(verify_cfg.get("code_extensions", [".py"]))
    if not file_path.endswith(code_exts):
        return

    rel_path, inside_workspace = normalize_relative_path(file_path, payload)
    if not inside_workspace:
        return

    # Skip running characterization suite when editing Claude's own hook scripts
    if rel_path.startswith(".claude/"):
        return

    workspace = get_active_workspace_root(payload)
    timeout = int(verify_cfg.get("timeout_seconds", 45))
    failures: list[str] = []

    # 1. Fast ruff check on the edited Python file (if ruff is installed)
    if verify_cfg.get("run_ruff", True) and shutil.which("ruff"):
        target_abs = workspace / rel_path
        if target_abs.is_file():
            code, out = run_cmd(["ruff", "check", str(target_abs)], workspace, timeout=15)
            if code != 0:
                failures.append(f"[ruff check {rel_path}]\n{out[-1500:]}")

    # 2. Characterization safety-net tests (only when tests/characterization has test files)
    char_dir_rel = str(verify_cfg.get("characterization_test_dir", "tests/characterization"))
    char_dir = workspace / char_dir_rel
    if verify_cfg.get("run_characterization_tests", True) and has_test_files(char_dir):
        pytest_bin = shutil.which("pytest")
        cmd = (
            [pytest_bin, "-q", "-x", char_dir_rel]
            if pytest_bin
            else [sys.executable, "-m", "pytest", "-q", "-x", char_dir_rel]
        )
        code, out = run_cmd(cmd, workspace, timeout=timeout)
        if code != 0:
            failures.append(f"[pytest {char_dir_rel}]\n{out[-2000:]}")

    if failures:
        sys.stderr.write(
            "Post-edit verification failed — fix before continuing:\n\n"
            + "\n\n".join(failures)
            + "\n"
        )
        sys.exit(2)


if __name__ == "__main__":
    main()
