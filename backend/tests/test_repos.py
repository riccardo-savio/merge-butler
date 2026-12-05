from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import respx
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.models import Repo
from app.gitlab import GitLabClient
from app.repos.service import RepoStatus, repo_status, scan_repos
from tests.conftest import load_fixture
from tests.repo_helpers import make_clone, ssh_remote

BILLING = "team/platform/billing-api"  # project 310, has MRs in the fixtures
PORTAL = "team/web-portal"  # project 311, has MRs, never cloned
TOOLS = "team/tools"  # cloned, no MR


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setenv("REPO_ROOTS", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


@pytest.fixture
def scan_settings(roots: Path) -> Settings:
    return Settings(
        gitlab_url="https://gitlab.test", gitlab_token="test-token", repo_roots=str(roots)
    )


def mock_mrs(gitlab_mock: respx.MockRouter) -> None:
    gitlab_mock.get("/merge_requests").respond(
        json=load_fixture("gitlab/merge_requests_page1.json")
        + load_fixture("gitlab/merge_requests_page2.json")
    )


def project_json(project_id: int, path: str) -> dict[str, Any]:
    return {
        "id": project_id,
        "path_with_namespace": path,
        "web_url": f"https://gitlab.test/{path}",
        "default_branch": "main",
    }


async def by_path(db: AsyncSession) -> dict[str, Repo]:
    from sqlalchemy import select

    return {r.path_with_namespace: r for r in (await db.scalars(select(Repo))).all()}


async def test_scan_maps_clones_registers_mr_projects_and_resolves_ids(
    db_session: AsyncSession,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    roots: Path,
    scan_settings: Settings,
) -> None:
    make_clone(roots / "billing-api", ssh_remote(BILLING))
    tools = make_clone(roots / "tools", ssh_remote(TOOLS))
    (tools / "CLAUDE.md").write_text(
        "| Run tests | `uv run pytest` |\n| Lint | `uv run ruff check .` |\n"
    )
    mock_mrs(gitlab_mock)
    project_route = gitlab_mock.get("/projects/team%2Ftools").respond(json=project_json(400, TOOLS))

    summary = await scan_repos(db_session, gitlab, scan_settings)

    repos = await by_path(db_session)
    assert repo_status(repos[BILLING]) is RepoStatus.OK
    assert repos[BILLING].gitlab_project_id == 310  # from the MR, no extra call
    assert repo_status(repos[PORTAL]) is RepoStatus.UNMAPPED
    assert repos[TOOLS].gitlab_project_id == 400
    assert repos[TOOLS].detected_test_command == "uv run pytest"
    assert repos[TOOLS].detected_lint_command == "uv run ruff check ."
    assert project_route.call_count == 1
    assert summary.discovered == 2
    assert summary.mapped == 2
    assert summary.errors == []


async def test_scan_reports_missing_project_permission(
    db_session: AsyncSession,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    roots: Path,
    scan_settings: Settings,
) -> None:
    make_clone(roots / "tools", ssh_remote(TOOLS))
    mock_mrs(gitlab_mock)
    gitlab_mock.get("/projects/team%2Ftools").respond(
        403,
        json={
            "error": "insufficient_granular_scope",
            "error_description": "Access denied: ... project permissions: [Project: Read].",
        },
    )

    summary = await scan_repos(db_session, gitlab, scan_settings)

    tools = (await by_path(db_session))[TOOLS]
    assert repo_status(tools) is RepoStatus.UNRESOLVED
    assert "[Project: Read]" in (tools.last_scan_error or "")
    assert summary.unresolved == 1
    assert any("Project: Read" in e for e in summary.errors)


async def test_rescan_keeps_manual_override_and_forgets_deleted_clones(
    db_session: AsyncSession,
    gitlab: GitLabClient,
    gitlab_mock: respx.MockRouter,
    roots: Path,
    scan_settings: Settings,
) -> None:
    import shutil

    billing = make_clone(roots / "billing-api", ssh_remote(BILLING))
    make_clone(roots / "tools", ssh_remote(TOOLS))
    mock_mrs(gitlab_mock)
    gitlab_mock.get("/projects/team%2Ftools").respond(json=project_json(400, TOOLS))
    await scan_repos(db_session, gitlab, scan_settings)

    repos = await by_path(db_session)
    repos[BILLING].local_path = str(billing)
    repos[BILLING].local_path_manual = True
    await db_session.commit()
    shutil.rmtree(roots / "tools")

    await scan_repos(db_session, gitlab, scan_settings)

    repos = await by_path(db_session)
    assert repos[BILLING].local_path_manual is True
    assert repos[TOOLS].local_path is None
    assert repos[TOOLS].gitlab_project_id == 400  # settings and identity are kept


async def test_scan_without_gitlab_still_maps_clones(
    db_session: AsyncSession, gitlab_mock: respx.MockRouter, roots: Path
) -> None:
    make_clone(roots / "tools", ssh_remote(TOOLS))
    settings = Settings(gitlab_url="https://gitlab.test", gitlab_token="", repo_roots=str(roots))

    async with GitLabClient(settings) as unconfigured:
        summary = await scan_repos(db_session, unconfigured, settings)

    assert summary.mapped == 1
    assert len(gitlab_mock.calls) == 0


# --- API -------------------------------------------------------------------------


async def test_scan_and_list_endpoints(
    client: AsyncClient, gitlab_mock: respx.MockRouter, roots: Path
) -> None:
    make_clone(roots / "billing-api", ssh_remote(BILLING))
    mock_mrs(gitlab_mock)

    scan = await client.post("/api/repos/scan")
    repos = await client.get("/api/repos")

    assert scan.status_code == 200
    assert scan.json()["mapped"] == 1
    listed = {r["path_with_namespace"]: r for r in repos.json()}
    assert listed[BILLING]["status"] == "ok"
    assert listed[BILLING]["effective_autonomy"] == "push"
    assert listed[PORTAL]["status"] == "unmapped"
    assert listed[PORTAL]["clone_command"] == f"git clone git@gitlab.test:{PORTAL}.git"


async def _scanned_repo_id(client: AsyncClient, path: str) -> int:
    await client.post("/api/repos/scan")
    repos = {r["path_with_namespace"]: r for r in (await client.get("/api/repos")).json()}
    return int(repos[path]["id"])


async def test_patch_updates_settings_and_null_resets_overrides(
    client: AsyncClient, gitlab_mock: respx.MockRouter, roots: Path
) -> None:
    make_clone(roots / "billing-api", ssh_remote(BILLING))
    mock_mrs(gitlab_mock)
    repo_id = await _scanned_repo_id(client, BILLING)

    resp = await client.patch(
        f"/api/repos/{repo_id}",
        json={
            "enabled": False,
            "autonomy_level": "propose",
            "test_command": "  make test  ",
            "denied_paths": ["migrations/", " ", "secrets/*.yml", "migrations/"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "disabled"
    assert body["effective_autonomy"] == "propose"
    assert body["effective_test_command"] == "make test"
    assert body["denied_paths"] == ["migrations/", "secrets/*.yml"]

    reset = await client.patch(
        f"/api/repos/{repo_id}", json={"autonomy_level": None, "test_command": None}
    )
    assert reset.json()["effective_autonomy"] == "push"
    assert reset.json()["test_command"] is None
    assert reset.json()["enabled"] is False  # untouched


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"enabled": None}, "validation_error"),
        ({"denied_paths": ["/etc/passwd"]}, "validation_error"),
        ({"denied_paths": ["../outside"]}, "validation_error"),
    ],
)
async def test_patch_rejects_invalid_values(
    client: AsyncClient,
    gitlab_mock: respx.MockRouter,
    roots: Path,
    payload: dict[str, Any],
    code: str,
) -> None:
    make_clone(roots / "billing-api", ssh_remote(BILLING))
    mock_mrs(gitlab_mock)
    repo_id = await _scanned_repo_id(client, BILLING)

    resp = await client.patch(f"/api/repos/{repo_id}", json=payload)

    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == code


