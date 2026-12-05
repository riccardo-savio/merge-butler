from __future__ import annotations

from pathlib import Path

import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Event, EventSource, Repo
from app.poller.context import PollerContext
from app.poller.todos import process_todos
from tests.factories import (
    ME,
    PROJECT_ID,
    PROJECT_PATH,
    REVIEWER,
    merge_request,
    pipeline,
    todo,
)

SHA = "a" * 40


async def test_relevant_todo_triggers_reconcile_once(
    ctx: PollerContext,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    async with sessionmaker() as db:
        db.add(
            Repo(
                gitlab_project_id=PROJECT_ID,
                path_with_namespace=PROJECT_PATH,
                local_path=str(tmp_path),
            )
        )
        await db.commit()
    gitlab_mock.get("/user").respond(json=ME)
    todos_route = gitlab_mock.get("/todos").respond(
        json=[
            todo(1, "build_failed", iid=42),
            todo(2, "review_requested", iid=43),  # not relevant in v1
            todo(3, "mentioned", iid=44, author=REVIEWER),  # someone else's MR
            todo(4, "marked", iid=45),
        ]
    )
    mr_route = gitlab_mock.get(f"/projects/{PROJECT_ID}/merge_requests/42").respond(
        json=merge_request(head_pipeline=pipeline(900, sha=SHA))
    )
    gitlab_mock.get(f"/projects/{PROJECT_ID}/merge_requests/42/discussions").respond(json=[])

    first = await process_todos(ctx)
    second = await process_todos(ctx)

    assert (first.pending, first.relevant, first.reconciled, first.new_events) == (4, 1, 1, 1)
    assert (second.reconciled, second.new_events) == (0, 0)
    assert mr_route.call_count == 1
    params = todos_route.calls.last.request.url.params
    assert (params["state"], params["type"]) == ("pending", "MergeRequest")
    async with sessionmaker() as db:
        event = await db.scalar(select(Event))
    assert event is not None
    assert (event.source, event.todo_id) == (EventSource.TODO, 1)


async def test_failed_reconcile_is_retried_on_next_run(
    ctx: PollerContext, gitlab_mock: respx.MockRouter
) -> None:
    gitlab_mock.get("/user").respond(json=ME)
    gitlab_mock.get("/todos").respond(json=[todo(1, "review_submitted", iid=42)])
    mr_route = gitlab_mock.get(f"/projects/{PROJECT_ID}/merge_requests/42")
    mr_route.respond(500)

    first = await process_todos(ctx)

    assert first.reconciled == 0
    assert len(first.errors) == 1
    assert 1 not in ctx.seen_todo_ids
