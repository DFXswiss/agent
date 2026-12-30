"""Every slow hub statement fails the hub test that ran it (`tests/platform/hub/statement_budget.py`): the collector
takes exactly the `hub.statement` records of the timing logger, the failure names each statement, owner and duration,
a silenced timing logger fails, and every `hub.statement` line of a hub process's stderr fails. A slow statement inside
a request, under any other owner, of unknown origin, in a thread without the marker, in a fixture of a wider scope or in
the test's call fails; only a statement of fixture setup marked with `fixture_setup`, without an owner and outside the
call is reported and not failed. All this holds in a measuring run of the response times (`statement_budget.JUDGES`);
in every other run each such statement is reported and fails nothing (docs/a38.md, ADR-3753)."""

from __future__ import annotations

import contextlib
import contextvars
import gc
import json
import logging
import logging.config
import os
import re
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.http import maximum, timing
from agent_hub.platform import invites
from agent_runner.bulkio import GrowingPool
from tests.platform import conftest as platform_conftest
from tests.platform.hub import statement_budget

SLOW_SECONDS = maximum.DEFAULT_SECONDS + 0.076
SLOW_MS = f"{SLOW_SECONDS * 1000:.1f}"
"""A statement over the budget, and its milliseconds as the hub writes them."""
WRITTEN = f'hub.statement owner="GET /v1/x" ms={SLOW_MS} statement=23e5e1f7f52f sql="COMMIT"'
_HERE = re.escape("tests/platform/hub/test_statement_budget.py")


