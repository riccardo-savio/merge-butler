"""Verification of the agent's work before any push (F7.2-4).

Deterministic and independent of what the agent declares:
- every commit descends from the head the job started from, no merge commits
  (except in the conflict flow);
- no changed file is `.gitlab-ci.yml`, agent configuration or a repo `denied_paths`;
- diff guard: MAX_DIFF_LINES / MAX_FILES;
- the repo's test command is run again by the orchestrator.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.agent.env import agent_env
from app.git_ops.inspect import CommitInfo
from app.git_ops.runner import run_git
from app.hooks.policy import is_agent_config, matches_pattern

CI_CONFIG_NAME = ".gitlab-ci.yml"
# The only needs_human reason a human may override from the dashboard (F7.3).
DIFF_GUARD_REASON = "diff oltre i limiti"
TEST_OUTPUT_TAIL_CHARS = 20_000
KILL_GRACE_SEC = 5.0


def forbidden_changes(paths: list[str], denied: list[str]) -> list[str]:
    """Changed paths the agent was never allowed to touch."""
    found = []
    for path in paths:
        if (
            PurePosixPath(path).name == CI_CONFIG_NAME
            or is_agent_config(path)
            or any(matches_pattern(path, pattern) for pattern in denied)
        ):
            found.append(path)
    return found


async def descends_from(worktree: Path, base: str) -> bool:
    result = await run_git(worktree, "merge-base", "--is-ancestor", base, "HEAD")
    return result.ok


def review(
    commits: list[CommitInfo],
    paths: list[str],
    diff_lines: int,
    *,
    descends: bool,
    denied: list[str],
    allow_merge: bool,
    max_lines: int,
    max_files: int,
) -> str | None:
    """Why the work cannot be published (-> needs_human); None when it passes."""
    if not commits:
        return "nessun commit da pubblicare"
    if not descends:
        return "i commit non discendono dall'head da cui è partito il job"
    merges = [c.sha[:12] for c in commits if c.is_merge]
    if merges and not allow_merge:
        return f"merge commit non ammessi: {', '.join(merges)}"
    forbidden = forbidden_changes(paths, denied)
    if forbidden:
        return f"file che l'agente non può modificare: {', '.join(forbidden[:10])}"
    if diff_lines > max_lines or len(paths) > max_files:
        return (
            f"{DIFF_GUARD_REASON}: {diff_lines} righe in {len(paths)} file "
            f"(max {max_lines} righe, {max_files} file)"
        )
    return None


@dataclass(frozen=True, slots=True)
class TestRun:
    command: str
    passed: bool
    exit_code: int | None
    output: str
    timed_out: bool = False


async def run_test_command(
    command: str,
    worktree: Path,
    timeout_sec: float,
    env_prefixes: tuple[str, ...],
) -> TestRun:
    """The repo's test command, configured by the user (or read from its CLAUDE.md).

    It is a shell command line by nature (`cd x && make test`), hence bash -c;
    it never contains external input. It runs code the agent wrote, so it gets
    the agent's environment: no GitLab token, no way to push.
    """
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash",
        "-c",
        command,
        cwd=str(worktree),
        env=agent_env(prefixes=env_prefixes),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except TimeoutError:
        timed_out = True
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        stdout, _ = await proc.communicate()
    output = stdout.decode("utf-8", errors="replace")[-TEST_OUTPUT_TAIL_CHARS:]
    return TestRun(
        command=command,
        passed=not timed_out and proc.returncode == 0,
        exit_code=proc.returncode,
        output=output,
        timed_out=timed_out,
    )
