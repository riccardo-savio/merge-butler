"""Builders for GitLab 19.x JSON payloads (shape taken from real gitlab.example.com responses)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.events.threads import BOT_MARKER

ME = {"id": 101, "username": "jdoe", "name": "Jane Doe", "state": "active"}
REVIEWER = {"id": 202, "username": "reviewer", "name": "Rev Iewer", "state": "active"}
GUEST = {"id": 303, "username": "guest", "name": "Guest User", "state": "active"}
BOT = {"id": 404, "username": "project_310_bot_1a2b3c", "name": "Bot", "state": "active"}

PROJECT_ID = 310
PROJECT_PATH = "team/platform/billing-api"
NOW = datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def note(
    note_id: int,
    author: dict[str, Any],
    *,
    body: str = "please fix",
    resolvable: bool = True,
    resolved: bool = False,
    system: bool = False,
    age: timedelta = timedelta(hours=1),
    position: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": note_id,
        "type": "DiffNote" if position else ("DiscussionNote" if resolvable else None),
        "body": body,
        "author": author,
        "created_at": iso(NOW - age),
        "system": system,
        "resolvable": resolvable,
        "resolved": resolved if resolvable else None,
        "position": position,
    }


def bot_reply(note_id: int) -> dict[str, Any]:
    return note(note_id, ME, body=f"🤖 Risposta automatica (mr-autofix): done\n{BOT_MARKER}")


def discussion(
    discussion_id: str, *notes: dict[str, Any], individual: bool = False
) -> dict[str, Any]:
    return {"id": discussion_id, "individual_note": individual, "notes": list(notes)}


def pipeline(
    pipeline_id: int,
    *,
    sha: str = "a" * 40,
    ref: str = "feat/x",
    status: str = "failed",
    source: str = "push",
) -> dict[str, Any]:
    return {
        "id": pipeline_id,
        "iid": pipeline_id % 1000,
        "project_id": PROJECT_ID,
        "sha": sha,
        "ref": ref,
        "status": status,
        "source": source,
        "created_at": iso(NOW - timedelta(minutes=10)),
        "updated_at": iso(NOW - timedelta(minutes=5)),
        "web_url": f"https://gitlab.test/{PROJECT_PATH}/-/pipelines/{pipeline_id}",
    }


def merge_request(
    iid: int = 42,
    *,
    sha: str = "a" * 40,
    head_pipeline: dict[str, Any] | None = None,
    draft: bool = False,
    labels: list[str] | None = None,
    detailed_merge_status: str = "mergeable",
    has_conflicts: bool | None = None,
    state: str = "opened",
    author: dict[str, Any] = ME,
    source_project_id: int = PROJECT_ID,
    source_branch: str = "ABC-123",
) -> dict[str, Any]:
    return {
        "id": 5000 + iid,
        "iid": iid,
        "project_id": PROJECT_ID,
        "source_project_id": source_project_id,
        "target_project_id": PROJECT_ID,
        "title": f"MR {iid}",
        "state": state,
        "web_url": f"https://gitlab.test/{PROJECT_PATH}/-/merge_requests/{iid}",
        "source_branch": source_branch,
        "target_branch": "main",
        "sha": sha,
        "draft": draft,
        "detailed_merge_status": detailed_merge_status,
        "has_conflicts": (
            detailed_merge_status == "conflict" if has_conflicts is None else has_conflicts
        ),
        "labels": labels or [],
        "author": author,
        "references": {"full": f"{PROJECT_PATH}!{iid}"},
        "user_notes_count": 0,
        "created_at": iso(NOW - timedelta(days=2)),
        "updated_at": iso(NOW - timedelta(minutes=3)),
        "head_pipeline": head_pipeline,
    }


def member(user: dict[str, Any], access_level: int) -> dict[str, Any]:
    return {**user, "access_level": access_level}


def branch(name: str, sha: str = "a" * 40, protected: bool = False) -> dict[str, Any]:
    return {"name": name, "protected": protected, "commit": {"id": sha}}


def todo(todo_id: int, action: str, iid: int = 42, author: dict[str, Any] = ME) -> dict[str, Any]:
    return {
        "id": todo_id,
        "action_name": action,
        "target_type": "MergeRequest",
        "target": {"iid": iid, "project_id": PROJECT_ID, "author": author},
        "project": {"id": PROJECT_ID, "path_with_namespace": PROJECT_PATH},
        "state": "pending",
    }
