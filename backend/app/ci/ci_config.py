"""Best-effort read of a job's commands from the repo's `.gitlab-ci.yml` (F3.5).

Often the job comes from an `include`d template or uses `extends`: then only
what is written in the file itself is returned, and the agent is told so.
GitLab-specific tags (`!reference`) are tolerated and dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CI_CONFIG_FILE = ".gitlab-ci.yml"
MAX_CI_CONFIG_BYTES = 512 * 1024
_SCRIPT_KEYS = ("before_script", "script", "after_script")


class _CiLoader(yaml.SafeLoader):
    pass


def _drop_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> None:
    return None


_CiLoader.add_multi_constructor("!", _drop_tag)


@dataclass(slots=True)
class JobScripts:
    scripts: dict[str, list[str]] = field(default_factory=dict)
    extends: list[str] = field(default_factory=list)


def _lines(value: Any) -> list[str] | None:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str | int | float)]
    return None


def load_ci_config(worktree: Path) -> dict[str, Any] | None:
    path = worktree / CI_CONFIG_FILE
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_CI_CONFIG_BYTES:
        return None
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_CiLoader)
    except (yaml.YAMLError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def job_scripts(config: dict[str, Any] | None, job_name: str) -> JobScripts | None:
    """The commands written for `job_name` in the file, None if the job is not there."""
    if config is None:
        return None
    job = config.get(job_name)
    if not isinstance(job, dict):
        return None
    found = JobScripts()
    for key in _SCRIPT_KEYS:
        lines = _lines(job.get(key))
        if lines:
            found.scripts[key] = lines
    extends = job.get("extends")
    found.extends = _lines(extends) or []
    return found
