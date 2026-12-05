"""Active review threads (F4).

A discussion is active when all of these hold:
- it has non-system notes;
- it is resolvable and still unresolved, OR it is a single non-resolvable
  note (general comment, review summary) newer than `general_notes_since`;
- its last note is not mine. My notes carry the `<!-- mr-autofix -->` marker
  when written by the bot: either way (I answered by hand, or the bot
  answered and is waiting for the reviewer) the thread is not active.

Whether the last author is trusted (>= Developer, not a bot) needs API calls
and is decided by the caller; `is_bot_username` covers the offline part.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.gitlab.schemas import GitLabDiscussion, GitLabNote

BOT_MARKER = "<!-- mr-autofix -->"
DEVELOPER_ACCESS_LEVEL = 30

# Project/group access-token bots, the ghost user and the alert bot.
_BOT_USERNAME_RE = re.compile(
    r"^(?:(?:project|group)_\d+_bot(?:_[0-9a-f]+)?|ghost\d*|alert-bot|support-bot)$"
)


@dataclass(frozen=True, slots=True)
class ActiveThread:
    discussion_id: str
    last_note_id: int
    last_author_id: int
    last_author_username: str
    resolvable: bool
    notes_count: int
    has_position: bool


def is_bot_username(username: str) -> bool:
    return bool(_BOT_USERNAME_RE.match(username))


def is_bot_note(note: GitLabNote) -> bool:
    return BOT_MARKER in note.body


def _is_open(notes: list[GitLabNote], general_notes_since: datetime | None) -> bool:
    if any(n.resolvable for n in notes):
        return any(n.resolvable and not n.resolved for n in notes)
    if len(notes) != 1:
        return False
    return general_notes_since is None or notes[0].created_at > general_notes_since


def active_threads(
    discussions: list[GitLabDiscussion], me_id: int, general_notes_since: datetime | None
) -> list[ActiveThread]:
    active: list[ActiveThread] = []
    for discussion in discussions:
        notes = [n for n in discussion.notes if not n.system]
        if not notes or not _is_open(notes, general_notes_since):
            continue
        last = notes[-1]
        if last.author.id == me_id:
            continue
        active.append(
            ActiveThread(
                discussion_id=discussion.id,
                last_note_id=last.id,
                last_author_id=last.author.id,
                last_author_username=last.author.username,
                resolvable=any(n.resolvable for n in notes),
                notes_count=len(notes),
                has_position=notes[0].position is not None,
            )
        )
    return active
