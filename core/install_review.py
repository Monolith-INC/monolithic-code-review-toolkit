"""Shared receipt and installed-file lifecycle for the review adapters."""

from __future__ import annotations

import hashlib
from pathlib import Path

from core.install_config import FileEdit, object_value, read_file


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_hashes(sources: dict[str, bytes]) -> dict[str, str]:
    return {name: sha256(data) for name, data in sources.items()}


def recorded_files(receipt: dict, allowed: tuple[str, ...]) -> dict:
    legacy = object_value(receipt.get("agent_hashes", {}), "agent_hashes")
    hashes = object_value(
        receipt.get("file_hashes", {f"agents/{name}": digest for name, digest in legacy.items()}),
        "file_hashes",
    )
    if any(name not in allowed or not isinstance(digest, str) for name, digest in hashes.items()):
        raise ValueError("install record names an unknown adapter file")
    if receipt and not hashes:
        raise ValueError("install record has no managed adapter files")
    return hashes


def plan_files(
    base: Path, allowed: tuple[str, ...], sources: dict[str, bytes], recorded: dict,
    operation: str, *, keep_legacy: frozenset[str] = frozenset(),
) -> tuple[tuple[FileEdit, ...], dict[str, str]]:
    def plan(name: str) -> FileEdit:
        target = base / name
        if any(parent.is_symlink() for parent in target.parents if parent != base and base in parent.parents):
            raise ValueError(f"adapter file has a symlinked parent: {target}")
        before = read_file(target)
        current = sha256(before) if before is not None else None
        previous = recorded.get(name)
        if operation in ("verify", "uninstall"):
            if (current is None and operation == "verify") or (current is not None and current != previous):
                raise ValueError(f"missing or changed managed adapter file: {target}")
            return FileEdit(target, before, before if operation == "verify" else None)

        desired = sources[name]
        if current is not None and current not in (previous, sha256(desired)):
            raise ValueError(f"refusing to overwrite a changed or unmanaged adapter file: {target}")
        if name in keep_legacy and previous and previous != sha256(desired):
            if before is None:
                raise ValueError(f"repeat the original adapter options to repair: {target}")
            desired = before
        return FileEdit(target, before, desired)

    names = tuple(recorded) if operation in ("verify", "uninstall") else allowed
    edits = tuple(plan(name) for name in names)
    return edits, {
        name: sha256(edit.after)
        for name, edit in zip(names, edits) if edit.after is not None
    }
