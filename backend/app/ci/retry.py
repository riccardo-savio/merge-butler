"""CI job retries (F3.3): automatic (triage), asked by the agent (`retry_ci`), manual.

Write-ahead: the `ci_job_retries` row is committed before calling GitLab, so a
crash can never cause a second retry, and the POST is never repeated on
5xx/timeout. A job keeps its name across attempts: (pipeline_id, job_name)
identifies it.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from loguru import logger
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import utcnow
from app.db.models import (
    CiFailure,
    CiJobDecision,
    CiJobRetry,
    Event,
    EventKind,
    EventStatus,
    RetryRequester,
)
from app.errors import AppError, GitLabAuthError, GitLabRequestError
from app.gitlab import GitLabClient
from app.gitlab.schemas import GitLabJob

CI_EVENT_KINDS = (EventKind.CI_FAILED, EventKind.BRANCH_CI_FAILED)
# Failed jobs worth a manual retry: not the gates (they wait for a human action),
# not allow_failure, not those already retried by the triage.
RETRYABLE_DECISIONS = frozenset(
    {CiJobDecision.AGENT, CiJobDecision.RETRY_SUGGESTED, CiJobDecision.NEEDS_HUMAN}
)
# Event statuses a retry makes obsolete: the pipeline runs again.
_RETRIED_EVENT_STATUSES = (EventStatus.NEW, EventStatus.UNMAPPED, EventStatus.MERGED_INTO_JOB)


@dataclass(frozen=True, slots=True)
class RetriedJob:
    """The new attempt of a retried CI job."""

    job: GitLabJob
    # Someone retried it outside MaRa first (GitLab UI, another tool): GitLab refused
    # the retry and this is their attempt.
    external: bool = False

    @property
    def text(self) -> str:
        prefix = "già rilanciato su GitLab " if self.external else ""
        return f"{prefix}→ job {self.job.id}"


@dataclass(slots=True)
class RetryReport:
    retried: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        parts = []
        if self.retried:
            parts.append(f"rilanciati: {', '.join(self.retried)}")
        if self.errors:
            parts.append(f"non rilanciati: {'; '.join(self.errors)}")
        return "; ".join(parts) or "nessun job CI da rilanciare"


async def previous_retry(
    db: AsyncSession, *, ci_job_id: int, pipeline_id: int | None, job_name: str
) -> CiJobRetry | None:
    """The retry of this job or of an earlier attempt of it, if any."""
    same_job = CiJobRetry.ci_job_id == ci_job_id
    conditions = [same_job, CiJobRetry.new_ci_job_id == ci_job_id]
    if pipeline_id is not None:
        conditions.append(
            (CiJobRetry.pipeline_id == pipeline_id) & (CiJobRetry.job_name == job_name)
        )
    return await db.scalar(
        select(CiJobRetry).where(or_(*conditions)).order_by(CiJobRetry.id.desc()).limit(1)
    )


async def retry_ci_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab: GitLabClient,
    *,
    project_id: int,
    ci_job_id: int,
    pipeline_id: int | None,
    job_name: str,
    requested_by: RetryRequester,
) -> RetriedJob:
    """Retry one CI job, recorded before the call. Raises AppError if GitLab refuses.

    GitLab refuses an attempt already retried (`403 Forbidden - Job is not retryable`):
    when a newer attempt of the job exists, that one is the outcome.
    """
    async with sessionmaker() as db:
        row = CiJobRetry(
            project_id=project_id,
            ci_job_id=ci_job_id,
            pipeline_id=pipeline_id,
            job_name=job_name,
            requested_by=requested_by,
        )
        db.add(row)
        await db.commit()
        try:
            retried = RetriedJob(await gitlab.retry_job(project_id, ci_job_id))
        except AppError as exc:
            newer = await _newer_attempt(gitlab, exc, project_id, pipeline_id, job_name, ci_job_id)
            if newer is None:
                row.result_status = "retry_error"
                await db.commit()
                raise
            retried = RetriedJob(newer, external=True)
        row.new_ci_job_id = retried.job.id
        await db.commit()
    logger.bind(project=project_id, ci_job=ci_job_id).info(
        "Retried CI job {name} ({by}) {text}", name=job_name, by=requested_by, text=retried.text
    )
    return retried


async def _newer_attempt(
    gitlab: GitLabClient,
    exc: AppError,
    project_id: int,
    pipeline_id: int | None,
    job_name: str,
    ci_job_id: int,
) -> GitLabJob | None:
    """The attempt that replaced `ci_job_id`, when GitLab refused the retry for that."""
    refused = (
        isinstance(exc, GitLabRequestError)
        and not isinstance(exc, GitLabAuthError)
        and exc.upstream_status == 403
    )
    if not refused or pipeline_id is None:
        return None
    try:
        jobs = await gitlab.list_pipeline_jobs(project_id, pipeline_id)
    except AppError:
        return None
    newer = [job for job in jobs if job.name == job_name and job.id > ci_job_id]
    return max(newer, key=lambda job: job.id, default=None)


async def retryable_failures(
    db: AsyncSession,
    event_ids: Sequence[int],
    decisions: Collection[CiJobDecision] = RETRYABLE_DECISIONS,
) -> list[CiFailure]:
    """Failed jobs of the events that can be retried: never one already retried."""
    if not event_ids:
        return []
    rows = (
        await db.scalars(
            select(CiFailure)
            .where(CiFailure.event_id.in_(list(event_ids)), CiFailure.decision.in_(decisions))
            .order_by(CiFailure.id)
        )
    ).all()
    done = set(
        (
            await db.scalars(
                select(CiJobRetry.ci_job_id).where(
                    CiJobRetry.ci_job_id.in_([r.ci_job_id for r in rows])
                )
            )
        ).all()
    )
    unique: dict[int, CiFailure] = {}
    for row in rows:
        if row.ci_job_id not in done:
            unique.setdefault(row.ci_job_id, row)
    return list(unique.values())


async def retry_event_failures(
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab: GitLabClient,
    event_ids: Sequence[int],
    *,
    requested_by: RetryRequester,
    decisions: Collection[CiJobDecision] = RETRYABLE_DECISIONS,
) -> RetryReport:
    """Retry the failed jobs of CI events; at least one retried -> the events are obsolete.

    The agent gets one retry per (pipeline, name), like the triage; a manual retry is
    the human's call and may retry a job again.
    """
    report = RetryReport()
    async with sessionmaker() as db:
        failures = await retryable_failures(db, event_ids, decisions)
        todo: list[CiFailure] = []
        for failure in failures:
            if requested_by != RetryRequester.MANUAL and await previous_retry(
                db,
                ci_job_id=failure.ci_job_id,
                pipeline_id=failure.pipeline_id,
                job_name=failure.name,
            ):
                report.errors.append(f"{failure.name}: già rilanciato una volta")
            else:
                todo.append(failure)
    for failure in todo:
        try:
            retried = await retry_ci_job(
                sessionmaker,
                gitlab,
                project_id=failure.project_id,
                ci_job_id=failure.ci_job_id,
                pipeline_id=failure.pipeline_id,
                job_name=failure.name,
                requested_by=requested_by,
            )
        except AppError as exc:
            report.errors.append(f"{failure.name}: {exc.message}")
        else:
            report.retried.append(f"{failure.name} {retried.text}")
    if report.retried:
        async with sessionmaker() as db:
            events = (
                await db.scalars(
                    select(Event).where(
                        Event.id.in_(list(event_ids)),
                        Event.kind.in_(CI_EVENT_KINDS),
                        Event.status.in_(_RETRIED_EVENT_STATUSES),
                    )
                )
            ).all()
            now = utcnow()
            for event in events:
                event.status = EventStatus.OBSOLETE
                event.closed_at = now
            await db.commit()
    return report


async def job_ci_event_ids(db: AsyncSession, job_id: int) -> list[int]:
    """CI events still attached to the job (not yet obsolete after a retry)."""
    return list(
        (
            await db.scalars(
                select(Event.id).where(
                    Event.job_id == job_id,
                    Event.kind.in_(CI_EVENT_KINDS),
                    Event.status == EventStatus.MERGED_INTO_JOB,
                )
            )
        ).all()
    )
