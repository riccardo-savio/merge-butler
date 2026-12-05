"""Pi per-job config dir: models.json (custom provider), auth.json and settings.json."""

import json
import os
from pathlib import Path
from typing import Any

from app.config import Settings

_FORBIDDEN = ("GITLAB", "GLAB", "CI_JOB_TOKEN")
# Pi rejects a custom provider with an empty apiKey; a server without auth ignores this one.
NO_KEY_PLACEHOLDER = "none"


def _write_private(path: Path, data: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    path.chmod(0o600)


def write_agent_dir(settings: Settings, agent_dir: Path) -> None:
    """Write Pi's config for one job. The API key is referenced by env var name only."""
    agent_dir.mkdir(parents=True, exist_ok=True)
    agent_dir.chmod(0o700)
    if settings.pi_base_url:
        model: dict[str, Any] = {"id": settings.pi_model}
        if settings.pi_context_window is not None:
            model["contextWindow"] = settings.pi_context_window
        if settings.pi_max_tokens is not None:
            model["maxTokens"] = settings.pi_max_tokens
        model["cost"] = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
        provider: dict[str, Any] = {
            "baseUrl": settings.pi_base_url,
            "api": settings.pi_api,
            "apiKey": settings.pi_api_key_env or NO_KEY_PLACEHOLDER,
            "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
            "models": [model],
        }
        _write_private(agent_dir / "models.json", {"providers": {settings.pi_provider: provider}})
    elif settings.pi_api_key_env and settings.pi_provider:
        # Built-in provider: Pi resolves an api_key `key` that names an env var by its value.
        auth = {settings.pi_provider: {"type": "api_key", "key": settings.pi_api_key_env}}
        _write_private(agent_dir / "auth.json", auth)
    _write_private(agent_dir / "settings.json", {"enableInstallTelemetry": False})


def pi_env_names(settings: Settings) -> frozenset[str]:
    """Env vars forwarded to Pi: the key variable plus the passthrough list, no GitLab ones."""
    names = [settings.pi_api_key_env, *settings.pi_env_passthrough.split(",")]
    return frozenset(
        n for n in (x.strip() for x in names) if n and not any(f in n.upper() for f in _FORBIDDEN)
    )
