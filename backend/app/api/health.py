import asyncio

from fastapi import APIRouter, Depends
from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_gitlab_client
from app.api.schemas import GitLabStatusResponse, GitLabUserOut, HealthResponse
from app.config import get_settings
from app.db.session import get_db_session
from app.errors import AppError
from app.gitlab import GitLabClient

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(db: AsyncSession = Depends(get_db_session)) -> HealthResponse:
    """Local liveness: process up and DB reachable. Never calls GitLab."""
    await db.execute(text("SELECT 1"))
    return HealthResponse(
        status="ok", database="ok", gitlab_configured=get_settings().gitlab_configured
    )


@router.get("/api/gitlab/status", response_model=GitLabStatusResponse)
async def gitlab_status(
    gitlab: GitLabClient = Depends(get_gitlab_client),
) -> GitLabStatusResponse:
    """GitLab health check via `/version` and `/user`.

    Always 200: failures are reported in the body so the dashboard can show them.
    """
    settings = get_settings()
    if not gitlab.configured:
        return GitLabStatusResponse(
            configured=False,
            reachable=False,
            url=settings.gitlab_url,
            error="GITLAB_TOKEN non configurato in .env",
        )
    try:
        version, user = await asyncio.gather(gitlab.get_version(), gitlab.get_current_user())
    except AppError as exc:
        logger.warning("GitLab health check failed: {msg}", msg=exc.message)
        return GitLabStatusResponse(
            configured=True, reachable=False, url=settings.gitlab_url, error=exc.message
        )
    return GitLabStatusResponse(
        configured=True,
        reachable=True,
        url=settings.gitlab_url,
        version=version.version,
        revision=version.revision,
        user=GitLabUserOut(
            id=user.id, username=user.username, name=user.name, web_url=user.web_url
        ),
    )