async def test_patch_rejects_unknown_autonomy(client: AsyncClient) -> None:
    resp = await client.patch("/api/repos/1", json={"autonomy_level": "yolo"})
    assert resp.status_code == 422


async def test_patch_unknown_repo(client: AsyncClient) -> None:
    resp = await client.patch("/api/repos/999", json={"enabled": True})
    assert resp.status_code == 404


async def test_manual_local_path_is_validated(
    client: AsyncClient, gitlab_mock: respx.MockRouter, roots: Path, tmp_path: Path
) -> None:
    mock_mrs(gitlab_mock)
    repo_id = await _scanned_repo_id(client, PORTAL)  # unmapped
    outside = make_clone(tmp_path / "elsewhere" / "portal", ssh_remote(PORTAL))
    wrong = make_clone(roots / "other", ssh_remote("team/other"))
    good = make_clone(
        roots / "deep" / "x" / "portal-fork",
        "https://github.com/me/portal.git",
        extra_remotes={"upstream": ssh_remote(PORTAL)},
    )

    resp_outside = await client.patch(f"/api/repos/{repo_id}", json={"local_path": str(outside)})
    resp_wrong = await client.patch(f"/api/repos/{repo_id}", json={"local_path": str(wrong)})
    resp_plain = await client.patch(f"/api/repos/{repo_id}", json={"local_path": str(roots)})
    resp_good = await client.patch(f"/api/repos/{repo_id}", json={"local_path": str(good)})

    assert resp_outside.json()["error"]["code"] == "invalid_path"
    assert resp_wrong.json()["error"]["code"] == "remote_mismatch"
    assert resp_plain.json()["error"]["code"] == "invalid_path"
    assert resp_good.status_code == 200
    assert resp_good.json()["local_path"] == str(good.resolve())
    assert resp_good.json()["local_path_manual"] is True

    cleared = await client.patch(f"/api/repos/{repo_id}", json={"local_path": None})
    assert cleared.json()["local_path"] is None
    assert cleared.json()["local_path_manual"] is False
