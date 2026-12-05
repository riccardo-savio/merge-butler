from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ci.triage import classify, triage_pending
from app.config import Settings
from app.db.models import (
    CiFailure,
    CiJobDecision,
    CiJobRetry,
    Event,
    EventKind,
    EventSource,
    EventStatus,
    MergeRequest,
    Repo,
)
from app.events.store import close_stale_events, record_event
from app.gitlab.schemas import GitLabJob
from app.poller.context import PollerContext
from tests.factories import PROJECT_ID, PROJECT_PATH

PIPELINE = 900
JOBS = f"/projects/{PROJECT_ID}/pipelines/{PIPELINE}/jobs"
BRIDGES = f"/projects/{PROJECT_ID}/pipelines/{PIPELINE}/bridges"
FINGERPRINT = f"ci_failed:{PROJECT_ID}:42:{PIPELINE}"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """No gate job pattern by default: these tests configure one."""
    return settings.model_copy(update={"ci_gate_job_patterns": "merge:check-approval"})


def job(
    job_id: int,
    name: str,
    reason: str | None = "script_failure",
    *,
    allow_failure: bool = False,
    status: str = "failed",
    pipeline_id: int = PIPELINE,
    project_id: int = PROJECT_ID,
) -> dict[str, Any]:
    return {
        "id": job_id,
        "name": name,
        "stage": "test",
        "status": status,
        "failure_reason": reason,
        "allow_failure": allow_failure,
        "web_url": f"https://gitlab.test/{PROJECT_PATH}/-/jobs/{job_id}",
        "pipeline": {"id": pipeline_id, "project_id": project_id},
    }


async def add_ci_event(
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    *,
    autonomy: str | None = None,
    local_path: bool = True,
) -> int:
    async with sessionmaker() as db:
        repo = Repo(
            gitlab_project_id=PROJECT_ID,
            path_with_namespace=PROJECT_PATH,
            local_path=str(tmp_path) if local_path else None,
            autonomy_level=autonomy,
        )
        db.add(repo)
        await db.flush()
        event = await record_event(
            db,
            kind=EventKind.CI_FAILED,
            fingerprint=FINGERPRINT,
            repo_id=repo.id,
            mr_id=None,
            ref="ABC-1",
            payload={"pipeline_id": PIPELINE},
            source=EventSource.RECONCILE,
            unmapped=not local_path,
        )
        await db.commit()
        assert event is not None
        return event.id


async def load(
    sessionmaker: async_sessionmaker[AsyncSession], event_id: int
) -> tuple[Event, list[CiFailure]]:
    async with sessionmaker() as db:
        event = await db.get(Event, event_id)
        assert event is not None
        failures = list(
            (
                await db.scalars(
                    select(CiFailure).where(CiFailure.event_id == event_id).order_by(CiFailure.id)
                )
            ).all()
        )
        return event, failures


def triage_of(event: Event) -> dict[str, Any]:
    return json.loads(event.payload_json)["triage"]


@pytest.mark.parametrize(
    ("payload", "decision"),
    [
        ({"failure_reason": "script_failure"}, CiJobDecision.AGENT),
        ({"failure_reason": "runner_system_failure"}, CiJobDecision.RETRIED),
        ({"failure_reason": "stuck_or_timeout_failure"}, CiJobDecision.RETRIED),
        ({"failure_reason": "unknown_failure"}, CiJobDecision.RETRIED),
        ({"failure_reason": "missing_dependency_failure"}, CiJobDecision.NEEDS_HUMAN),
        ({"failure_reason": None}, CiJobDecision.NEEDS_HUMAN),
        ({"failure_reason": "script_failure", "allow_failure": True}, CiJobDecision.IGNORED),
        ({"failure_reason": "script_failure", "name": "merge:check-approval"}, CiJobDecision.GATE),
    ],
)
def test_classify(payload: dict[str, Any], decision: CiJobDecision) -> None:
    raw = {**job(1, "pytest"), **payload}
    assert classify(GitLabJob.model_validate(raw), ["merge:check-approval"])[0] is decision


