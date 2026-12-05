from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_db_sessionmaker
from app.config import get_settings
from app.db.models import Repo
from app.db.session import get_db_session
from app.errors import AppError, NotFoundError
from app.git_ops.cleanup import (
    CleanupSummary,
    WorktreeEntry,
    WorktreeState,
    cleanup_worktrees,
    collect_worktrees,
)
from app.git_ops.worktree import remove_worktree, resolve_worktree_path

router = APIRouter(prefix="/api/worktrees", tags=["worktrees"])


class WorktreeBusyError(AppError):
    status_code = 409
    code = "worktree_busy"


class WorktreeOut(BaseModel):
    repo_id: int
    project_path: str
    name: str
    path: str
    head: str | None
    job_id: int | None
    job_status: str | None
    job_ended_at: datetime | None
    state: WorktreeState
    expires_at: datetime | None

    @classmethod
    def from_entry(cls, entry: WorktreeEntry) -> "WorktreeOut":
        return cls(
            repo_id=entry.repo_id,
            project_path=entry.project_path,
            name=entry.info.name,
            path=str(entry.info.path),
            head=entry.info.head,
            job_id=entry.info.job_id,
            job_status=entry.job_status,
            job_ended_at=entry.job_ended_at,
            state=entry.state,
            expires_at=entry.expires_at,
        )


class WorktreeListOut(BaseModel):
    worktrees: list[WorktreeOut]
    errors: list[str]


class CleanupOut(BaseModel):
    worktrees: int
    removed: int
    kept: int
    orphans: int
    errors: list[str]

    @classmethod
    def from_summary(cls, summary: CleanupSummary) -> "CleanupOut":
        return cls(
            worktrees=summary.worktrees,
            removed=summary.removed,
            kept=summary.kept,
            orphans=summary.orphans,
            errors=summary.errors,
        )


@router.get("", response_model=WorktreeListOut)
async def list_all_worktrees(
    sessionmaker: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
) -> WorktreeListOut:
    entries, errors = await collect_worktrees(sessionmaker, get_settings())
    return WorktreeListOut(worktrees=[WorktreeOut.from_entry(e) for e in entries], errors=errors)


@router.post("/cleanup", response_model=CleanupOut)
async def run_cleanup(
    sessionmaker: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
) -> CleanupOut:
    """Remove worktrees of closed jobs and expired needs_human ones, right now."""
    return CleanupOut.from_summary(await cleanup_worktrees(sessionmaker, get_settings()))


@router.delete("/{repo_id}/{name}", status_code=204)
async def delete_worktree(
    repo_id: int,
    name: str,
    db: AsyncSession = Depends(get_db_session),
    sessionmaker: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
) -> None:
    """Manual cleanup (orphans, needs_human already inspected). Never for active jobs."""
    repo = await db.get(Repo, repo_id)
    if repo is None or repo.local_path is None:
        raise NotFoundError(f"Repo {repo_id} senza clone locale")
    path = resolve_worktree_path(Path(repo.local_path), name)
    entries, _ = await collect_worktrees(sessionmaker, get_settings())
    entry = next((e for e in entries if e.repo_id == repo_id and e.info.path == path), None)
    if entry is None:
        raise NotFoundError(f"Worktree {name} non trovato in {repo.path_with_namespace}")
    if entry.state is WorktreeState.ACTIVE:
        raise WorktreeBusyError(f"Il job {entry.info.job_id} sta ancora usando {name}")
    await remove_worktree(entry.repo_path, path)
