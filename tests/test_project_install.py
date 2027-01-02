"""Exercise the native complete installer from an exported project-local runtime."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ProjectInstallTests(unittest.TestCase):
    def test_full_project_install_and_repair(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project, home = root / "fixture", root / "home"
            project.mkdir()
            home.mkdir()
            env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
            subprocess.run(["git", "init", "-q", str(project)], check=True, env=env)
            self.assertFalse(list(home.iterdir()), "git init wrote to the isolated home")
            runtime = project / "native-review"
            runtime.mkdir()
            for name in ("adapters", "core", "scripts", "plugins"):
                shutil.copytree(ROOT / name, runtime / name, ignore=shutil.ignore_patterns("__pycache__"))
            def run(args, expected=0):
                result = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=project, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertFalse(list(home.iterdir()), f"{args[0]} wrote to isolated home: {list(home.rglob('*'))}")
                return result
            def snapshot():
                return {str(path.relative_to(project)): path.read_bytes() for path in project.rglob("*")
                        if path.is_file() and ".git" not in path.relative_to(project).parts}
            args = [runtime / "scripts/install.py", "--hosts", "codex,claude", "--tracker", "local",
                    "--knowledge-root", "AI_Codex/Project_Knowledge", "--quota-used-threshold", "90",
                    "--mention-author", "no", "--share-config", "no"]
            run(args)
            sources = json.loads((project / ".monolithic-code-review/sources.json").read_text())
            self.assertEqual(sources["tracker"]["provider"], "local")
            self.assertEqual(sources["quota_used_threshold"], 90)
            self.assertFalse(sources["conventions"]["tag_pr_author"])
            self.assertIn("mcrt-knowledge", tomllib.loads((project / ".codex/config.toml").read_text())["mcp_servers"])
            self.assertIn("mcrt-knowledge", json.loads((project / ".mcp.json").read_text())["mcpServers"])
            first = snapshot()
            run(args)
            self.assertEqual(first, snapshot())
            for host in ("codex", "claude"):
                run([runtime / f"adapters/{host}/install_{host}_adapter.py", "--scope", "project", "--verify"])
                run([runtime / "adapters/knowledge/install_knowledge_adapter.py", "--host", host, "--verify"])
            self.assertFalse(list(home.iterdir()))
            run([ROOT / "scripts/install.py", *args[1:]], 1)


if __name__ == "__main__":
    unittest.main()