@pytest.fixture(autouse=True)
def judging(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests of this file see the machinery as a measuring run of the response times uses it, where it judges
    (`statement_budget.JUDGES`); the tests of the other runs set it off themselves."""
    monkeypatch.setattr(statement_budget, "JUDGES", True)


def _written(sql: str) -> str:
    """The line `statement_done` writes for `sql` over the budget, outside any owner (figures of this process kept)."""
    collector = statement_budget.attach()
    try:
        with patch.object(timing, "TIMINGS"):
            timing.statement_done(sql, SLOW_SECONDS)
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
            timing.statement_done("SELECT fast", maximum.DEFAULT_SECONDS)  # at the budget: no line
    finally:
        statement_budget.detach(collector)
    assert [record.getMessage() for record in collector.records] == [WRITTEN, WRITTEN]
    # the fixture of this test saw the two as well: they are taken as made on purpose here
    assert slow_statements.take(lambda text: text == WRITTEN, 2) == [WRITTEN, WRITTEN]


def test_a_real_slow_statement_is_collected_and_named(slow_statements: statement_budget.SlowStatements) -> None:
    written = _written("SELECT pg_sleep(1)")
    assert written.startswith(f'hub.statement owner="(unattributed)" ms={SLOW_MS} statement=')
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
    assert statement_budget.detach(collector) is False  # detached already: nothing left to remove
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
        f"1 hub statement(s) over the budget (the default {maximum.DEFAULT_MS:.0f} ms, or the higher maximum of the"
        ' request; priority 1, CONTRIBUTING.md "Priority 1 owner rules"):\n'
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


def _slow(sql: str) -> None:
    """One statement over the budget, as the hub's pool reports it, in this context (figures of this process kept)."""
    with patch.object(timing, "TIMINGS"):
        timing.statement_done(sql, SLOW_SECONDS)


def _line(sql: str, owner: str = timing.UNATTRIBUTED) -> str:
    """The line `_slow(sql)` writes under `owner`."""
    shape = timing.shape_of(sql)
    return f"hub.statement owner={json.dumps(owner)} ms={SLOW_MS} statement={shape.digest} sql={json.dumps(shape.text)}"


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
        timing.LOG.warning(WRITTEN)  # a line that names an owner: not fixture setup either


@pytest.fixture
def inner_unmarked() -> None:
    """A fixture that sets no marker itself."""
    _slow("SELECT inner_unmarked")


@pytest.fixture
def outer_marked(request: pytest.FixtureRequest) -> None:
    """A fixture whose marked code sets up another fixture: that one inherits nothing of the marker."""
    with statement_budget.fixture_setup("outer_marked"):
        request.getfixturevalue("inner_unmarked")
        _slow("SELECT outer_marked")


def test_a_slow_statement_inside_a_request_fails(slow_statements: statement_budget.SlowStatements) -> None:
    with _owner(timing.Owner("GET", "/v1/tasks/{task}")):
        _slow("SELECT in_request")
    assert [record.getMessage() for record in slow_statements.records] == [
        _line("SELECT in_request", "GET /v1/tasks/{task}")
    ]
    with pytest.raises(pytest.fail.Exception, match=re.escape(f'owner="GET /v1/tasks/{{task}}" ms={SLOW_MS}')):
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
    # the origin, a further test frame or none, then the machine's pressure (`statement_budget.pressure`)
    origin = (
        rf"\[hub none; test {_HERE}:\d+ in _slow < {_HERE}:\d+ in marked_seed( < [^;\]]+)?;"
        r" machine cpu_some_avg10="
    )
    assert re.search(origin, lines[0]), lines[0]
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
    record, owned = slow_statements.records
    assert not hasattr(record, statement_budget.ORIGIN)
    assert statement_budget.describe(record) == _line("SELECT unread")
    assert owned.getMessage() == WRITTEN
    slow_statements.take(_is("SELECT unread"))
    slow_statements.take(lambda text: text == WRITTEN)


def test_a_fixture_set_up_by_marked_code_inherits_no_marker(
    outer_marked: None, slow_statements: statement_budget.SlowStatements
) -> None:
    """Only the statement of the marked fixture's own code is fixture setup; the one of the fixture it set up fails."""
    assert [record.getMessage() for record in slow_statements.records] == [_line("SELECT inner_unmarked")]
    assert [(name, record.getMessage()) for name, record in slow_statements.setup_records] == [
        ("outer_marked", _line("SELECT outer_marked"))
    ]
    slow_statements.take(_is("SELECT inner_unmarked"))
    slow_statements.take(_is("SELECT outer_marked"), setup=True)


def _in_own_context(run: Callable[[], None]) -> None:
    contextvars.copy_context().run(run)


def test_a_marker_left_open_by_a_fixture_fails_the_test() -> None:
    """A fixture that yields (or returns) inside its `fixture_setup` block would leave the marker to the fixtures after
    it: the setup fails, and the marker is the one from before that setup again; each setup starts without one."""
    plugin = statement_budget.Plugin()

    def leaky() -> None:
        statement_budget.SETUP.set("outer")
        setup = plugin.pytest_fixture_setup(SimpleNamespace(argname="leaky"), None)  # type: ignore[arg-type]
        next(setup)
        assert statement_budget.SETUP.get() is None  # the fixture's own code starts without the outer marker
        statement_budget.SETUP.set("leaky")  # `with fixture_setup("leaky"): yield`
        with pytest.raises(pytest.fail.Exception, match=r"fixture_setup\('leaky'\) is still open after the setup of"):
            setup.send("value")
        assert statement_budget.SETUP.get() == "outer"

    def tidy() -> None:
        setup = plugin.pytest_fixture_setup(SimpleNamespace(argname="tidy"), None)  # type: ignore[arg-type]
        next(setup)
        with pytest.raises(StopIteration) as stopped:
            setup.send("value")
        assert stopped.value.value == "value"

    _in_own_context(leaky)
    _in_own_context(tidy)


def test_a_marker_left_open_after_a_teardown_or_into_the_call_fails_the_test() -> None:
    plugin = statement_budget.Plugin()
    fixturedef = SimpleNamespace(argname="leaky")

    def teardown() -> None:
        plugin.pytest_fixture_post_finalizer(fixturedef, None)  # type: ignore[arg-type]  # nothing open: nothing
        statement_budget.SETUP.set("leaky")
        with pytest.raises(pytest.fail.Exception, match="still open after the teardown of the fixture 'leaky'"):
            plugin.pytest_fixture_post_finalizer(fixturedef, None)  # type: ignore[arg-type]
        assert statement_budget.SETUP.get() is None

    def call() -> None:
        statement_budget.SETUP.set("leaky")
        with pytest.raises(pytest.fail.Exception, match="still open at the start of the test's call"):
            next(plugin.pytest_runtest_call(SimpleNamespace()))  # type: ignore[arg-type]
        assert statement_budget.SETUP.get() is None

    _in_own_context(teardown)
    _in_own_context(call)
    assert statement_budget.IN_CALL.is_set()  # this test's own call is still marked as one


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


def test_every_slow_statement_names_the_pressure_of_the_machine(
    slow_statements: statement_budget.SlowStatements, tmp_path: Path
) -> None:
    """The line of a slow statement carries the machine's pressure when its record was made, read once; it decides
    nothing (the statement fails as before)."""
    _slow("SELECT pressed")
    (record,) = slow_statements.records
    found: statement_budget.Origin = getattr(record, statement_budget.ORIGIN)
    assert re.fullmatch(
        r"cpu_some_avg10=(\d+\.\d%|n/a) io_some_avg10=(\d+\.\d%|n/a) io_full_avg10=(\d+\.\d%|n/a)"
        r" load1=(\d+\.\d\d|n/a)",
        found.machine or "",
    ), found
    with pytest.raises(pytest.fail.Exception, match=r"sql=\"SELECT pressed\" \[hub none; test .*; machine cpu_some"):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is("SELECT pressed"))
    # the figures of the files, and `n/a` for what cannot be read
    (tmp_path / "cpu").write_text("some avg10=61.25 avg60=40.00 avg300=12.00 total=123\n", encoding="ascii")
    (tmp_path / "io").write_text(
        "some avg10=3.50 avg60=1.00 avg300=0.20 total=9\nfull avg10=1.04 avg60=0.50 avg300=0.10 total=4\n",
        encoding="ascii",
    )
    assert statement_budget.pressure(tmp_path).startswith(
        "cpu_some_avg10=61.2% io_some_avg10=3.5% io_full_avg10=1.0% load1="
    )
    assert statement_budget.pressure(tmp_path / "absent").startswith(
        "cpu_some_avg10=n/a io_some_avg10=n/a io_full_avg10=n/a load1="
    )
    assert statement_budget.Origin(None, (), "x").text() == "[hub none; test none; machine x]"


