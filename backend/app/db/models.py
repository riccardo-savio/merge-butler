"""ORM models for the minimum schema in SPEC.md ("Schema DB").

Status-like columns are plain strings; the allowed values live in the
StrEnums below so the DB stays easy to migrate while code stays typed.
JSON payloads are stored as TEXT (`*_json` columns).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utcnow


class AutonomyLevel(StrEnum):
    OBSERVE = "observe"
    PROPOSE = "propose"
    PUSH = "push"
    FULL = "full"


class EventKind(StrEnum):
    CI_FAILED = "ci_failed"
    BRANCH_CI_FAILED = "branch_ci_failed"
    REVIEW_THREADS = "review_threads"
    CONFLICT = "conflict"


class EventSource(StrEnum):
    TODO = "todo"
    RECONCILE = "reconcile"


class EventStatus(StrEnum):
    NEW = "new"
    QUEUED = "queued"
    MERGED_INTO_JOB = "merged_into_job"
    IGNORED = "ignored"
    # The project has no local clone (F1): recorded, never acted upon.
    UNMAPPED = "unmapped"
    # The condition went away before any job (pipeline re-run, thread resolved, MR closed).
    OBSOLETE = "obsolete"


# Events still waiting for the planner.
OPEN_EVENT_STATUSES = (EventStatus.NEW, EventStatus.UNMAPPED)


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    VERIFYING = "verifying"
    WAITING_APPROVAL = "waiting_approval"
    PUSHED = "pushed"
    DONE = "done"
    NEEDS_HUMAN = "needs_human"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    CANCELLED = "cancelled"
    # Set on restart for jobs whose process died (see "Resume sicuro").
    INTERRUPTED = "interrupted"


class ThreadClass(StrEnum):
    CODE_CHANGE = "code_change"
    ANSWER_ONLY = "answer_only"
    DISAGREE = "disagree"
    NEEDS_HUMAN = "needs_human"


class ThreadReplyStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    DISCARDED = "discarded"


class HookDecision(StrEnum):
    APPROVE = "approve"
    BLOCK = "block"


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    gitlab_project_id: Mapped[int | None] = mapped_column(Integer, unique=True)
    path_with_namespace: Mapped[str] = mapped_column(String(512), unique=True)
    # None = no local clone found ("unmapped").
    local_path: Mapped[str | None] = mapped_column(String(1024))
    # True = local_path was set from the UI and the scanner must not touch it.
    local_path_manual: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # None = inherit DEFAULT_AUTONOMY from settings.
    autonomy_level: Mapped[str | None] = mapped_column(String(16))
    # User overrides (UI). None = use the value detected from the repo's CLAUDE.md.
    test_command: Mapped[str | None] = mapped_column(Text)
    lint_command: Mapped[str | None] = mapped_column(Text)
    detected_test_command: Mapped[str | None] = mapped_column(Text)
    detected_lint_command: Mapped[str | None] = mapped_column(Text)
    denied_paths_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    # The user's local git hooks (e.g. a global hooksPath) are not run in the agent's sessions:
    # for repos whose hooks fail on pre-existing problems. GitLab CI still checks.
    skip_git_hooks: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last scan could not fully resolve this repo (e.g. missing permission).
    last_scan_error: Mapped[str | None] = mapped_column(Text)


class MergeRequest(Base):
    __tablename__ = "merge_requests"
    __table_args__ = (UniqueConstraint("repo_id", "iid", name="uq_merge_requests_repo_id_iid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"), index=True)
    iid: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    web_url: Mapped[str] = mapped_column(String(1024))
    source_branch: Mapped[str] = mapped_column(String(512))
    target_branch: Mapped[str] = mapped_column(String(512))
    head_sha: Mapped[str | None] = mapped_column(String(64))
    is_draft: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    head_pipeline_id: Mapped[int | None] = mapped_column(Integer)
    head_pipeline_status: Mapped[str | None] = mapped_column(String(32))
    detailed_merge_status: Mapped[str | None] = mapped_column(String(64))
    # GitLab's own flag: `detailed_merge_status` shows only the first failing check, so
    # a Draft MR with conflicts reads `draft_status`.
    has_conflicts: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    active_threads_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Why the MR is skipped by the poller (draft, no-autofix label, fork); None = watched.
    paused_reason: Mapped[str | None] = mapped_column(Text)
    # False once the MR is no longer in my open MRs (merged/closed).
    is_open: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    is_fork: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    labels_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    gitlab_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # None for branch_ci_failed: those are identified by repo_id + ref.
    mr_id: Mapped[int | None] = mapped_column(
        ForeignKey("merge_requests.id", ondelete="CASCADE"), index=True
    )
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"), index=True)
    ref: Mapped[str | None] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(128), unique=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    source: Mapped[str] = mapped_column(String(16))
    todo_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(32), default=EventStatus.NEW, server_default=EventStatus.NEW.value, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # When the event left the open states (e.g. became obsolete).
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The job that works on this event (status merged_into_job): max 1 job per fingerprint.
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), index=True
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # None for jobs on a branch without MR (branch_ci_failed).
    mr_id: Mapped[int | None] = mapped_column(
        ForeignKey("merge_requests.id", ondelete="CASCADE"), index=True
    )
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"), index=True)
    ref: Mapped[str | None] = mapped_column(String(512))
    kinds_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    status: Mapped[str] = mapped_column(
        String(32), default=JobStatus.QUEUED, server_default=JobStatus.QUEUED.value, index=True
    )
    worktree_path: Mapped[str | None] = mapped_column(String(1024))
    base_sha: Mapped[str | None] = mapped_column(String(64))
    result_sha: Mapped[str | None] = mapped_column(String(64))
    # Session id of the agent CLI (Pi: the session file path, hence the length).
    agent_session_id: Mapped[str | None] = mapped_column(String(1024))
    # Which agent driver ran (or will run) the job.
    driver: Mapped[str] = mapped_column(String(16), default="claude", server_default="claude")
    # Model reported by the session (stream-json init message).
    model: Mapped[str | None] = mapped_column(String(128))
    # PID of the agent process while it runs (resume after a restart, step 11).
    pid: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)
    needs_human_reason: Mapped[str | None] = mapped_column(Text)
    # Why the job failed (session error, invalid result.json, timeout...).
    error: Mapped[str | None] = mapped_column(Text)
    # The validated result.json written by the agent.
    result_json: Mapped[str | None] = mapped_column(Text)
    # Every commit the orchestrator pushed (F8: commits not in here are human commits).
    pushed_commits_json: Mapped[str | None] = mapped_column(Text)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Output tail of the orchestrator's own run of the repo test command (F7.4).
    test_output: Mapped[str | None] = mapped_column(Text)
    num_turns: Mapped[int | None] = mapped_column(Integer)
    diff_lines: Mapped[int | None] = mapped_column(Integer)
    files_changed: Mapped[int | None] = mapped_column(Integer)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    tokens_cache: Mapped[int | None] = mapped_column(Integer)
    cost_usd_estimate: Mapped[float | None] = mapped_column(Float)
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # The interrupted job this one replaces after a restart (rescheduled only once).
    retry_of: Mapped[int | None] = mapped_column(Integer)
    # Patch of earlier, uncommitted work applied (staged) before the session starts.
    seed_patch: Mapped[str | None] = mapped_column(String(1024))
    # When the planner (or a manual start) created the job: MAX_JOBS_PER_MR_PER_DAY.
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# `job_events.type` of the orchestrator's own notes (not from the agent's stream).
ORCHESTRATOR_EVENT = "orchestrator"


class JobEvent(Base):
    """One entry of the claude stream-json session, for the live view."""

    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    type: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")


class JobThread(Base):
    __tablename__ = "job_threads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    discussion_id: Mapped[str] = mapped_column(String(64))
    # `class` is a Python keyword: attribute name differs from the column name.
    thread_class: Mapped[str] = mapped_column("class", String(32))
    reply_markdown: Mapped[str | None] = mapped_column(Text)
    published_note_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(
        String(16), default=ThreadReplyStatus.DRAFT, server_default=ThreadReplyStatus.DRAFT.value
    )
    # Last author of the thread when the job started (the reviewer being answered).
    author: Mapped[str | None] = mapped_column(String(255))
    # The agent's commits for a code_change reply.
    commits_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why an automatic publish failed (the reply stays a draft).
    error: Mapped[str | None] = mapped_column(Text)


class RetryRequester(StrEnum):
    """Who asked for a CI job retry (F3.3)."""

    TRIAGE = "triage"  # infrastructure failure_reason
    AGENT = "agent"  # session outcome `retry_ci`: transient failure outside the code
    MANUAL = "manual"  # `Rilancia job CI` from the dashboard


class CiJobRetry(Base):
    """One automatic retry per CI job (F3.3).

    Written *before* calling GitLab, so a crash can never cause a second retry.
    A job keeps its name across attempts: (pipeline_id, job_name) identifies it.
    """

    __tablename__ = "ci_job_retries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(Integer)
    ci_job_id: Mapped[int] = mapped_column(Integer, unique=True)
    pipeline_id: Mapped[int | None] = mapped_column(Integer, index=True)
    job_name: Mapped[str | None] = mapped_column(String(255))
    # The attempt created by the retry; None until GitLab answers.
    new_ci_job_id: Mapped[int | None] = mapped_column(Integer)
    retried_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Final status of the new attempt (success/failed/canceled...), None while pending.
    result_status: Mapped[str | None] = mapped_column(String(32))
    requested_by: Mapped[str] = mapped_column(
        String(16), default=RetryRequester.TRIAGE, server_default=RetryRequester.TRIAGE.value
    )


class CiJobDecision(StrEnum):
    AGENT = "agent"  # script_failure: candidate for an agent session (step 7)
    RETRIED = "retried"  # infrastructure failure, retried once now
    RETRY_SUGGESTED = "retry_suggested"  # infrastructure failure, autonomy forbids acting
    GATE = "gate"  # job that fails on purpose until a human acts (approval...)
    NEEDS_HUMAN = "needs_human"  # failed again after retry, or unknown failure reason
    IGNORED = "ignored"  # allow_failure


class CiTriageOutcome(StrEnum):
    AGENT = "agent"
    RETRYING = "retrying"
    WAITING = "waiting"  # only gate jobs failed
    RETRY_SUGGESTED = "retry_suggested"
    NEEDS_HUMAN = "needs_human"


class CiFailure(Base):
    """A failed job of the pipeline behind a CI event, with its triage decision."""

    __tablename__ = "ci_failures"
    __table_args__ = (
        UniqueConstraint("event_id", "ci_job_id", name="uq_ci_failures_event_id_ci_job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int] = mapped_column(Integer)
    pipeline_id: Mapped[int] = mapped_column(Integer)
    ci_job_id: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(255))
    stage: Mapped[str | None] = mapped_column(String(255))
    failure_reason: Mapped[str | None] = mapped_column(String(64))
    allow_failure: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    web_url: Mapped[str | None] = mapped_column(String(1024))
    decision: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)
    # Cleaned, truncated trace (untrusted). Only for agent candidates.
    log_excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HookDecisionRecord(Base):
    __tablename__ = "hook_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    tool_name: Mapped[str] = mapped_column(String(128))
    tool_input_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)


class HookToken(Base):
    __tablename__ = "hook_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    # Only the hash is stored; the raw token lives in the generated hook scripts.
    token_hash: Mapped[str] = mapped_column(String(128), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AppSetting(Base):
    """Runtime key/value settings (paused, quiet_hours, overrides). Never secrets."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
