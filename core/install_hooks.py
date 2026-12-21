"""Ownership and edits for one command handler per host hook event."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from functools import reduce

from core.install_config import ConfigEdit, edit_json, entry_value, object_value, same_value, without
from core.install_review import sha256
from core.install_toml import append_section, parse, replace_span, sections, semantic_result, strip_section, toml_string


@dataclass(frozen=True)
class HookEdit(ConfigEdit):
    neighbors: dict
    shifted_events: tuple[str, ...]


@dataclass(frozen=True)
class EventEdit:
    data: dict
    location: tuple[int, int, dict] | None = None
    updated: dict | None = None
    shifted: bool = False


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


def _event_locations(data: dict, event: str) -> tuple[tuple[int, int, dict], ...]:
    return tuple(
        (group_index, handler_index, {"matcher": group.get("matcher"), "handler": handler})
        for group_index, group in enumerate(_groups(data, event))
        for handler_index, handler in enumerate(_handlers(group, event))
    )


def _location(data: dict, event: str, script: str) -> tuple[int, int, dict] | None:
    matches = tuple(part for part in _event_locations(data, event) if _uses_script(part[2]["handler"], script))
    if len(matches) > 1:
        raise ValueError(f"duplicate {script} handlers in {event}")
    return matches[0] if matches else None


def snapshot(data: dict, events: tuple[str, ...], script: str) -> dict:
    return {event: part[2] for event in events if (part := _location(data, event, script)) is not None}


def _neighbors(data: dict, event: str, script: str) -> Counter:
    # Store fingerprints only, since unrelated commands can contain credentials.
    return Counter(
        sha256(json.dumps(entry, sort_keys=True).encode())
        for _, _, entry in _event_locations(data, event)
        if not _uses_script(entry["handler"], script)
    )


def hook_neighbors(data: dict, events: tuple[str, ...], script: str) -> dict:
    return {event: dict(_neighbors(data, event, script)) for event in events}


def _with_groups(data: dict, event: str, groups: list, layout: dict) -> dict:
    hooks = data.get("hooks", {})
    updated = {**hooks, event: groups} if groups or event in layout["keep_events"] else without(hooks, event)
    return {**data, "hooks": updated} if updated or layout["keep_hooks"] else without(data, "hooks")


def _edit_group(group: dict, index: int, updated: dict | None, event: str) -> list[dict]:
    handlers = group["hooks"]
    if updated is not None:
        if group.get("matcher") != updated["matcher"] and len(handlers) > 1:
            raise ValueError(f"cannot change the managed matcher shared with other handlers in hooks.{event}")
        replacement = handlers[:index] + [updated["handler"]] + handlers[index + 1:]
        return [{**group, "matcher": updated["matcher"], "hooks": replacement}]
    remaining = handlers[:index] + handlers[index + 1:]
    return [{**group, "hooks": remaining}] if remaining or group.keys() - {"matcher", "hooks"} else []


def _matcher_group(entry: dict) -> dict:
    return {"matcher": entry["matcher"], "hooks": [entry["handler"]]}


def _plan_event(
    data: dict, event: str, script: str, previous: dict, desired: dict, operation: str, layout: dict, neighbors: dict,
    *, split_matcher: bool = False,
) -> EventEdit:
    location = _location(data, event, script)
    current = location[2] if location else None
    label = f"hooks.{event} ({script})"
    if current is None and event in previous and _neighbors(data, event, script) - Counter(neighbors.get(event, {})):
        raise ValueError(f"ambiguous managed entry in {label}; restore it or resolve the changed handlers before retrying")
    updated = entry_value(current, previous.get(event), desired.get(event), operation, label)
    if same_value(updated, current):
        return EventEdit(data)
    groups = _groups(data, event)
    if location is None:
        appended = groups + [_matcher_group(updated)]
        return EventEdit(_with_groups(data, event, appended, layout), updated=updated)

    group_index, handler_index, _ = location
    group = groups[group_index]
    split = (split_matcher and updated is not None
             and group.get("matcher") != updated["matcher"] and len(group["hooks"]) > 1)
    replacement = _edit_group(group, handler_index, None if split else updated, event)
    following = groups[group_index + 1:]
    shifted = (updated is None or split) and (
        handler_index + 1 < len(group["hooks"])
        or (not replacement and any(_handlers(sibling, event) for sibling in following))
    )
    changed = groups[:group_index] + replacement + following + ([_matcher_group(updated)] if split else [])
    return EventEdit(_with_groups(data, event, changed, layout), location, updated, shifted)


def json_hook_edit(
    contents: str, data: dict, events: tuple[str, ...], script: str, previous: dict, desired: dict,
    operation: str, layout: dict, *, neighbors: dict | None = None, split_matcher: bool = False,
) -> HookEdit:
    def plan(state: tuple[dict, tuple[str, ...]], event: str) -> tuple[dict, tuple[str, ...]]:
        current, shifted = state
        edit = _plan_event(
            current, event, script, previous, desired, operation, layout, neighbors or {}, split_matcher=split_matcher,
        )
        return edit.data, (*shifted, event) if edit.shifted else shifted

    after, shifted = reduce(plan, events, (data, ()))
    action = "remove" if operation == "uninstall" else ("replace" if previous else "append")
    edit = edit_json(contents, data, after, action)
    return HookEdit(edit.action, edit.before, edit.after, hook_neighbors(after, events, script), shifted)


def _toml_handler(event: str, handler: dict) -> str:
    fields = "".join(
        f"{key} = {toml_string(value) if isinstance(value, str) else json.dumps(value)}\n"
        for key, value in handler.items()
    )
    return f"[[hooks.{event}.hooks]]\n{fields}"


def _toml_hook(event: str, entry: dict) -> str:
    return (
        f"[[hooks.{event}]]\nmatcher = {toml_string(entry['matcher'])}\n"
        + _toml_handler(event, entry["handler"])
    )


def _edit_inline(contents: str, data: dict, event: str, edit: EventEdit) -> str:
    if edit.location is None:
        return append_section(contents, _toml_hook(event, edit.updated)) if edit.updated else contents

    group_index, handler_index, previous = edit.location
    groups = _groups(data, event)
    group = groups[group_index]
    lines = contents.splitlines(keepends=True)
    parts = sections(lines)
    group_parts = tuple(part for part in parts if part.array and part.keys == ("hooks", event))
    if len(group_parts) != len(groups):
        raise ValueError(f"cannot safely edit {event} in this TOML hook layout")
    parent = group_parts[group_index]
    children = tuple(
        part for part in parts
        if part.keys[:2] == ("hooks", event) and part.start > parent.start
        and (group_index + 1 == len(groups) or part.start < group_parts[group_index + 1].start)
    )
    if edit.updated is None and len(group["hooks"]) == 1 and not group.keys() - {"matcher", "hooks"}:
        owned = (parent, *children)
        return "".join(
            line for index, line in enumerate(lines)
            if line.lstrip().startswith("#") or not any(part.start <= index < part.end for part in owned)
        )

    handlers = tuple(part for part in children if part.array and part.keys == ("hooks", event, "hooks"))
    if len(handlers) != len(group["hooks"]):
        raise ValueError(f"cannot safely edit {event} in this TOML hook layout")
    part = handlers[handler_index]
    if edit.updated is None:
        return strip_section(lines, part.start, part.end)
    newline = "\r\n" if "\r\n" in contents else "\n"
    rendered = _toml_handler(event, edit.updated["handler"]).replace("\n", newline)
    comments = "".join(line for line in lines[part.start:part.end] if line.lstrip().startswith("#"))
    candidate = replace_span(lines, part.start, part.end, rendered + comments)
    if edit.updated["matcher"] == previous["matcher"]:
        return candidate
    matcher = re.compile(r"""^(\s*(?:matcher|"matcher"|'matcher')\s*=).*$""")
    body = (
        matcher.sub(lambda found: f"{found[1]} {toml_string(edit.updated['matcher'])}", line.rstrip("\r\n"))
        + newline if matcher.match(line) else line
        for line in lines[parent.start:parent.end]
    )
    return replace_span(candidate.splitlines(keepends=True), parent.start, parent.end, "".join(body))


def inline_hook_edit(
    contents: str, events: tuple[str, ...], script: str, previous: dict, desired: dict,
    operation: str, layout: dict, *, neighbors: dict | None = None,
) -> HookEdit:
    def plan(state: tuple[str, tuple[str, ...]], event: str) -> tuple[str, tuple[str, ...]]:
        current, shifted = state
        data = parse(current)
        edit = _plan_event(data, event, script, previous, desired, operation, layout, neighbors or {})
        label = f"hooks.{event}"
        candidate = semantic_result(_edit_inline(current, data, event, edit), edit.data, label)
        if operation in ("install", "repair"):
            # An exact existing handler still needs a layout we can uninstall.
            removal = _plan_event(edit.data, event, script, desired, {}, "uninstall", layout, {})
            semantic_result(_edit_inline(candidate, edit.data, event, removal), removal.data, label)
        return candidate, (*shifted, event) if edit.shifted else shifted

    after, shifted = reduce(plan, events, (contents, ()))
    return HookEdit("none" if after == contents else operation, contents, after, hook_neighbors(parse(after), events, script), shifted)
