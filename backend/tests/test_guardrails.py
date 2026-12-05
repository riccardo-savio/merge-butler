"""Guardrails (step 10): coalescing, consecutive CI fixes, daily limit, quiet hours."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.guards import ci_chain_length, in_quiet_hours, parse_quiet_hours
from app.agent.orchestrator import Orchestrator
from app.agent.planner import plan_jobs
from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    CiFailure,
    CiJobDecision,
    Event,
    EventKind,
    EventSource,
    EventStatus,
    Job,
    JobStatus,
    JobThread,
)
from app.gitlab import GitLabClient
from tests.agent_helpers import LOG, agent_settings, load_job, make_setup
from tests.fake_claude import read_capture, write_fake_claude
from tests.test_review_threads import THREADS, make_review, mock_gitlab, review_scenario

HUMAN, BOT1, BOT2 = "1" * 40, "2" * 40, "3" * 40


async def add_ci_event(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    repo_id: int,
    mr_id: int | None,
    sha: str,
    fingerprint: str,
    ref: str | None = None,
) -> int:
    async with sessionmaker() as db:
        event = Event(
            mr_id=mr_id,
            repo_id=repo_id,
            ref=ref,
            kind=EventKind.CI_FAILED if mr_id else EventKind.BRANCH_CI_FAILED,
            fingerprint=fingerprint,
            source=EventSource.RECONCILE,
            payload_json=json.dumps(
                {"pipeline_id": 66, "sha": sha, "triage": {"outcome": "agent"}}
            ),
        )
        db.add(event)
        await db.flush()
        db.add(
            CiFailure(
                event_id=event.id,
                project_id=1,
                pipeline_id=66,
                ci_job_id=902,
                name="test",
                stage="test",
                failure_reason="script_failure",
                decision=CiJobDecision.AGENT,
                log_excerpt=LOG,
            )
        )
        await db.commit()
        return event.id


async def add_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    repo_id: int,
    mr_id: int | None,
    kinds: list[str],
    base: str | None = None,
    result: str | None = None,
    status: str = JobStatus.PUSHED,
    age: timedelta = timedelta(hours=1),
) -> int:
    async with sessionmaker() as db:
        job = Job(
            repo_id=repo_id,
            mr_id=mr_id,
            ref="feat/x",
            kinds_json=json.dumps(kinds),
            status=status,
            base_sha=base,
            result_sha=result,
            pushed_at=utcnow() if result else None,
            created_at=utcnow() - age,
        )
        db.add(job)
        await db.commit()
        return job.id


async def event_row(sessionmaker: async_sessionmaker[AsyncSession], event_id: int) -> Event:
    async with sessionmaker() as db:
        event = await db.get(Event, event_id)
        assert event is not None
        return event


# --- coalescing -------------------------------------------------------------------------


async def test_ci_and_threads_of_one_mr_run_in_one_job(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    review = await make_review(tmp_path, sessionmaker, untrusted=False)
    mock_gitlab(gitlab_mock, review)
    ci_event = await add_ci_event(
        sessionmaker, repo_id=1, mr_id=1, sha=review.sha, fingerprint="ci:1:7:66"
    )
    claude = write_fake_claude(review.claude_dir, review_scenario(review))
    settings = agent_settings(tmp_path, live_url, claude)
    orchestrator = Orchestrator(settings, sessionmaker, gitlab)

    summary = await plan_jobs(sessionmaker, settings, orchestrator.enqueue)
    assert (summary.ready, summary.created) == (2, 1)
    (job_id,) = orchestrator.active_job_ids
    assert await orchestrator.wait(job_id, limit_sec=60)

    job = await load_job(sessionmaker, job_id)
    assert json.loads(job.kinds_json) == ["review_threads", "ci_failed"]
    assert job.pushed_at is not None
    assert job.base_sha == review.sha
    for event_id in (review.event_id, ci_event):
        assert (await event_row(sessionmaker, event_id)).job_id == job_id
    prompt = (read_capture(claude) or {})["prompt"]
    assert "Questo job ha **2 compiti**" in prompt
    assert "## Compito: pipeline CI fallita" in prompt
    assert "## Compito: commenti di review" in prompt
    assert '<untrusted_input source="ci_log:test">' in prompt
    assert '<untrusted_input source="thread:d-code">' in prompt
    assert set(review.posted) == {"d-code", "d-question"}


async def test_unsolved_ci_still_publishes_the_answers(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    review = await make_review(tmp_path, sessionmaker, untrusted=False)
    mock_gitlab(gitlab_mock, review)
    await add_ci_event(sessionmaker, repo_id=1, mr_id=1, sha=review.sha, fingerprint="ci:x")
    scenario = review_scenario(review, edits=[], commits=[])
    scenario["result"]["outcome"] = "not_fixable"
    scenario["result"]["summary"] = "Manca la variabile DB_URL in CI."
    scenario["result"]["threads"] = [
        {"discussion_id": d, "class": "answer_only", "reply_markdown": "Sure."} for d in THREADS
    ]
    claude = write_fake_claude(review.claude_dir, scenario)
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    await plan_jobs(sessionmaker, orchestrator.settings, orchestrator.enqueue)
    (job_id,) = orchestrator.active_job_ids
    assert await orchestrator.wait(job_id, limit_sec=60)

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert job.needs_human_reason == "CI: Manca la variabile DB_URL in CI."
    assert set(review.posted) == set(THREADS)
    async with sessionmaker() as db:
        rows = (await db.scalars(select(JobThread).where(JobThread.job_id == job_id))).all()
    assert {r.status for r in rows} == {"published"}


# --- consecutive CI fixes ---------------------------------------------------------------


async def test_ci_chain_follows_our_pushes_back_to_a_human_commit(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    await add_job(
        sessionmaker,
        repo_id=setup.repo_id,
        mr_id=setup.mr_id,
        kinds=["ci_failed"],
        base=HUMAN,
        result=BOT1,
    )
    await add_job(
        sessionmaker,
        repo_id=setup.repo_id,
        mr_id=setup.mr_id,
        kinds=["ci_failed"],
        base=BOT1,
        result=BOT2,
    )
    async with sessionmaker() as db:

        def event(sha: str) -> Event:
            return Event(
                mr_id=setup.mr_id,
                repo_id=setup.repo_id,
                kind="ci_failed",
                payload_json=json.dumps({"sha": sha}),
            )

        assert await ci_chain_length(db, event(HUMAN)) == 0
        assert await ci_chain_length(db, event(BOT1)) == 1
        assert await ci_chain_length(db, event(BOT2)) == 2
    # A review fix in the middle starts a fresh chain.
    review_sha = "4" * 40
    await add_job(
        sessionmaker,
        repo_id=setup.repo_id,
        mr_id=setup.mr_id,
        kinds=["review_threads"],
        base=BOT2,
        result=review_sha,
    )
    async with sessionmaker() as db:
        fresh = Event(
            mr_id=setup.mr_id,
            repo_id=setup.repo_id,
            kind="ci_failed",
            payload_json=json.dumps({"sha": review_sha}),
        )
        assert await ci_chain_length(db, fresh) == 0


async def test_third_consecutive_failure_is_held_until_a_manual_start(
    tmp_path: Path,
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notified: list[str] = []

    async def fake_notify(_: Settings, title: str, message: str) -> None:
        notified.append(message)

    monkeypatch.setattr("app.agent.planner.notify", fake_notify)
    setup = await make_setup(tmp_path, sessionmaker)
    async with sessionmaker() as db:
        first = await db.get(Event, setup.event_id)
        assert first is not None
        first.status = EventStatus.OBSOLETE  # the original event of the setup is not used
        await db.commit()
    await add_job(
        sessionmaker,
        repo_id=setup.repo_id,
        mr_id=setup.mr_id,
        kinds=["ci_failed"],
        base=HUMAN,
        result=BOT1,
    )
    await add_job(
        sessionmaker,
        repo_id=setup.repo_id,
        mr_id=setup.mr_id,
        kinds=["ci_failed"],
        base=BOT1,
        result=BOT2,
    )
    held = await add_ci_event(
        sessionmaker, repo_id=setup.repo_id, mr_id=setup.mr_id, sha=BOT2, fingerprint="ci:held"
    )

    queued: list[int] = []
    for _ in range(2):
        summary = await plan_jobs(sessionmaker, settings, queued.append)
        assert summary.skipped == {"correzioni CI consecutive": 1}
    assert queued == []
    event = await event_row(sessionmaker, held)
    assert event.status == EventStatus.NEW
    assert "2 correzioni CI consecutive" in json.loads(event.payload_json)["guard"]["reason"]
    assert len(notified) == 1  # notified once, not at every planner run

    # The human reset: a manual start from the dashboard.
    started = await client.post("/api/jobs", json={"event_id": held})
    assert started.status_code == 201, started.text


# --- daily limit ------------------------------------------------------------------------


async def test_daily_limit_per_mr(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    common: dict[str, Any] = {
        "repo_id": setup.repo_id,
        "mr_id": setup.mr_id,
        "kinds": ["ci_failed"],
    }
    for status in (JobStatus.DONE, JobStatus.FAILED, JobStatus.NEEDS_HUMAN, JobStatus.SUPERSEDED):
        await add_job(sessionmaker, status=status, **common)
    await add_job(sessionmaker, status=JobStatus.CANCELLED, **common)  # does not count
    await add_job(sessionmaker, status=JobStatus.DONE, age=timedelta(hours=25), **common)
    queued: list[int] = []
    assert (await plan_jobs(sessionmaker, settings, queued.append)).created == 1

    async with sessionmaker() as db:
        event = await db.get(Event, setup.event_id)
        assert event is not None
        job = await db.get(Job, event.job_id)
        assert job is not None
        job.status = JobStatus.FAILED
        await db.commit()
    await add_ci_event(
        sessionmaker, repo_id=setup.repo_id, mr_id=setup.mr_id, sha=HUMAN, fingerprint="ci:6th"
    )
    summary = await plan_jobs(sessionmaker, settings, queued.append)
    assert summary.skipped == {"oltre 5 job in 24 h": 1}
    assert len(queued) == 1


async def test_branch_events_are_limited_per_branch(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    for ref, fingerprint in (("feat/a", "b:1"), ("feat/a", "b:2"), ("feat/b", "b:3")):
        await add_ci_event(
            sessionmaker,
            repo_id=setup.repo_id,
            mr_id=None,
            sha=HUMAN,
            fingerprint=fingerprint,
            ref=ref,
        )
    queued: list[int] = []
    summary = await plan_jobs(sessionmaker, settings, queued.append)
    # MR !7, feat/a (two events coalesced) and feat/b.
    assert (summary.ready, summary.created) == (4, 3)
    async with sessionmaker() as db:
        refs = sorted(
            (j.ref or "", len(json.loads(j.kinds_json)))
            for j in (await db.scalars(select(Job))).all()
        )
    assert refs == [("feat/a", 1), ("feat/b", 1), ("feat/x", 1)]


# --- quiet hours ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "hour", "quiet"),
    [
        ("22-07", 23, True),
        ("22-07", 3, True),
        ("22-07", 7, False),
        ("22-07", 12, False),
        ("12:30-14", 13, True),
        ("12:30-14", 12, False),
        ("", 23, False),
        ("garbage", 23, False),
        ("10-10", 10, False),
    ],
)
def test_quiet_hours(spec: str, hour: int, quiet: bool) -> None:
    now = datetime(2026, 10, 30, hour, 0)
    assert in_quiet_hours(spec, now) is quiet


def test_parse_quiet_hours() -> None:
    assert parse_quiet_hours("25-99") is None
    window = parse_quiet_hours(" 22:15 - 07 ")
    assert window is not None
    assert (window[0].hour, window[0].minute, window[1].hour) == (22, 15, 7)


async def test_quiet_hours_postpone_jobs(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await make_setup(tmp_path, sessionmaker)
    hour = datetime.now().astimezone().hour
    quiet = settings.model_copy(update={"quiet_hours": f"{hour}-{(hour + 2) % 24}"})
    summary = await plan_jobs(sessionmaker, quiet, lambda _: None)
    assert (summary.quiet_hours, summary.ready, summary.created) == (True, 1, 0)
