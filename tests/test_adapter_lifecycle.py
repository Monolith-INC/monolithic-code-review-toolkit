"""Exercise the three shipped command-line entry points with disposable scopes."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from adapters.codex.install_codex_adapter import HOOK_MATCHER, hook_command
from adapters.knowledge import install_knowledge_adapter as knowledge


ROOT = Path(__file__).resolve().parents[1]
TRUST = (
    '[hooks.state."/tmp/hooks.json:pre_tool_use:0:0"]\n'
    'trusted_hash = "sha256:' + "a" * 64 + '"\nenabled = false\n'
)
HOOKS_DESCRIPTION = "Project hook settings"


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
        choice = ["--quota-used-threshold", "95"] if adapter == "codex" and not set(flags) & {"--verify", "--repair", "--uninstall"} else []
        result = subprocess.run(
            [sys.executable, str(script), *scope, "--project", str(self.project), *flags, *choice],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def test_codex_uses_existing_json_and_leaves_trust_and_sibling_handlers(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        hooks = self.codex / "hooks.json"
        trust = '[projects."/my project"]\ntrust_level = "untrusted"\n' + TRUST
        config.write_text(trust)
        hooks.write_text(json.dumps({"hooks": {}, "description": HOOKS_DESCRIPTION}))
        self.cli("codex")
        self.cli("codex", "--verify")
        data = json.loads(hooks.read_text())
        group = data["hooks"]["PreToolUse"][0]
        sibling = {"type": "command", "command": "echo unrelated"}
        group["hooks"].append(sibling)
        hooks.write_text(json.dumps(data))
        config.write_text(config.read_text() + "# user comment\n")
        self.assertEqual(tomllib.loads(config.read_text())["hooks"], tomllib.loads(TRUST)["hooks"])
        self.cli("codex")
        self.cli("codex", "--repair")
        self.cli("codex", "--verify")
        dry_run = self.cli("codex", "--uninstall", "--dry-run")
        self.assertEqual(json.loads(dry_run.stdout)["hook_re_review_events"], ["PreToolUse"])
        self.assertIn("Re-review", self.cli("codex", "--uninstall").stderr)
        self.assertEqual(config.read_text(), trust + "# user comment\n")
        self.assertEqual(json.loads(hooks.read_text()), {
            "hooks": {"PreToolUse": [{"matcher": group["matcher"], "hooks": [sibling]}]},
            "description": HOOKS_DESCRIPTION,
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

    def test_codex_refuses_inline_adoption_when_the_handler_cannot_be_removed(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        group = f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(HOOK_MATCHER)}\n"
        command = json.dumps(hook_command(ROOT / "adapters/codex"))
        sibling = '{ type = "command", command = "echo sibling" }'
        source = (
            TRUST + group
            + f'hooks = [{{ type = "command", command = {command}, timeout = 5 }}, {sibling}]\n'
        )
        config.write_text(source)
        for flags in (("--dry-run",), ()):
            result = self.cli("codex", *flags, code=2)
            self.assertIn("cannot safely edit PreToolUse in this TOML hook layout", result.stderr)
            self.assertEqual(config.read_text(), source)
            self.assertEqual(list(self.codex.iterdir()), [config])

        remaining = TRUST + group + '[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "echo sibling"\n'
        config.write_text(
            remaining + f'[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = {command}\ntimeout = 5\n',
        )
        self.cli("codex")
        self.cli("codex", "--verify")
        self.cli("codex", "--uninstall")
        self.assertEqual(config.read_text(), remaining)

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
        config.write_text(installed + TRUST + "# keep this third-party comment\n")
        hooks.write_text('{"hooks": {}}\n')
        self.cli("codex", "--verify", code=2)
        self.cli("codex", "--repair")
        self.assertEqual(tomllib.loads(config.read_text())["hooks"], tomllib.loads(TRUST)["hooks"])
        self.assertEqual(set(json.loads(hooks.read_text())["hooks"]), {"PreToolUse", "PostToolUse"})
        self.cli("codex", "--verify")
        self.cli("codex", "--uninstall")
        self.assertEqual(config.read_text(), TRUST + "# keep this third-party comment\n")

    def test_codex_updates_inline_and_json_in_place(self):
        for representation in ("toml", "json"):
            with self.subTest(representation=representation), tempfile.TemporaryDirectory() as project:
                self.project = Path(project)
                self.codex = self.project / ".codex"
                self.codex.mkdir()
                config = self.codex / "config.toml"
                hooks = self.codex / "hooks.json"
                config.write_text(TRUST)
                if representation == "json":
                    hooks.write_text('{"hooks": {}}')
                self.cli("codex")
                receipt_path = self.codex / "mcrt-codex-review-adapter-install.json"
                receipt = json.loads(receipt_path.read_text())
                command = receipt["config"]["entries"]["PreToolUse"]["handler"]["command"]
                old_command = "python3.12 /old/mcrt_review_hook.py"
                receipt["config"]["entries"]["PreToolUse"]["handler"]["command"] = old_command
                receipt_path.write_text(json.dumps(receipt))
                if representation == "toml":
                    sibling = (
                        '[[hooks.PreToolUse.hooks]]\ncommand = "echo sibling"\n'
                        '[[hooks.PreToolUse]]\nmatcher = "Edit"\n'
                        '[[hooks.PreToolUse.hooks]]\ncommand = "echo next"\n'
                    )
                    previous = config.read_text().replace(command, old_command, 1)
                    config.write_text(previous.replace("[[hooks.PostToolUse]]", sibling + "[[hooks.PostToolUse]]"))
                else:
                    data = json.loads(hooks.read_text())
                    groups = data["hooks"]["PreToolUse"]
                    groups[0]["hooks"][0]["command"] = old_command
                    groups[0]["hooks"].append({"command": "echo sibling"})
                    groups.append({"matcher": "Edit", "hooks": [{"command": "echo next"}]})
                    hooks.write_text(json.dumps(data))

                def read_groups():
                    parsed = tomllib.loads(config.read_text()) if representation == "toml" else json.loads(hooks.read_text())
                    return parsed["hooks"]["PreToolUse"]

                self.cli("codex", "--repair")
                groups = read_groups()
                self.assertEqual([entry["command"] for entry in groups[0]["hooks"]], [command, "echo sibling"])
                self.assertEqual(groups[1]["hooks"][0]["command"], "echo next")
                self.assertIn(TRUST, config.read_text())
                self.cli("codex", "--verify")
                if representation == "toml":
                    # Remove the shared group's sibling so the uninstall shifts the next group.
                    config.write_text(config.read_text().replace(
                        '[[hooks.PreToolUse.hooks]]\ncommand = "echo sibling"\n', "",
                    ))
                self.assertIn("Re-review", self.cli("codex", "--uninstall").stderr)
                remaining = "echo next" if representation == "toml" else "echo sibling"
                self.assertEqual(read_groups()[0]["hooks"][0]["command"], remaining)
                self.assertIn(TRUST, config.read_text())

    def test_renamed_hook_is_ambiguous_but_removal_with_known_neighbor_is_safe(self):
        for host, representation in (("codex", "toml"), ("codex", "json"), ("claude", "json")):
            with self.subTest(host=host, representation=representation), tempfile.TemporaryDirectory() as project:
                # Each run needs a fresh receipt in its own project.
                self.project = Path(project)
                self.codex, self.claude = self.project / ".codex", self.project / ".claude"
                scope = self.codex if host == "codex" else self.claude
                scope.mkdir()
                config = scope / ("config.toml" if representation == "toml"
                                  else "hooks.json" if host == "codex" else "settings.json")
                if representation == "toml":
                    baseline = '[[hooks.PreToolUse]]\nmatcher = "Edit"\n[[hooks.PreToolUse.hooks]]\ncommand = "echo keep"\n'
                else:
                    baseline = '{"hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"command": "echo keep"}]}]}}'
                config.write_text(baseline)
                self.cli(host)
                exact = config.read_text()
                renamed = exact.replace("mcrt_review_hook.py", "wrapper.py", 1) if host == "codex" else (
                    exact.replace("mcrt_poster_guard_hook.py", "wrapper.py", 1)
                )
                config.write_text(renamed)
                for operation in ((), ("--verify",), ("--repair",), ("--uninstall",)):
                    result = self.cli(host, *operation, code=2)
                    self.assertIn("ambiguous managed entry", result.stderr)
                    self.assertEqual(config.read_text(), renamed)

                if representation == "toml":
                    start = exact.index("[[hooks.PreToolUse]]", len(baseline))
                    end = exact.index("[[hooks.PostToolUse]]")
                    config.write_text(exact[:start] + exact[end:])
                else:
                    data = json.loads(exact)
                    data["hooks"]["PreToolUse"].pop()
                    config.write_text(json.dumps(data))
                self.cli(host, "--repair")
                self.cli(host, "--verify")
                self.cli(host, "--uninstall")
                read = tomllib.loads if representation == "toml" else json.loads
                self.assertEqual(read(config.read_text()), read(baseline))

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

    def test_claude_reinstall_moves_only_the_managed_handler_to_a_new_matcher(self):
        self.cli("claude", "--matcher", "Bash")
        config = self.claude / "settings.json"
        settings = json.loads(config.read_text())
        sibling = {"type": "command", "command": "echo neighboring"}
        managed, = settings["hooks"]["PreToolUse"][0]["hooks"]
        config.write_text(json.dumps({
            **settings, "hooks": {
                **settings["hooks"], "PreToolUse": [{"matcher": "Bash", "hooks": [managed, sibling]}],
            },
        }))
        self.cli("claude", "--matcher", "Edit")
        updated = json.loads(config.read_text())
        self.assertEqual(updated["hooks"]["PreToolUse"], [
            {"matcher": "Bash", "hooks": [sibling]},
            {"matcher": "Edit", "hooks": [managed]},
        ])
        self.cli("claude", "--verify")
        self.cli("claude", "--uninstall")
        self.assertEqual(json.loads(config.read_text()), {
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [sibling]}]},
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

    def test_claude_legacy_relocation_preserves_scm_options_and_updates_skill(self):
        self.cli("claude", "--scm-tool", "mcp__scm__write")
        receipt_path = self.claude / "mcrt-claude-review-adapter-install.json"
        settings = self.claude / "settings.json"
        skill_path = "skills/mcrt-review/SKILL.md"
        skill = self.claude / skill_path
        poster = self.claude / "agents/mcrt-review-poster.md"
        expected_skill, expected_poster = skill.read_bytes(), poster.read_bytes()
        old_skill = expected_skill.replace(str(ROOT / "adapters/claude").encode(), b"/old/adapter")
        self.assertNotEqual(old_skill, expected_skill)
        skill.write_bytes(old_skill)
        receipt = json.loads(receipt_path.read_text())
        receipt["file_hashes"][skill_path] = hashlib.sha256(old_skill).hexdigest()
        old_settings = settings.read_text().replace(str(ROOT / "adapters/claude"), "/old/adapter")
        settings.write_text(old_settings)
        receipt_path.write_text(json.dumps({
            "schema_version": 1, "file_hashes": receipt["file_hashes"], "config_existed": False,
            "config_edit": {"before": "", "after": old_settings, "action": "append"},
        }))
        self.cli("claude")
        self.assertEqual(skill.read_bytes(), expected_skill)
        self.assertEqual(poster.read_bytes(), expected_poster)
        self.assertIn("mcp__scm__write", poster.read_text())
        self.cli("claude", "--verify")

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
        self.assertFalse((self.project / knowledge.LOCK_RELATIVE).exists())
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

    def test_codex_knowledge_only_adopts_removable_toml_registrations(self):
        self.codex.mkdir()
        config = self.codex / "config.toml"
        receipt = self.codex / knowledge.RECORD_NAME
        store = (self.project / knowledge.DEFAULT_KNOWLEDGE_ROOT).resolve()
        entry = knowledge.server_entry(ROOT / "adapters/knowledge", store)
        table = knowledge._toml_server(entry)
        label = "mcp_servers.mcrt-knowledge"
        fields = table.splitlines()[1:]
        dotted = "\n".join(f"{label}.{field}" for field in fields)
        inline = f"{label} = {{ {', '.join(fields)} }}\n"
        for before in (dotted, inline):
            with self.subTest(before=before):
                config.write_text(before)
                result = self.cli("knowledge", "--host", "codex", code=2)
                self.assertIn("cannot safely edit", result.stderr)
                self.assertEqual(config.read_text(), before)
                self.assertFalse(receipt.exists())
        config.write_text(table)
        self.cli("knowledge", "--host", "codex")
        self.assertEqual(config.read_text(), table)
        self.cli("knowledge", "--host", "codex", "--verify")
        self.cli("knowledge", "--host", "codex", "--uninstall")
        self.assertEqual(config.read_text().strip(), "")

    def test_knowledge_uninstall_reports_renamed_mcp_aliases(self):
        for host, config, scope in (
            ("claude", self.project / ".mcp.json", self.claude),
            ("codex", self.codex / "config.toml", self.codex),
        ):
            with self.subTest(host=host):
                flags = ("--host", host)
                self.cli("knowledge", *flags)
                exact = config.read_text()
                renamed = exact.replace("mcrt-knowledge", "project-knowledge")
                config.write_text(renamed)
                self.assertIn("another name", self.cli("knowledge", *flags, "--uninstall", code=2).stderr)
                self.assertEqual(config.read_text(), renamed)
                self.assertTrue((scope / knowledge.RECORD_NAME).exists())
                config.write_text(exact)
                self.cli("knowledge", *flags, "--uninstall")

    def test_knowledge_serializes_opposing_host_plans_and_commits(self):
        applying, contender, release = Event(), Event(), Event()
        apply, lock = knowledge.apply, knowledge.file_lock

        def pause_apply(edits):
            applying.set()
            if not release.wait(5):
                raise ValueError("test did not release pending commit")
            return apply(edits)

        def observe_lock(path):
            if applying.is_set():
                contender.set()
            return lock(path)

        project = ["--project", str(self.project)]
        with patch.object(knowledge, "apply", pause_apply), patch.object(knowledge, "file_lock", observe_lock):
            with ThreadPoolExecutor(max_workers=2) as pool:
                claude = pool.submit(knowledge.main, project)
                try:
                    self.assertTrue(applying.wait(5))
                    codex = pool.submit(knowledge.main, [*project, "--host", "codex"])
                    self.assertTrue(contender.wait(5))
                finally:
                    release.set()
                self.assertEqual(claude.result(timeout=5), 0)
                self.assertEqual(codex.result(timeout=5), 2)
        self.assertTrue((self.project / ".mcp.json").exists())
        self.assertFalse((self.codex / "config.toml").exists())
