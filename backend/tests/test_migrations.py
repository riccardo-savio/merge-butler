"""The Alembic history must produce exactly the schema declared by the ORM models."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from alembic import command
from app.config import get_settings
from app.db.base import Base

BACKEND_DIR = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "repos",
    "merge_requests",
    "events",
    "jobs",
    "job_events",
    "job_threads",
    "ci_job_retries",
    "ci_failures",
    "hook_decisions",
    "hook_tokens",
    "settings",
}


@pytest.fixture
def db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db = tmp_path / "migrations.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    get_settings.cache_clear()
    yield db
    get_settings.cache_clear()


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def test_upgrade_head_matches_models(db_file: Path) -> None:
    command.upgrade(_alembic_config(), "head")

    engine = create_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names()) - {"alembic_version"}
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()

    assert tables == EXPECTED_TABLES
    assert diff == []


def test_downgrade_to_base_drops_everything(db_file: Path) -> None:
    cfg = _alembic_config()
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")

    engine = create_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names()) - {"alembic_version"}
    engine.dispose()

    assert tables == set()
