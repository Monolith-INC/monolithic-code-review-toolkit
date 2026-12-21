"""Surgical TOML edits with a semantic check against the complete document."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass

from core.install_config import same_value, without


@dataclass(frozen=True)
class Section:
    keys: tuple[str, ...]
    array: bool
    start: int
    end: int


def toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def parse(contents: str) -> dict:
    return tomllib.loads(contents)


def append_section(contents: str, body: str) -> str:
    newline = "\r\n" if "\r\n" in contents else "\n"
    separator = newline if contents and not contents.endswith("\n") else ""
    return contents + separator + body.replace("\n", newline)


def _header(line: str) -> tuple[tuple[str, ...], bool] | None:
    stripped = line.lstrip()
    if not stripped.startswith("["):
        return None
    try:
        header = parse(stripped + "\nmcrt_installer_probe = true\n")
    except ValueError:
        return None

    def descend(data: dict) -> tuple[str, ...]:
        key, = data
        value = data[key]
        return () if key == "mcrt_installer_probe" else (key, *descend(value[0] if isinstance(value, list) else value))

    return descend(header), stripped.startswith("[[")


def sections(lines: list[str]) -> tuple[Section, ...]:
    headers = tuple((index, header) for index, line in enumerate(lines) if (header := _header(line)))
    ends = tuple(index for index, _ in headers[1:]) + (len(lines),)
    return tuple(
        Section(keys, array, start, end)
        for (start, (keys, array)), end in zip(headers, ends)
    )


def replace_span(lines: list[str], start: int, end: int, replacement: str = "") -> str:
    return "".join((*lines[:start], replacement, *lines[end:]))


def semantic_result(contents: str, expected: dict, label: str) -> str:
    if not same_value(parse(contents), expected):
        raise ValueError(f"cannot safely edit {label} in this TOML layout")
    return contents


def strip_section(lines: list[str], start: int, end: int) -> str:
    return replace_span(lines, start, end, "".join(line for line in lines[start:end] if line.lstrip().startswith("#")))


def replace_table(contents: str, parent: str, key: str, desired: dict | None, render, *, keep_parent: bool) -> str:
    data = parse(contents)
    tables = data.get(parent, {})
    if not isinstance(tables, dict):
        raise ValueError(f"{parent} must be a table")
    updated = without(tables, key) if desired is None else {**tables, key: desired}
    expected = {**data, parent: updated} if updated or keep_parent else without(data, parent)
    if key not in tables:
        return contents if desired is None else semantic_result(
            append_section(contents, render(desired)), expected, f"{parent}.{key}",
        )

    lines = contents.splitlines(keepends=True)
    matches = tuple(section for section in sections(lines) if section.keys[:2] == (parent, key))
    if not matches:
        raise ValueError(f"cannot safely edit {parent}.{key} in this TOML layout")
    stripped = "".join(
        line for index, line in enumerate(lines)
        if line.lstrip().startswith("#") or not any(part.start <= index < part.end for part in matches)
    )
    if desired is not None:
        stripped = append_section(stripped, render(desired))
    elif not updated and not keep_parent and parent in parse(stripped):
        stripped = "".join(
            line for index, line in enumerate(stripped.splitlines(keepends=True))
            if _header(line) != ((parent,), False)
        )
    if keep_parent and not updated and parent not in parse(stripped):
        stripped = append_section(stripped, f"[{parent}]\n")
    return semantic_result(stripped, expected, f"{parent}.{key}")


_DEPTH = re.compile(r"^(\s*(?:agents\s*\.\s*)?(?:max_depth|\"max_depth\"|'max_depth')\s*=\s*)([^#\r\n]+?)([ \t]*(?:#.*?)?)(\r?\n)?$")


def depth_value(data: dict) -> int | None:
    agents = data.get("agents", {})
    depth = agents.get("max_depth") if isinstance(agents, dict) else None
    if not isinstance(agents, dict) or (depth is not None and (type(depth) is not int or depth < 0)):
        raise ValueError("agents.max_depth must be a non-negative integer")
    return depth


def replace_depth(contents: str, depth: int | None, *, keep_agents: bool) -> str:
    data = parse(contents)
    current = depth_value(data)
    if current == depth:
        return contents
    agents = data.get("agents", {})
    updated = without(agents, "max_depth") if depth is None else {**agents, "max_depth": depth}
    expected = {**data, "agents": updated} if updated or keep_agents else without(data, "agents")
    lines = contents.splitlines(keepends=True)
    parts = sections(lines)
    tables = tuple(part for part in parts if part.keys == ("agents",) and not part.array)
    if current is None:
        if tables:
            start = tables[0].start + 1
            newline = "\r\n" if "\r\n" in contents else "\n"
            prefix = "" if lines[start - 1].endswith("\n") else newline
            candidate = replace_span(lines, start, start, f"{prefix}max_depth = {depth}{newline}")
        else:
            candidate = append_section(contents, f"[agents]\nmax_depth = {depth}\n")
        return semantic_result(candidate, expected, "agents.max_depth")

    def candidates():
        for index, line in enumerate(lines):
            match = _DEPTH.match(line)
            if not match:
                continue
            prefix, _, trailing, newline = match.groups()
            replacement = (trailing.lstrip() + (newline or "")) if depth is None and "#" in trailing else ""
            if depth is not None:
                replacement = f"{prefix}{depth}{trailing}{newline or ''}"
            candidate = replace_span(lines, index, index + 1, replacement)
            if not (updated or keep_agents) and tables:
                candidate_lines = candidate.splitlines(keepends=True)
                candidate = replace_span(candidate_lines, tables[0].start, tables[0].start + 1)
            yield candidate

    for candidate in candidates():
        try:
            if same_value(parse(candidate), expected):
                return candidate
        except ValueError:
            continue
    raise ValueError("cannot safely edit agents.max_depth in this TOML layout")
