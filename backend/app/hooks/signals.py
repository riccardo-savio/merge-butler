"""In-process signals from the hook endpoints to the orchestrator."""

from __future__ import annotations

import asyncio

# job_id -> set when the session's Stop hook fires.
stop_signals: dict[int, asyncio.Event] = {}
