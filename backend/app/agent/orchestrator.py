"""Runs the agent sessions (F5): queue, at most MAX_PARALLEL_SESSIONS at a time.

For one job:
1. detached worktree on the head the event refers to (moved -> `superseded`);
2. `.mr-autofix/` created up front (the policy only lets the agent write result.json);
3. per-job hooks installed and health-checked by running the real script;
4. `claude -p` with the prompt on stdin, every stream line stored as a job event;
5. result.json validated, commits and diff inspected;
6. verification (F7.2-4): ancestry, merge commits, forbidden files, diff guard,
   the repo's tests run again; red tests -> one retry with `claude --resume`;
7. the repo's autonomy (F7.5): `propose` waits for Approve & Push, `push`/`full`
   push right away (F7.6, only ever by the orchestrator, never forced).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.drivers import AgentDriver, get_driver
from app.agent.drivers.base import agent_session_dir, event_type, trim
from app.agent.planner import trusted_threads
from app.agent.process import AgentProcess, SessionRun
from app.agent.prompts import (
    CiPromptInput,
    ConflictPromptInput,
    FailedCiJob,
    ReviewPromptInput,
    build_session_prompt,
    build_tests_failed_prompt,
)
from app.agent.publish import PushOutcome, PushRequest, push_commits
from app.agent.recovery import RecoverySummary, recover_jobs
from app.agent.replies import ReplyTarget, publish_automatic, publish_row, store_threads
from app.agent.result import Outcome, ResultError, SessionResult, read_result
from app.agent.threads import thread_context
from app.agent.verify import (
    DIFF_GUARD_REASON,
    TestRun,
    descends_from,
    review,
    run_test_command,
)
from app.ci.ci_config import CI_CONFIG_FILE, job_scripts, load_ci_config
from app.ci.retry import (
    CI_EVENT_KINDS,
    RetryReport,
    job_ci_event_ids,
    retry_event_failures,
    retryable_failures,
)
from app.config import Settings
from app.db.base import utcnow
from app.db.models import (
    ORCHESTRATOR_EVENT,
    AutonomyLevel,
    CiFailure,
    CiJobDecision,
    Event,
    EventKind,
    EventStatus,
    Job,
    JobEvent,
    JobStatus,
    JobThread,
    MergeRequest,
    Repo,
    RetryRequester,
    ThreadClass,
    ThreadReplyStatus,
)
from app.errors import AppError, NotFoundError, ValidationError
from app.events.store import close_stopped_job, event_payload, has_draft_replies
from app.git_ops.inspect import (
    CommitInfo,
    diff_stats,
    dirty_paths,
    head_sha,
    list_commits,
    own_changes,
)
from app.git_ops.runner import run_git
from app.git_ops.worktree import (
    AGENT_DIR,
    BranchMovedError,
    create_worktree,
    remove_worktree,
    worktree_name,
)
from app.gitlab import GitLabClient
from app.gitlab.schemas import GitLabUser
from app.hooks.installer import install_hooks, uninstall_hooks, verify_hooks
from app.hooks.signals import stop_signals
from app.notify import notify
from app.repos.service import denied_paths

THREADS_REASON = "thread da gestire a mano:"
# Jobs whose CI can be retried by hand (`Rilancia job CI`, F3.3).
RETRY_CI_JOB_STATUSES = frozenset({JobStatus.NEEDS_HUMAN, JobStatus.FAILED})
# Reviewers asked again after a push: those who already gave a review (not approvals).
REREVIEW_STATES = frozenset({"reviewed", "requested_changes"})
INSPECTION_EVENT = "orchestrator:inspection"
# How long a `driver.check()` result is reused (it spawns the CLI).
DRIVER_CHECK_MAX_AGE_SEC = 60.0
_FINAL_STATUSES = frozenset(
    {
        JobStatus.WAITING_APPROVAL,
        JobStatus.PUSHED,
        JobStatus.DONE,
        JobStatus.NEEDS_HUMAN,
        JobStatus.FAILED,
        JobStatus.SUPERSEDED,
        JobStatus.CANCELLED,
        JobStatus.INTERRUPTED,
    }
)


@dataclass(slots=True)
class ReviewPlan:
    project_id: int
    project_path: str
    mr_iid: int
    mr_title: str
    source_branch: str
    target_branch: str
    lint_command: str | None
    # discussion_id -> last author, trusted threads only.
    threads: dict[str, str]


@dataclass(slots=True)
class JobPlan:
    job_id: int
    repo_id: int
    repo_path: Path
    branch: str
    # None for review jobs until the worktree exists: they start from the current head.
    sha: str | None
    also_fetch: tuple[str, ...]
    worktree_name: str
    kinds: list[str]
    denied_paths: list[str]
    test_command: str | None
    skip_git_hooks: bool = False
    seed_patch: str | None = None
    seeded: bool = False
    prompt_input: CiPromptInput | None = None
    review: ReviewPlan | None = None
    conflict: ConflictPromptInput | None = None
    # Set once the session was resumed after red tests (one retry only).
    resumed: bool = False
    # The job's driver, fixed when it was planned (a resume needs the same CLI).
    driver: str = "claude"

    @property
    def base(self) -> str:
        assert self.sha is not None
        return self.sha


@dataclass(slots=True)
class Inspection:
    commits: list[CommitInfo]
    head: str | None
    diff_lines: int
    files_changed: int
    paths: list[str]
    dirty: list[str]
    warnings: list[str]

    def as_payload(self) -> dict[str, Any]:
        return {
            "head": self.head,
            "commits": [
                {
                    "sha": c.sha,
                    "subject": c.subject,
                    "co_author": c.co_author,
                    "is_merge": c.is_merge,
                }
                for c in self.commits
            ],
            "diff_lines": self.diff_lines,
            "files_changed": self.files_changed,
            "paths": self.paths,
            "dirty": self.dirty,
            "warnings": self.warnings,
        }


class JobAbortedError(AppError):
    status_code = 409
    code = "job_aborted"


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        gitlab: GitLabClient,
    ):
        self.settings = settings
        self.sessionmaker = sessionmaker
        self.gitlab = gitlab
        self._current_user: GitLabUser | None = None
        self.last_recovery: RecoverySummary | None = None
        self._stopping = False
        self._slots = asyncio.Semaphore(max(1, settings.max_parallel_sessions))
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._processes: dict[int, AgentProcess] = {}
        self._cancel_requested: set[int] = set()
        # Why the configured driver cannot run sessions (None = it can): the planner
        # creates no job meanwhile and the dashboard shows the reason.
        self.unavailable_reason: str | None = None
        # Last `check()` per driver name: (settings it ran with, monotonic time, reason).
        self._checks: dict[str, tuple[Settings, float, str | None]] = {}

    @property
    def driver(self) -> AgentDriver:
        """The configured driver, the one new jobs get."""
        # Built on demand: `settings` may be replaced after construction (tests do).
        return get_driver(self.settings)

    def _driver_for(self, plan: JobPlan) -> AgentDriver:
        return get_driver(self.settings, plan.driver)

    async def _check(self, name: str, max_age_sec: float | None) -> str | None:
        """Why driver `name` cannot run a session (None = it can); cached `max_age_sec`."""
        cached = self._checks.get(name)
        if (
            max_age_sec is not None
            and cached is not None
            and cached[0] is self.settings
            and time.monotonic() - cached[1] < max_age_sec
        ):
            return cached[2]
        reason: str | None = None
        try:
            await get_driver(self.settings, name).check()
        except AppError as exc:
            reason = exc.message
            if cached is None or cached[2] != reason:
                logger.warning("Agent driver {n} unavailable: {r}", n=name, r=reason)
        self._checks[name] = (self.settings, time.monotonic(), reason)
        return reason

    async def check_driver(self, max_age_sec: float | None = None) -> str | None:
        """The configured driver's check, again unless younger than `max_age_sec`."""
        self.unavailable_reason = await self._check(self.settings.agent_driver, max_age_sec)
        return self.unavailable_reason

    # --- queue -------------------------------------------------------------

    @property
    def active_job_ids(self) -> list[int]:
        return sorted(self._tasks)

    @property
    def running_job_ids(self) -> list[int]:
        return sorted(self._processes)

    def enqueue(self, job_id: int) -> None:
        if job_id in self._tasks:
            return
        task = asyncio.create_task(self._run(job_id), name=f"job-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(job_id, None))

    async def recover(self) -> RecoverySummary:
        """At startup ("Resume sicuro", see `recovery`): then queued jobs restart and the
        jobs whose commits already reached the remote finish their publish step."""
        summary = await recover_jobs(self.sessionmaker, self.settings)
        self.last_recovery = summary
        for job_id in summary.to_enqueue:
            self.enqueue(job_id)
        for job_id in summary.resume_publish:
            task = asyncio.create_task(self._resume_publish(job_id), name=f"publish-{job_id}")
            self._tasks[job_id] = task
            task.add_done_callback(lambda _, j=job_id: self._tasks.pop(j, None))
        return summary

    async def _resume_publish(self, job_id: int) -> None:
        try:
            await self._note(job_id, "ripresa dopo il riavvio: completamento della pubblicazione")
            await self._publish(job_id)
        except Exception as exc:  # noqa: BLE001 - a job must never kill the orchestrator
            logger.bind(job_id=job_id).exception("Publish resume crashed")
            await self._finish(job_id, JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}")

    async def cancel(self, job_id: int) -> bool:
        """Cancel a queued or running job; False if it is not active."""
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
                return False
            if job.status == JobStatus.QUEUED and job_id not in self._processes:
                job.status = JobStatus.CANCELLED
                job.ended_at = utcnow()
                await db.commit()
        self._cancel_requested.add(job_id)
        process = self._processes.get(job_id)
        if process is not None:
            await process.cancel()
        return True

    async def stop(self) -> None:
        """Service shutdown: sessions are killed but their jobs keep `running`/`verifying`,
        so the next startup's recovery reschedules them (once) instead of losing them."""
        self._stopping = True
        for process in list(self._processes.values()):
            await process.cancel()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self, job_id: int, limit_sec: float | None = None) -> bool:
        """Until the job's task is over (or `limit_sec`); True if it is over."""
        task = self._tasks.get(job_id)
        if task is None:
            return True
        done, _ = await asyncio.wait({task}, timeout=limit_sec)
        return bool(done)

    async def _run(self, job_id: int) -> None:
        async with self._slots:
            log = logger.bind(job_id=job_id)
            try:
                await self._execute(job_id)
            except asyncio.CancelledError:
                if not self._stopping:
                    await self._finish(job_id, JobStatus.CANCELLED, error="job interrotto")
                raise
            except Exception as exc:  # noqa: BLE001 - a job must never kill the orchestrator
                log.exception("Job crashed")
                await self._finish(job_id, JobStatus.FAILED, error=f"{type(exc).__name__}: {exc}")
            finally:
                self._processes.pop(job_id, None)
                self._cancel_requested.discard(job_id)
                stop_signals.pop(job_id, None)

    # --- persistence helpers -----------------------------------------------

    async def _note(self, job_id: int, message: str, **extra: Any) -> None:
        async with self.sessionmaker() as db:
            db.add(
                JobEvent(
                    job_id=job_id,
                    type=ORCHESTRATOR_EVENT,
                    payload_json=json.dumps({"message": message, **extra}, default=str),
                )
            )
            await db.commit()

    async def _store_message(self, job_id: int, message: dict[str, Any]) -> None:
        async with self.sessionmaker() as db:
            db.add(
                JobEvent(
                    job_id=job_id,
                    type=event_type(message)[:64],
                    payload_json=json.dumps(trim(message), default=str),
                )
            )
            await db.commit()

    async def _update(self, job_id: int, **values: Any) -> None:
        async with self.sessionmaker() as db:
            await db.execute(update(Job).where(Job.id == job_id).values(**values))
            await db.commit()

    async def _finish(self, job_id: int, status: JobStatus, **values: Any) -> None:
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status in _FINAL_STATUSES:
                return
            job.status = status
            job.ended_at = utcnow()
            job.pid = None
            for key, value in values.items():
                setattr(job, key, value)
            await db.commit()
            repo = await db.get(Repo, job.repo_id)
        # No more sessions for this job: its session files (Pi) go.
        await asyncio.to_thread(
            shutil.rmtree, agent_session_dir(self.settings, job_id), ignore_errors=True
        )
        logger.bind(job_id=job_id).info("Job finished: {status}", status=status)
        if status == JobStatus.NEEDS_HUMAN:
            target = f"{repo.path_with_namespace if repo else ''} {job.ref or ''}".strip()
            await notify(
                self.settings,
                "MaRa: serve un intervento",
                f"{target}: {job.needs_human_reason or ''}",
            )

    # --- the job -----------------------------------------------------------

    async def _plan(self, job_id: int) -> JobPlan | None:
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status != JobStatus.QUEUED:
                return None
            repo = await db.get(Repo, job.repo_id)
            if repo is None or not repo.local_path:
                raise JobAbortedError("progetto senza clone locale")
            mr = await db.get(MergeRequest, job.mr_id) if job.mr_id else None
            events = (
                await db.scalars(select(Event).where(Event.job_id == job_id).order_by(Event.id))
            ).all()
            if not events:
                raise JobAbortedError("job senza eventi")
            failures = (
                await db.scalars(
                    select(CiFailure)
                    .where(
                        CiFailure.event_id.in_([e.id for e in events]),
                        CiFailure.decision == CiJobDecision.AGENT,
                    )
                    .order_by(CiFailure.id)
                )
            ).all()
        kinds = json.loads(job.kinds_json or "[]")
        branch = mr.source_branch if mr is not None else job.ref
        if not branch:
            raise JobAbortedError("job senza branch")
        plan = JobPlan(
            job_id=job_id,
            driver=job.driver,
            repo_id=repo.id,
            repo_path=Path(repo.local_path),
            kinds=kinds,
            denied_paths=denied_paths(repo),
            test_command=repo.test_command or repo.detected_test_command,
            skip_git_hooks=repo.skip_git_hooks,
            seed_patch=job.seed_patch,
            branch=branch,
            sha=None,
            also_fetch=(mr.target_branch,) if mr is not None else (),
            worktree_name=worktree_name(
                job_id, mr_iid=mr.iid if mr is not None else None, ref=branch
            ),
        )
        if EventKind.REVIEW_THREADS in kinds:
            threads = {
                str(t["discussion_id"]): str(t.get("author") or "")
                for e in events
                if e.kind == EventKind.REVIEW_THREADS
                for t in trusted_threads(e)
            }
            if mr is None or repo.gitlab_project_id is None or not threads:
                raise JobAbortedError("nessun thread da gestire")
            plan.review = ReviewPlan(
                project_id=repo.gitlab_project_id,
                project_path=repo.path_with_namespace,
                mr_iid=mr.iid,
                mr_title=mr.title,
                source_branch=mr.source_branch,
                target_branch=mr.target_branch,
                lint_command=repo.lint_command or repo.detected_lint_command,
                threads=threads,
            )
        conflict_events = [e for e in events if e.kind == EventKind.CONFLICT]
        if conflict_events:
            conflict_payload = event_payload(conflict_events[-1])
            mr_sha, target_sha = conflict_payload.get("sha"), conflict_payload.get("target_sha")
            if mr is None or not isinstance(mr_sha, str) or not isinstance(target_sha, str):
                raise JobAbortedError("evento di conflitto incompleto")
            # The merge starts from the MR head the conflict was detected on.
            plan.sha = mr_sha
            plan.conflict = ConflictPromptInput(
                project=repo.path_with_namespace,
                worktree=Path(),
                sha=mr_sha,
                mr_iid=mr.iid,
                mr_title=mr.title,
                source_branch=mr.source_branch,
                target_branch=mr.target_branch,
                target_sha=target_sha,
                test_command=plan.test_command,
                lint_command=repo.lint_command or repo.detected_lint_command,
                denied_paths=plan.denied_paths,
                max_diff_lines=self.settings.max_diff_lines,
                max_files=self.settings.max_files,
            )
        ci_events = [e for e in events if e.kind in CI_EVENT_KINDS]
        if not ci_events:
            return plan

        # CI (alone, or coalesced with the threads of the same MR): the worktree starts
        # from the sha of the failed pipeline.
        payload = event_payload(ci_events[-1])
        sha = payload.get("sha")
        if not isinstance(sha, str) or not sha:
            raise JobAbortedError("evento senza sha")
        jobs = [
            FailedCiJob(
                name=f.name,
                stage=f.stage,
                failure_reason=f.failure_reason,
                web_url=f.web_url,
                log_excerpt=f.log_excerpt,
            )
            for f in failures
        ]
        if not jobs:
            raise JobAbortedError("nessun job CI da correggere")
        plan.sha = sha
        plan.prompt_input = CiPromptInput(
            project=repo.path_with_namespace,
            worktree=Path(),
            sha=sha,
            pipeline_url=payload.get("pipeline_url"),
            jobs=jobs,
            mr_iid=mr.iid if mr is not None else None,
            mr_title=mr.title if mr is not None else None,
            source_branch=mr.source_branch if mr is not None else None,
            target_branch=mr.target_branch if mr is not None else None,
            ref=branch,
            tag=tag if isinstance(tag := payload.get("tag"), str) else None,
            test_command=plan.test_command,
            lint_command=repo.lint_command or repo.detected_lint_command,
            denied_paths=plan.denied_paths,
            max_diff_lines=self.settings.max_diff_lines,
            max_files=self.settings.max_files,
        )
        return plan

    async def _me(self) -> GitLabUser:
        if self._current_user is None:
            self._current_user = await self.gitlab.get_current_user()
        return self._current_user

    async def _review_input(self, plan: JobPlan, worktree: Path) -> ReviewPromptInput | None:
        """Threads fetched again now: the ones no longer active are dropped (None: all)."""
        review = plan.review
        assert review is not None
        me = await self._me()
        contexts = []
        for discussion_id in review.threads:
            discussion = await self.gitlab.get_discussion(
                review.project_id, review.mr_iid, discussion_id
            )
            notes = [n for n in discussion.notes if not n.system] if discussion else []
            resolved = (
                bool(notes)
                and all(n.resolved for n in notes if n.resolvable)
                and any(n.resolvable for n in notes)
            )
            if discussion is None or not notes or notes[-1].author.id == me.id or resolved:
                await self._note(plan.job_id, f"thread {discussion_id} non più attivo")
                continue
            contexts.append(await thread_context(worktree, discussion))
        review.threads = {c.discussion_id: review.threads[c.discussion_id] for c in contexts}
        if not contexts:
            return None
        try:
            reviewers = [
                (r.user.username, r.state)
                for r in await self.gitlab.list_reviewers(review.project_id, review.mr_iid)
            ]
        except AppError:
            reviewers = []
        return ReviewPromptInput(
            project=review.project_path,
            worktree=worktree,
            sha=plan.base,
            mr_iid=review.mr_iid,
            mr_title=review.mr_title,
            source_branch=review.source_branch,
            target_branch=review.target_branch,
            threads=contexts,
            reviewers=reviewers,
            test_command=plan.test_command,
            lint_command=review.lint_command,
            denied_paths=plan.denied_paths,
            max_diff_lines=self.settings.max_diff_lines,
            max_files=self.settings.max_files,
        )

    def _with_ci_config(self, data: CiPromptInput, worktree: Path) -> CiPromptInput:
        config = load_ci_config(worktree)
        jobs = []
        for job in data.jobs:
            found = job_scripts(config, job.name)
            jobs.append(
                FailedCiJob(
                    name=job.name,
                    stage=job.stage,
                    failure_reason=job.failure_reason,
                    web_url=job.web_url,
                    log_excerpt=job.log_excerpt,
                    scripts=found.scripts if found else {},
                    extends=found.extends if found else [],
                    in_ci_config=found is not None,
                )
            )
        has_config = (worktree / CI_CONFIG_FILE).is_file()
        return replace(data, worktree=worktree, jobs=jobs, has_ci_config=has_config)

    async def _execute(self, job_id: int) -> None:
        try:
            plan = await self._plan(job_id)
        except JobAbortedError as exc:
            await self._finish(job_id, JobStatus.FAILED, error=exc.message)
            return
        if plan is None:
            return
        if job_id in self._cancel_requested:
            await self._finish(job_id, JobStatus.CANCELLED)
            return

        if plan.sha:
            await self._update(job_id, base_sha=plan.sha)
        try:
            worktree = await create_worktree(
                plan.repo_path,
                plan.worktree_name,
                branch=plan.branch,
                expected_sha=plan.sha,
                also_fetch=plan.also_fetch,
            )
        except BranchMovedError as exc:
            # The new head may already contain a fix: the reconcile will look at it again.
            await self._finish(job_id, JobStatus.SUPERSEDED, error=exc.message)
            return
        except AppError as exc:
            await self._finish(job_id, JobStatus.FAILED, error=f"worktree: {exc.message}")
            return
        await asyncio.to_thread((worktree / AGENT_DIR).mkdir, exist_ok=True)
        plan.sha = plan.sha or await head_sha(worktree)
        await self._update(
            job_id, worktree_path=str(worktree), started_at=utcnow(), base_sha=plan.sha
        )
        await self._note(job_id, "worktree pronto", worktree=str(worktree), sha=plan.sha)
        if plan.seed_patch:
            applied = await run_git(worktree, "apply", "--index", plan.seed_patch)
            plan.seeded = applied.ok
            await self._note(
                job_id,
                "patch di partenza applicata" if applied.ok else "patch di partenza NON applicata",
                patch=plan.seed_patch,
                stderr=applied.stderr[-500:],
            )

        review_input: ReviewPromptInput | None = None
        if plan.review is not None:
            try:
                review_input = await self._review_input(plan, worktree)
            except AppError as exc:
                await self._finish(job_id, JobStatus.FAILED, error=f"GitLab: {exc.message}")
                return
            if review_input is None:
                plan.review = None
        if plan.review is None and plan.prompt_input is None and plan.conflict is None:
            await self._finish(job_id, JobStatus.DONE, summary="nessun thread ancora attivo")
            await self._remove_worktree_of(job_id)
            return
        ci_input = self._with_ci_config(plan.prompt_input, worktree) if plan.prompt_input else None
        conflict_input = (
            replace(plan.conflict, worktree=worktree, sha=plan.base) if plan.conflict else None
        )
        prompt = build_session_prompt(
            ci=ci_input,
            review=review_input,
            conflict=conflict_input,
            skip_git_hooks=plan.skip_git_hooks,
            seeded=plan.seeded,
            trailer=self._driver_for(plan).co_author_trailer(),
        )
        run = await self._agent_session(plan, worktree, prompt)
        if run is not None:
            await self._conclude(plan, worktree, run)

    async def _agent_session(
        self, plan: JobPlan, worktree: Path, prompt: str, resume: str | None = None
    ) -> SessionRun | None:
        """One agent run with fresh hooks; None if it never started (job finished)."""
        job_id = plan.job_id
        # Every way in (planner, manual start, recovery, a job of another driver) passes
        # here: never a session on a CLI that failed its check (e.g. an untested Pi).
        if unavailable := await self._check(plan.driver, DRIVER_CHECK_MAX_AGE_SEC):
            await self._finish(job_id, JobStatus.FAILED, error=unavailable)
            return None
        driver = self._driver_for(plan)
        if refused := await asyncio.to_thread(driver.refuse_reason, worktree):
            await self._finish(job_id, JobStatus.NEEDS_HUMAN, needs_human_reason=refused)
            return None
        async with self.sessionmaker() as db:
            installed = await install_hooks(db, job_id, self.settings)
        try:
            # Tool calls are only approved while the job is running.
            await self._update(job_id, status=JobStatus.RUNNING)
            try:
                await verify_hooks(installed, worktree, driver=driver.name)
            except AppError as exc:
                await self._finish(job_id, JobStatus.FAILED, error=exc.message)
                return None
            await self._note(job_id, "hook verificati")
            label = "sessione ripresa" if resume else "sessione avviata"
            await self._note(job_id, label, prompt=prompt, driver=driver.name)
            prepared = await asyncio.to_thread(driver.prepare, job_id, installed, worktree)
            process = AgentProcess()
            self._processes[job_id] = process
            if job_id in self._cancel_requested:
                await process.cancel()

            async def on_start(pid: int) -> None:
                await self._update(job_id, pid=pid)

            async def on_message(message: dict[str, Any]) -> None:
                if driver.should_store(message):
                    await self._store_message(job_id, message)

            run = await process.run(
                driver.command(prepared, resume=resume),
                prompt=prompt,
                cwd=worktree,
                env=driver.env(prepared, hooks_path=await self._hooks_path(plan)),
                timeout_sec=self.settings.session_timeout_min * 60,
                parse_line=driver.parse_line,
                update_stats=driver.update_stats,
                on_message=on_message,
                on_start=on_start,
            )
            self._processes.pop(job_id, None)
            ref = await asyncio.to_thread(driver.session_ref, prepared, run.stats)
            await self._record_stats(job_id, run, ref)
            return run
        finally:
            async with self.sessionmaker() as db:
                await uninstall_hooks(db, job_id, self.settings)

    async def _hooks_path(self, plan: JobPlan) -> Path | None:
        """An empty hooks folder for repos with `skip_git_hooks`, None otherwise."""
        if not plan.skip_git_hooks:
            return None
        empty = self.settings.run_path / "no-git-hooks"
        await asyncio.to_thread(empty.mkdir, parents=True, exist_ok=True)
        return empty

    async def _record_stats(self, job_id: int, run: SessionRun, session_ref: str | None) -> None:
        """Usage of this run added to the job's (a resumed session counts twice).

        `session_ref`: what resumes the session (claude: its id; Pi: its JSONL file).
        """
        stats = run.stats
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None:
                return
            job.status = JobStatus.VERIFYING
            job.pid = None
            job.agent_session_id = session_ref or job.agent_session_id
            job.model = stats.model or job.model

            def add(current: int | float | None, extra: int | float | None) -> Any:
                return extra if current is None else current + (extra or 0)

            job.num_turns = add(job.num_turns, stats.num_turns)
            job.tokens_in = add(job.tokens_in, stats.tokens_in)
            job.tokens_out = add(job.tokens_out, stats.tokens_out)
            job.tokens_cache = add(job.tokens_cache, stats.tokens_cache)
            job.cost_usd_estimate = add(job.cost_usd_estimate, stats.cost_usd)
            await db.commit()

    async def _inspect(self, worktree: Path, base: str, result: SessionResult | None) -> Inspection:
        commits = await list_commits(worktree, base)
        stats = await diff_stats(worktree, base)
        dirty = await dirty_paths(worktree)
        warnings: list[str] = []
        if dirty:
            warnings.append(
                f"modifiche non committate (non verranno pubblicate): {', '.join(dirty[:10])}"
            )
        missing = [c.sha[:12] for c in commits if c.co_author is None]
        if missing:
            warnings.append(f"commit senza trailer Co-Authored-By: {', '.join(missing)}")
        if result is not None:
            actual = {c.sha for c in commits}
            declared = set(result.commits)
            if declared - actual:
                warnings.append("result.json elenca commit che non sono nel worktree")
            if actual - declared:
                warnings.append("ci sono commit non elencati in result.json")
        return Inspection(
            commits=commits,
            head=await head_sha(worktree),
            diff_lines=stats.lines,
            files_changed=stats.files,
            paths=stats.paths,
            dirty=dirty,
            warnings=warnings,
        )

    async def _conclude(self, plan: JobPlan, worktree: Path, run: SessionRun) -> None:
        job_id = plan.job_id
        if run.cancelled:
            if self._stopping:
                return  # left to the recovery at the next startup
            await self._finish(job_id, JobStatus.CANCELLED, error="annullato dall'utente")
            return
        result: SessionResult | None = None
        result_error: str | None = None
        try:
            result = await asyncio.to_thread(read_result, worktree)
        except ResultError as exc:
            result_error = str(exc)

        inspection = await self._inspect(worktree, plan.base, result)
        async with self.sessionmaker() as db:
            db.add(
                JobEvent(
                    job_id=job_id,
                    type=INSPECTION_EVENT,
                    payload_json=json.dumps(inspection.as_payload()),
                )
            )
            await db.commit()
        common: dict[str, Any] = {
            "result_sha": inspection.head if inspection.commits else None,
            "diff_lines": inspection.diff_lines,
            "files_changed": inspection.files_changed,
        }

        if run.timed_out:
            await self._finish(
                job_id,
                JobStatus.FAILED,
                error=f"timeout: sessione oltre {self.settings.session_timeout_min} minuti",
                **common,
            )
            return
        if result is None:
            reason = run.error or result_error or "result.json assente"
            if run.stats.is_error or (run.exit_code not in (0, None)):
                tail = run.stats.result_text or run.stderr_tail
                reason = f"{reason} ({plan.driver}: {run.stats.result_subtype or run.exit_code}"
                reason += f", {tail[-500:]})" if tail else ")"
            await self._finish(job_id, JobStatus.FAILED, error=reason, **common)
            return

        values = {
            **common,
            "outcome": result.outcome,
            "summary": result.summary,
            "result_json": result.model_dump_json(by_alias=True),
        }
        # The tasks that need commits (CI, conflicts) left unsolved: with threads in the
        # same job their replies are still published, then the job needs a human.
        ci_problem: str | None = None
        retry_ci = False
        code_tasks = [
            name
            for name, on in (("conflitti", plan.conflict), ("CI", plan.prompt_input))
            if on is not None
        ]
        if code_tasks:
            if result.outcome == Outcome.RETRY_CI:
                if plan.conflict is not None:
                    ci_problem = "esito retry_ci non ammesso con i conflitti da risolvere"
                elif not inspection.commits:
                    retry_ci = True
                elif plan.review is None:
                    ci_problem = "esito retry_ci ma ci sono commit nel worktree"
                else:
                    # The commits answer the threads: their push starts a new pipeline.
                    await self._note(job_id, "retry_ci con commit: la CI riparte con il push")
            elif result.outcome not in (Outcome.FIXED, Outcome.PARTIALLY_FIXED):
                ci_problem = result.summary
            elif not inspection.commits:
                ci_problem = f"esito {result.outcome} ma nessun commit nel worktree"
        if retry_ci:
            report = await self._retry_ci(plan)
            if report.errors or not report.retried:
                ci_problem = f"rilancio dei job CI non riuscito ({report.text})"
            elif plan.review is None:
                await self._finish(job_id, JobStatus.DONE, **values)
                return
        if plan.review is not None:
            async with self.sessionmaker() as db:
                warnings = await store_threads(db, job_id, result, plan.review.threads)
            for warning in warnings:
                await self._note(job_id, warning)
            if ci_problem:
                values["needs_human_reason"] = f"{' e '.join(code_tasks)}: {ci_problem}"
            if not inspection.commits:
                # Answers only: nothing to verify or push.
                await self._decide(plan, result, values)
                return
        elif ci_problem:
            await self._finish(
                job_id, JobStatus.NEEDS_HUMAN, needs_human_reason=ci_problem, **values
            )
            return

        # F7.2-3: commits, forbidden files, diff guard.
        paths, lines = inspection.paths, inspection.diff_lines
        if plan.conflict is not None:
            # A merge brings the whole target branch in: only the agent's own changes
            # (conflict resolution and later commits) are guarded.
            own = await own_changes(worktree, inspection.commits)
            paths, lines = own.paths, own.lines
            values.update(diff_lines=own.lines, files_changed=own.files)
            await self._note(
                job_id, "modifiche proprie dell'agente", lines=own.lines, paths=own.paths
            )
            if not await descends_from(worktree, plan.conflict.target_sha):
                await self._finish(
                    job_id,
                    JobStatus.NEEDS_HUMAN,
                    needs_human_reason=f"{plan.conflict.target_branch} non è stato unito",
                    **values,
                )
                return
        if reason := review(
            inspection.commits,
            paths,
            lines,
            descends=await descends_from(worktree, plan.base),
            denied=plan.denied_paths,
            allow_merge=plan.conflict is not None,
            max_lines=self.settings.max_diff_lines,
            max_files=self.settings.max_files,
        ):
            await self._finish(job_id, JobStatus.NEEDS_HUMAN, needs_human_reason=reason, **values)
            return

        # F7.4: the repo's tests, run by the orchestrator whatever the agent declared.
        if plan.test_command:
            await self._update(job_id, **values)
            await self._note(job_id, "test del repo", command=plan.test_command)
            tests = await run_test_command(
                plan.test_command,
                worktree,
                self.settings.test_timeout_min * 60,
                self._driver_for(plan).env_prefixes,
            )
            values["test_output"] = tests.output
            await self._note(
                job_id,
                "test verdi" if tests.passed else "test rossi",
                exit_code=tests.exit_code,
                timed_out=tests.timed_out,
            )
            if not tests.passed:
                await self._tests_failed(plan, worktree, tests, values)
                return
        elif result.tests is not None and result.tests.passed is False:
            await self._finish(
                job_id,
                JobStatus.NEEDS_HUMAN,
                needs_human_reason="l'agente dichiara test rossi (nessun test_command configurato)",
                **values,
            )
            return

        await self._decide(plan, result, values)

    async def _retry_ci(self, plan: JobPlan) -> RetryReport:
        """`retry_ci`: a transient failure outside the code, the agent's CI jobs run again."""
        async with self.sessionmaker() as db:
            repo = await db.get(Repo, plan.repo_id)
            autonomy = (repo.autonomy_level if repo else None) or self.settings.default_autonomy
            event_ids = await job_ci_event_ids(db, plan.job_id)
        if autonomy == AutonomyLevel.OBSERVE:
            return RetryReport(errors=["autonomia observe"])
        report = await retry_event_failures(
            self.sessionmaker,
            self.gitlab,
            event_ids,
            requested_by=RetryRequester.AGENT,
            decisions=(CiJobDecision.AGENT,),
        )
        await self._note(plan.job_id, f"retry_ci: {report.text}")
        return report

    @staticmethod
    async def can_retry_ci(db: AsyncSession, job: Job) -> bool:
        """`Rilancia job CI` is offered: a stopped job with failed CI jobs not yet retried."""
        if job.status not in RETRY_CI_JOB_STATUSES:
            return False
        return bool(await retryable_failures(db, await job_ci_event_ids(db, job.id)))

    async def retry_ci(self, job_id: int) -> Job:
        """`Rilancia job CI` from the dashboard: the human's call, whatever the autonomy.

        The CI events become obsolete; a job left without drafts to handle is done.
        """
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status not in RETRY_CI_JOB_STATUSES:
                raise ValidationError("Solo un job needs_human o failed può rilanciare la CI")
            event_ids = await job_ci_event_ids(db, job_id)
        report = await retry_event_failures(
            self.sessionmaker, self.gitlab, event_ids, requested_by=RetryRequester.MANUAL
        )
        if not report.retried:
            raise ValidationError(f"Nessun job CI rilanciato: {report.text}")
        await self._note(job_id, f"rilancio manuale della CI: {report.text}")
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            if job.status == JobStatus.NEEDS_HUMAN and not await has_draft_replies(db, job_id):
                job.status = JobStatus.DONE
                job.needs_human_reason = None
            if report.errors:
                job.error = f"rilancio manuale della CI: {report.text}"
            await db.commit()
            await db.refresh(job)
            return job

    async def resolve(self, job_id: int) -> Job:
        """`Segna risolta`: the human solved it outside MaRa (rebase, retry on GitLab...).

        Its events stay merged into it: the same failure does not start another job,
        a new one (new pipeline, new threads) does.
        """
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status != JobStatus.NEEDS_HUMAN:
                raise ValidationError("Solo un job needs_human può essere segnato come risolto")
            if await has_draft_replies(db, job_id):
                raise ValidationError(
                    "Il job ha risposte ai thread in bozza: pubblicale o scartale prima"
                )
            close_stopped_job(db, job, "segnato come risolto dalla dashboard")
            await db.commit()
            await db.refresh(job)
            return job

    async def _tests_failed(
        self,
        plan: JobPlan,
        worktree: Path,
        tests: TestRun,
        values: dict[str, Any],
    ) -> None:
        """Red tests: one retry resuming the same session, then needs_human."""
        job_id = plan.job_id
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            resume = job.agent_session_id if job is not None else None
        red = f"`{tests.command}` (exit {tests.exit_code})"
        if plan.resumed or not resume:
            reason = "test rossi anche dopo il retry" if plan.resumed else "test rossi"
            await self._finish(
                job_id, JobStatus.NEEDS_HUMAN, needs_human_reason=f"{reason}: {red}", **values
            )
            return
        # Pi resumes from its session file: gone (manual cleanup...) -> no retry, no crash.
        session_file = Path(resume)
        if session_file.is_absolute() and not await asyncio.to_thread(session_file.is_file):
            await self._finish(
                job_id,
                JobStatus.NEEDS_HUMAN,
                needs_human_reason=(
                    f"test rossi: {red}; retry impossibile, la sessione dell'agente "
                    f"non esiste più ({resume})"
                ),
                **values,
            )
            return
        plan.resumed = True
        await self._update(job_id, attempt=Job.attempt + 1, **values)
        prompt = build_tests_failed_prompt(
            tests.command,
            tests.output,
            plan.base,
            trailer=self._driver_for(plan).co_author_trailer(),
        )
        retry = await self._agent_session(plan, worktree, prompt, resume=resume)
        if retry is not None:
            await self._conclude(plan, worktree, retry)

    async def _decide(self, plan: JobPlan, result: SessionResult, values: dict[str, Any]) -> None:
        """F7.5: what the repo's autonomy allows once the work is verified."""
        job_id = plan.job_id
        async with self.sessionmaker() as db:
            repo = await db.get(Repo, plan.repo_id)
            autonomy = (repo.autonomy_level if repo else None) or self.settings.default_autonomy
        if autonomy not in (AutonomyLevel.PUSH, AutonomyLevel.FULL):
            await self._finish(job_id, JobStatus.WAITING_APPROVAL, **values)
            return
        if plan.review is None and result.outcome == Outcome.PARTIALLY_FIXED:
            # A partial CI fix would start a pipeline that fails again: a human decides.
            await self._finish(job_id, JobStatus.WAITING_APPROVAL, **values)
            return
        await self._update(job_id, **values)
        await self._publish(job_id)

    # --- publish (F7.6) ----------------------------------------------------

    async def approve(self, job_id: int) -> Job:
        """`Approve & Push` from the dashboard: push a job waiting for approval."""
        async with self.sessionmaker() as db:
            claimed = await db.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == JobStatus.WAITING_APPROVAL)
                .values(status=JobStatus.VERIFYING, error=None)
            )
            await db.commit()
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            raise ValidationError("Il job non è in attesa di approvazione")
        await self._note(job_id, "approvato dalla dashboard")
        await self._publish(job_id)
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            assert job is not None
            return job

    @staticmethod
    def can_allow_approval(job: Job) -> bool:
        """A job held only by the diff guard, with its commits still in the working copy."""
        return (
            job.status == JobStatus.NEEDS_HUMAN
            and (job.needs_human_reason or "").startswith(DIFF_GUARD_REASON)
            and bool(job.result_sha)
            and bool(job.worktree_path)
            and Path(job.worktree_path or "").is_dir()
        )

    async def allow_approval(self, job_id: int) -> Job:
        """`Consenti approvazione`: the human accepts a diff over MAX_DIFF_LINES / MAX_FILES.

        The job waits for Approve & Push, which still rechecks every push precondition.
        Any other needs_human reason (forbidden files, red tests...) stays blocking.
        """
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or not await asyncio.to_thread(self.can_allow_approval, job):
                raise ValidationError(
                    "Solo un job fermato dal limite sul diff, con i commit ancora nel worktree, "
                    "può essere portato in approvazione"
                )
            reason = job.needs_human_reason
            job.status = JobStatus.WAITING_APPROVAL
            job.ended_at = None
            job.needs_human_reason = None
            job.error = f"{reason}: approvazione manuale consentita dalla dashboard"
            await db.commit()
            await db.refresh(job)
        await self._note(job_id, "limite sul diff superato: approvazione manuale consentita")
        return job

    async def discard(self, job_id: int) -> Job:
        """Drop the proposed commits of a job waiting for approval."""
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if job is None or job.status != JobStatus.WAITING_APPROVAL:
                raise ValidationError("Il job non è in attesa di approvazione")
            repo = await db.get(Repo, job.repo_id)
            job.status = JobStatus.CANCELLED
            job.ended_at = utcnow()
            job.error = "proposta scartata dalla dashboard"
            await db.commit()
            await db.refresh(job)
        await self._remove_worktree(repo, job)
        return job

    async def _remove_worktree(self, repo: Repo | None, job: Job) -> None:
        if repo is None or not repo.local_path or not job.worktree_path:
            return
        try:
            await remove_worktree(Path(repo.local_path), Path(job.worktree_path))
        except AppError as exc:
            logger.bind(job_id=job.id).warning("Worktree not removed: {m}", m=exc.message)

    async def _remove_worktree_of(self, job_id: int) -> None:
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            repo = await db.get(Repo, job.repo_id) if job else None
        if job is not None:
            await self._remove_worktree(repo, job)

    async def _release_review_events(self, job_id: int) -> None:
        """The threads were not answered: their event goes back to the planner.

        Their fingerprint does not change when the branch moves, so without this
        they would never be worked on again.
        """
        async with self.sessionmaker() as db:
            await db.execute(
                update(Event)
                .where(Event.job_id == job_id, Event.kind == EventKind.REVIEW_THREADS)
                .values(status=EventStatus.NEW, job_id=None)
            )
            await db.commit()

    async def _publish(self, job_id: int) -> None:
        """F7.6-7: push the commits (if any), then the replies decision 2 allows."""
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            repo = await db.get(Repo, job.repo_id) if job else None
            if job is None or repo is None:
                return
            mr = await db.get(MergeRequest, job.mr_id) if job.mr_id else None
            todo_ids = [
                t
                for t in (
                    await db.scalars(select(Event.todo_id).where(Event.job_id == job_id))
                ).all()
                if t is not None
            ]
            has_threads = (
                await db.scalar(select(JobThread.id).where(JobThread.job_id == job_id).limit(1))
                is not None
            )
        pushed = False
        if job.result_sha:
            if (
                not repo.local_path
                or not job.worktree_path
                or not job.base_sha
                or not job.ref
                or repo.gitlab_project_id is None
            ):
                await self._finish(
                    job_id, JobStatus.FAILED, error="job incompleto: niente da pubblicare"
                )
                return
            worktree = Path(job.worktree_path)
            commits = await list_commits(worktree, job.base_sha)
            push = await push_commits(
                self.gitlab,
                self.settings,
                PushRequest(
                    repo_path=Path(repo.local_path),
                    worktree=worktree,
                    project_id=repo.gitlab_project_id,
                    branch=job.ref,
                    base_sha=job.base_sha,
                    head_sha=job.result_sha,
                    mr_iid=mr.iid if mr else None,
                ),
            )
            await self._note(job_id, push.message, push=push.outcome)
            if push.outcome == PushOutcome.SUPERSEDED:
                await self._finish(job_id, JobStatus.SUPERSEDED, error=push.message)
                await self._release_review_events(job_id)
                await self._remove_worktree(repo, job)
                return
            if push.outcome == PushOutcome.REFUSED:
                await self._finish(job_id, JobStatus.NEEDS_HUMAN, needs_human_reason=push.message)
                return
            if push.outcome == PushOutcome.ERROR:
                # Nothing changed on GitLab: the commits wait for a new Approve & Push.
                await self._finish(job_id, JobStatus.WAITING_APPROVAL, error=push.message)
                return
            pushed = True
            await self._update(
                job_id,
                pushed_at=utcnow(),
                pushed_commits_json=json.dumps([c.sha for c in commits]),
            )
        elif not has_threads:
            await self._finish(
                job_id, JobStatus.FAILED, error="job incompleto: niente da pubblicare"
            )
            return

        left: list[str] = []
        if has_threads and mr is not None and repo.gitlab_project_id is not None:
            left = await publish_automatic(
                self.sessionmaker,
                self.gitlab,
                self.settings,
                job_id,
                ReplyTarget(repo.gitlab_project_id, mr.iid),
                pushed=pushed,
            )
        reasons = [r for r in (job.needs_human_reason,) if r]
        if left:
            reasons.append(f"{THREADS_REASON} {', '.join(left)}")
        if reasons:
            await self._finish(job_id, JobStatus.NEEDS_HUMAN, needs_human_reason="; ".join(reasons))
        else:
            await self._finish(job_id, JobStatus.PUSHED if pushed else JobStatus.DONE)
            await self._mark_todos(job_id, repo, todo_ids)
            await self._remove_worktree(repo, job)
        if pushed and mr is not None:
            await self._rerequest_reviews(job_id, repo, mr)
        if pushed:
            target = f"!{mr.iid}" if mr else job.ref
            await notify(
                self.settings,
                "MaRa: push effettuato",
                f"{repo.path_with_namespace} {target}: {job.summary or ''}",
            )

    async def _rerequest_reviews(self, job_id: int, repo: Repo, mr: MergeRequest) -> None:
        """New commits on the MR: the reviewers who already reviewed are asked again."""
        if not self.settings.rerequest_review or repo.gitlab_project_id is None:
            return
        try:
            me = await self._me()
            reviewers = await self.gitlab.list_reviewers(repo.gitlab_project_id, mr.iid)
        except AppError as exc:
            await self._note(job_id, f"reviewer non letti: {exc.message}")
            return
        for reviewer in reviewers:
            if reviewer.user.id == me.id or reviewer.state not in REREVIEW_STATES:
                continue
            try:
                await self.gitlab.rerequest_review(
                    repo.path_with_namespace, mr.iid, reviewer.user.id
                )
            except AppError as exc:
                await self._note(
                    job_id, f"review non richiesta a {reviewer.user.username}: {exc.message}"
                )
            else:
                await self._note(job_id, f"review richiesta di nuovo a {reviewer.user.username}")

    # --- replies from the dashboard (F9) -------------------------------------

    async def _thread_row(
        self, db: AsyncSession, job_id: int, thread_id: int
    ) -> tuple[Job, JobThread]:
        job = await db.get(Job, job_id)
        row = await db.get(JobThread, thread_id)
        if job is None or row is None or row.job_id != job_id:
            raise NotFoundError(f"Thread {thread_id} del job {job_id} non trovato")
        if row.status != ThreadReplyStatus.DRAFT:
            raise ValidationError(f"La risposta è già {row.status}")
        return job, row

    async def edit_reply(self, job_id: int, thread_id: int, reply: str) -> JobThread:
        async with self.sessionmaker() as db:
            _, row = await self._thread_row(db, job_id, thread_id)
            row.reply_markdown = reply
            row.error = None
            await db.commit()
            return row

    async def publish_reply(self, job_id: int, thread_id: int) -> JobThread:
        """Publish one draft by hand (also `disagree` / `needs_human`, after review)."""
        async with self.sessionmaker() as db:
            job, row = await self._thread_row(db, job_id, thread_id)
            if row.thread_class == ThreadClass.CODE_CHANGE and job.pushed_at is None:
                raise ValidationError("La modifica non è ancora stata pushata: usa Approva e push")
            repo = await db.get(Repo, job.repo_id)
            mr = await db.get(MergeRequest, job.mr_id) if job.mr_id else None
            if repo is None or mr is None or repo.gitlab_project_id is None:
                raise ValidationError("Job senza merge request")
            target = ReplyTarget(repo.gitlab_project_id, mr.iid)
            if not await publish_row(db, self.gitlab, self.settings, target, row):
                raise ValidationError(row.error or "pubblicazione non riuscita")
        await self._settle(job_id)
        async with self.sessionmaker() as db:
            published = await db.get(JobThread, thread_id)
            assert published is not None
            return published

    async def discard_reply(self, job_id: int, thread_id: int) -> JobThread:
        async with self.sessionmaker() as db:
            _, row = await self._thread_row(db, job_id, thread_id)
            row.status = ThreadReplyStatus.DISCARDED
            await db.commit()
        await self._settle(job_id)
        async with self.sessionmaker() as db:
            discarded = await db.get(JobThread, thread_id)
            assert discarded is not None
            return discarded

    async def _settle(self, job_id: int) -> None:
        """A needs_human job whose drafts were all handled by hand is done."""
        async with self.sessionmaker() as db:
            job = await db.get(Job, job_id)
            if (
                job is None
                or job.status != JobStatus.NEEDS_HUMAN
                or await has_draft_replies(db, job_id)
            ):
                return
            # Only when the drafts were the reason (not an unsolved CI or red tests).
            if not (job.needs_human_reason or "").startswith(THREADS_REASON):
                return
            job.status = JobStatus.PUSHED if job.pushed_at else JobStatus.DONE
            job.needs_human_reason = None
            await db.commit()

    async def _mark_todos(self, job_id: int, repo: Repo, todo_ids: list[int]) -> None:
        autonomy = repo.autonomy_level or self.settings.default_autonomy
        if not todo_ids or not (autonomy == AutonomyLevel.FULL or self.settings.mark_todos_done):
            return
        for todo_id in todo_ids:
            try:
                await self.gitlab.mark_todo_done(todo_id)
            except AppError as exc:
                await self._note(job_id, f"todo {todo_id} non marcato come fatto: {exc.message}")
            else:
                await self._note(job_id, f"todo {todo_id} marcato come fatto")
