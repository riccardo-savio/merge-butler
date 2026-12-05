"""Worktree manager against real git repositories (local bare remote, no network)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.base import utcnow
from app.db.models import Job, JobStatus, Repo
from app.errors import InvalidPathError
from app.git_ops.cleanup import cleanup_worktrees
from app.git_ops.runner import run_git
from app.git_ops.worktree import (
    EXCLUDE_PATTERNS,
    BranchMovedError,
    WorktreeError,
    create_worktree,
    job_id_from_name,
    list_worktrees,
    remove_worktree,
    worktree_name,
)


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def commit(cwd: Path, filename: str, content: str) -> str:
    (cwd / filename).write_text(content)
    git(cwd, "add", filename)
    git(cwd, "commit", "-q", "-m", f"change {filename}")
    return git(cwd, "rev-parse", "HEAD")


@dataclass
class Remote:
    bare: Path
    seed: Path  # a second clone used to push new commits "from GitLab"
    clone: Path  # the user's local clone
    feature_sha: str


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    commit(seed, "README.md", "hello\n")
    git(seed, "push", "-q", "origin", "HEAD:main")
    git(seed, "checkout", "-q", "-b", "feat/x")
    feature_sha = commit(seed, "app.py", "print('v1')\n")
    git(seed, "push", "-q", "origin", "feat/x")
    clone = tmp_path / "projects" / "app"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, capture_output=True)
    return Remote(bare, seed, clone, feature_sha)


async def test_detached_worktree_on_remote_head(remote: Remote) -> None:
    # The user has the same branch checked out in the main clone: no conflict.
    git(remote.clone, "checkout", "-q", "feat/x")

    path = await create_worktree(
        remote.clone,
        "mr-7-1",
        branch="feat/x",
        expected_sha=remote.feature_sha,
        also_fetch=("main",),
    )

    assert path == (remote.clone / ".worktrees" / "mr-7-1").resolve()
    assert git(path, "rev-parse", "HEAD") == remote.feature_sha
    assert not (await run_git(path, "symbolic-ref", "-q", "HEAD")).ok  # detached
    assert git(remote.clone, "rev-parse", "--abbrev-ref", "HEAD") == "feat/x"


async def test_excludes_keep_the_repo_clean(remote: Remote) -> None:
    path = await create_worktree(
        remote.clone, "mr-7-1", branch="feat/x", expected_sha=remote.feature_sha
    )
    await create_worktree(remote.clone, "mr-7-2", branch="feat/x", expected_sha=remote.feature_sha)
    (path / ".mr-autofix").mkdir()
    (path / ".mr-autofix" / "result.json").write_text("{}")

    exclude = (remote.clone / ".git" / "info" / "exclude").read_text().splitlines()
    assert all(exclude.count(pattern) == 1 for pattern in EXCLUDE_PATTERNS)
    assert git(remote.clone, "status", "--porcelain") == ""
    assert git(path, "status", "--porcelain") == ""
    assert not (remote.clone / ".gitignore").exists()


async def test_fetch_picks_up_new_remote_commits(remote: Remote) -> None:
    new_sha = commit(remote.seed, "app.py", "print('v2')\n")
    git(remote.seed, "push", "-q", "origin", "feat/x")

    path = await create_worktree(remote.clone, "mr-7-1", branch="feat/x", expected_sha=new_sha)

    assert git(path, "rev-parse", "HEAD") == new_sha


async def test_branch_moved_since_the_event_is_rejected_and_cleaned(remote: Remote) -> None:
    git(remote.seed, "checkout", "-q", "feat/x")
    commit(remote.seed, "app.py", "print('pushed by a human')\n")
    git(remote.seed, "push", "-q", "origin", "feat/x")

    with pytest.raises(BranchMovedError) as exc_info:
        await create_worktree(
            remote.clone, "mr-7-1", branch="feat/x", expected_sha=remote.feature_sha
        )

    assert exc_info.value.expected == remote.feature_sha
    assert not (remote.clone / ".worktrees" / "mr-7-1").exists()
    assert await list_worktrees(remote.clone) == []


async def test_unknown_remote_branch_fails_cleanly(remote: Remote) -> None:
    with pytest.raises(WorktreeError, match="git fetch"):
        await create_worktree(remote.clone, "mr-7-1", branch="feat/missing", expected_sha="0" * 40)


@pytest.mark.parametrize("name", ["../evil", ".hidden", "a/b", "", "-rf"])
async def test_worktree_names_cannot_escape(remote: Remote, name: str) -> None:
    with pytest.raises(InvalidPathError):
        await create_worktree(remote.clone, name, branch="feat/x", expected_sha="0" * 40)


@pytest.mark.parametrize("branch", ["-x", "bad..name", "with space"])
async def test_invalid_branch_names_never_reach_git_fetch(remote: Remote, branch: str) -> None:
    with pytest.raises(WorktreeError, match="branch non valido"):
        await create_worktree(remote.clone, "mr-7-1", branch=branch, expected_sha="0" * 40)


async def test_remove_discards_changes_and_refuses_foreign_paths(
    remote: Remote, tmp_path: Path
) -> None:
    path = await create_worktree(
        remote.clone, "mr-7-1", branch="feat/x", expected_sha=remote.feature_sha
    )
    (path / "app.py").write_text("dirty\n")

    with pytest.raises(InvalidPathError):
        await remove_worktree(remote.clone, tmp_path)
    await remove_worktree(remote.clone, path)

    assert not path.exists()
    assert await list_worktrees(remote.clone) == []


async def test_list_only_reports_worktrees_under_dot_worktrees(
    remote: Remote, tmp_path: Path
) -> None:
    await create_worktree(
        remote.clone, worktree_name(12, mr_iid=7), branch="feat/x", expected_sha=remote.feature_sha
    )
    git(remote.clone, "worktree", "add", "-q", "--detach", str(tmp_path / "elsewhere"), "main")

    infos = await list_worktrees(remote.clone)

    assert [(i.name, i.job_id, i.head) for i in infos] == [("mr-7-12", 12, remote.feature_sha)]


def test_names() -> None:
    assert worktree_name(5, mr_iid=42) == "mr-42-5"
    assert worktree_name(5, ref="feat/Some branch!") == "branch-feat-Some-branch-5"
    assert job_id_from_name("mr-42-5") == 5
    assert job_id_from_name("branch-feat-x-17") == 17
    assert job_id_from_name("something-else") is None


# --- cleanup ----------------------------------------------------------------------------


async def make_jobs(sessionmaker: async_sessionmaker[AsyncSession], clone: Path) -> dict[str, int]:
    now = utcnow()
    async with sessionmaker() as db:
        repo = Repo(path_with_namespace="team/app", gitlab_project_id=1, local_path=str(clone))
        db.add(repo)
        await db.flush()
        specs = {
            "done": Job(repo_id=repo.id, status=JobStatus.DONE, ended_at=now),
            "running": Job(repo_id=repo.id, status=JobStatus.RUNNING, started_at=now),
            "human_recent": Job(
                repo_id=repo.id, status=JobStatus.NEEDS_HUMAN, ended_at=now - timedelta(days=1)
            ),
            "human_old": Job(
                repo_id=repo.id, status=JobStatus.NEEDS_HUMAN, ended_at=now - timedelta(days=8)
            ),
        }
        db.add_all(specs.values())
        await db.commit()
        return {key: job.id for key, job in specs.items()}


async def test_cleanup_follows_job_states(
    remote: Remote, sessionmaker: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    job_ids = await make_jobs(sessionmaker, remote.clone)
    for job_id in [*job_ids.values(), 999]:  # 999: no such job -> orphan
        await create_worktree(
            remote.clone,
            worktree_name(job_id, mr_iid=7),
            branch="feat/x",
            expected_sha=remote.feature_sha,
        )

    foreign = remote.clone / ".worktrees" / "feature-by-hand"
    git(remote.clone, "worktree", "add", "-q", "--detach", str(foreign), "main")

    summary = await cleanup_worktrees(sessionmaker, settings)

    assert (summary.worktrees, summary.removed, summary.kept, summary.orphans) == (5, 2, 2, 1)
    assert foreign.exists()
    left = {info.job_id for info in await list_worktrees(remote.clone)}
    assert left == {job_ids["running"], job_ids["human_recent"], 999, None}


async def test_worktree_api(
    client: AsyncClient, remote: Remote, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    job_ids = await make_jobs(sessionmaker, remote.clone)
    running = worktree_name(job_ids["running"], mr_iid=7)
    for name in (running, "mr-7-999"):
        await create_worktree(remote.clone, name, branch="feat/x", expected_sha=remote.feature_sha)

    # A worktree created by another tool in the same folder (e.g. another agent).
    foreign = remote.clone / ".worktrees" / "ABC-77-scaffolding"
    git(remote.clone, "worktree", "add", "-q", "--detach", str(foreign), "main")

    listing = (await client.get("/api/worktrees")).json()
    not_ours = await client.delete("/api/worktrees/1/ABC-77-scaffolding")
    states = {w["name"]: w["state"] for w in listing["worktrees"]}
    busy = await client.delete(f"/api/worktrees/1/{running}")
    orphan = await client.delete("/api/worktrees/1/mr-7-999")
    missing = await client.delete("/api/worktrees/1/mr-7-998")
    # ".." is normalised away by the URL itself; names reaching the API are validated.
    invalid = await client.delete("/api/worktrees/1/.git")

    assert states == {running: "active", "mr-7-999": "orphan"}
    assert not_ours.status_code == 404
    assert foreign.exists()
    assert busy.status_code == 409
    assert orphan.status_code == 204
    assert missing.status_code == 404
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "invalid_path"
    assert sorted(i.name for i in await list_worktrees(remote.clone)) == [
        "ABC-77-scaffolding",
        running,
    ]


async def test_each_job_gets_a_real_clone_pointing_at_the_remote(remote: Remote) -> None:
    path = await create_worktree(
        remote.clone,
        "mr-7-1",
        branch="feat/x",
        expected_sha=remote.feature_sha,
        also_fetch=("main",),
    )
    # A real .git directory: hooks that mount or read `.git/...` work.
    assert (path / ".git").is_dir()
    assert git(path, "remote", "get-url", "origin") == str(remote.bare)
    refs = git(path, "for-each-ref", "--format=%(refname)").splitlines()
    assert sorted(refs) == ["refs/remotes/origin/feat/x", "refs/remotes/origin/main"]
    # The user's clone does not see the job's clone as a worktree.
    assert git(remote.clone, "worktree", "list", "--porcelain").count("worktree ") == 1


def git_dir_hook(tmp_path: Path) -> Path:
    """Like some hook managers: refuses to run unless `.git` is a directory."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text('#!/bin/sh\ntest -d "$(git rev-parse --show-toplevel)/.git" || exit 1\n')
    hook.chmod(0o755)
    return hooks


