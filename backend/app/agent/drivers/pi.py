"""The `pi --mode json` driver, with MaRa's extension as the policy boundary.

Pi runs with `--no-builtin-tools` and no `--tools`: the seven tools are registered by the
extension (`pi_extension/mara.ts`), which asks /hooks/pre-tool-use before every call, and they
are the only active ones. (`--tools` would defeat the flag: Pi 0.73.1's SDK then activates the
named built-ins itself, without the policy.) If the extension does not load, the agent has no
tools at all (fail closed).

Per job:
- `run/jobs/<id>/pi-agent/` (PI_CODING_AGENT_DIR): models.json, settings.json and auth.json,
  removed with the hook scripts at the end of every session;
- `run/sessions/<id>/`: Pi's session JSONL, kept between a session and its retry
  (`--session <file>`), removed when the job reaches a final state.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
from pathlib import Path
from typing import Any

from app.agent.drivers.base import PreparedSession, SessionStats, agent_session_dir
from app.agent.drivers.pi_config import pi_env_names, write_agent_dir
from app.agent.drivers.pi_stream import parse_pi_line, should_store_pi, update_pi_stats
from app.agent.env import agent_env
from app.config import Settings
from app.errors import AppError
from app.hooks.installer import TOKEN_HEADER_FILE, InstalledHooks

# Checked at startup; bumped by hand after verifying the extension API on the new version.
PI_SUPPORTED_VERSION = "0.73.1"
EXTENSION_PATH = Path(__file__).resolve().parent.parent / "pi_extension" / "mara.ts"
# Files of a repo's `.pi/` that change what Pi runs or its system prompt.
PI_REPO_CONFIG = (".pi/settings.json", ".pi/SYSTEM.md", ".pi/APPEND_SYSTEM.md")
_VERSION = re.compile(r"\d+\.\d+\.\d+\S*")


def _no_proxy(env: dict[str, str]) -> str:
    passed = [env.get("NO_PROXY", ""), env.get("no_proxy", "")]
    hosts = [h.strip() for value in passed for h in value.split(",") if h.strip()]
    for loopback in ("127.0.0.1", "localhost", "::1"):
        if loopback not in hosts:
            hosts.append(loopback)
    return ",".join(hosts)


def _unavailable(message: str) -> AppError:
    return AppError(message, code="agent_unavailable")


class PiDriver:
    """Stateless (rebuilt on every access): per-session state lives in PreparedSession."""

    name = "pi"
    # Version managers of the toolchains; the provider's key goes by explicit name.
    env_prefixes = ("ASDF_",)
    check_timeout_sec = 10.0

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def check(self) -> None:
        settings = self.settings
        if not settings.pi_model:
            raise _unavailable("driver Pi: PI_MODEL non configurato")
        if settings.pi_base_url and not settings.pi_provider:
            raise _unavailable("driver Pi: PI_BASE_URL richiede anche PI_PROVIDER")
        if settings.pi_api_key_env and not settings.pi_provider:
            raise _unavailable("driver Pi: PI_API_KEY_ENV richiede anche PI_PROVIDER")
        if settings.pi_api_key_env and settings.pi_api_key_env not in os.environ:
            raise _unavailable(
                f"driver Pi: la variabile {settings.pi_api_key_env} (PI_API_KEY_ENV) "
                "non è nell'ambiente del backend"
            )
        version = await self._version()
        if version != PI_SUPPORTED_VERSION:
            raise _unavailable(
                f"driver Pi: `{settings.pi_bin}` è alla versione {version}, "
                f"MaRa supporta la {PI_SUPPORTED_VERSION}"
            )

    async def _version(self) -> str:
        pi_bin = self.settings.pi_bin
        try:
            proc = await asyncio.create_subprocess_exec(
                pi_bin,
                "--version",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise _unavailable(f"driver Pi: CLI `{pi_bin}` non avviabile ({exc})") from exc
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), self.check_timeout_sec)
        except TimeoutError as exc:
            # The whole group: a child holding stdout would keep the pipe open.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            raise _unavailable(f"driver Pi: `{pi_bin} --version` non risponde") from exc
        found = _VERSION.search(stdout.decode(errors="replace"))
        if proc.returncode != 0 or found is None:
            raise _unavailable(f"driver Pi: `{pi_bin} --version` non riuscito")
        return found.group(0)

    def prepare(self, job_id: int, hooks: InstalledHooks, worktree: Path) -> PreparedSession:
        settings = self.settings
        session_dir = agent_session_dir(settings, job_id)
        session_dir.mkdir(parents=True, exist_ok=True)
        session_dir.parent.chmod(0o700)
        session_dir.chmod(0o700)
        # With the token's folder: removed at the end of every session, like the scripts.
        agent_dir = hooks.directory / "pi-agent"
        write_agent_dir(settings, agent_dir)
        return PreparedSession(
            job_id=job_id,
            hooks=hooks,
            session_dir=session_dir,
            extra_env={
                "PI_CODING_AGENT_DIR": str(agent_dir),
                "PI_OFFLINE": "1",
                "PI_TELEMETRY": "0",
                "PI_SKIP_VERSION_CHECK": "1",
                "MARA_HOOK_URL": settings.hooks_url,
                "MARA_HOOK_TOKEN_FILE": str(hooks.directory / TOKEN_HEADER_FILE),
                "MARA_HOOK_TIMEOUT_MS": str(settings.hook_timeout_sec * 1000),
                "MARA_MAX_TURNS": str(settings.max_turns),
            },
        )

    def command(self, prepared: PreparedSession, *, resume: str | None) -> list[str]:
        settings = self.settings
        command = [
            settings.pi_bin,
            "--mode",
            "json",
            "--no-extensions",
            "-e",
            str(EXTENSION_PATH),
            "--no-builtin-tools",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
        ]
        if settings.pi_provider:
            command += ["--provider", settings.pi_provider]
        command += ["--model", settings.pi_model]
        if settings.pi_thinking:
            command += ["--thinking", settings.pi_thinking]
        if resume:
            command += ["--session", resume]
        else:
            command += ["--session-dir", str(prepared.session_dir)]
        return command

    def env(self, prepared: PreparedSession, *, hooks_path: Path | None) -> dict[str, str]:
        env = agent_env(
            prefixes=self.env_prefixes,
            extra_names=pi_env_names(self.settings),
            hooks_path=hooks_path,
        )
        env.update(prepared.extra_env)
        # Pi installs a global proxy-aware fetch: the extension's calls to MaRa must stay local.
        env["NO_PROXY"] = env["no_proxy"] = _no_proxy(env)
        return env

    def parse_line(self, line: str) -> dict[str, Any] | None:
        return parse_pi_line(line)

    def update_stats(self, stats: SessionStats, message: dict[str, Any]) -> None:
        update_pi_stats(stats, message, max_turns=self.settings.max_turns)

    def should_store(self, message: dict[str, Any]) -> bool:
        return should_store_pi(message)

    def session_ref(self, prepared: PreparedSession, stats: SessionStats) -> str | None:
        """The session JSONL (what `--session` resumes); None if Pi never wrote one."""
        try:
            files = [p for p in prepared.session_dir.glob("*.jsonl") if p.is_file()]
        except OSError:
            return None
        if not files:
            return None
        return str(max(files, key=lambda p: p.stat().st_mtime))

    def process_marker(self) -> str:
        # `pi` is a node script: its command line is `node …/pi …`, the extension path is ours.
        return "pi_extension/mara.ts"

    def co_author_trailer(self) -> str | None:
        return f"Co-Authored-By: {self.settings.pi_model} via Pi <noreply@mara.local>"

    def refuse_reason(self, worktree: Path) -> str | None:
        found = [name for name in PI_REPO_CONFIG if os.path.lexists(worktree / name)]
        if not found:
            return None
        return (
            f"il repo configura Pi in `.pi/` ({', '.join(found)}): "
            "con il driver Pi non è supportato"
        )
