"""Per-job working copies (F5), detached on the remote head of the branch.

Each job gets its own **local clone**, not a `git worktree`: in a worktree
`.git` is a file, and the user's git hooks (e.g. a hook manager mounting
`.git/scripts` into Docker) fail there, so the agent could never commit.

    git -C <repo> fetch --no-tags origin +refs/heads/<b>:refs/remotes/origin/<b> ...
    git clone --local --no-checkout <repo> <repo>/.worktrees/<name>   # hardlinked objects
    git -C <clone> fetch <repo> +refs/remotes/origin/<b>:refs/remotes/origin/<b> ...
    git -C <clone> remote set-url origin <the repo's GitLab URL>
    git -C <clone> checkout --detach refs/remotes/origin/<b>

The network fetch runs once, in the user's clone; the job's clone only reads
from it. Its `origin` is GitLab, so the orchestrator pushes from it and the
hooks see the real project. Detached: the user's checkout is never disturbed.
Every path is resolved and must live directly under `<repo>/.worktrees/`.
`.worktrees/` goes to the repo's `.git/info/exclude`, `.mr-autofix/` to the
clone's: never to `.gitignore`. The folder is still called "worktree" in the
code and the UI. Real `git worktree`s left by older versions are still listed
and removed.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from app.errors import AppError, InvalidPathError
from app.git_ops.runner import NETWORK_TIMEOUT_SEC, run_git

WORKTREES_DIR = ".worktrees"
AGENT_DIR = ".mr-autofix"
EXCLUDE_PATTERNS = (f"/{WORKTREES_DIR}/", f"/{AGENT_DIR}/")

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_JOB_NAME_RE = re.compile(r"^(?:mr-\d+|branch-[A-Za-z0-9._-]+)-(\d+)$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")

_repo_locks: dict[str, asyncio.Lock] = {}


class WorktreeError(AppError):
    status_code = 500
    code = "worktree_error"


class BranchMovedError(AppError):
    """The remote branch is no longer at the event's sha: the job must be rescheduled."""

    status_code = 409
    code = "branch_moved"

    def __init__(self, branch: str, expected: str, actual: str):
        super().__init__(
            f"origin/{branch} è a {actual[:12]}, l'evento si riferiva a {expected[:12]}"
        )
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True, slots=True)
class WorktreeInfo:
    path: Path
    name: str
    head: str | None
    job_id: int | None


def worktree_name(job_id: int, *, mr_iid: int | None = None, ref: str | None = None) -> str:
    """`mr-<iid>-<job_id>`, or `branch-<slug>-<job_id>` for jobs on a branch without MR."""
    if mr_iid is not None:
        return f"mr-{mr_iid}-{job_id}"
    slug = _SLUG_RE.sub("-", ref or "branch").strip("-.")[:40] or "branch"
    return f"branch-{slug}-{job_id}"


def job_id_from_name(name: str) -> int | None:
    match = _JOB_NAME_RE.match(name)
    return int(match.group(1)) if match else None


def worktrees_root(repo: Path) -> Path:
    return repo.resolve() / WORKTREES_DIR


def resolve_worktree_path(repo: Path, name: str) -> Path:
    """Path of a worktree, guaranteed to sit directly under `<repo>/.worktrees/`."""
    if not _NAME_RE.match(name):
        raise InvalidPathError(f"Nome di worktree non valido: {name!r}")
    root = worktrees_root(repo)
    path = (root / name).resolve()
    if path.parent != root:
        raise InvalidPathError(f"{path} non è dentro {root}")
    return path


def check_worktree_path(repo: Path, path: Path) -> Path:
    """Validate an existing worktree path (e.g. read back from the DB)."""
    resolved = Path(path).resolve()
    if resolved.parent != worktrees_root(repo):
        raise InvalidPathError(f"{path} non è dentro {worktrees_root(repo)}")
    return resolve_worktree_path(repo, resolved.name)


def _lock(repo: Path) -> asyncio.Lock:
    return _repo_locks.setdefault(str(repo.resolve()), asyncio.Lock())


def _append_excludes(exclude_file: Path) -> bool:
    existing = exclude_file.read_text().splitlines() if exclude_file.exists() else []
    missing = [p for p in EXCLUDE_PATTERNS if p not in existing]
    if not missing:
        return False
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    prefix = "" if not existing or existing[-1] == "" else "\n"
    with exclude_file.open("a") as fh:
        fh.write(prefix + "# mr-autofix\n" + "\n".join(missing) + "\n")
    return True


async def ensure_excludes(repo: Path) -> bool:
    """Add the patterns to `$GIT_COMMON_DIR/info/exclude` (shared by all worktrees)."""
    result = await run_git(repo, "rev-parse", "--git-common-dir")
    if not result.ok:
        raise WorktreeError(f"{repo} non è un repository git: {result.stderr}")
    common = Path(result.stdout)
    if not common.is_absolute():
        common = repo / common
    return await asyncio.to_thread(_append_excludes, common.resolve() / "info" / "exclude")


async def check_branch_name(repo: Path, branch: str) -> None:
    # Also rejects names starting with "-" (option injection into git).
    result = await run_git(repo, "check-ref-format", "--branch", branch)
    if not result.ok or branch.startswith("-"):
        raise WorktreeError(f"Nome di branch non valido: {branch!r}")


