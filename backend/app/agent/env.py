"""Environment of an agent process (and of the repo's test command): a strict whitelist.

The backend's environment (GITLAB_TOKEN above all) never reaches the agent; each driver adds
the prefixes of its own auth/config variables.
"""

from __future__ import annotations

import os
from pathlib import Path

_PASSTHROUGH_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TERM",
)
_DENIED_SUBSTRINGS = ("GITLAB", "GLAB", "CI_JOB_TOKEN")
# A push that slips past the hooks still fails: no credentials, no SSH, no push URL.
_GIT_CONFIG = (
    ("credential.helper", ""),
    ("remote.origin.pushurl", "mr-autofix-push-disabled:"),
)


def agent_env(
    environ: dict[str, str] | None = None,
    *,
    prefixes: tuple[str, ...],
    extra_names: frozenset[str] = frozenset(),
    hooks_path: Path | None = None,
) -> dict[str, str]:
    """`prefixes`/`extra_names`: the driver's own variables, passed through on top of the base set.

    `hooks_path`: replaces the user's `core.hooksPath` (an empty folder = no hooks).
    """
    source = dict(os.environ) if environ is None else environ
    env = {
        key: value
        for key, value in source.items()
        if (key in _PASSTHROUGH_ENV or key in extra_names or key.startswith(prefixes))
        and not any(word in key.upper() for word in _DENIED_SUBSTRINGS)
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_SSH_COMMAND"] = "false"
    config = list(_GIT_CONFIG)
    if hooks_path is not None:
        config.append(("core.hooksPath", str(hooks_path)))
    env["GIT_CONFIG_COUNT"] = str(len(config))
    for index, (key, value) in enumerate(config):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    env["DISABLE_AUTOUPDATER"] = "1"
    return env
