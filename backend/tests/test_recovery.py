"""Safe resume at startup (step 11): orphan sessions, rescheduling, publish resume."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.agent.planner import plan_jobs
from app.agent.recovery import kill_orphan_session, process_command
from app.config import Settings
from app.db.base import utcnow
from app.db.models import Event, HookToken, Job, JobStatus
from app.gitlab import GitLabClient
from tests.agent_helpers import agent_settings, fixed_scenario, git, load_job, make_setup
from tests.factories import merge_request
from tests.fake_claude import write_fake_claude
from tests.fake_pi import read_capture, write_fake_pi


def spawn(script: Path, *args: str) -> subprocess.Popen[bytes]:
    """A process in its own group, like a claude session."""
    return subprocess.Popen([str(script), *args], start_new_session=True)


def sleeper(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text("#!/bin/sh\nsleep 30\n")
    script.chmod(0o755)
    return script


async def wait_all(orchestrator: Orchestrator) -> None:
    for job_id in list(orchestrator.active_job_ids):
        assert await orchestrator.wait(job_id, limit_sec=60)


async def test_interrupted_sessions_are_killed_and_rescheduled_once(
    tmp_path: Path,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    claude = sleeper(tmp_path / "bin", "claude")
    other = sleeper(tmp_path / "bin", "not-ours")
    session, unrelated = spawn(claude), spawn(other)
    settings = agent_settings(tmp_path, "http://127.0.0.1:9", claude)
    hook_dir = settings.run_path / "jobs" / "1"
    hook_dir.mkdir(parents=True)
    async with sessionmaker() as db:
        running = Job(
            repo_id=setup.repo_id,
            mr_id=setup.mr_id,
            kinds_json='["ci_failed"]',
            status=JobStatus.RUNNING,
            pid=session.pid,
        )
        # Its PID was reused by another program: never killed.
        verifying = Job(
            repo_id=setup.repo_id,
            kinds_json='["ci_failed"]',
            status=JobStatus.VERIFYING,
            pid=unrelated.pid,
            retry_of=99,
        )
        db.add_all([running, verifying])
        await db.flush()
        event = await db.get(Event, setup.event_id)
        assert event is not None
        event.job_id = running.id
        db.add(
            HookToken(job_id=running.id, token_hash="h", expires_at=utcnow() + timedelta(hours=1))
        )
        await db.commit()
        ids = (running.id, verifying.id)

    orchestrator = Orchestrator(settings, sessionmaker, gitlab)
    summary = await orchestrator.recover()
    try:
        assert summary.killed == [ids[0]]
        assert session.wait(timeout=10) is not None
        assert unrelated.poll() is None
        assert summary.needs_human == [ids[1]]
        (new_id,) = summary.rescheduled.values()
        assert summary.rescheduled == {ids[0]: new_id}
        assert orchestrator.active_job_ids == [new_id]
        await wait_all(orchestrator)

        old = await load_job(sessionmaker, ids[0])
        assert (old.status, old.pid) == (JobStatus.INTERRUPTED, None)
        assert "ripianificato" in (old.error or "")
        second = await load_job(sessionmaker, ids[1])
        assert second.status == JobStatus.NEEDS_HUMAN
        assert "interrotto due volte" in (second.needs_human_reason or "")
        retry = await load_job(sessionmaker, new_id)
        assert retry.retry_of == ids[0]
        async with sessionmaker() as db:
            event = await db.get(Event, setup.event_id)
            assert event is not None and event.job_id == new_id
            assert await db.scalar(select(HookToken.id)) is None
        assert not hook_dir.exists()
    finally:
        unrelated.kill()
        session.kill()


async def test_pushed_but_unrecorded_job_resumes_without_pushing_twice(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="propose")
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    settings = agent_settings(tmp_path, live_url, claude)
    first = Orchestrator(settings, sessionmaker, gitlab)
    await plan_jobs(sessionmaker, settings, first.enqueue)
    await wait_all(first)
    job = await load_job(sessionmaker, 1)
    assert job.status == JobStatus.WAITING_APPROVAL
    # Crash right after `git push`, before the job was updated.
    git(
        Path(job.worktree_path or ""), "push", "-q", "origin", f"{job.result_sha}:refs/heads/feat/x"
    )
    async with sessionmaker() as db:
        stale = await db.get(Job, job.id)
        assert stale is not None
        stale.status = JobStatus.VERIFYING
        await db.commit()
    gitlab_mock.get("/projects/1/protected_branches").respond(json=[{"name": "main"}])
    gitlab_mock.get("/projects/1/merge_requests/7").respond(
        json=merge_request(7, sha=job.result_sha or "", source_branch="feat/x")
    )

    second = Orchestrator(settings, sessionmaker, gitlab)
    summary = await second.recover()
    assert summary.resume_publish == [job.id]
    await wait_all(second)

    resumed = await load_job(sessionmaker, job.id)
    assert resumed.status == JobStatus.PUSHED, (resumed.error, resumed.needs_human_reason)
    assert json.loads(resumed.pushed_commits_json or "[]") == [job.result_sha]
    assert git(setup.bare, "rev-parse", "refs/heads/feat/x") == job.result_sha


async def test_verifying_job_not_pushed_is_rescheduled(
    tmp_path: Path,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    async with sessionmaker() as db:
        job = Job(
            repo_id=setup.repo_id,
            mr_id=setup.mr_id,
            ref="feat/x",
            kinds_json='["ci_failed"]',
            status=JobStatus.VERIFYING,
            result_sha="f" * 40,
        )
        db.add(job)
        await db.commit()
    orchestrator = Orchestrator(settings, sessionmaker, gitlab)
    summary = await orchestrator.recover()
    await wait_all(orchestrator)
    assert summary.resume_publish == []
    assert list(summary.rescheduled) == [job.id]


async def test_process_helpers(tmp_path: Path) -> None:
    proc = await asyncio.create_subprocess_exec("sleep", "30", start_new_session=True)
    try:
        assert "sleep" in (await process_command(proc.pid) or "")
        # The command does not match the claude executable: left alone.
        assert not await kill_orphan_session(proc.pid, "claude")
        assert await kill_orphan_session(proc.pid, "sleep")
        await asyncio.wait_for(proc.wait(), timeout=10)
    finally:
        if proc.returncode is None:
            proc.kill()
    assert await process_command(proc.pid) is None
    assert await process_command(os.getpid()) is not None


async def test_orphan_marker_decides_who_is_killed() -> None:
    proc = await asyncio.create_subprocess_exec("sleep", "30", start_new_session=True)
    try:
        # A PID whose command lacks the driver marker is left alone.
        assert not await kill_orphan_session(proc.pid, "pi-agent-marker")
        assert await process_command(proc.pid) is not None
        assert await kill_orphan_session(proc.pid, "sleep 30")
        await asyncio.wait_for(proc.wait(), timeout=10)
    finally:
        if proc.returncode is None:
            proc.kill()


async def test_recovery_never_kills_a_process_of_an_unavailable_driver(
    tmp_path: Path,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    claude = sleeper(tmp_path / "bin", "claude")
    session = spawn(claude)
    settings = agent_settings(tmp_path, "http://127.0.0.1:9", claude)
    try:
        async with sessionmaker() as db:
            job = Job(
                repo_id=setup.repo_id,
                mr_id=setup.mr_id,
                kinds_json='["ci_failed"]',
                status=JobStatus.RUNNING,
                driver="bogus",
                pid=session.pid,
            )
            db.add(job)
            await db.commit()
        orchestrator = Orchestrator(settings, sessionmaker, gitlab)
        summary = await orchestrator.recover()
        await wait_all(orchestrator)
        assert summary.killed == []
        assert session.poll() is None
        assert summary.interrupted == [job.id]
    finally:
        session.kill()
        session.wait()


async def test_orphan_pi_session_is_killed_and_rescheduled_with_pi(
    tmp_path: Path,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Pi runs as `node …/pi …`: the marker is MaRa's extension on its command line."""
    setup = await make_setup(tmp_path, sessionmaker)
    pi = sleeper(tmp_path / "bin", "pi")
    # Answers the driver check of the rescheduled job right away.
    pi.write_text('#!/bin/sh\n[ "$1" = --version ] && echo 0.73.1 && exit 0\nsleep 30\n')
    extension = "/opt/mara/backend/app/agent/pi_extension/mara.ts"
    session = spawn(pi, "--mode", "json", "-e", extension)
    # The same executable without the extension: not a MaRa session, left alone.
    foreign = spawn(pi)
    settings = agent_settings(tmp_path, "http://127.0.0.1:9", pi, driver="pi")
    session_dir = settings.run_path / "sessions" / "1"
    session_dir.mkdir(parents=True)
    (session_dir / "old.jsonl").write_text("{}\n")
    try:
        async with sessionmaker() as db:
            ours = Job(
                repo_id=setup.repo_id,
                mr_id=setup.mr_id,
                kinds_json='["ci_failed"]',
                status=JobStatus.RUNNING,
                driver="pi",
                pid=session.pid,
            )
            theirs = Job(
                repo_id=setup.repo_id,
                kinds_json='["ci_failed"]',
                status=JobStatus.RUNNING,
                driver="pi",
                pid=foreign.pid,
                retry_of=99,
            )
            db.add_all([ours, theirs])
            await db.flush()
            event = await db.get(Event, setup.event_id)
            assert event is not None
            event.job_id = ours.id
            await db.commit()
            assert ours.id == 1

        orchestrator = Orchestrator(settings, sessionmaker, gitlab)
        summary = await orchestrator.recover()
        await wait_all(orchestrator)

        assert summary.killed == [ours.id]
        assert session.wait(timeout=10) is not None
        assert foreign.poll() is None
        # The interrupted job's session files go; its retry keeps the driver.
        assert not session_dir.exists()
        (new_id,) = summary.rescheduled.values()
        retry = await load_job(sessionmaker, new_id)
        assert (retry.retry_of, retry.driver) == (ours.id, "pi")
    finally:
        foreign.kill()
        session.kill()
        foreign.wait()
        session.wait()


