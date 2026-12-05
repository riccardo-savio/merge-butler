"""Driver-neutral view of a tool call, so the F6 policy reasons on one shape.

Each driver has a table: tool name -> function extracting the fields the policy
cares about. A name missing from the table is `known=False` and the policy
blocks it (fail closed): a new driver tool must be mapped here on purpose.
Claude's unmapped tools (WebSearch, TodoWrite, Task...) are the exception and
stay `kind="other"`, `known=True`, as they always were.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

HEALTHCHECK_TOOL = "__mr_autofix_healthcheck__"

ToolKind = Literal[
    "read", "write", "shell", "search", "list", "fetch", "mcp", "healthcheck", "other"
]


@dataclass(frozen=True, slots=True)
class ToolCall:
    driver: str  # "claude" | "pi"
    name: str  # original tool name, for audit and messages
    kind: ToolKind
    paths: tuple[str, ...] = ()  # every path the tool reads or writes
    command: str = ""  # shell
    pattern: str = ""  # glob/grep/find pattern
    url: str = ""  # fetch
    known: bool = True  # False: name not in the driver's table


_Extractor = Callable[[dict[str, Any]], dict[str, Any]]


def _str(tool_input: dict[str, Any], key: str) -> str:
    value = tool_input.get(key)
    return value if isinstance(value, str) else ""


def _paths(tool_input: dict[str, Any], *keys: str) -> tuple[str, ...]:
    return tuple(v for key in keys if (v := _str(tool_input, key)))


_UNICODE_SPACES = re.compile("[  -   　]")


def _pi_path(raw: str) -> str:
    """What Pi will actually touch: one leading `@` stripped, Unicode spaces -> " "
    (Pi's path-utils applies both before `~` expansion and cwd resolution)."""
    value = raw[1:] if raw.startswith("@") else raw
    return _UNICODE_SPACES.sub(" ", value)


def _kind(
    kind: ToolKind,
    *path_keys: str,
    pattern: str = "",
    clean: Callable[[str], str] = lambda p: p,
) -> _Extractor:
    def extract(tool_input: dict[str, Any]) -> dict[str, Any]:
        paths = tuple(clean(p) for p in _paths(tool_input, *path_keys))
        fields: dict[str, Any] = {"kind": kind, "paths": paths}
        if pattern:
            fields["pattern"] = _str(tool_input, pattern)
        return fields

    return extract


def _shell(tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "shell", "command": _str(tool_input, "command")}


def _fetch(tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "fetch", "url": _str(tool_input, "url")}


_CLAUDE: dict[str, _Extractor] = {
    "Bash": _shell,
    "Write": _kind("write", "file_path"),
    "Edit": _kind("write", "file_path"),
    "MultiEdit": _kind("write", "file_path"),
    "NotebookEdit": _kind("write", "notebook_path"),
    "Read": _kind("read", "file_path", "path"),
    "Grep": _kind("search", "file_path", "path", pattern="pattern"),
    "Glob": _kind("search", "file_path", "path", pattern="pattern"),
    "LS": _kind("list", "file_path", "path"),
    "WebFetch": _fetch,
}
# Pi 0.73.1 tools. `edit` carries its changes in `edits`, the target is `path`.
_PI: dict[str, _Extractor] = {
    "read": _kind("read", "path", clean=_pi_path),
    "write": _kind("write", "path", clean=_pi_path),
    "edit": _kind("write", "path", clean=_pi_path),
    "bash": _shell,
    "grep": _kind("search", "path", pattern="pattern", clean=_pi_path),
    "find": _kind("search", "path", pattern="pattern", clean=_pi_path),
    "ls": _kind("list", "path", clean=_pi_path),
}
_TABLES = {"claude": _CLAUDE, "pi": _PI}


def normalize(driver: str, tool_name: str, tool_input: dict[str, Any]) -> ToolCall:
    if tool_name == HEALTHCHECK_TOOL:
        return ToolCall(driver, tool_name, "healthcheck")
    table = _TABLES.get(driver)
    if table is None:
        return ToolCall(driver, tool_name, "other", known=False)
    if driver == "claude" and tool_name.startswith("mcp__"):
        return ToolCall(driver, tool_name, "mcp")
    extractor = table.get(tool_name)
    if extractor is None:
        return ToolCall(driver, tool_name, "other", known=driver == "claude")
    return ToolCall(driver, tool_name, **extractor(tool_input))
