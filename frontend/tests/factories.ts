import type { AppEvent, AppEventDetail, Job, JobThread, MergeRequest, Repo } from "@/lib/types";

export function mr(overrides: Partial<MergeRequest> = {}): MergeRequest {
  return {
    id: 1,
    iid: 1,
    project_id: 10,
    project_path: "team/a",
    title: "t",
    web_url: "https://gitlab.test/team/a/-/merge_requests/1",
    source_branch: "feat/x",
    target_branch: "main",
    draft: false,
    head_sha: null,
    head_pipeline_id: null,
    head_pipeline_status: null,
    detailed_merge_status: "mergeable",
    has_conflicts: false,
    active_threads_count: 0,
    labels: [],
    is_fork: false,
    no_autofix: false,
    paused_reason: null,
    gitlab_updated_at: "2026-10-28T10:00:00Z",
    last_reconciled_at: null,
    repo_id: 1,
    repo_status: "ok",
    clone_command: null,
    open_event_kinds: [],
    ci_triage_outcome: null,
    ...overrides,
  };
}

export function event(overrides: Partial<AppEvent> = {}): AppEvent {
  return {
    id: 1,
    kind: "ci_failed",
    status: "new",
    source: "reconcile",
    fingerprint: "fp",
    repo_id: 1,
    project_path: "team/platform/search-api",
    mr_id: null,
    mr_iid: null,
    ref: null,
    todo_id: null,
    payload: {},
    created_at: "2026-10-28T10:00:00Z",
    closed_at: null,
    job_id: null,
    ...overrides,
  };
}

export function eventDetail(overrides: Partial<AppEventDetail> = {}): AppEventDetail {
  return { ...event(), ci_failures: [], can_retry_ci: false, ...overrides };
}

export function job(overrides: Partial<Job> = {}): Job {
  return {
    id: 1,
    status: "queued",
    kinds: ["ci_failed"],
    repo_id: 1,
    project_path: "team/app",
    mr_id: 1,
    mr_iid: 7,
    mr_title: "Fix",
    mr_web_url: null,
    ref: "feat/x",
    worktree_path: null,
    base_sha: null,
    result_sha: null,
    agent_session_id: null,
    driver: "claude",
    model: null,
    outcome: null,
    summary: null,
    needs_human_reason: null,
    error: null,
    diff_lines: null,
    files_changed: null,
    tokens_in: null,
    tokens_out: null,
    tokens_cache: null,
    cost_usd_estimate: null,
    num_turns: null,
    attempt: 1,
    started_at: null,
    ended_at: null,
    pushed_at: null,
    pushed_commits: [],
    ...overrides,
  };
}

export function thread(overrides: Partial<JobThread> = {}): JobThread {
  return {
    id: 1,
    discussion_id: "abcdef0123456789",
    thread_class: "answer_only",
    reply_markdown: "Fatto, grazie.",
    status: "draft",
    author: "mario",
    commits: [],
    published_note_id: null,
    published_at: null,
    note_url: null,
    error: null,
    ...overrides,
  };
}

export function repo(overrides: Partial<Repo> = {}): Repo {
  return {
    id: 1,
    gitlab_project_id: 10,
    path_with_namespace: "team/app",
    web_url: "https://gitlab.test/team/app",
    status: "ok",
    clone_command: null,
    local_path: "/src/app",
    local_path_manual: false,
    enabled: true,
    autonomy_level: null,
    effective_autonomy: "propose",
    test_command: null,
    lint_command: null,
    detected_test_command: null,
    detected_lint_command: null,
    effective_test_command: null,
    effective_lint_command: null,
    denied_paths: [],
    skip_git_hooks: false,
    last_scanned_at: null,
    last_scan_error: null,
    ...overrides,
  };
}
