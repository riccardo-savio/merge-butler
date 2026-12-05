"""Endpoints called by the per-job hook scripts (F6).

Only from 127.0.0.1 (middleware) and only with the job's `X-Hook-Token`.
`/hooks/pre-tool-use` answers in Claude Code's hook output format, so the
script relays the body unchanged. A block never stops the session: the agent
reads the reason and adapts, or ends with `needs_human`.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.base import utcnow
from app.db.models import EventKind, HookDecisionRecord, HookToken, Job, JobEvent, JobStatus, Repo
from app.db.session import get_db_session
from app.errors import AppError
from app.hooks.installer import hash_token
from app.hooks.policy import BLOCK, HEALTHCHECK_TOOL, Decision, PolicyContext, decide_call
from app.hooks.signals import stop_signals
from app.hooks.tools import normalize
from app.repos.service import denied_paths

router = APIRouter(prefix="/hooks", tags=["hooks"])

LOCAL_HOSTS = frozenset({"127.0.0.1", "::1"})
MAX_AUDIT_CHARS = 4000
# Tool calls are only allowed while the session runs; the health check runs before.
_SESSION_STATUSES = frozenset({JobStatus.RUNNING})


class HookForbiddenError(AppError):
    status_code = 403
    code = "hook_forbidden"


class HookTokenInvalidError(AppError):
    status_code = 401
    code = "hook_token_invalid"


async def hooks_localhost_only(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Defense in depth on top of the 127.0.0.1 bind."""
    if request.url.path.startswith("/hooks/"):
        host = request.client.host if request.client else "?"
        if host not in LOCAL_HOSTS:
            logger.warning("Rejected hook call from {host}", host=host)
            return JSONResponse(
                status_code=403,
                content={"error": {"code": "hook_forbidden", "message": "hooks: solo locale"}},
            )
    return await call_next(request)


async def _job_for_token(db: AsyncSession, token: str | None) -> Job:
    if not token:
        raise HookTokenInvalidError("X-Hook-Token mancante")
    row = await db.scalar(select(HookToken).where(HookToken.token_hash == hash_token(token)))
    if row is None:
        raise HookTokenInvalidError("token sconosciuto o revocato")
    expires = (
        row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=utcnow().tzinfo)
    )
    if expires < utcnow():
        raise HookTokenInvalidError("token scaduto")
    job = await db.get(Job, row.job_id)
    if job is None:
        raise HookTokenInvalidError("job inesistente")
    return job


async def _policy_context(
    db: AsyncSession, job: Job, cwd: str | None, settings: Settings
) -> PolicyContext:
    if not job.worktree_path:
        raise HookForbiddenError("job senza worktree")
    repo = await db.get(Repo, job.repo_id)
    kinds = json.loads(job.kinds_json or "[]")
    worktree = await asyncio.to_thread(os.path.realpath, job.worktree_path)
    return PolicyContext(
        worktree=worktree,
        home=str(Path.home()),
        registry_hosts=settings.package_registry_hosts_set,
        private_dirs=(str(settings.run_path),),
        denied_paths=tuple(denied_paths(repo)) if repo else (),
        allow_merge=EventKind.CONFLICT in kinds,
        cwd=cwd if cwd and os.path.isabs(cwd) else None,
    )


def _truncate(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= MAX_AUDIT_CHARS else text[:MAX_AUDIT_CHARS] + "…[troncato]"


def _hook_output(decision: Decision) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if decision.approved else "deny",
            "permissionDecisionReason": decision.reason,
        },
    }


@router.get("/health")
async def hooks_health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/pre-tool-use")
async def pre_tool_use(
    request: Request,
    x_hook_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    payload = await request.json()
    job = await _job_for_token(db, x_hook_token)
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}

    if tool_name == HEALTHCHECK_TOOL:
        return _hook_output(Decision("approve", "healthcheck"))
    if job.status not in _SESSION_STATUSES:
        decision = Decision(BLOCK, f"il job {job.id} non è in esecuzione ({job.status})")
    else:
        ctx = await _policy_context(db, job, payload.get("cwd"), get_settings())
        driver = str(payload.get("driver") or job.driver)
        decision = decide_call(normalize(driver, tool_name, tool_input), ctx)

    db.add(
        HookDecisionRecord(
            job_id=job.id,
            tool_name=tool_name,
            tool_input_json=_truncate(tool_input),
            decision=decision.decision,
            reason=decision.reason,
        )
    )
    await db.commit()
    if not decision.approved:
        logger.bind(job_id=job.id).info(
            "Hook blocked {tool}: {reason}", tool=tool_name, reason=decision.reason
        )
    return _hook_output(decision)


@router.post("/post-tool-use")
async def post_tool_use(
    request: Request,
    x_hook_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Audit log of every executed tool call."""
    payload = await request.json()
    job = await _job_for_token(db, x_hook_token)
    db.add(
        JobEvent(
            job_id=job.id,
            type="post_tool_use",
            payload_json=json.dumps(
                {
                    "tool_name": payload.get("tool_name"),
                    "tool_input": _truncate(payload.get("tool_input")),
                    "tool_response": _truncate(payload.get("tool_response")),
                }
            ),
        )
    )
    await db.commit()
    return {"status": "ok"}


@router.post("/stop")
async def stop(
    request: Request,
    x_hook_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """End of the session, signalled to the orchestrator."""
    payload = await request.json()
    job = await _job_for_token(db, x_hook_token)
    db.add(JobEvent(job_id=job.id, type="hook_stop", payload_json=_truncate(payload)))
    await db.commit()
    stop_signals.setdefault(job.id, asyncio.Event()).set()
    return {"status": "ok"}
