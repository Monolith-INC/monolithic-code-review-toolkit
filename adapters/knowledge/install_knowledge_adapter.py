#!/usr/bin/env python3.12
"""Manage the project knowledge MCP registration for Claude Code or Codex."""

from __future__ import annotations

import argparse
import sys
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.knowledge.knowledge_store import file_lock
from core.install_config import (
    ConfigEdit, apply, config_file, edit_json, entry_value, json_text, load_receipt,
    object_value, operation_flags, read_file, read_object, read_text, receipt_edit, without,
)
from core.install_toml import parse, replace_table, sections, toml_string

SERVER_NAME = "mcrt-knowledge"
RECORD_NAME = "mcrt-knowledge-adapter-install.json"
SOURCES_RELATIVE = Path(".monolithic-code-review/sources.json")
LOCK_RELATIVE = SOURCES_RELATIVE.with_name(".mcrt-knowledge-registration.lock")
DEFAULT_KNOWLEDGE_ROOT = ".monolithic-code-review/knowledge"
ROOT_ENV = "MCRT_KNOWLEDGE_ROOT"

SCRIPT = "mcrt_knowledge_mcp.py"


def _adapter_root() -> Path:
    return Path(__file__).resolve().parent


def _project(args: argparse.Namespace) -> Path:
    return Path(args.project or Path.cwd()).expanduser().resolve()


def resolve_knowledge_root(project: Path, override: str | None) -> tuple[Path, str]:
    """Prefer what `review-setup` recorded; fall back to the documented default.

    Returns the root and where it came from, so the installer can say which it used
    rather than leaving the operator to guess.
    """
    if override:
        return Path(override).expanduser().resolve(), "--knowledge-root"

    sources = project / SOURCES_RELATIVE
    if sources.is_file():
        data = read_object(sources.read_text(encoding="utf-8"), str(sources))
        knowledge = object_value(data.get("knowledge") or {}, "knowledge")
        recorded = knowledge.get("root")
        if recorded:
            root = Path(recorded)
            return (root if root.is_absolute() else project / root).resolve(), str(SOURCES_RELATIVE)
        if "knowledge" in data:
            raise ValueError(
                f"{sources} records knowledge.root as null: run review-setup and choose a store, "
                f"or pass --knowledge-root explicitly"
            )
    return (project / DEFAULT_KNOWLEDGE_ROOT).resolve(), "default"


def server_entry(adapter_root: Path, knowledge_root: Path) -> dict:
    return {
        "command": "python3.12",
        "args": [str(adapter_root / SCRIPT)],
        "env": {ROOT_ENV: str(knowledge_root)},
    }


def _config_paths(project: Path, host: str) -> tuple[Path, Path]:
    if host == "codex":
        base = project / ".codex"
        return base / "config.toml", base / RECORD_NAME
    return project / ".mcp.json", project / ".claude" / RECORD_NAME


def _server_document(contents: str, host: str) -> tuple[dict, str, dict]:
    document = parse(contents) if host == "codex" else read_object(contents, ".mcp.json")
    key = "mcp_servers" if host == "codex" else "mcpServers"
    return document, key, object_value(document.get(key, {}), key)


def _entry(servers: dict) -> dict | None:
    return object_value(servers[SERVER_NAME], SERVER_NAME) if SERVER_NAME in servers else None


def _reject_aliases(servers: dict, path: Path) -> None:
    def alias(name: str, entry: object) -> bool:
        command = entry.get("command") if isinstance(entry, dict) else None
        args = entry.get("args") if isinstance(entry, dict) else None
        invocation = (command, *args) if isinstance(args, list) else (command,)
        return name != SERVER_NAME and any(
            isinstance(arg, str) and Path(arg).name == SCRIPT for arg in invocation
        )

    if any(alias(name, entry) for name, entry in servers.items()):
        raise ValueError(f"the knowledge server already has another name in {path}")


def _toml_server(entry: dict) -> str:
    return (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"command = {toml_string(entry['command'])}\n"
        f"args = [{', '.join(map(toml_string, entry['args']))}]\n"
        f"env = {{ {ROOT_ENV} = {toml_string(entry['env'][ROOT_ENV])} }}\n"
    )


def _plan(
    contents: str, host: str, previous: dict | None, desired: dict | None, operation: str, *, keep_registry: bool,
) -> ConfigEdit:
    data, key, servers = _server_document(contents, host)
    existing = _entry(servers)
    updated = entry_value(existing, previous, desired, operation, f"{key}.{SERVER_NAME}")
    if updated == existing:
        if host == "codex" and existing is not None:
            # Check that the exact match can also be removed before claiming it.
            replace_table(contents, key, SERVER_NAME, None, _toml_server, keep_parent=keep_registry)
        return ConfigEdit("none", contents, contents)
    action = "remove" if updated is None else ("replace" if existing is not None else "append")
    if host == "codex":
        return ConfigEdit(action, contents, replace_table(
            contents, key, SERVER_NAME, updated, _toml_server, keep_parent=keep_registry,
        ))
    registered = without(servers, SERVER_NAME) if updated is None else {**servers, SERVER_NAME: updated}
    result = {**data, key: registered} if registered or keep_registry else without(data, key)
    return edit_json(contents, data, result, action)


