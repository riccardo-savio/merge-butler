"""The `claude -p --output-format stream-json --verbose` driver (one JSON per line).

{"type": "system", "subtype": "init", "session_id": ..., "model": ...}
{"type": "assistant", "message": {"content": [{"type": "text"|"tool_use", ...}]}}
{"type": "user", "message": {"content": [{"type": "tool_result", ...}]}}
{"type": "result", "subtype": "success"|"error_*", "is_error": ..., "usage": {...},
 "total_cost_usd": ..., "num_turns": ..., "session_id": ...}
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from app.agent.drivers.base import MAX_STRING_CHARS, PreparedSession, SessionStats
from app.agent.env import agent_env
from app.config import Settings
from app.errors import AppError
from app.hooks.installer import InstalledHooks


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class ClaudeDriver:
    name = "claude"
    # Claude Code's own auth/config and the version manager of the toolchains (asdf).
    env_prefixes = ("ANTHROPIC_", "CLAUDE_CODE_", "ASDF_")

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def check(self) -> None:
        if shutil.which(self.settings.claude_bin) is None:
            raise AppError(
                f"CLI `{self.settings.claude_bin}` non trovata", code="agent_unavailable"
            )

    def prepare(self, job_id: int, hooks: InstalledHooks, worktree: Path) -> PreparedSession:
        return PreparedSession(
            job_id=job_id, hooks=hooks, session_dir=hooks.directory, extra_env={}
        )

    def command(self, prepared: PreparedSession, *, resume: str | None) -> list[str]:
        settings = self.settings
        command = [
            settings.claude_bin,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "bypassPermissions",
            "--setting-sources",
            "project",
            "--max-turns",
            str(settings.max_turns),
            "--settings",
            str(prepared.hooks.settings_path),
        ]
        if settings.claude_model:
            command += ["--model", settings.claude_model]
        if resume:
            command += ["--resume", resume]
        return command

    def env(self, prepared: PreparedSession, *, hooks_path: Path | None) -> dict[str, str]:
        env = agent_env(prefixes=self.env_prefixes, hooks_path=hooks_path)
        env.update(prepared.extra_env)
        return env

    def parse_line(self, line: str) -> dict[str, Any] | None:
        line = line.strip()
        if not line:
            return None
        try:
            value = json.loads(line)
        except ValueError:
            value = None
        if not isinstance(value, dict):
            # Not stream-json (e.g. a CLI warning): kept as plain text.
            return {"type": "raw", "text": line[:MAX_STRING_CHARS]}
        return value

    def update_stats(self, stats: SessionStats, message: dict[str, Any]) -> None:
        kind = message.get("type")
        session_id = message.get("session_id")
        if isinstance(session_id, str) and session_id:
            stats.session_id = session_id
        if kind == "system" and message.get("subtype") == "init":
            model = message.get("model")
            stats.model = model if isinstance(model, str) else stats.model
        elif kind == "result":
            stats.result_subtype = str(message.get("subtype") or "unknown")
            stats.is_error = bool(message.get("is_error"))
            result = message.get("result")
            stats.result_text = result[:MAX_STRING_CHARS] if isinstance(result, str) else None
            stats.num_turns = _int(message.get("num_turns"))
            cost = message.get("total_cost_usd")
            stats.cost_usd = float(cost) if isinstance(cost, int | float) else None
            usage = message.get("usage")
            if isinstance(usage, dict):
                stats.tokens_in = _int(usage.get("input_tokens"))
                stats.tokens_out = _int(usage.get("output_tokens"))
                cache = [
                    _int(usage.get("cache_read_input_tokens")),
                    _int(usage.get("cache_creation_input_tokens")),
                ]
                stats.tokens_cache = sum(c for c in cache if c is not None) if any(cache) else None

    def should_store(self, message: dict[str, Any]) -> bool:
        return True

    def session_ref(self, prepared: PreparedSession, stats: SessionStats) -> str | None:
        return stats.session_id

    def process_marker(self) -> str:
        return Path(self.settings.claude_bin).name

    def co_author_trailer(self) -> str | None:
        return None

    def refuse_reason(self, worktree: Path) -> str | None:
        return None
