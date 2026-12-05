"""Agent sessions: status and global kill switch (F8 `PAUSED`)."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import in_quiet_hours
from app.agent.orchestrator import DRIVER_CHECK_MAX_AGE_SEC, Orchestrator
from app.agent.planner import is_paused, set_paused
from app.agent.recovery import as_dict
from app.api.deps import get_orchestrator
from app.api.schemas import AgentPausedUpdate, AgentStatusOut
from app.config import get_settings
from app.db.session import get_db_session

router = APIRouter(prefix="/api/agent", tags=["agent"])


async def _status(db: AsyncSession, orchestrator: Orchestrator) -> AgentStatusOut:
    settings = get_settings()
    return AgentStatusOut(
        paused=await is_paused(db),
        max_parallel_sessions=settings.max_parallel_sessions,
        active_job_ids=orchestrator.active_job_ids,
        running_job_ids=orchestrator.running_job_ids,
        driver=settings.agent_driver,
        model=(settings.pi_model if settings.agent_driver == "pi" else settings.claude_model)
        or None,
        unavailable_reason=await orchestrator.check_driver(max_age_sec=DRIVER_CHECK_MAX_AGE_SEC),
        quiet_hours=settings.quiet_hours or None,
        quiet_now=in_quiet_hours(settings.quiet_hours),
        max_jobs_per_mr_per_day=settings.max_jobs_per_mr_per_day,
        last_recovery=as_dict(orchestrator.last_recovery) if orchestrator.last_recovery else None,
    )


@router.get("/status", response_model=AgentStatusOut)
async def agent_status(
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> AgentStatusOut:
    return await _status(db, orchestrator)


@router.put("/paused", response_model=AgentStatusOut)
async def update_paused(
    body: AgentPausedUpdate,
    db: AsyncSession = Depends(get_db_session),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> AgentStatusOut:
    """Kill switch: events keep being recorded, no new session starts.

    Sessions already running are not stopped (cancel them one by one).
    """
    await set_paused(db, body.paused)
    return await _status(db, orchestrator)
