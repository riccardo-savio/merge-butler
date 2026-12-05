"""Running `git` as a subprocess: argument lists only, explicit environment."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_SEC = 10.0
NETWORK_TIMEOUT_SEC = 120.0
TIMEOUT_EXIT_CODE = 124

# Whitelist: the backend's own environment (incl. GITLAB_TOKEN) never reaches git.
_PASSTHROUGH_ENV = ("PATH", "HOME", "LANG", "USER", "SSH_AUTH_SOCK")


def git_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in _PASSTHROUGH_ENV if key in os.environ}
    # Never wait for a password or a host-key confirmation: fail instead.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


@dataclass(frozen=True, slots=True)
class GitResult:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


async def run_git(repo: Path, *args: str, time_limit: float = DEFAULT_TIMEOUT_SEC) -> GitResult:
    """`git -C <repo> <args>`; a timeout kills the process and yields exit code 124."""
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repo),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=git_env(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=time_limit)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return GitResult(TIMEOUT_EXIT_CODE, "", f"git {' '.join(args[:2])} timed out")
    return GitResult(
        proc.returncode or 0,
        stdout.decode(errors="replace").strip(),
        stderr.decode(errors="replace").strip(),
    )
