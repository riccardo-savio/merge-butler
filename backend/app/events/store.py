"""Event store with fingerprint dedup (F2).

Events are only recorded in step 3: nothing acts on them yet (observe mode).
When the condition behind an open event goes away (pipeline re-run green,
thread resolved, MR closed) the event becomes `obsolete`. The same holds for the
events of a job stopped for a human (`needs_human`): when none is left, the
condition was solved elsewhere and the job is closed.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

from loguru import logger
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models import (
    OPEN_EVENT_STATUSES,
    ORCHESTRATOR_EVENT,
    Event,
    EventKind,
    EventSource,
    EventStatus,
    Job,
    JobEvent,
    JobStatus,
    JobThread,
    ThreadReplyStatus,
)


def watched_events() -> ColumnElement[bool]:
    """Events whose condition the pollers keep checking.

    The open ones, and those merged into a job stopped for a human: if their
    condition goes away (re-run green, thread resolved, MR merged) the job is closed.
    """
    stopped = select(Job.id).where(Job.status == JobStatus.NEEDS_HUMAN)
    return or_(
        Event.status.in_(OPEN_EVENT_STATUSES),
        (Event.status == EventStatus.MERGED_INTO_JOB) & Event.job_id.in_(stopped),
    )


async def record_event(
    db: AsyncSession,
    *,
    kind: EventKind,
    fingerprint: str,
    repo_id: int,
    mr_id: int | None,
    ref: str | None,
    payload: dict[str, Any],
    source: EventSource,
    todo_id: int | None = None,
    unmapped: bool = False,
) -> Event | None:
    """Insert the event unless its fingerprint was already seen; returns it if new or reopened.

    A fingerprint never creates a second event. An `obsolete` event whose
    condition comes back is reopened instead: e.g. a pipeline that turned
    `running` after a job retry and then failed again (same pipeline id).
    A reopened event leaves the job it was merged into: it goes back to the planner.
    """
    existing = await db.scalar(select(Event).where(Event.fingerprint == fingerprint))
    if existing is not None:
        if existing.status != EventStatus.OBSOLETE:
            return None
        existing.status = EventStatus.UNMAPPED if unmapped else EventStatus.NEW
        existing.closed_at = None
        existing.job_id = None
        # Fresh payload: drops the previous triage so it runs again.
        existing.payload_json = json.dumps(payload, default=str)
        logger.bind(event_id=existing.id, kind=kind, mr_id=mr_id, ref=ref).info(
            "Reopened event {fp}", fp=fingerprint
        )
        return existing
    event = Event(
        kind=kind,
        fingerprint=fingerprint,
        repo_id=repo_id,
        mr_id=mr_id,
        ref=ref,
        payload_json=json.dumps(payload, default=str),
        source=source,
        todo_id=todo_id,
        status=EventStatus.UNMAPPED if unmapped else EventStatus.NEW,
    )
    db.add(event)
    await db.flush()
    logger.bind(event_id=event.id, kind=kind, mr_id=mr_id, ref=ref).info(
        "New event {fp} ({status})", fp=fingerprint, status=event.status
    )
    return event


async def close_stale_events(
    db: AsyncSession,
    *,
    keep: Collection[str],
    mr_id: int | None = None,
    repo_id: int | None = None,
    kinds: Collection[EventKind] | None = None,
    ref: str | None = None,
) -> int:
    """Mark watched events in the given scope as obsolete unless their fingerprint is in `keep`.

    A `needs_human` job left without events is closed (see `close_stopped_job`).
    """
    query = select(Event).where(watched_events())
    if mr_id is not None:
        query = query.where(Event.mr_id == mr_id)
    if repo_id is not None:
        query = query.where(Event.repo_id == repo_id)
    if kinds is not None:
        query = query.where(Event.kind.in_(list(kinds)))
    if ref is not None:
        query = query.where(Event.ref == ref)
    closed = 0
    now = utcnow()
    jobs: set[int] = set()
    for event in (await db.scalars(query)).all():
        if event.fingerprint in keep:
            continue
        if event.status == EventStatus.MERGED_INTO_JOB and event.job_id is not None:
            jobs.add(event.job_id)
        event.status = EventStatus.OBSOLETE
        event.closed_at = now
        closed += 1
    for job_id in sorted(jobs):
        await _settle_stopped_job(db, job_id)
    return closed


async def _settle_stopped_job(db: AsyncSession, job_id: int) -> None:
    """A `needs_human` job whose conditions all went away needs nobody any more."""
    job = await db.get(Job, job_id)
    if job is None or job.status != JobStatus.NEEDS_HUMAN or await has_draft_replies(db, job_id):
        return
    left = await db.scalar(
        select(Event.id)
        .where(Event.job_id == job_id, Event.status == EventStatus.MERGED_INTO_JOB)
        .limit(1)
    )
    if left is not None:
        return
    close_stopped_job(db, job, "condizione sparita su GitLab: sessione chiusa senza intervento")
    logger.bind(job_id=job_id).info("Stopped job closed: its condition went away")


async def has_draft_replies(db: AsyncSession, job_id: int) -> bool:
    """Thread replies of the job still waiting to be published or discarded."""
    draft = await db.scalar(
        select(JobThread.id)
        .where(JobThread.job_id == job_id, JobThread.status == ThreadReplyStatus.DRAFT)
        .limit(1)
    )
    return draft is not None


def close_stopped_job(db: AsyncSession, job: Job, message: str) -> None:
    """`needs_human` -> done (pushed if it pushed): the reason stays in the job's notes."""
    db.add(
        JobEvent(
            job_id=job.id,
            type=ORCHESTRATOR_EVENT,
            payload_json=json.dumps(
                {"message": message, "needs_human_reason": job.needs_human_reason}, default=str
            ),
        )
    )
    job.status = JobStatus.PUSHED if job.pushed_at else JobStatus.DONE
    job.needs_human_reason = None


def event_payload(event: Event) -> dict[str, Any]:
    try:
        value = json.loads(event.payload_json)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
