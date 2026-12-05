from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import (
    Event,
    EventKind,
    EventStatus,
    Job,
    JobEvent,
    JobStatus,
    JobThread,
    MergeRequest,
    Repo,
    ThreadClass,
    ThreadReplyStatus,
)
from app.poller.context import PollerContext
from app.poller.reconcile import reconcile_all, reconcile_merge_request
from tests.factories import (
    BOT,
    GUEST,
    ME,
    PROJECT_ID,
    PROJECT_PATH,
    REVIEWER,
    branch,
    discussion,
    member,
    merge_request,
    note,
    pipeline,
)

MR_URL = f"/projects/{PROJECT_ID}/merge_requests/42"
SHA = "a" * 40


@pytest.fixture
async def mapped_repo(sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path) -> Repo:
    async with sessionmaker() as db:
        repo = Repo(
            gitlab_project_id=PROJECT_ID, path_with_namespace=PROJECT_PATH, local_path=str(tmp_path)
        )
        db.add(repo)
        await db.commit()
        return repo


@pytest.fixture
def gitlab_api(gitlab_mock: respx.MockRouter) -> respx.MockRouter:
    gitlab_mock.get("/user").respond(json=ME)
    gitlab_mock.get(f"{MR_URL}/discussions").respond(json=[])
    gitlab_mock.get(f"/projects/{PROJECT_ID}/members/all/{REVIEWER['id']}").respond(
        json=member(REVIEWER, 30)
    )
    gitlab_mock.get(f"/projects/{PROJECT_ID}/members/all/{GUEST['id']}").respond(
        json=member(GUEST, 10)
    )
    return gitlab_mock


async def events(sessionmaker: async_sessionmaker[AsyncSession]) -> list[Event]:
    async with sessionmaker() as db:
        return list((await db.scalars(select(Event).order_by(Event.id))).all())


async def mr_row(sessionmaker: async_sessionmaker[AsyncSession]) -> MergeRequest:
    async with sessionmaker() as db:
        row = await db.scalar(select(MergeRequest))
        assert row is not None
        return row


