"""Push of the agent's commits, done only by the orchestrator (F7.6).

    git -C <worktree> push --porcelain origin <sha>:refs/heads/<branch>

Never `--force`. Rechecked right before pushing:
- the branch is not protected (local PROTECTED_BRANCH_PATTERNS + GitLab);
- the MR is still open and its head is still the one the job started from;
- the remote branch is still at that head (fetched now). If it already sits on
  the job's result (a restart after a successful push) nothing is pushed again.
A rejected push (remote moved in the meantime) never turns into a forced one:
the job is `superseded` and the reconcile looks at the MR again.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path

from loguru import logger

from app.config import Settings
from app.errors import AppError
from app.git_ops.runner import NETWORK_TIMEOUT_SEC, run_git
from app.git_ops.worktree import check_branch_name
from app.gitlab import GitLabClient


class PushOutcome(StrEnum):
    PUSHED = "pushed"
    ALREADY_PUSHED = "already_pushed"
    SUPERSEDED = "superseded"  # the branch / MR moved: someone else's work is newer
    REFUSED = "refused"  # protected branch: never pushed, a human decides
    ERROR = "error"  # network, GitLab or git failure: nothing changed, may be retried


@dataclass(frozen=True, slots=True)
class PushResult:
    outcome: PushOutcome
    message: str

    @property
    def pushed(self) -> bool:
        return self.outcome in (PushOutcome.PUSHED, PushOutcome.ALREADY_PUSHED)


@dataclass(frozen=True, slots=True)
class PushRequest:
    repo_path: Path
    worktree: Path
    project_id: int
    branch: str
    base_sha: str
    head_sha: str
    mr_iid: int | None


def _matches(branch: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(branch, pattern) for pattern in patterns)


async def _protected_reason(
    gitlab: GitLabClient, settings: Settings, req: PushRequest
) -> str | None:
    if _matches(req.branch, settings.protected_branch_patterns_list):
        return f"{req.branch} è un branch protetto (PROTECTED_BRANCH_PATTERNS)"
    protected = await gitlab.list_protected_branches(req.project_id)
    if _matches(req.branch, [p.name for p in protected]):
        return f"{req.branch} è protetto su GitLab"
    return None


async def push_commits(gitlab: GitLabClient, settings: Settings, req: PushRequest) -> PushResult:
    log = logger.bind(project=req.project_id, branch=req.branch)
    try:
        await check_branch_name(req.repo_path, req.branch)
        if reason := await _protected_reason(gitlab, settings, req):
            return PushResult(PushOutcome.REFUSED, reason)
        if req.mr_iid is not None:
            mr = await gitlab.get_merge_request(req.project_id, req.mr_iid)
            if mr.state != "opened":
                return PushResult(PushOutcome.SUPERSEDED, f"la MR è {mr.state}")
            if mr.source_branch != req.branch:
                return PushResult(PushOutcome.SUPERSEDED, "il source branch della MR è cambiato")
            if mr.sha not in (req.base_sha, req.head_sha):
                return PushResult(
                    PushOutcome.SUPERSEDED,
                    f"la MR è avanzata a {(mr.sha or '?')[:12]} durante il job",
                )
    except AppError as exc:
        return PushResult(PushOutcome.ERROR, f"verifica su GitLab non riuscita: {exc.message}")

    ref = f"refs/remotes/origin/{req.branch}"
    fetch = await run_git(
        req.repo_path,
        "fetch",
        "--no-tags",
        "origin",
        f"+refs/heads/{req.branch}:{ref}",
        time_limit=NETWORK_TIMEOUT_SEC,
    )
    if not fetch.ok:
        return PushResult(PushOutcome.ERROR, f"git fetch non riuscito: {fetch.stderr[-500:]}")
    remote = (await run_git(req.repo_path, "rev-parse", ref)).stdout
    if remote == req.head_sha:
        return PushResult(PushOutcome.ALREADY_PUSHED, "il branch remoto contiene già i commit")
    if remote != req.base_sha:
        return PushResult(
            PushOutcome.SUPERSEDED, f"origin/{req.branch} è avanzato a {remote[:12]} durante il job"
        )

    push = await run_git(
        req.worktree,
        "push",
        "--porcelain",
        "origin",
        f"{req.head_sha}:refs/heads/{req.branch}",
        time_limit=NETWORK_TIMEOUT_SEC,
    )
    if push.ok:
        log.info("Pushed {sha} to {branch}", sha=req.head_sha[:12], branch=req.branch)
        return PushResult(PushOutcome.PUSHED, f"pushato {req.head_sha[:12]} su {req.branch}")
    output = f"{push.stdout}\n{push.stderr}"
    if "[rejected]" in output or "non-fast-forward" in output or "fetch first" in output:
        return PushResult(
            PushOutcome.SUPERSEDED, f"push rifiutato: il remote è avanzato ({req.branch})"
        )
    return PushResult(PushOutcome.ERROR, f"git push non riuscito: {push.stderr[-500:]}")
