"""Spawning an agent CLI for one job (F5): argument list, explicit environment, timeout.

The prompt goes through stdin (no length limit, not visible in `ps`). The
process runs in its own process group so a timeout or a cancel kills the
whole tree (tests, linters started by the agent).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.agent.drivers.base import SessionStats

STREAM_LIMIT_BYTES = 32 * 1024 * 1024
STDERR_TAIL_BYTES = 8 * 1024
KILL_GRACE_SEC = 5.0


@dataclass(slots=True)
class SessionRun:
    stats: SessionStats = field(default_factory=SessionStats)
    exit_code: int | None = None
    timed_out: bool = False
    cancelled: bool = False
    stderr_tail: str = ""
    error: str | None = None


OnMessage = Callable[[dict[str, Any]], Awaitable[None]]
OnStart = Callable[[int], Awaitable[None]]
ParseLine = Callable[[str], dict[str, Any] | None]
UpdateStats = Callable[[SessionStats, dict[str, Any]], None]


class AgentProcess:
    """One running session; `cancel()` may be called from another task."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._cancelled = False

    def _killpg(self, sig: int) -> None:
        if self._proc is None or self._proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._proc.pid, sig)

    async def _terminate(self) -> None:
        self._killpg(signal.SIGTERM)
        if self._proc is None:
            return
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=KILL_GRACE_SEC)
        except TimeoutError:
            self._killpg(signal.SIGKILL)
            await self._proc.wait()

    async def cancel(self) -> None:
        self._cancelled = True
        await self._terminate()

    async def run(
        self,
        command: list[str],
        *,
        prompt: str,
        cwd: Path,
        env: dict[str, str],
        timeout_sec: float,
        parse_line: ParseLine,
        update_stats: UpdateStats,
        on_message: OnMessage,
        on_start: OnStart | None = None,
    ) -> SessionRun:
        run = SessionRun()
        if self._cancelled:
            run.cancelled = True
            return run
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd),
                env=env,
                start_new_session=True,
                limit=STREAM_LIMIT_BYTES,
            )
        except OSError as exc:
            run.error = f"avvio di {command[0]} non riuscito: {exc}"
            return run
        proc = self._proc
        if on_start is not None:
            await on_start(proc.pid)
        stderr_task = asyncio.create_task(self._read_stderr(proc, run))

        async def feed_and_read() -> None:
            assert proc.stdin is not None and proc.stdout is not None
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(prompt.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()
            while True:
                try:
                    raw = await proc.stdout.readline()
                except ValueError:  # a line over the stream limit: skip it
                    continue
                if not raw:
                    break
                message = parse_line(raw.decode("utf-8", errors="replace"))
                if message is None:
                    continue
                update_stats(run.stats, message)
                await on_message(message)
            await proc.wait()

        try:
            await asyncio.wait_for(feed_and_read(), timeout=timeout_sec)
        except TimeoutError:
            run.timed_out = True
            await self._terminate()
        except BaseException:
            # CancelledError, or a failure in update_stats/on_message (a DB error): never
            # leave the agent running behind a dead read loop.
            await self._terminate()
            raise
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(stderr_task, timeout=KILL_GRACE_SEC)
        run.exit_code = proc.returncode
        run.cancelled = self._cancelled
        return run

    @staticmethod
    async def _read_stderr(proc: asyncio.subprocess.Process, run: SessionRun) -> None:
        assert proc.stderr is not None
        tail = b""
        while chunk := await proc.stderr.read(4096):
            tail = (tail + chunk)[-STDERR_TAIL_BYTES:]
        run.stderr_tail = tail.decode("utf-8", errors="replace").strip()
