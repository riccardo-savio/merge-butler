from __future__ import annotations

import pytest

from app.repos.git_remote import parse_remote_url, suggested_clone_url

HOST = "gitlab.example.com"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "git@gitlab.example.com:team/platform/search-api.git",
            "team/platform/search-api",
        ),
        ("git@gitlab.example.com:group/project", "group/project"),
        ("ssh://git@gitlab.example.com/group/sub/project.git", "group/sub/project"),
        ("ssh://git@gitlab.example.com:2222/group/project.git", "group/project"),
        ("https://gitlab.example.com/group/project.git", "group/project"),
        ("https://gitlab.example.com/group/project/", "group/project"),
        ("https://oauth2:glpat-secret@gitlab.example.com/group/project.git", "group/project"),
        ("https://GITLAB.EXAMPLE.COM/group/project.git", "group/project"),
    ],
)
def test_gitlab_remotes_are_normalised(url: str, expected: str) -> None:
    assert parse_remote_url(url, HOST) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/getzep/graphiti.git",
        "git@github.com:org/repo.git",
        "https://gitlab.example.com.evil.example/group/project.git",
        "git@gitlab.example.com:project-without-namespace.git",
        "https://gitlab.example.com/group/../etc.git",
        "file:///Users/me/repo.git",
        "/local/path/repo.git",
        "",
    ],
)
def test_foreign_or_invalid_remotes_are_ignored(url: str) -> None:
    assert parse_remote_url(url, HOST) is None


def test_credentials_never_leak_into_the_result() -> None:
    result = parse_remote_url("https://user:glpat-secret@gitlab.example.com/g/p.git", HOST)
    assert result == "g/p"


def test_suggested_clone_url_uses_ssh() -> None:
    assert suggested_clone_url("g/p", HOST) == "git@gitlab.example.com:g/p.git"
