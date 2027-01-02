#!/usr/bin/env python3.12
"""Install and bootstrap the complete Review Toolkit in one project-local invocation."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core.install_config import apply, config_file, json_text, read_file
from core.review_harness.contracts import validate_quota_used_threshold, validate_sources

SOURCES = ".monolithic-code-review/sources.json"
HOSTS = ("codex", "claude")
DEPENDENCIES = Path("adapters/knowledge/requirements-project.txt")


def runtime_environment(project: Path) -> dict[str, str]:
    runtime = project / ".monolithic-code-review/python"
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "RUSTUP_HOME": str(runtime / "rustup"),
            "CARGO_HOME": str(runtime / "cargo"), "XDG_CACHE_HOME": str(runtime / "cache")}


def command(args: list[str], project: Path, timeout: int = 120) -> str:
    result = subprocess.run(args, cwd=project, capture_output=True, text=True, timeout=timeout,
                            env=runtime_environment(project))
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or f"{Path(args[0]).name} failed: {result.returncode}")
    return result.stdout.strip()


def github_repository(project: Path) -> str | None:
    remotes = command(["git", "remote"], project)
    if "origin" not in remotes.splitlines():
        return None
    origin = command(["git", "remote", "get-url", "origin"], project)
    match = re.fullmatch(r"(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", origin)
    if not match:
        raise ValueError("The configured origin has no supported native GitHub review binding.")
    return match[1]


def gh_binding(args: list[str], effect: str, access: str = "read") -> dict:
    return {"kind": "command", "program": "gh", "args": args, "access": access, "effect": effect}


def tracker_binding(tool: str, effect: str) -> dict:
    return {"kind": "mcp_tool", "server": "workflow-integrations", "tool": tool, "access": "read", "effect": effect}


def review_sources(repo: str | None, tracker: str, root: str, language: str, quota: float | None,
                   tag_author: bool, shared: bool) -> dict:
    if tracker not in ("local", "linear", "azure_devops"):
        raise ValueError(f"Unsupported configured tracker: {tracker}")
    if repo:
        owner, name = repo.split("/")
        scm = {"provider": "github", "owner": owner, "repo": name, "capabilities": {
            "get_pull_request": gh_binding(["pr", "view", "{pull_request_id}", "--repo", repo, "--json", "number,title,body,state,author,baseRefName,headRefName,headRefOid,files,url"], "scm.pull_request.read"),
            "get_pull_request_diff": gh_binding(["pr", "diff", "{pull_request_id}", "--repo", repo, "--patch"], "scm.pull_request.read"),
            "list_conversation_comments": gh_binding(["api", "--paginate", "--slurp", f"repos/{repo}/issues/{{pull_request_id}}/comments"], "scm.comment.read"),
            "post_summary_comment": gh_binding(["pr", "comment", "{pull_request_id}", "--repo", repo, "--body-file", "{body_file}"], "scm.comment.create", "write"),
        }, "unsupported": ["list_review_threads", "post_inline_comment", "reply_to_review_thread"]}
    else:
        scm = {"provider": "local", "capabilities": {}, "unsupported": ["get_pull_request", "get_pull_request_diff", "list_review_threads", "list_conversation_comments", "post_inline_comment", "post_summary_comment", "reply_to_review_thread"]}
    return {"version": 2, "scm": scm, "tracker": {"kind": "mcp", "provider": tracker, "authoritative": True,
            "capabilities": {"fetch_work_item": tracker_binding("tracker_get_work_item", "tracker.work_item.read"),
                             "list_linked_artifacts": tracker_binding("tracker_list_artifacts", "tracker.artifact.read")},
            "unsupported": ["fetch_parent"]}, "conventions": {"language": language, "tag_pr_author": tag_author},
            "knowledge": {"root": root, "committed": shared, "mcp_server": "mcrt-knowledge"},
            **({"quota_used_threshold": validate_quota_used_threshold(quota)} if quota is not None else {})}


def save_sources(project: Path, selected: dict, shared: bool) -> None:
    path = project / SOURCES
    raw = read_file(path)
    previous = json.loads(raw) if raw else {}
    config = {**previous, **selected,
              "conventions": {**previous.get("conventions", {}), **selected["conventions"]},
              "knowledge": {**previous.get("knowledge", {}), **selected["knowledge"]}}
    if previous != config:
        apply((config_file(path, raw, json_text(validate_sources(config))),))
    exclude = Path(command(["git", "rev-parse", "--git-path", "info/exclude"], project))
    exclude = exclude if exclude.is_absolute() else project / exclude
    if not exclude.resolve().is_relative_to(project):
        raise ValueError("Expected the local Git exclude within the project checkout.")
    rules = ["/.monolithic-code-review/python/"] if shared else ["/.monolithic-code-review/"]
    text = exclude.read_text() if exclude.exists() else ""
    missing = [rule for rule in rules if rule not in text.splitlines()]
    if missing:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as stream:
            stream.write(("\n" if text and not text.endswith("\n") else "") + "\n".join(missing) + "\n")

def dependencies_ready(python: Path, project: Path) -> bool:
    result = subprocess.run([str(python), "-B", "-c", "import mcp.server.mcpserver, pydantic"], cwd=project,
                            capture_output=True, timeout=15, env=runtime_environment(project))
    return result.returncode == 0


def knowledge_python(project: Path) -> Path:
    python = Path(sys.executable)
    if dependencies_ready(python, project):
        return python
    runtime = project / ".monolithic-code-review/python"
    interpreter = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not interpreter.exists():
        command([str(python), "-m", "venv", str(runtime)], project)
    if not dependencies_ready(interpreter, project):
        command([str(interpreter), "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:", "--cache-dir", str(runtime / "pip-cache"),
                 "-r", str(ROOT / DEPENDENCIES)], project, 300)
    if not dependencies_ready(interpreter, project):
        raise ValueError("The project-local knowledge MCP runtime cannot import its native dependencies.")
    return interpreter


def install(project: Path, hosts: list[str], tracker: str, knowledge: str, language: str,
            quota: float | None, tag_author: bool, shared: bool) -> None:
    if not ROOT.is_relative_to(project):
        raise ValueError("Run the installer from the native runtime staged inside the project.")
    if not hosts or any(host not in HOSTS for host in hosts):
        raise ValueError("Choose Codex, Claude Code, or both.")
    if "codex" in hosts and quota is None:
        raise ValueError("Codex review requires the explicitly selected quota threshold.")
    store = (project / knowledge).resolve()
    if not store.is_relative_to(project):
        raise ValueError("The selected knowledge root must be within the project.")
    repo = github_repository(project)
    if repo:
        command(["gh", "pr", "list", "--repo", repo, "--limit", "1", "--json", "number"], project, 20)
    save_sources(project, review_sources(repo, tracker, knowledge, language, quota, tag_author, shared), shared)
    store.mkdir(parents=True, exist_ok=True)
    python = str(Path(sys.executable))
    for host in hosts:
        args = [python, "-B", str(ROOT / f"adapters/{host}/install_{host}_adapter.py"), "--scope", "project", "--project", str(project), "--python-executable", python]
        if host == "codex":
            args += ["--quota-used-threshold", str(quota)]
        command(args, project)
    interpreter = knowledge_python(project)
    for host in hosts:
        command([python, "-B", str(ROOT / "adapters/knowledge/install_knowledge_adapter.py"), "--project", str(project), "--host", host,
                 "--knowledge-root", str(store), "--python-executable", str(interpreter)], project)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default=".")
    parser.add_argument("--hosts", required=True, help="Comma-separated codex,claude")
    parser.add_argument("--tracker", required=True, choices=("local", "linear", "azure_devops"))
    parser.add_argument("--knowledge-root", required=True)
    parser.add_argument("--language", default="en")
    parser.add_argument("--quota-used-threshold", type=float)
    parser.add_argument("--mention-author", choices=("yes", "no"), required=True)
    parser.add_argument("--share-config", choices=("yes", "no"), required=True)
    args = parser.parse_args()
    try:
        install(Path(args.project).resolve(), list(dict.fromkeys(args.hosts.split(","))), args.tracker, args.knowledge_root,
                args.language, args.quota_used_threshold, args.mention_author == "yes", args.share_config == "yes")
        print("Review Toolkit project installation complete.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Review Toolkit installation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
