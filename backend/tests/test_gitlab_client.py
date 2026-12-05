from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from app.config import Settings
from app.errors import GitLabAuthError, GitLabNotConfiguredError, GitLabRequestError
from app.gitlab import GitLabClient
from tests.conftest import GITLAB_API, load_fixture


async def test_get_version_and_user_send_private_token(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    version_route = gitlab_mock.get("/version").respond(json=load_fixture("gitlab/version.json"))
    gitlab_mock.get("/user").respond(json=load_fixture("gitlab/user.json"))

    version = await gitlab.get_version()
    user = await gitlab.get_current_user()

    assert version.version == "19.5.1"
    assert user.id == 101
    assert user.username == "jdoe"
    assert user.bot is False
    assert version_route.calls.last.request.headers["PRIVATE-TOKEN"] == "test-token"


async def test_list_my_open_merge_requests_follows_link_pagination(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    next_url = f"{GITLAB_API}/merge_requests?page=2&per_page=100&scope=created_by_me&state=opened"
    route = gitlab_mock.get("/merge_requests")
    route.side_effect = [
        httpx.Response(
            200,
            json=load_fixture("gitlab/merge_requests_page1.json"),
            headers={"Link": f'<{next_url}>; rel="next"'},
        ),
        httpx.Response(200, json=load_fixture("gitlab/merge_requests_page2.json")),
    ]

    mrs = await gitlab.list_my_open_merge_requests()

    assert [mr.iid for mr in mrs] == [42, 7, 13, 2]
    first_params = route.calls[0].request.url.params
    assert first_params["scope"] == "created_by_me"
    assert first_params["state"] == "opened"
    assert first_params["per_page"] == "100"
    assert route.calls[1].request.url.params["page"] == "2"
    assert mrs[0].project_path == "team/platform/billing-api"
    assert mrs[1].draft is True


async def test_retry_after_header_is_honoured_on_429(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float]
) -> None:
    gitlab_mock.get("/version").side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json=load_fixture("gitlab/version.json")),
    ]

    version = await gitlab.get_version()

    assert version.version == "19.5.1"
    assert sleeps == [7.0]


async def test_exponential_backoff_on_5xx(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float]
) -> None:
    gitlab_mock.get("/version").side_effect = [
        httpx.Response(502),
        httpx.Response(503),
        httpx.Response(200, json=load_fixture("gitlab/version.json")),
    ]

    await gitlab.get_version()

    assert sleeps == [1.0, 2.0]


async def test_gives_up_after_max_retries(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float]
) -> None:
    route = gitlab_mock.get("/version").respond(503)

    with pytest.raises(GitLabRequestError) as exc_info:
        await gitlab.get_version()

    assert exc_info.value.upstream_status == 503
    assert route.call_count == 5  # 1 + gitlab_max_retries
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


async def test_network_errors_are_retried_then_raised(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float]
) -> None:
    route = gitlab_mock.get("/version").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(GitLabRequestError, match="unreachable"):
        await gitlab.get_version()

    assert route.call_count == 5
    assert len(sleeps) == 4


@pytest.mark.parametrize("status", [401, 403])
async def test_auth_errors_are_not_retried(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float], status: int
) -> None:
    route = gitlab_mock.get("/user").respond(status)

    with pytest.raises(GitLabAuthError):
        await gitlab.get_current_user()

    assert route.call_count == 1
    assert sleeps == []


