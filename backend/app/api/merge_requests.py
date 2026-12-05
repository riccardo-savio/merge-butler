from collections import defaultdict

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import MergeRequestOut
from app.config import get_settings
from app.db.models import OPEN_EVENT_STATUSES, Event, EventKind, MergeRequest, Repo
from app.db.session import get_db_session
from app.events.store import event_payload

router = APIRouter(prefix="/api/merge-requests", tags=["merge-requests"])


@router.get("", response_model=list[MergeRequestOut])
async def list_open_merge_requests(
    db: AsyncSession = Depends(get_db_session),
) -> list[MergeRequestOut]:
    """My open MRs as last reconciled by the poller (no GitLab call)."""
    rows = (
        await db.execute(
            select(MergeRequest, Repo)
            .join(Repo, MergeRequest.repo_id == Repo.id)
            .where(MergeRequest.is_open.is_(True))
            .order_by(Repo.path_with_namespace, MergeRequest.iid.desc())
        )
    ).all()
    kinds: dict[int, list[str]] = defaultdict(list)
    ci_outcome: dict[int, str] = {}
    open_events = await db.scalars(
        select(Event).where(Event.mr_id.is_not(None), Event.status.in_(OPEN_EVENT_STATUSES))
    )
    for event in open_events:
        assert event.mr_id is not None
        kinds[event.mr_id].append(event.kind)
        triage = event_payload(event).get("triage")
        if event.kind == EventKind.CI_FAILED and isinstance(triage, dict):
            ci_outcome[event.mr_id] = str(triage.get("outcome"))
    settings = get_settings()
    return [
        MergeRequestOut.from_model(mr, repo, kinds[mr.id], settings, ci_outcome.get(mr.id))
        for mr, repo in rows
    ]
