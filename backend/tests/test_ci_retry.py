"""CI job retries asked by the agent (`retry_ci`) or by hand from the dashboard (F3.3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.agent.prompts import build_session_prompt
from app.ci.triage import triage_pending
from app.db.models import (
    CiFailure,
    CiJobDecision,
    CiJobRetry,
    Event,
    EventKind,
    EventSource,
    EventStatus,
    Job,
    JobEvent,
    JobStatus,
    JobThread,
    ThreadClass,
    ThreadReplyStatus,
)
from app.events.store import record_event
from app.gitlab import GitLabClient
from app.poller.context import PollerContext
from tests.agent_helpers import (
    agent_settings,
    fixed_scenario,
    load_job,
    make_setup,
    run_planned_job,
)
from tests.fake_claude import read_capture, write_fake_claude

PROJECT = 1
PIPELINE = 55
RETRY = f"/projects/{PROJECT}/jobs/901/retry"
TRANSIENT = {
    "outcome": "retry_ci",
    "summary": "git push verso il repo della documentazione rifiutato: race con un'altra "
    "pipeline, il codice è corretto.",
    "commits": [],
    "tests": None,
    "threads": [],
}


def ci_job(job_id: int, reason: str | None = "script_failure", status: str = "failed") -> dict:
    return {
        "id": job_id,
        "name": "test",
        "stage": "test",
        "status": status,
        "failure_reason": reason,
        "allow_failure": False,
        "web_url": f"https://gitlab.test/team/app/-/jobs/{job_id}",
        "pipeline": {"id": PIPELINE, "project_id": PROJECT},
    }


async def retries(sessionmaker: async_sessionmaker[AsyncSession]) -> list[CiJobRetry]:
    async with sessionmaker() as db:
        return list((await db.scalars(select(CiJobRetry).order_by(CiJobRetry.id))).all())


async def load_event(sessionmaker: async_sessionmaker[AsyncSession], event_id: int) -> Event:
    async with sessionmaker() as db:
        event = await db.get(Event, event_id)
        assert event is not None
        return event


async def reopen(sessionmaker: async_sessionmaker[AsyncSession], event: Event) -> Event | None:
    """The retried pipeline (same id) failed again: the poller sees the same fingerprint."""
    async with sessionmaker() as db:
        reopened = await record_event(
            db,
            kind=EventKind(event.kind),
            fingerprint=event.fingerprint,
            repo_id=event.repo_id,
            mr_id=event.mr_id,
            ref=event.ref,
            payload={"pipeline_id": PIPELINE, "sha": "x"},
            source=EventSource.RECONCILE,
        )
        await db.commit()
        return reopened


async def test_retry_ci_outcome_retries_the_failed_jobs_once(
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    ctx: PollerContext,
    tmp_path: Path,
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    claude = write_fake_claude(setup.claude_dir, {"base": setup.sha, "result": TRANSIENT})
    retry = gitlab_mock.post(RETRY).respond(json=ci_job(911, None, "pending"))

    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.DONE, job.needs_human_reason or job.error
    assert job.outcome == "retry_ci"
    assert job.summary.startswith("git push")
    assert retry.call_count == 1
    [row] = await retries(sessionmaker)
    assert (row.ci_job_id, row.new_ci_job_id, row.requested_by) == (901, 911, "agent")
    event = await load_event(sessionmaker, setup.event_id)
    # The pipeline runs again: the event is obsolete, still listed on its job.
    assert (event.status, event.job_id) == (EventStatus.OBSOLETE, job_id)
    capture = read_capture(claude)
    assert capture is not None
    assert "fixed | partially_fixed | not_fixable | needs_human | retry_ci" in capture["prompt"]

    # The new attempt fails again: the event comes back without its job, and the
    # triage hands it to a human instead of starting another session.
    reopened = await reopen(sessionmaker, event)
    assert reopened is not None
    assert (reopened.status, reopened.job_id) == (EventStatus.NEW, None)
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/jobs").respond(json=[ci_job(911)])
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/bridges").respond(json=[])

    await triage_pending(ctx)

    event = await load_event(sessionmaker, setup.event_id)
    triage = json.loads(event.payload_json)["triage"]
    assert triage["outcome"] == "needs_human"
    async with sessionmaker() as db:
        failure = await db.scalar(select(CiFailure).where(CiFailure.event_id == event.id))
    assert failure is not None and failure.decision == CiJobDecision.NEEDS_HUMAN
    assert "rilancio su richiesta dell'agente" in (failure.reason or "")
    assert retry.call_count == 1
    [row] = await retries(sessionmaker)
    assert row.result_status == "failed"


async def test_script_failure_after_an_infra_retry_still_goes_to_the_agent(
    gitlab_mock: respx.MockRouter,
    ctx: PollerContext,
    tmp_path: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """A triage retry that surfaces a real bug: the agent fixes it as usual."""
    setup = await make_setup(tmp_path, sessionmaker, triage="retrying")
    async with sessionmaker() as db:
        db.add(
            CiJobRetry(
                project_id=PROJECT,
                ci_job_id=900,
                pipeline_id=PIPELINE,
                job_name="test",
                new_ci_job_id=901,
                result_status="failed",
            )
        )
        event = await db.get(Event, setup.event_id)
        assert event is not None
        event.status = EventStatus.OBSOLETE
        await db.commit()
    event = await load_event(sessionmaker, setup.event_id)
    assert await reopen(sessionmaker, event) is not None
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/jobs").respond(json=[ci_job(901)])
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/bridges").respond(json=[])
    gitlab_mock.get(f"/projects/{PROJECT}/jobs/901/trace").respond(text="FAILED test_x")

    await triage_pending(ctx)

    event = await load_event(sessionmaker, setup.event_id)
    assert json.loads(event.payload_json)["triage"]["outcome"] == "agent"


@pytest.mark.parametrize(
    ("scenario", "status_code", "reason"),
    [
        ({"result": {**TRANSIENT}}, 403, "rilancio dei job CI non riuscito"),
        (None, 200, "esito retry_ci ma ci sono commit nel worktree"),
    ],
    ids=["gitlab-refuses", "with-commits"],
)
async def test_retry_ci_that_cannot_be_honoured_needs_a_human(
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    tmp_path: Path,
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    scenario: dict[str, Any] | None,
    status_code: int,
    reason: str,
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    if scenario is None:
        scenario = fixed_scenario(setup)
        scenario["result"] = {**scenario["result"], "outcome": "retry_ci"}
    claude = write_fake_claude(setup.claude_dir, {"base": setup.sha, **scenario})
    gitlab_mock.post(RETRY).respond(status_code, json={"message": "403 Forbidden"})

    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert reason in (job.needs_human_reason or "")
    event = await load_event(sessionmaker, setup.event_id)
    assert event.status == EventStatus.MERGED_INTO_JOB


async def test_retry_ci_on_a_job_already_retried_outside_mara(
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    tmp_path: Path,
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Retried by hand on GitLab while the session ran: GitLab refuses, the goal is met."""
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    claude = write_fake_claude(setup.claude_dir, {"base": setup.sha, "result": TRANSIENT})
    gitlab_mock.post(RETRY).respond(403, json={"message": "403 Forbidden - Job is not retryable"})
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/jobs").respond(
        json=[ci_job(911, None, "running")]
    )

    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.DONE, job.needs_human_reason or job.error
    [row] = await retries(sessionmaker)
    # The attempt someone else started: the triage follows its result as usual.
    assert (row.ci_job_id, row.new_ci_job_id, row.result_status) == (901, 911, None)
    event = await load_event(sessionmaker, setup.event_id)
    assert event.status == EventStatus.OBSOLETE
    async with sessionmaker() as db:
        notes = (
            await db.scalars(select(JobEvent.payload_json).where(JobEvent.job_id == job_id))
        ).all()
    messages = [json.loads(note).get("message", "") for note in notes]
    assert any("già rilanciato su GitLab → job 911" in message for message in messages)