def test_every_slow_statement_names_the_collections_that_stopped_its_process(
    slow_statements: statement_budget.SlowStatements, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line of a slow statement carries the time of the garbage collections inside it, and its end; it decides
    nothing (the statement fails as before)."""
    assert statement_budget.collecting in gc.callbacks
    monkeypatch.setattr(statement_budget, "COLLECTION_SECONDS", 0.0)
    before = len(statement_budget.COLLECTIONS)
    gc.collect()  # a real one, timed by the callback, inside the time the next statement is said to have taken
    assert len(statement_budget.COLLECTIONS) > before or before == statement_budget.COLLECTIONS.maxlen
    _slow("SELECT collected")
    (record,) = slow_statements.records
    found: statement_budget.Origin = getattr(record, statement_budget.ORIGIN)
    named = re.fullmatch(r"gc=(\d+\.\d)ms/(\d+) ended=\d\d:\d\d:\d\d\.\d{3}", found.process or "")
    assert named, found
    assert int(named[2]) >= 1
    with pytest.raises(pytest.fail.Exception, match=r"load1=\S+; process gc=\d+\.\dms/\d+ ended="):
        statement_budget.fail_on(slow_statements)
    slow_statements.take(_is("SELECT collected"))


def test_the_line_of_an_executemany_says_so(
    slow_statements: statement_budget.SlowStatements, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub times the whole batch, the server's log names each row's statement: `scripts/slow_statements.py` must not
    compare the two."""
    monkeypatch.setattr(maximum, "DEFAULT_SECONDS", -1.0)  # every statement is over it
    cursor = object.__new__(timing.TimedCursor)
    monkeypatch.setattr(cursor, "_conn", None, raising=False)  # no connection: only the hub's own timing runs
    with (
        patch.object(timing, "TIMINGS"),
        patch.object(psycopg.Cursor, "executemany"),
        patch.object(psycopg.Cursor, "execute"),
    ):
        cursor.executemany("SELECT many", [])
        cursor.execute("SELECT single")
    many, single = (getattr(record, statement_budget.ORIGIN).process for record in slow_statements.records)
    assert re.fullmatch(r"gc=\S+ ended=[\d:.]+ executemany", many), many
    assert re.fullmatch(r"gc=\S+ ended=[\d:.]+", single), single
    assert not statement_budget.batched(None)
    slow_statements.take(_is("SELECT many"))
    slow_statements.take(_is("SELECT single"))


def test_every_slow_statement_names_what_it_waited_for(
    slow_statements: statement_budget.SlowStatements, hub_pool: ConnectionPool[Any]
) -> None:
    """A statement of the hub's pool that the server kept waiting (`pg_sleep`): the line and its short form name the
    cause. The execute and the wait of a pipeline both find their connection. It decides nothing (both fail)."""
    with patch.object(timing, "TIMINGS"), hub_pool.connection() as connection:
        connection.execute(f"SELECT pg_sleep({SLOW_SECONDS})")
        with connection.pipeline():
            connection.execute(f"SELECT pg_sleep({SLOW_SECONDS}), 2")
    lines = statement_budget.failing(slow_statements)
    slow_statements.take(lambda text: "pg_sleep" in text or "PIPELINE WAIT" in text, len(lines))
    assert len(lines) >= 2
    for line in lines:
        assert re.search(r"; process gc=\S+ ended=\S+; waits cause=sleep \d+ms of \d+ms \[Timeout/PgSleep=", line), line
        assert re.search(r"; wal \d+kB syncs=\d+/(\d+\.\dms|n/a); stalls ", line), line
        assert " cause=sleep: " in statement_budget.brief(line)
    assert statement_budget.waited(_record("x"), None, 0.0) is None


def test_only_the_part_of_a_collection_inside_the_statement_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(statement_budget, "COLLECTION_SECONDS", 60.0)  # no collection of this process joins the list
    monkeypatch.setattr(
        statement_budget,
        "COLLECTIONS",
        # over before it, reaching 20 ms into it, 50 ms inside it, and after it
        [(9.0, 9.5), (9.8, 9.92), (9.93, 9.98), (10.0, 10.5)],
    )
    record = _record("hub.statement owner=%s ms=%.1f statement=%s sql=%s")
    record.args, record.created = ('"x"', 100.0, "0", '"COMMIT"'), 0.0625
    assert statement_budget.collected(record, 10.0) == "gc=70.0ms/2 ended=00:00:00.062"
    record.args = None  # no duration to read
    assert statement_budget.collected(record, 10.0) == "gc=n/a ended=00:00:00.062"
    # an end without its start (the callback was installed during a collection) and one under the bound are not kept
    statement_budget.collecting("stop", {})
    statement_budget.collecting("start", {})
    statement_budget.collecting("stop", {})
    assert len(statement_budget.COLLECTIONS) == 4


def test_the_pressure_of_the_machine_is_n_a_for_what_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file without the asked line, a value that is no number, a line without `avg10` and a load average the system
    cannot give each read as `n/a`; the other figures stay."""

    def unreadable() -> tuple[float, float, float]:
        raise OSError("no load average")

    monkeypatch.setattr("os.getloadavg", unreadable)  # the module reads it from `os` at each call
    (tmp_path / "cpu").write_text("full avg10=5.00 avg60=1.00 avg300=0.20 total=7\n", encoding="ascii")
    (tmp_path / "io").write_text("some avg10=x avg60=1.00 total=9\nfull total=4\n", encoding="ascii")
    assert statement_budget.pressure(tmp_path) == "cpu_some_avg10=n/a io_some_avg10=n/a io_full_avg10=n/a load1=n/a"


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
    monkeypatch.setattr(statement_budget, "settle", lambda: ([], True))  # no thread of this process is waited for here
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


def test_the_end_of_the_run_waits_for_daemon_threads_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon thread started during the run (the hub's bus or load watch are such threads) is waited for like any
    other: its slow statement shortly after the last test fails the run in every worker, and one still running after
    the grace time is named - the exit check of the process would come too late for an xdist controller."""
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 2.0)
    release = threading.Event()

    def late() -> None:
        time.sleep(0.2)
        router.filter(_record(WRITTEN))

    finishing = threading.Thread(target=late, name="late daemon", daemon=True)
    stuck = threading.Thread(target=release.wait, name="stuck daemon", daemon=True)
    finishing.start()
    stuck.start()
    try:
        lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
    finally:
        release.set()
        stuck.join()
    assert WRITTEN in lines
    assert "thread 'stuck daemon' still runs after the last test" in "\n".join(lines)
    assert "late daemon" not in "\n".join(lines)


