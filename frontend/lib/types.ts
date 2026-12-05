// Mirrors the Pydantic response models in backend/app/api/schemas.py.

export interface GitLabUser {
  id: number;
  username: string;
  name: string;
  web_url: string | null;
}

export interface GitLabStatus {
  configured: boolean;
  reachable: boolean;
  url: string;
  version: string | null;
  revision: string | null;
  user: GitLabUser | null;
  error: string | null;
}

export interface MergeRequest {
  id: number;
  iid: number;
  project_id: number | null;
  project_path: string;
  title: string;
  web_url: string;
  source_branch: string;
  target_branch: string;
  draft: boolean;
  head_sha: string | null;
  head_pipeline_id: number | null;
  head_pipeline_status: string | null;
  detailed_merge_status: string | null;
  has_conflicts: boolean;
  active_threads_count: number;
  labels: string[];
  is_fork: boolean;
  no_autofix: boolean;
  paused_reason: string | null;
  gitlab_updated_at: string | null;
  last_reconciled_at: string | null;
  repo_id: number;
  repo_status: RepoStatus;
  clone_command: string | null;
  open_event_kinds: EventKind[];
  ci_triage_outcome: CiTriageOutcome | null;
}

export type CiTriageOutcome = "agent" | "retrying" | "waiting" | "retry_suggested" | "needs_human";
export type CiJobDecision =
  | "agent"
  | "retried"
  | "retry_suggested"
  | "gate"
  | "needs_human"
  | "ignored";

export interface CiFailure {
  id: number;
  project_id: number;
  pipeline_id: number;
  ci_job_id: number;
  name: string;
  stage: string | null;
  failure_reason: string | null;
  allow_failure: boolean;
  web_url: string | null;
  decision: CiJobDecision;
  reason: string | null;
  // Untrusted CI output: render as plain text only.
  log_excerpt: string | null;
}

export type EventKind = "ci_failed" | "branch_ci_failed" | "review_threads" | "conflict";
export type EventStatus =
  | "new"
  | "queued"
  | "merged_into_job"
  | "ignored"
  | "unmapped"
  | "obsolete";

export interface AppEvent {
  id: number;
  kind: EventKind;
  status: EventStatus;
  source: "todo" | "reconcile";
  fingerprint: string;
  repo_id: number;
  project_path: string;
  mr_id: number | null;
  mr_iid: number | null;
  ref: string | null;
  todo_id: number | null;
  // Shape depends on `kind` (pipeline_id/pipeline_url/sha, threads, ...).
  payload: Record<string, unknown>;
  created_at: string;
  closed_at: string | null;
  // The job working on this event (status merged_into_job).
  job_id: number | null;
}

export interface AppEventDetail extends AppEvent {
  ci_failures: CiFailure[];
  // Open CI event without job, with failed jobs not yet retried.
  can_retry_ci: boolean;
}

export interface LoopStatus {
  name: "todos" | "reconcile" | "branch_pipelines" | "ci_triage" | "worktree_cleanup" | "planner";
  interval_seconds: number;
  runs: number;
  running: boolean;
  last_started_at: string | null;
  last_finished_at: string | null;
  last_error: string | null;
  last_summary: Record<string, unknown> | null;
}

export interface PollerStatus {
  enabled: boolean;
  started: boolean;
  loops: LoopStatus[];
}

export type RepoStatus = "ok" | "unmapped" | "missing" | "unresolved" | "disabled";
export type AutonomyLevel = "observe" | "propose" | "push" | "full";

export interface Repo {
  id: number;
  gitlab_project_id: number | null;
  path_with_namespace: string;
  web_url: string;
  status: RepoStatus;
  clone_command: string | null;
  local_path: string | null;
  local_path_manual: boolean;
  enabled: boolean;
  autonomy_level: AutonomyLevel | null;
  effective_autonomy: AutonomyLevel;
  test_command: string | null;
  lint_command: string | null;
  detected_test_command: string | null;
  detected_lint_command: string | null;
  effective_test_command: string | null;
  effective_lint_command: string | null;
  denied_paths: string[];
  skip_git_hooks: boolean;
  last_scanned_at: string | null;
  last_scan_error: string | null;
}

export type RepoUpdate = Partial<{
  local_path: string | null;
  enabled: boolean;
  autonomy_level: AutonomyLevel | null;
  test_command: string | null;
  lint_command: string | null;
  denied_paths: string[];
  skip_git_hooks: boolean;
}>;

export interface ScanSummary {
  discovered: number;
  created: number;
  mapped: number;
  unmapped: number;
  unresolved: number;
  errors: string[];
}