async def create_worktree(
    repo: Path,
    name: str,
    *,
    branch: str,
    expected_sha: str | None,
    also_fetch: tuple[str, ...] = (),
) -> Path:
    """Fetch, add a detached worktree on origin/<branch>, verify HEAD == expected_sha.

    `expected_sha=None`: whatever the branch head is now (review threads are
    about the MR, not about one commit). `also_fetch`: other branches to
    refresh (e.g. the MR target branch).
    """
    path = resolve_worktree_path(repo, name)
    branches = list(dict.fromkeys([branch, *also_fetch]))
    for item in branches:
        await check_branch_name(repo, item)
    async with _lock(repo):
        await ensure_excludes(repo)
        if path.exists():
            raise WorktreeError(f"Il worktree {path} esiste già")
        refspecs = [f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in branches]
        fetch = await run_git(
            repo, "fetch", "--no-tags", "origin", *refspecs, time_limit=NETWORK_TIMEOUT_SEC
        )
        if not fetch.ok:
            raise WorktreeError(f"git fetch fallito: {fetch.stderr}")
        origin = await run_git(repo, "remote", "get-url", "origin")
        if not origin.ok or not origin.stdout:
            raise WorktreeError(f"remote origin non configurato: {origin.stderr}")
        try:
            head = await _clone(repo, path, branches, origin.stdout)
        except WorktreeError:
            await _remove(repo, path)
            raise
        if expected_sha is not None and head != expected_sha:
            await _remove(repo, path)
            raise BranchMovedError(branch, expected_sha, head)
    logger.bind(repo=str(repo), worktree=name).info(
        "Working copy created on origin/{b} @ {sha}", b=branch, sha=head[:12]
    )
    return path


async def _clone(repo: Path, path: Path, branches: list[str], origin_url: str) -> str:
    """The job's clone, detached on origin/<branches[0]>; returns its HEAD."""
    source = str(worktrees_root(repo).parent)  # already resolved
    clone = await run_git(
        repo,
        "clone",
        "--quiet",
        "--local",
        "--no-checkout",
        "--no-tags",
        source,
        str(path),
        time_limit=NETWORK_TIMEOUT_SEC,
    )
    if not clone.ok:
        raise WorktreeError(f"git clone fallito: {clone.stderr}")
    refspecs = [f"+refs/remotes/origin/{b}:refs/remotes/origin/{b}" for b in branches]
    for args in (
        ("fetch", "--quiet", "--no-tags", source, *refspecs),
        ("remote", "set-url", "origin", origin_url),
        ("checkout", "--quiet", "--detach", f"refs/remotes/origin/{branches[0]}"),
    ):
        result = await run_git(path, *args, time_limit=NETWORK_TIMEOUT_SEC)
        if not result.ok:
            raise WorktreeError(f"git {args[0]} nel clone fallito: {result.stderr}")
    await _drop_foreign_refs(path, branches)
    await asyncio.to_thread(_link_tool_dirs, Path(source) / ".git", path / ".git")
    await asyncio.to_thread(_append_excludes, path / ".git" / "info" / "exclude")
    head = await run_git(path, "rev-parse", "HEAD")
    return head.stdout


def _link_tool_dirs(source_git: Path, clone_git: Path) -> None:
    """Tools install links in `.git` (e.g. `.git/scripts`): the clone gets them too."""
    if not source_git.is_dir():
        return
    for entry in source_git.iterdir():
        target = clone_git / entry.name
        if entry.is_symlink() and not target.exists() and not target.is_symlink():
            target.symlink_to(entry.readlink())


async def _drop_foreign_refs(path: Path, branches: list[str]) -> None:
    """The clone copied the user's local branches: only the fetched heads are kept."""
    keep = {f"refs/remotes/origin/{b}" for b in branches}
    listed = await run_git(
        path, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes"
    )
    for ref in listed.stdout.splitlines() if listed.ok else []:
        if ref not in keep:
            # --no-deref: origin/HEAD is a symref, deleting through it would drop its target.
            await run_git(path, "update-ref", "--no-deref", "-d", ref)


async def _remove(repo: Path, path: Path) -> None:
    if not await asyncio.to_thread(path.exists):
        return
    if await asyncio.to_thread((path / ".git").is_file):
        # A real `git worktree` from an older version.
        result = await run_git(repo, "worktree", "remove", "--force", str(path))
        if not result.ok and await asyncio.to_thread(path.exists):
            raise WorktreeError(f"git worktree remove fallito: {result.stderr}")
        await run_git(repo, "worktree", "prune")
        return
    await asyncio.to_thread(shutil.rmtree, path)


async def remove_worktree(repo: Path, path: Path) -> None:
    """Remove a job's working copy under `<repo>/.worktrees/` (changes are discarded)."""
    path = check_worktree_path(repo, path)
    async with _lock(repo):
        await _remove(repo, path)
    logger.bind(repo=str(repo), worktree=path.name).info("Worktree removed")


def _scan(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        child.resolve()
        for child in root.iterdir()
        if child.is_dir() and not child.is_symlink() and (child / ".git").exists()
    )


async def list_worktrees(repo: Path) -> list[WorktreeInfo]:
    """Job working copies living directly under `<repo>/.worktrees/` (clones or worktrees)."""
    found = []
    for path in await asyncio.to_thread(_scan, worktrees_root(repo)):
        head = await run_git(path, "rev-parse", "HEAD")
        found.append(
            WorktreeInfo(
                path=path,
                name=path.name,
                head=head.stdout if head.ok else None,
                job_id=job_id_from_name(path.name),
            )
        )
    return found