def test_the_end_of_the_run_waits_for_a_process_wide_growing_pool_until_it_is_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runner's pool for file work (`bulkio._pool`) keeps an idle thread for longer than the grace time: an idle
    thread of such a pool runs nothing and is not named, one still running a step at the deadline is."""
    monkeypatch.setattr(statement_budget, "ROUTER", statement_budget.Router())
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 0.5)
    holder = types.ModuleType("statement_budget_probe_pool")
    pool = GrowingPool("probe pool", idle_s=60)
    holder.pool = pool  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, holder.__name__, holder)
    release = threading.Event()
    try:
        pool.submit(int).result()  # its one thread is idle now, for longer than the grace time
        assert statement_budget.growing_pools().count(pool) == 1
        assert "probe pool_0" not in "\n".join(statement_budget.finish(SimpleNamespace()))  # type: ignore[arg-type]
        pool.submit(release.wait)
        lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
        assert f"thread 'probe pool_0' still runs after the last test: {statement_budget.UNSEEN}" in lines
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert statement_budget.busy_pools([], time.monotonic()) == []


def test_the_end_of_the_run_follows_work_handed_on_to_a_drained_executor_or_a_new_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of 4d643a9: a job still running hands its slow statement to an executor whose no-ops had already met,
    and a pool step starts a thread that makes one later. The pass that drained them is not quiet (a queue not empty,
    a thread it did not know), so the end of the run passes again until the run is quiet, and both statements fail
    the run."""
    router = statement_budget.Router()
    monkeypatch.setattr(statement_budget, "ROUTER", router)
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 3.0)
    holder = types.ModuleType("statement_budget_probe_chain")
    pool = GrowingPool("chain pool", idle_s=60)
    holder.pool = pool  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, holder.__name__, holder)
    second = 'hub.statement owner="(unattributed)" ms=200.0 statement=0 sql="SELECT handed_on"'
    third = 'hub.statement owner="(unattributed)" ms=200.0 statement=0 sql="SELECT from_a_new_thread"'

    def later_thread() -> None:
        time.sleep(0.3)
        router.filter(_record(third))

    def step() -> None:
        time.sleep(0.2)  # the end of the run has read its threads by now
        threading.Thread(target=later_thread, name="started by a step").start()

    with (
        ThreadPoolExecutor(1, thread_name_prefix="first executor") as first,
        ThreadPoolExecutor(1, thread_name_prefix="second executor") as handed,
    ):
        handed.submit(int).result()  # its worker exists and is idle

        def hand_on() -> None:
            time.sleep(0.3)  # the second executor's no-op has met the barrier by now
            handed.submit(router.filter, _record(second))

        first.submit(hand_on)
        pool.submit(step)
        try:
            lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
        finally:
            pool.shutdown(wait=True)
    assert second in lines
    assert third in lines
    assert not [line for line in lines if line.startswith(statement_budget.STILL_RUNS)]


