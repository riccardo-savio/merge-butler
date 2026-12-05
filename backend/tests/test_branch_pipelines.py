from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Event, EventKind, EventStatus, Job, JobStatus, Repo
from app.gitlab.schemas import GitLabPipeline
from app.poller.branch_pipelines import (
    is_protected,
    newest_failed_per_ref,
    scan_branch_pipelines,
)
from app.poller.context import PollerContext
from tests.factories import ME, PROJECT_ID, PROJECT_PATH, branch, merge_request, pipeline

PIPELINES = f"/projects/{PROJECT_ID}/pipelines"
SHA = "a" * 40


@pytest.fixture
async def repo(sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path) -> Repo:
    async with sessionmaker() as db:
        row = Repo(
            gitlab_project_id=PROJECT_ID, path_with_namespace=PROJECT_PATH, local_path=str(tmp_path)
        )
        db.add(row)
        await db.commit()
        return row


def mock_branch_state(
    api: respx.MockRouter,
    ref: str,
    *,
    failed: list[dict[str, object]],
    by_ref: list[dict[str, object]],
    head: str | None = SHA,
    open_mrs: list[dict[str, object]] | None = None,
    protected: list[str] | None = None,
    failed_tags: list[dict[str, object]] | None = None,
) -> None:
    api.get("/user").respond(json=ME)
    # Before the plain `status=failed` route, which would also match the tag query.
    api.get(PIPELINES, params={"scope": "tags", "status": "failed"}).respond(json=failed_tags or [])
    api.get(PIPELINES, params={"status": "failed"}).respond(json=failed)
    api.get(PIPELINES, params={"ref": ref}).respond(json=by_ref)
    encoded = ref.replace("/", "%2F")
    branch_route = api.get(f"/projects/{PROJECT_ID}/repository/branches/{encoded}")
    if head is None:
        branch_route.respond(404, json={"message": "404 Branch Not Found"})
    else:
        branch_route.respond(json=branch(ref, head))
    api.get(f"/projects/{PROJECT_ID}/merge_requests", params={"source_branch": ref}).respond(
        json=open_mrs or []
    )
    api.get(f"/projects/{PROJECT_ID}/protected_branches").respond(
        json=[{"name": name} for name in protected or []]
    )


async def events(sessionmaker: async_sessionmaker[AsyncSession]) -> list[Event]:
    async with sessionmaker() as db:
        return list((await db.scalars(select(Event).order_by(Event.id))).all())


@pytest.mark.usefixtures("repo")
async def test_failed_push_pipeline_on_branch_without_mr_creates_event(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    failed = pipeline(700, ref="feat/x")
    # `ref=` also returns the branch's MR pipelines: they must not count as "latest".
    mr_pipeline = pipeline(701, ref="refs/merge-requests/9/head", source="merge_request_event")
    mock_branch_state(gitlab_mock, "feat/x", failed=[failed], by_ref=[mr_pipeline, failed])

    summary = await scan_branch_pipelines(ctx)

    assert (summary.repos, summary.failed_branches, summary.new_events) == (1, 1, 1)
    [event] = await events(sessionmaker)
    assert (event.kind, event.ref, event.mr_id, event.status) == (
        EventKind.BRANCH_CI_FAILED,
        "feat/x",
        None,
        EventStatus.NEW,
    )
    failed_query = gitlab_mock.calls[1].request.url.params
    assert failed_query["username"] == ME["username"]
    assert "updated_after" in failed_query

    again = await scan_branch_pipelines(ctx)
    assert again.new_events == 0


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"open_mrs": [merge_request(source_branch="feat/x")]}, "branch has an MR"),
        ({"head": "b" * 40}, "branch moved"),
        ({"head": None}, "branch deleted or tag"),
        ({"by_ref": [pipeline(702, ref="feat/x", status="success"), pipeline(700)]}, "newer"),
        ({"by_ref": [pipeline(702, ref="feat/x", status="running"), pipeline(700)]}, "running"),
    ],
)
@pytest.mark.usefixtures("repo")
async def test_superseded_or_owned_branches_are_skipped(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    state: dict[str, object],
    reason: str,
) -> None:
    kwargs: dict[str, object] = {"failed": [pipeline(700)], "by_ref": [pipeline(700)], **state}
    mock_branch_state(gitlab_mock, "feat/x", **kwargs)  # type: ignore[arg-type]

    summary = await scan_branch_pipelines(ctx)

    assert summary.new_events == 0, reason
    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("repo")
