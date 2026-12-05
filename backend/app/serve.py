"""Production entry point (LaunchAgent, `make start`): migrations, then uvicorn.

No `--reload`: the dev server reloads on every file change, which would cut
agent sessions in half.
"""

from __future__ import annotations

import uvicorn
from alembic.config import Config

from alembic import command
from app.config import REPO_ROOT, get_settings

BACKEND_DIR = REPO_ROOT / "backend"


def migrate() -> None:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")


def main() -> None:
    settings = get_settings()
    migrate()
    # Bound to 127.0.0.1 (Settings.host): the hooks endpoints must stay local.
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
