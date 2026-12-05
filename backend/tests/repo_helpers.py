from __future__ import annotations

import subprocess
from pathlib import Path


def make_clone(
    path: Path, origin: str | None, *, extra_remotes: dict[str, str] | None = None
) -> Path:
    """A real (empty) git repository with the given remotes."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if origin is not None:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    for name, url in (extra_remotes or {}).items():
        subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)
    return path


def ssh_remote(path: str) -> str:
    return f"git@gitlab.test:{path}.git"
