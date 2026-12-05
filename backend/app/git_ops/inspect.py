"""Read-only inspection of the agent's work in a worktree (commits, diff, leftovers)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.git_ops.runner import run_git

MAX_DIFF_BYTES = 512 * 1024
_FIELD = "\x1f"
_RECORD = "\x1e"
# The trailer the agent must add: Claude names its own model, MaRa writes the Pi one.
CO_AUTHOR_TRAILERS = re.compile(
    r"^Co-Authored-By:\s*(?:Claude\s+[^<\n]+<noreply@anthropic\.com>"
    r"|[^<\n]+\s+via\s+Pi\s+<noreply@mara\.local>)\s*$",
    re.I | re.M,
)


@dataclass(frozen=True, slots=True)
class CommitInfo:
    sha: str
    parents: list[str]
    subject: str
    message: str

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1

    @property
    def co_author(self) -> str | None:
        match = CO_AUTHOR_TRAILERS.search(self.message)
        return match.group(0).split(":", 1)[1].strip() if match else None


@dataclass(frozen=True, slots=True)
class DiffStats:
    lines: int
    files: int
    paths: list[str]


async def head_sha(worktree: Path) -> str | None:
    result = await run_git(worktree, "rev-parse", "HEAD")
    return result.stdout if result.ok else None


async def list_commits(worktree: Path, base: str) -> list[CommitInfo]:
    """The agent's commits in `base..HEAD`, oldest first.

    `--first-parent`: after a merge (conflict flow) the commits it brings in from
    the target branch are not the agent's.
    """
    result = await run_git(
        worktree,
        "log",
        "--reverse",
        "--first-parent",
        f"--format=%H{_FIELD}%P{_FIELD}%s{_FIELD}%B{_RECORD}",
        f"{base}..HEAD",
    )
    if not result.ok:
        return []
    commits: list[CommitInfo] = []
    for record in result.stdout.split(_RECORD):
        parts = record.strip("\n").split(_FIELD)
        if len(parts) != 4:
            continue
        sha, parents, subject, message = parts
        commits.append(CommitInfo(sha, parents.split(), subject, message.strip()))
    return commits


async def diff_stats(worktree: Path, base: str, head: str = "HEAD") -> DiffStats:
    result = await run_git(worktree, "diff", "--numstat", "--no-renames", base, head)
    lines, paths = _numstat(result.stdout if result.ok else "")
    return DiffStats(lines=lines, files=len(paths), paths=paths)


async def diff_text(worktree: Path, base: str, head: str = "HEAD") -> tuple[str, bool]:
    """Unified diff `base..head`, cut at MAX_DIFF_BYTES; (text, truncated)."""
    result = await run_git(worktree, "diff", "--no-color", "--no-ext-diff", base, head)
    text = result.stdout if result.ok else ""
    if len(text.encode()) <= MAX_DIFF_BYTES:
        return text, False
    return text.encode()[:MAX_DIFF_BYTES].decode(errors="ignore"), True


async def dirty_paths(worktree: Path) -> list[str]:
    """Uncommitted changes left by the agent (`.mr-autofix/` is excluded by info/exclude)."""
    result = await run_git(worktree, "status", "--porcelain", "--untracked-files=all")
    # run_git strips the output: the first line may have lost the leading status blank.
    rows = [line.split(maxsplit=1) for line in result.stdout.splitlines()] if result.ok else []
    return [row[1] for row in rows if len(row) == 2]


def _numstat(output: str) -> tuple[int, list[str]]:
    """Total changed lines and paths of `--numstat` output (binary files count 1)."""
    lines = 0
    paths: list[str] = []
    for row in output.splitlines():
        parts = row.split("\t", 2)
        if len(parts) != 3:
            continue
        added, removed, path = parts
        lines += (int(added) if added.isdigit() else 1) + (int(removed) if removed.isdigit() else 0)
        paths.append(path)
    return lines, paths


async def own_changes(worktree: Path, commits: list[CommitInfo]) -> DiffStats:
    """What the agent itself changed, merge commits included (conflict flow).

    A merge brings in the whole target branch: for it only the conflict
    resolution counts (`--remerge-diff`: the automatic merge vs the result).
    """
    total = 0
    paths: dict[str, None] = {}
    for commit in commits:
        args = ["show", "--format=", "--numstat", "--no-renames"]
        if commit.is_merge:
            args.append("--remerge-diff")
        result = await run_git(worktree, *args, commit.sha)
        lines, changed = _numstat(result.stdout if result.ok else "")
        total += lines
        paths.update(dict.fromkeys(changed))
    return DiffStats(lines=total, files=len(paths), paths=list(paths))
