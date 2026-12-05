from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.db.session import get_sessionmaker
from app.gitlab import GitLabClient
from app.poller.runner import Poller


def get_gitlab_client(request: Request) -> GitLabClient:
    """The shared client created in the app lifespan (overridden in tests)."""
    client: GitLabClient = request.app.state.gitlab
    return client


def get_poller(request: Request) -> Poller:
    poller: Poller = request.app.state.poller
    return poller


def get_orchestrator(request: Request) -> Orchestrator:
    orchestrator: Orchestrator = request.app.state.orchestrator
    return orchestrator


def get_db_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """For endpoints that open several short sessions (overridden in tests)."""
    return get_sessionmaker()