@pytest.mark.usefixtures("mapped_repo")
async def test_failed_head_pipeline_creates_one_ci_event_then_goes_obsolete(
    ctx: PollerContext,
    gitlab_api: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    route = gitlab_api.get(MR_URL)
    route.respond(
        json=merge_request(head_pipeline=pipeline(900, sha=SHA, ref="refs/merge-requests/42/head"))
    )

    first = await reconcile_merge_request(ctx, PROJECT_ID, 42)
    again = await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert first.new_events == [f"ci_failed:{PROJECT_ID}:42:900"]
    assert again.new_events == []
    [event] = await events(sessionmaker)
    assert (event.kind, event.status, event.source) == ("ci_failed", "new", "reconcile")
    row = await mr_row(sessionmaker)
    assert (row.head_pipeline_status, row.head_sha, row.is_open) == ("failed", SHA, True)

    route.respond(json=merge_request(head_pipeline=pipeline(901, sha=SHA, status="success")))
    result = await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert result.obsolete_events == 1
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.OBSOLETE
    assert event.closed_at is not None


@pytest.mark.usefixtures("mapped_repo")
async def test_failed_pipeline_on_an_older_sha_is_ignored(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    gitlab_api.get(MR_URL).respond(
        json=merge_request(sha="b" * 40, head_pipeline=pipeline(900, sha=SHA))
    )

    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("mapped_repo")
async def test_review_threads_split_trusted_and_untrusted_authors(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    gitlab_api.get(MR_URL).respond(json=merge_request())
    gitlab_api.get(f"{MR_URL}/discussions").respond(
        json=[
            discussion("d-rev", note(1, REVIEWER)),
            discussion("d-guest", note(2, GUEST)),
            discussion("d-bot", note(3, BOT)),
            discussion("d-done", note(4, REVIEWER, resolved=True)),
        ]
    )

    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    [event] = await events(sessionmaker)
    assert event.kind == EventKind.REVIEW_THREADS
    threads = {t["discussion_id"]: t["trusted"] for t in json.loads(event.payload_json)["threads"]}
    assert threads == {"d-rev": True, "d-guest": False, "d-bot": False}
    assert (await mr_row(sessionmaker)).active_threads_count == 1


@pytest.mark.usefixtures("mapped_repo")
async def test_reply_from_reviewer_creates_a_new_threads_event(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    gitlab_api.get(MR_URL).respond(json=merge_request())
    disc = gitlab_api.get(f"{MR_URL}/discussions")
    disc.respond(json=[discussion("d1", note(1, REVIEWER))])
    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    disc.respond(json=[discussion("d1", note(1, REVIEWER), note(2, ME), note(3, REVIEWER))])
    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    statuses = [e.status for e in await events(sessionmaker)]
    assert statuses == [EventStatus.OBSOLETE, EventStatus.NEW]


@pytest.mark.parametrize(
    ("mr_kwargs", "include_drafts", "reason"),
    [
        ({"draft": True}, False, "draft"),
        ({"labels": ["no-autofix"]}, True, "label no-autofix"),
        ({"source_project_id": 999}, True, "fork (fuori scope in v1)"),
    ],
)
@pytest.mark.usefixtures("mapped_repo")
async def test_paused_merge_requests_produce_no_events(
    ctx: PollerContext,
    gitlab_api: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    mr_kwargs: dict[str, object],
    include_drafts: bool,
    reason: str,
) -> None:
    ctx.settings.include_draft_mrs = include_drafts
    gitlab_api.get(MR_URL).respond(
        json=merge_request(head_pipeline=pipeline(900, sha=SHA), **mr_kwargs)  # type: ignore[arg-type]
    )

    result = await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert result.paused_reason == reason
    assert await events(sessionmaker) == []
    assert not any("discussions" in str(c.request.url) for c in gitlab_api.calls)
    assert (await mr_row(sessionmaker)).paused_reason == reason


async def test_events_on_projects_without_clone_are_unmapped(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    gitlab_api.get(MR_URL).respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA)))

    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    [event] = await events(sessionmaker)
    assert event.status == EventStatus.UNMAPPED
    async with sessionmaker() as db:
        repo = await db.scalar(select(Repo))
    assert repo is not None
    assert (repo.path_with_namespace, repo.local_path) == (PROJECT_PATH, None)


@pytest.mark.usefixtures("mapped_repo")
async def test_conflict_events_only_when_enabled(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    gitlab_api.get(MR_URL).respond(json=merge_request(detailed_merge_status="conflict"))
    gitlab_api.get(f"/projects/{PROJECT_ID}/repository/branches/main").respond(
        json=branch("main", "c" * 40)
    )

    await reconcile_merge_request(ctx, PROJECT_ID, 42)
    assert await events(sessionmaker) == []

    ctx.settings.enable_conflict_fix = True
    await reconcile_merge_request(ctx, PROJECT_ID, 42)
    [event] = await events(sessionmaker)
    assert event.kind == EventKind.CONFLICT


@pytest.mark.usefixtures("mapped_repo")
async def test_draft_merge_request_with_conflicts_gets_a_conflict_event(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """GitLab reports only the first failing check: `draft_status` hides `conflict`."""
    gitlab_api.get(MR_URL).respond(
        json=merge_request(draft=True, detailed_merge_status="draft_status", has_conflicts=True)
    )
    gitlab_api.get(f"/projects/{PROJECT_ID}/repository/branches/main").respond(
        json=branch("main", "c" * 40)
    )
    ctx.settings.enable_conflict_fix = True

    await reconcile_merge_request(ctx, PROJECT_ID, 42)

    [event] = await events(sessionmaker)
    assert event.kind == EventKind.CONFLICT
    row = await mr_row(sessionmaker)
    assert (row.is_draft, row.detailed_merge_status, row.has_conflicts) == (
        True,
        "draft_status",
        True,
    )


@pytest.mark.usefixtures("mapped_repo")
async def test_reconcile_all_closes_merge_requests_no_longer_open(
    ctx: PollerContext, gitlab_api: respx.MockRouter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    listing = gitlab_api.get("/merge_requests")
    listing.respond(json=[merge_request()])
    gitlab_api.get(MR_URL).respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA)))
    first = await reconcile_all(ctx)
    assert (first.merge_requests, first.new_events) == (1, 1)

    listing.respond(json=[])
    second = await reconcile_all(ctx)

    assert second.closed_merge_requests == 1
    assert (await mr_row(sessionmaker)).is_open is False
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.OBSOLETE


@pytest.mark.usefixtures("mapped_repo")
async def test_reconcile_all_keeps_going_when_one_mr_fails(
    ctx: PollerContext, gitlab_api: respx.MockRouter
) -> None:
    gitlab_api.get("/merge_requests").respond(json=[merge_request(42), merge_request(43)])
    gitlab_api.get(MR_URL).respond(404)
    gitlab_api.get(f"/projects/{PROJECT_ID}/merge_requests/43").respond(json=merge_request(43))
    gitlab_api.get(f"/projects/{PROJECT_ID}/merge_requests/43/discussions").respond(json=[])

    summary = await reconcile_all(ctx)

    assert len(summary.errors) == 1
    assert "!42" in summary.errors[0]


async def stop_job_on(
    sessionmaker: async_sessionmaker[AsyncSession], event_id: int, *, draft: bool = False
) -> int:
    """A session that ended `needs_human` on the event (and maybe left a draft reply)."""
    async with sessionmaker() as db:
        event = await db.get(Event, event_id)
        assert event is not None
        job = Job(
            repo_id=event.repo_id,
            mr_id=event.mr_id,
            status=JobStatus.NEEDS_HUMAN,
            needs_human_reason="conflitti con main da risolvere a mano",
        )
        db.add(job)
        await db.flush()
        event.status = EventStatus.MERGED_INTO_JOB
        event.job_id = job.id
        if draft:
            db.add(
                JobThread(
                    job_id=job.id,
                    discussion_id="d1",
                    thread_class=ThreadClass.ANSWER_ONLY,
                    reply_markdown="Fatto.",
                    status=ThreadReplyStatus.DRAFT,
                )
            )
        await db.commit()
        return job.id


@pytest.mark.usefixtures("mapped_repo")
@pytest.mark.parametrize("draft", [False, True], ids=["closed", "draft-reply-keeps-it"])
async def test_stopped_job_is_closed_when_its_pipeline_turns_green(
    ctx: PollerContext,
    gitlab_api: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    draft: bool,
) -> None:
    """Solved outside MaRa (job retried on GitLab, rebase...): nobody is needed any more."""
    route = gitlab_api.get(MR_URL)
    route.respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA)))
    await reconcile_merge_request(ctx, PROJECT_ID, 42)
    [event] = await events(sessionmaker)
    job_id = await stop_job_on(sessionmaker, event.id, draft=draft)

    # Still red: the event stays with its job.
    await reconcile_merge_request(ctx, PROJECT_ID, 42)
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.MERGED_INTO_JOB

    route.respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA, status="success")))
    result = await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert result.obsolete_events == 1
    [event] = await events(sessionmaker)
    assert (event.status, event.job_id) == (EventStatus.OBSOLETE, job_id)
    async with sessionmaker() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        notes = (await db.scalars(select(JobEvent).where(JobEvent.job_id == job_id))).all()
    if draft:
        assert job.status == JobStatus.NEEDS_HUMAN
        assert notes == []
    else:
        assert (job.status, job.needs_human_reason) == (JobStatus.DONE, None)
        [note] = notes
        payload = json.loads(note.payload_json)
        assert payload["message"].startswith("condizione sparita su GitLab")
        assert payload["needs_human_reason"] == "conflitti con main da risolvere a mano"


@pytest.mark.usefixtures("mapped_repo")
async def test_finished_jobs_keep_their_events(
    ctx: PollerContext,
    gitlab_api: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Only `needs_human` jobs are watched: a done or running job is left alone."""
    route = gitlab_api.get(MR_URL)
    route.respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA)))
    await reconcile_merge_request(ctx, PROJECT_ID, 42)
    [event] = await events(sessionmaker)
    job_id = await stop_job_on(sessionmaker, event.id)
    async with sessionmaker() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.status = JobStatus.RUNNING
        await db.commit()

    route.respond(json=merge_request(head_pipeline=pipeline(900, sha=SHA, status="success")))
    result = await reconcile_merge_request(ctx, PROJECT_ID, 42)

    assert result.obsolete_events == 0
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.MERGED_INTO_JOB
