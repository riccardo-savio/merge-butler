"""macOS desktop notifications (F9): only for needs_human and for pushes.

The text may contain MR titles (external input): it is passed to osascript as
argv, never interpolated into the AppleScript source.
"""

from __future__ import annotations

import asyncio
import sys

from loguru import logger

from app.config import Settings

_SCRIPT = (
    "on run argv",
    "display notification (item 1 of argv) with title (item 2 of argv)",
    "end run",
)
MAX_CHARS = 200


async def notify(settings: Settings, title: str, message: str) -> None:
    if not settings.desktop_notifications or sys.platform != "darwin":
        return
    args = [arg for line in _SCRIPT for arg in ("-e", line)]
    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript",
            *args,
            message[:MAX_CHARS],
            title[:MAX_CHARS],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=10)
    except (OSError, TimeoutError) as exc:
        logger.warning("Desktop notification failed: {e}", e=exc)
