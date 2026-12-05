"""The Pi driver: command line, environment, per-job config, refusal, startup check."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from app.agent.drivers import get_driver
from app.agent.drivers.base import PreparedSession, SessionStats
from app.agent.drivers.pi import EXTENSION_PATH, PI_SUPPORTED_VERSION, PiDriver
from app.config import Settings
from app.errors import AppError
from app.hooks.installer import InstalledHooks
from tests.fake_pi import write_fake_pi


def pi_settings(tmp_path: Path, **extra: Any) -> Settings:
    values: dict[str, Any] = {
        "agent_driver": "pi",
        "run_dir": str(tmp_path / "run"),
        "hooks_base_url": "http://127.0.0.1:8123",
        "hook_timeout_sec": 7,
        "max_turns": 42,
        "pi_bin": "/opt/pi/bin/pi",
        "pi_provider": "local",
        "pi_model": "qwen-test",
        "pi_base_url": "http://llm.test/v1",
        "pi_api_key_env": "LLM_API_KEY",
        **extra,
    }
    return Settings(**values)


def installed_hooks(tmp_path: Path, job_id: int = 5) -> InstalledHooks:
    directory = tmp_path / "run" / "jobs" / str(job_id)
    directory.mkdir(parents=True)
    (directory / "token.header").write_text("X-Hook-Token: tok\n")
    return InstalledHooks(
        job_id=job_id,
        directory=directory,
        settings_path=directory / "settings.json",
        pre_tool_use=directory / "pre_tool_use.sh",
    )


def prepared(tmp_path: Path, **extra: Any) -> tuple[PiDriver, PreparedSession]:
    driver = PiDriver(pi_settings(tmp_path, **extra))
    hooks = installed_hooks(tmp_path)
    return driver, driver.prepare(5, hooks, tmp_path / "worktree")


def test_pi_is_the_default_driver() -> None:
    # The tests themselves always name their driver (conftest sets AGENT_DRIVER=claude).
    assert Settings.model_fields["agent_driver"].default == "pi"


def test_get_driver_builds_the_pi_driver(tmp_path: Path) -> None:
    assert isinstance(get_driver(pi_settings(tmp_path)), PiDriver)
    assert isinstance(get_driver(pi_settings(tmp_path, agent_driver="claude"), "pi"), PiDriver)
    assert PI_SUPPORTED_VERSION == "0.73.1"


def test_prepare_writes_the_job_config(tmp_path: Path) -> None:
    _, session = prepared(tmp_path)
    run = tmp_path / "run"
    assert session.session_dir == run / "sessions" / "5"
    assert stat.S_IMODE(session.session_dir.stat().st_mode) == 0o700
    agent_dir = run / "jobs" / "5" / "pi-agent"
    models = json.loads((agent_dir / "models.json").read_text())
    assert models["providers"]["local"]["apiKey"] == "LLM_API_KEY"
    assert (agent_dir / "settings.json").is_file()
    assert session.extra_env == {
        "PI_CODING_AGENT_DIR": str(agent_dir),
        "PI_OFFLINE": "1",
        "PI_TELEMETRY": "0",
        "PI_SKIP_VERSION_CHECK": "1",
        "MARA_HOOK_URL": "http://127.0.0.1:8123",
        "MARA_HOOK_TOKEN_FILE": str(run / "jobs" / "5" / "token.header"),
        "MARA_HOOK_TIMEOUT_MS": "7000",
        "MARA_MAX_TURNS": "42",
    }


def test_command_for_a_new_session_and_a_resume(tmp_path: Path) -> None:
    driver, session = prepared(tmp_path, pi_thinking="low")
    command = driver.command(session, resume=None)
    assert command[:3] == ["/opt/pi/bin/pi", "--mode", "json"]
    assert "--no-extensions" in command
    extension = Path(command[command.index("-e") + 1])
    assert extension.is_absolute() and extension == EXTENSION_PATH
    assert extension.is_file() and str(extension).endswith("pi_extension/mara.ts")
    assert "--no-builtin-tools" in command
    # `--tools` would re-activate Pi's own built-ins, without the extension's policy.
    assert "--tools" not in command
    for flag in ("--no-skills", "--no-prompt-templates", "--no-themes"):
        assert flag in command
    assert command[command.index("--provider") + 1] == "local"
    assert command[command.index("--model") + 1] == "qwen-test"
    assert command[command.index("--thinking") + 1] == "low"
    assert command[command.index("--session-dir") + 1] == str(session.session_dir)
    assert "--session" not in command

    resumed = driver.command(session, resume="/run/sessions/5/a.jsonl")
    assert resumed[resumed.index("--session") + 1] == "/run/sessions/5/a.jsonl"
    assert "--session-dir" not in resumed


def test_command_without_optional_flags(tmp_path: Path) -> None:
    driver, session = prepared(tmp_path, pi_base_url="", pi_provider="", pi_thinking="")
    command = driver.command(session, resume=None)
    assert "--provider" not in command
    assert "--thinking" not in command


def test_env_is_a_whitelist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        os,
        "environ",
        {
            "PATH": "/bin",
            "HOME": "/h",
            "GITLAB_TOKEN": "glpat",
            "ANTHROPIC_API_KEY": "sk-ant",
            "OPENAI_API_KEY": "sk-openai",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "LLM_API_KEY": "llm-key",
            "AWS_REGION": "eu-south-1",
            "GITLAB_AWS_X": "no",
            "PI_CODING_AGENT_DIR": "/h/.pi/agent",
            "ASDF_DIR": "/asdf",
        },
    )
    driver, session = prepared(tmp_path, pi_env_passthrough="AWS_REGION,GITLAB_AWS_X")
    env = driver.env(session, hooks_path=tmp_path / "no-hooks")
    assert env["LLM_API_KEY"] == "llm-key"
    assert env["AWS_REGION"] == "eu-south-1"
    assert env["ASDF_DIR"] == "/asdf"
    for fixed in ("PI_OFFLINE", "PI_TELEMETRY", "PI_SKIP_VERSION_CHECK"):
        assert env[fixed] == session.extra_env[fixed]
    # The per-job config dir, never the user's ~/.pi.
    assert env["PI_CODING_AGENT_DIR"] == session.extra_env["PI_CODING_AGENT_DIR"]
    for absent in (
        "GITLAB_TOKEN",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "CLAUDE_CODE_USE_BEDROCK",
        "GITLAB_AWS_X",
    ):
        assert absent not in env
    assert env["GIT_SSH_COMMAND"] == "false"
    assert str(tmp_path / "no-hooks") in env.values()
    assert driver.env_prefixes == ("ASDF_",)


def test_env_always_keeps_loopback_off_the_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        os,
        "environ",
        {"PATH": "/bin", "HTTPS_PROXY": "http://proxy:3128", "NO_PROXY": "corp.local, 10.0.0.0/8"},
    )
    driver, session = prepared(tmp_path, pi_env_passthrough="HTTPS_PROXY,NO_PROXY")
    env = driver.env(session, hooks_path=tmp_path / "no-hooks")
    assert env["NO_PROXY"] == env["no_proxy"] == "corp.local,10.0.0.0/8,127.0.0.1,localhost,::1"
    monkeypatch.setattr(os, "environ", {"PATH": "/bin"})
    env = driver.env(session, hooks_path=tmp_path / "no-hooks")
    assert env["NO_PROXY"] == env["no_proxy"] == "127.0.0.1,localhost,::1"


@pytest.mark.parametrize("name", [".pi/settings.json", ".pi/SYSTEM.md", ".pi/APPEND_SYSTEM.md"])
def test_refuses_a_repo_configuring_pi(tmp_path: Path, name: str) -> None:
    driver = PiDriver(pi_settings(tmp_path))
    assert driver.refuse_reason(tmp_path) is None
    (tmp_path / ".pi" / "extensions").mkdir(parents=True)
    assert driver.refuse_reason(tmp_path) is None
    (tmp_path / name).write_text("{}")
    reason = driver.refuse_reason(tmp_path) or ""
    assert "il repo configura Pi in `.pi/`" in reason
    assert name in reason


def test_driver_identity(tmp_path: Path) -> None:
    driver = PiDriver(pi_settings(tmp_path))
    assert driver.name == "pi"
    assert driver.process_marker() == "pi_extension/mara.ts"
    assert driver.co_author_trailer() == "Co-Authored-By: qwen-test via Pi <noreply@mara.local>"
    assert driver.should_store({"type": "message_update"}) is False
    assert driver.should_store({"type": "message_end"}) is True
    assert driver.parse_line('{"type": "agent_start"}') == {"type": "agent_start"}
    stats = SessionStats()
    driver.update_stats(stats, {"type": "turn_end"})
    assert stats.num_turns == 1


def test_session_ref_is_the_session_file(tmp_path: Path) -> None:
    driver, session = prepared(tmp_path)
    stats = SessionStats(session_id="0198")
    assert driver.session_ref(session, stats) is None
    older = session.session_dir / "a.jsonl"
    older.write_text("{}\n")
    os.utime(older, (1, 1))
    newer = session.session_dir / "b.jsonl"
    newer.write_text("{}\n")
    (session.session_dir / "c.txt").write_text("x")
    assert driver.session_ref(session, stats) == str(newer)


async def test_check_accepts_the_supported_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pi = write_fake_pi(tmp_path / "bin", {})
    monkeypatch.setenv("LLM_API_KEY", "k")
    await PiDriver(pi_settings(tmp_path, pi_bin=str(pi))).check()


@pytest.mark.parametrize(
    ("extra", "scenario", "message"),
    [
        ({}, {"version": "0.72.0"}, "0.72.0"),
        ({"pi_model": ""}, {}, "PI_MODEL"),
        ({"pi_provider": ""}, {}, "PI_PROVIDER"),
        ({"pi_api_key_env": "MISSING_KEY"}, {}, "MISSING_KEY"),
        ({"pi_base_url": "", "pi_provider": ""}, {}, "PI_PROVIDER"),
        ({"pi_bin": "/nonexistent/pi"}, {}, "/nonexistent/pi"),
    ],
)
async def test_check_refuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, Any],
    scenario: dict[str, Any],
    message: str,
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.delenv("MISSING_KEY", raising=False)
    pi = write_fake_pi(tmp_path / "bin", scenario)
    settings = pi_settings(tmp_path, **{"pi_bin": str(pi), **extra})
    with pytest.raises(AppError) as error:
        await PiDriver(settings).check()
    assert error.value.code == "agent_unavailable"
    assert message in error.value.message


async def test_check_times_out_on_a_hung_cli(tmp_path: Path) -> None:
    hung = tmp_path / "pi"
    hung.write_text("#!/bin/sh\nsleep 30\n")
    hung.chmod(0o755)
    driver = PiDriver(pi_settings(tmp_path, pi_bin=str(hung), pi_api_key_env=""))
    driver.check_timeout_sec = 0.5
    with pytest.raises(AppError) as error:
        await driver.check()
    assert "--version" in error.value.message
