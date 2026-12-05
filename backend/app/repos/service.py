"""Repo mapping: GitLab project <-> local clone (F1).

The mapping is persisted in `repos` and refreshed by `scan_repos`, which:
1. registers the projects of my open MRs (their id comes with the MR);
2. finds local clones under REPO_ROOTS and links them by `path_with_namespace`;
3. resolves the GitLab id of clones without one (`GET /projects/:path`),
   needed later by the branch pipelines loop (F2c).
Manual overrides from the UI (`local_path_manual`) are never touched by a scan.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.base import utcnow
from app.db.models import AutonomyLevel, Repo
from app.errors import AppError, InvalidPathError, NotFoundError, ValidationError
from app.gitlab import GitLabClient
from app.gitlab.schemas import GitLabMergeRequest
from app.repos.agent_md import DetectedCommands, detect_commands_in_repo
from app.repos.discovery import discover_clones, is_repo_root, remote_project_paths

_scan_lock = asyncio.Lock()


class RepoStatus(StrEnum):
    OK = "ok"
    UNMAPPED = "unmapped"  # GitLab project with no local clone
    MISSING = "missing"  # local_path set but the folder is gone
    UNRESOLVED = "unresolved"  # local clone whose GitLab project id is unknown
    DISABLED = "disabled"


@dataclass(slots=True)
class ScanSummary:
    discovered: int = 0
    created: int = 0
    mapped: int = 0
    unmapped: int = 0
    unresolved: int = 0
    errors: list[str] = field(default_factory=list)


def gitlab_host(settings: Settings) -> str:
    return urlsplit(settings.gitlab_url).hostname or ""


def repo_status(repo: Repo) -> RepoStatus:
    if not repo.enabled:
        return RepoStatus.DISABLED
    if repo.local_path is None:
        return RepoStatus.UNMAPPED
    if not Path(repo.local_path).is_dir():
        return RepoStatus.MISSING
    if repo.gitlab_project_id is None:
        return RepoStatus.UNRESOLVED
    return RepoStatus.OK


def denied_paths(repo: Repo) -> list[str]:
    try:
        value = json.loads(repo.denied_paths_json)
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


async def _detect(local_path: str) -> DetectedCommands | None:
    """Commands from the clone's CLAUDE.md; None if the folder is gone."""

    def detect() -> DetectedCommands | None:
        path = Path(local_path)
        return detect_commands_in_repo(path) if path.is_dir() else None

    return await asyncio.to_thread(detect)


async def scan_repos(
    db: AsyncSession,
    gitlab: GitLabClient,
    settings: Settings,
    *,
    merge_requests: list[GitLabMergeRequest] | None = None,
) -> ScanSummary:
    """`merge_requests`: my open MRs if the caller already fetched them."""
    async with _scan_lock:
        return await _scan(db, gitlab, settings, merge_requests)


async def _scan(
    db: AsyncSession,
    gitlab: GitLabClient,
    settings: Settings,
    merge_requests: list[GitLabMergeRequest] | None,
) -> ScanSummary:
    summary = ScanSummary()
    host = gitlab_host(settings)
    clones = await discover_clones(settings.repo_roots_list, host)
    summary.discovered = len(clones)

    if merge_requests is None and gitlab.configured:
        try:
            merge_requests = await gitlab.list_my_open_merge_requests()
        except AppError as exc:
            summary.errors.append(f"Elenco MR non disponibile: {exc.message}")
    mr_projects = {mr.project_path: mr.project_id for mr in merge_requests or [] if mr.project_path}

    repos = list((await db.scalars(select(Repo))).all())
    by_path = {repo.path_with_namespace: repo for repo in repos}
    by_project_id = {repo.gitlab_project_id: repo for repo in repos if repo.gitlab_project_id}

    def get_or_create(path: str, project_id: int | None) -> Repo:
        repo = (by_project_id.get(project_id) if project_id else None) or by_path.get(path)
        if repo is None:
            repo = Repo(path_with_namespace=path, gitlab_project_id=project_id)
            db.add(repo)
            repos.append(repo)
            by_path[path] = repo
            summary.created += 1
        if project_id is not None and repo.gitlab_project_id is None:
            repo.gitlab_project_id = project_id
            by_project_id[project_id] = repo
        return repo

    for path, project_id in mr_projects.items():
        get_or_create(path, project_id)

    cloned_paths = set()
    for clone in clones:
        repo = get_or_create(clone.path_with_namespace, None)
        cloned_paths.add(clone.path_with_namespace)
        if not repo.local_path_manual:
            repo.local_path = str(clone.local_path)

    # Clones that disappeared from disk: forget the auto-detected path.
    for repo in repos:
        if not repo.local_path_manual and repo.path_with_namespace not in cloned_paths:
            repo.local_path = None

    now = utcnow()
    for repo in repos:
        repo.last_scan_error = None
        if repo.local_path and (detected := await _detect(repo.local_path)):
            repo.detected_test_command = detected.test
            repo.detected_lint_command = detected.lint
        if repo.local_path and repo.gitlab_project_id is None and gitlab.configured:
            try:
                project = await gitlab.get_project(repo.path_with_namespace)
            except AppError as exc:
                repo.last_scan_error = exc.message
            else:
                if project.id in by_project_id:
                    repo.last_scan_error = (
                        f"Progetto {project.id} già associato a "
                        f"{by_project_id[project.id].path_with_namespace}"
                    )
                else:
                    repo.gitlab_project_id = project.id
                    by_project_id[project.id] = repo
        repo.last_scanned_at = now

    await db.commit()

    for repo in repos:
        status = repo_status(repo)
        if repo.local_path is not None:
            summary.mapped += 1
        if status is RepoStatus.UNMAPPED:
            summary.unmapped += 1
        elif status is RepoStatus.UNRESOLVED:
            summary.unresolved += 1
    if summary.unresolved:
        first_error = next((r.last_scan_error for r in repos if r.last_scan_error), None)
        if first_error:
            summary.errors.append(f"{summary.unresolved} repo non risolti: {first_error}")
    logger.info(
        "Repo scan: {d} clones, {c} new, {m} mapped, {u} unmapped, {r} unresolved",
        d=summary.discovered,
        c=summary.created,
        m=summary.mapped,
        u=summary.unmapped,
        r=summary.unresolved,
    )
    return summary


