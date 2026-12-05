"""Normalization of driver tool calls into the neutral ToolCall."""

from __future__ import annotations

from app.hooks.policy import HEALTHCHECK_TOOL
from app.hooks.tools import ToolCall, normalize


def test_claude_tools() -> None:
    edit = normalize("claude", "Edit", {"file_path": "/w/a.py"})
    assert (edit.kind, edit.paths, edit.name, edit.driver) == (
        "write",
        ("/w/a.py",),
        "Edit",
        "claude",
    )
    assert normalize("claude", "NotebookEdit", {"notebook_path": "/w/n.ipynb"}).paths == (
        "/w/n.ipynb",
    )
    glob = normalize("claude", "Glob", {"pattern": "**/*.py", "path": "/w"})
    assert (glob.kind, glob.pattern, glob.paths) == ("search", "**/*.py", ("/w",))
    assert normalize("claude", "Read", {"file_path": "a", "path": "b"}).paths == ("a", "b")
    assert normalize("claude", "LS", {"path": "/w"}).kind == "list"
    fetch = normalize("claude", "WebFetch", {"url": "https://pypi.org"})
    assert (fetch.kind, fetch.url) == ("fetch", "https://pypi.org")
    assert normalize("claude", "mcp__x__y", {}).kind == "mcp"
    assert normalize("claude", "Bash", {"command": "ls"}).command == "ls"
    for name in ("WebSearch", "TodoWrite", "Task"):
        call = normalize("claude", name, {})
        assert (call.kind, call.known) == ("other", True)


def test_pi_tools() -> None:
    write = normalize("pi", "write", {"path": "a.py", "content": "x"})
    assert (write.kind, write.paths) == ("write", ("a.py",))
    assert normalize("pi", "edit", {"path": "a.py", "edits": []}).kind == "write"
    bash = normalize("pi", "bash", {"command": "ls"})
    assert (bash.kind, bash.command) == ("shell", "ls")
    grep = normalize("pi", "grep", {"pattern": "x", "path": "src"})
    assert (grep.kind, grep.paths) == ("search", ("src",))
    assert normalize("pi", "grep", {"pattern": "x"}).paths == ()
    assert normalize("pi", "find", {"pattern": "*.py"}).kind == "search"
    assert normalize("pi", "ls", {}).kind == "list"
    assert normalize("pi", "read", {"path": "a"}).kind == "read"


def test_pi_paths_are_resolved_like_pi_does() -> None:
    # one leading "@" stripped, Unicode spaces become plain spaces; Claude untouched
    assert normalize("pi", "read", {"path": "@~/a"}).paths == ("~/a",)
    assert normalize("pi", "read", {"path": "@@a"}).paths == ("@a",)
    assert normalize("pi", "write", {"path": "a b　c"}).paths == ("a b c",)
    assert normalize("pi", "ls", {"path": "@src"}).paths == ("src",)
    assert normalize("pi", "grep", {"pattern": "x", "path": "@~/.pi"}).paths == ("~/.pi",)
    assert normalize("claude", "Read", {"file_path": "@a b"}).paths == ("@a b",)


def test_unknown_tools_and_drivers() -> None:
    assert normalize("pi", "web_fetch", {}).known is False
    assert normalize("pi", "Bash", {"command": "ls"}).known is False
    assert normalize("pi", "mcp__x__y", {}).known is False
    assert normalize("other", "read", {"path": "a"}).known is False


def test_healthcheck_for_every_driver() -> None:
    for driver in ("claude", "pi"):
        assert normalize(driver, HEALTHCHECK_TOOL, {}).kind == "healthcheck"


def test_non_string_fields_are_ignored() -> None:
    call = normalize("pi", "write", {"path": 3})
    assert call == ToolCall(driver="pi", name="write", kind="write")
