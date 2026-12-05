from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import get_db_sessionmaker, get_gitlab_client
from app.api.schemas import CiFailureOut, EventDetailOut, EventOut
from app.ci.retry import CI_EVENT_KINDS, retry_event_failures, retryable_failures
from app.db.models import (
    OPEN_EVENT_STATUSES,
    CiFailure,
    Event,
    EventKind,
    MergeRequest,
    Repo,
    RetryRequester,
)
from app.db.session import get_db_session
from app.errors import NotFoundError, ValidationError
from app.gitlab import GitLabClient

router = APIRouter(prefix="/api", tags=["events"])


def _retry_candidate(event: Event) -> bool:
    """An open CI event not taken by a job (a job retries from its own page)."""
    return (
        event.kind in CI_EVENT_KINDS
        and event.status in OPEN_EVENT_STATUSES
        and event.job_id is None
    )


@router.get("/events", response_model=list[EventOut])
async def list_events(
    open_only: bool = Query(default=False, alias="open"),
    kind: EventKind | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db_session),
) -> list[EventOut]:
    """Most recent events first."""
    query = (
        select(Event, Repo, MergeRequest.iid)
        .join(Repo, Event.repo_id == Repo.id)
        .outerjoin(MergeRequest, Event.mr_id == MergeRequest.id)
        .order_by(Event.created_at.desc(), Event.id.desc())
        .limit(limit)
    )
    if open_only:
        query = query.where(Event.status.in_(OPEN_EVENT_STATUSES))
    if kind is not None:
        query = query.where(Event.kind == kind)
    rows = (await db.execute(query)).all()
    return [EventOut.from_model(event, repo, iid) for event, repo, iid in rows]


@router.get("/events/{event_id}", response_model=EventDetailOut)
async def get_event(event_id: int, db: AsyncSession = Depends(get_db_session)) -> EventDetailOut:
    """One event with its CI triage (failed jobs, decisions, log excerpts)."""
    row = (
        await db.execute(
            select(Event, Repo, MergeRequest.iid)
            .join(Repo, Event.repo_id == Repo.id)
            .outerjoin(MergeRequest, Event.mr_id == MergeRequest.id)
            .where(Event.id == event_id)
        )
    ).first()
    if row is None:
        raise NotFoundError(f"Evento {event_id} non trovato")
    event, repo, iid = row
    failures = await db.scalars(
        select(CiFailure).where(CiFailure.event_id == event_id).order_by(CiFailure.id)
    )
    base = EventOut.from_model(event, repo, iid)
    return EventDetailOut(
        **base.model_dump(),
        ci_failures=[CiFailureOut.from_model(f) for f in failures],
        can_retry_ci=_retry_candidate(event) and bool(await retryable_failures(db, [event_id])),
    )


@router.post("/events/{event_id}/retry-ci", response_model=EventDetailOut)
async def retry_event_ci(
    event_id: int,
    db: AsyncSession = Depends(get_db_session),
    sessionmaker: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
    gitlab: GitLabClient = Depends(get_gitlab_client),
) -> EventDetailOut:
    """`Rilancia job CI`: retry the failed jobs of an open CI event (the human's call).

    Any autonomy, also without a clone; the event becomes obsolete.
    """
    event = await db.get(Event, event_id)
    if event is None:
        raise NotFoundError(f"Evento {event_id} non trovato")
    if not _retry_candidate(event):
        raise ValidationError(
            f"Solo un evento CI aperto e senza job può rilanciare la CI (stato {event.status})"
        )
    report = await retry_event_failures(
        sessionmaker, gitlab, [event_id], requested_by=RetryRequester.MANUAL
    )
    if not report.retried:
        raise ValidationError(f"Nessun job CI rilanciato: {report.text}")
    db.expire_all()
    return await get_event(event_id, db)
