from __future__ import annotations

from app.events import fingerprints


def test_ci_failed_is_keyed_by_pipeline() -> None:
    assert fingerprints.ci_failed(310, 42, 9) == "ci_failed:310:42:9"
    assert fingerprints.ci_failed(310, 42, 9) != fingerprints.ci_failed(310, 42, 10)


def test_review_threads_ignores_order_but_not_new_replies() -> None:
    a = fingerprints.review_threads(310, 42, [("d1", 1), ("d2", 5)])
    b = fingerprints.review_threads(310, 42, [("d2", 5), ("d1", 1)])
    replied = fingerprints.review_threads(310, 42, [("d1", 1), ("d2", 6)])
    assert a == b
    assert a != replied


def test_branch_fingerprint_fits_the_column_for_long_branch_names() -> None:
    fp = fingerprints.branch_ci_failed(310, "feat/" + "x" * 400, 9)
    assert len(fp) <= 128
    assert fp != fingerprints.branch_ci_failed(310, "feat/other", 9)


def test_conflict_changes_when_target_moves() -> None:
    a = fingerprints.conflict(310, 42, "a" * 40, "b" * 40)
    b = fingerprints.conflict(310, 42, "a" * 40, "c" * 40)
    assert a != b
