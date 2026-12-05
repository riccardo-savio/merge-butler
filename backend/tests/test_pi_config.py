import json
import stat
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.agent.drivers.pi_config import pi_env_names, write_agent_dir
from app.config import Settings, get_settings


def _settings(**kw: object) -> Settings:
    base: dict[str, object] = {
        "pi_provider": "local",
        "pi_base_url": "http://vllm.test/v1",
        "pi_model": "qwen-27b",
        "pi_api_key_env": "LLM_API_KEY",
    }
    return Settings(**{**base, **kw})  # type: ignore[arg-type]


def test_models_json(tmp_path: Path) -> None:
    d = tmp_path / "pi-agent"
    write_agent_dir(_settings(), d)
    assert json.loads((d / "models.json").read_text()) == {
        "providers": {
            "local": {
                "baseUrl": "http://vllm.test/v1",
                "api": "openai-completions",
                "apiKey": "LLM_API_KEY",
                "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
                "models": [
                    {
                        "id": "qwen-27b",
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    }
                ],
            }
        }
    }


def test_context_window_and_max_tokens(tmp_path: Path) -> None:
    write_agent_dir(_settings(pi_context_window=32768, pi_max_tokens=4096), tmp_path)
    model = json.loads((tmp_path / "models.json").read_text())["providers"]["local"]["models"][0]
    assert model["contextWindow"] == 32768
    assert model["maxTokens"] == 4096


def test_key_value_never_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-super-secret")
    write_agent_dir(_settings(), tmp_path)
    for f in tmp_path.iterdir():
        assert "sk-super-secret" not in f.read_text()


def test_no_models_json_without_base_url(tmp_path: Path) -> None:
    write_agent_dir(_settings(pi_base_url=""), tmp_path)
    assert not (tmp_path / "models.json").exists()
    assert json.loads((tmp_path / "settings.json").read_text())["enableInstallTelemetry"] is False


def test_permissions(tmp_path: Path) -> None:
    d = tmp_path / "pi-agent"
    write_agent_dir(_settings(), d)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    for f in d.iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_pi_env_names() -> None:
    s = _settings(pi_env_passthrough="AWS_REGION,GITLAB_TOKEN")
    assert pi_env_names(s) == {"LLM_API_KEY", "AWS_REGION"}


async def test_agent_status_model_follows_driver(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_DRIVER", "pi")
    monkeypatch.setenv("PI_MODEL", "qwen-27b")
    monkeypatch.setenv("CLAUDE_MODEL", "opus")
    get_settings.cache_clear()
    assert (await client.get("/api/agent/status")).json()["model"] == "qwen-27b"
    monkeypatch.setenv("AGENT_DRIVER", "claude")
    get_settings.cache_clear()
    assert (await client.get("/api/agent/status")).json()["model"] == "opus"


def test_keyless_custom_server_gets_a_placeholder_key(tmp_path: Path) -> None:
    write_agent_dir(_settings(pi_api_key_env=""), tmp_path)
    provider = json.loads((tmp_path / "models.json").read_text())["providers"]["local"]
    assert provider["apiKey"] == "none"
    assert not (tmp_path / "auth.json").exists()


def test_builtin_provider_key_goes_through_auth_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-super-secret")
    s = _settings(pi_base_url="", pi_provider="openai")
    write_agent_dir(s, tmp_path)
    auth = tmp_path / "auth.json"
    assert json.loads(auth.read_text()) == {"openai": {"type": "api_key", "key": "LLM_API_KEY"}}
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600
    assert "sk-super-secret" not in auth.read_text()
    assert not (tmp_path / "models.json").exists()


def test_no_auth_json_without_key_env(tmp_path: Path) -> None:
    write_agent_dir(_settings(pi_base_url="", pi_api_key_env=""), tmp_path)
    assert not (tmp_path / "auth.json").exists()
