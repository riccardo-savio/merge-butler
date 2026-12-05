"""Active thread rules (F4): every combination of marker, author and resolution."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.events.threads import active_threads, is_bot_username
from app.gitlab.schemas import GitLabDiscussion
from tests.factories import ME, NOW, REVIEWER, bot_reply, discussion, note

SINCE = NOW - timedelta(hours=24)


def active_ids(*discussions: dict[str, object], since=SINCE) -> list[str]:  # noqa: ANN001
    parsed = [GitLabDiscussion.model_validate(d) for d in discussions]
    return [t.discussion_id for t in active_threads(parsed, ME["id"], since)]


def test_unresolved_thread_whose_last_note_is_from_a_reviewer_is_active() -> None:
    assert active_ids(discussion("d1", note(1, REVIEWER))) == ["d1"]


def test_resolved_thread_is_not_active() -> None:
    assert active_ids(discussion("d1", note(1, REVIEWER, resolved=True))) == []


def test_my_manual_reply_hands_the_thread_to_a_human() -> None:
    thread = discussion("d1", note(1, REVIEWER), note(2, ME, body="ci penso io"))
    assert active_ids(thread) == []


def test_bot_reply_waits_for_the_reviewer() -> None:
    assert active_ids(discussion("d1", note(1, REVIEWER), bot_reply(2))) == []


def test_reviewer_answering_the_bot_reactivates_the_thread() -> None:
    thread = discussion("d1", note(1, REVIEWER), bot_reply(2), note(3, REVIEWER, body="no"))
    threads = active_threads([GitLabDiscussion.model_validate(thread)], ME["id"], SINCE)
    assert [(t.discussion_id, t.last_note_id, t.notes_count) for t in threads] == [("d1", 3, 3)]


def test_system_notes_are_ignored() -> None:
    only_system = discussion("d1", note(1, REVIEWER, system=True, resolvable=False))
    trailing_system = discussion(
        "d2", note(1, REVIEWER), note(2, ME), note(3, REVIEWER, system=True, resolvable=False)
    )
    assert active_ids(only_system, trailing_system) == []


@pytest.mark.parametrize(("age_hours", "active"), [(1, True), (48, False)])
def test_general_comment_counts_only_after_the_baseline(age_hours: int, active: bool) -> None:
    comment = discussion(
        "g1", note(1, REVIEWER, resolvable=False, age=timedelta(hours=age_hours)), individual=True
    )
    assert active_ids(comment) == (["g1"] if active else [])


def test_my_own_general_comment_is_not_active() -> None:
    comment = discussion("g1", note(1, ME, resolvable=False), individual=True)
    assert active_ids(comment) == []


def test_non_resolvable_conversation_with_replies_is_not_active() -> None:
    conversation = discussion(
        "g1", note(1, REVIEWER, resolvable=False), note(2, REVIEWER, resolvable=False)
    )
    assert active_ids(conversation) == []


def test_diff_position_is_reported() -> None:
    thread = discussion("d1", note(1, REVIEWER, position={"new_path": "a.py", "new_line": 3}))
    parsed = [GitLabDiscussion.model_validate(thread)]
    assert active_threads(parsed, ME["id"], SINCE)[0].has_position is True


@pytest.mark.parametrize(
    ("username", "bot"),
    [
        ("project_310_bot", True),
        ("project_310_bot_1a2b3c", True),
        ("group_12_bot_ff00", True),
        ("ghost", True),
        ("alert-bot", True),
        ("jdoe", False),
        ("robot-fan", False),
        ("project_lead", False),
    ],
)
def test_bot_usernames(username: str, bot: bool) -> None:
    assert is_bot_username(username) is bot
