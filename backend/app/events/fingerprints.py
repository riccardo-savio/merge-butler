"""Deterministic event fingerprints (F2 "Dedup"): a fingerprint seen once never repeats."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from app.db.models import EventKind


def ci_failed(project_id: int, mr_iid: int, pipeline_id: int) -> str:
    return f"{EventKind.CI_FAILED}:{project_id}:{mr_iid}:{pipeline_id}"


def branch_ci_failed(project_id: int, ref: str, pipeline_id: int) -> str:
    # The branch name can be long: hash it to stay within the column size.
    ref_hash = hashlib.sha256(ref.encode()).hexdigest()[:16]
    return f"{EventKind.BRANCH_CI_FAILED}:{project_id}:{ref_hash}:{pipeline_id}"


def review_threads(project_id: int, mr_iid: int, threads: Iterable[tuple[str, int]]) -> str:
    """`threads` = (discussion_id, last_note_id): a new reply changes the fingerprint."""
    material = ",".join(sorted(f"{d}:{n}" for d, n in threads))
    digest = hashlib.sha256(material.encode()).hexdigest()[:32]
    return f"{EventKind.REVIEW_THREADS}:{project_id}:{mr_iid}:{digest}"


def conflict(project_id: int, mr_iid: int, mr_sha: str, target_branch_sha: str) -> str:
    return f"{EventKind.CONFLICT}:{project_id}:{mr_iid}:{mr_sha[:12]}:{target_branch_sha[:12]}"
