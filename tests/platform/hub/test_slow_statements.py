"""The slow-statement line of the timing logger is the only line or record a test may leave out
(`tests.platform.hub.slow_statements`)."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from agent_hub.http import timing
from tests.platform.hub.slow_statements import own_lines, own_messages, own_records


def _written(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    """The record `statement_done` writes for a statement over the budget, with `"` and `\\` in its text."""
    with patch.object(timing, "TIMINGS"), caplog.at_level(logging.WARNING, logger=timing.LOGGER):  # figures stay
        timing.statement_done('LOCK TABLE hub.principal IN SHARE MODE -- "quoted\\"', timing.BUDGET_SECONDS + 0.2)
    (record,) = caplog.records
    caplog.clear()
    return record


def _others(written: str) -> list[str]:
    """Lines beside the slow-statement line that stay: a test's own lines and every other form of that line."""
    return [
        "failed running /tmp/x",
        "Traceback (most recent call last):",
        "hub.slow route=x",
        f"{written} more",
        written.replace(" ms=", " ms=x"),
        written.replace('sql="', "sql="),
        written.replace("hub.statement", "hub.statements"),
        'hub.statement owner="(unattributed)" ms=1.0 statement=0123456789ab sql="a" b"',
    ]


def test_only_the_slow_statement_lines_of_the_timing_logger_are_left_out(caplog: pytest.LogCaptureFixture) -> None:
    """On a process's stderr the line `statement_done` writes is left out; every other line, and every other form of
    it, stays."""
    written = _written(caplog).getMessage()
    assert written.startswith('hub.statement owner="(unattributed)" ms=')
    kept = _others(written)
    assert own_lines("\n".join([written, *kept, written]).encode()) == kept


def test_only_the_slow_statement_records_of_the_timing_logger_are_left_out(caplog: pytest.LogCaptureFixture) -> None:
    """Of the records a test took, the warning `statement_done` writes is left out; the same text on another logger
    or at another level, every other form of it and every other record stay."""
    slow = _written(caplog)
    written = slow.getMessage()

    def record(name: str, level: int, message: str) -> logging.LogRecord:
        return logging.LogRecord(name, level, __file__, 0, message, None, None)

    kept = [
        record("agent_hub.outbox", logging.ERROR, "a write after an outbox push failed"),
        record("agent_hub.contexts", logging.INFO, "contexts.expire removed=1"),
        record("agent_hub.contexts", logging.WARNING, written),  # another logger
        record(timing.LOGGER, logging.ERROR, written),  # another level
        *(record(timing.LOGGER, logging.WARNING, other) for other in _others(written)),
    ]
    taken = [slow, *kept, slow]
    assert own_records(taken) == kept
    assert own_messages(taken) == [found.getMessage() for found in kept]