export type WorktreeState = "active" | "kept" | "expired" | "finished" | "orphan";

export interface Worktree {
  repo_id: number;
  project_path: string;
  name: string;
  path: string;
  head: string | null;
  job_id: number | null;
  job_status: string | null;
  job_ended_at: string | null;
  state: WorktreeState;
  expires_at: string | null;
}

export interface WorktreeList {
  worktrees: Worktree[];
  errors: string[];
}

export interface WorktreeCleanup {
  worktrees: number;
  removed: number;
  kept: number;
  orphans: number;
  errors: string[];
}

export type JobStatus =
  | "queued"
  | "running"
  | "verifying"
  | "waiting_approval"
  | "pushed"
  | "done"
  | "needs_human"
  | "failed"
  | "superseded"
  | "cancelled"
  | "interrupted";

// retry_ci: transient CI failure, the orchestrator retried the jobs on GitLab.
export type JobOutcome = "fixed" | "partially_fixed" | "not_fixable" | "needs_human" | "retry_ci";

export interface Job {
  id: number;
  status: JobStatus;
  kinds: EventKind[];
  repo_id: number;
  project_path: string;
  mr_id: number | null;
  mr_iid: number | null;
  mr_title: string | null;
  mr_web_url: string | null;
  ref: string | null;
  worktree_path: string | null;
  base_sha: string | null;
  result_sha: string | null;
  agent_session_id: string | null;
  driver: "claude" | "pi";
  model: string | null;
  outcome: JobOutcome | null;
  summary: string | null;
  needs_human_reason: string | null;
  error: string | null;
  diff_lines: number | null;
  files_changed: number | null;
  tokens_in: number | null;
  tokens_out: number | null;
  tokens_cache: number | null;
  cost_usd_estimate: number | null;
  num_turns: number | null;
  attempt: number;
  started_at: string | null;
  ended_at: string | null;
  pushed_at: string | null;
  pushed_commits: string[];
}

export interface JobCommit {
  sha: string;
  subject: string;
  co_author: string | null;
  is_merge: boolean;
}

export interface JobInspection {
  head: string | null;
  commits: JobCommit[];
  diff_lines: number;
  files_changed: number;
  paths: string[];
  dirty: string[];
  warnings: string[];
}

export interface HookBlock {
  ts: string;
  tool_name: string;
  tool_input: string;
  reason: string | null;
}

export interface JobDetail extends Job {
  event_ids: number[];
  // result.json written by the agent (untrusted text: render as plain text).
  result: {
    outcome: JobOutcome;
    summary: string;
    commits: string[];
    tests: { command: string | null; passed: boolean | null; output_tail: string | null } | null;
  } | null;
  inspection: JobInspection | null;
  hook_decisions: number;
  hook_blocks: HookBlock[];
  // Tail of the orchestrator's own run of the repo test command.
  test_output: string | null;
  effective_autonomy: AutonomyLevel;
  // Held only by the diff guard: "Consenti approvazione" is available.
  can_allow_approval: boolean;
  // Stopped with failed CI jobs not yet retried: "Rilancia job CI" is available.
  can_retry_ci: boolean;
  threads: JobThread[];
}

export type ThreadClass = "code_change" | "answer_only" | "disagree" | "needs_human";
export type ThreadReplyStatus = "draft" | "published" | "discarded";

export interface JobThread {
  id: number;
  discussion_id: string;
  thread_class: ThreadClass;
  // Written by the agent from untrusted comments: render as plain text.
  reply_markdown: string | null;
  status: ThreadReplyStatus;
  author: string | null;
  commits: string[];
  published_note_id: number | null;
  published_at: string | null;
  note_url: string | null;
  error: string | null;
}

export interface JobStreamEvent {
  id: number;
  ts: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface JobDiff {
  available: boolean;
  base_sha: string | null;
  head_sha: string | null;
  diff: string;
  truncated: boolean;
  reason: string | null;
}

export interface AgentStatus {
  paused: boolean;
  max_parallel_sessions: number;
  active_job_ids: number[];
  running_job_ids: number[];
  driver: "claude" | "pi";
  model: string | null;
  // Why the driver's CLI cannot run sessions (failed startup check); null = it can.
  unavailable_reason: string | null;
  quiet_hours: string | null;
  quiet_now: boolean;
  max_jobs_per_mr_per_day: number;
  last_recovery: {
    killed: number[];
    interrupted: number[];
    rescheduled: Record<string, number>;
    needs_human: number[];
    resume_publish: number[];
    queued: number[];
  } | null;
}
