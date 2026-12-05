"""Typed subsets of GitLab REST API responses (v4, CE 19.x).

Only the fields we use are declared; everything else is ignored so
upstream additions never break parsing.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class _GitLabModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class GitLabVersion(_GitLabModel):
    version: str
    revision: str | None = None


class GitLabUser(_GitLabModel):
    id: int
    username: str
    name: str
    state: str | None = None
    web_url: str | None = None
    avatar_url: str | None = None
    bot: bool = False


class GitLabProject(_GitLabModel):
    id: int
    path_with_namespace: str
    web_url: str
    default_branch: str | None = None
    ssh_url_to_repo: str | None = None
    archived: bool = False


class GitLabReferences(_GitLabModel):
    short: str | None = None
    relative: str | None = None
    # e.g. "group/subgroup/project!42"
    full: str | None = None


class GitLabMergeRequest(_GitLabModel):
    """An item of `GET /merge_requests` (list endpoint).

    The list endpoint does not include `head_pipeline`; that comes from the
    single-MR endpoint used by the reconcile loop (step 3).
    """

    id: int
    iid: int
    project_id: int
    source_project_id: int | None = None
    target_project_id: int | None = None
    title: str
    state: str
    web_url: str
    source_branch: str
    target_branch: str
    sha: str | None = None
    draft: bool = False
    detailed_merge_status: str | None = None
    has_conflicts: bool = False
    labels: list[str] = Field(default_factory=list)
    author: GitLabUser
    references: GitLabReferences = Field(default_factory=GitLabReferences)
    user_notes_count: int = 0
    created_at: datetime
    updated_at: datetime

    @property
    def project_path(self) -> str | None:
        """`path_with_namespace` derived from `references.full` (no extra API call)."""
        full = self.references.full
        if not full or "!" not in full:
            return None
        return full.rsplit("!", 1)[0]


class GitLabPipeline(_GitLabModel):
    id: int
    project_id: int | None = None
    sha: str
    # Branch name, tag name or "refs/merge-requests/<iid>/head".
    ref: str
    status: str
    source: str | None = None
    web_url: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class GitLabMergeRequestDetail(GitLabMergeRequest):
    """`GET /projects/:id/merge_requests/:iid`: adds the head pipeline."""

    head_pipeline: GitLabPipeline | None = None


class GitLabNote(_GitLabModel):
    id: int
    body: str = ""
    author: GitLabUser
    created_at: datetime
    system: bool = False
    resolvable: bool = False
    resolved: bool | None = None
    type: str | None = None
    # Diff position (new_path, new_line, old_line, head_sha...) for diff comments.
    position: dict[str, object] | None = None


class GitLabDiscussion(_GitLabModel):
    id: str
    individual_note: bool = False
    notes: list[GitLabNote] = Field(default_factory=list)


class GitLabReviewer(_GitLabModel):
    """`GET /merge_requests/:iid/reviewers`: state is e.g. unreviewed, reviewed,
    requested_changes, approved."""

    user: GitLabUser
    state: str | None = None


class GitLabTodoProject(_GitLabModel):
    id: int
    path_with_namespace: str


class GitLabTodoTarget(_GitLabModel):
    iid: int | None = None
    project_id: int | None = None
    author: GitLabUser | None = None


class GitLabTodo(_GitLabModel):
    id: int
    action_name: str
    target_type: str
    target: GitLabTodoTarget
    project: GitLabTodoProject | None = None


class GitLabCommitRef(_GitLabModel):
    id: str


class GitLabBranch(_GitLabModel):
    name: str
    protected: bool = False
    commit: GitLabCommitRef


class GitLabProtectedBranch(_GitLabModel):
    # May be a wildcard such as "release/*".
    name: str


class GitLabMember(_GitLabModel):
    id: int
    username: str
    access_level: int
    state: str | None = None


class GitLabJobPipeline(_GitLabModel):
    id: int
    project_id: int | None = None
    ref: str | None = None
    sha: str | None = None


class GitLabJob(_GitLabModel):
    id: int
    name: str
    stage: str | None = None
    status: str
    # script_failure, runner_system_failure, stuck_or_timeout_failure, ... (None if not failed)
    failure_reason: str | None = None
    allow_failure: bool = False
    web_url: str | None = None
    pipeline: GitLabJobPipeline


class GitLabDownstreamPipeline(_GitLabModel):
    id: int
    project_id: int
    status: str | None = None


class GitLabBridge(_GitLabModel):
    id: int
    name: str
    downstream_pipeline: GitLabDownstreamPipeline | None = None
