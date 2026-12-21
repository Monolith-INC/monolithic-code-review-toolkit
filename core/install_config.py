"""Configuration planning and file effects shared by the companion installers."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ConfigEdit:
    action: str
    before: str
    after: str


def read_file(path: Path) -> bytes | None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"expected an ordinary file: {path}")
    return path.read_bytes() if path.exists() else None


def read_object(contents: str, label: str) -> dict:
    def unique(items: list[tuple[str, object]]) -> dict:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError(f"{label} contains duplicate keys")
        return result

    data = json.loads(contents, object_pairs_hook=unique) if contents.strip() else {}
    return object_value(data, label)


def object_value(data: object, label: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be an object")
    return data


def json_text(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def without(data: dict, key: str) -> dict:
    return {name: value for name, value in data.items() if name != key}


def edit_json(contents: str, before: dict, after: dict, action: str) -> ConfigEdit:
    return ConfigEdit("none", contents, contents) if same_value(before, after) else ConfigEdit(action, contents, json_text(after))


def same_value(first: object, second: object) -> bool:
    """Compare configuration values without conflating booleans and numbers."""
    if type(first) is not type(second):
        return False
    match first, second:
        case dict(), dict():
            return first.keys() == second.keys() and all(same_value(first[key], second[key]) for key in first)
        case list(), list():
            return len(first) == len(second) and all(same_value(left, right) for left, right in zip(first, second))
        case _:
            return first == second


def entry_value(current, previous, desired, operation: str, label: str):
    """Reconcile one identifiable entry against the last verified receipt."""
    match operation:
        case "verify":
            if current is None or not same_value(current, desired):
                raise ValueError(f"missing or changed managed entry: {label}")
            return current
        case "uninstall":
            if current is not None and not same_value(current, previous):
                raise ValueError(f"changed managed entry: {label}")
            return None
        case "install" | "repair":
            if current is not None and not same_value(current, desired) and not same_value(current, previous):
                raise ValueError(f"conflicting entry: {label}")
            return desired
        case _:
            raise ValueError(f"unknown installer operation: {operation}")


def read_text(data: bytes | None) -> str:
    return "" if data is None else data.decode("utf-8")


@dataclass(frozen=True)
class FileEdit:
    path: Path
    before: bytes | None
    after: bytes | None

    def reversed(self) -> FileEdit:
        return FileEdit(self.path, self.after, self.before)


def config_file(path: Path, original: bytes | None, updated: str, *, keep: bool = True) -> FileEdit:
    return FileEdit(path, original, updated.encode("utf-8") if keep else None)


def _write_file(edit: FileEdit) -> None:
    if read_file(edit.path) != edit.before:
        raise ValueError(f"file changed while planning: {edit.path}")
    if edit.after is None:
        edit.path.unlink()
        return

    edit.path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=edit.path.parent, delete=False) as stage:
        staged = Path(stage.name)
        try:
            stage.write(edit.after)
            stage.close()
            if edit.before is not None:
                staged.chmod(stat.S_IMODE(edit.path.stat().st_mode))
            os.replace(staged, edit.path)
        finally:
            staged.unlink(missing_ok=True)


def apply(edits: Iterable[FileEdit]) -> None:
    """Commit a validated plan and roll back completed writes on a local failure."""
    changes = tuple(edit for edit in edits if edit.before != edit.after)
    for change in changes:
        if read_file(change.path) != change.before:
            raise ValueError(f"file changed while planning: {change.path}")
    applied = []
    try:
        for change in changes:
            _write_file(change)
            applied.append(change)
    except (OSError, ValueError) as error:
        try:
            for change in reversed(applied):
                _write_file(change.reversed())
        except (OSError, ValueError) as rollback:
            raise ValueError(f"{error}; rollback incomplete: {rollback}") from error
        raise


def operation_flags(parser) -> None:
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_const", const="verify", dest="operation",
                       help="Check the recorded installation without writing.")
    modes.add_argument("--repair", action="store_const", const="repair", dest="operation",
                       help="Restore missing managed resources and refresh the receipt.")
    modes.add_argument("--uninstall", action="store_const", const="uninstall", dest="operation",
                       help="Remove only verified managed resources.")
    parser.set_defaults(operation="install")
    parser.add_argument("--dry-run", action="store_true", help="Report the plan without writing.")


def load_receipt(raw: bytes | None, path: Path) -> dict:
    if raw is None:
        return {}
    receipt = read_object(read_text(raw), str(path))
    if receipt.get("schema_version", 1) not in (1, 2) or not receipt:
        raise ValueError(f"incompatible install record: {path}")
    return receipt


def receipt_edit(path: Path, before: bytes | None, data: dict, operation: str) -> FileEdit:
    match operation:
        case "uninstall":
            return FileEdit(path, before, None)
        case "verify":
            return FileEdit(path, before, before)
        case _:
            return FileEdit(path, before, json_text(data).encode("utf-8"))
