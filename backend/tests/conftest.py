from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
import respx
import uvicorn
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# Force test settings BEFORE importing app modules: never hit gitlab.example.com.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["GITLAB_URL"] = "https://gitlab.test"
os.environ["GITLAB_TOKEN"] = "test-token"
os.environ["DESKTOP_NOTIFICATIONS"] = "false"
os.environ["REREQUEST_REVIEW"] = "false"
# The default driver is `pi`: tests name theirs (agent_settings(driver=...)), never inherit it.
os.environ["AGENT_DRIVER"] = "claude"

from app.agent.orchestrator import Orchestrator  # noqa: E402
from app.api.deps import (  # noqa: E402
    get_db_sessionmaker,
    get_gitlab_client,
    get_orchestrator,
    get_poller,
)
from app.config import Settings, get_settings  # noqa: E402

# Tests never read the developer's .env (token, flags such as ENABLE_CONFLICT_FIX).
Settings.model_config["env_file"] = None
from app.db.base import Base  # noqa: E402
from app.db.session import create_engine, get_db_session  # noqa: E402
from app.gitlab import GitLabClient  # noqa: E402
from app.main import create_app  # noqa: E402
from app.poller.context import PollerContext  # noqa: E402
from app.poller.runner import Poller  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
GITLAB_API = "https://gitlab.test/api/v4"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def _isolated_git_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git in tests never sees the user's global config (hooksPath, signing...).

    HOME is one of the few variables the app forwards to git (see git_env).
    """
    home = tmp_path_factory.mktemp("home")
    (home / ".gitconfig").write_text(
        "[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # repo_roots points at an empty folder: tests never scan the real ~/projects.
    return Settings(
        gitlab_url="https://gitlab.test",
        gitlab_token="test-token",
        repo_roots=str(tmp_path / "empty-roots"),
        agent_driver="claude",
    )


@pytest.fixture
def sleeps() -> list[float]:
    """Delays requested by the client's backoff, recorded instead of slept."""
    return []


@pytest_asyncio.fixture
async def gitlab(settings: Settings, sleeps: list[float]) -> AsyncIterator[GitLabClient]:
    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async with GitLabClient(settings, sleep=fake_sleep) as client:
        yield client


@pytest.fixture
def gitlab_mock() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=GITLAB_API, assert_all_called=False) as router:
        # MaRa's own hook API on the live test server (Pi's health check uses httpx).
        router.route(host="127.0.0.1").pass_through()
        yield router


@pytest_asyncio.fixture
async def sessionmaker(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """File-backed DB shared by API requests and the poller, as in production."""
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as session:
        yield session


@pytest.fixture
def poller(
    gitlab: GitLabClient, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]
) -> Poller:
    return Poller(gitlab, settings, sessionmaker)


@pytest.fixture
def ctx(poller: Poller) -> PollerContext:
    return poller.ctx


@pytest.fixture
def orchestrator(
    settings: Settings, sessionmaker: async_sessionmaker[AsyncSession], gitlab: GitLabClient
) -> Orchestrator:
    return Orchestrator(settings, sessionmaker, gitlab)


@pytest_asyncio.fixture
async def client(
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab: GitLabClient,
    poller: Poller,
    orchestrator: Orchestrator,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_get_db_session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session:
            yield session

    app.dependency_overrides[get_db_session] = _override_get_db_session
    app.dependency_overrides[get_gitlab_client] = lambda: gitlab
    app.dependency_overrides[get_poller] = lambda: poller
    app.dependency_overrides[get_db_sessionmaker] = lambda: sessionmaker
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def live_url(sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncIterator[str]:
    """A real HTTP server on 127.0.0.1 (the hook scripts call it with curl)."""
    app = create_app()

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as db:
            yield db

    app.dependency_overrides[get_db_session] = session
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, lifespan="off", log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task
