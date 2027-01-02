#!/usr/bin/env python3.12
"""Install, verify, repair, or uninstall the MCRT Claude review adapter."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.install_config import (
    apply, config_file, json_text, load_receipt, operation_flags, read_file, read_object, read_text, receipt_edit,
)
from core.install_hooks import hook_entry, hook_layout, hook_neighbors, json_hook_edit, snapshot
from core.install_review import plan_files, recorded_files

AGENT_FILENAMES = (
    "mcrt-review-orchestrator.md",
    "mcrt-review-discovery.md",
    "mcrt-review-validator.md",
    "mcrt-review-adversarial.md",
    "mcrt-review-poster.md",
)
SKILL_NAME = "mcrt-review"
RECORD_NAME = "mcrt-claude-review-adapter-install.json"
# The guarded surface is data-driven from sources.json, so this only has to be
# wide enough to reach the hook: it filters exactly, against the registered write
# bindings. It must route every comment/thread write tool name a binding can name,
# including mcp__<server>__post_comment.
DEFAULT_HOOK_MATCHER = (
    "Bash|.*comment.*|.*pull_request.*|.*review_thread.*|.*thread_write.*|"
    ".*create_review.*|.*post_review.*|.*submit_review.*|.*add_review.*|.*write_review.*"
)
ADAPTER_ROOT_PLACEHOLDER = "__MCRT_ADAPTER_ROOT__"
SCM_TOOLS_PLACEHOLDER = "__MCRT_SCM_TOOLS__"
SCM_READ_TOOLS_PLACEHOLDER = "__MCRT_SCM_READ_TOOLS__"
# The guard is one hook on three events: PreToolUse authorizes the post, and the
# post events resolve that authorization. Registering only PreToolUse would
# leave every authorization pending forever.
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
SCRIPT = "mcrt_poster_guard_hook.py"
MANAGED_FILES = (*(f"agents/{name}" for name in AGENT_FILENAMES), f"skills/{SKILL_NAME}/SKILL.md")
SCM_AGENT_FILES = frozenset(f"agents/{name}" for name in AGENT_FILENAMES if name != "mcrt-review-orchestrator.md")


def _adapter_root() -> Path:
    return Path(__file__).resolve().parent


def _paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    if args.scope == "user":
        base = Path(args.claude_home or os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser().resolve()
    else:
        base = Path(args.project or Path.cwd()).expanduser().resolve() / ".claude"
        if base.is_symlink():
            raise ValueError(f"project settings directory is a symlink: {base}")
    return base, base / "settings.json", base / RECORD_NAME


def hook_command(adapter_root: Path, python: str = "python3.12") -> str:
    return f"{shlex.quote(python)} {shlex.quote(str(adapter_root / SCRIPT))}"


def _desired(adapter_root: Path, matcher: str, python: str = "python3.12") -> dict:
    return dict.fromkeys(HOOK_EVENTS, hook_entry(hook_command(adapter_root, python), matcher))


def plan_config_edit(contents: str, adapter_root: Path, matcher: str):
    data = read_object(contents, "settings.json")
    return json_hook_edit(contents, data, HOOK_EVENTS, SCRIPT, {}, _desired(adapter_root, matcher),
                          "install", hook_layout(data), split_matcher=True)


def _config_record(record: dict, data: dict, exists: bool) -> dict:
    if record.get("schema_version") == 2:
        return record["config"]
    legacy = record.get("config_edit", {})
    before = read_object(legacy["before"], "previous settings.json") if legacy else data
    after = read_object(legacy["after"], "installed settings.json") if legacy else {}
    return {
        "entries": snapshot(after, HOOK_EVENTS, SCRIPT),
        "neighbors": hook_neighbors(after, HOOK_EVENTS, SCRIPT),
        "layout": hook_layout(before),
        "existed": record.get("config_existed", exists),
    }


def _options(args: argparse.Namespace, record: dict, configuration: dict) -> dict:
    entries = configuration["entries"]
    prior = record.get("options", {})
    recorded_matcher = next((entry["matcher"] for entry in entries.values()), DEFAULT_HOOK_MATCHER)
    return {
        "matcher": args.matcher if args.matcher is not None else prior.get("matcher", recorded_matcher),
        "scm_tool": args.scm_tool or prior.get("scm_tool", []),
        "scm_read_tool": args.scm_read_tool or prior.get("scm_read_tool", []),
    }


def _load_sources(
    adapter_root: Path, scm_tools: list[str], scm_read_tools: list[str] | None = None,
) -> dict[str, bytes]:
    sources: dict[str, bytes] = {}
    write_suffix = "".join(f", {tool}" for tool in scm_tools).encode("utf-8")
    read_suffix = "".join(f", {tool}" for tool in (scm_read_tools or [])).encode("utf-8")
    for filename in AGENT_FILENAMES:
        path = adapter_root / "agents" / filename
        if not path.is_file():
            raise ValueError(f"missing adapter agent definition: {path}")
        sources[f"agents/{filename}"] = (
            path.read_bytes()
            .replace(ADAPTER_ROOT_PLACEHOLDER.encode("utf-8"), str(adapter_root).encode("utf-8"))
            .replace(SCM_TOOLS_PLACEHOLDER.encode("utf-8"), write_suffix)
            .replace(SCM_READ_TOOLS_PLACEHOLDER.encode("utf-8"), read_suffix)
        )
    skill = adapter_root / "skills" / SKILL_NAME / "SKILL.md"
    if not skill.is_file():
        raise ValueError(f"missing adapter skill: {skill}")
    sources[f"skills/{SKILL_NAME}/SKILL.md"] = skill.read_bytes().replace(
        ADAPTER_ROOT_PLACEHOLDER.encode("utf-8"), str(adapter_root).encode("utf-8"),
    )
    return sources


def run(args: argparse.Namespace, operation: str) -> int:
    try:
        base, config_path, record_path = _paths(args)
        raw_receipt = read_file(record_path)
        record = load_receipt(raw_receipt, record_path)
        if not record and operation in ("verify", "repair", "uninstall"):
            if operation == "uninstall":
                print(f"No managed MCRT Claude review adapter install found at {record_path}")
                return 0
            raise ValueError(f"no install record at {record_path}; run install first")

        raw = read_file(config_path)
        contents = read_text(raw)
        data = read_object(contents, str(config_path))
        config = _config_record(record, data, raw is not None)
        options = _options(args, record, config)
        adapter = _adapter_root()
        desired = config["entries"] if operation in ("verify", "uninstall") else _desired(adapter, options["matcher"], args.python_executable)
        if operation == "verify" and set(desired) != set(HOOK_EVENTS):
            raise ValueError("install record lacks one or more required hook events; run install")
        edit = json_hook_edit(contents, data, HOOK_EVENTS, SCRIPT, config["entries"], desired,
                              operation, config["layout"], neighbors=config.get("neighbors"), split_matcher=True)

        sources = _load_sources(adapter, options["scm_tool"], options["scm_read_tool"])
        legacy_tools = record.get("legacy_tools", bool(record and "options" not in record)) and not (
            args.scm_tool or args.scm_read_tool
        )
        recorded = recorded_files(record, MANAGED_FILES)
        if operation == "verify" and "agents/mcrt-review-orchestrator.md" not in recorded:
            raise ValueError("installed adapter lacks the isolated orchestrator; run repair")
        files, hashes = plan_files(
            base, MANAGED_FILES, sources, recorded, operation,
            keep_legacy=SCM_AGENT_FILES if legacy_tools else frozenset(),
        )
        keep = operation != "uninstall" or config["existed"] or bool(read_object(edit.after, str(config_path)))
        receipt = {
            "schema_version": 2, "adapter_root": str(adapter), "file_hashes": hashes, "options": options,
            "config": {**config, "entries": desired, "neighbors": edit.neighbors}, "legacy_tools": legacy_tools,
        }
        if args.dry_run:
            print(json_text({"action": operation, "config": str(config_path), "config_action": edit.action,
                             "files": sorted(sources), "scm_tools": options["scm_tool"],
                             "scm_read_tools": options["scm_read_tool"]}), end="")
            return 0
        if operation != "verify":
            apply((*files, config_file(config_path, raw, edit.after, keep=keep),
                   receipt_edit(record_path, raw_receipt, receipt, operation)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Blocked: {error}", file=sys.stderr)
        return 2
    print(f"MCRT Claude adapter {operation} complete in {base}")
    if operation != "uninstall":
        print("Review the registered guard with Claude Code /hooks and accept workspace trust in Claude Code.")
    return 0


def install(args: argparse.Namespace) -> int:
    return run(args, "install")


def uninstall(args: argparse.Namespace) -> int:
    return run(args, "uninstall")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("user", "project"), default="user")
    parser.add_argument("--project", help="Project root for --scope project (defaults to cwd)")
    parser.add_argument("--python-executable", default="python3.12", help="Interpreter for the project review hook.")
    parser.add_argument("--claude-home", help=argparse.SUPPRESS)
    parser.add_argument(
        "--scm-tool", action="append", default=None, metavar="TOOL",
        help="MCP tool the poster may call to write pull-request comments. Repeatable. "
             "Omit for CLI-based providers, which post through Bash.",
    )
    parser.add_argument(
        "--scm-read-tool", action="append", default=None, metavar="TOOL",
        help="Read-only MCP tool the discovery and validator workers may call to inspect pull "
             "requests and work items. Repeatable. Without it those workers can verify only "
             "capabilities reachable through the shell, and will report MCP-based ones as "
             "unverified rather than guessing.",
    )
    parser.add_argument(
        "--matcher", default=None,
        help="PreToolUse matcher for the poster guard. The hook self-filters, so a broader "
             "matcher is safe but costs a process spawn per matched call.",
    )
    operation_flags(parser)
    return parser.parse_args()

def main() -> None:
    args = parse_args()
    if args.scope == "user" and args.project:
        print("--project is only valid with --scope project", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(run(args, args.operation))


if __name__ == "__main__":
    main()
