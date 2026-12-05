from __future__ import annotations

import httpx
import respx
from httpx import AsyncClient

from app.api.deps import get_gitlab_client
from app.config import Settings
from app.gitlab import GitLabClient
from app.main import create_app
from tests.conftest import load_fixture


async def test_health_is_local_only(client: AsyncClient, gitlab_mock: respx.MockRouter) -> None:
    resp = await client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "ok", "gitlab_configured": True}
    assert len(gitlab_mock.calls) == 0


async def test_gitlab_status_reports_version_and_user(
    client: AsyncClient, gitlab_mock: respx.MockRouter
) -> None:
    gitlab_mock.get("/version").respond(json=load_fixture("gitlab/version.json"))
    gitlab_mock.get("/user").respond(json=load_fixture("gitlab/user.json"))

    resp = await client.get("/api/gitlab/status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["reachable"] is True
    assert body["version"] == "19.5.1"
    assert body["user"] == {
        "id": 101,
        "username": "jdoe",
        "name": "Jane Doe",
        "web_url": "https://gitlab.test/jdoe",
    }
    assert body["error"] is None


async def test_gitlab_status_reports_auth_failure_in_body(
    client: AsyncClient, gitlab_mock: respx.MockRouter
) -> None:
    gitlab_mock.get("/version").respond(json=load_fixture("gitlab/version.json"))
    gitlab_mock.get("/user").respond(401)

    resp = await client.get("/api/gitlab/status")

    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is False
    assert "GITLAB_TOKEN" in body["error"]
    assert "test-token" not in resp.text


async def test_gitlab_status_when_not_configured(gitlab_mock: respx.MockRouter) -> None:
    app = create_app()
    unconfigured = GitLabClient(Settings(gitlab_url="https://gitlab.test", gitlab_token=""))
    app.dependency_overrides[get_gitlab_client] = lambda: unconfigured
    async with AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/api/gitlab/status")
    await unconfigured.aclose()

    assert resp.status_code == 200
    assert resp.json()["configured"] is False
    assert len(gitlab_mock.calls) == 0


async def test_cors_allows_only_configured_origins(client: AsyncClient) -> None:
    allowed = await client.options(
        "/health",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    denied = await client.options(
        "/health",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"},
    )

    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "access-control-allow-origin" not in denied.headers