async def list_repos(db: AsyncSession) -> list[Repo]:
    return list((await db.scalars(select(Repo).order_by(Repo.path_with_namespace))).all())


async def get_repo(db: AsyncSession, repo_id: int) -> Repo:
    repo = await db.get(Repo, repo_id)
    if repo is None:
        raise NotFoundError(f"Repo {repo_id} non trovato")
    return repo


def _check_local_path(raw: str, roots: list[Path]) -> Path:
    path = Path(raw).expanduser().resolve()
    if not any(path.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise InvalidPathError(f"{path} non è dentro REPO_ROOTS ({allowed})")
    if not path.is_dir() or not is_repo_root(path):
        raise InvalidPathError(f"{path} non è la radice di un repository git")
    return path


async def validate_local_path(raw: str, repo: Repo, settings: Settings) -> Path:
    """A manual override must be a real clone of this project inside REPO_ROOTS."""
    path = await asyncio.to_thread(_check_local_path, raw, settings.repo_roots_list)
    remotes = await remote_project_paths(path, gitlab_host(settings), origin_only=False)
    if repo.path_with_namespace not in remotes:
        found = ", ".join(remotes) or "nessun remote GitLab"
        raise InvalidPathError(
            f"{path} non è un clone di {repo.path_with_namespace} (remote: {found})",
            code="remote_mismatch",
        )
    return path


def _clean_denied_paths(items: list[str]) -> list[str]:
    cleaned: list[str] = []
    for item in items:
        value = item.strip()
        if not value:
            continue
        if value.startswith(("/", "~")) or ".." in Path(value).parts:
            raise ValidationError(f"Path vietato non valido: {value!r} (usa path relativi al repo)")
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def _clean_command(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


async def update_repo(
    db: AsyncSession, repo_id: int, changes: dict[str, Any], settings: Settings
) -> Repo:
    """Apply a partial update; keys absent from `changes` are left untouched.

    `local_path: None` drops the manual override and lets the next scan decide.
    """
    repo = await get_repo(db, repo_id)
    if "local_path" in changes:
        raw = changes["local_path"]
        if raw is None or not str(raw).strip():
            repo.local_path = None
            repo.local_path_manual = False
        else:
            repo.local_path = str(await validate_local_path(str(raw), repo, settings))
            repo.local_path_manual = True
            if detected := await _detect(repo.local_path):
                repo.detected_test_command = detected.test
                repo.detected_lint_command = detected.lint
    if "enabled" in changes:
        repo.enabled = bool(changes["enabled"])
    if "autonomy_level" in changes:
        level = changes["autonomy_level"]
        repo.autonomy_level = AutonomyLevel(level).value if level is not None else None
    if "test_command" in changes:
        repo.test_command = _clean_command(changes["test_command"])
    if "lint_command" in changes:
        repo.lint_command = _clean_command(changes["lint_command"])
    if "skip_git_hooks" in changes:
        repo.skip_git_hooks = bool(changes["skip_git_hooks"])
    if "denied_paths" in changes:
        repo.denied_paths_json = json.dumps(_clean_denied_paths(changes["denied_paths"] or []))
    await db.commit()
    await db.refresh(repo)
    return repo
