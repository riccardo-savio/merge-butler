"""Replies to review threads (F4, F7.7): stored as drafts, posted by the orchestrator.

- `code_change` and `answer_only` are published automatically in `push`/`full`
  (decision 2), a `code_change` only once its commits are pushed;
- `disagree` and `needs_human` are never published automatically: they stay
  drafts and the job needs a human;
- the orchestrator never resolves a thread.

Every reply carries the invisible `<!-- mr-autofix -->` marker (the thread is
then no longer active, F4) and a per-reply tag: a retry after a crash finds the
note already posted instead of posting it twice.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.result import SessionResult
from app.agent.threads import find_reply, reply_body
from app.config import Settings
from app.db.base import utcnow
from app.db.models import JobThread, ThreadClass, ThreadReplyStatus
from app.errors import AppError, ValidationError
from app.gitlab import GitLabClient

AUTO_CLASSES = frozenset({ThreadClass.CODE_CHANGE, ThreadClass.ANSWER_ONLY})
HUMAN_CLASSES = frozenset({ThreadClass.DISAGREE, ThreadClass.NEEDS_HUMAN})


@dataclass(frozen=True, slots=True)
class ReplyTarget:
    project_id: int
    mr_iid: int


async def store_threads(
    db: AsyncSession,
    job_id: int,
    result: SessionResult,
    expected: dict[str, str],
) -> list[str]:
    """One draft per thread of the job (`expected`: discussion_id -> author).

    Threads the agent skipped become `needs_human`; unknown ids are ignored.
    A resumed session rewrites result.json: its drafts replace the previous ones
    (nothing is published before the job is verified). Returns warnings.
    """
    await db.execute(delete(JobThread).where(JobThread.job_id == job_id))
    warnings: list[str] = []
    seen: set[str] = set()
    for reply in result.threads:
        if reply.discussion_id not in expected or reply.discussion_id in seen:
            warnings.append(f"result.json: thread {reply.discussion_id} ignorato")
            continue
        seen.add(reply.discussion_id)
        try:
            thread_class = ThreadClass(reply.thread_class)
        except ValueError:
            thread_class = ThreadClass.NEEDS_HUMAN
            warnings.append(f"classe {reply.thread_class!r} non valida: needs_human")
        db.add(
            JobThread(
                job_id=job_id,
                discussion_id=reply.discussion_id,
                thread_class=thread_class,
                reply_markdown=reply.reply_markdown,
                author=expected[reply.discussion_id],
                commits_json=json.dumps(reply.commits),
            )
        )
    for discussion_id, author in expected.items():
        if discussion_id not in seen:
            db.add(
                JobThread(
                    job_id=job_id,
                    discussion_id=discussion_id,
                    thread_class=ThreadClass.NEEDS_HUMAN,
                    author=author,
                    error="l'agente non ha gestito il thread",
                )
            )
    await db.commit()
    return warnings


async def post_reply(
    gitlab: GitLabClient, settings: Settings, target: ReplyTarget, row: JobThread, body: str
) -> int:
    """Post one reply (or find it, if a previous attempt already did); returns the note id."""
    discussion = await gitlab.get_discussion(target.project_id, target.mr_iid, row.discussion_id)
    if discussion is None:
        raise ValidationError(f"thread {row.discussion_id} non trovato su GitLab")
    if (existing := find_reply(discussion, row.id)) is not None:
        return existing
    note = await gitlab.create_discussion_note(
        target.project_id,
        target.mr_iid,
        row.discussion_id,
        reply_body(
            body,
            prefix=settings.bot_reply_prefix,
            reply_id=row.id,
            commits=json.loads(row.commits_json or "[]"),
        ),
    )
    return note.id


async def publish_row(
    db: AsyncSession,
    gitlab: GitLabClient,
    settings: Settings,
    target: ReplyTarget,
    row: JobThread,
) -> bool:
    """Publish a draft; on failure the error stays on the row and it remains a draft."""
    if not (row.reply_markdown or "").strip():
        row.error = "risposta vuota"
        await db.commit()
        return False
    try:
        note_id = await post_reply(gitlab, settings, target, row, row.reply_markdown or "")
    except AppError as exc:
        row.error = f"pubblicazione non riuscita: {exc.message}"
        await db.commit()
        return False
    row.published_note_id = note_id
    row.status = ThreadReplyStatus.PUBLISHED
    row.published_at = utcnow()
    row.error = None
    await db.commit()
    logger.bind(job_id=row.job_id).info(
        "Published reply in thread {d} (note {n})", d=row.discussion_id, n=note_id
    )
    return True


async def publish_automatic(
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab: GitLabClient,
    settings: Settings,
    job_id: int,
    target: ReplyTarget,
    *,
    pushed: bool,
) -> list[str]:
    """Publish what decision 2 allows; returns the threads left to a human."""
    left: list[str] = []
    async with sessionmaker() as db:
        rows = (
            await db.scalars(
                select(JobThread).where(
                    JobThread.job_id == job_id, JobThread.status == ThreadReplyStatus.DRAFT
                )
            )
        ).all()
        for row in rows:
            label = f"{row.discussion_id[:8]} ({row.thread_class})"
            if row.thread_class in HUMAN_CLASSES:
                left.append(label)
                continue
            if row.thread_class == ThreadClass.CODE_CHANGE and not pushed:
                row.error = row.error or "nessun commit pubblicato per questa modifica"
                await db.commit()
                left.append(label)
                continue
            if not await publish_row(db, gitlab, settings, target, row):
                left.append(label)
    return left