def test_a_pass_of_the_end_of_the_run_is_not_quiet_while_a_pool_runs_a_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """The moment the executors hold their no-ops, a pool that still runs a step (here past the deadline) names its
    threads, and the pass is not quiet."""
    monkeypatch.setattr(statement_budget, "_BASELINE", set(threading.enumerate()))
    holder = types.ModuleType("statement_budget_probe_busy")
    pool = GrowingPool("busy pool", idle_s=60)
    holder.pool = pool  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, holder.__name__, holder)
    release = threading.Event()
    pool.submit(release.wait)
    try:
        alive, quiet = statement_budget.settle_pass(time.monotonic() + 0.2)
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert quiet is False
    assert alive == ["busy pool_0"]


class _ShutOnSubmit(ThreadPoolExecutor):
    """An executor shut down between the check of `drained` and its submit."""

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("cannot schedule new futures after shutdown")


def test_an_executor_shut_down_during_the_drain_leaves_the_pass_not_quiet() -> None:
    racing = _ShutOnSubmit(1)
    try:
        late, shut, found = statement_budget.drained({racing: 1}, time.monotonic() + 1)
    finally:
        racing.shutdown()
    assert (late, shut, found) == (set(), {racing}, None)


def test_the_end_of_the_run_reports_statements_and_threads_under_their_own_headers() -> None:
    thread = f"thread 'x' still runs after the last test: {statement_budget.UNSEEN}"
    assert statement_budget.report_outside([WRITTEN]) == statement_budget.report([WRITTEN])
    both = statement_budget.report_outside([WRITTEN, thread])
    assert both.startswith(statement_budget.report([WRITTEN]) + "\n1 thread(s) of the run still running after the")
    assert both.endswith(f"\n  {thread}")
    assert statement_budget.report_outside([thread]).startswith("1 thread(s) of the run still running")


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


def test_a_logger_switched_off_and_on_again_hides_no_slow_statement(
    monkeypatch: pytest.MonkeyPatch, slow_statements: statement_budget.SlowStatements
) -> None:
    """The second channel: a statement the hub counted over the budget whose record no filter saw - here the logger was
    disabled while it ran and enabled again before the end - fails the test; one whose record was seen does not. The
    hub's figures of this test are its own, so the window of the test itself counts none of them."""
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    collector = statement_budget.attach()
    try:
        collector.started = statement_budget.over_budget()
        timing.statement_done("SELECT seen", SLOW_SECONDS)
        assert statement_budget.unseen(collector) == 0
        monkeypatch.setattr(timing.LOG, "disabled", True)
        timing.statement_done("SELECT hidden", SLOW_SECONDS)
        monkeypatch.setattr(timing.LOG, "disabled", False)
        assert statement_budget.unseen(collector) == 1
        with pytest.raises(pytest.fail.Exception, match=r"1 statement\(s\) the hub counted over the budget wrote no"):
            statement_budget.fail_on(collector)
        collector.ended = statement_budget.over_budget()
        assert statement_budget.unseen(collector) == 1  # read where the window closed
        collector.started = (timing.Timings(), 0)  # figures a test put in place of the hub's: not the window's
        assert statement_budget.unseen(collector) == 0
        collector.started = None
        assert statement_budget.unseen(collector) == 0
    finally:
        statement_budget.detach(collector)
    slow_statements.take(_is("SELECT seen"))


def test_detach_of_the_last_collector_without_the_router_restores_the_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        monkeypatch.setattr(timing.LOG, "filters", [])
        collector = statement_budget.attach()
        assert statement_budget.detach(collector) is True
        assert "isEnabledFor" not in timing.LOG.__dict__
    finally:
        monkeypatch.undo()
        statement_budget.install()
    assert statement_budget.router_in_place()


def test_fixture_setup_is_reported_also_without_a_test_item() -> None:
    collector = statement_budget.SlowStatements()
    with statement_budget.fixture_setup("seed"):
        statement_budget.IN_CALL.clear()
        try:
            record = _record(_line("SELECT seed"))
            setattr(record, statement_budget.ORIGIN, statement_budget.Origin(None, ()))
            collector.filter(record)
        finally:
            statement_budget.IN_CALL.set()
    with pytest.warns(statement_budget.SlowFixtureStatement, match="fixture seed: "):
        assert statement_budget.report_setup(collector) == [
            f"fixture seed: {_line('SELECT seed')} [hub none; test none]"
        ]


