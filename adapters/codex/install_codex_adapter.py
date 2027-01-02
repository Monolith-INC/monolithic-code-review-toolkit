#!/usr/bin/env python3.12
"""Install, verify, repair, or uninstall the MCRT Codex review adapter."""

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
    ConfigEdit, FileEdit, apply, config_file, json_text, load_receipt, object_value, operation_flags, read_file,
    read_object, read_text, receipt_edit,
)
from core.install_hooks import hook_entry, hook_layout, hook_neighbors, inline_hook_edit, json_hook_edit, snapshot
from core.install_review import plan_files, recorded_files
from core.install_toml import depth_value, parse, replace_depth
from adapters.codex.quota_policy import plan_quota, quota_status

AGENT_FILENAMES = (
    "mcrt_review_orchestrator.toml",
    "mcrt_review_discovery.toml",
    "mcrt_review_validator.toml",
    "mcrt_review_adversarial.toml",
    "mcrt_review_poster.toml",
)
SKILL_NAME = "mcrt-review"
REQUIRED_DEPTH = 2
RECORD_NAME = "mcrt-codex-review-adapter-install.json"
# The hook is only interested in shell commands and comment/thread writes. A ".*"
# matcher would spawn an interpreter that imports the core package and revalidates
# the binding document on every Read, Edit and Grep — twice per tool call.
HOOK_MATCHER = r"^Bash$|.*comment.*|.*pull_request.*|.*review_thread.*"
SCRIPT = "mcrt_review_hook.py"
HOOK_EVENTS = ("PreToolUse", "PostToolUse")
MANAGED_FILES = (*(f"agents/{name}" for name in AGENT_FILENAMES), f"skills/{SKILL_NAME}/SKILL.md")


def _adapter_root() -> Path:
    return Path(__file__).resolve().parent


