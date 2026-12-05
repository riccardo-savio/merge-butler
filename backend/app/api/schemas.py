import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.config import AutonomyLevel, Settings
from app.db.models import CiFailure, Event, Job, JobThread, MergeRequest, Repo
from app.events.store import event_payload
from app.repos.git_remote import suggested_clone_url
from app.repos.service import RepoStatus, ScanSummary, denied_paths, gitlab_host, repo_status

NO_AUTOFIX_LABEL = "no-autofix"


class HealthResponse(BaseModel):
    status: str
    database: str
    gitlab_configured: bool


class GitLabUserOut(BaseModel):
    id: int
    username: str
    name: str
    web_url: str | None


class GitLabStatusResponse(BaseModel):
    configured: bool
    reachable: bool
    url: str
    version: str | None = None
    revision: str | None = None
    user: GitLabUserOut | None = None
    error: str | None = None


class MergeRequestOut(BaseModel):
    """An MR as last reconciled by the poller (F9 MR column)."""

    id: int
    iid: int
    project_id: int | None
    project_path: str
    title: str
    web_url: str
    source_branch: str
    target_branch: str
    draft: bool
    head_sha: str | None
    head_pipeline_id: int | None
    head_pipeline_status: str | None
    detailed_merge_status: str | None
    has_conflicts: bool
    active_threads_count: int
    labels: list[str]
    is_fork: bool
    no_autofix: bool
    paused_reason: str | None
    gitlab_updated_at: datetime | None
    last_reconciled_at: datetime | None
    repo_id: int
    repo_status: RepoStatus
    clone_command: str | None
    # Kinds of the events still open on this MR (ci_failed, review_threads, ...).
    open_event_kinds: list[str]
    # Outcome of the CI triage of the open ci_failed event, if any (agent, retrying...).
    ci_triage_outcome: str | None = None

    @classmethod
    def from_model(
        cls,
        mr: MergeRequest,
        repo: Repo,
        open_event_kinds: list[str],
        settings: Settings,
        ci_triage_outcome: str | None = None,
    ) -> "MergeRequestOut":
        status = repo_status(repo)
        labels = _json_list(mr.labels_json)
        return cls(
            id=mr.id,
            iid=mr.iid,
            project_id=repo.gitlab_project_id,
            project_path=repo.path_with_namespace,
            title=mr.title,
            web_url=mr.web_url,
            source_branch=mr.source_branch,
            target_branch=mr.target_branch,
            draft=mr.is_draft,
            head_sha=mr.head_sha,
            head_pipeline_id=mr.head_pipeline_id,
            head_pipeline_status=mr.head_pipeline_status,
            detailed_merge_status=mr.detailed_merge_status,
            has_conflicts=mr.has_conflicts or mr.detailed_merge_status == "conflict",
            active_threads_count=mr.active_threads_count,
            labels=labels,
            is_fork=mr.is_fork,
            no_autofix=NO_AUTOFIX_LABEL in labels,
            paused_reason=mr.paused_reason,
            gitlab_updated_at=mr.gitlab_updated_at,
            last_reconciled_at=mr.last_reconciled_at,
            repo_id=repo.id,
            repo_status=status,
            clone_command=_clone_command(repo, status, settings),
            open_event_kinds=sorted(set(open_event_kinds)),
            ci_triage_outcome=ci_triage_outcome,
        )


class EventOut(BaseModel):
    id: int
    kind: str
    status: str
    source: str
    fingerprint: str
    repo_id: int
    project_path: str
    mr_id: int | None
    mr_iid: int | None
    ref: str | None
    todo_id: int | None
    payload: dict[str, Any]
    created_at: datetime
    closed_at: datetime | None
    job_id: int | None = None

    @classmethod
    def from_model(cls, event: Event, repo: Repo, mr_iid: int | None) -> "EventOut":
        return cls(
            id=event.id,
            kind=event.kind,
            status=event.status,
            source=event.source,
            fingerprint=event.fingerprint,
            repo_id=repo.id,
            project_path=repo.path_with_namespace,
            mr_id=event.mr_id,
            mr_iid=mr_iid,
            ref=event.ref,
            todo_id=event.todo_id,
            payload=event_payload(event),
            created_at=event.created_at,
            closed_at=event.closed_at,
            job_id=event.job_id,
        )


