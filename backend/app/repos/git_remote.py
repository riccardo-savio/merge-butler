"""Normalise git remote URLs to GitLab `path_with_namespace`."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# scp-like syntax: git@host:group/sub/project.git
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^:/\s]+):(?P<path>[^\s]+)$")


def _clean_path(path: str) -> str | None:
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    path = path.strip("/")
    # A GitLab project always lives under at least one namespace.
    if "/" not in path or any(part in ("", ".", "..") for part in path.split("/")):
        return None
    return path


def parse_remote_url(url: str, gitlab_host: str) -> str | None:
    """`path_with_namespace` if `url` points at `gitlab_host`, else None.

    Handles `git@host:a/b.git`, `ssh://git@host[:port]/a/b.git` and
    `https://[user[:token]@]host[:port]/a/b(.git)`. Credentials embedded in
    the URL are discarded, never returned.
    """
    url = url.strip()
    host = gitlab_host.lower()
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme not in ("ssh", "git+ssh", "https", "http"):
            return None
        if (parts.hostname or "").lower() != host:
            return None
        return _clean_path(parts.path)
    match = _SCP_RE.match(url)
    if match is None or match.group("host").lower() != host:
        return None
    return _clean_path(match.group("path"))


def suggested_clone_url(path_with_namespace: str, gitlab_host: str) -> str:
    return f"git@{gitlab_host}:{path_with_namespace}.git"
