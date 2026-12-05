"""The structured output of a session: `<worktree>/.mr-autofix/result.json` (F5).

Written by the agent, so it is untrusted: read without following symlinks,
size-capped and validated. Missing or invalid -> the job fails.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.git_ops.worktree import AGENT_DIR

RESULT_FILE = "result.json"
MAX_RESULT_BYTES = 256 * 1024


class Outcome(StrEnum):
    FIXED = "fixed"
    PARTIALLY_FIXED = "partially_fixed"
    NOT_FIXABLE = "not_fixable"
    NEEDS_HUMAN = "needs_human"
    # CI only: transient failure outside the code, the orchestrator retries the jobs (F3.3).
    RETRY_CI = "retry_ci"


class TestsReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    command: str | None = Field(default=None, max_length=2000)
    passed: bool | None = None
    output_tail: str | None = Field(default=None, max_length=20_000)


class ThreadReply(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    discussion_id: str = Field(max_length=64)
    thread_class: str = Field(alias="class", max_length=32)
    reply_markdown: str | None = Field(default=None, max_length=20_000)
    commits: list[str] = Field(default_factory=list, max_length=50)


class SessionResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    outcome: Outcome
    summary: str = Field(max_length=4000)
    commits: list[str] = Field(default_factory=list, max_length=50)
    tests: TestsReport | None = None
    threads: list[ThreadReply] = Field(default_factory=list, max_length=100)


class ResultError(Exception):
    pass


def result_path(worktree: Path) -> Path:
    return worktree / AGENT_DIR / RESULT_FILE


def _read_no_follow(path: Path) -> bytes:
    try:
        # O_NONBLOCK: a FIFO named result.json must not hang the orchestrator.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise ResultError(f"{AGENT_DIR}/{RESULT_FILE} assente") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ResultError(f"{AGENT_DIR}/{RESULT_FILE} è un link simbolico") from exc
        raise ResultError(f"{AGENT_DIR}/{RESULT_FILE} illeggibile: {exc}") from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ResultError(f"{AGENT_DIR}/{RESULT_FILE} non è un file regolare")
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_RESULT_BYTES + 1)
    if len(data) > MAX_RESULT_BYTES:
        raise ResultError(f"{AGENT_DIR}/{RESULT_FILE} supera {MAX_RESULT_BYTES} byte")
    return data


def read_result(worktree: Path) -> SessionResult:
    if (worktree / AGENT_DIR).is_symlink():
        raise ResultError(f"{AGENT_DIR} è un link simbolico")
    raw = _read_no_follow(result_path(worktree))
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ResultError(f"{RESULT_FILE} non è JSON valido: {exc}") from exc
    try:
        return SessionResult.model_validate(data)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()[:5]
        )
        raise ResultError(f"{RESULT_FILE} non valido: {errors}") from exc
