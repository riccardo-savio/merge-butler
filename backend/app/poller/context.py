"""State shared by the three poll loops."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.events.threads import DEVELOPER_ACCESS_LEVEL, is_bot_username
from app.gitlab import GitLabClient
from app.gitlab.schemas import GitLabUser

MEMBER_CACHE_TTL_SEC = 3600.0


@dataclass
class PollerContext:
    gitlab: GitLabClient
    settings: Settings
    sessionmaker: async_sessionmaker[AsyncSession]
    me: GitLabUser | None = None
    # Todos already turned into a reconcile; pending todos stay pending for days.
    seen_todo_ids: set[int] = field(default_factory=set)
    _mr_locks: dict[tuple[int, int], asyncio.Lock] = field(default_factory=dict)
    _trust_cache: dict[tuple[int, int], tuple[float, bool]] = field(default_factory=dict)

    async def current_user(self) -> GitLabUser:
        if self.me is None:
            self.me = await self.gitlab.get_current_user()
        return self.me

    def mr_lock(self, project_id: int, iid: int) -> asyncio.Lock:
        """Serialises reconciles of the same MR (todos loop vs reconcile loop)."""
        return self._mr_locks.setdefault((project_id, iid), asyncio.Lock())

    async def is_trusted_author(self, project_id: int, user_id: int, username: str) -> bool:
        """Security rule 4: >= Developer on the project and not a bot."""
        if is_bot_username(username):
            return False
        key = (project_id, user_id)
        cached = self._trust_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < MEMBER_CACHE_TTL_SEC:
            return cached[1]
        member = await self.gitlab.get_member(project_id, user_id)
        trusted = (
            member is not None
            and member.access_level >= DEVELOPER_ACCESS_LEVEL
            and member.state in (None, "active")
        )
        self._trust_cache[key] = (time.monotonic(), trusted)
        return trusted