async def test_protected_branches_are_skipped(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_branch_state(
        gitlab_mock,
        "release/1.0",
        failed=[pipeline(700, ref="main"), pipeline(701, ref="release/1.0")],
        by_ref=[pipeline(701, ref="release/1.0")],
        protected=["release/*"],
    )

    await scan_branch_pipelines(ctx)

    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("repo")
async def test_excluded_branches_are_never_watched(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    ctx.settings = ctx.settings.model_copy(update={"branch_pipelines_exclude": "quality,env/*"})
    mock_branch_state(gitlab_mock, "quality", failed=[pipeline(700, ref="quality")], by_ref=[])
    by_ref = gitlab_mock.get(PIPELINES, params={"ref": "quality"})

    summary = await scan_branch_pipelines(ctx)

    assert ctx.settings.branch_pipelines_exclude_list == ["quality", "env/*"]
    assert summary.new_events == 0
    assert by_ref.call_count == 0
    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("repo")
async def test_event_becomes_obsolete_when_the_branch_is_fixed(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_branch_state(gitlab_mock, "feat/x", failed=[pipeline(700)], by_ref=[pipeline(700)])
    await scan_branch_pipelines(ctx)

    # The fixing pipeline is green: the failed one drops out of `status=failed`
    # results only after the lookback, so here it is still listed.
    gitlab_mock.get(PIPELINES, params={"ref": "feat/x"}).respond(
        json=[pipeline(705, ref="feat/x", status="success"), pipeline(700)]
    )
    summary = await scan_branch_pipelines(ctx)

    assert summary.obsolete_events == 1
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.OBSOLETE


@pytest.mark.usefixtures("repo")
async def test_open_event_outside_the_lookback_is_rechecked(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_branch_state(gitlab_mock, "feat/x", failed=[pipeline(700)], by_ref=[pipeline(700)])
    await scan_branch_pipelines(ctx)

    gitlab_mock.get(PIPELINES, params={"status": "failed"}).respond(json=[])
    summary = await scan_branch_pipelines(ctx)

    assert summary.obsolete_events == 0
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.NEW


async def test_disabled_and_unmapped_repos_are_not_scanned(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as db:
        db.add(
            Repo(
                gitlab_project_id=1,
                path_with_namespace="a/disabled",
                enabled=False,
                local_path=str(tmp_path),
            )
        )
        db.add(Repo(gitlab_project_id=2, path_with_namespace="a/unmapped"))
        db.add(
            Repo(
                gitlab_project_id=None, path_with_namespace="a/unresolved", local_path=str(tmp_path)
            )
        )
        await db.commit()

    summary = await scan_branch_pipelines(ctx)

    assert summary.repos == 0
    assert len(gitlab_mock.calls) == 0


def test_newest_failed_per_ref_ignores_mr_scheduled_and_tag_like_refs() -> None:
    pipelines = [
        GitLabPipeline.model_validate(p)
        for p in [
            pipeline(1, ref="feat/x"),
            pipeline(3, ref="feat/x"),
            pipeline(4, ref="refs/merge-requests/9/head", source="merge_request_event"),
            pipeline(5, ref="main", source="schedule"),
            pipeline(6, ref="quality"),
        ]
    ]
    newest = newest_failed_per_ref(pipelines)
    assert {ref: p.id for ref, p in newest.items()} == {"feat/x": 3, "quality": 6}


@pytest.mark.parametrize(
    ("ref", "protected"),
    [("main", True), ("release/1.0", True), ("quality", False), ("feat/main", False)],
)
def test_is_protected(ref: str, protected: bool) -> None:
    assert is_protected(ref, ["main", "release/*"]) is protected


BOT_SHA = "b" * 40


@pytest.mark.usefixtures("repo")
async def test_skipped_pipelines_do_not_supersede_a_failure(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    # A release bot pushed a [skip ci] commit after the failure (seen on search-api `quality`).
    failed = pipeline(700, ref="release")
    skipped = {**pipeline(705, ref="release", status="skipped"), "sha": BOT_SHA}
    mock_branch_state(
        gitlab_mock, "release", failed=[failed], by_ref=[skipped, failed], head=BOT_SHA
    )

    summary = await scan_branch_pipelines(ctx)

    assert summary.new_events == 1
    (event,) = await events(sessionmaker)
    payload = json.loads(event.payload_json)
    assert (payload["pipeline_id"], payload["sha"], payload["pipeline_sha"]) == (700, BOT_SHA, SHA)


@pytest.mark.parametrize("head_status", ["running", "success", None])
@pytest.mark.usefixtures("repo")
async def test_a_head_whose_ci_ran_or_has_not_started_supersedes(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    head_status: str | None,
) -> None:
    failed = pipeline(700, ref="release")
    by_ref = [failed]
    if head_status is not None:
        by_ref.insert(0, {**pipeline(706, ref="release", status=head_status), "sha": BOT_SHA})
    mock_branch_state(gitlab_mock, "release", failed=[failed], by_ref=by_ref, head=BOT_SHA)

    summary = await scan_branch_pipelines(ctx)

    assert summary.new_events == 0
    assert await events(sessionmaker) == []


TAG = "0.16.0-a8"
TAG_SHA = "c" * 40


def mock_tag_state(
    api: respx.MockRouter,
    *,
    by_tag: list[dict[str, object]] | None = None,
    on_sha: list[dict[str, object]] | None = None,
    head: str | None = TAG_SHA,
    open_mrs: list[dict[str, object]] | None = None,
    protected: list[str] | None = None,
    failed_tags: list[dict[str, object]] | None = None,
) -> None:
    """A release bot tagged the `[skip ci]` commit at the head of `quality`; the tag failed."""
    failed = pipeline(800, ref=TAG, sha=TAG_SHA)
    # The `ref=<tag>` route goes first: the `scope=tags` one would match it too.
    api.get(PIPELINES, params={"ref": TAG, "scope": "tags"}).respond(
        json=[failed] if by_tag is None else by_tag
    )
    api.get(PIPELINES, params={"sha": TAG_SHA, "scope": "branches"}).respond(
        json=[pipeline(799, ref="quality", sha=TAG_SHA, status="skipped")]
        if on_sha is None
        else on_sha
    )
    mock_branch_state(
        api,
        "quality",
        failed=[],
        by_ref=[],
        head=head,
        open_mrs=open_mrs,
        protected=protected,
        failed_tags=[failed] if failed_tags is None else failed_tags,
    )


@pytest.mark.usefixtures("repo")
async def test_failed_tag_pipeline_on_a_branch_head_creates_a_branch_event(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_tag_state(gitlab_mock)

    summary = await scan_branch_pipelines(ctx)

    assert (summary.failed_branches, summary.new_events) == (1, 1)
    [event] = await events(sessionmaker)
    assert (event.kind, event.ref, event.mr_id) == (EventKind.BRANCH_CI_FAILED, "quality", None)
    payload = json.loads(event.payload_json)
    assert payload["tag"] == TAG
    assert (payload["pipeline_id"], payload["sha"], payload["pipeline_sha"]) == (
        800,
        TAG_SHA,
        TAG_SHA,
    )
    [tag_query] = [
        c.request.url.params
        for c in gitlab_mock.calls
        if c.request.url.params.get("scope") == "tags" and "status" in c.request.url.params
    ]
    assert "username" not in tag_query  # tags come from a release bot
    assert "updated_after" in tag_query

    again = await scan_branch_pipelines(ctx)
    assert again.new_events == 0


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ({"head": "d" * 40}, "branch moved on"),
        ({"head": None}, "branch deleted"),
        ({"protected": ["quality"]}, "protected branch"),
        ({"open_mrs": [merge_request(source_branch="quality")]}, "branch has an MR"),
        ({"on_sha": []}, "no branch pipeline on the sha"),
        (
            {"on_sha": [pipeline(798, ref="refs/merge-requests/3/head", sha=TAG_SHA)]},
            "only MR pipelines on the sha",
        ),
        (
            {"by_tag": [pipeline(801, ref=TAG, sha=TAG_SHA, status="success"), pipeline(800)]},
            "tag pipeline retried green",
        ),
    ],
)
@pytest.mark.usefixtures("repo")
async def test_tag_failures_that_no_longer_stand_are_skipped(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    state: dict[str, object],
    reason: str,
) -> None:
    mock_tag_state(gitlab_mock, **state)  # type: ignore[arg-type]

    summary = await scan_branch_pipelines(ctx)

    assert summary.new_events == 0, reason
    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("repo")
async def test_excluded_branches_are_not_fixed_from_tags_either(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    ctx.settings = ctx.settings.model_copy(update={"branch_pipelines_exclude": "quality"})
    mock_tag_state(gitlab_mock)

    await scan_branch_pipelines(ctx)

    assert await events(sessionmaker) == []


@pytest.mark.usefixtures("repo")
async def test_tag_event_is_rechecked_and_closed_when_the_branch_moves(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_tag_state(gitlab_mock)
    await scan_branch_pipelines(ctx)

    # Out of the lookback: the open event is re-checked on its own and still stands.
    gitlab_mock.get(PIPELINES, params={"scope": "tags", "status": "failed"}).respond(json=[])
    assert (await scan_branch_pipelines(ctx)).obsolete_events == 0
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.NEW

    # The fix landed on `quality`: the tag's commit is no longer the head.
    gitlab_mock.get(f"/projects/{PROJECT_ID}/repository/branches/quality").respond(
        json=branch("quality", "d" * 40)
    )
    assert (await scan_branch_pipelines(ctx)).obsolete_events == 1
    [event] = await events(sessionmaker)
    assert event.status == EventStatus.OBSOLETE


@pytest.mark.usefixtures("repo")
async def test_a_branch_failure_does_not_close_a_tag_event_on_the_same_branch(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    mock_tag_state(gitlab_mock)
    await scan_branch_pipelines(ctx)

    # An older failure of mine on `quality`, superseded by the release commit.
    gitlab_mock.get(PIPELINES, params={"status": "failed"}).respond(
        json=[pipeline(700, ref="quality")]
    )
    gitlab_mock.get(PIPELINES, params={"ref": "quality"}).respond(
        json=[
            pipeline(799, ref="quality", sha=TAG_SHA, status="skipped"),
            pipeline(705, ref="quality", status="success"),
            pipeline(700, ref="quality"),
        ]
    )
    summary = await scan_branch_pipelines(ctx)

    assert summary.obsolete_events == 0
    [event] = await events(sessionmaker)
    assert (event.status, json.loads(event.payload_json)["tag"]) == (EventStatus.NEW, TAG)


async def stop_job_on(sessionmaker: async_sessionmaker[AsyncSession], event_id: int) -> int:
    async with sessionmaker() as db:
        event = await db.get(Event, event_id)
        assert event is not None
        job = Job(
            repo_id=event.repo_id,
            ref=event.ref,
            status=JobStatus.NEEDS_HUMAN,
            needs_human_reason="rilancio dei job CI non riuscito",
        )
        db.add(job)
        await db.flush()
        event.status = EventStatus.MERGED_INTO_JOB
        event.job_id = job.id
        await db.commit()
        return job.id


@pytest.mark.parametrize(
    ("latest", "job_status", "event_status"),
    [
        ("success", JobStatus.DONE, EventStatus.OBSOLETE),
        ("failed", JobStatus.NEEDS_HUMAN, EventStatus.MERGED_INTO_JOB),
    ],
    ids=["retried-green", "still-red"],
)
@pytest.mark.usefixtures("repo")
async def test_stopped_branch_job_is_rechecked_and_closed_when_green(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    latest: str,
    job_status: JobStatus,
    event_status: EventStatus,
) -> None:
    """The failed job was retried on GitLab: the same pipeline turned green."""
    mock_branch_state(gitlab_mock, "feat/x", failed=[pipeline(700)], by_ref=[pipeline(700)])
    await scan_branch_pipelines(ctx)
    [event] = await events(sessionmaker)
    job_id = await stop_job_on(sessionmaker, event.id)

    # No longer among the failed pipelines (green, or out of the lookback window).
    gitlab_mock.get(PIPELINES, params={"status": "failed"}).respond(json=[])
    gitlab_mock.get(PIPELINES, params={"ref": "feat/x"}).respond(
        json=[pipeline(700, ref="feat/x", status=latest)]
    )
    await scan_branch_pipelines(ctx)

    [event] = await events(sessionmaker)
    assert event.status == event_status
    async with sessionmaker() as db:
        job = await db.get(Job, job_id)
        assert job is not None and job.status == job_status
