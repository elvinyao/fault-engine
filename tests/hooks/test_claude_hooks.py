"""Automated verification tests for Claude Code hooks and template integrity (stdlib-only)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOKS_DIR = REPO_ROOT / ".claude" / "hooks"


def run_hook(
    script_name: str,
    payload: dict,
    *,
    cli_args: list[str] | None = None,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(HOOKS_DIR / script_name), *(cli_args or [])]
    env = os.environ.copy()
    env["CLAUDE_PROJECT_DIR"] = str(REPO_ROOT)
    env.pop("ALLOW_SNAPSHOT_UPDATE", None)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        cmd,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )


def parse_permission_decision(stdout: str) -> tuple[str | None, str]:
    if not stdout.strip():
        return None, ""
    data = json.loads(stdout)
    hso = data.get("hookSpecificOutput", {})
    return hso.get("permissionDecision"), hso.get("permissionDecisionReason", "")


class TestProtectedFilesGuard(unittest.TestCase):
    def test_blocks_snapshot_edit(self) -> None:
        proc = run_hook(
            "guard_protected_files.py",
            {
                "cwd": str(REPO_ROOT),
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": str(
                        REPO_ROOT / "tests/characterization/__snapshots__/test_bot.ambr"
                    )
                },
            },
        )
        self.assertEqual(proc.returncode, 0)
        decision, reason = parse_permission_decision(proc.stdout)
        self.assertEqual(decision, "deny")
        self.assertIn("snapshot", reason.lower())

    def test_blocks_env_file_edit(self) -> None:
        for env_file in (".env", ".env.production", "sub/.env.local"):
            proc = run_hook(
                "guard_protected_files.py",
                {
                    "cwd": str(REPO_ROOT),
                    "tool_name": "Write",
                    "tool_input": {"file_path": str(REPO_ROOT / env_file)},
                },
            )
            decision, _ = parse_permission_decision(proc.stdout)
            self.assertEqual(decision, "deny", f"Expected deny for {env_file}")

    def test_allows_regular_source_file(self) -> None:
        proc = run_hook(
            "guard_protected_files.py",
            {
                "cwd": str(REPO_ROOT),
                "tool_name": "Edit",
                "tool_input": {"file_path": str(REPO_ROOT / "bots_core/clients/jira.py")},
            },
        )
        self.assertEqual(proc.returncode, 0)
        decision, _ = parse_permission_decision(proc.stdout)
        self.assertIsNone(decision)


class TestAgentPathGuard(unittest.TestCase):
    def test_dev_allowed_and_denied_paths(self) -> None:
        allowed = run_hook(
            "guard_agent_paths.py",
            {
                "cwd": str(REPO_ROOT),
                "tool_input": {"file_path": str(REPO_ROOT / "src/fault_engine/engine.py")},
            },
            cli_args=["--agent", "dev"],
        )
        self.assertIsNone(parse_permission_decision(allowed.stdout)[0])

        # dev also owns examples and the user-facing usage docs that must follow behavior changes.
        for path in ("examples/scenarios.yaml", "docs/usage.md", "pyproject.toml"):
            proc = run_hook(
                "guard_agent_paths.py",
                {"cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / path)}},
                cli_args=["--agent", "dev"],
            )
            self.assertIsNone(
                parse_permission_decision(proc.stdout)[0], f"Expected allow for dev on {path}"
            )

        denied_tests = run_hook(
            "guard_agent_paths.py",
            {
                "cwd": str(REPO_ROOT),
                "tool_input": {"file_path": str(REPO_ROOT / "tests/test_engine.py")},
            },
            cli_args=["--agent", "dev"],
        )
        self.assertEqual(parse_permission_decision(denied_tests.stdout)[0], "deny")

        denied_adr = run_hook(
            "guard_agent_paths.py",
            {
                "cwd": str(REPO_ROOT),
                "agent_type": "dev",
                "tool_input": {"file_path": str(REPO_ROOT / "docs/adr/0001-x.md")},
            },
        )
        self.assertEqual(parse_permission_decision(denied_adr.stdout)[0], "deny")

    def test_qa_allowed_test_specs_and_data_but_denied_src_and_snapshots(self) -> None:
        for path in (
            "tests/test_a.py",
            "docs/test-specs/mod-ut-spec.md",
            "docs/verification.md",
            ".agent/wheel_smoke.py",
        ):
            proc = run_hook(
                "guard_agent_paths.py",
                {"cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / path)}},
                cli_args=["--agent", "qa"],
            )
            self.assertIsNone(
                parse_permission_decision(proc.stdout)[0], f"Expected allow for qa on {path}"
            )

        for path in (
            "src/fault_engine/engine.py",
            "tests/__snapshots__/snap.ambr",
            "PLAN.md",
            ".agent/run.sh",
        ):
            proc = run_hook(
                "guard_agent_paths.py",
                {"cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / path)}},
                cli_args=["--agent", "qa"],
            )
            self.assertEqual(
                parse_permission_decision(proc.stdout)[0], "deny", f"Expected deny for qa on {path}"
            )

    def test_pm_architect_reviewer_scribe_boundaries(self) -> None:
        cases = [
            ("pm", "PLAN.md", None),
            ("pm", "src/fault_engine/cli.py", "deny"),
            ("architect", "docs/adr/0001-acl.md", None),
            ("architect", ".importlinter", None),
            ("architect", "docs/superpowers/specs/2026-12-06-console-p1-design.md", None),
            ("architect", "src/fault_engine/engine.py", "deny"),
            ("reviewer", "PLAN.md", "deny"),
            ("reviewer", "src/fault_engine/engine.py", "deny"),
            ("scribe", "docs/sessions/2026-11-26-abc123.md", None),
            ("scribe", "docs/sessions/LATEST.md", None),
            ("scribe", "docs/sessions/raw/2026-11-26_abc123.jsonl", "deny"),
            ("scribe", "PLAN.md", "deny"),
        ]
        for agent, rel_path, expected in cases:
            proc = run_hook(
                "guard_agent_paths.py",
                {"cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / rel_path)}},
                cli_args=["--agent", agent],
            )
            actual, _ = parse_permission_decision(proc.stdout)
            self.assertEqual(
                actual, expected, f"Agent {agent} on {rel_path}: expected {expected}, got {actual}"
            )

    def test_blocks_writing_outside_workspace(self) -> None:
        proc = run_hook(
            "guard_agent_paths.py",
            {"cwd": str(REPO_ROOT), "tool_input": {"file_path": "/tmp/escape.py"}},
            cli_args=["--agent", "dev"],
        )
        self.assertEqual(parse_permission_decision(proc.stdout)[0], "deny")


class TestBashGuard(unittest.TestCase):
    def test_blocks_unapproved_snapshot_update_and_allows_with_opt_in(self) -> None:
        blocked = run_hook(
            "guard_bash.py",
            {"tool_input": {"command": "pytest --snapshot-update tests/characterization"}},
        )
        self.assertEqual(parse_permission_decision(blocked.stdout)[0], "deny")

        allowed = run_hook(
            "guard_bash.py",
            {
                "tool_input": {
                    "command": "ALLOW_SNAPSHOT_UPDATE=1 pytest --snapshot-update tests/characterization"
                }
            },
        )
        self.assertIsNone(parse_permission_decision(allowed.stdout)[0])

    def test_blocks_force_push_and_hard_reset(self) -> None:
        for cmd in (
            "git push --force origin main",
            "git push -f",
            "git reset --hard HEAD~1",
            "rm -rf /",
        ):
            proc = run_hook("guard_bash.py", {"tool_input": {"command": cmd}})
            self.assertEqual(
                parse_permission_decision(proc.stdout)[0], "deny", f"Expected deny for: {cmd}"
            )

    def test_readonly_mode_for_reviewer_and_scribe(self) -> None:
        for cmd in ("git diff --stat", "pytest -q tests/hooks", "ruff check .", "git status -s"):
            proc = run_hook(
                "guard_bash.py", {"tool_input": {"command": cmd}}, cli_args=["--readonly"]
            )
            self.assertIsNone(
                parse_permission_decision(proc.stdout)[0], f"Expected allow in readonly: {cmd}"
            )

        for cmd in (
            "echo hack > PLAN.md",
            "rm tests/a.py",
            "git commit -m x",
            "sed -i 's/a/b/' foo.py",
            "ruff check --fix .",
        ):
            proc = run_hook(
                "guard_bash.py", {"tool_input": {"command": cmd}}, cli_args=["--readonly"]
            )
            self.assertEqual(
                parse_permission_decision(proc.stdout)[0],
                "deny",
                f"Expected deny in readonly: {cmd}",
            )


class TestSessionLoggingHooks(unittest.TestCase):
    def test_event_logger_writes_scrubbed_jsonl_and_context_loader_reads_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            sessions_dir = tmp_root / "docs" / "sessions"
            sessions_dir.mkdir(parents=True)
            (sessions_dir / "LATEST.md").write_text(
                "# Latest Handoff\n- Slice 1 done\n", encoding="utf-8"
            )
            (sessions_dir / "INDEX.md").write_text("| Date | ID |\n|---|---|\n", encoding="utf-8")
            (tmp_root / "PLAN.md").write_text(
                "## 2. Human Escalation Queue (升级清单)\n- ESC-001 pending\n", encoding="utf-8"
            )

            # 1. Log a SubagentStop event containing sensitive tokens
            log_proc = run_hook(
                "session_event_logger.py",
                {
                    "hook_event_name": "SubagentStop",
                    "session_id": "sess-test-999",
                    "cwd": str(tmp_root),
                    "agent_type": "reviewer",
                    "agent_id": "ag-42",
                    "last_assistant_message": "Verdict APPROVE. Header Authorization: Bearer supersecret123456789 token=abcdef123456",
                },
                env_overrides={"CLAUDE_PROJECT_DIR": str(tmp_root)},
            )
            self.assertEqual(log_proc.returncode, 0)

            raw_files = list((sessions_dir / "raw").glob("*.jsonl"))
            self.assertEqual(len(raw_files), 1)
            logged = json.loads(raw_files[0].read_text(encoding="utf-8").strip())
            self.assertEqual(logged["event"], "SubagentStop")
            self.assertEqual(logged["agent_type"], "reviewer")
            self.assertNotIn("supersecret123456789", logged["last_assistant_message_excerpt"])
            self.assertNotIn("abcdef123456", logged["last_assistant_message_excerpt"])
            self.assertIn("[REDACTED]", logged["last_assistant_message_excerpt"])

            # 2. SessionStart loader injects LATEST.md, escalations, and unsummarized raw log alert
            start_proc = run_hook(
                "session_context_loader.py",
                {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(tmp_root)},
                env_overrides={"CLAUDE_PROJECT_DIR": str(tmp_root)},
            )
            self.assertEqual(start_proc.returncode, 0)
            out = json.loads(start_proc.stdout)
            hso = out["hookSpecificOutput"]
            self.assertEqual(hso["hookEventName"], "SessionStart")
            ctx = hso["additionalContext"]
            self.assertIn("Slice 1 done", ctx)
            self.assertIn("ESC-001 pending", ctx)
            self.assertIn("sess-test-999", ctx)


class TestPostEditVerify(unittest.TestCase):
    def test_gracefully_skips_markdown_and_missing_characterization_dir(self) -> None:
        proc = run_hook(
            "post_edit_verify.py",
            {"cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / "PLAN.md")}},
        )
        self.assertEqual(proc.returncode, 0)

    def test_disabled_so_python_edits_never_run_host_tools(self) -> None:
        # AGENTS.md: ruff/pytest run only in Docker through bash .agent/run.sh.
        perms = json.loads(
            (REPO_ROOT / ".claude" / "agent-permissions.json").read_text(encoding="utf-8")
        )
        self.assertFalse(perms["post_edit_verify"]["enabled"])
        proc = run_hook(
            "post_edit_verify.py",
            {
                "cwd": str(REPO_ROOT),
                "tool_input": {"file_path": str(REPO_ROOT / "src/fault_engine/engine.py")},
            },
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertEqual(proc.stderr.strip(), "")


class TestProjectAdaptation(unittest.TestCase):
    def test_project_tools_are_allowed_only_through_the_docker_runner(self) -> None:
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        allow = settings["permissions"]["allow"]
        for rule in allow:
            for host_tool in (
                "Bash(pytest",
                "Bash(ruff",
                "Bash(mypy",
                "Bash(python3 -m pytest",
                "Bash(uv ",
            ):
                self.assertFalse(
                    rule.startswith(host_tool), f"Host-side project tool allowed: {rule}"
                )
        self.assertIn("Bash(bash .agent/run.sh bash .agent/check.sh)", allow)

    def test_execution_rule_is_unconditional_and_claude_md_imports_agents_md(self) -> None:
        rule = (REPO_ROOT / ".claude" / "rules" / "01-project-execution.md").read_text(
            encoding="utf-8"
        )
        self.assertFalse(
            rule.startswith("---"), "01-project-execution.md must load in every session"
        )
        self.assertIn("bash .agent/run.sh", rule)
        claude_md = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("@AGENTS.md", claude_md)

    def test_no_references_to_unported_template_parts(self) -> None:
        unported = ("bot-refactor-", "test-data-prep", "docs/inventory.md", "docs/test-data/")
        roots = [
            REPO_ROOT / ".claude" / "agents",
            REPO_ROOT / ".claude" / "skills",
            REPO_ROOT / ".claude" / "rules",
        ]
        for root in roots:
            for path in root.rglob("*.md"):
                text = path.read_text(encoding="utf-8")
                for marker in unported:
                    self.assertNotIn(
                        marker, text, f"{path.relative_to(REPO_ROOT)} references {marker}"
                    )


class TestScaffoldIntegrity(unittest.TestCase):
    def test_settings_and_permissions_valid_and_complete(self) -> None:
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        perms = json.loads(
            (REPO_ROOT / ".claude" / "agent-permissions.json").read_text(encoding="utf-8")
        )

        # Official Claude Code spec: use Edit(...) rather than Write(...) in settings permissions
        for bucket in ("deny", "ask", "allow"):
            for rule in settings.get("permissions", {}).get(bucket, []):
                self.assertFalse(
                    rule.startswith("Write("),
                    f"Use Edit() instead of Write() in settings.json: {rule}",
                )

        # Every agent file matches a permission entry and has required frontmatter keys
        agent_files = sorted((REPO_ROOT / ".claude" / "agents").glob("*.md"))
        self.assertGreaterEqual(len(agent_files), 6)
        for af in agent_files:
            text = af.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), f"{af.name} missing YAML frontmatter")
            fm = text.split("---\n", 2)[1]
            self.assertIn(f"name: {af.stem}", fm)
            self.assertIn("description:", fm)
            self.assertIn("tools:", fm)
            self.assertIn(
                af.stem, perms["agents"], f"{af.stem} missing from agent-permissions.json"
            )

        # Every skill directory has SKILL.md with name & description
        skill_dirs = sorted(p for p in (REPO_ROOT / ".claude" / "skills").iterdir() if p.is_dir())
        # Generic core of the template; bot-refactor and Jira/Confluence test-data skills are not ported.
        self.assertEqual(
            [p.name for p in skill_dirs],
            [
                "adr",
                "domain-modeling",
                "session-log",
                "slice-workflow",
                "state-machine-audit",
                "test-case-design",
            ],
        )
        for sd in skill_dirs:
            skill_md = sd / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"Missing {skill_md}")
            text = skill_md.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), f"{skill_md} missing YAML frontmatter")
            fm = text.split("---\n", 2)[1]
            self.assertIn(f"name: {sd.name}", fm)
            self.assertIn("description:", fm)

        # UI rule is path-scoped via paths: frontmatter so it does not pollute non-UI sessions
        ui_rule = (REPO_ROOT / ".claude" / "rules" / "60-ui-design.md").read_text(encoding="utf-8")
        self.assertTrue(ui_rule.startswith("---\n"))
        self.assertIn("paths:", ui_rule.split("---\n", 2)[1])
        self.assertIn("Let the layout do the explaining", ui_rule)

        # APOSD software design rule is path-scoped and integrated across architect/reviewer/ADR
        aposd_rule = (REPO_ROOT / ".claude" / "rules" / "15-software-design-aposd.md").read_text(
            encoding="utf-8"
        )
        self.assertTrue(aposd_rule.startswith("---\n"))
        self.assertIn("paths:", aposd_rule.split("---\n", 2)[1])
        self.assertIn("Pull Complexity Downwards", aposd_rule)
        self.assertIn(
            "Design It Twice",
            (REPO_ROOT / ".claude" / "agents" / "architect.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "Design It Twice",
            (REPO_ROOT / "docs" / "adr" / "0000-template.md").read_text(encoding="utf-8"),
        )

        # Reviewer includes implicit decisions check, APOSD Red Flags, & DDD audit
        reviewer_md = (REPO_ROOT / ".claude" / "agents" / "reviewer.md").read_text(encoding="utf-8")
        self.assertIn("Implicit Decisions Worth Confirming", reviewer_md)
        self.assertIn("APOSD Design Red Flags", reviewer_md)
        self.assertIn("Audit DDD Boundaries & Model Integrity", reviewer_md)

        # DDD rule is path-scoped, /domain-modeling skill + templates exist, and agent loop is wired
        ddd_rule = (REPO_ROOT / ".claude" / "rules" / "25-domain-driven-design.md").read_text(
            encoding="utf-8"
        )
        self.assertTrue(ddd_rule.startswith("---\n"))
        ddd_fm = ddd_rule.split("---\n", 2)[1]
        self.assertIn("paths:", ddd_fm)
        self.assertIn("domain/**", ddd_fm)
        self.assertIn("DDD Fitness Gate", ddd_rule)
        self.assertIn("7 Context Relationship Patterns", ddd_rule)
        self.assertIn("Model Feedback Note", ddd_rule)

        ddd_skill = (REPO_ROOT / ".claude" / "skills" / "domain-modeling" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("context: fork", ddd_skill)
        self.assertIn("agent: architect", ddd_skill)
        self.assertIn("DDD Fitness Gate", ddd_skill)
        self.assertTrue(
            (
                REPO_ROOT
                / ".claude"
                / "skills"
                / "domain-modeling"
                / "references"
                / "ddd-patterns-cheatsheet.md"
            ).is_file()
        )

        glossary_tpl = (REPO_ROOT / "docs" / "architecture" / "glossary.template.md").read_text(
            encoding="utf-8"
        )
        context_map_tpl = (
            REPO_ROOT / "docs" / "architecture" / "context-map.template.md"
        ).read_text(encoding="utf-8")
        self.assertIn("Ubiquitous Language", glossary_tpl)
        self.assertIn("Domain Vision Statement", context_map_tpl)
        self.assertIn("False Cognate", context_map_tpl)

        self.assertIn(
            "/domain-modeling",
            (REPO_ROOT / ".claude" / "agents" / "architect.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "Model Feedback Note",
            (REPO_ROOT / ".claude" / "agents" / "dev.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "Context Boundary Translator Contract Tests",
            (REPO_ROOT / ".claude" / "agents" / "qa.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "Core-Domain-First Prioritization",
            (REPO_ROOT / ".claude" / "agents" / "pm.md").read_text(encoding="utf-8"),
        )
        self.assertIn("/domain-modeling", (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8"))

        # Official Claude Code best practice: keep CLAUDE.md concise (<= 200 lines)
        claude_lines = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(
            len(claude_lines), 200, f"CLAUDE.md has {len(claude_lines)} lines (>200)"
        )


if __name__ == "__main__":
    unittest.main()
