"""CI failure triage (F3.1-4): deterministic, no LLM.

For every open CI event (`ci_failed`, `branch_ci_failed`) not yet triaged:
1. collect the failed jobs of the pipeline, following child/downstream
   pipelines up to depth 2; `allow_failure` jobs are ignored;
2. classify each job by `failure_reason`:
   - `script_failure` -> candidate for an agent session (step 7), with log excerpt;
   - infrastructure reasons -> retried once (the only GitLab action of step 4);
     a second failure -> needs_human;
   - a `script_failure` already retried at the agent's request (`retry_ci`) or by
     hand -> needs_human, not another session;
   - anything else -> needs_human;
   - jobs matching CI_GATE_JOB_PATTERNS (e.g. MR approval checks) fail on purpose
     until a human acts: no agent, no retry;
3. store one `ci_failures` row per job and the overall outcome in the event payload.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from loguru import logger
from sqlalchemy import delete, select

from app.ci.log_excerpt import MAX_TRACE_BYTES, log_excerpt
from app.ci.retry import CI_EVENT_KINDS, previous_retry, retry_ci_job
from app.db.base import utcnow
from app.db.models import (
    OPEN_EVENT_STATUSES,
    AutonomyLevel,
    CiFailure,
    CiJobDecision,
    CiJobRetry,
    CiTriageOutcome,
    Event,
    EventStatus,
    Repo,
    RetryRequester,
)
from app.errors import AppError
from app.events.store import event_payload
from app.gitlab.schemas import GitLabJob
from app.poller.context import PollerContext

INFRA_FAILURE_REASONS = frozenset(
    {
        "runner_system_failure",
        "stuck_or_timeout_failure",
        "api_failure",
        "scheduler_failure",
        "data_integrity_failure",
        "runner_unsupported",
        "unknown_failure",
    }
)
MAX_DOWNSTREAM_DEPTH = 2
_FINISHED_JOB_STATUSES = frozenset({"success", "failed", "canceled", "skipped", "manual"})


@dataclass(slots=True)
class JobTriage:
    project_id: int
    job: GitLabJob
    decision: CiJobDecision
    reason: str
    log_excerpt: str | None = None


@dataclass(slots=True)
class TriageSummary:
    triaged: int = 0
    # Retried attempts whose final status is not known yet.
    retries_pending: int = 0
    retries_resolved: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def classify(job: GitLabJob, gate_patterns: list[str]) -> tuple[CiJobDecision, str]:
    """Decision for one failed job, before knowing about previous retries."""
    if job.allow_failure:
        return CiJobDecision.IGNORED, "allow_failure"
    if any(fnmatchcase(job.name, pattern) for pattern in gate_patterns):
        return CiJobDecision.GATE, "job di controllo: passa solo dopo un'azione umana"
    reason = job.failure_reason or "unknown"
    if reason == "script_failure":
        return CiJobDecision.AGENT, "script_failure: candidato alla fix via agente"
    if reason in INFRA_FAILURE_REASONS:
        return CiJobDecision.RETRIED, f"{reason}: problema infrastrutturale"
    return CiJobDecision.NEEDS_HUMAN, f"failure_reason {reason!r} non gestito automaticamente"


def overall_outcome(jobs: list[JobTriage]) -> tuple[CiTriageOutcome, str]:
    decisions = {j.decision for j in jobs}

    def names(decision: CiJobDecision) -> str:
        return ", ".join(j.job.name for j in jobs if j.decision is decision)

    if CiJobDecision.AGENT in decisions:
        return CiTriageOutcome.AGENT, f"da correggere: {names(CiJobDecision.AGENT)}"
    if CiJobDecision.NEEDS_HUMAN in decisions:
        return (
            CiTriageOutcome.NEEDS_HUMAN,
            f"richiede intervento: {names(CiJobDecision.NEEDS_HUMAN)}",
        )
    if CiJobDecision.RETRIED in decisions:
        return CiTriageOutcome.RETRYING, f"retry in corso: {names(CiJobDecision.RETRIED)}"
    if CiJobDecision.RETRY_SUGGESTED in decisions:
        return (
            CiTriageOutcome.RETRY_SUGGESTED,
            f"retry consigliato (autonomia observe o repo senza clone): "
            f"{names(CiJobDecision.RETRY_SUGGESTED)}",
        )
    if CiJobDecision.GATE in decisions:
        return CiTriageOutcome.WAITING, f"in attesa di azione umana: {names(CiJobDecision.GATE)}"
    return CiTriageOutcome.NEEDS_HUMAN, "pipeline fallita senza job falliti da analizzare"


async def collect_failed_jobs(
    ctx: PollerContext, project_id: int, pipeline_id: int, depth: int = 0
) -> list[tuple[int, GitLabJob]]:
    """(project_id, job) for the pipeline and its failed child/downstream pipelines."""
    jobs = [(project_id, job) for job in await ctx.gitlab.list_failed_jobs(project_id, pipeline_id)]
    if depth >= MAX_DOWNSTREAM_DEPTH:
        return jobs
    for bridge in await ctx.gitlab.list_bridges(project_id, pipeline_id):
        downstream = bridge.downstream_pipeline
        if downstream is not None and downstream.status == "failed":
            jobs += await collect_failed_jobs(ctx, downstream.project_id, downstream.id, depth + 1)
    return jobs


def _can_act(repo: Repo, event: Event, default_autonomy: str) -> bool:
    autonomy = repo.autonomy_level or default_autonomy
    return (
        repo.enabled and event.status != EventStatus.UNMAPPED and autonomy != AutonomyLevel.OBSERVE
    )


async def _previous_retry(ctx: PollerContext, job: GitLabJob) -> CiJobRetry | None:
    async with ctx.sessionmaker() as db:
        return await previous_retry(
            db, ci_job_id=job.id, pipeline_id=job.pipeline.id, job_name=job.name
        )


async def _record_result(ctx: PollerContext, retry: CiJobRetry, job: GitLabJob) -> None:
    """The retried attempt failed again: its final status, for the dashboard and audit."""
    async with ctx.sessionmaker() as db:
        row = await db.get(CiJobRetry, retry.id)
        if row is not None and row.result_status is None:
            row.result_status = job.status
            await db.commit()


async def _retry_once(ctx: PollerContext, project_id: int, job: GitLabJob) -> JobTriage:
    try:
        retried = await retry_ci_job(
            ctx.sessionmaker,
            ctx.gitlab,
            project_id=project_id,
            ci_job_id=job.id,
            pipeline_id=job.pipeline.id,
            job_name=job.name,
            requested_by=RetryRequester.TRIAGE,
        )
    except AppError as exc:
        return JobTriage(
            project_id, job, CiJobDecision.NEEDS_HUMAN, f"retry non riuscito: {exc.message}"
        )
    return JobTriage(
        project_id, job, CiJobDecision.RETRIED, f"{job.failure_reason}: retry {retried.text}"
    )


async def _triage_job(
    ctx: PollerContext, project_id: int, job: GitLabJob, can_act: bool
) -> JobTriage:
    decision, reason = classify(job, ctx.settings.ci_gate_job_patterns_list)
    if decision is CiJobDecision.AGENT:
        previous = await _previous_retry(ctx, job)
        if previous is not None and previous.requested_by != RetryRequester.TRIAGE:
            await _record_result(ctx, previous, job)
            agent = previous.requested_by == RetryRequester.AGENT
            who = "su richiesta dell'agente" if agent else "a mano"
            return JobTriage(
                project_id,
                job,
                CiJobDecision.NEEDS_HUMAN,
                f"{job.failure_reason}: fallito di nuovo dopo il rilancio {who}",
            )
        try:
            trace = await ctx.gitlab.get_job_trace(project_id, job.id, max_bytes=MAX_TRACE_BYTES)
        except AppError as exc:
            return JobTriage(
                project_id, job, decision, f"{reason} (log non disponibile: {exc.message})"
            )
        return JobTriage(project_id, job, decision, reason, log_excerpt(trace))
    if decision is not CiJobDecision.RETRIED:
        return JobTriage(project_id, job, decision, reason)

    previous = await _previous_retry(ctx, job)
    if previous is not None:
        await _record_result(ctx, previous, job)
        return JobTriage(
            project_id,
            job,
            CiJobDecision.NEEDS_HUMAN,
            f"{job.failure_reason}: fallito di nuovo dopo il retry (problema infrastrutturale)",
        )
    if not can_act:
        return JobTriage(project_id, job, CiJobDecision.RETRY_SUGGESTED, reason)
    return await _retry_once(ctx, project_id, job)


async def triage_event(ctx: PollerContext, event_id: int) -> CiTriageOutcome | None:
    async with ctx.sessionmaker() as db:
        event = await db.get(Event, event_id)
        repo = await db.get(Repo, event.repo_id) if event is not None else None
        if event is None or repo is None or repo.gitlab_project_id is None:
            return None
        payload = event_payload(event)
        can_act = _can_act(repo, event, ctx.settings.default_autonomy)
        project_id = repo.gitlab_project_id
    pipeline_id = payload.get("pipeline_id")
    if not isinstance(pipeline_id, int):
        return None

    jobs = [
        await _triage_job(ctx, job_project_id, job, can_act)
        for job_project_id, job in await collect_failed_jobs(ctx, project_id, pipeline_id)
    ]
    outcome, reason = overall_outcome(jobs)

    async with ctx.sessionmaker() as db:
        event = await db.get(Event, event_id)
        if event is None:
            return None
        await db.execute(delete(CiFailure).where(CiFailure.event_id == event_id))
        for item in jobs:
            db.add(
                CiFailure(
                    event_id=event_id,
                    project_id=item.project_id,
                    pipeline_id=item.job.pipeline.id,
                    ci_job_id=item.job.id,
                    name=item.job.name,
                    stage=item.job.stage,
                    failure_reason=item.job.failure_reason,
                    allow_failure=item.job.allow_failure,
                    web_url=item.job.web_url,
                    decision=item.decision,
                    reason=item.reason,
                    log_excerpt=item.log_excerpt,
                )
            )
        payload = event_payload(event)
        payload["triage"] = {
            "outcome": outcome,
            "reason": reason,
            "at": utcnow().isoformat(),
            "jobs": len(jobs),
        }
        event.payload_json = json.dumps(payload, default=str)
        await db.commit()
    logger.bind(event_id=event_id, project=project_id).info(
        "CI triage: {outcome} ({reason})", outcome=outcome, reason=reason
    )
    return outcome


async def _refresh_pending_retries(ctx: PollerContext) -> int:
    """Record the final status of retried attempts (for the dashboard and audit)."""
    async with ctx.sessionmaker() as db:
        pending = (
            await db.scalars(
                select(CiJobRetry).where(
                    CiJobRetry.result_status.is_(None), CiJobRetry.new_ci_job_id.is_not(None)
                )
            )
        ).all()
        resolved = 0
        for row in pending:
            assert row.new_ci_job_id is not None
            job = await ctx.gitlab.get_job(row.project_id, row.new_ci_job_id)
            if job.status in _FINISHED_JOB_STATUSES:
                row.result_status = job.status
                resolved += 1
        await db.commit()
    return resolved


async def triage_pending(ctx: PollerContext) -> TriageSummary:
    summary = TriageSummary()
    async with ctx.sessionmaker() as db:
        candidates = (
            await db.scalars(
                select(Event).where(
                    Event.kind.in_(CI_EVENT_KINDS), Event.status.in_(OPEN_EVENT_STATUSES)
                )
            )
        ).all()
        todo = [e.id for e in candidates if "triage" not in event_payload(e)]
    for event_id in todo:
        try:
            outcome = await triage_event(ctx, event_id)
        except AppError as exc:
            summary.errors.append(f"evento {event_id}: {exc.message}")
            logger.bind(event_id=event_id).warning("CI triage failed: {m}", m=exc.message)
            continue
        if outcome is not None:
            summary.triaged += 1
            summary.outcomes[outcome] = summary.outcomes.get(outcome, 0) + 1
    try:
        summary.retries_resolved = await _refresh_pending_retries(ctx)
    except AppError as exc:
        summary.errors.append(f"stato dei retry: {exc.message}")
    async with ctx.sessionmaker() as db:
        summary.retries_pending = len(
            (
                await db.scalars(select(CiJobRetry.id).where(CiJobRetry.result_status.is_(None)))
            ).all()
        )
    return summary


def triage_payload(event: Event) -> dict[str, Any] | None:
    value = event_payload(event).get("triage")
    return value if isinstance(value, dict) else None
