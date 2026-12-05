from __future__ import annotations

from pathlib import Path

import pytest
import respx
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Repo
from app.poller.runner import LoopName, Poller
from tests.factories import ME, PROJECT_ID, PROJECT_PATH, merge_request, pipeline

SHA = "a" * 40


@pytest.fixture
async def mapped_repo(sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path) -> None:
    async with sessionmaker() as db:
        db.add(
            Repo(
                gitlab_project_id=PROJECT_ID,
                path_with_namespace=PROJECT_PATH,
                local_path=str(tmp_path),
                # Not a clone under REPO_ROOTS: only a manual mapping survives the rescan.
                local_path_manual=True,
            )
        )
        await db.commit()


def mock_gitlab(api: respx.MockRouter) -> None:
    api.get("/user").respond(json=ME)
    api.get("/merge_requests").respond(
        json=[merge_request(42), merge_request(43, labels=["no-autofix"])]
    )
    api.get(f"/projects/{PROJECT_ID}/merge_requests/42").respond(
        json=merge_request(42, head_pipeline=pipeline(900, sha=SHA))
    )
    api.get(f"/projects/{PROJECT_ID}/merge_requests/43").respond(
        json=merge_request(43, labels=["no-autofix"])
    )
    api.get(f"/projects/{PROJECT_ID}/merge_requests/42/discussions").respond(json=[])
    api.get(f"/projects/{PROJECT_ID}/pipelines").respond(json=[])
    api.get("/todos").respond(json=[])
    api.get(f"/projects/{PROJECT_ID}/pipelines/900/jobs").respond(json=[])
    api.get(f"/projects/{PROJECT_ID}/pipelines/900/bridges").respond(json=[])


@pytest.mark.usefixtures("mapped_repo")
async def test_run_now_then_dashboard_reads_from_db(
    client: AsyncClient, gitlab_mock: respx.MockRouter
) -> None:
    mock_gitlab(gitlab_mock)

    run = await client.post("/api/poller/run")
    assert run.status_code == 200
    loops = {loop["name"]: loop for loop in run.json()["loops"]}
    # "Run now" refreshes GitLab state; worktree cleanup keeps its hourly schedule.
    assert loops.pop("worktree_cleanup")["runs"] == 0
    assert all(loop["runs"] == 1 and loop["last_error"] is None for loop in loops.values())
    assert loops["reconcile"]["last_summary"]["new_events"] == 1

    calls_before = len(gitlab_mock.calls)
    mrs = {mr["iid"]: mr for mr in (await client.get("/api/merge-requests")).json()}
    assert len(gitlab_mock.calls) == calls_before  # served from the DB

    assert mrs[42]["head_pipeline_status"] == "failed"
    assert mrs[42]["open_event_kinds"] == ["ci_failed"]
    assert mrs[42]["repo_status"] == "ok"
    assert mrs[43]["paused_reason"] == "label no-autofix"
    assert mrs[43]["no_autofix"] is True

    events = (await client.get("/api/events", params={"open": "true"})).json()
    assert [(e["kind"], e["mr_iid"], e["payload"]["pipeline_id"]) for e in events] == [
        ("ci_failed", 42, 900)
    ]
    branch_events = (await client.get("/api/events", params={"kind": "branch_ci_failed"})).json()
    assert branch_events == []


async def test_status_before_any_run(client: AsyncClient) -> None:
    body = (await client.get("/api/poller/status")).json()

    assert body["started"] is False
    assert {loop["name"] for loop in body["loops"]} == {
        "todos",
        "reconcile",
        "branch_pipelines",
        "ci_triage",
        "worktree_cleanup",
    }
    assert all(loop["runs"] == 0 for loop in body["loops"])


async def test_loop_errors_are_reported_not_raised(
    poller: Poller, gitlab_mock: respx.MockRouter
) -> None:
    gitlab_mock.get("/merge_requests").respond(
        403, json={"error_description": "[Merge Request: Read]"}
    )

    status = await poller.run_once(LoopName.RECONCILE)

    assert status.runs == 1
    assert status.last_error is not None
    assert "[Merge Request: Read]" in status.last_error


async def test_start_and_stop(poller: Poller) -> None:
    poller.start()
    assert poller.started
    await poller.stop()
    assert not poller.started
