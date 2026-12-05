"""Agent jobs (F9 jobs column and job detail with the live session stream)."""

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import INSPECTION_EVENT, Orchestrator
from app.agent.planner import BUSY_JOB_STATUSES, create_job_for_event
from app.api.deps import get_orchestrator
from app.api.schemas import (
    HookBlockOut,
    JobCreate,
    JobDetailOut,
    JobDiffOut,
    JobEventOut,
    JobOut,
    JobThreadOut,
    JobThreadUpdate,
)
from app.config import get_settings
from app.db.models import (
    Event,
    HookDecision,
    HookDecisionRecord,
    Job,
    JobEvent,
    JobStatus,
    JobThread,
    MergeRequest,
    Repo,
)
from app.db.session import get_db_session
from app.errors import AppError, NotFoundError, ValidationError
from app.git_ops.inspect import diff_text
from app.git_ops.worktree import check_worktree_path

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

MAX_BLOCKS = 50
CANCEL_WAIT_SEC = 10.0


def _loads(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


async def _job_row(db: AsyncSession, job_id: int) -> tuple[Job, Repo, MergeRequest | None]:
    row = (
        await db.execute(
            select(Job, Repo, MergeRequest)
            .join(Repo, Job.repo_id == Repo.id)
            .outerjoin(MergeRequest, Job.mr_id == MergeRequest.id)
            .where(Job.id == job_id)
        )
    ).first()
    if row is None:
        raise NotFoundError(f"Job {job_id} non trovato")
    return row[0], row[1], row[2]


@router.get("", response_model=list[JobOut])
async def list_jobs(
    active: bool = False,
    status: list[JobStatus] | None = Query(default=None),
    driver: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db_session),
) -> list[JobOut]:
    """Most recent jobs first; `status` (repeatable) narrows them, e.g. for the inbox."""
    query = (
        select(Job, Repo, MergeRequest)
        .join(Repo, Job.repo_id == Repo.id)
        .outerjoin(MergeRequest, Job.mr_id == MergeRequest.id)
        .order_by(Job.id.desc())
        .limit(limit)
    )
    if active:
        query = query.where(Job.status.in_(BUSY_JOB_STATUSES))
    if status:
        query = query.where(Job.status.in_(status))
    if driver:
        query = query.where(Job.driver == driver)
    rows = (await db.execute(query)).all()
    return [JobOut.from_model(job, repo, mr) for job, repo, mr in rows]


@router.post("", response_model=JobOut, status_code=201)
async def start_job(
    body: JobCreate,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """Manual start of a session for an event (also used by `make smoke`)."""
    job = await create_job_for_event(
        db, body.event_id, orchestrator.settings, seed_patch=body.seed_patch
    )
    orchestrator.enqueue(job.id)
    return JobOut.from_model(*await _job_row(db, job.id))


@router.get("/{job_id}", response_model=JobDetailOut)
async def get_job(job_id: int, db: AsyncSession = Depends(get_db_session)) -> JobDetailOut:
    job, repo, mr = await _job_row(db, job_id)
    event_ids = (await db.scalars(select(Event.id).where(Event.job_id == job_id))).all()
    inspection = await db.scalar(
        select(JobEvent.payload_json)
        .where(JobEvent.job_id == job_id, JobEvent.type == INSPECTION_EVENT)
        .order_by(JobEvent.id.desc())
        .limit(1)
    )
    decisions = await db.scalar(
        select(func.count(HookDecisionRecord.id)).where(HookDecisionRecord.job_id == job_id)
    )
    blocks = (
        await db.scalars(
            select(HookDecisionRecord)
            .where(
                HookDecisionRecord.job_id == job_id,
                HookDecisionRecord.decision == HookDecision.BLOCK,
            )
            .order_by(HookDecisionRecord.id)
            .limit(MAX_BLOCKS)
        )
    ).all()
    threads = (
        await db.scalars(select(JobThread).where(JobThread.job_id == job_id).order_by(JobThread.id))
    ).all()
    return JobDetailOut(
        **JobOut.from_model(job, repo, mr).model_dump(),
        event_ids=list(event_ids),
        result=_loads(job.result_json),
        inspection=_loads(inspection),
        hook_decisions=decisions or 0,
        test_output=job.test_output,
        can_allow_approval=await asyncio.to_thread(Orchestrator.can_allow_approval, job),
        can_retry_ci=await Orchestrator.can_retry_ci(db, job),
        effective_autonomy=repo.autonomy_level or get_settings().default_autonomy,
        threads=[JobThreadOut.from_model(t, mr.web_url if mr else None) for t in threads],
        hook_blocks=[
            HookBlockOut(
                ts=b.ts, tool_name=b.tool_name, tool_input=b.tool_input_json, reason=b.reason
            )
            for b in blocks
        ],
    )


@router.get("/{job_id}/events", response_model=list[JobEventOut])
async def job_events(
    job_id: int,
    after: int = Query(default=0, ge=0, description="Only events with id > after (live polling)."),
    limit: int = Query(default=500, ge=1, le=2000),
    tail: int | None = Query(
        default=None, ge=1, le=200, description="Only the last N events (dashboard cards)."
    ),
    db: AsyncSession = Depends(get_db_session),
) -> list[JobEventOut]:
    await _job_row(db, job_id)
    query = select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.id > after)
    if tail is not None:
        newest = (await db.scalars(query.order_by(JobEvent.id.desc()).limit(tail))).all()
        rows = list(reversed(newest))
    else:
        rows = list((await db.scalars(query.order_by(JobEvent.id).limit(limit))).all())
    return [
        JobEventOut(id=e.id, ts=e.ts, type=e.type, payload=_loads(e.payload_json) or {})
        for e in rows
    ]


