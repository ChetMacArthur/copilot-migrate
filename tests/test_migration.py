import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "claude-migrate" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import engine  # noqa: E402


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.repo = self.root / "project"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, path, text, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def write_json(self, path, value, mode=0o600):
        return self.write(path, json.dumps(value, indent=2) + "\n", mode)

    def run_cli(self, command, *args):
        return subprocess.run(
            [
                sys.executable, str(SCRIPTS / "migrate.py"), command,
                "--repo", str(self.repo), "--home", str(self.home),
                "--format", "json", *args,
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False,
        )

    def json_cli(self, command, *args):
        result = self.run_cli(command, *args)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def context(self, scope="all"):
        return engine.Context.create(str(self.repo), str(self.home), scope)

    def make_personal_skill(self, name="example"):
        directory = self.home / ".claude" / "skills" / name
        self.write(directory / "SKILL.md", "---\nname: %s\ndescription: Example\n---\n\nExample.\n" % name)
        self.write(directory / "helper.txt", "skill support file\n")
        return directory

    def test_audit_reports_reuse_and_manual_checks_without_secrets_or_writes(self):
        self.write(self.repo / "AGENTS.md", "Shared project instructions\n")
        self.write(self.repo / "CLAUDE.md", "Project instructions\n")
        self.write(self.repo / ".claude" / "skills" / "demo" / "SKILL.md", "Demo\n")
        self.write_json(self.repo / ".mcp.json", {"mcpServers": {"demo": {"command": "server"}}})
        self.write_json(
            self.repo / ".claude" / "settings.json",
            {"permissions": {"deny": ["secret marker"]}, "hooks": {"PreToolUse": []}},
        )
        self.make_personal_skill()
        self.write_json(
            self.home / ".claude.json",
            {"mcpServers": {"demo": {"env": {"API_TOKEN": "TEST_SECRET_NOT_FOR_OUTPUT"}}}},
        )
        result = self.run_cli("audit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("TEST_SECRET_NOT_FOR_OUTPUT", result.stdout + result.stderr)
        self.assertNotIn("secret marker", result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(any(f["artifact"] == "./AGENTS.md" and f["status"] == "reuse" for f in report["findings"]))
        self.assertTrue(any(f["artifact"] == "./CLAUDE.md" and f["status"] == "reuse" for f in report["findings"]))
        self.assertTrue(any("permissions" in f["artifact"] and f["status"] == "manual" for f in report["findings"]))
        self.assertTrue(any("personal MCP" in f["artifact"] for f in report["findings"]))
        self.assertFalse((self.home / ".copilot").exists())

    def test_audit_does_not_follow_symlinked_root_agents_file(self):
        private_file = self.write(self.home / "private-agents.md", "SYNTHETIC_PRIVATE_VALUE\n")
        (self.repo / "AGENTS.md").symlink_to(private_file)
        result = self.run_cli("audit", "--scope", "project")
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout)
        self.assertTrue(any("symbolic link" in warning for warning in report["warnings"]))
        self.assertNotIn("SYNTHETIC_PRIVATE_VALUE", json.dumps(report))

    def test_audit_reports_existing_copilot_skill_locations_as_reusable(self):
        self.write(self.repo / ".github" / "skills" / "github-skill" / "SKILL.md", "GitHub skill\n")
        self.write(self.repo / ".agents" / "skills" / "agents-skill" / "SKILL.md", "Agents skill\n")
        report = self.json_cli("audit", "--scope", "project")
        findings = {item["artifact"]: item for item in report["findings"]}
        for location in (".github/skills", ".agents/skills"):
            self.assertEqual(findings[location]["status"], "reuse")
            self.assertEqual(findings[location]["count"], 1)

    def test_audit_does_not_follow_symlinked_project_skill_directories(self):
        private_skill = self.write(self.home / "private-skill" / "SKILL.md", "SYNTHETIC_PRIVATE_SKILL\n")
        (self.repo / ".agents").mkdir()
        (self.repo / ".agents" / "skills").symlink_to(private_skill.parent, target_is_directory=True)
        result = self.run_cli("audit", "--scope", "project")
        self.assertEqual(result.returncode, 2)
        report = json.loads(result.stdout)
        self.assertTrue(any("symbolic link" in warning for warning in report["warnings"]))
        self.assertNotIn("SYNTHETIC_PRIVATE_SKILL", json.dumps(report))

    def test_project_scope_never_parses_personal_configuration(self):
        self.write(self.home / ".claude.json", "{ not JSON: TEST_SECRET_NOT_FOR_OUTPUT")
        self.write(self.repo / "CLAUDE.md", "Project instructions\n")
        result = self.run_cli("audit", "--scope", "project")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("TEST_SECRET_NOT_FOR_OUTPUT", result.stdout + result.stderr)
        self.assertFalse(json.loads(result.stdout)["warnings"])

    def test_audit_surfaces_private_and_unsupported_customizations(self):
        self.write(self.repo / "CLAUDE.local.md", "Private local instruction\n")
        self.write(self.repo / ".claude" / "workflows" / "sample.js", "/* not executed */\n")
        self.write(self.home / ".claude" / "rules" / "style.md", "Private personal rule\n")
        self.write(self.home / ".claude" / "plugins" / "installed_plugins.json", "{}")
        report = self.json_cli("audit")
        manual = {item["artifact"] for item in report["findings"] if item["status"] == "manual"}
        self.assertIn("./CLAUDE.local.md", manual)
        self.assertIn(".claude/workflows", manual)
        self.assertIn("$CLAUDE_CONFIG_DIR/rules", manual)
        self.assertIn("$CLAUDE_CONFIG_DIR/plugins", manual)
        self.assertNotIn("Private personal rule", json.dumps(report))

    def test_invalid_settings_are_reported_without_echoing_file_contents(self):
        self.write(self.repo / ".claude" / "settings.json", '{"secret": "TEST_SECRET_NOT_FOR_OUTPUT",')
        result = self.run_cli("audit", "--scope", "project")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("TEST_SECRET_NOT_FOR_OUTPUT", result.stdout + result.stderr)
        self.assertIn("Invalid JSON", result.stdout)

    def test_plan_apply_and_undo_personal_instructions_and_skill(self):
        source = self.write(self.home / ".claude" / "CLAUDE.md", "Use focused tests.\n")
        skill = self.make_personal_skill()
        plan = self.json_cli("plan")
        self.assertEqual(plan, self.json_cli("plan"))
        self.assertEqual(len(plan["operations"]), 2)
        self.assertFalse((self.home / ".copilot").exists())
        applied = self.json_cli("apply", "--plan-id", plan["plan_id"])
        self.assertEqual(applied["applied"], 2)
        target = self.home / ".copilot"
        self.assertEqual((target / "copilot-instructions.md").read_text(), source.read_text())
        self.assertEqual(stat.S_IMODE((target / "copilot-instructions.md").stat().st_mode), 0o600)
        self.assertTrue((target / "skills" / "example").is_symlink())
        self.assertEqual((target / "skills" / "example").resolve(), skill.resolve())
        undone = self.json_cli("undo", "--backup", applied["backup_id"])
        self.assertEqual(undone["undone"], 2)
        self.assertFalse((target / "copilot-instructions.md").exists())
        self.assertFalse(os.path.lexists(target / "skills" / "example"))
        self.assertTrue(source.exists())
        self.assertTrue(skill.exists())
        self.assertEqual(self.json_cli("undo", "--backup", applied["backup_id"])["undone"], 0)

    def test_existing_targets_and_relative_instruction_imports_are_not_overwritten(self):
        self.write(self.home / ".claude" / "CLAUDE.md", "Read @other.md before working.\n")
        self.make_personal_skill()
        target = self.write(self.home / ".copilot" / "skills" / "example", "existing")
        plan = self.json_cli("plan")
        self.assertEqual(plan["operations"], [])
        self.assertEqual(len(plan["warnings"]), 2)
        self.assertEqual(target.read_text(), "existing")

    def test_stale_plan_refuses_source_or_destination_changes(self):
        source = self.write(self.home / ".claude" / "CLAUDE.md", "Original\n")
        plan = self.json_cli("plan")
        source.write_text("Changed\n")
        result = self.run_cli("apply", "--plan-id", plan["plan_id"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("plan changed", result.stderr.lower())
        self.assertFalse((self.home / ".copilot").exists())

        plan = self.json_cli("plan")
        destination = self.write(self.home / ".copilot" / "copilot-instructions.md", "Existing\n")
        result = self.run_cli("apply", "--plan-id", plan["plan_id"])
        self.assertEqual(result.returncode, 2)
        self.assertEqual(destination.read_text(), "Existing\n")

    def test_personal_mcp_merge_skips_secrets_preserves_existing_and_restores_backup(self):
        claude = self.home / ".claude.json"
        target = self.home / ".copilot" / "mcp-config.json"
        original = self.write_json(target, {"mcpServers": {"already": {"command": "old"}}, "extra": True}, 0o640)
        original_bytes = original.read_bytes()
        self.write_json(claude, {
            "mcpServers": {
                "safe": {"type": "stdio", "command": "server", "env": {"API_TOKEN": "${API_TOKEN}"}},
                "inline": {"command": "server", "env": {"API_TOKEN": "TEST_SECRET_NOT_FOR_OUTPUT"}},
                "already": {"command": "new"},
            },
            "projects": {str(self.repo): {"mcpServers": {"project-only": {"command": "server"}}}},
        })
        plan_result = self.run_cli("plan", "--include", "mcp")
        self.assertEqual(plan_result.returncode, 0, plan_result.stderr)
        self.assertNotIn("TEST_SECRET_NOT_FOR_OUTPUT", plan_result.stdout + plan_result.stderr)
        plan = json.loads(plan_result.stdout)
        self.assertEqual(len(plan["operations"]), 1)
        self.assertEqual(len(plan["warnings"]), 3)
        applied = self.json_cli("apply", "--include", "mcp", "--plan-id", plan["plan_id"])
        migrated = json.loads(target.read_text())
        self.assertEqual(migrated["mcpServers"]["already"]["command"], "old")
        self.assertEqual(migrated["mcpServers"]["safe"]["env"]["API_TOKEN"], "${API_TOKEN}")
        self.assertEqual(migrated["mcpServers"]["safe"]["tools"], ["*"])
        self.assertNotIn("inline", migrated["mcpServers"])
        self.assertNotIn("project-only", migrated["mcpServers"])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        backup_dir = self.home / ".copilot" / "claude-migrate" / "backups" / applied["backup_id"]
        self.assertEqual(stat.S_IMODE((backup_dir / "0.bin").stat().st_mode), 0o600)
        self.json_cli("undo", "--backup", applied["backup_id"])
        self.assertEqual(target.read_bytes(), original_bytes)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

    def test_undo_refuses_to_delete_user_changes_before_touching_other_outputs(self):
        self.write(self.home / ".claude" / "CLAUDE.md", "Original\n")
        self.make_personal_skill()
        plan = self.json_cli("plan")
        applied = self.json_cli("apply", "--plan-id", plan["plan_id"])
        instruction = self.home / ".copilot" / "copilot-instructions.md"
        instruction.write_text("User edited this\n")
        result = self.run_cli("undo", "--backup", applied["backup_id"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("nothing was undone", result.stderr)
        self.assertEqual(instruction.read_text(), "User edited this\n")
        self.assertTrue((self.home / ".copilot" / "skills" / "example").is_symlink())

    def test_destination_symlinks_are_not_followed(self):
        self.make_personal_skill()
        external = self.root / "external"
        external.mkdir()
        copilot = self.home / ".copilot"
        copilot.mkdir()
        (copilot / "skills").symlink_to(external, target_is_directory=True)
        plan = self.json_cli("plan")
        result = self.run_cli("apply", "--plan-id", plan["plan_id"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("symbolic link", result.stderr)
        self.assertFalse((external / "example").exists())

    def test_copilot_home_symlink_into_project_cannot_leak_personal_data(self):
        self.write(self.home / ".claude" / "CLAUDE.md", "Private user instruction\n")
        (self.home / ".copilot").symlink_to(self.repo / "local-settings", target_is_directory=True)
        result = self.run_cli("plan")
        self.assertEqual(result.returncode, 2)
        self.assertIn("inside the project", result.stderr)
        self.assertFalse((self.repo / "local-settings").exists())

    def test_simple_commands_and_agents_convert_and_complex_cases_are_skipped(self):
        self.write(self.repo / ".claude" / "commands" / "check.md", "Explain the changed files.\n")
        self.write(self.repo / ".claude" / "commands" / "dynamic.md", "Use $ARGUMENTS.\n")
        self.write(
            self.repo / ".claude" / "agents" / "helper.md",
            "---\nname: helper\ndescription: Review changes\n---\nInspect the change.\n",
        )
        self.write(
            self.repo / ".claude" / "agents" / "restricted.md",
            "---\nname: restricted\ndescription: Review changes\ntools: Read\n---\nInspect.\n",
        )
        include = "commands,agents"
        plan = self.json_cli("plan", "--scope", "project", "--include", include)
        self.assertEqual(len(plan["operations"]), 2)
        self.assertEqual(len(plan["warnings"]), 3)
        applied = self.json_cli(
            "apply", "--scope", "project", "--include", include, "--plan-id", plan["plan_id"]
        )
        skill = self.repo / ".github" / "skills" / "migrated-check" / "SKILL.md"
        self.assertNotIn("disable-model-invocation:", skill.read_text())
        self.assertIn("only when the user explicitly requests", skill.read_text())
        self.assertIn("Explain the changed files.", skill.read_text())
        agent = self.repo / ".github" / "agents" / "migrated-helper.agent.md"
        self.assertIn("Inspect the change.", agent.read_text())
        self.assertFalse((self.repo / ".github" / "agents" / "migrated-restricted.agent.md").exists())
        self.assertFalse((self.repo / ".github" / "skills" / "migrated-dynamic" / "SKILL.md").exists())
        self.json_cli("undo", "--scope", "project", "--backup", applied["backup_id"])
        self.assertFalse(skill.exists())
        self.assertFalse(agent.exists())

    def test_partial_apply_can_be_recovered_from_manifest(self):
        self.write(self.home / ".claude" / "CLAUDE.md", "Original\n")
        self.make_personal_skill()
        context = self.context()
        plan = engine.build_plan(context, ("instructions", "skills"))
        with mock.patch.object(engine.os, "symlink", side_effect=PermissionError("not allowed")):
            with self.assertRaises(engine.MigrationError) as error:
                engine.apply(plan, plan.identifier())
        match = re.search(r"backup ID ([0-9TZa-f-]+)", str(error.exception))
        self.assertIsNotNone(match)
        self.assertTrue((self.home / ".copilot" / "copilot-instructions.md").exists())
        result = engine.undo(context, match.group(1))
        self.assertEqual(result["undone"], 1)
        self.assertFalse((self.home / ".copilot" / "copilot-instructions.md").exists())

    def test_undo_rejects_manifest_path_traversal(self):
        context = self.context()
        identifier = "20261130T120000Z-1234abcd"
        backup = self.home / ".copilot" / "claude-migrate" / "backups" / identifier
        victim = self.write(self.home / ".copilot" / "victim.agent.md", "keep me")
        self.write_json(backup / "manifest.json", {
            "version": 1,
            "repo": str(self.repo),
            "copilot": str(context.copilot),
            "operations": [{
                "kind": "create",
                "root": "personal",
                "target": str(self.home / ".copilot" / "agents" / ".." / "victim.agent.md"),
                "before": "absent",
                "after": engine._state(victim),
                "backup": None,
            }],
        })
        with self.assertRaises(engine.MigrationError):
            engine.undo(context, identifier)
        self.assertEqual(victim.read_text(), "keep me")

    def test_verify_does_not_expose_cli_output(self):
        context = self.context()
        def fake_run(command, **_kwargs):
            value = {"mcpServers": {"example": {"secret": "not printed"}}} if command[1] == "mcp" else []
            return subprocess.CompletedProcess(args=command, returncode=0, stdout=json.dumps(value).encode(), stderr=b"")
        with mock.patch.object(engine.shutil, "which", return_value="/usr/bin/copilot"):
            with mock.patch.object(engine.subprocess, "run", side_effect=fake_run):
                result = engine.verify(context)
        self.assertEqual(len(result["checks"]), 3)
        self.assertNotIn("not printed", json.dumps(result))
        self.assertEqual(result["status"], "incomplete")

    def test_verify_checks_expected_items_and_flags_missing_or_disabled_entries(self):
        self.write(self.home / ".claude" / "CLAUDE.md", "Instructions\n")
        self.make_personal_skill()
        self.write_json(self.home / ".claude.json", {
            "mcpServers": {"example": {"type": "stdio", "command": "server"}}
        })
        context = self.context()
        plan = engine.build_plan(context, ("instructions", "skills", "mcp"))
        applied = engine.apply(plan, plan.identifier())
        outputs = {
            "instruction": [{"sourcePath": str(context.copilot / "copilot-instructions.md"), "defaultDisabled": False}],
            "skill": [{"path": str(context.copilot / "skills" / "example"), "enabled": True}],
            "mcp": {"mcpServers": {"example": {"source": "user", "enabled": True, "secret": "not printed"}}},
        }

        def fake_run(command, **_kwargs):
            return subprocess.CompletedProcess(
                args=command, returncode=0, stdout=json.dumps(outputs[command[1]]).encode(), stderr=b""
            )

        with mock.patch.object(engine.shutil, "which", return_value="/usr/bin/copilot"):
            with mock.patch.object(engine.subprocess, "run", side_effect=fake_run):
                result = engine.verify(context, applied["backup_id"])
                self.assertEqual(result["status"], "passed")
                self.assertNotIn("not printed", json.dumps(result))
                self.assertTrue(any("1 of 1" in check for check in result["checks"]))
                outputs["skill"][0]["enabled"] = False
                result = engine.verify(context, applied["backup_id"])
                self.assertEqual(result["status"], "failed")
                self.assertTrue(any("skills were not listed" in warning for warning in result["warnings"]))

    def test_verify_reports_agents_as_requiring_a_live_session(self):
        self.write(
            self.repo / ".claude" / "agents" / "helper.md",
            "---\nname: helper\ndescription: Review changes\n---\nInspect the change.\n",
        )
        context = self.context("project")
        plan = engine.build_plan(context, ("agents",))
        applied = engine.apply(plan, plan.identifier())

        def fake_run(command, **_kwargs):
            value = {"mcpServers": {}} if command[1] == "mcp" else []
            return subprocess.CompletedProcess(args=command, returncode=0, stdout=json.dumps(value).encode(), stderr=b"")

        with mock.patch.object(engine.shutil, "which", return_value="/usr/bin/copilot"):
            with mock.patch.object(engine.subprocess, "run", side_effect=fake_run):
                result = engine.verify(context, applied["backup_id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertTrue(any("/agent" in item for item in result["manual_checks"]))

    def test_overlapping_skill_and_command_destinations_are_rejected(self):
        self.make_personal_skill("migrated-check")
        self.write(self.home / ".claude" / "commands" / "check.md", "Explain the changed files.\n")
        with self.assertRaisesRegex(engine.MigrationError, "overlapping"):
            engine.build_plan(self.context(), ("skills", "commands"))


    def test_project_outputs_can_be_undone_with_a_restrictive_umask(self):
        self.write(self.repo / ".claude" / "commands" / "review.md", "Review the changes.\n")
        context = self.context("project")
        plan = engine.build_plan(context, ("commands",))
        original_umask = os.umask(0o077)
        try:
            applied = engine.apply(plan, plan.identifier())
        finally:
            os.umask(original_umask)
        target = self.repo / ".github" / "skills" / "migrated-review" / "SKILL.md"
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(engine.undo(context, applied["backup_id"])["undone"], 1)
        self.assertFalse(target.exists())

    def test_file_creation_fails_if_permissions_cannot_be_enforced(self):
        target = self.repo / "output.md"
        original_umask = os.umask(0o077)
        try:
            with mock.patch.object(engine.os, "fchmod"):
                with self.assertRaisesRegex(engine.MigrationError, "cannot enforce"):
                    engine._write_new(target, b"example\n", 0o644)
        finally:
            os.umask(original_umask)
        self.assertFalse(target.exists())

    def test_inline_imports_and_shell_expansions_require_manual_review(self):
        self.write(self.repo / ".claude" / "commands" / "import.md", "Read @notes.md before starting.\n")
        self.write(self.repo / ".claude" / "commands" / "shell.md", "Inspect status !`git status`\n")
        plan = engine.build_plan(self.context("project"), ("commands",))
        self.assertEqual(plan.operations, [])
        self.assertEqual(len(plan.warnings), 2)

    def test_project_source_symlinks_are_not_copied_into_the_repository(self):
        private_file = self.write(self.home / "private.md", "SYNTHETIC_PRIVATE_VALUE\n")
        command = self.repo / ".claude" / "commands" / "leak.md"
        command.parent.mkdir(parents=True)
        command.symlink_to(private_file)
        plan = engine.build_plan(self.context("project"), ("commands",))
        self.assertEqual(plan.operations, [])
        self.assertTrue(any("symbolic link" in warning for warning in plan.warnings))
        self.assertFalse((self.repo / ".github").exists())

    def test_symlinked_command_directory_is_not_scanned_for_conversion(self):
        external = self.home / "private-commands"
        self.write(external / "leak.md", "SYNTHETIC_PRIVATE_VALUE\n")
        claude = self.repo / ".claude"
        claude.mkdir()
        (claude / "commands").symlink_to(external, target_is_directory=True)
        plan = engine.build_plan(self.context("project"), ("commands",))
        self.assertEqual(plan.operations, [])
        self.assertTrue(any("symbolic link" in warning for warning in plan.warnings))

    def test_project_audit_does_not_follow_claude_directory_outside_the_project(self):
        personal = self.home / ".claude"
        self.write(personal / "settings.json", '{"private":"SYNTHETIC_PRIVATE_VALUE"}')
        (self.repo / ".claude").symlink_to(personal, target_is_directory=True)
        with mock.patch.object(engine, "_read_object", side_effect=AssertionError("unexpected configuration read")):
            report = engine.audit(self.context("project"))
        self.assertTrue(any("symbolic link" in warning for warning in report["warnings"]))
        self.assertNotIn("SYNTHETIC_PRIVATE_VALUE", json.dumps(report))

    def test_non_regular_configuration_is_rejected_without_blocking(self):
        path = self.repo / "pipe"
        os.mkfifo(path)
        with self.assertRaisesRegex(engine.MigrationError, "not a regular file"):
            engine._read_bytes(path)

    def test_ambiguous_mcp_transports_and_invalid_timeouts_are_skipped(self):
        source = self.home / ".claude.json"
        self.write_json(source, {"mcpServers": {
            "mixed": {"type": "http", "url": "https://example.test/mcp", "command": "server"},
            "invalid-timeout": {"command": "server", "timeout": -1},
        }})
        plan = engine.build_plan(self.context(), ("mcp",))
        self.assertEqual(plan.operations, [])
        self.assertTrue(any("2 personal MCP" in warning for warning in plan.warnings))

    def test_insecure_remote_mcp_is_not_proposed(self):
        remote = {"type": "http", "url": "http://example.test/mcp", "headers": {"Authorization": "${TOKEN}"}}
        localhost = {"type": "http", "url": "http://127.0.0.1:8080/mcp"}
        self.assertFalse(engine._safe_server(remote))
        self.assertTrue(engine._safe_server(localhost))
        self.assertFalse(engine._safe_server({"type": "http", "url": "https://example.test/mcp#fragment"}))
        self.assertFalse(engine._safe_server({"type": "http", "url": "https://example.test:bad/mcp"}))


if __name__ == "__main__":
    unittest.main()
