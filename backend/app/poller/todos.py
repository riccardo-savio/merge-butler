"""Todos loop (F2a): a fast trigger. A todo only says "go look at this MR"."""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger

from app.db.models import EventSource
from app.errors import AppError
from app.poller.context import PollerContext
from app.poller.reconcile import reconcile_merge_request

RELEVANT_TODO_ACTIONS = frozenset(
    {"build_failed", "review_submitted", "directly_addressed", "mentioned", "unmergeable"}
)


@dataclass(slots=True)
class TodosSummary:
    pending: int = 0
    relevant: int = 0
    reconciled: int = 0
    new_events: int = 0
    errors: list[str] = field(default_factory=list)


async def process_todos(ctx: PollerContext) -> TodosSummary:
    summary = TodosSummary()
    me = await ctx.current_user()
    todos = await ctx.gitlab.list_pending_merge_request_todos()
    summary.pending = len(todos)
    for todo in todos:
        target = todo.target
        if (
            todo.action_name not in RELEVANT_TODO_ACTIONS
            or target.author is None
            or target.author.id != me.id
            or target.iid is None
            or target.project_id is None
        ):
            continue
        summary.relevant += 1
        if todo.id in ctx.seen_todo_ids:
            continue
        try:
            result = await reconcile_merge_request(
                ctx, target.project_id, target.iid, source=EventSource.TODO, todo_id=todo.id
            )
        except AppError as exc:
            summary.errors.append(f"todo {todo.id}: {exc.message}")
            logger.bind(project=target.project_id, mr=target.iid).warning(
                "Todo {id} reconcile failed: {m}", id=todo.id, m=exc.message
            )
            continue
        ctx.seen_todo_ids.add(todo.id)
        summary.reconciled += 1
        summary.new_events += len(result.new_events)
    return summary
