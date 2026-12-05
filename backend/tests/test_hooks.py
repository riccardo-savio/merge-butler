"""Hook endpoints, token handling and the real bash scripts against a live test server."""

from __future__ import annotations

import asyncio
import json
import socket
import stat
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.hooks import stop_signals
from app.config import Settings
from app.db.base import utcnow
from app.db.models import HookDecisionRecord, HookToken, Job, JobEvent, JobStatus, Repo
from app.db.session import get_db_session
from app.hooks.installer import (
    HooksUnreachableError,
    install_hooks,
    uninstall_hooks,
    verify_hooks,
)
from app.main import create_app


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    path = tmp_path / "projects" / "app" / ".worktrees" / "mr-7-1"
    path.mkdir(parents=True)
    return path


async def make_job(
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    status: str = JobStatus.RUNNING,
    denied: list[str] | None = None,
) -> int:
    async with sessionmaker() as db:
        repo = Repo(
            path_with_namespace="team/app",
            gitlab_project_id=1,
            local_path=str(worktree.parent.parent),
            denied_paths_json=json.dumps(denied or []),
        )
        db.add(repo)
        await db.flush()
        job = Job(
            repo_id=repo.id,
            status=status,
            worktree_path=str(worktree),
            kinds_json='["ci_failed"]',
        )
        db.add(job)
        await db.commit()
        return job.id


def hook_settings(tmp_path: Path, base_url: str = "http://127.0.0.1:9") -> Settings:
    return Settings(
        gitlab_url="https://gitlab.test",
        gitlab_token="test-token",
        run_dir=str(tmp_path / "run"),
        hooks_base_url=base_url,
        hook_timeout_sec=5,
    )


def token_of(installed_dir: Path) -> str:
    return (installed_dir / "token.header").read_text().split(": ", 1)[1].strip()


# --- API (in-process) -----------------------------------------------------------------


