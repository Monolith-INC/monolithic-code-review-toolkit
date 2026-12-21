"""Ownership and edits for one command handler per host hook event."""

from __future__ import annotations

import json
import re

from core.install_config import edit_json, entry_value, object_value, without
from core.install_toml import append_section, parse, sections, semantic_result, strip_section, toml_string


def hook_entry(command: str, matcher: str) -> dict:
    return {"matcher": matcher, "handler": {"type": "command", "command": command, "timeout": 5}}


def hook_layout(data: dict) -> dict:
    hooks = object_value(data.get("hooks", {}), "hooks")
    return {
        "keep_hooks": "hooks" in data and not hooks,
        "keep_events": sorted(event for event, groups in hooks.items() if groups == []),
    }


def _uses_script(handler: dict, script: str) -> bool:
    command = handler.get("command")
    return isinstance(command, str) and re.search(
        rf"(?<![\w.-]){re.escape(script)}(?![\w.-])", command,
    ) is not None


def _groups(data: dict, event: str) -> list:
    groups = object_value(data.get("hooks", {}), "hooks").get(event, [])
    if not isinstance(groups, list):
        raise ValueError(f"hooks.{event} must be a list")
    return groups


def _handlers(group: object, event: str) -> list[dict]:
    handlers = object_value(group, f"hooks.{event} group").get("hooks")
    if not isinstance(handlers, list):
        raise ValueError(f"handlers for hooks.{event} must be a list")
    return [object_value(handler, f"hooks.{event} handler") for handler in handlers]


def hook_locations(data: dict, event: str, script: str) -> tuple[tuple[int, int, dict], ...]:
    return tuple(
        (group_index, handler_index, {"matcher": group.get("matcher"), "handler": handler})
        for group_index, group in enumerate(_groups(data, event))
        for handler_index, handler in enumerate(_handlers(group, event))
        if _uses_script(handler, script)
    )


def snapshot(data: dict, events: tuple[str, ...], script: str) -> dict:
    def read_entry(event: str) -> dict | None:
        locations = hook_locations(data, event, script)
        if len(locations) > 1:
            raise ValueError(f"duplicate {script} handlers in {event}")
        return locations[0][2] if locations else None

    return {event: entry for event in events if (entry := read_entry(event)) is not None}


def _with_groups(data: dict, event: str, groups: list, layout: dict) -> dict:
    hooks = data.get("hooks", {})
    updated = {**hooks, event: groups} if groups or event in layout["keep_events"] else without(hooks, event)
    return {**data, "hooks": updated} if updated or layout["keep_hooks"] else without(data, "hooks")


def _plan_event(
    data: dict, event: str, script: str, previous: dict, desired: dict, operation: str, layout: dict,
) -> tuple[dict, tuple[int, int, dict] | None, dict | None]:
    locations = hook_locations(data, event, script)
    if len(locations) > 1:
        raise ValueError(f"duplicate {script} handlers in {event}")
    location = locations[0] if locations else None
    current = location[2] if location else None
    updated = entry_value(current, previous.get(event), desired.get(event), operation, f"hooks.{event} ({script})")
    if updated == current:
        return data, None, None
    groups = _groups(data, event)
    if location:
        group_index, handler_index, _ = location
        group = groups[group_index]
        handlers = group["hooks"][:handler_index] + group["hooks"][handler_index + 1:]
        retained = [{**group, "hooks": handlers}] if handlers or group.keys() - {"matcher", "hooks"} else []
        groups = groups[:group_index] + retained + groups[group_index + 1:]
    if updated:
        groups = groups + [{"matcher": updated["matcher"], "hooks": [updated["handler"]]}]
    return _with_groups(data, event, groups, layout), location, updated


def json_hook_edit(
    contents: str, data: dict, events: tuple[str, ...], script: str, previous: dict, desired: dict,
    operation: str, layout: dict,
):
    after = data
    for event in events:
        after, _, _ = _plan_event(after, event, script, previous, desired, operation, layout)
    action = "remove" if operation == "uninstall" else ("replace" if previous else "append")
    return edit_json(contents, data, after, action)


def _toml_hook(event: str, entry: dict) -> str:
    fields = "".join(
        f"{key} = {toml_string(value) if isinstance(value, str) else json.dumps(value)}\n"
        for key, value in entry["handler"].items()
    )
    return (
        f"[[hooks.{event}]]\nmatcher = {toml_string(entry['matcher'])}\n"
        f"[[hooks.{event}.hooks]]\n{fields}"
    )


def _strip_inline(contents: str, data: dict, event: str, location: tuple[int, int, dict]) -> str:
    group_index, handler_index, _ = location
    group = _groups(data, event)[group_index]
    lines = contents.splitlines(keepends=True)
    parts = sections(lines)
    groups = tuple(part for part in parts if part.array and part.keys == ("hooks", event))
    if len(groups) != len(_groups(data, event)):
        raise ValueError(f"cannot safely edit {event} in this TOML hook layout")
    start = groups[group_index].start
    children = tuple(
        part for part in parts
        if part.keys[:2] == ("hooks", event) and part.start > start
        and (group_index + 1 == len(groups) or part.start < groups[group_index + 1].start)
    )
    if len(group["hooks"]) == 1 and not group.keys() - {"matcher", "hooks"}:
        owned = (groups[group_index], *children)
        return "".join(
            line for index, line in enumerate(lines)
            if line.lstrip().startswith("#") or not any(part.start <= index < part.end for part in owned)
        )
    handlers = tuple(part for part in children if part.array and part.keys == ("hooks", event, "hooks"))
    if len(handlers) != len(group["hooks"]):
        raise ValueError(f"cannot safely edit {event} in this TOML hook layout")
    part = handlers[handler_index]
    return strip_section(lines, part.start, part.end)


def inline_hook_edit(
    contents: str, events: tuple[str, ...], script: str, previous: dict, desired: dict,
    operation: str, layout: dict,
) -> str:
    for event in events:
        data = parse(contents)
        expected, location, updated = _plan_event(data, event, script, previous, desired, operation, layout)
        candidate = _strip_inline(contents, data, event, location) if location else contents
        if updated:
            candidate = append_section(candidate, _toml_hook(event, updated))
        contents = semantic_result(candidate, expected, f"hooks.{event}")
    return contents
