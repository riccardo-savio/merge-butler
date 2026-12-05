"""Best-effort extraction of test/lint commands from a repo's CLAUDE.md or AGENTS.md.

Deliberately conservative: a wrong `test_command` would make the
orchestrator's verification (F7.4) fail for no reason, so we only accept a
backticked command that starts with a known runner and clearly refers to
tests/lint. Anything ambiguous yields None and can be set from the UI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MAX_AGENT_MD_BYTES = 256 * 1024

_RUNNERS = frozenset(
    {
        "make",
        "uv",
        "uvx",
        "pytest",
        "python",
        "python3",
        "poetry",
        "pnpm",
        "npm",
        "yarn",
        "npx",
        "bun",
        "go",
        "dotnet",
        "cargo",
        "mvn",
        "gradle",
        "./gradlew",
        "tox",
        "nox",
        "just",
        "ruff",
        "eslint",
        "golangci-lint",
    }
)
# Package-manager subcommands that merely mention "test" (e.g. `uv sync --extra test`).
_INSTALL_SUBCOMMANDS = frozenset(
    {"sync", "install", "i", "ci", "add", "remove", "update", "upgrade", "lock", "restore"}
)
_TEST_WORDS = re.compile(r"\b(?:test|tests|pytest|vitest|jest)\b")
_LINT_WORDS = re.compile(r"\b(?:lint|ruff|eslint|golangci-lint|flake8)\b")
_BACKTICKED = re.compile(r"`([^`\n]+)`")


@dataclass(frozen=True, slots=True)
class DetectedCommands:
    test: str | None = None
    lint: str | None = None


def _is_command(candidate: str) -> bool:
    tokens = candidate.split()
    if not tokens or tokens[0] not in _RUNNERS:
        return False
    return len(tokens) < 2 or tokens[1] not in _INSTALL_SUBCOMMANDS


def _pick(lines: list[str], words: re.Pattern[str]) -> str | None:
    """Table rows first ("| Run tests | `make test` |"), then prose lines.

    In prose a bare tool name ("uses `pytest` with `pytest-asyncio`") names a
    library rather than a command to run, so prose needs at least two tokens.
    """
    table_rows = [line for line in lines if line.lstrip().startswith("|")]
    prose = [line for line in lines if not line.lstrip().startswith("|")]
    for group, min_tokens in ((table_rows, 1), (prose, 2)):
        for line in group:
            for candidate in _BACKTICKED.findall(line):
                candidate = candidate.strip()
                if (
                    len(candidate.split()) >= min_tokens
                    and _is_command(candidate)
                    and words.search(candidate)
                ):
                    return candidate
    return None


def detect_commands(text: str) -> DetectedCommands:
    lines = text.splitlines()
    return DetectedCommands(test=_pick(lines, _TEST_WORDS), lint=_pick(lines, _LINT_WORDS))


def _read_agent_md(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_AGENT_MD_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def detect_commands_in_repo(repo_path: Path) -> DetectedCommands:
    """CLAUDE.md first; AGENTS.md only when it yields no command at all."""
    for name in ("CLAUDE.md", "AGENTS.md"):
        text = _read_agent_md(repo_path / name)
        if text is None:
            continue
        found = detect_commands(text)
        if found.test or found.lint:
            return found
    return DetectedCommands()
