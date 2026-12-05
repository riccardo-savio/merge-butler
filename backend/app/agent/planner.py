"""Job planner: turns ready events into queued jobs.

An event is ready when:
- CI (step 7): its triage says `agent` (a `script_failure` job);
- review threads (step 9): at least one active thread by a trusted author
  (the others are never shown to the agent);
- conflict with the target branch (step 12): only with ENABLE_CONFLICT_FIX.
Guardrails (F8), per MR and per branch for jobs without MR:
- max 1 job per fingerprint (the event moves to `merged_into_job`);
- one active job per MR; ready events of the same MR are coalesced into one
  job (CI + threads in a single prompt);
- consecutive CI fixes and MAX_JOBS_PER_MR_PER_DAY (see `guards`);
- kill switch `paused`, QUIET_HOURS and an unavailable agent driver (failed startup
  check): events keep being recorded, no job;
- repos in `observe`, disabled or without clone are never acted upon.
A manual start from the dashboard ignores kill switch, quiet hours, the daily
limit and the consecutive-CI guard: it is the human reset of F8.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.guards import consecutive_ci_reason, in_quiet_hours, jobs_last_day
from app.ci.triage import CI_EVENT_KINDS, triage_payload
from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    AppSetting,
    AutonomyLevel,
    CiTriageOutcome,
    Event,
    EventKind,
    EventStatus,
    Job,
    JobStatus,
    MergeRequest,
    Repo,
)
from app.errors import ValidationError
from app.events.store import event_payload
from app.notify import notify

PAUSED_KEY = "paused"
SALVAGED_DIR = "salvaged"
PLANNED_KINDS = (*CI_EVENT_KINDS, EventKind.REVIEW_THREADS, EventKind.CONFLICT)
# A job in these states blocks new jobs on the same MR / branch.
BUSY_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.VERIFYING)


@dataclass(slots=True)
class PlanSummary:
    paused: bool = False
    quiet_hours: bool = False
    # Why the agent driver cannot run (its startup check failed): no job meanwhile.
    unavailable: str | None = None
    ready: int = 0
    created: int = 0
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str, count: int = 1) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + count


async def is_paused(db: AsyncSession) -> bool:
    row = await db.get(AppSetting, PAUSED_KEY)
    return row is not None and row.value == "true"


async def set_paused(db: AsyncSession, paused: bool) -> None:
    row = await db.get(AppSetting, PAUSED_KEY)
    if row is None:
        db.add(AppSetting(key=PAUSED_KEY, value="true" if paused else "false"))
    else:
        row.value = "true" if paused else "false"
    await db.commit()
    logger.info("Agent sessions {state}", state="paused" if paused else "resumed")


async def _busy(db: AsyncSession, event: Event) -> bool:
    query = select(Job.id).where(Job.status.in_(BUSY_JOB_STATUSES))
    if event.mr_id is not None:
        query = query.where(Job.mr_id == event.mr_id)
    else:
        query = query.where(Job.repo_id == event.repo_id, Job.ref == event.ref)
    return await db.scalar(query.limit(1)) is not None


def trusted_threads(event: Event) -> list[dict[str, Any]]:
    threads = event_payload(event).get("threads")
    if not isinstance(threads, list):
        return []
    return [t for t in threads if isinstance(t, dict) and t.get("trusted") is True]


def _not_ready(event: Event) -> str | None:
    if event.kind == EventKind.CONFLICT:
        return None if event.mr_id is not None else "conflitto senza MR"
    if event.kind == EventKind.REVIEW_THREADS:
        if event.mr_id is None:
            return "thread senza MR"
        return None if trusted_threads(event) else "thread solo da autori non fidati"
    if event.kind not in CI_EVENT_KINDS:
        return f"eventi {event.kind} non ancora gestiti dall'agente"
    triage = triage_payload(event)
    if triage is None:
        return "triage CI non ancora eseguito"
    if triage.get("outcome") != CiTriageOutcome.AGENT:
        return f"esito del triage: {triage.get('outcome')}"
    return None


async def blocking_reason(db: AsyncSession, event: Event, settings: Settings) -> str | None:
    """Why the event cannot become a job now; None when it can."""
    if event.status != EventStatus.NEW or event.job_id is not None:
        return f"evento in stato {event.status}"
    if reason := _not_ready(event):
        return reason
    if event.kind == EventKind.CONFLICT and not settings.enable_conflict_fix:
        return "flusso conflitti disattivato (ENABLE_CONFLICT_FIX)"
    repo = await db.get(Repo, event.repo_id)
    if repo is None or not repo.local_path:
        return "progetto senza clone locale"
    if not repo.enabled:
        return "repo disabilitato"
    if (repo.autonomy_level or settings.default_autonomy) == AutonomyLevel.OBSERVE:
        return "autonomia observe"
    if event.mr_id is not None:
        mr = await db.get(MergeRequest, event.mr_id)
        if mr is None or not mr.is_open:
            return "MR non più aperta"
        if mr.paused_reason:
            return f"MR in pausa: {mr.paused_reason}"
    elif not event.ref:
        return "evento senza branch"
    if await _busy(db, event):
        return "c'è già un job attivo su questa MR/branch"
    return None


def _group_key(event: Event) -> tuple[Any, ...]:
    if event.mr_id is not None:
        return ("mr", event.mr_id)
    return ("branch", event.repo_id, event.ref)


async def create_job(db: AsyncSession, events: list[Event], driver: str) -> Job:
    """One job for ready events of the same MR / branch (coalesced)."""
    first = events[0]
    ref = first.ref
    if first.mr_id is not None:
        mr = await db.get(MergeRequest, first.mr_id)
        ref = mr.source_branch if mr is not None else ref
    kinds = list(dict.fromkeys(e.kind for e in events))
    job = Job(
        mr_id=first.mr_id,
        repo_id=first.repo_id,
        ref=ref,
        kinds_json=json.dumps(kinds),
        driver=driver,
        status=JobStatus.QUEUED,
        created_at=utcnow(),
    )
    db.add(job)
    await db.flush()
    for event in events:
        event.status = EventStatus.MERGED_INTO_JOB
        event.job_id = job.id
    await db.commit()
    logger.bind(job_id=job.id, events=[e.id for e in events]).info(
        "Job queued for {kinds} on {ref}", kinds=",".join(kinds), ref=ref
    )
    return job


async def _ready_siblings(db: AsyncSession, event: Event) -> list[Event]:
    """Other ready events of the same MR / branch, coalesced with `event`."""
    query = select(Event).where(
        Event.status == EventStatus.NEW,
        Event.kind.in_(PLANNED_KINDS),
        Event.id != event.id,
    )
    if event.mr_id is not None:
        query = query.where(Event.mr_id == event.mr_id)
    else:
        query = query.where(
            Event.mr_id.is_(None), Event.repo_id == event.repo_id, Event.ref == event.ref
        )
    return [e for e in (await db.scalars(query.order_by(Event.id))).all() if not _not_ready(e)]


def resolve_seed_patch(raw: str, settings: Settings) -> Path:
    """A seed patch must be a regular file directly under `<run_dir>/salvaged/`."""
    root = (settings.run_path / SALVAGED_DIR).resolve()
    path = (root / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
    if path.parent != root or not path.is_file() or path.suffix != ".patch":
        raise ValidationError(f"Patch non valida: deve essere un file .patch in {root}")
    return path


async def create_job_for_event(
    db: AsyncSession, event_id: int, settings: Settings, *, seed_patch: str | None = None
) -> Job:
    """Manual start (dashboard, `make smoke`): the human reset of the F8 guardrails.

    Same checks as the planner except kill switch, quiet hours, daily limit and
    consecutive-CI guard. Other ready events of the same MR join the job.
    """
    event = await db.get(Event, event_id)
    if event is None:
        raise ValidationError(f"Evento {event_id} non trovato")
    seed = str(resolve_seed_patch(seed_patch, settings)) if seed_patch else None
    if reason := await blocking_reason(db, event, settings):
        raise ValidationError(f"Impossibile avviare un job: {reason}")
    job = await create_job(db, [event, *await _ready_siblings(db, event)], settings.agent_driver)
    if seed:
        job.seed_patch = seed
        await db.commit()
    return job


async def _mark_guard(db: AsyncSession, event: Event, reason: str, settings: Settings) -> None:
    """Record why the event is held back; the first time, notify (needs_human)."""
    payload = event_payload(event)
    if (payload.get("guard") or {}).get("reason") == reason:
        return
    payload["guard"] = {"reason": reason, "at": utcnow().isoformat()}
    event.payload_json = json.dumps(payload, default=str)
    await db.commit()
    logger.bind(event_id=event.id).warning("Event held back: {r}", r=reason)
    await notify(settings, "MaRa: serve un intervento", reason)


async def plan_jobs(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    enqueue: Callable[[int], None],
    *,
    unavailable: str | None = None,
) -> PlanSummary:
    """`unavailable`: the agent driver's failed check; events wait, as with `paused`."""
    summary = PlanSummary(quiet_hours=in_quiet_hours(settings.quiet_hours), unavailable=unavailable)
    async with sessionmaker() as db:
        summary.paused = await is_paused(db)
        events = (
            await db.scalars(
                select(Event)
                .where(Event.kind.in_(PLANNED_KINDS), Event.status == EventStatus.NEW)
                .order_by(Event.created_at, Event.id)
            )
        ).all()
        groups: dict[tuple[Any, ...], list[Event]] = {}
        for event in events:
            if _not_ready(event) is None:
                groups.setdefault(_group_key(event), []).append(event)
        for group in groups.values():
            summary.ready += len(group)
            if summary.paused or summary.quiet_hours or summary.unavailable:
                continue
            ready: list[Event] = []
            for event in group:
                if reason := await blocking_reason(db, event, settings):
                    summary.skip(reason)
                elif reason := await consecutive_ci_reason(db, event):
                    summary.skip("correzioni CI consecutive")
                    await _mark_guard(db, event, reason, settings)
                else:
                    ready.append(event)
            if not ready:
                continue
            if await jobs_last_day(db, ready[0]) >= settings.max_jobs_per_mr_per_day:
                summary.skip(f"oltre {settings.max_jobs_per_mr_per_day} job in 24 h", len(ready))
                continue
            job = await create_job(db, ready, settings.agent_driver)
            summary.created += 1
            enqueue(job.id)
    return summary
