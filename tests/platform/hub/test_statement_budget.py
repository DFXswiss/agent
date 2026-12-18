"""Every slow hub statement fails the hub test that ran it (`tests/platform/hub/statement_budget.py`): the collector
takes exactly the `hub.statement` records of the timing logger, the failure names each statement, owner and duration,
a silenced timing logger fails, and every `hub.statement` line of a hub process's stderr fails. A slow statement inside
a request, under any other owner, of unknown origin, in a thread without the marker, in a fixture of a wider scope or in
the test's call fails; only a statement of fixture setup marked with `fixture_setup`, without an owner and outside the
call is reported and not failed."""

from __future__ import annotations

import contextlib
import json
import logging
import logging.config
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from agent_hub.http import timing
from agent_hub.platform import invites
from tests.platform.hub import statement_budget

WRITTEN = 'hub.statement owner="GET /v1/x" ms=176.0 statement=23e5e1f7f52f sql="COMMIT"'
_HERE = re.escape("tests/platform/hub/test_statement_budget.py")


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
        assert statement_budget.ROUTER in timing.LOG.filters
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


SLOW_SECONDS = timing.BUDGET_SECONDS + 0.076


def _slow(sql: str) -> None:
    """One statement over the budget, as the hub's pool reports it, in this context (figures of this process kept)."""
    with patch.object(timing, "TIMINGS"):
        timing.statement_done(sql, SLOW_SECONDS)


def _line(sql: str, owner: str = timing.UNATTRIBUTED) -> str:
    """The line `_slow(sql)` writes under `owner`."""
    shape = timing.shape_of(sql)
    return f"hub.statement owner={json.dumps(owner)} ms=176.0 statement={shape.digest} sql={json.dumps(shape.text)}"


def _is(sql: str) -> Callable[[str], bool]:
    return lambda text: text.endswith(f" sql={json.dumps(sql)}")


@contextlib.contextmanager
def _owner(owner: timing.Owner) -> Iterator[None]:
    """`owner` runs the statements inside: a request of the hub (`timing.begin`) or other work of it (`attributed`)."""
    token = timing.CURRENT.set(owner)
    try:
        yield
    finally:
        timing.CURRENT.reset(token)


@pytest.fixture
def marked_seed() -> Iterator[None]:
    """A fixture whose setup and teardown write their data outside any request, marked as fixture setup."""
    with statement_budget.fixture_setup("marked_seed"):
        _slow("INSERT INTO seed_marked VALUES (?)")
    yield
    with statement_budget.fixture_setup("marked_seed"):
        _slow("DELETE FROM seed_marked")


@pytest.fixture
def unmarked_seed() -> None:
    """A fixture whose setup runs a slow statement without the marker: of unknown origin, so it fails."""
    _slow("INSERT INTO seed_unmarked VALUES (?)")


@pytest.fixture(
    params=[timing.Owner("GET", "/v1/tasks/{task}"), timing.Owner("", "monitoring.rollup", "job")],
    ids=["request", "job"],
)
def owned_in_marked_seed(request: pytest.FixtureRequest) -> timing.Owner:
    """A fixture that runs a request of the hub (or a job of it) inside its marked setup: the statement has an owner,
    so the marker does not apply."""
    owner: timing.Owner = request.param
    with statement_budget.fixture_setup("owned_in_marked_seed"), _owner(owner):
        _slow("SELECT owned_in_seed")
    return owner


@pytest.fixture
def thread_of_marked_seed() -> None:
    """A fixture whose marked setup hands a statement to a thread that does not carry its context."""
    with statement_budget.fixture_setup("thread_of_marked_seed"):
        thread = threading.Thread(target=_slow, args=("SELECT in_thread",))
        thread.start()
        thread.join()


@pytest.fixture(scope="module")
def module_seed() -> None:
    """A fixture of the module's scope: its setup runs in the setup of the first test that needs it, inside that
    test's window (`pytest_runtest_setup` attaches the collector before any fixture)."""
    _slow("INSERT INTO module_seed VALUES (?)")


class _Connection:
    """A connection whose every statement is slow, as the hub's pool reports it."""

    def execute(self, query: str, params: Any = None) -> SimpleNamespace:
        _slow(query)
        return SimpleNamespace(fetchone=lambda: None)


@pytest.fixture
def hub_code_in_marked_seed() -> None:
    """A fixture whose marked setup calls the hub's own code straight, outside any request or job: the statement has no
    owner, but it is hub work, so the marker does not apply."""
    with statement_budget.fixture_setup("hub_code_in_marked_seed"):
        assert invites.invites_open(_Connection()) is False  # type: ignore[arg-type]


