"""Worktree lifecycle (F7.8): remove worktrees of closed jobs.

- finished jobs (pushed, done, failed, superseded, cancelled, interrupted) -> removed;
- needs_human -> kept for inspection, removed WORKTREE_TTL_DAYS after the job ended;
- active jobs -> kept;
- no matching job (orphan) -> kept and flagged: only removed by hand from the UI.

Only worktrees named by MaRa (`mr-<iid>-<job>`, `branch-<slug>-<job>`) are
considered: `.worktrees/` may be shared with other tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.base import utcnow
from app.db.models import Job, JobStatus, Repo
from app.errors import AppError
from app.git_ops.worktree import WorktreeInfo, list_worktrees, remove_worktree

ACTIVE_JOB_STATUSES = frozenset(
    {JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.VERIFYING, JobStatus.WAITING_APPROVAL}
)
FINISHED_JOB_STATUSES = frozenset(
    {
        JobStatus.PUSHED,
        JobStatus.DONE,
        JobStatus.FAILED,
        JobStatus.SUPERSEDED,
        JobStatus.CANCELLED,
        JobStatus.INTERRUPTED,
    }
)


class WorktreeState(StrEnum):
    ACTIVE = "active"  # job still running: never touched
    KEPT = "kept"  # needs_human, within the TTL
    EXPIRED = "expired"  # needs_human past the TTL -> removed
    FINISHED = "finished"  # job closed -> removed
    ORPHAN = "orphan"  # no job: manual cleanup only


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    repo_id: int
    project_path: str
    repo_path: Path
    info: WorktreeInfo
    job_status: str | None
    job_ended_at: datetime | None
    state: WorktreeState
    expires_at: datetime | None


@dataclass(slots=True)
class CleanupSummary:
    worktrees: int = 0
    removed: int = 0
    kept: int = 0
    orphans: int = 0
    errors: list[str] = field(default_factory=list)


def classify(
    job: Job | None, ttl_days: int, now: datetime
) -> tuple[WorktreeState, datetime | None]:
    if job is None:
        return WorktreeState.ORPHAN, None
    if job.status in ACTIVE_JOB_STATUSES:
        return WorktreeState.ACTIVE, None
    if job.status == JobStatus.NEEDS_HUMAN:
        ended = job.ended_at or job.started_at
        if ended is None:
            return WorktreeState.KEPT, None
        if ended.tzinfo is None:  # SQLite drops the timezone: values are stored in UTC
            ended = ended.replace(tzinfo=now.tzinfo)
        expires = ended + timedelta(days=ttl_days)
        return (WorktreeState.EXPIRED if now >= expires else WorktreeState.KEPT), expires
    return WorktreeState.FINISHED, None


async def collect_worktrees(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> tuple[list[WorktreeEntry], list[str]]:
    """Every worktree under the mapped clones, with the state of its job."""
    async with sessionmaker() as db:
        repos = (await db.scalars(select(Repo).where(Repo.local_path.is_not(None)))).all()
        jobs = {job.id: job for job in (await db.scalars(select(Job))).all()}
    entries: list[WorktreeEntry] = []
    errors: list[str] = []
    now = utcnow()
    for repo in repos:
        assert repo.local_path is not None
        repo_path = Path(repo.local_path)
        if not (repo_path / ".git").is_dir():
            continue
        try:
            infos = await list_worktrees(repo_path)
        except AppError as exc:
            errors.append(f"{repo.path_with_namespace}: {exc.message}")
            continue
        for info in infos:
            if info.job_id is None:
                # Not named by MaRa: another tool's worktree (other tools use
                # .worktrees/ too). Never listed, never removable from here.
                continue
            job = jobs.get(info.job_id)
            state, expires = classify(job, settings.worktree_ttl_days, now)
            entries.append(
                WorktreeEntry(
                    repo_id=repo.id,
                    project_path=repo.path_with_namespace,
                    repo_path=repo_path,
                    info=info,
                    job_status=job.status if job else None,
                    job_ended_at=job.ended_at if job else None,
                    state=state,
                    expires_at=expires,
                )
            )
    return entries, errors


async def cleanup_worktrees(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> CleanupSummary:
    entries, errors = await collect_worktrees(sessionmaker, settings)
    summary = CleanupSummary(worktrees=len(entries), errors=errors)
    for entry in entries:
        if entry.state in (WorktreeState.FINISHED, WorktreeState.EXPIRED):
            try:
                await remove_worktree(entry.repo_path, entry.info.path)
            except AppError as exc:
                summary.errors.append(f"{entry.info.path}: {exc.message}")
                continue
            summary.removed += 1
        elif entry.state is WorktreeState.ORPHAN:
            summary.orphans += 1
        else:
            summary.kept += 1
    if summary.removed or summary.orphans:
        logger.info(
            "Worktree cleanup: {r} removed, {o} orphans, {k} kept",
            r=summary.removed,
            o=summary.orphans,
            k=summary.kept,
        )
    return summary
