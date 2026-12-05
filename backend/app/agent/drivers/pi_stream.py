"""Parser for `pi --mode json`: one JSON event per line, folded into `SessionStats`.

Token and cost totals are summed over assistant `message_end` events only (not
`message_update` nor `turn_end`, which repeat the same message). When no assistant
message carries `usage` (e.g. a vLLM without accounting) they stay None, not 0.
"""

from __future__ import annotations

import json
from typing import Any

from app.agent.drivers.base import MAX_STRING_CHARS, SessionStats

# High-volume events (token deltas) that never become job events.
_NOT_STORED = frozenset({"message_update", "tool_execution_update"})


def parse_pi_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line:
        return None
    try:
        value = json.loads(line)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        # Not a Pi event (e.g. a CLI warning): kept as plain text.
        return {"type": "raw", "text": line[:MAX_STRING_CHARS]}
    return value


def should_store_pi(message: dict[str, Any]) -> bool:
    return message.get("type") not in _NOT_STORED


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _text_of(message: dict[str, Any]) -> str | None:
    content = message.get("content")
    if isinstance(content, str):
        return content[:MAX_STRING_CHARS]
    if not isinstance(content, list):
        return None
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return "\n".join(parts)[:MAX_STRING_CHARS] if parts else None


def _add_usage(stats: SessionStats, usage: Any) -> None:
    if not isinstance(usage, dict):
        return
    tokens_in, tokens_out = _int(usage.get("input")), _int(usage.get("output"))
    if tokens_in is not None:
        stats.tokens_in = (stats.tokens_in or 0) + tokens_in
    if tokens_out is not None:
        stats.tokens_out = (stats.tokens_out or 0) + tokens_out
    cache = [
        c for c in (_int(usage.get("cacheRead")), _int(usage.get("cacheWrite"))) if c is not None
    ]
    if cache:
        stats.tokens_cache = (stats.tokens_cache or 0) + sum(cache)
    cost = usage.get("cost")
    total = cost.get("total") if isinstance(cost, dict) else None
    if isinstance(total, int | float) and not isinstance(total, bool):
        stats.cost_usd = (stats.cost_usd or 0.0) + float(total)


def _last_assistant(messages: Any) -> dict[str, Any] | None:
    if not isinstance(messages, list):
        return None
    for item in reversed(messages):
        if isinstance(item, dict) and item.get("role") == "assistant":
            return item
    return None


def update_pi_stats(stats: SessionStats, message: dict[str, Any], *, max_turns: int) -> None:
    kind = message.get("type")
    if kind == "session":
        session_id = message.get("id")
        if isinstance(session_id, str) and session_id:
            stats.session_id = session_id
    elif kind == "turn_end":
        stats.num_turns = (stats.num_turns or 0) + 1
    elif kind == "message_end":
        msg = message.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return
        model = msg.get("model")
        if stats.model is None and isinstance(model, str):
            stats.model = model
        text = _text_of(msg)
        if text is not None:
            stats.result_text = text
        _add_usage(stats, msg.get("usage"))
    elif kind == "agent_end":
        last = _last_assistant(message.get("messages"))
        stop = last.get("stopReason") if last else None
        if stop == "stop":
            stats.result_subtype, stats.is_error = "success", False
        elif stop == "aborted" and (stats.num_turns or 0) >= max_turns:
            stats.result_subtype, stats.is_error = "error_max_turns", True
        else:
            stats.result_subtype, stats.is_error = "error", True
            error = last.get("errorMessage") if last else None
            if isinstance(error, str) and error:
                stats.result_text = error[:MAX_STRING_CHARS]