async def test_rescheduled_job_never_runs_an_unchecked_pi(
    tmp_path: Path,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """Recovery enqueues without the planner: the job's own driver check still applies."""
    setup = await make_setup(tmp_path, sessionmaker)
    pi = write_fake_pi(
        tmp_path / "bin", {**fixed_scenario(setup, driver="pi"), "version": "0.72.0"}
    )
    settings = agent_settings(tmp_path, "http://127.0.0.1:9", pi, driver="pi")
    async with sessionmaker() as db:
        stale = Job(
            repo_id=setup.repo_id,
            mr_id=setup.mr_id,
            kinds_json='["ci_failed"]',
            status=JobStatus.RUNNING,
            driver="pi",
        )
        db.add(stale)
        await db.flush()
        event = await db.get(Event, setup.event_id)
        assert event is not None
        event.job_id = stale.id
        await db.commit()

    orchestrator = Orchestrator(settings, sessionmaker, gitlab)
    # As at startup (main.py): the check fails, the recovery still enqueues the retry.
    assert "0.72.0" in (await orchestrator.check_driver() or "")
    summary = await orchestrator.recover()
    await wait_all(orchestrator)

    (new_id,) = summary.rescheduled.values()
    retry = await load_job(sessionmaker, new_id)
    assert retry.status == JobStatus.FAILED
    assert "0.72.0" in (retry.error or "") and "0.73.1" in (retry.error or "")
    assert read_capture(pi) is None
    assert not (settings.run_path / "jobs" / str(new_id)).exists()