@router.get("/{job_id}/diff", response_model=JobDiffOut)
async def job_diff(job_id: int, db: AsyncSession = Depends(get_db_session)) -> JobDiffOut:
    """Diff of the agent's commits (`base_sha..result_sha`), read from the job's worktree."""
    job, repo, _ = await _job_row(db, job_id)
    base = job.base_sha
    head = job.result_sha
    if not base or not head:
        return JobDiffOut(
            available=False,
            base_sha=base,
            head_sha=head,
            diff="",
            truncated=False,
            reason="nessun commit prodotto",
        )
    if not job.worktree_path or not repo.local_path:
        return JobDiffOut(
            available=False,
            base_sha=base,
            head_sha=head,
            diff="",
            truncated=False,
            reason="worktree non disponibile",
        )
    try:
        worktree = check_worktree_path(Path(repo.local_path), Path(job.worktree_path))
    except AppError as exc:
        return JobDiffOut(
            available=False,
            base_sha=base,
            head_sha=head,
            diff="",
            truncated=False,
            reason=exc.message,
        )
    if not worktree.is_dir():
        return JobDiffOut(
            available=False,
            base_sha=base,
            head_sha=head,
            diff="",
            truncated=False,
            reason="worktree già rimosso",
        )
    text, truncated = await diff_text(worktree, base, head)
    return JobDiffOut(available=True, base_sha=base, head_sha=head, diff=text, truncated=truncated)


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    await _job_row(db, job_id)
    if not await orchestrator.cancel(job_id):
        raise ValidationError("Il job non è in coda né in esecuzione")
    # A queued job may wait for a free slot: never block the request on it.
    await orchestrator.wait(job_id, limit_sec=CANCEL_WAIT_SEC)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))


@router.post("/{job_id}/approve", response_model=JobOut)
async def approve_job(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """Approve & Push (autonomy `propose`): same checks as an automatic push."""
    await _job_row(db, job_id)
    await orchestrator.approve(job_id)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))


@router.post("/{job_id}/discard", response_model=JobOut)
async def discard_job(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """Drop a proposal: the job is cancelled and its worktree removed."""
    await _job_row(db, job_id)
    await orchestrator.discard(job_id)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))


async def _thread_out(db: AsyncSession, job_id: int, row: JobThread) -> JobThreadOut:
    _, _, mr = await _job_row(db, job_id)
    return JobThreadOut.from_model(row, mr.web_url if mr else None)


@router.patch("/{job_id}/threads/{thread_id}", response_model=JobThreadOut)
async def edit_thread_reply(
    job_id: int,
    thread_id: int,
    body: JobThreadUpdate,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobThreadOut:
    """Edit a draft reply before publishing it."""
    row = await orchestrator.edit_reply(job_id, thread_id, body.reply_markdown)
    return await _thread_out(db, job_id, row)


@router.post("/{job_id}/threads/{thread_id}/publish", response_model=JobThreadOut)
async def publish_thread_reply(
    job_id: int,
    thread_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobThreadOut:
    """Publish one draft in its GitLab thread (never resolves the thread)."""
    row = await orchestrator.publish_reply(job_id, thread_id)
    return await _thread_out(db, job_id, row)


@router.post("/{job_id}/threads/{thread_id}/discard", response_model=JobThreadOut)
async def discard_thread_reply(
    job_id: int,
    thread_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobThreadOut:
    row = await orchestrator.discard_reply(job_id, thread_id)
    return await _thread_out(db, job_id, row)


@router.post("/{job_id}/retry-ci", response_model=JobOut)
async def retry_job_ci(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """`Rilancia job CI`: retry on GitLab the failed CI jobs of a stopped job."""
    await _job_row(db, job_id)
    await orchestrator.retry_ci(job_id)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))


@router.post("/{job_id}/resolve", response_model=JobOut)
async def resolve_job(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """`Segna risolta`: a needs_human job the human solved outside MaRa."""
    await _job_row(db, job_id)
    await orchestrator.resolve(job_id)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))


@router.post("/{job_id}/allow-approval", response_model=JobOut)
async def allow_job_approval(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobOut:
    """`Consenti approvazione`: a job held only by the diff guard waits for Approve & Push."""
    await _job_row(db, job_id)
    await orchestrator.allow_approval(job_id)
    db.expire_all()
    return JobOut.from_model(*await _job_row(db, job_id))
