import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from app.agent.orchestrator import DRIVER_CHECK_MAX_AGE_SEC, Orchestrator
from app.api import agent as agent_api
from app.api import events as events_api
from app.api import health as health_api
from app.api import hooks as hooks_api
from app.api import jobs as jobs_api
from app.api import merge_requests as merge_requests_api
from app.api import poller as poller_api
from app.api import repos as repos_api
from app.api import worktrees as worktrees_api
from app.config import Settings, get_settings
from app.db.session import dispose_engine, get_sessionmaker
from app.errors import register_exception_handlers
from app.gitlab import GitLabClient
from app.logging import configure_logging
from app.poller.runner import Poller
from app.repos.service import scan_repos


async def _initial_repo_scan(gitlab: GitLabClient, settings: Settings) -> None:
    try:
        async with get_sessionmaker()() as db:
            await scan_repos(db, gitlab, settings)
    except Exception as exc:  # noqa: BLE001 - never crash the app on a background scan
        logger.exception("Initial repo scan failed: {e}", e=exc)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = get_settings()
    logger.info(
        "Backend starting on {host}:{port} (gitlab={url}, configured={cfg})",
        host=settings.host,
        port=settings.port,
        url=settings.gitlab_url,
        cfg=settings.gitlab_configured,
    )
    app.state.gitlab = GitLabClient(settings)
    app.state.orchestrator = Orchestrator(settings, get_sessionmaker(), app.state.gitlab)
    # Until the driver's CLI checks out no session starts; the dashboard shows why.
    await app.state.orchestrator.check_driver()
    await app.state.orchestrator.recover()
    app.state.poller = Poller(
        app.state.gitlab,
        settings,
        get_sessionmaker(),
        app.state.orchestrator.enqueue,
        # Checked again at most once a minute: a fixed install is picked up without restart.
        agent_unavailable=lambda: app.state.orchestrator.check_driver(
            max_age_sec=DRIVER_CHECK_MAX_AGE_SEC
        ),
    )
    scan_task: asyncio.Task[None] | None = None
    if settings.poller_enabled and settings.gitlab_configured:
        # The reconcile loop also rescans the repos at every cycle.
        app.state.poller.start()
    else:
        logger.warning("Poller not started (enabled={e})", e=settings.poller_enabled)
        scan_task = asyncio.create_task(_initial_repo_scan(app.state.gitlab, settings))
    try:
        yield
    finally:
        if scan_task is not None:
            scan_task.cancel()
        await app.state.poller.stop()
        await app.state.orchestrator.stop()
        await app.state.gitlab.aclose()
        await dispose_engine()
        logger.info("Backend shutdown complete")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="MaRa API", version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type"],
    )

    app.middleware("http")(hooks_api.hooks_localhost_only)
    register_exception_handlers(app)

    app.include_router(health_api.router)
    app.include_router(merge_requests_api.router)
    app.include_router(repos_api.router)
    app.include_router(events_api.router)
    app.include_router(poller_api.router)
    app.include_router(worktrees_api.router)
    app.include_router(hooks_api.router)
    app.include_router(jobs_api.router)
    app.include_router(agent_api.router)

    return app


app = create_app()