def _timed(sql: str, ms: float, owner: str) -> str:
    """A line `statement_done` writes for `sql` under `owner` that took `ms`, with an origin as `describe` adds it."""
    shape = timing.shape_of(sql)
    written = f"hub.statement owner={json.dumps(owner)} ms={ms:.1f} statement={shape.digest}"
    written += f" sql={json.dumps(shape.text)}"
    return f"{written} [hub none; test none; machine load1=4.00; process gc=12.5ms/1 ended=10:00:00.000]"


LEASE_SWEEP = "DELETE FROM hub.browser_watch WHERE until <= %s"


def test_the_failure_lists_every_slow_statement_the_slowest_first_each_line_bounded() -> None:
    """Four background statements over the budget (the teardown of tr-d92fd77d7337 named one of four): all four in the
    failure text, the slowest first, each line cut to `SHOWN_CHARS`; a line without a duration last."""
    lines = [
        _timed("SELECT 1", 101.2, "live.leases"),
        _timed(LEASE_SWEEP, 247.5, "live.leases"),
        "2 statement(s) the hub counted over the budget wrote no record",
        _timed("SELECT 2", 130.0, "scheduler") + " " + "y" * statement_budget.SHOWN_CHARS,
        _timed("COMMIT", 180.0, "live.leases"),
    ]
    text = statement_budget.report(lines)
    shown = text.splitlines()[1:]
    assert text.startswith("5 hub statement(s) over the budget")
    assert [statement_budget.duration(line.strip()) for line in shown] == [247.5, 180.0, 130.0, 101.2, -1.0]
    assert all(len(line) <= statement_budget.SHOWN_CHARS + 2 for line in shown)
    assert shown[2].endswith("...")
    assert shown[0] == f"  {lines[1]}"


def test_a_brief_line_names_duration_owner_collections_and_statement() -> None:
    assert statement_budget.brief(_timed(LEASE_SWEEP, 247.5, "live.leases")) == (
        "247.5 ms live.leases gc=12.5ms/1: DELETE FROM hub.browser_watch WHERE until <= %s"
    )
    assert statement_budget.brief(WRITTEN) == f"{SLOW_MS} ms GET /v1/x: COMMIT"  # a line without its origin
    other = "x" * 500
    assert statement_budget.brief(other) == "x" * (statement_budget.BRIEF_CHARS - 3) + "..."
    assert statement_budget.duration(statement_budget.brief(WRITTEN)) == float(SLOW_MS)


def test_the_run_lists_every_slow_statement_of_its_failed_tests_the_slowest_first() -> None:
    """`end` notes one short line per slow statement on the test (`SLOW_PROPERTY`), its teardown report carries them -
    also from an xdist worker - and the run's summary lists them all, the slowest first, with the test's ID."""
    item = cast(pytest.Item, SimpleNamespace(stash=pytest.Stash(), path=Path("x.py"), user_properties=[]))
    collector = statement_budget.SlowStatements()
    for line in (_timed("SELECT 1", 101.2, "live.leases"), _timed(LEASE_SWEEP, 247.5, "live.leases")):
        collector.filter(_record(line))
    item.stash[statement_budget.COLLECTOR] = collector
    with pytest.raises(pytest.fail.Exception, match=r"2 hub statement\(s\) over the budget"):
        statement_budget.end(item)
    named = [value for name, value in item.user_properties if name == statement_budget.SLOW_PROPERTY]
    assert named == [
        "101.2 ms live.leases gc=12.5ms/1: SELECT ?",
        "247.5 ms live.leases gc=12.5ms/1: DELETE FROM hub.browser_watch WHERE until <= %s",
    ]
    plugin = statement_budget.Plugin()
    for when in ("call", "teardown"):  # only the teardown report carries them once
        plugin.pytest_runtest_logreport(
            cast(pytest.TestReport, SimpleNamespace(when=when, nodeid="t.py::a", user_properties=item.user_properties))
        )
    other = [(statement_budget.SLOW_PROPERTY, "180.0 ms x: COMMIT"), ("slow_fixture_statement", "fixture seed: x")]
    plugin.pytest_runtest_logreport(
        cast(pytest.TestReport, SimpleNamespace(when="teardown", nodeid="t.py::b", user_properties=other))
    )
    written: list[str] = []
    reporter = SimpleNamespace(
        config=SimpleNamespace(),
        section=lambda title, **_: written.append(title),
        write_line=written.append,
    )
    plugin.pytest_terminal_summary(cast(pytest.TerminalReporter, reporter))
    assert written == [
        "hub statements over the budget in tests (priority 1), slowest first",
        f"{named[1]} [t.py::a]",
        "180.0 ms x: COMMIT [t.py::b]",
        f"{named[0]} [t.py::a]",
    ]


def test_end_and_taker_of_an_item_outside_the_window() -> None:
    assert statement_budget.end(SimpleNamespace(stash=pytest.Stash())) is None  # type: ignore[arg-type,func-returns-value]
    assert not statement_budget.taker(SimpleNamespace(path=statement_budget.HUB_TESTS.parents[3] / "x.py"))  # type: ignore[arg-type]


