from __future__ import annotations

from pathlib import Path

from app.repos.discovery import discover_clones, find_repo_dirs, remote_project_paths
from tests.repo_helpers import make_clone, ssh_remote

HOST = "gitlab.test"


async def test_discovers_gitlab_clones_and_ignores_the_rest(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    make_clone(root / "search-api", ssh_remote("team/platform/search-api"))
    make_clone(root / "group" / "memory", ssh_remote("team/platform/mcp/memory"))
    make_clone(root / "graphiti", "https://github.com/getzep/graphiti.git")
    make_clone(root / "no-origin", None)
    (root / "plain-folder").mkdir()
    make_clone(root / "node_modules" / "dep", ssh_remote("x/dep"))
    make_clone(root / ".hidden" / "repo", ssh_remote("x/hidden"))

    clones = await discover_clones([root], HOST)

    assert [(c.path_with_namespace, c.local_path.name) for c in clones] == [
        ("team/platform/mcp/memory", "memory"),
        ("team/platform/search-api", "search-api"),
    ]


async def test_folder_inside_a_parent_repo_is_not_a_clone(tmp_path: Path) -> None:
    # The home directory itself may be a git repository: a plain sub-folder must
    # not be resolved to the parent's remote by git walking up the tree.
    root = make_clone(tmp_path / "home", ssh_remote("me/dotfiles"))
    (root / "projects" / "filo").mkdir(parents=True)

    assert find_repo_dirs([root / "projects"]) == []


def test_worktrees_and_submodules_are_skipped(tmp_path: Path) -> None:
    worktree = tmp_path / "root" / "wt"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: /somewhere/else\n")

    assert find_repo_dirs([tmp_path / "root"]) == []


def test_depth_is_limited(tmp_path: Path) -> None:
    root = tmp_path / "root"
    make_clone(root / "a" / "b" / "too-deep", ssh_remote("x/deep"))

    assert find_repo_dirs([root], max_depth=2) == []
    assert len(find_repo_dirs([root], max_depth=3)) == 1


async def test_duplicate_clones_keep_the_shortest_path(tmp_path: Path) -> None:
    root = tmp_path / "root"
    make_clone(root / "nested" / "search-api", ssh_remote("g/search-api"))
    make_clone(root / "rag", ssh_remote("g/search-api"))

    clones = await discover_clones([root], HOST)

    assert len(clones) == 1
    assert clones[0].local_path == (root / "rag").resolve()


async def test_missing_root_is_tolerated(tmp_path: Path) -> None:
    assert await discover_clones([tmp_path / "does-not-exist"], HOST) == []


async def test_all_remotes_are_considered_when_asked(tmp_path: Path) -> None:
    repo = make_clone(
        tmp_path / "fork",
        "https://github.com/me/fork.git",
        extra_remotes={"upstream": ssh_remote("g/project")},
    )

    assert await remote_project_paths(repo, HOST, origin_only=True) == []
    assert await remote_project_paths(repo, HOST, origin_only=False) == ["g/project"]
