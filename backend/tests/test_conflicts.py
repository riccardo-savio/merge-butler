"""Conflict flow (step 12): merge of the target branch, resolution, push without force."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import respx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.orchestrator import Orchestrator
from app.agent.planner import plan_jobs
from app.db.models import Event, EventKind, EventSource, JobStatus, MergeRequest, Repo
from app.git_ops.inspect import list_commits, own_changes
from app.gitlab import GitLabClient
from tests.agent_helpers import TRAILER, agent_settings, git, load_job, make_remote
from tests.factories import merge_request
from tests.fake_claude import read_capture, write_fake_claude

RESOLVED = "x\nmain\n"
MERGE_MESSAGE = f"chore(merge): merge main into feat/x\n\n{TRAILER}"


def diverge_main(tmp_path: Path) -> str:
    """main gets a conflicting README and a big unrelated change; returns its head."""
    seed = tmp_path / "seed"
    git(seed, "checkout", "-q", "main")
    (seed / "README.md").write_text("main\n")
    (seed / "big.txt").write_text("".join(f"line {i}\n" for i in range(200)))
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "main moves on")
    git(seed, "push", "-q", "origin", "main")
    return git(seed, "rev-parse", "HEAD")


async def make_conflict(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> tuple[Path, str, str, int]:
    bare, clone, sha = make_remote(tmp_path)
    target_sha = diverge_main(tmp_path)
    async with sessionmaker() as db:
        repo = Repo(
            path_with_namespace="team/app",
            gitlab_project_id=1,
            local_path=str(clone),
            autonomy_level="push",
        )
        db.add(repo)
        await db.flush()
        mr = MergeRequest(
            repo_id=repo.id,
            iid=7,
            title="Add feature",
            web_url="https://gitlab.test/x",
            source_branch="feat/x",
            target_branch="main",
            head_sha=sha,
            detailed_merge_status="conflict",
        )
        db.add(mr)
        await db.flush()
        event = Event(
            mr_id=mr.id,
            repo_id=repo.id,
            kind=EventKind.CONFLICT,
            fingerprint="conflict:1",
            source=EventSource.RECONCILE,
            payload_json=json.dumps(
                {"sha": sha, "target_branch": "main", "target_sha": target_sha}
            ),
        )
        db.add(event)
        await db.commit()
        return bare, sha, target_sha, event.id


def try_merge(clone: Path) -> None:
    subprocess.run(["git", "-C", str(clone), "merge", "-q", "origin/main"], capture_output=True)


def merge_scenario(sha: str, **extra: Any) -> dict[str, Any]:
    return {
        "base": sha,
        "hook_calls": [
            {"tool_name": "Bash", "tool_input": {"command": "git merge --no-ff origin/main"}}
        ],
        "git_before": [["merge", "--no-ff", "origin/main"]],
        "edits": [{"path": "README.md", "content": RESOLVED}],
        "commits": [MERGE_MESSAGE],
        "result": {"outcome": "fixed", "summary": "Unito main, risolto README.", "commits": "@all"},
        **extra,
    }


def mock_push_checks(router: respx.MockRouter, sha: str) -> None:
    router.get("/projects/1/protected_branches").respond(json=[{"name": "main"}])
    router.get("/projects/1/merge_requests/7").respond(
        json=merge_request(7, sha=sha, source_branch="feat/x")
    )


async def run(
    tmp_path: Path,
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    gitlab: GitLabClient,
    scenario: dict[str, Any],
) -> tuple[int, Path]:
    claude = write_fake_claude(tmp_path / "bin", scenario)
    settings = agent_settings(tmp_path, live_url, claude, enable_conflict_fix=True)
    orchestrator = Orchestrator(settings, sessionmaker, gitlab)
    summary = await plan_jobs(sessionmaker, settings, orchestrator.enqueue)
    assert summary.created == 1, summary
    (job_id,) = orchestrator.active_job_ids
    assert await orchestrator.wait(job_id, limit_sec=60)
    return job_id, claude


async def test_conflict_is_merged_resolved_and_pushed(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    bare, sha, target_sha, _ = await make_conflict(tmp_path, sessionmaker)
    mock_push_checks(gitlab_mock, sha)
    job_id, claude = await run(tmp_path, live_url, sessionmaker, gitlab, merge_scenario(sha))

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.PUSHED, (job.error, job.needs_human_reason)
    head = git(bare, "rev-parse", "refs/heads/feat/x")
    assert head == job.result_sha
    assert git(bare, "rev-list", "--parents", "-n", "1", head).split()[1:] == [sha, target_sha]
    # Only the resolution counts, not the 200 lines that came with main.
    assert (job.files_changed, job.diff_lines) == (1, 3)

    capture = read_capture(claude)
    assert capture is not None
    assert capture["decisions"] == ["allow"]  # git merge is allowed in this flow only
    assert capture["git_before_codes"] == [1]  # the merge stopped on the conflict
    assert "## Compito: conflitti con il branch di destinazione" in capture["prompt"]
    assert "git merge --no-ff origin/main" in capture["prompt"]


async def test_work_without_the_merge_needs_a_human(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _, sha, _, _ = await make_conflict(tmp_path, sessionmaker)
    scenario = merge_scenario(sha, git_before=[], hook_calls=[])
    scenario["edits"] = [{"path": "README.md", "content": "rewritten by hand\n"}]
    scenario["commits"] = [f"fix(readme): avoid the conflict\n\n{TRAILER}"]
    job_id, _ = await run(tmp_path, live_url, sessionmaker, gitlab, scenario)

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert job.needs_human_reason == "main non è stato unito"


async def test_aborted_merge_needs_a_human(
    tmp_path: Path,
    live_url: str,
    gitlab: GitLabClient,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _, sha, _, _ = await make_conflict(tmp_path, sessionmaker)
    scenario = merge_scenario(sha, hook_calls=[], edits=[], commits=[])
    scenario["git_before"] = [["merge", "--no-ff", "origin/main"], ["merge", "--abort"]]
    scenario["result"] = {"outcome": "needs_human", "summary": "README: scelta di prodotto."}
    job_id, _ = await run(tmp_path, live_url, sessionmaker, gitlab, scenario)

    job = await load_job(sessionmaker, job_id)
    assert job.status == JobStatus.NEEDS_HUMAN
    assert job.needs_human_reason == "README: scelta di prodotto."


async def test_conflicts_are_ignored_unless_enabled(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession], settings: Any
) -> None:
    await make_conflict(tmp_path, sessionmaker)
    summary = await plan_jobs(sessionmaker, settings, lambda _: None)
    assert summary.created == 0
    assert summary.skipped == {"flusso conflitti disattivato (ENABLE_CONFLICT_FIX)": 1}


async def test_own_changes_of_a_merge(tmp_path: Path) -> None:
    _, clone, sha = make_remote(tmp_path)
    diverge_main(tmp_path)
    git(clone, "fetch", "-q", "origin")
    git(clone, "checkout", "-q", "-b", "work", "origin/feat/x")
    try_merge(clone)
    (clone / "README.md").write_text(RESOLVED)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "merge")
    (clone / "app.py").write_text("def run(x):\n    return x\n")
    git(clone, "commit", "-q", "-am", "fix after merge")

    commits = await list_commits(clone, sha)
    own = await own_changes(clone, commits)
    assert sorted(own.paths) == ["README.md", "app.py"]
    assert own.lines < 20


def test_conflict_prompt_asks_for_an_explicit_merge_message(tmp_path: Path) -> None:
    from app.agent.prompts import ConflictPromptInput, build_session_prompt

    prompt = build_session_prompt(
        conflict=ConflictPromptInput(
            project="team/app",
            worktree=tmp_path,
            sha="a" * 40,
            mr_iid=7,
            mr_title="t",
            source_branch="feat/x",
            target_branch="main",
            target_sha="b" * 40,
        )
    )
    assert 'git commit -m "chore(merge): merge main into feat/x"' in prompt
    assert "into HEAD" in prompt  # explains why git's default message is not used
