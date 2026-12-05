"""Safe resume at startup ("Resume sicuro").

Nothing runs yet when this is called, so every job left `running`/`verifying`
belongs to a previous process:
- its agent process may still be alive (own process group): killed, after
  checking the PID really is that driver's process (PIDs get reused);
- a job whose commits already reached the remote (pushed, or pushed but not
  yet recorded) is resumed from the publish step: the push is recognised as
  already done and the replies find their tag, so nothing is duplicated;
- any other job becomes `interrupted` and is rescheduled once, as a new job
  on the same events; interrupted twice -> needs_human;
- hook tokens, per-job hook scripts and the session files of interrupted jobs are removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.drivers import get_driver
from app.agent.drivers.base import agent_session_dir
from app.config import Settings
from app.db.base import utcnow
from app.db.models import Event, HookToken, Job, JobStatus, Repo
from app.errors import AppError
from app.git_ops.runner import NETWORK_TIMEOUT_SEC, run_git

KILL_GRACE_SEC = 5.0
STALE_STATUSES = (JobStatus.RUNNING, JobStatus.VERIFYING)


@dataclass(slots=True)
class RecoverySummary:
    killed: list[int] = field(default_factory=list)
    interrupted: list[int] = field(default_factory=list)
    rescheduled: dict[int, int] = field(default_factory=dict)  # old job -> new job
    needs_human: list[int] = field(default_factory=list)
    resume_publish: list[int] = field(default_factory=list)
    queued: list[int] = field(default_factory=list)
    hook_dirs_removed: int = 0

    @property
    def to_enqueue(self) -> list[int]:
        return sorted({*self.queued, *self.rescheduled.values()})


async def process_command(pid: int) -> str | None:
    """Command line of a live process, None if it is gone."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass  # alive, owned by someone else: `ps` will tell what it is
    proc = await asyncio.create_subprocess_exec(
        "ps", "-o", "command=", "-p", str(pid), stdout=asyncio.subprocess.PIPE
    )
    stdout, _ = await proc.communicate()
    command = stdout.decode(errors="replace").strip()
    return command or None


async def kill_orphan_session(pid: int, marker: str) -> bool:
    """Kill the process group of a session that outlived its backend.

    `marker` is the driver's process marker: the PID is only killed when its
    command contains it (PIDs get reused).
    """
    command = await process_command(pid)
    if command is None or marker not in command:
        return False
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGTERM)
    for _ in range(int(KILL_GRACE_SEC / 0.1)):
        if await process_command(pid) is None:
            return True
        await asyncio.sleep(0.1)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)
    return True


async def _kill_orphan(job: Job, settings: Settings) -> bool:
    assert job.pid is not None
    try:
        marker = get_driver(settings, job.driver).process_marker()
    except AppError as exc:
        # Unknown or unavailable driver: never kill blindly, never crash recovery.
        logger.bind(job_id=job.id).warning(
            "Cannot tell the process of driver {driver}: {error}", driver=job.driver, error=exc
        )
        return False
    return await kill_orphan_session(job.pid, marker)


async def remote_head(repo_path: Path, branch: str) -> str | None:
    ref = f"refs/remotes/origin/{branch}"
    fetch = await run_git(
        repo_path,
        "fetch",
        "--no-tags",
        "origin",
        f"+refs/heads/{branch}:{ref}",
        time_limit=NETWORK_TIMEOUT_SEC,
    )
    if not fetch.ok:
        return None
    head = await run_git(repo_path, "rev-parse", ref)
    return head.stdout if head.ok else None


async def _already_pushed(db: AsyncSession, job: Job) -> bool:
    if job.pushed_at is not None:
        return True
    if job.status != JobStatus.VERIFYING or not job.result_sha or not job.ref:
        return False
    repo = await db.get(Repo, job.repo_id)
    if repo is None or not repo.local_path:
        return False
    return await remote_head(Path(repo.local_path), job.ref) == job.result_sha


async def _reschedule(db: AsyncSession, job: Job) -> Job:
    retry = Job(
        mr_id=job.mr_id,
        repo_id=job.repo_id,
        ref=job.ref,
        kinds_json=job.kinds_json,
        driver=job.driver,
        status=JobStatus.QUEUED,
        created_at=utcnow(),
        retry_of=job.id,
    )
    db.add(retry)
    await db.flush()
    await db.execute(update(Event).where(Event.job_id == job.id).values(job_id=retry.id))
    return retry


def _remove_hook_dirs(settings: Settings) -> int:
    jobs_dir = settings.run_path / "jobs"
    if not jobs_dir.is_dir():
        return 0
    removed = 0
    for child in jobs_dir.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed


async def recover_jobs(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> RecoverySummary:
    summary = RecoverySummary()
    async with sessionmaker() as db:
        stale = (
            await db.scalars(select(Job).where(Job.status.in_(STALE_STATUSES)).order_by(Job.id))
        ).all()
        for job in stale:
            log = logger.bind(job_id=job.id)
            if job.pid and await _kill_orphan(job, settings):
                summary.killed.append(job.id)
                log.warning("Killed an agent session left by the previous backend")
            job.pid = None
            if await _already_pushed(db, job):
                job.status = JobStatus.VERIFYING
                summary.resume_publish.append(job.id)
                continue
            job.status = JobStatus.INTERRUPTED
            job.ended_at = utcnow()
            summary.interrupted.append(job.id)
            # A final state: no retry resumes its session (the rescheduled job starts anew).
            await asyncio.to_thread(
                shutil.rmtree, agent_session_dir(settings, job.id), ignore_errors=True
            )
            if job.retry_of is not None:
                job.status = JobStatus.NEEDS_HUMAN
                job.needs_human_reason = "interrotto due volte da un riavvio del backend"
                summary.needs_human.append(job.id)
                continue
            job.error = "backend riavviato durante la sessione: ripianificato"
            retry = await _reschedule(db, job)
            summary.rescheduled[job.id] = retry.id
            log.info("Rescheduled as job {new}", new=retry.id)
        # No session is alive: no hook token may be valid.
        await db.execute(delete(HookToken))
        summary.queued = list(
            (await db.scalars(select(Job.id).where(Job.status == JobStatus.QUEUED))).all()
        )
        await db.commit()
    summary.hook_dirs_removed = await asyncio.to_thread(_remove_hook_dirs, settings)
    if stale or summary.queued:
        logger.info("Recovery: {s}", s=json.dumps(as_dict(summary)))
    return summary


def as_dict(summary: RecoverySummary) -> dict[str, object]:
    return {
        "killed": summary.killed,
        "interrupted": summary.interrupted,
        "rescheduled": summary.rescheduled,
        "needs_human": summary.needs_human,
        "resume_publish": summary.resume_publish,
        "queued": summary.queued,
    }
