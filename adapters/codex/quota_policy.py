"""Project-owned quota choice; native installer and guard share this contract."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from core.install_config import FileEdit, config_file, json_text, read_file, read_object, read_text
from core.review_harness.contracts import validate_quota_used_threshold

KEY = "quota_used_threshold"
REQUIRED = "Choose the project's quota_used_threshold (0–100) during Codex review setup."


def _source(workspace: Path) -> tuple[Path, bytes | None, dict]:
    if not workspace.is_absolute() or not workspace.is_dir():
        raise ValueError("workspace must be an absolute existing project directory")
    folder = workspace / ".monolithic-code-review"
    if folder.is_symlink():
        raise ValueError(f"project review settings directory is a symlink: {folder}")
    path = folder / "sources.json"
    raw = read_file(path)
    return path, raw, read_object(read_text(raw), str(path))


def quota_status(workspace: Path) -> dict:
    _, _, document = _source(workspace)
    return {"status": "required"} if KEY not in document else {
        "status": "configured", KEY: validate_quota_used_threshold(document[KEY])
    }


def quota_threshold(workspace: Any) -> float:
    if not isinstance(workspace, str) or not Path(workspace).is_absolute():
        raise ValueError("workspace must be an absolute path")
    status = quota_status(Path(workspace))
    if status["status"] != "configured":
        raise ValueError(REQUIRED)
    return status[KEY]


def plan_quota(workspace: Path, explicit: float | None, *, interactive: bool, install: bool) -> FileEdit:
    path, raw, document = _source(workspace)
    # Preserve a prior valid user choice; a conflicting install argument is not a settings-change operation.
    previous = validate_quota_used_threshold(document[KEY]) if KEY in document else None
    if explicit is not None and not install:
        raise ValueError("--quota-used-threshold is only supported with project install")
    if previous is not None:
        if explicit is not None and validate_quota_used_threshold(explicit) != previous:
            raise ValueError("The saved quota choice differs; preserve it and change it explicitly through review setup")
        selected = previous
    elif explicit is not None:
        selected = validate_quota_used_threshold(explicit)
    elif interactive and install:
        try:
            selected = validate_quota_used_threshold(float(input(
                "Pause Codex review at what percentage of seven-day quota used (0–100)? "
            )))
        except (EOFError, ValueError) as error:
            raise ValueError(REQUIRED) from error
    else:
        raise ValueError(REQUIRED + " Pass --quota-used-threshold explicitly or run the review-setup skill.")
    if previous == selected:
        return FileEdit(path, raw, raw)
    return config_file(path, raw, json_text({**document, KEY: selected}))
