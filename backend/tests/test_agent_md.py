from __future__ import annotations

from pathlib import Path

from app.repos.agent_md import DetectedCommands, detect_commands, detect_commands_in_repo


def test_table_rows_win_over_prose() -> None:
    text = """
**Types:** `feat`, `fix`, `docs`, `refactor`, `test`, `chore`
- Run `make lint` before submitting

| Task | Command |
|---|---|
| Run all tests | `make test` |
| Run E2E tests | `make -C go e2e` |
| Lint code | `make -C go lint` |
"""
    assert detect_commands(text) == DetectedCommands(test="make test", lint="make -C go lint")


def test_prose_commands_are_used_without_a_table() -> None:
    text = "Run the suite with `uv run pytest -q` and lint with `uv run ruff check .`."
    assert detect_commands(text) == DetectedCommands(
        test="uv run pytest -q", lint="uv run ruff check ."
    )


def test_ambiguous_mentions_yield_nothing() -> None:
    text = """
DB-backed tests need a running Postgres.
The root `test` extra carries every dependency: `uv sync --extra test`
Tests live in `tests/` and use **pytest** with `asyncio_mode = "auto"`.
"""
    # `uv sync --extra test` mentions "test" but installs dependencies: not a test run.
    assert detect_commands(text) == DetectedCommands()


def test_bare_tool_names_in_prose_are_not_commands() -> None:
    text = "- `pytest` with `pytest-asyncio`, `pytest-mock`.\n- A repo-root `pytest` run.\n"
    assert detect_commands(text) == DetectedCommands()


def test_bare_tool_name_in_a_table_is_a_command() -> None:
    assert detect_commands("| Test | `pytest` |").test == "pytest"


def test_text_without_commands() -> None:
    assert detect_commands("# Project\n\nNothing to see.") == DetectedCommands()


def test_missing_claude_md(tmp_path: Path) -> None:
    assert detect_commands_in_repo(tmp_path) == DetectedCommands()


def test_reads_claude_md_from_repo(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("| Test | `pnpm test` |\n")
    assert detect_commands_in_repo(tmp_path).test == "pnpm test"


def test_falls_back_to_agents_md(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run the tests with `uv run pytest`.\n")
    assert detect_commands_in_repo(tmp_path).test == "uv run pytest"


def test_claude_md_wins_over_agents_md(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("Tests: `make test`.\n")
    (tmp_path / "AGENTS.md").write_text("Run the tests with `uv run pytest`.\n")
    assert detect_commands_in_repo(tmp_path).test == "make test"