def test_the_end_of_the_run_names_a_busy_worker_alive_before_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """An executor with a worker from before the run and one started during it: both are drained, both named."""
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 0.3)
    release = threading.Event()
    with ThreadPoolExecutor(2, thread_name_prefix="mixed executor") as mixed:
        first = mixed.submit(release.wait)
        monkeypatch.setattr(statement_budget, "_BASELINE", set(threading.enumerate()))
        second = mixed.submit(release.wait)
        time.sleep(0.05)
        try:
            alive, quiet = statement_budget.settle()
        finally:
            release.set()
            first.result()
            second.result()
    assert sorted(name for name in alive if name.startswith("mixed executor")) == [
        "mixed executor_0",
        "mixed executor_1",
    ]
    assert quiet is False


def test_a_run_never_found_quiet_fails_also_without_a_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of 5625ea6: a last pass that was not quiet but named nothing (the barrier's wait ran out just as the
    threads ended) fails the run with its own line, under the threads' header."""
    monkeypatch.setattr(statement_budget, "ROUTER", statement_budget.Router())
    monkeypatch.setattr(statement_budget, "GRACE_SECONDS", 0.0)
    monkeypatch.setattr(statement_budget, "settle_pass", lambda deadline: ([], False))
    lines = statement_budget.finish(SimpleNamespace())  # type: ignore[arg-type]
    assert lines == [f"{statement_budget.NOT_QUIET}: {statement_budget.UNSEEN}"]
    assert statement_budget.report_outside(lines).startswith("1 thread(s) of the run still running")


def test_the_plugin_hands_the_statements_after_the_last_test_to_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The controller takes a worker's lines (`pytest_testnodedown`), the end of the run fails on them
    (`pytest_sessionfinish`) and its summary prints them (`pytest_terminal_summary`)."""
    plugin = statement_budget.Plugin()
    config = SimpleNamespace()
    plugin.pytest_testnodedown(SimpleNamespace(config=config), None)  # a worker without output
    plugin.pytest_testnodedown(
        SimpleNamespace(config=config, workeroutput={statement_budget.OUTSIDE_TESTS: [WRITTEN]}), None
    )
    assert getattr(config, statement_budget.OUTSIDE_TESTS) == [WRITTEN]
    monkeypatch.setattr(statement_budget, "ROUTER", statement_budget.Router())
    monkeypatch.setattr(statement_budget, "settle", lambda: ([], True))
    session = SimpleNamespace(config=config, exitstatus=pytest.ExitCode.OK)
    plugin.pytest_sessionfinish(session, 0)  # type: ignore[arg-type]
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    clean = SimpleNamespace(config=SimpleNamespace(), exitstatus=pytest.ExitCode.OK)
    plugin.pytest_sessionfinish(clean, 0)  # type: ignore[arg-type]
    assert clean.exitstatus == pytest.ExitCode.OK
    written: list[tuple[str, ...]] = []
    reporter = SimpleNamespace(
        config=config,
        section=lambda title, **_: written.append(("section", title)),
        write_line=lambda line: written.append(("line", line)),
    )
    plugin.pytest_terminal_summary(reporter)  # type: ignore[arg-type]
    plugin.pytest_terminal_summary(SimpleNamespace(config=SimpleNamespace()))  # type: ignore[arg-type]
    assert written == [
        ("section", "hub statements over the budget outside any test (priority 1)"),
        ("line", statement_budget.report([WRITTEN])),
    ]


def test_the_budget_holds_for_every_platform_test_and_not_for_the_legacy_run(request: pytest.FixtureRequest) -> None:
    """`tests/platform/conftest.py` registers the hooks once for the platform run, whatever directory a test lies
    in; the legacy run gets none."""
    config = request.config
    plugin = config.pluginmanager.get_plugin(statement_budget.PLUGIN)
    assert isinstance(plugin, statement_budget.Plugin)
    assert platform_conftest.budget_plugin(config) is plugin
    assert statement_budget.JUDGES is config.pluginmanager.has_plugin("response_times_recorder")  # set by the conftest
    assert platform_conftest.budget_plugin(SimpleNamespace(inipath=None)) is None  # type: ignore[arg-type]
    fresh = SimpleNamespace(inipath=platform_conftest.PLATFORM_INI, pluginmanager=pytest.PytestPluginManager())
    assert isinstance(platform_conftest.budget_plugin(fresh), statement_budget.Plugin)  # type: ignore[arg-type]


PROBE = """
from unittest.mock import patch

from agent_hub.http import maximum, timing


def test_an_in_process_hub_outside_the_hub_tests():
    with patch.object(timing, "TIMINGS"):
        timing.statement_done("SELECT probe", maximum.DEFAULT_SECONDS + 0.076)
