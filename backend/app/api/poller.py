from fastapi import APIRouter, Depends

from app.api.deps import get_poller
from app.api.schemas import LoopStatusOut, PollerStatusOut
from app.config import get_settings
from app.poller.runner import Poller

router = APIRouter(prefix="/api/poller", tags=["poller"])


def _status(poller: Poller) -> PollerStatusOut:
    return PollerStatusOut(
        enabled=get_settings().poller_enabled,
        started=poller.started,
        loops=[
            LoopStatusOut(
                name=name,
                interval_seconds=s.interval_seconds,
                runs=s.runs,
                running=s.running,
                last_started_at=s.last_started_at,
                last_finished_at=s.last_finished_at,
                last_error=s.last_error,
                last_summary=s.last_summary,
            )
            for name, s in poller.status.items()
        ],
    )


@router.get("/status", response_model=PollerStatusOut)
async def poller_status(poller: Poller = Depends(get_poller)) -> PollerStatusOut:
    return _status(poller)


@router.post("/run", response_model=PollerStatusOut)
async def run_poller_now(poller: Poller = Depends(get_poller)) -> PollerStatusOut:
    """Run reconcile, branch pipelines and todos once, right now (dashboard refresh)."""
    await poller.run_all_once()
    return _status(poller)
