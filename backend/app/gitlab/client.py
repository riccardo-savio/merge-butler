"""Hand-written async client for the GitLab REST API v4.

- At most `gitlab_max_concurrency` requests in flight (semaphore).
- Exponential backoff on 429/5xx and network errors, honouring `Retry-After`.
- Pagination follows the `Link: rel="next"` header.
- The token is sent as `PRIVATE-TOKEN` and never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import httpx
from loguru import logger

from app.config import Settings, get_settings
from app.errors import GitLabAuthError, GitLabNotConfiguredError, GitLabRequestError
from app.gitlab.schemas import (
    GitLabBranch,
    GitLabBridge,
    GitLabDiscussion,
    GitLabJob,
    GitLabMember,
    GitLabMergeRequest,
    GitLabMergeRequestDetail,
    GitLabNote,
    GitLabPipeline,
    GitLabProject,
    GitLabProtectedBranch,
    GitLabReviewer,
    GitLabTodo,
    GitLabUser,
    GitLabVersion,
)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_BASE_SEC = 1.0
BACKOFF_MAX_SEC = 60.0
RATE_LIMIT_WARN_THRESHOLD = 50
MAX_PAGES = 50
PER_PAGE = 100
# GitLab's `forbidden!(reason)`: the action is refused in that state, not for lack of rights.
FORBIDDEN_WITH_REASON = "403 Forbidden - "

Sleep = Callable[[float], Awaitable[None]]


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _error_detail(response: httpx.Response) -> str | None:
    """GitLab's own explanation, e.g. which fine-grained permission is missing."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    for key in ("error_description", "message", "error"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value[:500]
    return None


def _json_body(response: httpx.Response, url: str) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise GitLabRequestError(
            f"GitLab {url}: non-JSON response (HTTP {response.status_code})",
            upstream_status=response.status_code,
        ) from exc


def _backoff_delay(attempt: int, response: httpx.Response | None) -> float:
    if response is not None and (retry_after := _retry_after_seconds(response)) is not None:
        return min(retry_after, BACKOFF_MAX_SEC)
    return min(BACKOFF_BASE_SEC * 2**attempt, BACKOFF_MAX_SEC)


class GitLabClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._settings = settings or get_settings()
        self._semaphore = asyncio.Semaphore(self._settings.gitlab_max_concurrency)
        self._sleep = sleep
        # GraphQL lives outside /api/v4 (only used to re-request reviews).
        self.graphql_url = f"{self._settings.gitlab_url.rstrip('/')}/api/graphql"
        self._http = httpx.AsyncClient(
            base_url=self._settings.gitlab_api_url,
            headers={"PRIVATE-TOKEN": self._settings.gitlab_token.get_secret_value()},
            timeout=self._settings.gitlab_timeout_sec,
            transport=transport,
        )

    @property
    def configured(self) -> bool:
        return self._settings.gitlab_configured

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> GitLabClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    # --- low level -----------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotent: bool = True,
    ) -> httpx.Response:
        """Send a request with backoff.

        Non-idempotent requests (e.g. retrying a CI job) are repeated only when
        GitLab certainly did not process them: 429, or the connection never opened.
        """
        if not self.configured:
            raise GitLabNotConfiguredError(
                "GitLab is not configured. Set GITLAB_URL and GITLAB_TOKEN in .env."
            )
        max_retries = self._settings.gitlab_max_retries
        for attempt in range(max_retries + 1):
            response: httpx.Response | None = None
            try:
                async with self._semaphore:
                    response = await self._http.request(method, url, params=params, json=json_body)
            except httpx.TransportError as exc:
                if attempt >= max_retries or (
                    not idempotent and not isinstance(exc, httpx.ConnectError)
                ):
                    raise GitLabRequestError(f"GitLab unreachable: {exc!r}") from exc
                delay = _backoff_delay(attempt, None)
                logger.warning(
                    "GitLab {method} {url} network error ({err}), retry in {delay:.1f}s",
                    method=method,
                    url=url,
                    err=type(exc).__name__,
                    delay=delay,
                )
                await self._sleep(delay)
                continue

            self._log_rate_limit(response)
            retryable = RETRY_STATUSES if idempotent else frozenset({429})
            if response.status_code in retryable and attempt < max_retries:
                delay = _backoff_delay(attempt, response)
                logger.warning(
                    "GitLab {method} {url} -> {status}, retry in {delay:.1f}s",
                    method=method,
                    url=url,
                    status=response.status_code,
                    delay=delay,
                )
                await self._sleep(delay)
                continue
            return self._raise_for_status(method, url, response)

        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _log_rate_limit(response: httpx.Response) -> None:
        remaining = response.headers.get("RateLimit-Remaining")
        if (
            remaining is not None
            and remaining.isdigit()
            and int(remaining) < RATE_LIMIT_WARN_THRESHOLD
        ):
            logger.warning("GitLab rate limit low: {n} requests remaining", n=remaining)

    @staticmethod
    def _raise_for_status(method: str, url: str, response: httpx.Response) -> httpx.Response:
        status = response.status_code
        if status < 300:
            return response
        if status < 400:
            # Redirects are not followed (the token must never reach another host).
            # GitLab answers 301 for renamed/moved projects.
            location = response.headers.get("Location", "?")
            raise GitLabRequestError(
                f"GitLab {method} {url}: moved (HTTP {status}) to {location}",
                upstream_status=status,
            )
        message = f"GitLab {method} {url} failed with HTTP {status}"
        if detail := _error_detail(response):
            message = f"{message}: {detail}"
        # `403 Forbidden - <reason>` is GitLab refusing the action in that state
        # (e.g. "Job is not retryable"), not a token without permissions.
        refused = status == 403 and (detail or "").startswith(FORBIDDEN_WITH_REASON)
        if status in (401, 403) and not refused:
            raise GitLabAuthError(
                f"{message} (check GITLAB_TOKEN validity and permissions)", upstream_status=status
            )
        raise GitLabRequestError(message, upstream_status=status)

    async def _get_json(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        # GitLab JSON is untyped at this layer; callers validate it into models.
        response = await self._request("GET", url, params=params)
        return _json_body(response, url)

    async def _paginate(self, url: str, *, params: dict[str, Any] | None = None) -> list[Any]:
        items: list[Any] = []
        next_url: str | None = url
        next_params: dict[str, Any] | None = {"per_page": PER_PAGE, **(params or {})}
        for _ in range(MAX_PAGES):
            if next_url is None:
                return items
            response = await self._request("GET", next_url, params=next_params)
            page = _json_body(response, url)
            if not isinstance(page, list):
                raise GitLabRequestError(f"Expected a list from GitLab {url}")
            items.extend(page)
            next_url = response.links.get("next", {}).get("url")
            # The `next` link already carries all query params.
            next_params = None
        logger.warning("GitLab {url}: stopped after {n} pages", url=url, n=MAX_PAGES)
        return items

    # --- endpoints -----------------------------------------------------------

    async def get_version(self) -> GitLabVersion:
        return GitLabVersion.model_validate(await self._get_json("/version"))

    async def get_current_user(self) -> GitLabUser:
        return GitLabUser.model_validate(await self._get_json("/user"))

    async def list_my_open_merge_requests(self) -> list[GitLabMergeRequest]:
        raw = await self._paginate(
            "/merge_requests", params={"scope": "created_by_me", "state": "opened"}
        )
        return [GitLabMergeRequest.model_validate(item) for item in raw]

    async def get_project(self, path_with_namespace: str) -> GitLabProject:
        encoded = quote(path_with_namespace, safe="")
        return GitLabProject.model_validate(await self._get_json(f"/projects/{encoded}"))

    async def _get_json_or_none(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        """Like `_get_json` but a 404 (deleted branch, non-member...) yields None."""
        try:
            return await self._get_json(url, params=params)
        except GitLabRequestError as exc:
            if exc.upstream_status == 404:
                return None
            raise

    async def get_merge_request(self, project_id: int, iid: int) -> GitLabMergeRequestDetail:
        raw = await self._get_json(f"/projects/{project_id}/merge_requests/{iid}")
        return GitLabMergeRequestDetail.model_validate(raw)

    async def list_discussions(self, project_id: int, iid: int) -> list[GitLabDiscussion]:
        raw = await self._paginate(f"/projects/{project_id}/merge_requests/{iid}/discussions")
        return [GitLabDiscussion.model_validate(item) for item in raw]

    async def list_pending_merge_request_todos(self) -> list[GitLabTodo]:
        raw = await self._paginate("/todos", params={"state": "pending", "type": "MergeRequest"})
        return [GitLabTodo.model_validate(item) for item in raw]

    async def list_pipelines(self, project_id: int, **filters: str) -> list[GitLabPipeline]:
        """One page (newest first): callers always narrow by status/ref/time."""
        raw = await self._get_json(
            f"/projects/{project_id}/pipelines", params={"per_page": PER_PAGE, **filters}
        )
        return [GitLabPipeline.model_validate(item) for item in raw]

    async def get_branch(self, project_id: int, branch: str) -> GitLabBranch | None:
        encoded = quote(branch, safe="")
        raw = await self._get_json_or_none(f"/projects/{project_id}/repository/branches/{encoded}")
        return GitLabBranch.model_validate(raw) if raw is not None else None

    async def list_protected_branches(self, project_id: int) -> list[GitLabProtectedBranch]:
        raw = await self._paginate(f"/projects/{project_id}/protected_branches")
        return [GitLabProtectedBranch.model_validate(item) for item in raw]

    async def list_open_merge_requests_for_branch(
        self, project_id: int, source_branch: str
    ) -> list[GitLabMergeRequest]:
        raw = await self._get_json(
            f"/projects/{project_id}/merge_requests",
            params={"state": "opened", "source_branch": source_branch},
        )
        return [GitLabMergeRequest.model_validate(item) for item in raw]

    async def get_member(self, project_id: int, user_id: int) -> GitLabMember | None:
        """Direct or inherited membership; None if the user is not a member."""
        raw = await self._get_json_or_none(f"/projects/{project_id}/members/all/{user_id}")
        return GitLabMember.model_validate(raw) if raw is not None else None

    async def list_failed_jobs(self, project_id: int, pipeline_id: int) -> list[GitLabJob]:
        """Latest attempt of each failed job (retried attempts excluded)."""
        raw = await self._paginate(
            f"/projects/{project_id}/pipelines/{pipeline_id}/jobs",
            params={"scope[]": "failed", "include_retried": "false"},
        )
        return [GitLabJob.model_validate(item) for item in raw]

    async def list_pipeline_jobs(self, project_id: int, pipeline_id: int) -> list[GitLabJob]:
        """Latest attempt of every job of a pipeline (retried attempts excluded)."""
        raw = await self._paginate(
            f"/projects/{project_id}/pipelines/{pipeline_id}/jobs",
            params={"include_retried": "false"},
        )
        return [GitLabJob.model_validate(item) for item in raw]

    async def list_bridges(self, project_id: int, pipeline_id: int) -> list[GitLabBridge]:
        """Trigger jobs of a pipeline, with their child/downstream pipeline."""
        raw = await self._paginate(f"/projects/{project_id}/pipelines/{pipeline_id}/bridges")
        return [GitLabBridge.model_validate(item) for item in raw]

    async def get_job(self, project_id: int, job_id: int) -> GitLabJob:
        return GitLabJob.model_validate(
            await self._get_json(f"/projects/{project_id}/jobs/{job_id}")
        )

    async def get_job_trace(self, project_id: int, job_id: int, *, max_bytes: int) -> str:
        """Plain-text job log; only its last `max_bytes` are kept."""
        response = await self._request("GET", f"/projects/{project_id}/jobs/{job_id}/trace")
        return response.content[-max_bytes:].decode("utf-8", errors="replace")

    async def retry_job(self, project_id: int, job_id: int) -> GitLabJob:
        """Write action: starts a new attempt of a finished job."""
        response = await self._request(
            "POST", f"/projects/{project_id}/jobs/{job_id}/retry", idempotent=False
        )
        return GitLabJob.model_validate(_json_body(response, "retry"))

    async def mark_todo_done(self, todo_id: int) -> None:
        """Write action (autonomy `full`): idempotent on GitLab's side."""
        await self._request("POST", f"/todos/{todo_id}/mark_as_done")

    async def get_discussion(
        self, project_id: int, iid: int, discussion_id: str
    ) -> GitLabDiscussion | None:
        discussion = quote(discussion_id, safe="")
        raw = await self._get_json_or_none(
            f"/projects/{project_id}/merge_requests/{iid}/discussions/{discussion}"
        )
        return GitLabDiscussion.model_validate(raw) if raw is not None else None

    async def list_reviewers(self, project_id: int, iid: int) -> list[GitLabReviewer]:
        raw = await self._get_json(f"/projects/{project_id}/merge_requests/{iid}/reviewers")
        return [GitLabReviewer.model_validate(item) for item in raw]

    async def create_discussion_note(
        self, project_id: int, iid: int, discussion_id: str, body: str
    ) -> GitLabNote:
        """Write action (F7.7): a reply in an existing thread. Never resolves it.

        Not idempotent: repeated only when GitLab certainly did not get it; the
        caller checks the thread for its own reply before posting again.
        """
        response = await self._request(
            "POST",
            f"/projects/{project_id}/merge_requests/{iid}/discussions/"
            f"{quote(discussion_id, safe='')}/notes",
            json_body={"body": body},
            idempotent=False,
        )
        return GitLabNote.model_validate(_json_body(response, "discussion note"))

    async def rerequest_review(self, project_path: str, iid: int, user_id: int) -> None:
        """Write action: ask a reviewer to review the MR again (GraphQL only, no REST).

        `mergeRequestReviewerRereview` (GitLab >= 15.x); errors come back in the body.
        """
        query = (
            "mutation($input: MergeRequestReviewerRereviewInput!) {"
            " mergeRequestReviewerRereview(input: $input) { errors } }"
        )
        variables = {
            "input": {
                "projectPath": project_path,
                "iid": str(iid),
                "userId": f"gid://gitlab/User/{user_id}",
            }
        }
        response = await self._request(
            "POST", self.graphql_url, json_body={"query": query, "variables": variables}
        )
        body = _json_body(response, "graphql")
        errors = list(body.get("errors") or [])
        result = (body.get("data") or {}).get("mergeRequestReviewerRereview") or {}
        errors += result.get("errors") or []
        if errors:
            messages = "; ".join(
                str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors
            )
            raise GitLabRequestError(f"GitLab rereview: {messages}", upstream_status=200)