async def test_git_dir_hooks_pass_in_the_clone_not_in_a_worktree(
    remote: Remote, tmp_path: Path
) -> None:
    hooks = git_dir_hook(tmp_path)
    path = await create_worktree(
        remote.clone, "mr-7-1", branch="feat/x", expected_sha=remote.feature_sha
    )
    legacy = remote.clone / ".worktrees" / "mr-7-2"
    git(remote.clone, "worktree", "add", "-q", "--detach", str(legacy), "origin/feat/x")
    for target in (path, legacy):
        (target / "app.py").write_text("print('fix')\n")
        git(target, "add", "app.py")
    ok = await run_git(path, "-c", f"core.hooksPath={hooks}", "commit", "-q", "-m", "fix")
    ko = await run_git(legacy, "-c", f"core.hooksPath={hooks}", "commit", "-q", "-m", "fix")
    assert ok.ok
    assert not ko.ok


async def test_legacy_worktrees_are_still_listed_and_removed(remote: Remote) -> None:
    legacy = remote.clone / ".worktrees" / "mr-7-3"
    git(remote.clone, "worktree", "add", "-q", "--detach", str(legacy), "origin/feat/x")

    infos = await list_worktrees(remote.clone)
    assert [(i.name, i.job_id) for i in infos] == [("mr-7-3", 3)]
    await remove_worktree(remote.clone, legacy)
    assert not legacy.exists()
    assert git(remote.clone, "worktree", "list", "--porcelain").count("worktree ") == 1


async def test_tool_links_in_dot_git_are_carried_over(remote: Remote, tmp_path: Path) -> None:
    scripts = tmp_path / "shared-scripts"
    scripts.mkdir()
    (remote.clone / ".git" / "scripts").symlink_to(scripts)

    path = await create_worktree(
        remote.clone, "mr-7-1", branch="feat/x", expected_sha=remote.feature_sha
    )

    assert (path / ".git" / "scripts").is_symlink()
    assert (path / ".git" / "scripts").readlink() == scripts
