"""Branch pipelines loop (F2c): failed pipelines on my branches without an MR.

Two sources: pipelines I triggered on a branch, and tag pipelines (whoever
created the tag, e.g. a release bot) whose commit is still the head of an
unprotected branch. Both become `branch_ci_failed` events on the branch: the fix
is pushed there, the tag is never touched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from fnmatch import fnmatchcase
from typing import Any

from loguru import logger
from sqlalchemy import select

from app.db.base import utcnow
from app.db.models import Event, EventKind, EventSource, Repo
from app.errors import AppError
from app.events import fingerprints
from app.events.store import close_stale_events, event_payload, record_event, watched_events
from app.gitlab.schemas import GitLabPipeline
from app.poller.context import PollerContext

# MR pipelines belong to the reconcile loop; scheduled ones run on behalf of nobody.
SKIPPED = "skipped"
_EXCLUDED_SOURCES = frozenset({"merge_request_event", "schedule", "parent_pipeline"})


@dataclass(slots=True)
class BranchScanSummary:
    repos: int = 0
    failed_branches: int = 0
    new_events: int = 0
    obsolete_events: int = 0
    errors: list[str] = field(default_factory=list)


def is_protected(branch: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(branch, pattern) for pattern in patterns)


def newest_failed_per_ref(pipelines: list[GitLabPipeline]) -> dict[str, GitLabPipeline]:
    newest: dict[str, GitLabPipeline] = {}
    for pipeline in pipelines:
        if pipeline.ref.startswith("refs/") or pipeline.source in _EXCLUDED_SOURCES:
            continue
        current = newest.get(pipeline.ref)
        if current is None or pipeline.id > current.id:
            newest[pipeline.ref] = pipeline
    return newest


async def still_failing(
    ctx: PollerContext, project_id: int, ref: str, pipeline_id: int, sha: str
) -> str | None:
    """The branch head to fix from if the failure still stands, None otherwise.

    It stands when the pipeline is the latest that actually ran on the branch,
    nothing newer ran on the head, and no MR is open from the branch. Skipped
    pipelines (`[skip ci]` commits, e.g. a release bot bumping the version)
    verified nothing: they neither supersede the failure nor block it, and the
    job then starts from the current head. A missing branch also covers tags
    (their pipelines have the tag name as `ref`).
    """
    # `ref=<branch>` also returns the branch's MR pipelines: keep exact matches only.
    recent = [p for p in await ctx.gitlab.list_pipelines(project_id, ref=ref) if p.ref == ref]
    ran = [p for p in recent if p.status != SKIPPED]
    latest = max(ran, key=lambda p: p.id, default=None)
    if latest is None or latest.id != pipeline_id or latest.status != "failed":
        return None
    branch = await ctx.gitlab.get_branch(project_id, ref)
    if branch is None:
        return None
    head = branch.commit.id
    if head != sha:
        on_head = [p for p in recent if p.sha == head]
        if not on_head or any(p.status != SKIPPED for p in on_head):
            return None  # the head moved and its CI ran (or has not started yet)
    if await ctx.gitlab.list_open_merge_requests_for_branch(project_id, ref):
        return None
    return head


async def tag_still_failing(
    ctx: PollerContext,
    project_id: int,
    tag: str,
    pipeline_id: int,
    sha: str,
    skip: list[str],
) -> str | None:
    """The branch to fix on if the tag pipeline failure still stands, None otherwise.

    It stands when the pipeline is the latest that ran on the tag and its commit
    is still the head of a branch outside `skip` (excluded or protected patterns)
    with no open MR. The branch comes from the branch pipelines on the same sha
    (e.g. the `[skip ci]` release commit's skipped pipeline): the token cannot
    read a commit's refs.
    """
    recent = [
        p
        for p in await ctx.gitlab.list_pipelines(project_id, ref=tag, scope="tags")
        if p.ref == tag
    ]
    ran = [p for p in recent if p.status != SKIPPED]
    latest = max(ran, key=lambda p: p.id, default=None)
    if latest is None or latest.id != pipeline_id or latest.status != "failed":
        return None
    on_sha = await ctx.gitlab.list_pipelines(project_id, sha=sha, scope="branches")
    refs = sorted({p.ref for p in on_sha if p.sha == sha and not p.ref.startswith("refs/")})
    for ref in refs:
        if is_protected(ref, skip):
            continue
        branch = await ctx.gitlab.get_branch(project_id, ref)
        if branch is None or branch.commit.id != sha:
            continue
        if await ctx.gitlab.list_open_merge_requests_for_branch(project_id, ref):
            continue
        return ref
    return None


async def _protected_patterns(ctx: PollerContext, project_id: int) -> list[str]:
    patterns = list(ctx.settings.protected_branch_patterns_list)
    try:
        patterns += [b.name for b in await ctx.gitlab.list_protected_branches(project_id)]
    except AppError as exc:
        # The local list (default: main) still applies.
        logger.bind(project=project_id).warning(
            "Protected branches unavailable, using local patterns only: {msg}", msg=exc.message
        )
    return patterns


def _payload(pipeline: GitLabPipeline, head: str) -> dict[str, Any]:
    return {
        "pipeline_id": pipeline.id,
        "pipeline_url": pipeline.web_url,
        # The job starts from the branch head (newer [skip ci] commits included).
        "sha": head,
        "pipeline_sha": pipeline.sha,
        "ref": pipeline.ref,
        "source": pipeline.source,
        "updated_at": pipeline.updated_at,
    }


def _tag_payload(pipeline: GitLabPipeline, branch: str) -> dict[str, Any]:
    # The tag's commit is the branch head: the job starts from it.
    return {**_payload(pipeline, pipeline.sha), "ref": branch, "tag": pipeline.ref}


async def scan_repo_branches(
    ctx: PollerContext, repo_id: int, project_id: int
) -> tuple[int, int, int]:
    """Returns (failed branches confirmed, new events, obsolete events) for one repo."""
    me = await ctx.current_user()
    since = (utcnow() - timedelta(hours=ctx.settings.branch_pipelines_lookback_hours)).isoformat()
    failed = await ctx.gitlab.list_pipelines(
        project_id, username=me.username, status="failed", updated_after=since
    )
    candidates = newest_failed_per_ref(failed)
    # Tags: no author filter, they are usually created by a release bot.
    failed_tags = await ctx.gitlab.list_pipelines(
        project_id, scope="tags", status="failed", updated_after=since
    )
    tag_candidates = newest_failed_per_ref(failed_tags)

    async with ctx.sessionmaker() as db:
        open_events = (
            await db.scalars(
                select(Event).where(
                    Event.repo_id == repo_id,
                    Event.kind == EventKind.BRANCH_CI_FAILED,
                    watched_events(),
                )
            )
        ).all()
        # Watched events outside the lookback window are re-checked individually.
        payloads = [(e.ref, event_payload(e)) for e in open_events if e.ref]
        to_recheck = [
            (ref, payload)
            for ref, payload in payloads
            if "tag" not in payload and ref not in candidates
        ]
        tags_to_recheck = [
            (ref, payload)
            for ref, payload in payloads
            if isinstance(payload.get("tag"), str) and payload["tag"] not in tag_candidates
        ]

    excluded = ctx.settings.branch_pipelines_exclude_list
    candidates = {ref: p for ref, p in candidates.items() if not is_protected(ref, excluded)}
    confirmed: list[tuple[GitLabPipeline, str]] = []
    protected = (
        await _protected_patterns(ctx, project_id)
        if candidates or tag_candidates or tags_to_recheck
        else []
    )
    for ref, pipeline in candidates.items():
        if is_protected(ref, protected):
            continue
        if head := await still_failing(ctx, project_id, ref, pipeline.id, pipeline.sha):
            confirmed.append((pipeline, head))
    keep = {fingerprints.branch_ci_failed(project_id, p.ref, p.id) for p, _ in confirmed}
    for ref, payload in to_recheck:
        pipeline_id = payload.get("pipeline_id")
        sha = payload.get("pipeline_sha") or payload.get("sha")
        if (
            not is_protected(ref, excluded)
            and isinstance(pipeline_id, int)
            and isinstance(sha, str)
            and await still_failing(ctx, project_id, ref, pipeline_id, sha)
        ):
            keep.add(fingerprints.branch_ci_failed(project_id, ref, pipeline_id))

    skip = excluded + protected
    confirmed_tags: list[tuple[GitLabPipeline, str]] = []
    for tag, pipeline in tag_candidates.items():
        if branch := await tag_still_failing(ctx, project_id, tag, pipeline.id, pipeline.sha, skip):
            confirmed_tags.append((pipeline, branch))
    keep |= {fingerprints.branch_ci_failed(project_id, b, p.id) for p, b in confirmed_tags}
    for ref, payload in tags_to_recheck:
        pipeline_id = payload.get("pipeline_id")
        sha = payload.get("pipeline_sha")
        if (
            isinstance(pipeline_id, int)
            and isinstance(sha, str)
            and await tag_still_failing(ctx, project_id, payload["tag"], pipeline_id, sha, skip)
            == ref
        ):
            keep.add(fingerprints.branch_ci_failed(project_id, ref, pipeline_id))

    new_events = 0
    async with ctx.sessionmaker() as db:
        for pipeline, head in confirmed:
            created = await record_event(
                db,
                kind=EventKind.BRANCH_CI_FAILED,
                fingerprint=fingerprints.branch_ci_failed(project_id, pipeline.ref, pipeline.id),
                repo_id=repo_id,
                mr_id=None,
                ref=pipeline.ref,
                payload=_payload(pipeline, head),
                source=EventSource.RECONCILE,
            )
            new_events += created is not None
        for pipeline, branch in confirmed_tags:
            created = await record_event(
                db,
                kind=EventKind.BRANCH_CI_FAILED,
                fingerprint=fingerprints.branch_ci_failed(project_id, branch, pipeline.id),
                repo_id=repo_id,
                mr_id=None,
                ref=branch,
                payload=_tag_payload(pipeline, branch),
                source=EventSource.RECONCILE,
            )
            new_events += created is not None
        obsolete = await close_stale_events(
            db, repo_id=repo_id, kinds=[EventKind.BRANCH_CI_FAILED], keep=keep
        )
        await db.commit()
    return len(keep), new_events, obsolete


async def scan_branch_pipelines(ctx: PollerContext) -> BranchScanSummary:
    summary = BranchScanSummary()
    async with ctx.sessionmaker() as db:
        repos = (
            await db.execute(
                select(Repo.id, Repo.gitlab_project_id, Repo.path_with_namespace).where(
                    Repo.enabled.is_(True),
                    Repo.gitlab_project_id.is_not(None),
                    Repo.local_path.is_not(None),
                )
            )
        ).all()
    for repo_id, project_id, path in repos:
        summary.repos += 1
        try:
            failed, new, obsolete = await scan_repo_branches(ctx, repo_id, project_id)
        except AppError as exc:
            summary.errors.append(f"{path}: {exc.message}")
            logger.bind(project=project_id).warning("Branch scan failed: {m}", m=exc.message)
            continue
        summary.failed_branches += failed
        summary.new_events += new
        summary.obsolete_events += obsolete
    return summary
