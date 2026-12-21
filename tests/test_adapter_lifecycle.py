"""Exercise the three shipped command-line entry points with disposable scopes."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class AdapterLifecycleTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.codex = self.project / ".codex"
        self.claude = self.project / ".claude"

    def cli(self, adapter, *flags, code=0):
        script = ROOT / "adapters" / adapter / f"install_{adapter}_adapter.py"
        scope = [] if adapter == "knowledge" else ["--scope", "project"]
        result = subprocess.run(
            [sys.executable, str(script), *scope, "--project", str(self.project), *flags],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def test_codex_uses_existing_json_and_leaves_trust_and_sibling_handlers(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        hooks = self.codex / "hooks.json"
        trust = '[projects."/my project"]\ntrust_level = "untrusted"\n'
        config.write_text(trust)
        hooks.write_text('{"hooks": {}, "custom": 42}')
        self.cli("codex")
        self.cli("codex", "--verify")
        data = json.loads(hooks.read_text())
        group = data["hooks"]["PreToolUse"][0]
        sibling = {"type": "command", "command": "echo unrelated"}
        group["hooks"].append(sibling)
        hooks.write_text(json.dumps(data))
        config.write_text(config.read_text() + "# user comment\n")
        self.assertNotIn("hooks", tomllib.loads(config.read_text()))
        self.cli("codex")
        self.cli("codex", "--uninstall")
        self.assertEqual(config.read_text(), trust + "# user comment\n")
        self.assertEqual(json.loads(hooks.read_text()), {
            "hooks": {"PreToolUse": [{"matcher": group["matcher"], "hooks": [sibling]}]}, "custom": 42,
        })

    def test_codex_inline_adoption_repair_and_conflict(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        original = '[agents] # user table\nmax_depth = 1 # original\n'
        neighbor = '[[hooks.PreToolUse]]\nmatcher = "Edit"\n[[hooks.PreToolUse.hooks]]\ncommand = "echo unrelated"\n'
        config.write_text(original + neighbor)
        self.cli("codex")
        exact = config.read_text()
        self.assertFalse((self.codex / "hooks.json").exists())
        self.cli("codex")
        self.assertEqual(config.read_text(), exact)
        missing = exact.split("[[hooks.PostToolUse]]")[0]
        config.write_text(missing)
        managed = self.codex / "agents/mcrt_review_orchestrator.toml"
        managed.unlink()
        self.cli("codex", "--verify", code=2)
        self.cli("codex", "--repair", "--dry-run")
        self.assertEqual(config.read_text(), missing)
        self.assertFalse(managed.exists())
        self.cli("codex", "--repair")
        self.cli("codex", "--verify")
        changed = config.read_text().replace("timeout = 5", "timeout = 9", 1)
        config.write_text(changed)
        self.cli("codex", "--repair", code=2)
        self.cli("codex", "--uninstall", code=2)
        self.assertEqual(config.read_text(), changed)
        config.write_text(exact + '[features]\nother = true\n')
        self.cli("codex", "--uninstall")
        self.assertEqual(config.read_text(), original + neighbor + '[features]\nother = true\n')

    def test_codex_migrates_legacy_inline_when_json_is_present(self):
        self.cli("codex")
        config = self.codex / "config.toml"
        hooks = self.codex / "hooks.json"
        receipt = self.codex / "mcrt-codex-review-adapter-install.json"
        installed = config.read_text()
        current = json.loads(receipt.read_text())
        receipt.write_text(json.dumps({
            "schema_version": 1, "file_hashes": current["file_hashes"], "config_existed": False,
            "config_edit": {"before": "", "after": installed, "action": "append"},
        }))
        config.write_text(installed + "# keep this third-party comment\n")
        hooks.write_text('{"hooks": {}}\n')
        self.cli("codex", "--verify", code=2)
        self.cli("codex", "--repair")
        self.assertNotIn("hooks", tomllib.loads(config.read_text()))
        self.assertEqual(set(json.loads(hooks.read_text())["hooks"]), {"PreToolUse", "PostToolUse"})
        self.cli("codex", "--verify")
        self.cli("codex", "--uninstall")
        self.assertEqual(config.read_text(), "# keep this third-party comment\n")

    def test_codex_conflicting_mixed_scope_keeps_both_files(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        hooks = self.codex / "hooks.json"
        original = '[[hooks.PreToolUse]]\nmatcher = "Edit"\n[[hooks.PreToolUse.hooks]]\ncommand = "echo unrelated"\n'
        config.write_text(original)
        hooks.write_text('{"hooks": {}}\n')
        self.cli("codex", code=2)
        self.assertEqual(config.read_text(), original)
        self.assertEqual(hooks.read_text(), '{"hooks": {}}\n')
        self.assertFalse((self.codex / "mcrt-codex-review-adapter-install.json").exists())

    def test_claude_adopts_repairs_and_keeps_siblings_in_its_matcher_group(self):
        self.cli("claude", "--matcher", "Bash")
        config = self.claude / "settings.json"
        receipt = self.claude / "mcrt-claude-review-adapter-install.json"
        original = config.read_text()
        receipt.unlink()
        self.cli("claude", "--matcher", "Bash")
        self.assertEqual(config.read_text(), original)
        settings = json.loads(original)
        sibling = {"type": "command", "command": "echo neighboring"}
        settings["hooks"]["PreToolUse"][0]["hooks"].append(sibling)
        settings["hooks"].pop("PostToolUse")
        settings["disableAllHooks"] = True
        config.write_text(json.dumps(settings))
        self.cli("claude", "--verify", code=2)
        self.cli("claude", "--repair")
        self.cli("claude", "--verify")
        settings = json.loads(config.read_text())
        self.assertEqual(settings["hooks"]["PostToolUse"][0]["matcher"], "Bash")
        settings["permissions"] = {"defaultMode": "plan"}
        config.write_text(json.dumps(settings))
        self.cli("claude", "--uninstall")
        self.assertEqual(json.loads(config.read_text()), {
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [sibling]}]},
            "disableAllHooks": True, "permissions": {"defaultMode": "plan"},
        })

    def test_claude_modified_and_duplicate_hooks_block_changes(self):
        self.cli("claude")
        config = self.claude / "settings.json"
        original = config.read_text()
        for duplicate in (True, False):
            with self.subTest(duplicate=duplicate):
                data = json.loads(original)
                group = data["hooks"]["PostToolUseFailure"]
                if duplicate:
                    group.append(group[0])
                else:
                    group[0]["hooks"][0]["timeout"] = 6
                changed = json.dumps(data)
                config.write_text(changed)
                self.cli("claude", "--repair", code=2)
                self.cli("claude", "--uninstall", code=2)
                self.assertEqual(config.read_text(), changed)

    def test_knowledge_codex_composes_with_toml_and_preserves_other_registry(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        base = '# keep\n[projects."/repo"]\ntrust_level = "untrusted"\n[mcp_servers.linear]\nurl = "https://example.org"\n'
        config.write_text(base)
        alternate = self.project / ".mcp.json"
        original = '{"mcpServers": {"other": {"command": "echo"}}}\n'
        alternate.write_text(original)
        flags = ("--host", "codex")
        self.cli("knowledge", *flags, "--dry-run")
        self.assertEqual(config.read_text(), base)
        self.cli("knowledge", *flags)
        self.cli("knowledge", *flags, "--verify")
        self.cli("knowledge", code=2)
        self.assertFalse(self.claude.exists())
        config.write_text(base + "# unrelated edit\n")
        self.cli("knowledge", *flags, "--verify", code=2)
        self.cli("knowledge", *flags, "--repair")
        self.cli("knowledge", *flags, "--uninstall")
        self.assertEqual(config.read_text(), base + "# unrelated edit\n")
        self.assertEqual(alternate.read_text(), original)

    def test_knowledge_refuses_changed_entries_in_both_hosts(self):
        for host, config in (
            ("claude", self.project / ".mcp.json"), ("codex", self.codex / "config.toml"),
        ):
            with self.subTest(host=host):
                flags = ("--host", host)
                self.cli("knowledge", *flags)
                exact = config.read_text()
                changed = exact.replace("python3.12", "custom-python", 1)
                config.write_text(changed)
                for command in ((), ("--verify",), ("--repair",), ("--uninstall",)):
                    self.cli("knowledge", *flags, *command, code=2)
                    self.assertEqual(config.read_text(), changed)
                config.write_text(exact)
                self.cli("knowledge", *flags, "--uninstall")

    def test_knowledge_legacy_receipt_blocks_parallel_codex_registration(self):
        self.cli("knowledge")
        receipt = self.claude / "mcrt-knowledge-adapter-install.json"
        data = json.loads(receipt.read_text())
        receipt.write_text(json.dumps({**data, "schema_version": 1}))
        self.cli("knowledge", "--host", "codex", code=2)
        self.assertFalse(self.codex.exists())
        self.cli("knowledge", "--verify")
        self.cli("knowledge", "--uninstall")
        self.cli("knowledge", "--host", "codex")
        self.assertIn("mcrt-knowledge", tomllib.loads((self.codex / "config.toml").read_text())["mcp_servers"])
