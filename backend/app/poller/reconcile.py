"""Reconcile loop (F2b): the source of truth for every MR I authored.

Each MR is reconciled in two phases: first everything is fetched from GitLab,
then a short DB transaction upserts the MR, records new events and marks
events whose condition went away as obsolete.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import utcnow
from app.db.models import EventKind, EventSource, Job, JobStatus, MergeRequest, Repo
from app.errors import AppError
from app.events import fingerprints
from app.events.store import close_stale_events, record_event
from app.events.threads import active_threads
from app.gitlab.schemas import GitLabMergeRequest, GitLabMergeRequestDetail
from app.poller.context import PollerContext
from app.repos.service import scan_repos

NO_AUTOFIX_LABEL = "no-autofix"
_FINISHED_JOB_STATUSES = (
    JobStatus.PUSHED,
    JobStatus.DONE,
    JobStatus.NEEDS_HUMAN,
    JobStatus.FAILED,
    JobStatus.SUPERSEDED,
)


@dataclass(slots=True)
class PlannedEvent:
    kind: EventKind
    fingerprint: str
    payload: dict[str, Any]


@dataclass(slots=True)
class ReconcileResult:
    project_id: int
    iid: int
    paused_reason: str | None = None
    new_events: list[str] = field(default_factory=list)
    obsolete_events: int = 0


def paused_reason(mr: GitLabMergeRequest, include_drafts: bool) -> str | None:
    if mr.source_project_id is not None and mr.source_project_id != mr.project_id:
        return "fork (fuori scope in v1)"
    if NO_AUTOFIX_LABEL in mr.labels:
        return f"label {NO_AUTOFIX_LABEL}"
    if mr.draft and not include_drafts:
        return "draft"
    return None


async def _ensure_repo(db: AsyncSession, project_id: int, path: str | None) -> Repo:
    repo = await db.scalar(select(Repo).where(Repo.gitlab_project_id == project_id))
    if repo is None and path:
        repo = await db.scalar(select(Repo).where(Repo.path_with_namespace == path))
        if repo is not None:
            repo.gitlab_project_id = project_id
    if repo is None:
        # Unknown project: registered unmapped, the next repo scan may find a clone.
        repo = Repo(
            path_with_namespace=path or f"project-{project_id}", gitlab_project_id=project_id
        )
        db.add(repo)
        await db.flush()
    return repo


async def _general_notes_since(ctx: PollerContext, project_id: int, iid: int) -> datetime:
    """F4: general comments count only after the last finished job on the MR.

    Before any job, fall back to a fixed lookback from now.
    """
    async with ctx.sessionmaker() as db:
        last_job_end = await db.scalar(
            select(func.max(Job.ended_at))
            .join(MergeRequest, Job.mr_id == MergeRequest.id)
            .join(Repo, MergeRequest.repo_id == Repo.id)
            .where(
                Repo.gitlab_project_id == project_id,
                MergeRequest.iid == iid,
                Job.status.in_(_FINISHED_JOB_STATUSES),
            )
        )
    if last_job_end is not None:
        return last_job_end
    return utcnow() - timedelta(hours=ctx.settings.general_notes_lookback_hours)


async def _plan_events(
    ctx: PollerContext, mr: GitLabMergeRequestDetail, me_id: int
) -> tuple[list[PlannedEvent], int]:
    """Fetch phase: the events that describe the MR right now + trusted threads count."""
    planned: list[PlannedEvent] = []
    pipeline = mr.head_pipeline
    if pipeline is not None and pipeline.status == "failed" and pipeline.sha == mr.sha:
        planned.append(
            PlannedEvent(
                EventKind.CI_FAILED,
                fingerprints.ci_failed(mr.project_id, mr.iid, pipeline.id),
                {
                    "pipeline_id": pipeline.id,
                    "pipeline_url": pipeline.web_url,
                    "sha": pipeline.sha,
                    "ref": pipeline.ref,
                },
            )
        )

    since = await _general_notes_since(ctx, mr.project_id, mr.iid)
    discussions = await ctx.gitlab.list_discussions(mr.project_id, mr.iid)
    threads: list[dict[str, Any]] = []
    for thread in active_threads(discussions, me_id, since):
        trusted = await ctx.is_trusted_author(
            mr.project_id, thread.last_author_id, thread.last_author_username
        )
        threads.append(
            {
                "discussion_id": thread.discussion_id,
                "last_note_id": thread.last_note_id,
                "author": thread.last_author_username,
                "resolvable": thread.resolvable,
                "has_position": thread.has_position,
                "trusted": trusted,
            }
        )
    trusted_count = sum(1 for t in threads if t["trusted"])
    if threads:
        planned.append(
            PlannedEvent(
                EventKind.REVIEW_THREADS,
                fingerprints.review_threads(
                    mr.project_id,
                    mr.iid,
                    [(t["discussion_id"], t["last_note_id"]) for t in threads],
                ),
                {
                    "threads": threads,
                    "trusted": trusted_count,
                    "untrusted": len(threads) - trusted_count,
                },
            )
        )

    if ctx.settings.enable_conflict_fix and has_conflicts(mr) and mr.sha:
        target = await ctx.gitlab.get_branch(mr.project_id, mr.target_branch)
        if target is not None:
            planned.append(
                PlannedEvent(
                    EventKind.CONFLICT,
                    fingerprints.conflict(mr.project_id, mr.iid, mr.sha, target.commit.id),
                    {
                        "sha": mr.sha,
                        "target_branch": mr.target_branch,
                        "target_sha": target.commit.id,
                    },
                )
            )
    return planned, trusted_count


def has_conflicts(mr: GitLabMergeRequestDetail) -> bool:
    """`detailed_merge_status` shows only the first failing check (Draft comes first)."""
    return mr.detailed_merge_status == "conflict" or mr.has_conflicts


def _apply_mr(row: MergeRequest, mr: GitLabMergeRequestDetail) -> None:
    pipeline = mr.head_pipeline
    row.title = mr.title
    row.web_url = mr.web_url
    row.source_branch = mr.source_branch
    row.target_branch = mr.target_branch
    row.head_sha = mr.sha
    row.is_draft = mr.draft
    row.head_pipeline_id = pipeline.id if pipeline else None
    row.head_pipeline_status = pipeline.status if pipeline else None
    row.detailed_merge_status = mr.detailed_merge_status
    row.has_conflicts = has_conflicts(mr)
    row.is_open = mr.state == "opened"
    row.is_fork = mr.source_project_id is not None and mr.source_project_id != mr.project_id
    row.labels_json = json.dumps(mr.labels)
    row.gitlab_updated_at = mr.updated_at
    row.last_reconciled_at = utcnow()


async def reconcile_merge_request(
    ctx: PollerContext,
    project_id: int,
    iid: int,
    *,
    source: EventSource = EventSource.RECONCILE,
    todo_id: int | None = None,
) -> ReconcileResult:
    result = ReconcileResult(project_id=project_id, iid=iid)
    async with ctx.mr_lock(project_id, iid):
        me = await ctx.current_user()
        mr = await ctx.gitlab.get_merge_request(project_id, iid)
        planned: list[PlannedEvent] = []
        trusted_threads = 0
        reason = paused_reason(mr, ctx.settings.include_draft_mrs)
        if mr.author.id != me.id:
            reason = "MR di un altro autore"
        if mr.state == "opened" and reason is None:
            planned, trusted_threads = await _plan_events(ctx, mr, me.id)
        result.paused_reason = reason

        async with ctx.sessionmaker() as db:
            repo = await _ensure_repo(db, project_id, mr.project_path)
            row = await db.scalar(
                select(MergeRequest).where(MergeRequest.repo_id == repo.id, MergeRequest.iid == iid)
            )
            if row is None:
                row = MergeRequest(repo_id=repo.id, iid=iid)
                db.add(row)
            _apply_mr(row, mr)
            row.paused_reason = reason
            row.active_threads_count = trusted_threads
            await db.flush()

            for event in planned:
                created = await record_event(
                    db,
                    kind=event.kind,
                    fingerprint=event.fingerprint,
                    repo_id=repo.id,
                    mr_id=row.id,
                    ref=mr.source_branch,
                    payload=event.payload,
                    source=source,
                    todo_id=todo_id,
                    unmapped=repo.local_path is None,
                )
                if created is not None:
                    result.new_events.append(event.fingerprint)
            result.obsolete_events = await close_stale_events(
                db, mr_id=row.id, keep={e.fingerprint for e in planned}
            )
            await db.commit()
    log = logger.bind(project=project_id, mr=iid)
    if result.new_events or result.obsolete_events:
        log.info(
            "Reconciled: {n} new events, {o} obsolete (paused={p})",
            n=len(result.new_events),
            o=result.obsolete_events,
            p=reason,
        )
    return result


@dataclass(slots=True)
class ReconcileAllSummary:
    merge_requests: int = 0
    new_events: int = 0
    obsolete_events: int = 0
    closed_merge_requests: int = 0
    errors: list[str] = field(default_factory=list)


async def _close_merge_requests_not_in(ctx: PollerContext, open_keys: set[tuple[int, int]]) -> int:
    closed = 0
    async with ctx.sessionmaker() as db:
        rows = (
            await db.execute(
                select(MergeRequest, Repo.gitlab_project_id)
                .join(Repo, MergeRequest.repo_id == Repo.id)
                .where(MergeRequest.is_open.is_(True))
            )
        ).all()
        for row, project_id in rows:
            if (project_id, row.iid) in open_keys:
                continue
            row.is_open = False
            await close_stale_events(db, mr_id=row.id, keep=())
            closed += 1
        await db.commit()
    return closed


async def reconcile_all(ctx: PollerContext) -> ReconcileAllSummary:
    summary = ReconcileAllSummary()
    mrs = await ctx.gitlab.list_my_open_merge_requests()
    summary.merge_requests = len(mrs)

    # Keep the repo mapping fresh (new clones, new MR projects) at every cycle.
    async with ctx.sessionmaker() as db:
        await scan_repos(db, ctx.gitlab, ctx.settings, merge_requests=mrs)

    for mr in mrs:
        try:
            result = await reconcile_merge_request(ctx, mr.project_id, mr.iid)
        except AppError as exc:
            summary.errors.append(f"{mr.project_path}!{mr.iid}: {exc.message}")
            logger.bind(project=mr.project_id, mr=mr.iid).warning(
                "Reconcile failed: {msg}", msg=exc.message
            )
            continue
        summary.new_events += len(result.new_events)
        summary.obsolete_events += result.obsolete_events

    summary.closed_merge_requests = await _close_merge_requests_not_in(
        ctx, {(mr.project_id, mr.iid) for mr in mrs}
    )
    return summary