async def test_script_failure_keeps_a_log_excerpt_for_the_agent(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    gitlab_mock.get(JOBS).respond(
        json=[
            job(1, "pytest"),
            job(2, "lint", allow_failure=True),
            job(3, "merge:check-approval"),
        ]
    )
    gitlab_mock.get(BRIDGES).respond(json=[])
    trace = gitlab_mock.get(f"/projects/{PROJECT_ID}/jobs/1/trace").respond(
        text="\x1b[31mFAILED tests/test_a.py::test_b - assert 1 == 2\x1b[0m\n"
    )

    summary = await triage_pending(ctx)

    assert summary.triaged == 1
    event, failures = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "agent"
    assert [(f.name, f.decision) for f in failures] == [
        ("pytest", "agent"),
        ("lint", "ignored"),
        ("merge:check-approval", "gate"),
    ]
    assert failures[0].log_excerpt == "FAILED tests/test_a.py::test_b - assert 1 == 2"
    assert trace.call_count == 1  # no trace for ignored/gate jobs
    assert (await triage_pending(ctx)).triaged == 0  # triaged once


async def test_only_gate_jobs_failed_means_waiting(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    gitlab_mock.get(JOBS).respond(
        json=[job(3, "merge:check-approval"), job(4, "xenon", allow_failure=True)]
    )
    gitlab_mock.get(BRIDGES).respond(json=[])

    await triage_pending(ctx)

    event, _ = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "waiting"


async def test_infra_failure_is_retried_exactly_once(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    jobs = gitlab_mock.get(JOBS)
    jobs.respond(json=[job(1, "build", "runner_system_failure")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    retry = gitlab_mock.post(f"/projects/{PROJECT_ID}/jobs/1/retry").respond(
        json=job(11, "build", None, status="pending")
    )
    gitlab_mock.get(f"/projects/{PROJECT_ID}/jobs/11").respond(
        json=job(11, "build", None, status="running")
    )

    await triage_pending(ctx)

    event, _ = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "retrying"
    async with sessionmaker() as db:
        row = await db.scalar(select(CiJobRetry))
    assert row is not None
    assert (row.ci_job_id, row.new_ci_job_id, row.job_name, row.result_status) == (
        1,
        11,
        "build",
        None,
    )

    # The pipeline runs again (event obsolete), then the new attempt fails again.
    async with sessionmaker() as db:
        await close_stale_events(db, keep=())
        await db.commit()
    async with sessionmaker() as db:
        reopened = await record_event(
            db,
            kind=EventKind.CI_FAILED,
            fingerprint=FINGERPRINT,
            repo_id=1,
            mr_id=None,
            ref="ABC-1",
            payload={"pipeline_id": PIPELINE},
            source=EventSource.RECONCILE,
        )
        await db.commit()
    assert reopened is not None and reopened.status == EventStatus.NEW
    jobs.respond(json=[job(11, "build", "runner_system_failure")])

    await triage_pending(ctx)

    assert retry.call_count == 1
    event, failures = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "needs_human"
    assert failures[0].decision == "needs_human"
    assert "di nuovo dopo il retry" in (failures[0].reason or "")
    async with sessionmaker() as db:
        row = await db.scalar(select(CiJobRetry))
    assert row is not None and row.result_status == "failed"


@pytest.mark.parametrize(
    ("autonomy", "mapped"),
    [("observe", True), (None, False)],
    ids=["observe", "unmapped"],
)
async def test_no_retry_without_autonomy_or_clone(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    autonomy: str | None,
    mapped: bool,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path, autonomy=autonomy, local_path=mapped)
    gitlab_mock.get(JOBS).respond(json=[job(1, "build", "stuck_or_timeout_failure")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    retry = gitlab_mock.post(f"/projects/{PROJECT_ID}/jobs/1/retry")

    await triage_pending(ctx)

    assert retry.call_count == 0
    event, failures = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "retry_suggested"
    assert failures[0].decision == "retry_suggested"


async def test_retry_post_is_never_repeated_on_server_error(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    sleeps: list[float],
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    gitlab_mock.get(JOBS).respond(json=[job(1, "build", "api_failure")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    retry = gitlab_mock.post(f"/projects/{PROJECT_ID}/jobs/1/retry").respond(502)

    await triage_pending(ctx)

    assert retry.call_count == 1
    assert sleeps == []
    event, failures = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "needs_human"
    assert "retry non riuscito" in (failures[0].reason or "")
    async with sessionmaker() as db:
        row = await db.scalar(select(CiJobRetry))
    # Write-ahead row kept: the job is never retried automatically again.
    assert row is not None and row.result_status == "retry_error"


async def test_retry_post_is_repeated_after_rate_limit(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await add_ci_event(sessionmaker, tmp_path)
    gitlab_mock.get(JOBS).respond(json=[job(1, "build", "api_failure")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    gitlab_mock.get(f"/projects/{PROJECT_ID}/jobs/11").respond(json=job(11, "build", None))
    retry = gitlab_mock.post(f"/projects/{PROJECT_ID}/jobs/1/retry")
    retry.side_effect = [
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(201, json=job(11, "build", None, status="pending")),
    ]

    summary = await triage_pending(ctx)

    assert retry.call_count == 2
    assert summary.outcomes == {"retrying": 1}


async def test_downstream_pipelines_are_followed_up_to_depth_two(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)

    def bridge(child: int, project: int = PROJECT_ID, status: str = "failed") -> dict[str, Any]:
        return {
            "id": child * 10,
            "name": f"trigger-{child}",
            "downstream_pipeline": {"id": child, "project_id": project, "status": status},
        }

    gitlab_mock.get(JOBS).respond(json=[])
    gitlab_mock.get(BRIDGES).respond(json=[bridge(901), bridge(950, status="success")])
    gitlab_mock.get(f"/projects/{PROJECT_ID}/pipelines/901/jobs").respond(json=[])
    gitlab_mock.get(f"/projects/{PROJECT_ID}/pipelines/901/bridges").respond(
        json=[bridge(902, project=77)]
    )
    gitlab_mock.get("/projects/77/pipelines/902/jobs").respond(
        json=[job(5, "deep", "missing_dependency_failure", pipeline_id=902, project_id=77)]
    )
    depth_three = gitlab_mock.get("/projects/77/pipelines/902/bridges")

    await triage_pending(ctx)

    assert depth_three.call_count == 0
    _, failures = await load(sessionmaker, event_id)
    assert [(f.project_id, f.pipeline_id, f.name) for f in failures] == [(77, 902, "deep")]


async def test_missing_trace_permission_is_reported(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    gitlab_mock.get(JOBS).respond(json=[job(1, "pytest")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    gitlab_mock.get(f"/projects/{PROJECT_ID}/jobs/1/trace").respond(
        403, json={"error_description": "requires [Job: Read]"}
    )

    await triage_pending(ctx)

    event, failures = await load(sessionmaker, event_id)
    assert triage_of(event)["outcome"] == "agent"
    assert failures[0].log_excerpt is None
    assert "[Job: Read]" in (failures[0].reason or "")


async def test_event_detail_and_mr_expose_the_triage(
    client: AsyncClient,
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    event_id = await add_ci_event(sessionmaker, tmp_path)
    async with sessionmaker() as db:
        mr = MergeRequest(
            repo_id=1, iid=42, title="t", web_url="u", source_branch="ABC-1", target_branch="main"
        )
        db.add(mr)
        await db.flush()
        event = await db.get(Event, event_id)
        assert event is not None
        event.mr_id = mr.id
        await db.commit()
    gitlab_mock.get(JOBS).respond(json=[job(1, "build", "runner_system_failure")])
    gitlab_mock.get(BRIDGES).respond(json=[])
    gitlab_mock.post(f"/projects/{PROJECT_ID}/jobs/1/retry").respond(json=job(11, "build", None))
    gitlab_mock.get(f"/projects/{PROJECT_ID}/jobs/11").respond(json=job(11, "build", None))
    await triage_pending(ctx)

    detail = (await client.get(f"/api/events/{event_id}")).json()
    mrs = (await client.get("/api/merge-requests")).json()

    assert detail["payload"]["triage"]["outcome"] == "retrying"
    assert [(f["name"], f["decision"]) for f in detail["ci_failures"]] == [("build", "retried")]
    assert mrs[0]["ci_triage_outcome"] == "retrying"
    assert (await client.get("/api/events/999")).status_code == 404
