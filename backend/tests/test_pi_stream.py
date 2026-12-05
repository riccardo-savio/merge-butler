# The fixtures in tests/fixtures/pi/ are SYNTHETIC: hand-written from Pi 0.73.1 docs/json.md and
# the pi-ai types. Replace them with an anonymised real session after the first
# `make smoke DRIVER=pi`.
from pathlib import Path

from app.agent.drivers.base import MAX_STRING_CHARS, SessionStats, trim
from app.agent.drivers.pi_stream import parse_pi_line, should_store_pi, update_pi_stats

FIXTURES = Path(__file__).parent / "fixtures" / "pi"


def _run(name: str, max_turns: int = 10) -> SessionStats:
    stats = SessionStats()
    for line in (FIXTURES / name).read_text().splitlines():
        message = parse_pi_line(line)
        assert message is not None
        update_pi_stats(stats, message, max_turns=max_turns)
    return stats


def test_success() -> None:
    stats = _run("success.jsonl")
    assert stats.session_id == "0198f3a2-7c1e-7a55-9c0d-5b6f1a2e4d10"
    assert stats.model == "qwen3-coder"
    assert stats.num_turns == 2
    assert stats.tokens_in == 250
    assert stats.tokens_out == 50
    assert stats.tokens_cache == 1110
    assert stats.cost_usd is not None and abs(stats.cost_usd - 0.03) < 1e-9
    assert stats.result_subtype == "success"
    assert stats.is_error is False
    assert stats.result_text == "Fixed the failing test."
    assert stats.finished


def test_no_usage_stays_none() -> None:
    stats = _run("no_usage.jsonl")
    assert stats.tokens_in is None
    assert stats.tokens_out is None
    assert stats.tokens_cache is None
    assert stats.cost_usd is None
    assert stats.result_subtype == "success"


def test_max_turns() -> None:
    stats = _run("max_turns.jsonl", max_turns=2)
    assert stats.result_subtype == "error_max_turns"
    assert stats.is_error is True
    assert _run("max_turns.jsonl", max_turns=5).result_subtype == "error"


def test_error() -> None:
    stats = _run("error.jsonl")
    assert stats.result_subtype == "error"
    assert stats.is_error is True
    assert stats.result_text == "401 Unauthorized: invalid API key"


def test_should_store() -> None:
    assert not should_store_pi({"type": "message_update"})
    assert not should_store_pi({"type": "tool_execution_update"})
    assert should_store_pi({"type": "message_end"})
    assert should_store_pi({"type": "raw", "text": "x"})


def test_huge_message_end_trimmed() -> None:
    event = {
        "type": "message_end",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "a" * 50_000}]},
    }
    stored = trim(event)
    assert len(stored["message"]["content"][0]["text"]) < MAX_STRING_CHARS + 20


def test_non_json_line() -> None:
    assert parse_pi_line("warning: slow") == {"type": "raw", "text": "warning: slow"}
    assert parse_pi_line("   ") is None
