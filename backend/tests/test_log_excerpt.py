from __future__ import annotations

from app.ci.log_excerpt import MAX_EXCERPT_BYTES, TAIL_LINES, clean_trace, log_excerpt


def test_ansi_codes_and_section_markers_are_removed() -> None:
    raw = (
        "\x1b[0Ksection_start:1697040000:prepare_script[collapsed=true]\r\x1b[0K"
        "\x1b[36;1mPreparing environment\x1b[0;m\n"
        "\x1b[32;1m$ pytest -q\x1b[0;m\n"
        "\x1b[31mFAILED tests/test_x.py::test_y\x1b[0m\n"
        "\x1b[0Ksection_end:1697040001:prepare_script\r\x1b[0K\n"
    )
    assert clean_trace(raw) == [
        "Preparing environment",
        "$ pytest -q",
        "FAILED tests/test_x.py::test_y",
    ]


def test_carriage_return_keeps_the_last_redraw() -> None:
    assert clean_trace("Downloading 10%\rDownloading 50%\rDownloading 100%\n") == [
        "Downloading 100%"
    ]


def test_short_trace_is_kept_whole() -> None:
    raw = "\n".join(f"line {i}" for i in range(50))
    assert log_excerpt(raw) == raw


def test_long_trace_keeps_tail_and_earlier_error_lines() -> None:
    lines = [f"ok {i}" for i in range(3000)]
    lines[1000] = "ERROR: connection refused"
    lines[2000] = "Traceback (most recent call last):"
    lines[100] = "error too old to be scanned"
    excerpt = log_excerpt("\n".join(lines))

    out = excerpt.split("\n")
    assert out[-1] == "ok 2999"
    assert f"ok {3000 - TAIL_LINES}" in out
    assert "ERROR: connection refused" in out
    assert "Traceback (most recent call last):" in out
    assert "error too old to be scanned" not in out
    assert any("righe omesse" in line for line in out)


def test_excerpt_never_exceeds_the_hard_limit() -> None:
    wide = "x" * 1000
    raw = "\n".join(f"error {i} {wide}" for i in range(5000))
    excerpt = log_excerpt(raw)

    assert len(excerpt.encode()) <= MAX_EXCERPT_BYTES
    assert excerpt.endswith(f"error 4999 {wide}")