@pytest.fixture
def unread_in_marked_seed() -> None:
    """A fixture whose marked setup writes a slow statement's line that no stack was read for (not `statement_done`'s
    own record): nothing proves where it ran, so it fails."""
    with statement_budget.fixture_setup("unread_in_marked_seed"):
        timing.LOG.warning(_line("SELECT unread"))


def test_a_slow_statement_inside_a_request_fails(slow_statements: statement_budget.SlowStatements) -> None:
    with _owner(timing.Owner("GET", "/v1/tasks/{task}")):
        _slow("SELECT in_request")
    assert [record.getMessage() for record in slow_statements.records] == [
        _line("SELECT in_request", "GET /v1/tasks/{task}")
    ]
    with pytest.raises(pytest.fail.Exception, match=r'owner="GET /v1/tasks/\{task\}" ms=176\.0'):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is("SELECT in_request"))


def test_a_slow_statement_of_unknown_origin_fails(
    unmarked_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    """Without the marker a statement of a fixture's setup fails like any other; so does one in the call."""
    _slow("SELECT in_call")
    assert [record.getMessage() for record in slow_statements.records] == [
        _line("INSERT INTO seed_unmarked VALUES (?)"),
        _line("SELECT in_call"),
    ]
    assert slow_statements.setup_records == []
    with pytest.raises(pytest.fail.Exception, match="2 hub statement"):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is("INSERT INTO seed_unmarked VALUES (?)"))
    slow_statements.take(_is("SELECT in_call"))