def _paths(args: argparse.Namespace) -> tuple[Path, Path, Path, Path]:
    if args.scope == "user":
        base = Path(args.codex_home or os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    else:
        base = Path(args.project or Path.cwd()).expanduser().resolve() / ".codex"
        if base.is_symlink():
            raise ValueError(f"project settings directory is a symlink: {base}")
    return base, base / "config.toml", base / "hooks.json", base / RECORD_NAME


def hook_command(adapter_root: Path, python: str = "python3.12") -> str:
    return f"{shlex.quote(python)} {shlex.quote(str(adapter_root / SCRIPT))}"


def _desired(adapter_root: Path, python: str = "python3.12") -> dict:
    return dict.fromkeys(HOOK_EVENTS, hook_entry(hook_command(adapter_root, python), HOOK_MATCHER))


def plan_config_edit(contents: str, adapter_root: Path | None = None) -> ConfigEdit:
    data = parse(contents)
    depth = depth_value(data)
    with_depth = replace_depth(contents, REQUIRED_DEPTH, keep_agents=True) if (depth or 0) < REQUIRED_DEPTH else contents
    after = inline_hook_edit(with_depth, HOOK_EVENTS, SCRIPT, {}, _desired(adapter_root or _adapter_root()),
                             "install", hook_layout(data)).after
    action = "none" if after == contents else ("append" if depth is None else "replace")
    return ConfigEdit(action, contents, after)


def _config_record(record: dict, inline: dict, raw: bytes | None) -> dict:
    if record.get("schema_version") == 2:
        return record["config"]
    legacy = record.get("config_edit", {})
    before = parse(legacy["before"]) if legacy else inline
    after = parse(legacy["after"]) if legacy else before
    old_depth, installed_depth = depth_value(before), depth_value(after)
    return {
        "representation": "toml",
        "entries": snapshot(after, HOOK_EVENTS, SCRIPT) if legacy else {},
        "neighbors": hook_neighbors(after, HOOK_EVENTS, SCRIPT) if legacy else {},
        "layout": hook_layout(before),
        "toml_existed": record.get("config_existed", raw is not None),
        "json_existed": False,
        "depth": None if old_depth == installed_depth else {
            "before": old_depth, "after": installed_depth, "keep_agents": "agents" in before,
        },
    }


def _plan_depth(contents: str, previous: dict | None, operation: str) -> tuple[str, dict | None]:
    data = parse(contents)
    current = depth_value(data)
    if previous and current is not None and current != previous["after"]:
        raise ValueError("agents.max_depth changed since installation")
    match operation:
        case "verify":
            if (current or 0) < REQUIRED_DEPTH:
                raise ValueError(f"agents.max_depth must be at least {REQUIRED_DEPTH}")
            return contents, previous
        case "uninstall":
            return (replace_depth(contents, previous["before"], keep_agents=previous["keep_agents"]), previous) if (
                previous and current is not None
            ) else (contents, previous)
        case _:
            if (current or 0) >= REQUIRED_DEPTH:
                return contents, previous
            owned = previous or {"before": current, "after": REQUIRED_DEPTH, "keep_agents": "agents" in data}
            return replace_depth(contents, REQUIRED_DEPTH, keep_agents=True), owned


def _has_inline_events(data: dict) -> bool:
    hooks = object_value(data.get("hooks", {}), "hooks")
    return any(groups for event, groups in hooks.items() if event != "state")


def _plan_hooks(
    toml: str, json_contents: str, json_exists: bool, config: dict, desired: dict, operation: str, *, recorded: bool,
) -> tuple[str, str, dict, tuple[str, ...]]:
    inline = parse(toml)
    doc = read_object(json_contents, "hooks.json")
    use_json = json_exists or (recorded and config["representation"] == "json")
    neighbors = config.get("neighbors", {})
    if operation == "verify" and set(desired) != set(HOOK_EVENTS):
        raise ValueError("install record lacks one or more required hook events; run install")
    if operation in ("verify", "uninstall"):
        representation = config["representation"]
        if operation == "verify" and use_json and _has_inline_events(inline):
            raise ValueError("both inline hooks and hooks.json are configured; run repair or resolve the overlap")
        other = inline if representation == "json" else doc
        if snapshot(other, HOOK_EVENTS, SCRIPT):
            raise ValueError("MCRT hooks are also registered in the other Codex representation")
        if representation == "toml":
            edit = inline_hook_edit(toml, HOOK_EVENTS, SCRIPT, config["entries"], desired, operation,
                                    config["layout"], neighbors=neighbors)
            return edit.after, json_contents, config, edit.shifted_events
        edit = json_hook_edit(json_contents, doc, HOOK_EVENTS, SCRIPT, config["entries"], desired,
                              operation, config["layout"], neighbors=neighbors)
        return toml, edit.after, config, edit.shifted_events

    if not use_json:
        layout = config["layout"] if recorded else hook_layout(inline)
        edit = inline_hook_edit(toml, HOOK_EVENTS, SCRIPT, config["entries"], desired, operation, layout,
                                neighbors=neighbors)
        return edit.after, json_contents, {
            **config, "layout": layout, "entries": desired, "neighbors": edit.neighbors,
        }, edit.shifted_events

    if _has_inline_events(inline):
        # Retire a legacy inline registration only when every inline hook is
        # proven owned. Existing JSON is the scope's preferred representation.
        inline_entries = snapshot(inline, HOOK_EVENTS, SCRIPT)
        previous = config["entries"] if config["representation"] == "toml" else {}
        if not recorded:
            previous = {event: entry for event, entry in inline_entries.items() if desired.get(event) == entry}
        if not inline_entries or snapshot(doc, HOOK_EVENTS, SCRIPT):
            raise ValueError("both inline hooks and hooks.json are configured; resolve the overlap")
        toml = inline_hook_edit(toml, HOOK_EVENTS, SCRIPT, previous, {}, "uninstall", config["layout"],
                                neighbors=neighbors).after
        if _has_inline_events(parse(toml)):
            raise ValueError("unrelated inline hooks coexist with hooks.json; choose one representation")

    prior_json = recorded and config["representation"] == "json"
    layout = config["layout"] if prior_json else hook_layout(doc)
    previous = config["entries"] if prior_json else {}
    edit = json_hook_edit(json_contents, doc, HOOK_EVENTS, SCRIPT, previous, desired, operation, layout,
                          neighbors=neighbors if prior_json else {})
    return toml, edit.after, {
        **config, "representation": "json", "layout": layout, "entries": desired,
        "neighbors": edit.neighbors,
        "json_existed": config["json_existed"] if prior_json else json_exists,
    }, edit.shifted_events


def _load_sources(adapter_root: Path) -> dict[str, bytes]:
    sources: dict[str, bytes] = {}
    placeholder = b"__MCRT_ADAPTER_ROOT__"
    root = str(adapter_root).encode("utf-8")
    for filename in AGENT_FILENAMES:
        path = adapter_root / "agents" / filename
        if not path.is_file():
            raise ValueError(f"missing adapter agent definition: {path}")
        contents = path.read_bytes()
        sources[f"agents/{filename}"] = contents.replace(placeholder, root)
    skill = adapter_root / "skills" / SKILL_NAME / "SKILL.md"
    if not skill.is_file():
        raise ValueError(f"missing adapter entry skill: {skill}")
    sources[f"skills/{SKILL_NAME}/SKILL.md"] = skill.read_bytes().replace(placeholder, root)
    return sources


def run(args: argparse.Namespace, operation: str) -> int:
    try:
        base, toml_path, json_path, record_path = _paths(args)
        if args.scope == "project" and operation != "uninstall":
            quota_edit = (plan_quota(base.parent, args.quota_used_threshold,
                                     interactive=sys.stdin.isatty() and not args.dry_run,
                                     install=operation == "install"),)
        else:
            quota_edit = ()
        raw_receipt = read_file(record_path)
        record = load_receipt(raw_receipt, record_path)
        if not record and operation in ("verify", "repair", "uninstall"):
            if operation == "uninstall":
                print(f"No managed MCRT Codex review adapter install found at {record_path}")
                return 0
            raise ValueError(f"no install record at {record_path}; run install first")

        raw_toml, raw_json = read_file(toml_path), read_file(json_path)
        toml, json_contents = read_text(raw_toml), read_text(raw_json)
        config = _config_record(record, parse(toml), raw_toml)
        desired = config["entries"] if operation in ("verify", "uninstall") else _desired(_adapter_root(), args.python_executable)
        with_depth, depth = _plan_depth(toml, config["depth"], operation)
        after_toml, after_json, installed, shifted_events = _plan_hooks(
            with_depth, json_contents, raw_json is not None, config, desired, operation, recorded=bool(record),
        )
        files, hashes = plan_files(
            base, MANAGED_FILES, _load_sources(_adapter_root()), recorded_files(record, MANAGED_FILES), operation,
        )
        receipt = {
            "schema_version": 2, "file_hashes": hashes,
            "agent_hashes": {name.removeprefix("agents/"): digest for name, digest in hashes.items() if name.startswith("agents/")},
            "config": {**installed, "depth": depth},
        }
        registration = json_path if installed["representation"] == "json" else toml_path
        if args.dry_run:
            config_changed = (after_toml, after_json) != (toml, json_contents)
            print(json_text({"action": operation, "agents_dir": str(base / "agents"),
                             "config_action": "update" if config_changed else "none",
                             "hooks_config": str(registration), "representation": installed["representation"],
                             "hook_re_review_events": shifted_events,
                             "quota_used_threshold": (read_object(read_text(quota_edit[0].after), "quota choice").get("quota_used_threshold") if quota_edit else None)}), end="")
            return 0
        if operation != "verify":
            keep_toml = operation != "uninstall" or config["toml_existed"] or bool(after_toml.strip())
            keep_json = after_json != json_contents and (
                operation != "uninstall" or config["json_existed"] or bool(read_object(after_json, str(json_path)))
            )
            json_edit = config_file(json_path, raw_json, after_json, keep=keep_json) if (
                after_json != json_contents
            ) else FileEdit(json_path, raw_json, raw_json)
            apply((*files, *quota_edit, config_file(toml_path, raw_toml, after_toml, keep=keep_toml),
                   json_edit, receipt_edit(record_path, raw_receipt, receipt, operation)))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Blocked: {error}", file=sys.stderr)
        return 2
    print(f"MCRT Codex adapter {operation} complete in {base}")
    if shifted_events:
        print(f"Hook positions changed in {', '.join(shifted_events)}. Re-review the remaining hooks in Codex with /hooks.",
              file=sys.stderr)
    if operation != "uninstall":
        print(f"Configuration uses {registration}. In Codex, trust this project if appropriate and review the hooks with /hooks.")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("user", "project"), default="user")
    parser.add_argument("--project", help="Project root for --scope project (defaults to cwd)")
    parser.add_argument("--codex-home", help=argparse.SUPPRESS)
    parser.add_argument("--quota-used-threshold", type=float, help="Project seven-day quota used percentage at which reviews pause (0–100)")
    parser.add_argument("--python-executable", default="python3.12", help="Interpreter for the project review hook.")
    parser.add_argument("--quota-status", action="store_true", help="Read the project quota choice without changing files")
    operation_flags(parser)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.scope == "user" and args.project:
        print("--project is only valid with --scope project", file=sys.stderr)
        raise SystemExit(2)
    if (args.quota_status or args.quota_used_threshold is not None) and args.scope != "project":
        print("Quota choice has project scope; use --scope project", file=sys.stderr)
        raise SystemExit(2)
    if args.quota_status:
        if args.operation != "install" or args.quota_used_threshold is not None:
            print("--quota-status is read-only and cannot be combined with an operation", file=sys.stderr)
            raise SystemExit(2)
        try:
            print(json_text(quota_status(_paths(args)[0].parent)), end="")
        except (OSError, ValueError, TypeError) as error:
            print(f"Blocked: {error}", file=sys.stderr)
            raise SystemExit(2)
        return
    if args.quota_used_threshold is not None and args.operation != "install":
        print("--quota-used-threshold is only supported with project install", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(run(args, args.operation))


if __name__ == "__main__":
    main()
