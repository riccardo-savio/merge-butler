"""Anti-loop guardrails (F8), applied by the planner per MR (per branch without MR).

- Consecutive CI fixes: a pipeline that fails on a head pushed by MaRa
  for a CI fix is a link in a chain. The chain is followed back through the
  jobs that pushed each head; it stops at a head nobody of ours pushed (a
  human commit) or at a review job. At MAX_CONSECUTIVE_CI_JOBS links the
  event needs a human; a manual start from the dashboard is the reset.
- MAX_JOBS_PER_MR_PER_DAY: jobs created in the last 24 hours.
- QUIET_HOURS (e.g. `22-07`, local time): events are recorded, jobs wait.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ci.triage import CI_EVENT_KINDS
from app.db.base import utcnow
from app.db.models import Event, Job, JobStatus
from app.events.store import event_payload

MAX_CONSECUTIVE_CI_JOBS = 2
_QUIET_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*$")


def _scope(query, event: Event):  # type: ignore[no-untyped-def]
    if event.mr_id is not None:
        return query.where(Job.mr_id == event.mr_id)
    return query.where(Job.mr_id.is_(None), Job.repo_id == event.repo_id, Job.ref == event.ref)


async def ci_chain_length(db: AsyncSession, event: Event) -> int:
    """How many CI fixes of ours in a row led to the head this pipeline failed on."""
    sha = event_payload(event).get("sha")
    seen: set[str] = set()
    length = 0
    while isinstance(sha, str) and sha and sha not in seen:
        seen.add(sha)
        producer = await db.scalar(
            _scope(select(Job), event)
            .where(Job.result_sha == sha, Job.pushed_at.is_not(None))
            .order_by(Job.id.desc())
            .limit(1)
        )
        if producer is None:
            break  # a human commit (or not ours): the chain starts here
        kinds = json.loads(producer.kinds_json or "[]")
        if not any(kind in CI_EVENT_KINDS for kind in kinds):
            break  # a review fix that broke the CI: a fresh start
        length += 1
        sha = producer.base_sha
    return length


async def consecutive_ci_reason(db: AsyncSession, event: Event) -> str | None:
    if event.kind not in CI_EVENT_KINDS:
        return None
    length = await ci_chain_length(db, event)
    if length < MAX_CONSECUTIVE_CI_JOBS:
        return None
    return (
        f"{length} correzioni CI consecutive di MaRa non sono bastate: serve un commit "
        "umano o un avvio manuale dalla dashboard"
    )


async def jobs_last_day(db: AsyncSession, event: Event) -> int:
    since = utcnow() - timedelta(hours=24)
    count = await db.scalar(
        _scope(select(func.count(Job.id)), event).where(
            Job.created_at >= since, Job.status != JobStatus.CANCELLED
        )
    )
    return count or 0


def parse_quiet_hours(spec: str) -> tuple[time, time] | None:
    """`22-07` or `22:30-07:15`; None when empty or invalid (disabled)."""
    match = _QUIET_RE.match(spec or "")
    if not match:
        return None
    h1, m1, h2, m2 = match.groups()
    try:
        # 24 means midnight; anything above is a typo, not a wrap-around.
        start = time(0 if int(h1) == 24 else int(h1), int(m1 or 0))
        end = time(0 if int(h2) == 24 else int(h2), int(m2 or 0))
    except ValueError:
        return None
    return (start, end) if start != end else None


def in_quiet_hours(spec: str, now: datetime | None = None) -> bool:
    window = parse_quiet_hours(spec)
    if window is None:
        return False
    current = (now or datetime.now().astimezone()).time()
    start, end = window
    if start < end:
        return start <= current < end
    return current >= start or current < end  # across midnight
