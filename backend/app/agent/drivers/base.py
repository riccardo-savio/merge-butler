"""The agent driver protocol: what the orchestrator needs from a headless coding agent CLI.

Every line of the agent's stream is stored as a job event for the live view, with long
strings cut (`trim`); the driver decides which lines and how they update the job stats.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.config import Settings
from app.hooks.installer import InstalledHooks

MAX_STRING_CHARS = 20_000


@dataclass(slots=True)
class SessionStats:
    session_id: str | None = None
    model: str | None = None
    result_subtype: str | None = None
    is_error: bool | None = None
    result_text: str | None = None
    num_turns: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_cache: int | None = None
    cost_usd: float | None = None

    @property
    def finished(self) -> bool:
        return self.result_subtype is not None


def trim(value: Any, limit: int = MAX_STRING_CHARS) -> Any:
    """Copy of a JSON value with every string longer than `limit` cut."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"…[+{len(value) - limit}]"
    if isinstance(value, list):
        return [trim(item, limit) for item in value]
    if isinstance(value, dict):
        return {key: trim(item, limit) for key, item in value.items()}
    return value


def event_type(message: dict[str, Any]) -> str:
    kind = str(message.get("type") or "unknown")
    subtype = message.get("subtype")
    return f"{kind}:{subtype}" if isinstance(subtype, str) and subtype else kind


def agent_session_dir(settings: Settings, job_id: int) -> Path:
    """`run/sessions/<job_id>`: session files kept between a session and its retry (Pi).

    Outside `run/jobs/<job_id>` (removed with the hooks after every session); removed
    when the job reaches a final state.
    """
    return settings.run_path / "sessions" / str(job_id)


@dataclass(frozen=True, slots=True)
class PreparedSession:
    job_id: int
    hooks: InstalledHooks
    session_dir: Path  # run/sessions/<job_id> (Pi); unused by claude
    extra_env: dict[str, str]


class AgentDriver(Protocol):
    name: str
    # Prefixes of the driver's own auth/config variables, passed through to the agent.
    env_prefixes: tuple[str, ...]

    async def check(self) -> None:
        """Raise AppError(code="agent_unavailable") if the CLI cannot be run."""
        ...

    def prepare(self, job_id: int, hooks: InstalledHooks, worktree: Path) -> PreparedSession: ...

    def command(self, prepared: PreparedSession, *, resume: str | None) -> list[str]: ...

    def env(self, prepared: PreparedSession, *, hooks_path: Path | None) -> dict[str, str]: ...

    def parse_line(self, line: str) -> dict[str, Any] | None: ...

    def update_stats(self, stats: SessionStats, message: dict[str, Any]) -> None: ...

    def should_store(self, message: dict[str, Any]) -> bool:
        """Whether a stream message becomes a job event."""
        ...

    def session_ref(self, prepared: PreparedSession, stats: SessionStats) -> str | None:
        """What `command(resume=...)` needs to resume this session; None = not resumable."""
        ...

    def process_marker(self) -> str:
        """Substring of the process command line, to recognise an orphan session."""
        ...

    def co_author_trailer(self) -> str | None:
        """Commit trailer naming the agent; None when the model names itself (claude)."""
        ...

    def refuse_reason(self, worktree: Path) -> str | None:
        """Why a session must not start in `worktree`; None = ok."""
        ...