def test_only_marked_fixture_setup_outside_a_request_is_reported_and_not_failed(
    marked_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    ((name, record),) = slow_statements.setup_records
    assert (name, record.getMessage()) == ("marked_seed", _line("INSERT INTO seed_marked VALUES (?)"))
    assert slow_statements.records == []
    statement_budget.fail_on(slow_statements)  # reported, not failed
    item = SimpleNamespace(user_properties=[])
    with pytest.warns(statement_budget.SlowFixtureStatement, match="fixture marked_seed: hub.statement owner="):
        lines = statement_budget.report_setup(slow_statements, item)  # type: ignore[arg-type]
    assert lines == [f"fixture marked_seed: {statement_budget.describe(record)}"]
    # the evidence that it is the fixture's own SQL: no code of the hub on its stack, the fixture's line on it
    assert re.search(rf"\[hub none; test {_HERE}:\d+ in _slow < {_HERE}:\d+ in marked_seed[\] ]", lines[0]), lines[0]
    assert item.user_properties == [("slow_fixture_statement", lines[0])]
    slow_statements.take(_is("INSERT INTO seed_marked VALUES (?)"), setup=True)
    # the teardown of `marked_seed` is reported by the hooks after this call (warning and user property)


def test_the_marker_exempts_no_statement_with_an_owner(
    owned_in_marked_seed: timing.Owner, slow_statements: statement_budget.SlowStatements
) -> None:
    assert [record.getMessage() for record in slow_statements.records] == [
        _line("SELECT owned_in_seed", owned_in_marked_seed.name)
    ]
    assert slow_statements.setup_records == []
    slow_statements.take(_is("SELECT owned_in_seed"))


def test_the_marker_exempts_nothing_in_the_call(slow_statements: statement_budget.SlowStatements) -> None:
    """A test cannot opt out: the marker does not apply while its call runs."""
    with statement_budget.fixture_setup("in_call"):
        _slow("SELECT marked_in_call")
    assert slow_statements.setup_records == []
    slow_statements.take(_is("SELECT marked_in_call"))


def test_the_marker_does_not_reach_a_thread_without_its_context(
    thread_of_marked_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    assert slow_statements.setup_records == []
    slow_statements.take(_is("SELECT in_thread"))


def test_a_slow_statement_of_a_wider_fixture_fails_the_test_that_set_it_up(
    module_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    slow_statements.take(_is("INSERT INTO module_seed VALUES (?)"))


def test_the_marker_exempts_no_code_of_the_hub(
    hub_code_in_marked_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    assert slow_statements.setup_records == []
    (record,) = slow_statements.records
    found: statement_budget.Origin = getattr(record, statement_budget.ORIGIN)
    assert re.fullmatch(r"agent_hub/platform/invites\.py:\d+ in invites_open", found.hub or ""), found
    assert re.match(rf"{_HERE}:\d+ in _slow$", found.tests[0]), found
    with pytest.raises(pytest.fail.Exception, match=r"\[hub agent_hub/platform/invites\.py:\d+ in invites_open; test "):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is(timing.shape_of('SELECT "on" FROM hub.platform_policy WHERE name = %s').text))


def test_the_marker_exempts_no_line_without_its_stack(
    unread_in_marked_seed: None, slow_statements: statement_budget.SlowStatements
) -> None:
    assert slow_statements.setup_records == []
    (record,) = slow_statements.records
    assert not hasattr(record, statement_budget.ORIGIN)
    assert statement_budget.describe(record) == _line("SELECT unread")
    slow_statements.take(_is("SELECT unread"))


def test_every_slow_statement_names_where_it_ran(slow_statements: statement_budget.SlowStatements) -> None:
    """The stack of the thread that ran it, read once: no code of the hub here, the test's own frames innermost first;
    the failure carries it."""
    _slow("SELECT named")
    (record,) = slow_statements.records
    found: statement_budget.Origin = getattr(record, statement_budget.ORIGIN)
    assert found.hub is None
    assert re.match(rf"{_HERE}:\d+ in _slow$", found.tests[0]), found
    assert re.match(rf"{_HERE}:\d+ in test_every_slow_statement_names_where_it_ran$", found.tests[1]), found
    assert len(found.tests) <= statement_budget.TEST_FRAMES
    statement_budget.stamp(record)  # once: a second filter keeps the first reading
    assert getattr(record, statement_budget.ORIGIN) is found
    with pytest.raises(pytest.fail.Exception, match=rf"sql=\"SELECT named\" \[hub none; test {_HERE}:\d+ in _slow < "):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is("SELECT named"))
    assert statement_budget.origin(None).text() == "[hub none; test none]"


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord(timing.LOGGER, logging.WARNING, __file__, 0, message, None, None)


def test_a_slow_statement_outside_any_window_fails_the_next_test() -> None:
    """At collection, between two tests or in a thread of an earlier test no window is open: the router keeps the
    statement, and the next test's window takes it and fails on it."""
    router = statement_budget.Router()
    assert router.filter(_record(WRITTEN))
    assert router.filter(_record("hub.load reason=heartbeat"))  # no slow statement
    collector = statement_budget.SlowStatements()
    router.open(collector)
    assert collector.outside == [WRITTEN]
    assert router.outside == []
    assert router.filter(_record(WRITTEN))  # inside the window: the test's own
    assert [record.getMessage() for record in collector.records] == [WRITTEN]
    with pytest.raises(pytest.fail.Exception) as failed:
        statement_budget.fail_on(collector)
    assert f"  {WRITTEN} (made outside any test's window before this test)\n  {WRITTEN}" in str(failed.value)
    router.close(collector)
    assert router.filter(_record(WRITTEN))
    assert len(collector.records) == 1
    assert router.drain() == [WRITTEN]  # closed: kept for the next window again


def test_a_slow_statement_after_the_last_test_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """`finish` hands what is left after the last test to the run: on the config, and to the controller of an xdist
    worker in `workeroutput`; `tests/platform/conftest.py` sets the exit status and prints it."""
    router = statement_budget.Router()
    router.filter(_record(WRITTEN))
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "settle", list)  # no thread of this process is waited for here
    config = SimpleNamespace(workeroutput={})
    assert statement_budget.finish(config) == [WRITTEN]  # type: ignore[arg-type]
    assert getattr(config, statement_budget.OUTSIDE_TESTS) == [WRITTEN]
    assert config.workeroutput == {statement_budget.OUTSIDE_TESTS: [WRITTEN]}
    assert statement_budget.finish(SimpleNamespace()) == []  # type: ignore[arg-type]


def test_the_end_of_the_run_waits_for_its_threads_and_names_one_that_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A thread started during the run that makes its slow statement shortly after the last test is waited for, so
    the statement fails the run; one that still runs after the grace time fails the run by its name."""
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 2.0)
    release = threading.Event()

    def late() -> None:
        time.sleep(0.2)
        router.filter(_record(WRITTEN))

    finishing = threading.Thread(target=late, name="late statement")
    stuck = threading.Thread(target=release.wait, name="still running")
    finishing.start()
    stuck.start()
    try:
        config = SimpleNamespace()
        lines = statement_budget.finish(config)  # type: ignore[arg-type]
    finally:
        release.set()
        stuck.join()
    assert WRITTEN in lines
    assert "thread 'still running' still runs after the last test" in "\n".join(lines)
    assert "late statement" not in "\n".join(lines)


def test_the_end_of_the_run_waits_for_a_busy_executor_and_names_one_still_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker of an executor (the scheduler's signal workers, for example) that took its job from the queue has an
    empty queue but is busy: the end of the run waits until every job submitted before has finished, proven by no-ops
    that every worker must run (`drained`), not by a counter of the executor - here its idle semaphore is pushed above
    its workers, as a race of CPython's `_worker` can leave it - and names a worker still busy."""
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 2.0)
    release = threading.Event()

    def late_job() -> None:
        time.sleep(0.3)
        router.filter(_record(WRITTEN))

    with (
        ThreadPoolExecutor(1, thread_name_prefix="late executor") as late,
        ThreadPoolExecutor(1, thread_name_prefix="stuck executor") as stuck,
        ThreadPoolExecutor(3, thread_name_prefix="wide executor") as wide,
    ):
        late.submit(late_job)
        blocked = stuck.submit(release.wait)
        wide.submit(late_job)  # one of three workers busy: the no-ops may start the other two
        for executor in (late, stuck):
            executor._idle_semaphore.release()  # drifted: an idle count above the real one decides nothing
        time.sleep(0.05)  # every worker took its job: the queues are empty
        try:
            lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
        finally:
            release.set()
            blocked.result()
    assert lines.count(WRITTEN) == 2
    assert "thread 'stuck executor_0' still runs after the last test" in "\n".join(lines)
    assert "late executor" not in "\n".join(lines)
    assert "wide executor" not in "\n".join(lines)
    with ThreadPoolExecutor(1) as one:
        one.submit(int).result()
        (worker,) = one._threads
        assert statement_budget.executor_of(worker) is one
    assert statement_budget.executor_of(threading.current_thread()) is None


