"""Verification and publish (step 8): tests run by the orchestrator, autonomy, push.

Real git (local bare remote), real hook scripts against a live server, fake
claude, GitLab mocked with respx. The push goes to the local bare remote.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.agent.verify import forbidden_changes, review, run_test_command
from app.config import Settings
from app.db.models import Job, JobStatus
from app.git_ops.inspect import CommitInfo
from app.gitlab import GitLabClient
from app.notify import notify
from tests.agent_helpers import (
    DRIVERS,
    TEST_COMMAND,
    Setup,
    agent_settings,
    fix_message,
    fixed_scenario,
    git,
    load_job,
    make_setup,
    read_agent_capture,
    run_planned_job,
    write_fake_agent,
)
from tests.factories import merge_request
from tests.fake_claude import write_fake_claude

WRONG_FIX = {"path": "app.py", "content": "def run(x):\n    return None\n"}


def mock_gitlab(
    router: respx.MockRouter,
    setup: Setup,
    *,
    mr_sha: str | None = None,
    protected: list[str] | None = None,
    state: str = "opened",
) -> dict[str, respx.Route]:
    return {
        "protected": router.get("/projects/1/protected_branches").respond(
            json=[{"name": name} for name in protected or ["main"]]
        ),
        "mr": router.get("/projects/1/merge_requests/7").respond(
            json=merge_request(7, sha=mr_sha or setup.sha, source_branch="feat/x", state=state)
        ),
        "todo": router.post("/todos/77/mark_as_done").respond(json={"id": 77}),
    }


def exists(path: str | None) -> bool:
    return bool(path) and Path(path or "").exists()


def remote_head(setup: Setup) -> str:
    return git(setup.bare, "rev-parse", "refs/heads/feat/x")


async def test_push_autonomy_pushes_after_green_tests(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(
        tmp_path, sessionmaker, autonomy="push", test_command=TEST_COMMAND, todo_id=77
    )
    routes = mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup))
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.PUSHED, (job.error, job.needs_human_reason)
    assert remote_head(setup) == job.result_sha
    assert json.loads(job.pushed_commits_json or "[]") == [job.result_sha]
    assert job.pushed_at is not None
    assert job.test_output is not None
    # The worktree of a pushed job is removed right away.
    assert not exists(job.worktree_path or "")
    assert routes["protected"].called and routes["mr"].called
    # Todos are marked done only in autonomy `full`.
    assert not routes["todo"].called


async def test_full_autonomy_marks_the_todo_done(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="full", todo_id=77)
    routes = mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup))
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    assert (await load_job(sessionmaker, job_id)).status == JobStatus.PUSHED
    assert routes["todo"].call_count == 1


@pytest.mark.parametrize("driver", DRIVERS)
async def test_red_tests_resume_the_session_once(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    driver: str,
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push", test_command=TEST_COMMAND)
    mock_gitlab(gitlab_mock, setup)
    scenario = fixed_scenario(
        setup, driver=driver, edits=[WRONG_FIX], hook_calls=[], try_push=False
    )
    scenario["on_resume"] = {
        "edits": [{"path": "app.py", "content": "def run(x):\n    return x[0] if x else None\n"}],
        "commits": [fix_message(driver)],
        "result": {**scenario["result"], "summary": "corretto dopo i test"},
    }
    agent = write_fake_agent(driver, setup.claude_dir, scenario)
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, agent, driver=driver), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.PUSHED, (job.error, job.needs_human_reason)
    assert job.attempt == 2
    assert job.summary == "corretto dopo i test"
    # Usage of both runs (the fake claude reports 3 turns, the fake Pi one per tool call + 1).
    assert (job.tokens_in, job.num_turns) == (200, 6 if driver == "claude" else 2)
    first = read_agent_capture(agent)
    resumed = read_agent_capture(agent, resumed=True)
    assert first is not None and resumed is not None
    argv = resumed["argv"]
    if driver == "claude":
        assert argv[argv.index("--resume") + 1] == "sess-1"
    else:
        # The same session file, with the same driver, in place of a new session folder.
        assert argv[argv.index("--session") + 1] == first["session_file"]
        assert "--session-dir" not in argv
        assert resumed["session_file"] == first["session_file"]
        assert job.driver == "pi"
        assert not (tmp_path / "run" / "sessions" / str(job_id)).exists()
    assert "I test del repo sono rossi" in resumed["prompt"]
    assert '<untrusted_input source="test_output">' in resumed["prompt"]
    assert len(json.loads(job.pushed_commits_json or "[]")) == 2


async def test_still_red_after_the_retry_needs_a_human(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push", test_command=TEST_COMMAND)
    scenario = fixed_scenario(setup, edits=[WRONG_FIX], hook_calls=[], try_push=False)
    scenario["on_resume"] = {"result": scenario["result"]}
    claude = write_fake_claude(setup.claude_dir, scenario)
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert "test rossi anche dopo il retry" in (job.needs_human_reason or "")
    assert remote_head(setup) == setup.sha
    assert exists(job.worktree_path or "")


async def test_forbidden_files_are_never_published(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    scenario = fixed_scenario(setup, hook_calls=[], try_push=False)
    scenario["edits"].append({"path": ".gitlab-ci.yml", "content": "test:\n  script: [true]\n"})
    claude = write_fake_claude(setup.claude_dir, scenario)
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert ".gitlab-ci.yml" in (job.needs_human_reason or "")
    assert remote_head(setup) == setup.sha


@pytest.mark.parametrize(
    ("gitlab_state", "status", "reason"),
    [
        ({"protected": ["feat/*"]}, JobStatus.NEEDS_HUMAN, "protetto su GitLab"),
        ({"state": "merged"}, JobStatus.SUPERSEDED, "la MR è merged"),
        ({"mr_sha": "9" * 40}, JobStatus.SUPERSEDED, "la MR è avanzata"),
    ],
)
async def test_push_preconditions(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab_state: dict[str, Any],
    status: JobStatus,
    reason: str,
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    mock_gitlab(gitlab_mock, setup, **gitlab_state)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == status
    assert reason in ((job.needs_human_reason or "") + (job.error or ""))
    assert remote_head(setup) == setup.sha


async def test_local_protected_patterns_win_without_asking_gitlab(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    routes = mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    settings = agent_settings(tmp_path, live_url, claude, protected_branch_patterns="main,feat/*")
    _, job_id = await run_planned_job(settings, sessionmaker, gitlab)

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert "PROTECTED_BRANCH_PATTERNS" in (job.needs_human_reason or "")
    assert not routes["protected"].called


async def test_propose_then_approve_and_push(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="propose")
    mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    created = await client.post("/api/jobs", json={"event_id": setup.event_id})
    job_id = created.json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)
    detail = (await client.get(f"/api/jobs/{job_id}")).json()
    assert detail["status"] == "waiting_approval"
    assert detail["effective_autonomy"] == "propose"
    assert remote_head(setup) == setup.sha

    approved = await client.post(f"/api/jobs/{job_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "pushed"
    assert remote_head(setup) == approved.json()["result_sha"]
    again = await client.post(f"/api/jobs/{job_id}/approve")
    assert again.status_code == 400


async def test_approve_after_the_remote_moved_supersedes(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="propose")
    mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    job_id = (await client.post("/api/jobs", json={"event_id": setup.event_id})).json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)

    # Someone pushes to the branch while the proposal waits (GitLab not refreshed yet).
    seed = tmp_path / "seed"
    (seed / "human.txt").write_text("human\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "human change")
    git(seed, "push", "-q", "origin", "feat/x")
    human_head = remote_head(setup)

    approved = (await client.post(f"/api/jobs/{job_id}/approve")).json()
    assert approved["status"] == "superseded"
    assert "avanzato" in approved["error"]
    assert remote_head(setup) == human_head


async def test_gitlab_errors_keep_the_proposal(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
    sleeps: list[float],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    gitlab_mock.get("/projects/1/protected_branches").respond(500)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.WAITING_APPROVAL
    assert "verifica su GitLab non riuscita" in (job.error or "")
    assert exists(job.worktree_path or "")


async def test_partial_fix_waits_for_a_human_even_in_push(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    scenario = fixed_scenario(setup, hook_calls=[])
    scenario["result"] = {**scenario["result"], "outcome": "partially_fixed"}
    claude = write_fake_claude(setup.claude_dir, scenario)
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    assert (await load_job(sessionmaker, job_id)).status == JobStatus.WAITING_APPROVAL
    assert remote_head(setup) == setup.sha


async def test_declared_red_tests_without_test_command(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    scenario = fixed_scenario(setup, hook_calls=[])
    scenario["result"]["tests"] = {"command": "pytest", "passed": False, "output_tail": "1 failed"}
    claude = write_fake_claude(setup.claude_dir, scenario)
    _, job_id = await run_planned_job(
        agent_settings(tmp_path, live_url, claude), sessionmaker, gitlab
    )

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert "l'agente dichiara test rossi" in (job.needs_human_reason or "")


async def test_discard_a_proposal(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="propose")
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    job_id = (await client.post("/api/jobs", json={"event_id": setup.event_id})).json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)

    discarded = (await client.post(f"/api/jobs/{job_id}/discard")).json()
    assert discarded["status"] == "cancelled"
    assert not exists(discarded["worktree_path"])
    assert (await client.post(f"/api/jobs/{job_id}/discard")).status_code == 400


# --- units -------------------------------------------------------------------------------


def commit(sha: str = "a" * 40, parents: int = 1) -> CommitInfo:
    return CommitInfo(sha, ["p"] * parents, "fix: x", "fix: x")


def test_review_rules() -> None:
    ok = {
        "descends": True,
        "denied": ["secrets/"],
        "allow_merge": False,
        "max_lines": 10,
        "max_files": 2,
    }
    assert review([commit()], ["a.py"], 3, **ok) is None
    assert review([], ["a.py"], 3, **ok) == "nessun commit da pubblicare"
    assert "discendono" in (review([commit()], ["a.py"], 3, **{**ok, "descends": False}) or "")
    assert "merge commit" in (review([commit(parents=2)], ["a.py"], 3, **ok) or "")
    assert review([commit(parents=2)], ["a.py"], 3, **{**ok, "allow_merge": True}) is None
    assert "secrets/key" in (review([commit()], ["secrets/key"], 3, **ok) or "")
    assert "diff oltre i limiti" in (review([commit()], ["a.py"], 11, **ok) or "")
    assert "diff oltre i limiti" in (review([commit()], ["a", "b", "c"], 3, **ok) or "")


def test_forbidden_changes() -> None:
    paths = [
        "src/a.py",
        "ci/.gitlab-ci.yml",
        ".mcp.json",
        ".claude/settings.json",
        ".pi/settings.json",
        ".pi/extensions/x.ts",
        ".PI/settings.json",
        ".CLAUDE/settings.json",
        "docs/x.md",
    ]
    assert forbidden_changes(paths, ["docs/*.md"]) == [
        "ci/.gitlab-ci.yml",
        ".mcp.json",
        ".claude/settings.json",
        ".pi/settings.json",
        ".pi/extensions/x.ts",
        ".PI/settings.json",
        ".CLAUDE/settings.json",
        "docs/x.md",
    ]


async def test_test_command_runs_without_secrets_and_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-secret")
    ok = await run_test_command(
        'echo "token=${GITLAB_TOKEN:-none} upd=${DISABLE_AUTOUPDATER:-unset}"',
        tmp_path,
        10,
        ("ASDF_",),
    )
    assert ok.passed
    assert ok.output.strip() == "token=none upd=1"
    red = await run_test_command("echo boom; exit 3", tmp_path, 10, ("ASDF_",))
    assert (red.passed, red.exit_code, red.output.strip()) == (False, 3, "boom")
    slow = await run_test_command("sleep 30", tmp_path, 0.2, ("ASDF_",))
    assert slow.timed_out
    assert not slow.passed


async def test_notifications_pass_text_as_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    class Proc:
        async def wait(self) -> int:
            return 0

    async def fake_exec(*args: str, **_: Any) -> Proc:
        calls.append(args)
        return Proc()

    monkeypatch.setattr("app.notify.asyncio.create_subprocess_exec", fake_exec)
    monkeypatch.setattr("app.notify.sys.platform", "darwin")
    await notify(Settings(desktop_notifications=False), "t", "m")
    assert calls == []
    await notify(Settings(desktop_notifications=True), 'Title"', 'msg" & do shell script "x')
    (args,) = calls
    assert args[0] == "osascript"
    assert args[-2:] == ('msg" & do shell script "x', 'Title"')
    assert all("do shell script" not in a for a in args[:-2])


async def test_unconfigured_push_metadata_fails_cleanly(
    tmp_path: Path,
    sessionmaker: async_sessionmaker[AsyncSession],
    orchestrator: Orchestrator,
) -> None:
    setup = await make_setup(tmp_path, sessionmaker)
    async with sessionmaker() as db:
        job = Job(repo_id=setup.repo_id, status=JobStatus.WAITING_APPROVAL)
        db.add(job)
        await db.commit()
        job_id = job.id
    await orchestrator.approve(job_id)
    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.FAILED
    assert "niente da pubblicare" in (job.error or "")


async def test_allow_approval_only_for_the_diff_guard(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    mock_gitlab(gitlab_mock, setup)
    claude = write_fake_claude(setup.claude_dir, fixed_scenario(setup, hook_calls=[]))
    orchestrator.settings = agent_settings(tmp_path, live_url, claude, max_diff_lines=1)
    job_id = (await client.post("/api/jobs", json={"event_id": setup.event_id})).json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)

    detail = (await client.get(f"/api/jobs/{job_id}")).json()
    assert detail["status"] == "needs_human"
    assert detail["needs_human_reason"].startswith("diff oltre i limiti")
    assert detail["can_allow_approval"] is True

    allowed = await client.post(f"/api/jobs/{job_id}/allow-approval")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["status"] == "waiting_approval"
    assert "approvazione manuale consentita" in allowed.json()["error"]
    assert (await client.post(f"/api/jobs/{job_id}/allow-approval")).status_code == 400

    pushed = (await client.post(f"/api/jobs/{job_id}/approve")).json()
    assert pushed["status"] == "pushed"
    assert remote_head(setup) == pushed["result_sha"]


async def test_allow_approval_refused_for_other_reasons(
    tmp_path: Path,
    live_url: str,
    client: AsyncClient,
    orchestrator: Orchestrator,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    setup = await make_setup(tmp_path, sessionmaker, autonomy="push")
    scenario = fixed_scenario(setup, hook_calls=[], try_push=False)
    scenario["edits"].append({"path": ".gitlab-ci.yml", "content": "test:\n  script: [true]\n"})
    claude = write_fake_claude(setup.claude_dir, scenario)
    orchestrator.settings = agent_settings(tmp_path, live_url, claude)
    job_id = (await client.post("/api/jobs", json={"event_id": setup.event_id})).json()["id"]
    assert await orchestrator.wait(job_id, limit_sec=60)

    detail = (await client.get(f"/api/jobs/{job_id}")).json()
    assert detail["status"] == "needs_human"
    assert detail["can_allow_approval"] is False
    refused = await client.post(f"/api/jobs/{job_id}/allow-approval")
    assert refused.status_code == 400