class CiFailureOut(BaseModel):
    id: int
    project_id: int
    pipeline_id: int
    ci_job_id: int
    name: str
    stage: str | None
    failure_reason: str | None
    allow_failure: bool
    web_url: str | None
    decision: str
    reason: str | None
    log_excerpt: str | None

    @classmethod
    def from_model(cls, row: CiFailure) -> "CiFailureOut":
        return cls(
            id=row.id,
            project_id=row.project_id,
            pipeline_id=row.pipeline_id,
            ci_job_id=row.ci_job_id,
            name=row.name,
            stage=row.stage,
            failure_reason=row.failure_reason,
            allow_failure=row.allow_failure,
            web_url=row.web_url,
            decision=row.decision,
            reason=row.reason,
            log_excerpt=row.log_excerpt,
        )


class EventDetailOut(EventOut):
    ci_failures: list[CiFailureOut]
    # An open CI event without job, with failed jobs not yet retried (`Rilancia job CI`).
    can_retry_ci: bool = False


class LoopStatusOut(BaseModel):
    name: str
    interval_seconds: int
    runs: int
    running: bool
    last_started_at: datetime | None
    last_finished_at: datetime | None
    last_error: str | None
    last_summary: dict[str, Any] | None


class PollerStatusOut(BaseModel):
    enabled: bool
    started: bool
    loops: list[LoopStatusOut]


def _json_list(raw: str) -> list[str]:
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _clone_command(repo: Repo, status: RepoStatus, settings: Settings) -> str | None:
    if status is not RepoStatus.UNMAPPED:
        return None
    return f"git clone {suggested_clone_url(repo.path_with_namespace, gitlab_host(settings))}"


class RepoOut(BaseModel):
    id: int
    gitlab_project_id: int | None
    path_with_namespace: str
    web_url: str
    status: RepoStatus
    clone_command: str | None
    local_path: str | None
    local_path_manual: bool
    enabled: bool
    autonomy_level: AutonomyLevel | None
    effective_autonomy: AutonomyLevel
    test_command: str | None
    lint_command: str | None
    detected_test_command: str | None
    detected_lint_command: str | None
    effective_test_command: str | None
    effective_lint_command: str | None
    denied_paths: list[str]
    skip_git_hooks: bool
    last_scanned_at: datetime | None
    last_scan_error: str | None

    @classmethod
    def from_model(cls, repo: Repo, settings: Settings) -> "RepoOut":
        status = repo_status(repo)
        autonomy = repo.autonomy_level or settings.default_autonomy
        return cls(
            id=repo.id,
            gitlab_project_id=repo.gitlab_project_id,
            path_with_namespace=repo.path_with_namespace,
            web_url=f"{settings.gitlab_url.rstrip('/')}/{repo.path_with_namespace}",
            status=status,
            clone_command=_clone_command(repo, status, settings),
            local_path=repo.local_path,
            local_path_manual=repo.local_path_manual,
            enabled=repo.enabled,
            autonomy_level=repo.autonomy_level,
            effective_autonomy=autonomy,
            test_command=repo.test_command,
            lint_command=repo.lint_command,
            detected_test_command=repo.detected_test_command,
            detected_lint_command=repo.detected_lint_command,
            effective_test_command=repo.test_command or repo.detected_test_command,
            effective_lint_command=repo.lint_command or repo.detected_lint_command,
            denied_paths=denied_paths(repo),
            skip_git_hooks=repo.skip_git_hooks,
            last_scanned_at=repo.last_scanned_at,
            last_scan_error=repo.last_scan_error,
        )


class RepoUpdate(BaseModel):
    """Partial update: only the fields present in the request body are applied."""

    local_path: str | None = None
    enabled: bool | None = None
    autonomy_level: AutonomyLevel | None = None
    test_command: str | None = Field(default=None, max_length=1000)
    lint_command: str | None = Field(default=None, max_length=1000)
    denied_paths: list[str] | None = None
    skip_git_hooks: bool | None = None


class ScanSummaryOut(BaseModel):
    discovered: int
    created: int
    mapped: int
    unmapped: int
    unresolved: int
    errors: list[str]

    @classmethod
    def from_summary(cls, summary: ScanSummary) -> "ScanSummaryOut":
        return cls(
            discovered=summary.discovered,
            created=summary.created,
            mapped=summary.mapped,
            unmapped=summary.unmapped,
            unresolved=summary.unresolved,
            errors=summary.errors,
        )