async def test_job_not_retryable_and_not_retried_needs_a_human(
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    tmp_path: Path,
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    claude = write_fake_claude(setup.claude_dir, {"base": setup.sha, "result": TRANSIENT})
    gitlab_mock.post(RETRY).respond(403, json={"message": "403 Forbidden - Job is not retryable"})
    gitlab_mock.get(f"/projects/{PROJECT}/pipelines/{PIPELINE}/jobs").respond(json=[ci_job(901)])

    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert "Job is not retryable" in (job.needs_human_reason or "")
    assert "GITLAB_TOKEN" not in (job.needs_human_reason or "")
    [row] = await retries(sessionmaker)
    assert (row.new_ci_job_id, row.result_status) == (None, "retry_error")


async def test_manual_retry_of_a_stopped_job(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    not_fixable = {"outcome": "not_fixable", "summary": "push rifiutato dal repo esterno"}
    claude = write_fake_claude(setup.claude_dir, {"base": setup.sha, "result": not_fixable})
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    job_id = (await client.post("/api/jobs", json={"event_id": setup.event_id})).json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)
    retry = gitlab_mock.post(RETRY).respond(json=ci_job(911, None, "pending"))

    detail = (await client.get(f"/api/jobs/{job_id}")).json()
    assert (detail["status"], detail["can_retry_ci"]) == ("needs_human", True)

    response = await client.post(f"/api/jobs/{job_id}/retry-ci")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "done"
    assert retry.call_count == 1
    [row] = await retries(sessionmaker)
    assert row.requested_by == "manual"
    event = await load_event(sessionmaker, setup.event_id)
    assert event.status == EventStatus.OBSOLETE
    detail = (await client.get(f"/api/jobs/{job_id}")).json()
    assert detail["can_retry_ci"] is False
    assert detail["event_ids"] == [setup.event_id]
    again = await client.post(f"/api/jobs/{job_id}/retry-ci")
    assert again.status_code == 400


async def test_manual_retry_needs_a_stopped_job(
    client: AsyncClient, tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    async with sessionmaker() as db:
        job = Job(repo_id=setup.repo_id, mr_id=setup.mr_id, status=JobStatus.WAITING_APPROVAL)
        db.add(job)
        await db.commit()
        job_id = job.id

    response = await client.post(f"/api/jobs/{job_id}/retry-ci")

    assert response.status_code == 400
    assert "needs_human o failed" in response.json()["error"]["message"]
    assert (await client.get(f"/api/jobs/{job_id}")).json()["can_retry_ci"] is False


@pytest.mark.parametrize("autonomy", ["observe", "propose"])
async def test_manual_retry_of_an_open_event(
    client: AsyncClient,
    gitlab_mock: respx.MockRouter,
    tmp_path: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    autonomy: str,
) -> None:
    """E.g. `retry_suggested` on a repo in observe: the human decides, any autonomy."""
    setup = await make_setup(tmp_path, sessionmaker, triage="retry_suggested", autonomy=autonomy)
    async with sessionmaker() as db:
        failure = await db.scalar(select(CiFailure))
        assert failure is not None
        failure.decision = CiJobDecision.RETRY_SUGGESTED
        failure.failure_reason = "runner_system_failure"
        await db.commit()
    retry = gitlab_mock.post(RETRY).respond(json=ci_job(911, None, "pending"))

    detail = (await client.get(f"/api/events/{setup.event_id}")).json()
    assert detail["can_retry_ci"] is True

    response = await client.post(f"/api/events/{setup.event_id}/retry-ci")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "obsolete"
    assert response.json()["can_retry_ci"] is False
    assert retry.call_count == 1
    [row] = await retries(sessionmaker)
    assert row.requested_by == "manual"
    again = await client.post(f"/api/events/{setup.event_id}/retry-ci")
    assert again.status_code == 400


async def test_manual_retry_may_retry_a_job_again(
    client: AsyncClient,
    gitlab_mock: respx.MockRouter,
    tmp_path: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """The triage retried it once and it failed again (needs_human): a human may insist."""
    setup = await make_setup(tmp_path, sessionmaker, triage="needs_human")
    async with sessionmaker() as db:
        db.add(
            CiJobRetry(
                project_id=PROJECT,
                ci_job_id=800,
                pipeline_id=PIPELINE,
                job_name="test",
                new_ci_job_id=901,
                result_status="failed",
            )
        )
        failure = await db.scalar(select(CiFailure))
        assert failure is not None
        failure.decision = CiJobDecision.NEEDS_HUMAN
        await db.commit()
    gitlab_mock.post(RETRY).respond(json=ci_job(911, None, "pending"))

    response = await client.post(f"/api/events/{setup.event_id}/retry-ci")

    assert response.status_code == 200, response.text
    assert [r.requested_by for r in await retries(sessionmaker)] == ["triage", "manual"]


def test_retry_ci_is_offered_only_for_ci_without_conflicts() -> None:
    worktree = Path("/wt")
    from app.agent.prompts import CiPromptInput, ConflictPromptInput, FailedCiJob

    ci = CiPromptInput(
        project="team/app",
        worktree=worktree,
        sha="a" * 40,
        pipeline_url=None,
        jobs=[FailedCiJob("test", "test", "script_failure", None, "log")],
        ref="main",
    )
    conflict = ConflictPromptInput(
        project="team/app",
        worktree=worktree,
        sha="a" * 40,
        mr_iid=7,
        mr_title="x",
        source_branch="feat/x",
        target_branch="main",
        target_sha="b" * 40,
    )
    assert "| retry_ci" in build_session_prompt(ci=ci)
    assert "`retry_ci`" in build_session_prompt(ci=ci)
    assert "retry_ci" not in build_session_prompt(conflict=conflict, ci=ci)


async def stopped_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    setup_tmp: Path,
    status: JobStatus = JobStatus.NEEDS_HUMAN,
    *,
    draft: bool = False,
) -> tuple[int, int]:
    setup = await make_setup(setup_tmp, sessionmaker)
    async with sessionmaker() as db:
        job = Job(
            repo_id=setup.repo_id,
            mr_id=setup.mr_id,
            status=status,
            needs_human_reason="rilancio dei job CI non riuscito",
        )
        db.add(job)
        await db.flush()
        event = await db.get(Event, setup.event_id)
        assert event is not None
        event.status = EventStatus.MERGED_INTO_JOB
        event.job_id = job.id
        if draft:
            db.add(
                JobThread(
                    job_id=job.id,
                    discussion_id="d1",
                    thread_class=ThreadClass.ANSWER_ONLY,
                    status=ThreadReplyStatus.DRAFT,
                )
            )
        await db.commit()
        return job.id, setup.event_id


async def test_resolve_closes_a_stopped_job(
    client: AsyncClient, tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """Solved by hand outside MaRa: the job is done, the same failure starts nothing new."""
    job_id, event_id = await stopped_job(sessionmaker, tmp_path)

    response = await client.post(f"/api/jobs/{job_id}/resolve")

    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["needs_human_reason"]) == ("done", None)
    event = await load_event(sessionmaker, event_id)
    assert (event.status, event.job_id) == (EventStatus.MERGED_INTO_JOB, job_id)
    async with sessionmaker() as db:
        [note] = (await db.scalars(select(JobEvent).where(JobEvent.job_id == job_id))).all()
    payload = json.loads(note.payload_json)
    assert payload["message"] == "segnato come risolto dalla dashboard"
    assert payload["needs_human_reason"] == "rilancio dei job CI non riuscito"
    again = await client.post(f"/api/jobs/{job_id}/resolve")
    assert again.status_code == 400


@pytest.mark.parametrize(
    ("status", "draft", "message"),
    [
        (JobStatus.WAITING_APPROVAL, False, "Solo un job needs_human"),
        (JobStatus.NEEDS_HUMAN, True, "risposte ai thread in bozza"),
    ],
    ids=["not-stopped", "draft-replies"],
)
async def test_resolve_refuses(
    client: AsyncClient,
    tmp_path: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    status: JobStatus,
    draft: bool,
    message: str,
) -> None:
    job_id, _ = await stopped_job(sessionmaker, tmp_path, status, draft=draft)

    response = await client.post(f"/api/jobs/{job_id}/resolve")

    assert response.status_code == 400
    assert message in response.json()["error"]["message"]
    assert (await load_job(sessionmaker, job_id)).status == status