async def test_fine_grained_permission_error_is_surfaced(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    description = (
        "Access denied: This operation requires a fine-grained personal access token "
        "with the following user permissions: [User: Read]."
    )
    gitlab_mock.get("/user").respond(
        403, json={"error": "insufficient_granular_scope", "error_description": description}
    )

    with pytest.raises(GitLabAuthError) as exc_info:
        await gitlab.get_current_user()

    assert "[User: Read]" in exc_info.value.message


async def test_forbidden_with_a_reason_is_not_a_token_problem(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    """`403 Forbidden - <reason>`: GitLab refuses the action in that state, the token is fine."""
    gitlab_mock.post("/projects/1/jobs/901/retry").respond(
        403, json={"message": "403 Forbidden - Job is not retryable"}
    )

    with pytest.raises(GitLabRequestError) as exc_info:
        await gitlab.retry_job(1, 901)

    assert not isinstance(exc_info.value, GitLabAuthError)
    assert exc_info.value.upstream_status == 403
    assert exc_info.value.message.endswith("Job is not retryable")
    assert "GITLAB_TOKEN" not in exc_info.value.message


async def test_list_pipeline_jobs_returns_the_latest_attempts(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    job = {"id": 911, "name": "test", "status": "running", "pipeline": {"id": 55}}
    route = gitlab_mock.get("/projects/1/pipelines/55/jobs").respond(json=[job])

    [latest] = await gitlab.list_pipeline_jobs(1, 55)

    assert (latest.id, latest.name) == (911, "test")
    assert route.calls.last.request.url.params["include_retried"] == "false"


async def test_moved_project_is_an_error_and_redirect_is_not_followed(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    moved = gitlab_mock.get("/projects/g%2Fold").respond(
        301,
        text="This resource has been moved permanently",
        headers={"Location": "https://gitlab.test/api/v4/projects/3692"},
    )
    target = gitlab_mock.get("/projects/3692")

    expected = r"moved \(HTTP 301\) to .*/projects/3692"
    with pytest.raises(GitLabRequestError, match=expected) as exc_info:
        await gitlab.get_project("g/old")

    assert exc_info.value.upstream_status == 301
    assert moved.call_count == 1
    assert target.call_count == 0


async def test_non_json_body_is_a_gitlab_error(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    gitlab_mock.get("/version").respond(200, text="<html>maintenance</html>")

    with pytest.raises(GitLabRequestError, match="non-JSON"):
        await gitlab.get_version()


async def test_client_errors_are_not_retried(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter, sleeps: list[float]
) -> None:
    route = gitlab_mock.get("/user").respond(404)

    with pytest.raises(GitLabRequestError) as exc_info:
        await gitlab.get_current_user()

    assert exc_info.value.upstream_status == 404
    assert route.call_count == 1
    assert sleeps == []


async def test_unconfigured_client_never_sends_requests(gitlab_mock: respx.MockRouter) -> None:
    route = gitlab_mock.get("/version")
    settings = Settings(gitlab_url="https://gitlab.test", gitlab_token="")

    async with GitLabClient(settings) as client:
        assert client.configured is False
        with pytest.raises(GitLabNotConfiguredError):
            await client.get_version()

    assert route.call_count == 0


async def test_concurrency_is_capped(gitlab: GitLabClient, gitlab_mock: respx.MockRouter) -> None:
    in_flight = 0
    peak = 0

    async def slow_version(_: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, json=load_fixture("gitlab/version.json"))

    gitlab_mock.get("/version").mock(side_effect=slow_version)

    await asyncio.gather(*(gitlab.get_version() for _ in range(12)))

    assert peak == 4


def test_token_is_not_exposed_in_settings_repr(settings: Settings) -> None:
    assert "test-token" not in repr(settings)
    assert "test-token" not in str(settings.model_dump())


async def test_rerequest_review_via_graphql(
    gitlab: GitLabClient, gitlab_mock: respx.MockRouter
) -> None:
    gitlab.graphql_url = "https://gitlab.test/api/v4/graphql-test"
    route = gitlab_mock.post("/graphql-test")
    route.respond(json={"data": {"mergeRequestReviewerRereview": {"errors": []}}})
    await gitlab.rerequest_review("team/app", 7, 202)
    body = json.loads(route.calls.last.request.content)
    assert body["variables"]["input"] == {
        "projectPath": "team/app",
        "iid": "7",
        "userId": "gid://gitlab/User/202",
    }

    route.respond(json={"data": {"mergeRequestReviewerRereview": {"errors": ["not allowed"]}}})
    with pytest.raises(GitLabRequestError, match="not allowed"):
        await gitlab.rerequest_review("team/app", 7, 202)
    route.respond(json={"errors": [{"message": "insufficient scope"}]})
    with pytest.raises(GitLabRequestError, match="insufficient scope"):
        await gitlab.rerequest_review("team/app", 7, 202)