class JobOut(BaseModel):
    id: int
    status: str
    kinds: list[str]
    repo_id: int
    project_path: str
    mr_id: int | None
    mr_iid: int | None
    mr_title: str | None
    mr_web_url: str | None
    ref: str | None
    worktree_path: str | None
    base_sha: str | None
    result_sha: str | None
    agent_session_id: str | None
    driver: str
    model: str | None
    outcome: str | None
    summary: str | None
    needs_human_reason: str | None
    error: str | None
    diff_lines: int | None
    files_changed: int | None
    tokens_in: int | None
    tokens_out: int | None
    tokens_cache: int | None
    cost_usd_estimate: float | None
    num_turns: int | None
    attempt: int
    started_at: datetime | None
    ended_at: datetime | None
    pushed_at: datetime | None
    pushed_commits: list[str]

    @classmethod
    def from_model(cls, job: Job, repo: Repo, mr: MergeRequest | None) -> "JobOut":
        return cls(
            id=job.id,
            status=job.status,
            kinds=_json_list(job.kinds_json),
            repo_id=repo.id,
            project_path=repo.path_with_namespace,
            mr_id=job.mr_id,
            mr_iid=mr.iid if mr else None,
            mr_title=mr.title if mr else None,
            mr_web_url=mr.web_url if mr else None,
            ref=job.ref,
            worktree_path=job.worktree_path,
            base_sha=job.base_sha,
            result_sha=job.result_sha,
            agent_session_id=job.agent_session_id,
            driver=job.driver,
            model=job.model,
            outcome=job.outcome,
            summary=job.summary,
            needs_human_reason=job.needs_human_reason,
            error=job.error,
            diff_lines=job.diff_lines,
            files_changed=job.files_changed,
            tokens_in=job.tokens_in,
            tokens_out=job.tokens_out,
            tokens_cache=job.tokens_cache,
            cost_usd_estimate=job.cost_usd_estimate,
            num_turns=job.num_turns,
            attempt=job.attempt,
            started_at=job.started_at,
            ended_at=job.ended_at,
            pushed_at=job.pushed_at,
            pushed_commits=_json_list(job.pushed_commits_json or "[]"),
        )


class HookBlockOut(BaseModel):
    ts: datetime
    tool_name: str
    tool_input: str
    reason: str | None


class JobThreadOut(BaseModel):
    id: int
    discussion_id: str
    thread_class: str
    # Written by the agent from untrusted comments: plain text/Markdown, never HTML.
    reply_markdown: str | None
    status: str
    author: str | None
    commits: list[str]
    published_note_id: int | None
    published_at: datetime | None
    note_url: str | None
    error: str | None

    @classmethod
    def from_model(cls, row: JobThread, mr_web_url: str | None) -> "JobThreadOut":
        note_url = None
        if row.published_note_id and mr_web_url:
            note_url = f"{mr_web_url}#note_{row.published_note_id}"
        return cls(
            id=row.id,
            discussion_id=row.discussion_id,
            thread_class=row.thread_class,
            reply_markdown=row.reply_markdown,
            status=row.status,
            author=row.author,
            commits=_json_list(row.commits_json or "[]"),
            published_note_id=row.published_note_id,
            published_at=row.published_at,
            note_url=note_url,
            error=row.error,
        )


class JobThreadUpdate(BaseModel):
    reply_markdown: str = Field(min_length=1, max_length=20_000)


class JobDetailOut(JobOut):
    event_ids: list[int]
    # The validated result.json, None until the session ends with a valid one.
    result: dict[str, Any] | None
    # Commits, diff stats and warnings found by the orchestrator after the session.
    inspection: dict[str, Any] | None
    hook_decisions: int
    hook_blocks: list[HookBlockOut]
    # Tail of the orchestrator's own run of the repo test command.
    test_output: str | None
    effective_autonomy: AutonomyLevel
    # Held only by the diff guard: the dashboard may move it to waiting_approval.
    can_allow_approval: bool = False
    # Stopped with failed CI jobs not yet retried: `Rilancia job CI` (F3.3).
    can_retry_ci: bool = False
    threads: list[JobThreadOut]


class JobEventOut(BaseModel):
    id: int
    ts: datetime
    type: str
    payload: dict[str, Any]


class JobDiffOut(BaseModel):
    available: bool
    base_sha: str | None
    head_sha: str | None
    diff: str
    truncated: bool
    reason: str | None = None


class JobCreate(BaseModel):
    event_id: int
    # A patch under <run_dir>/salvaged/ with earlier work to start from (staged).
    seed_patch: str | None = Field(default=None, max_length=1024)


class AgentStatusOut(BaseModel):
    paused: bool
    max_parallel_sessions: int
    active_job_ids: list[int]
    running_job_ids: list[int]
    driver: str
    model: str | None
    # Why the driver's CLI cannot run sessions (failed check); None = it can.
    unavailable_reason: str | None = None
    quiet_hours: str | None
    quiet_now: bool
    max_jobs_per_mr_per_day: int
    # What the last startup recovered (killed sessions, rescheduled jobs...).
    last_recovery: dict[str, Any] | None = None


class AgentPausedUpdate(BaseModel):
    paused: bool