"""


def _probe_run(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    """The probe in a platform run of its own with the platform's root conftest; `extra` adds options."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    probe = tmp_path / "test_probe.py"
    probe.write_text(PROBE)
    root = statement_budget.HUB_TESTS.parents[2]
    paths = [str(root), str(root / "scripts"), os.environ.get("PYTHONPATH", "")]
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(platform_conftest.PLATFORM_INI),
            "--rootdir",
            str(tmp_path),
            "-p",
            "tests.platform.conftest",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            *extra,
            "-q",
            str(probe),
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(paths), "AGENT_RESPONSE_TIMES_LOG": str(tmp_path / "log")},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_slow_statement_of_a_test_outside_the_hub_tests_is_reported_and_judged_only_in_a_measuring_run(
    tmp_path: Path,
) -> None:
    """A test anywhere in the platform run - here a file outside `tests/platform/hub`, as the in-process hub of
    `tests/platform/tool/realhub` - has its own slow statement named, in a run of its own with the platform's root
    conftest. A test of the software never fails for it (docs/a38.md, ADR-3753): the run reports it in its closing list
    and warnings and passes. A measuring run of the response times (`-p response_times_recorder`) fails the test."""
    tested = _probe_run(tmp_path / "tested")
    assert tested.returncode == 0, tested.stdout + tested.stderr
    assert "1 passed" in tested.stdout, tested.stdout
    assert "hub statements over the budget in tests (priority 1), slowest first" in tested.stdout, tested.stdout
    assert "SlowStatement" in tested.stdout, tested.stdout
    measured = _probe_run(tmp_path / "measured", "-p", "response_times_recorder")
    assert measured.returncode == 1, measured.stdout + measured.stderr
    assert "ERROR at teardown of test_an_in_process_hub_outside_the_hub_tests" in measured.stdout, measured.stdout
    assert "1 hub statement(s) over the budget" in measured.stdout
    assert 'sql="SELECT probe" [hub none; test ' in measured.stdout


def test_outside_a_measuring_run_no_slow_statement_fails_a_test_or_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without `JUDGES` every place that fails in a measuring run reports instead: the end of a test's window (with its
    note for the closing list and the warning `SlowStatement`), a hub process's stderr, the end of the run and the
    process's exit. A `take` outside `TAKERS` still fails, since it is no time."""
    monkeypatch.setattr(statement_budget, "JUDGES", False)
    item = cast(pytest.Item, SimpleNamespace(stash=pytest.Stash(), path=Path("x.py"), user_properties=[]))
    collector = statement_budget.SlowStatements()
    collector.filter(_record(WRITTEN))
    item.stash[statement_budget.COLLECTOR] = collector
    with pytest.warns(statement_budget.SlowStatement, match="reported \\(not failed\\)"):
        statement_budget.end(item)
    assert [name for name, _ in item.user_properties] == [statement_budget.SLOW_PROPERTY]
    with pytest.warns(statement_budget.SlowStatement):
        statement_budget.fail_on_slow_statements(WRITTEN)
    plugin = statement_budget.Plugin()
    monkeypatch.setattr(statement_budget, "ROUTER", statement_budget.Router())
    monkeypatch.setattr(statement_budget, "settle", lambda: ([], True))
    session = SimpleNamespace(config=SimpleNamespace(), exitstatus=pytest.ExitCode.OK)
    setattr(session.config, statement_budget.OUTSIDE_TESTS, [WRITTEN])
    plugin.pytest_sessionfinish(session, 0)  # type: ignore[arg-type]
    assert session.exitstatus == pytest.ExitCode.OK
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)
    statement_budget.ROUTER.filter(_record(WRITTEN))
    statement_budget.at_exit()
    assert exits == []
    assert WRITTEN in capsys.readouterr().err
    elsewhere = SimpleNamespace(
        stash=pytest.Stash(), path=statement_budget.HUB_TESTS / "tasks" / "test_x.py", user_properties=[]
    )
    taken = statement_budget.SlowStatements()
    taken.filter(_record(WRITTEN))
    taken.take(lambda text: True)
    elsewhere.stash[statement_budget.COLLECTOR] = taken
    with pytest.raises(pytest.fail.Exception, match="only the tests of the timing machinery may take"):
        statement_budget.end(elsewhere)  # type: ignore[arg-type]


def test_every_slow_statement_line_of_a_hub_process_fails_the_test() -> None:
    prefixed = f"WARNING agent_hub.timing: {WRITTEN}"
    stderr = "\n".join(["INFO: Application shutdown complete.", WRITTEN, prefixed, "peak 1234"])
    assert statement_budget.slow_lines(stderr) == [WRITTEN, WRITTEN]
    assert statement_budget.slow_lines(stderr.encode()) == [WRITTEN, WRITTEN]
    statement_budget.fail_on_slow_statements(b"peak 1234\n")
    with pytest.raises(pytest.fail.Exception, match="2 hub statement"):
        statement_budget.fail_on_slow_statements(stderr)