def _read_record(raw: bytes | None, path: Path, config_path: Path, host: str) -> dict:
    record = load_receipt(raw, path)
    if not record:
        return {}
    if record.get("host", "claude") != host or record.get("config_path") != str(config_path):
        raise ValueError(f"install record belongs to another project or host: {path}")
    if record.get("schema_version") == 2:
        return record
    return {
        **record,
        "entry": server_entry(Path(record["adapter_root"]), Path(record["knowledge_root"])),
        "keep_registry": False,
    }


def _check_alternate(project: Path, host: str) -> None:
    alternate = "claude" if host == "codex" else "codex"
    path, receipt = _config_paths(project, alternate)
    _, _, servers = _server_document(read_text(read_file(path)), alternate)
    if SERVER_NAME in servers or read_file(receipt) is not None:
        raise ValueError(f"knowledge is registered for {alternate} at {path}; uninstall that registration first")
    _reject_aliases(servers, path)


def run(args: argparse.Namespace) -> int:
    try:
        project = _project(args)
        lock = nullcontext() if args.dry_run or args.operation == "verify" else file_lock(project / LOCK_RELATIVE)
        with lock:
            return _register(args, project)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Blocked: {error}", file=sys.stderr)
        return 2


def _register(args: argparse.Namespace, project: Path) -> int:
    for directory in (project / ".codex", project / ".claude"):
        if directory.is_symlink():
            raise ValueError(f"project settings directory is a symlink: {directory}")
    host, operation = args.host, args.operation
    config_path, record_path = _config_paths(project, host)
    raw_record = read_file(record_path)
    record = _read_record(raw_record, record_path, config_path, host)
    if not record and operation in ("verify", "repair", "uninstall"):
        if operation == "uninstall":
            print(f"No managed {host} knowledge install found at {record_path}")
            return 0
        raise ValueError(f"no install record at {record_path}; run install first")

    raw = read_file(config_path)
    contents = read_text(raw)
    data, key, servers = _server_document(contents, host)
    if operation != "uninstall":
        _check_alternate(project, host)
    _reject_aliases(servers, config_path)
    if operation in ("verify", "uninstall", "repair") and args.knowledge_root is None:
        knowledge_root, origin = Path(record["knowledge_root"]), record["knowledge_root_source"]
    else:
        knowledge_root, origin = resolve_knowledge_root(project, args.knowledge_root)
    desired = record["entry"] if operation in ("verify", "uninstall") else server_entry(_adapter_root(), knowledge_root)
    if host == "codex":
        had_registry = any(part.keys == (key,) for part in sections(contents.splitlines(keepends=True)))
    else:
        had_registry = key in data
    keep_registry = record.get("keep_registry", had_registry)
    edit = _plan(contents, host, record.get("entry"), desired, operation, keep_registry=keep_registry)
    updated = {
        "schema_version": 2, "host": host, "adapter_root": str(_adapter_root()), "config_path": str(config_path),
        "knowledge_root": str(knowledge_root), "knowledge_root_source": origin, "entry": desired,
        "keep_registry": keep_registry,
    }
    if args.dry_run:
        print(json_text({"action": operation, "host": host, "config": str(config_path), "config_action": edit.action,
                         "knowledge_root": str(knowledge_root), "knowledge_root_source": origin,
                         "server": SERVER_NAME}), end="")
        return 0
    if operation != "verify":
        changes = (config_file(config_path, raw, edit.after),) if edit.action != "none" else ()
        apply((*changes, receipt_edit(record_path, raw_record, updated, operation)))

    print(f"{SERVER_NAME}: {operation} complete in {config_path} ({edit.action})")
    if operation != "uninstall":
        print(f"Knowledge root: {knowledge_root} (from {origin})")
        if not knowledge_root.is_dir():
            print("The store directory is absent. Run discover-project-knowledge to build it.")
        print("Confirm connection in the host after completing its workspace and MCP trust prompts.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", help="Repository root. Defaults to the working directory.")
    parser.add_argument("--host", choices=("claude", "codex"), default="claude",
                        help="Use .mcp.json (claude, default) or .codex/config.toml (codex).")
    parser.add_argument("--knowledge-root", help="Store root override. Defaults to knowledge.root in sources.json.")
    operation_flags(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
