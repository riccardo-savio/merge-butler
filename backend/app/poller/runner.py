"""Runs the poll loops (F2) and the job planner as asyncio tasks and keeps their status."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.planner import PlanSummary, plan_jobs
from app.ci.triage import triage_pending
from app.config import Settings
from app.db.base import utcnow
from app.errors import AppError
from app.git_ops.cleanup import CleanupSummary, cleanup_worktrees
from app.gitlab import GitLabClient
from app.poller.branch_pipelines import scan_branch_pipelines
from app.poller.context import PollerContext
from app.poller.reconcile import reconcile_all
from app.poller.todos import process_todos


class LoopName(StrEnum):
    TODOS = "todos"
    RECONCILE = "reconcile"
    BRANCH_PIPELINES = "branch_pipelines"
    CI_TRIAGE = "ci_triage"
    WORKTREE_CLEANUP = "worktree_cleanup"
    PLANNER = "planner"


@dataclass
class LoopStatus:
    interval_seconds: int
    runs: int = 0
    running: bool = False
    last_started_at: datetime | None = None
    last_finished_at: datetime | None = None
    last_error: str | None = None
    last_summary: dict[str, Any] | None = None


async def _cleanup_worktrees(ctx: PollerContext) -> CleanupSummary:
    return await cleanup_worktrees(ctx.sessionmaker, ctx.settings)


class Poller:
    def __init__(
        self,
        gitlab: GitLabClient,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        enqueue_job: Callable[[int], None] | None = None,
        agent_unavailable: Callable[[], Awaitable[str | None]] | None = None,
    ) -> None:
        """`enqueue_job`: the orchestrator's queue; without it no job is ever planned.

        `agent_unavailable`: why the agent driver cannot run now (None = it can).
        """
        self.ctx = PollerContext(gitlab=gitlab, settings=settings, sessionmaker=sessionmaker)
        self._jobs: dict[LoopName, Callable[[PollerContext], Awaitable[object]]] = {
            LoopName.TODOS: process_todos,
            LoopName.RECONCILE: reconcile_all,
            LoopName.BRANCH_PIPELINES: scan_branch_pipelines,
            LoopName.CI_TRIAGE: triage_pending,
            LoopName.WORKTREE_CLEANUP: _cleanup_worktrees,
        }
        self.status: dict[LoopName, LoopStatus] = {
            LoopName.TODOS: LoopStatus(settings.todos_poll_seconds),
            LoopName.RECONCILE: LoopStatus(settings.reconcile_poll_seconds),
            LoopName.BRANCH_PIPELINES: LoopStatus(settings.branch_pipelines_poll_seconds),
            LoopName.CI_TRIAGE: LoopStatus(settings.ci_triage_poll_seconds),
            LoopName.WORKTREE_CLEANUP: LoopStatus(settings.worktree_cleanup_poll_seconds),
        }
        if enqueue_job is not None:

            async def _plan(ctx: PollerContext) -> PlanSummary:
                unavailable = await agent_unavailable() if agent_unavailable is not None else None
                return await plan_jobs(
                    ctx.sessionmaker, ctx.settings, enqueue_job, unavailable=unavailable
                )

            self._jobs[LoopName.PLANNER] = _plan
            self.status[LoopName.PLANNER] = LoopStatus(settings.planner_poll_seconds)
        self._locks = {name: asyncio.Lock() for name in LoopName}
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def started(self) -> bool:
        return bool(self._tasks)

    async def run_once(self, name: LoopName) -> LoopStatus:
        """One iteration; concurrent calls for the same loop wait for each other."""
        status = self.status[name]
        async with self._locks[name]:
            status.running = True
            status.last_started_at = utcnow()
            try:
                summary = await self._jobs[name](self.ctx)
            except AppError as exc:
                status.last_error = exc.message
                logger.warning("Poll loop {name} failed: {msg}", name=name, msg=exc.message)
            except Exception as exc:  # noqa: BLE001 - a loop must survive anything
                status.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Poll loop {name} crashed", name=name)
            else:
                status.last_error = None
                status.last_summary = asdict(summary) if is_dataclass(summary) else None
            finally:
                status.runs += 1
                status.running = False
                status.last_finished_at = utcnow()
        return status

    async def run_all_once(self) -> None:
        # Reconcile first: it refreshes the repo mapping the branch loop relies on.
        await self.run_once(LoopName.RECONCILE)
        await self.run_once(LoopName.BRANCH_PIPELINES)
        await self.run_once(LoopName.TODOS)
        # Triages the CI events the other loops just recorded...
        await self.run_once(LoopName.CI_TRIAGE)
        # ...and turns the ready ones into jobs.
        if LoopName.PLANNER in self._jobs:
            await self.run_once(LoopName.PLANNER)

    async def _loop(self, name: LoopName, delay_first: float) -> None:
        await asyncio.sleep(delay_first)
        while True:
            await self.run_once(name)
            await asyncio.sleep(self.status[name].interval_seconds)

    def start(self) -> None:
        if self.started:
            return
        # Stagger the first runs so the reconcile maps repos before the others need them.
        offsets = {
            LoopName.RECONCILE: 0.0,
            LoopName.BRANCH_PIPELINES: 20.0,
            LoopName.TODOS: 30.0,
            LoopName.CI_TRIAGE: 45.0,
            LoopName.WORKTREE_CLEANUP: 60.0,
            LoopName.PLANNER: 50.0,
        }
        self._tasks = [
            asyncio.create_task(self._loop(name, offsets[name]), name=f"poller-{name}")
            for name in self._jobs
        ]
        logger.info("Poller started")

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
