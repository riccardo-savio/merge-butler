"""Review threads (F4): context for the prompt and the replies the orchestrator posts.

The threads of a job are fetched again at job start (the event only stores ids):
a thread that is no longer active (resolved, or answered in the meantime) is
dropped. Only trusted authors' threads are worked on.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.events.threads import BOT_MARKER
from app.git_ops.runner import run_git
from app.gitlab.schemas import GitLabDiscussion

EXCERPT_CONTEXT_LINES = 6
MAX_EXCERPT_CHARS = 4000
# Hidden tag of one reply: lets a retry find a reply already posted (idempotence).
REPLY_TAG = "<!-- mr-autofix-reply:{id} -->"


@dataclass(frozen=True, slots=True)
class ThreadNote:
    author: str
    body: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ThreadContext:
    discussion_id: str
    author: str
    notes: list[ThreadNote]
    path: str | None = None
    line: int | None = None
    excerpt: str | None = None
    resolvable: bool = True


@dataclass(slots=True)
class ReviewContext:
    threads: list[ThreadContext] = field(default_factory=list)
    reviewers: list[tuple[str, str | None]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _read_in_worktree(worktree: Path, path: str) -> str | None:
    target = (worktree / path).resolve()
    if not target.is_relative_to(worktree.resolve()) or not target.is_file():
        return None
    return target.read_text(encoding="utf-8", errors="replace")


async def code_excerpt(
    worktree: Path, position: dict[str, Any]
) -> tuple[str | None, int | None, str | None]:
    """(path, line, numbered excerpt) around a diff comment, at the commented revision."""
    new_line = _int(position.get("new_line"))
    old_line = _int(position.get("old_line"))
    path = _str(position.get("new_path")) if new_line else _str(position.get("old_path"))
    path = path or _str(position.get("new_path")) or _str(position.get("old_path"))
    line = new_line or old_line
    if not path or path.startswith("-") or ".." in Path(path).parts:
        return path, line, None
    sha = _str(position.get("head_sha") if new_line else position.get("base_sha"))
    content: str | None = None
    if sha and all(c in "0123456789abcdef" for c in sha):
        shown = await run_git(worktree, "show", f"{sha}:{path}")
        content = shown.stdout if shown.ok else None
    if content is None:
        content = await asyncio.to_thread(_read_in_worktree, worktree, path)
    if content is None or line is None:
        return path, line, None
    lines = content.splitlines()
    start = max(1, line - EXCERPT_CONTEXT_LINES)
    end = min(len(lines), line + EXCERPT_CONTEXT_LINES)
    marked = [f"{'>' if n == line else ' '}{n:5} | {lines[n - 1]}" for n in range(start, end + 1)]
    return path, line, "\n".join(marked)[:MAX_EXCERPT_CHARS]


async def thread_context(worktree: Path, discussion: GitLabDiscussion) -> ThreadContext:
    notes = [n for n in discussion.notes if not n.system]
    first = notes[0]
    path = line = excerpt = None
    if first.position:
        path, line, excerpt = await code_excerpt(worktree, dict(first.position))
    return ThreadContext(
        discussion_id=discussion.id,
        author=notes[-1].author.username,
        notes=[
            ThreadNote(n.author.username, n.body.replace(BOT_MARKER, ""), n.created_at.isoformat())
            for n in notes
        ],
        path=path,
        line=line,
        excerpt=excerpt,
        resolvable=any(n.resolvable for n in notes),
    )


def reply_body(reply: str, *, prefix: str, reply_id: int, commits: list[str] | None = None) -> str:
    """The note posted in the thread: optional prefix, reply, commits, hidden markers."""
    text = reply.strip()
    if prefix:
        text = f"{prefix} {text}"
    missing = [sha for sha in commits or [] if sha[:8] not in text]
    if missing:
        text += "\n\nCommit: " + ", ".join(sha[:12] for sha in missing)
    return f"{text}\n\n{BOT_MARKER}\n{REPLY_TAG.format(id=reply_id)}"


def find_reply(discussion: GitLabDiscussion, reply_id: int) -> int | None:
    """Id of a note already posted for this reply (a retry after a crash)."""
    tag = REPLY_TAG.format(id=reply_id)
    return next((n.id for n in discussion.notes if tag in n.body), None)
