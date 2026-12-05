"""Find local clones of GitLab projects under REPO_ROOTS (F1)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.git_ops.runner import run_git
from app.repos.git_remote import parse_remote_url

DEFAULT_MAX_DEPTH = 2
MAX_CONCURRENT_GIT = 8
_SKIP_DIRS = frozenset({"node_modules", ".venv", "venv", ".worktrees", "__pycache__", "dist"})


@dataclass(frozen=True, slots=True)
class DiscoveredClone:
    local_path: Path
    path_with_namespace: str


def is_repo_root(path: Path) -> bool:
    """Only a real `.git` directory counts.

    A `.git` *file* is a worktree or submodule (not a primary clone), and a
    folder without `.git` must not be resolved by git walking up to a parent
    repository (e.g. a home directory under version control).
    """
    return (path / ".git").is_dir()


def find_repo_dirs(roots: list[Path], max_depth: int = DEFAULT_MAX_DEPTH) -> list[Path]:
    found: list[Path] = []

    def walk(directory: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            children = sorted(p for p in directory.iterdir() if p.is_dir())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in _SKIP_DIRS or child.is_symlink():
                continue
            if is_repo_root(child):
                found.append(child.resolve())
            else:
                walk(child, depth + 1)

    for root in roots:
        if root.is_dir():
            walk(root, 1)
        else:
            logger.warning("REPO_ROOTS entry {root} is not a directory", root=root)
    return found


async def remote_project_paths(repo: Path, gitlab_host: str, *, origin_only: bool) -> list[str]:
    """`path_with_namespace` of the repo's remotes that point at `gitlab_host`."""
    if origin_only:
        names = ["origin"]
    else:
        result = await run_git(repo, "remote")
        names = result.stdout.splitlines() if result.ok else []
    paths: list[str] = []
    for name in names:
        result = await run_git(repo, "remote", "get-url", name)
        path = parse_remote_url(result.stdout, gitlab_host) if result.ok else None
        if path and path not in paths:
            paths.append(path)
    return paths


async def discover_clones(roots: list[Path], gitlab_host: str) -> list[DiscoveredClone]:
    """Clones whose `origin` points at the configured GitLab, one per project.

    When a project is cloned more than once, the shortest path wins.
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_GIT)

    async def inspect(repo: Path) -> DiscoveredClone | None:
        async with semaphore:
            paths = await remote_project_paths(repo, gitlab_host, origin_only=True)
        return DiscoveredClone(repo, paths[0]) if paths else None

    repo_dirs = await asyncio.to_thread(find_repo_dirs, roots)
    results = await asyncio.gather(*(inspect(repo) for repo in repo_dirs))
    by_project: dict[str, DiscoveredClone] = {}
    for clone in results:
        if clone is None:
            continue
        current = by_project.get(clone.path_with_namespace)
        if current is None or len(str(clone.local_path)) < len(str(current.local_path)):
            if current is not None:
                logger.info(
                    "Project {p} cloned twice; using {path}",
                    p=clone.path_with_namespace,
                    path=clone.local_path,
                )
            by_project[clone.path_with_namespace] = clone
    return sorted(by_project.values(), key=lambda c: c.path_with_namespace)
