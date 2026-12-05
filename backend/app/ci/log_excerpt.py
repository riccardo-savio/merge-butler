"""CI trace cleaning and excerpt (F3.4).

Keeps the last 400 lines plus the lines matching error patterns among the
2000 before them, with a hard limit of 60 KB per job. The result is
untrusted input: it only ever reaches a prompt inside `<untrusted_input>`.
"""

from __future__ import annotations

import re

TAIL_LINES = 400
SCAN_LINES = 2000
MAX_EXCERPT_BYTES = 60 * 1024
# Only this much of a (possibly huge) trace is ever kept in memory.
MAX_TRACE_BYTES = 2 * 1024 * 1024

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
# GitLab collapsible sections: "section_start:1697040000:step_script[collapsed=true]\r".
_SECTION_RE = re.compile(r"section_(?:start|end):\d+:[A-Za-z0-9_.\-]+(?:\[[^\]]*\])?\r?")
_ERROR_RE = re.compile(r"(?i:error)|FAILED|Traceback|panic:|(?i:exit code)")
_GAP = "[... {n} righe omesse ...]"


def clean_trace(raw: str) -> list[str]:
    """Strip ANSI codes and section markers; resolve `\\r` overwrites (progress bars)."""
    text = _SECTION_RE.sub("", _ANSI_RE.sub("", raw))
    lines: list[str] = []
    for line in text.split("\n"):
        if "\r" in line:
            # A carriage return redraws the line: keep what was shown last.
            parts = [part for part in line.split("\r") if part.strip()]
            line = parts[-1] if parts else ""
        lines.append(line.rstrip())
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _fit(lines: list[str], budget: int, *, keep_end: bool) -> list[str]:
    """Drop lines from the start (keep_end) or the end until they fit in `budget` bytes."""
    kept: list[str] = []
    size = 0
    for line in reversed(lines) if keep_end else lines:
        cost = len(line.encode()) + 1
        if size + cost > budget:
            break
        kept.append(line)
        size += cost
    return list(reversed(kept)) if keep_end else kept


def log_excerpt(raw: str) -> str:
    lines = clean_trace(raw)
    tail = lines[-TAIL_LINES:]
    scan_start = max(0, len(lines) - TAIL_LINES - SCAN_LINES)
    scanned = lines[scan_start : len(lines) - len(tail)]
    matches = [line for line in scanned if _ERROR_RE.search(line)]

    # The tail matters most: it gets the budget first, matches get the rest.
    tail = _fit(tail, MAX_EXCERPT_BYTES, keep_end=True)
    remaining = MAX_EXCERPT_BYTES - sum(len(line.encode()) + 1 for line in tail) - 200
    matches = _fit(matches, max(0, remaining), keep_end=False)

    parts: list[str] = []
    omitted_before = len(lines) - len(tail)
    if matches:
        parts.append(f"[righe con errori tra le {len(scanned)} precedenti la coda]")
        parts.extend(matches)
    if omitted_before:
        parts.append(_GAP.format(n=omitted_before))
    parts.extend(tail)
    return "\n".join(parts)