def test_the_end_of_the_run_waits_for_an_executor_shut_down_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """An executor shut down with `wait=False` while its job runs takes no no-op any more: the end of the run joins its
    workers like plain threads, so the slow statement its running job makes fails the run, and a worker still busy
    after the grace time is named."""
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 2.0)
    release = threading.Event()

    def late_job() -> None:
        time.sleep(0.3)
        router.filter(_record(WRITTEN))

    late = ThreadPoolExecutor(1, thread_name_prefix="shut late executor")
    stuck = ThreadPoolExecutor(1, thread_name_prefix="shut stuck executor")
    late.submit(late_job)
    blocked = stuck.submit(release.wait)
    late.shutdown(wait=False)
    stuck.shutdown(wait=False)
    try:
        lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
    finally:
        release.set()
        blocked.result()
        stuck.shutdown(wait=True)
        late.shutdown(wait=True)
    assert lines.count(WRITTEN) == 1
    assert "thread 'shut stuck executor_0' still runs after the last test" in "\n".join(lines)
    assert "shut late executor" not in "\n".join(lines)


def test_a_slow_statement_after_the_end_of_the_run_ends_the_process_with_status_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)
    statement_budget.at_exit()  # nothing made: nothing happens
    assert exits == []
    router.filter(_record(WRITTEN))
    statement_budget.at_exit()
    assert exits == [1]
    assert WRITTEN in capsys.readouterr().err


def test_a_take_outside_the_tests_of_the_timing_machinery_fails_the_test() -> None:
    """No hub test can take its own overrun away: `take` is only for `TAKERS`, and the fixture `slow_statements` is
    refused elsewhere."""
    elsewhere = SimpleNamespace(
        stash=pytest.Stash(), path=statement_budget.HUB_TESTS / "tasks" / "test_x.py", user_properties=[]
    )
    assert not statement_budget.taker(elsewhere)  # type: ignore[arg-type]
    assert statement_budget.taker(SimpleNamespace(path=statement_budget.HUB_TESTS / "core" / "test_timing.py"))  # type: ignore[arg-type]
    collector = statement_budget.SlowStatements()
    collector.filter(_record(WRITTEN))
    collector.take(lambda text: True)
    elsewhere.stash[statement_budget.COLLECTOR] = collector
    with pytest.raises(pytest.fail.Exception, match="only the tests of the timing machinery may take"):
        statement_budget.end(elsewhere)  # type: ignore[arg-type]


def test_the_marker_names_its_fixture() -> None:
    with pytest.raises(ValueError, match="names the fixture"), statement_budget.fixture_setup(""):
        pass


def test_every_slow_statement_line_of_a_hub_process_fails_the_test() -> None:
    prefixed = f"WARNING agent_hub.timing: {WRITTEN}"
    stderr = "\n".join(["INFO: Application shutdown complete.", WRITTEN, prefixed, "peak 1234"])
    assert statement_budget.slow_lines(stderr) == [WRITTEN, WRITTEN]
    assert statement_budget.slow_lines(stderr.encode()) == [WRITTEN, WRITTEN]
    statement_budget.fail_on_slow_statements(b"peak 1234\n")
    with pytest.raises(pytest.fail.Exception, match="2 hub statement"):
        statement_budget.fail_on_slow_statements(stderr)
