"""Every slow hub statement fails the hub test that ran it (`tests/platform/hub/statement_budget.py`): the collector
takes exactly the `hub.statement` records of the timing logger, the failure names each statement, owner and duration,
a silenced timing logger fails, and every `hub.statement` line of a hub process's stderr fails."""

from __future__ import annotations

import logging
import logging.config
from unittest.mock import patch

import pytest

from agent_hub.http import timing
from tests.platform.hub import statement_budget

WRITTEN = 'hub.statement owner="GET /v1/x" ms=176.0 statement=23e5e1f7f52f sql="COMMIT"'


def _written(sql: str) -> str:
    """The line `statement_done` writes for `sql` over the budget, outside any owner (figures of this process kept)."""
    collector = statement_budget.attach()
    try:
        with patch.object(timing, "TIMINGS"):
            timing.statement_done(sql, timing.BUDGET_SECONDS + 0.076)
    finally:
        statement_budget.detach(collector)
    (record,) = collector.records
    return record.getMessage()


def test_the_collector_takes_every_slow_statement_and_nothing_else(
    slow_statements: statement_budget.SlowStatements,
) -> None:
    collector = statement_budget.attach()
    try:
        timing.LOG.warning("hub.load reason=heartbeat")  # another line of the timing logger
        logging.getLogger("agent_hub.db").warning(WRITTEN)  # the same text on another logger
        timing.LOG.error(WRITTEN)  # any level of the timing logger counts
        timing.LOG.warning(WRITTEN)
        with patch.object(timing, "TIMINGS"):
            timing.statement_done("SELECT fast", timing.BUDGET_SECONDS)  # at the budget: no line
    finally:
        statement_budget.detach(collector)
    assert [record.getMessage() for record in collector.records] == [WRITTEN, WRITTEN]
    # the fixture of this test saw the two as well: they are taken as made on purpose here
    assert slow_statements.take(lambda text: text == WRITTEN, 2) == [WRITTEN, WRITTEN]


def test_a_real_slow_statement_is_collected_and_named(slow_statements: statement_budget.SlowStatements) -> None:
    written = _written("SELECT pg_sleep(1)")
    assert written.startswith('hub.statement owner="(unattributed)" ms=176.0 statement=')
    assert written.endswith('sql="SELECT pg_sleep(?)"')
    slow_statements.take(lambda text: text == written)


def test_the_collector_outlives_a_log_configuration_of_the_test(
    slow_statements: statement_budget.SlowStatements,
) -> None:
    """A hub served in the test's process applies its log configuration (`logging.config.dictConfig` through
    `uvicorn.Config` with `agent_hub.cli.log_config`): it replaces the handlers of `agent_hub.timing` and stops its
    propagation, but keeps its filters, so the collector still sees every slow statement. The configuration here names
    only the timing logger, as the hub's does it, so no other logger of this process changes."""
    own = {
        "version": 1,
        "disable_existing_loggers": False,
        "handlers": {"stderr": {"class": "logging.StreamHandler", "stream": "ext://sys.stderr"}},
        "loggers": {timing.LOGGER: {"handlers": ["stderr"], "level": "INFO", "propagate": False}},
    }
    kept = (list(timing.LOG.handlers), timing.LOG.propagate, timing.LOG.level, timing.LOG.disabled)
    try:
        logging.config.dictConfig(own)
        assert [type(handler) for handler in timing.LOG.handlers] == [logging.StreamHandler]
        assert slow_statements in timing.LOG.filters
        assert timing.LOG.propagate is False
        timing.LOG.warning(WRITTEN)
    finally:
        timing.LOG.handlers[:] = kept[0]
        timing.LOG.propagate, timing.LOG.disabled = kept[1], kept[3]
        timing.LOG.setLevel(kept[2])
    assert slow_statements.take(lambda text: text == WRITTEN) == [WRITTEN]


def test_a_removed_collector_fails_the_test() -> None:
    collector = statement_budget.attach()
    timing.LOG.removeFilter(collector)  # what a test that reset the logger's filters would do
    assert statement_budget.detach(collector) is False
    with pytest.raises(pytest.fail.Exception, match=r"was removed from agent_hub\.timing"):
        statement_budget.fail_on(collector, attached=False)
    attached = statement_budget.attach()
    assert statement_budget.detach(attached) is True
    assert attached not in timing.LOG.filters


def test_take_fails_without_the_record_it_names() -> None:
    collector = statement_budget.SlowStatements()
    with pytest.raises(AssertionError, match="expected 1 induced slow statement"):
        collector.take(lambda text: True)


def test_a_slow_statement_fails_the_test_with_its_statement_owner_and_duration() -> None:
    collector = statement_budget.SlowStatements()
    assert collector.filter(logging.LogRecord(timing.LOGGER, logging.WARNING, __file__, 0, WRITTEN, None, None))
    with pytest.raises(pytest.fail.Exception) as failed:
        statement_budget.fail_on(collector)
    assert str(failed.value) == (
        '1 hub statement(s) over the 100 ms budget (priority 1, CONTRIBUTING.md "Priority 1 owner rules"):\n'
        f"  {WRITTEN}"
    )


def test_a_disabled_timing_logger_fails_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    collector = statement_budget.SlowStatements()
    statement_budget.fail_on(collector)  # nothing slow, the logger writes: no failure
    monkeypatch.setattr(timing.LOG, "disabled", True)
    with pytest.raises(pytest.fail.Exception, match="is disabled"):
        statement_budget.fail_on(collector)


def test_no_level_hides_a_slow_statement(
    caplog: pytest.LogCaptureFixture, slow_statements: statement_budget.SlowStatements
) -> None:
    """A test that raises the root level (`caplog.at_level(logging.ERROR)` without a logger), the timing logger's own
    level or `logging.disable` keeps no slow statement from the collector; below WARNING the levels decide as before."""
    with caplog.at_level(logging.ERROR):
        timing.LOG.warning(WRITTEN)
        assert not timing.LOG.isEnabledFor(logging.INFO)
    with caplog.at_level(logging.CRITICAL, logger=timing.LOGGER):
        timing.LOG.warning(WRITTEN)
    logging.disable(logging.CRITICAL)
    try:
        timing.LOG.warning(WRITTEN)
    finally:
        logging.disable(logging.NOTSET)
    assert slow_statements.take(lambda text: text == WRITTEN, 3) == [WRITTEN] * 3


def test_every_slow_statement_line_of_a_hub_process_fails_the_test() -> None:
    prefixed = f"WARNING agent_hub.timing: {WRITTEN}"
    stderr = "\n".join(["INFO: Application shutdown complete.", WRITTEN, prefixed, "peak 1234"])
    assert statement_budget.slow_lines(stderr) == [WRITTEN, WRITTEN]
    assert statement_budget.slow_lines(stderr.encode()) == [WRITTEN, WRITTEN]
    statement_budget.fail_on_slow_statements(b"peak 1234\n")
    with pytest.raises(pytest.fail.Exception, match="2 hub statement"):
        statement_budget.fail_on_slow_statements(stderr)