async def test_pre_tool_use_decides_and_audits(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree, denied=["migrations/"])
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    headers = {"X-Hook-Token": token_of(installed.directory)}

    def call(tool: str, tool_input: dict[str, Any]) -> Any:
        body = {"tool_name": tool, "tool_input": tool_input, "cwd": str(worktree)}
        return client.post("/hooks/pre-tool-use", json=body, headers=headers)

    push = (await call("Bash", {"command": "git push"})).json()
    test = (await call("Bash", {"command": "uv run pytest"})).json()
    denied = (await call("Write", {"file_path": "migrations/1.sql", "content": "x"})).json()

    assert push["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "continue" not in push  # a block never stops the session
    assert test["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    async with sessionmaker() as db:
        rows = (await db.scalars(select(HookDecisionRecord).order_by(HookDecisionRecord.id))).all()
    assert [(r.tool_name, r.decision) for r in rows] == [
        ("Bash", "block"),
        ("Bash", "approve"),
        ("Write", "block"),
    ]


async def test_job_not_running_blocks_everything_but_the_healthcheck(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree, status=JobStatus.CANCELLED)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    headers = {"X-Hook-Token": token_of(installed.directory)}

    read = await client.post(
        "/hooks/pre-tool-use",
        json={"tool_name": "Read", "tool_input": {"file_path": "README.md"}},
        headers=headers,
    )
    probe = await client.post(
        "/hooks/pre-tool-use", json={"tool_name": "__mr_autofix_healthcheck__"}, headers=headers
    )

    assert read.json()["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "cancelled" in read.json()["hookSpecificOutput"]["permissionDecisionReason"]
    assert probe.json()["hookSpecificOutput"]["permissionDecision"] == "allow"


async def test_pi_driver_calls_are_normalized(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    headers = {"X-Hook-Token": token_of(installed.directory)}

    async def call(tool: str, tool_input: dict[str, Any]) -> Any:
        body = {"driver": "pi", "tool_name": tool, "tool_input": tool_input, "cwd": str(worktree)}
        resp = await client.post("/hooks/pre-tool-use", json=body, headers=headers)
        return resp.json()["hookSpecificOutput"]["permissionDecision"]

    assert await call("bash", {"command": "git push"}) == "deny"
    assert await call("write", {"path": "/etc/x", "content": "x"}) == "deny"
    assert await call("read", {"path": "README.md"}) == "allow"
    async with sessionmaker() as db:
        rows = (await db.scalars(select(HookDecisionRecord).order_by(HookDecisionRecord.id))).all()
    assert [r.tool_name for r in rows] == ["bash", "write", "read"]


@pytest.mark.parametrize("token", [None, "wrong"])
async def test_missing_or_unknown_token(client: AsyncClient, token: str | None) -> None:
    headers = {"X-Hook-Token": token} if token else {}
    resp = await client.post("/hooks/pre-tool-use", json={"tool_name": "Bash"}, headers=headers)
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "hook_token_invalid"


async def test_expired_and_revoked_tokens(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    settings = hook_settings(tmp_path)
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, settings)
    token = token_of(installed.directory)
    async with sessionmaker() as db:
        row = await db.scalar(select(HookToken))
        assert row is not None and token not in row.token_hash  # only the hash is stored
        row.expires_at = utcnow() - timedelta(minutes=1)
        await db.commit()

    expired = await client.post("/hooks/stop", json={}, headers={"X-Hook-Token": token})
    assert expired.status_code == 401

    async with sessionmaker() as db:
        reinstalled = await install_hooks(db, job_id, settings)
    new_token = token_of(reinstalled.directory)
    # Reinstalling revokes the previous token...
    old = await client.post("/hooks/stop", json={}, headers={"X-Hook-Token": token})
    assert old.status_code == 401
    # ...and uninstalling (job closed) revokes the current one.
    async with sessionmaker() as db:
        await uninstall_hooks(db, job_id, settings)
    revoked = await client.post("/hooks/stop", json={}, headers={"X-Hook-Token": new_token})
    assert revoked.status_code == 401
    assert not reinstalled.directory.exists()


async def test_hooks_refuse_non_local_clients(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app()

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as db:
            yield db

    app.dependency_overrides[get_db_session] = session
    transport = ASGITransport(app=app, client=("10.1.2.3", 5555))
    async with AsyncClient(transport=transport, base_url="http://test") as remote:
        hooks = await remote.post("/hooks/pre-tool-use", json={})
        health = await remote.get("/health")
    assert hooks.status_code == 403
    assert health.status_code == 200  # only /hooks/* is local-only


async def test_post_tool_use_and_stop_are_recorded(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    headers = {"X-Hook-Token": token_of(installed.directory)}

    await client.post(
        "/hooks/post-tool-use",
        json={"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": "x" * 9000},
        headers=headers,
    )
    await client.post("/hooks/stop", json={"stop_hook_active": False}, headers=headers)

    async with sessionmaker() as db:
        events = (await db.scalars(select(JobEvent).order_by(JobEvent.id))).all()
    assert [e.type for e in events] == ["post_tool_use", "hook_stop"]
    assert "troncato" in events[0].payload_json
    assert stop_signals[job_id].is_set()


# --- real scripts against a live server ---------------------------------------------------


async def run_script(script: Path, payload: dict[str, Any], cwd: Path) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        cwd=str(cwd),
    )
    stdout, _ = await proc.communicate(json.dumps(payload).encode())
    assert proc.returncode == 0
    return json.loads(stdout)


async def test_real_scripts_against_live_server(
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path, live_url))

    mode = stat.S_IMODE(installed.directory.stat().st_mode)
    assert mode == 0o700
    assert stat.S_IMODE((installed.directory / "token.header").stat().st_mode) == 0o600
    settings_json = json.loads(installed.settings_path.read_text())
    assert settings_json["disableAllHooks"] is False
    assert set(settings_json["hooks"]) == {"PreToolUse", "PostToolUse", "Stop"}
    assert token_of(installed.directory) not in installed.pre_tool_use.read_text()

    await verify_hooks(installed, worktree)

    big = {
        "tool_name": "Write",
        "tool_input": {"file_path": "src/big.py", "content": "x" * 300_000},
    }
    blocked = await run_script(
        installed.pre_tool_use,
        {"tool_name": "Bash", "tool_input": {"command": "git push --force"}, "cwd": str(worktree)},
        worktree,
    )
    allowed = await run_script(installed.pre_tool_use, {**big, "cwd": str(worktree)}, worktree)

    assert blocked["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "push" in blocked["hookSpecificOutput"]["permissionDecisionReason"]
    assert allowed["hookSpecificOutput"]["permissionDecision"] == "allow"

    # Fire-and-forget scripts reach the server and always exit 0.
    for script in ("post_tool_use.sh", "stop.sh"):
        proc = await asyncio.create_subprocess_exec(
            str(installed.directory / script), stdin=asyncio.subprocess.PIPE
        )
        await proc.communicate(b'{"tool_name": "Bash"}')
        assert proc.returncode == 0
    async with sessionmaker() as db:
        types = [e.type for e in (await db.scalars(select(JobEvent))).all()]
    assert types == ["post_tool_use", "hook_stop"]


async def test_scripts_fail_closed_when_the_orchestrator_is_down(
    sessionmaker: async_sessionmaker[AsyncSession], worktree: Path, tmp_path: Path
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    dead_port = sock.getsockname()[1]
    sock.close()  # nothing listens there
    async with sessionmaker() as db:
        installed = await install_hooks(
            db, job_id, hook_settings(tmp_path, f"http://127.0.0.1:{dead_port}")
        )

    output = await run_script(
        installed.pre_tool_use, {"tool_name": "Read", "tool_input": {}}, worktree
    )

    assert output["continue"] is False
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    with pytest.raises(HooksUnreachableError):
        await verify_hooks(installed, worktree)


async def test_health_check_fails_with_a_revoked_token(
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    settings = hook_settings(tmp_path, live_url)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, settings)
        await db.execute(HookToken.__table__.delete())
        await db.commit()

    with pytest.raises(HooksUnreachableError):
        await verify_hooks(installed, worktree)


async def test_pi_health_check_posts_with_the_token_file(
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    """Pi does not use the scripts: the probe goes straight to the API, token from the file."""
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path, live_url))
    (installed.pre_tool_use).unlink()

    await verify_hooks(installed, worktree, driver="pi")

    async with sessionmaker() as db:
        await db.execute(HookToken.__table__.delete())
        await db.commit()
    with pytest.raises(HooksUnreachableError, match="health check"):
        await verify_hooks(installed, worktree, driver="pi")


async def test_pi_health_check_ignores_the_environment_proxy(
    live_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corporate HTTP(S)_PROXY must not catch the probe to MaRa's own loopback."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path, live_url))

    await verify_hooks(installed, worktree, driver="pi")


async def test_pi_health_check_fails_when_the_orchestrator_is_down(
    sessionmaker: async_sessionmaker[AsyncSession], worktree: Path, tmp_path: Path
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    with pytest.raises(HooksUnreachableError, match="health check"):
        await verify_hooks(installed, worktree, driver="pi")


async def test_live_health_endpoint(live_url: str) -> None:
    async with httpx.AsyncClient() as http:
        assert (await http.get(f"{live_url}/hooks/health")).json() == {"status": "ok"}


async def test_driver_defaults_to_the_job_driver(
    client: AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    worktree: Path,
    tmp_path: Path,
) -> None:
    job_id = await make_job(sessionmaker, worktree)
    async with sessionmaker() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.driver = "pi"
        await db.commit()
        installed = await install_hooks(db, job_id, hook_settings(tmp_path))
    headers = {"X-Hook-Token": token_of(installed.directory)}
    body = {
        "tool_name": "bash",
        "tool_input": {"command": "git push origin HEAD"},
        "cwd": str(worktree),
    }
    resp = await client.post("/hooks/pre-tool-use", json=body, headers=headers)
    assert resp.json()["hookSpecificOutput"]["permissionDecision"] == "deny"
