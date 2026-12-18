"""Every hub statement over the budget fails the hub test that ran it (CONTRIBUTING.md, "Priority 1 owner rules" and
"Every hub call within 100 ms"; ADR-1191).

The hub writes one `hub.statement` warning on the logger `agent_hub.timing` for every statement over
`agent_hub.http.timing.BUDGET_SECONDS` (`statement_done`). A test never leaves such a line out, filters it or
tolerates it. The hooks of `tests/platform/hub/conftest.py` attach a collector before the first fixture of a test is set
up (`begin`) and check it after the last one is torn down (`end`): every record of that logger that names a slow
statement while the test runs - in the setup and teardown of its fixtures of every scope, in its call, from any
thread - counts, and the test fails with each statement, owner and duration. There is no tolerance, no retry and no
marker that lets a test opt out. A hub process a test starts writes the same line to its stderr;
`fail_on_slow_statements` fails the test on each such line of it, wherever it stands in the line.

**Fixture setup.** One kind of statement is told apart, and only when it is identified positively: a statement the code
of a fixture runs to prepare or remove its data, outside any request and outside the test's call. Such code runs inside
`fixture_setup(<name>)`. A slow statement counts as fixture setup only when all of these hold where its record is made:
the marker of `fixture_setup` is set in the context, the test is in its setup or teardown phase (never its call,
`IN_CALL`), and the statement has no owner (`agent_hub.http.timing.CURRENT` is empty: no request, job, signal, thread
or task of the hub runs it, so its line names `(unattributed)`). Such a statement does not fail the test but stays
visible: its `hub.statement` line is written as always, the test gets the warning `SlowFixtureStatement` (pytest's
warnings summary, with the test's ID) and the user property `slow_fixture_statement` (the JUnit report). Every other
slow statement fails: one inside a request, one of a job or task, one of unknown origin, one in the call phase also
under the marker, one of another thread that does not carry the marker. No pattern of statements decides it.

Only a test of the timing machinery itself makes a statement slow on purpose (`pg_sleep` on the server) to prove that
the line is written. It takes exactly the records it caused with `SlowStatements.take`, which fails when they are
missing; every other record still fails the test.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import warnings
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar

import pytest

from agent_hub.http import timing

MARK = "hub.statement "
"""The start of the message `statement_done` writes."""
UNOWNED = f"{MARK}owner={json.dumps(timing.UNATTRIBUTED)} "
"""The start of the message of a statement without an owner."""
LINE = re.compile(r"hub\.statement owner=.*$")
"""A `hub.statement` line anywhere in a line of a hub process's stderr, with or without a prefix of its handler."""

SETUP: ContextVar[str | None] = ContextVar("statement_budget_fixture_setup", default=None)
"""The name `fixture_setup` sets for the code of a fixture that prepares or removes its data."""
IN_CALL = threading.Event()
"""Set while a hub test's call runs (`pytest_runtest_call` of `tests/platform/hub/conftest.py`): no statement of that
phase counts as fixture setup."""
COLLECTOR = pytest.StashKey["SlowStatements"]()
"""The collector of the running test (`begin`)."""


class SlowFixtureStatement(UserWarning):
    """A slow statement of fixture setup (module docstring): reported with the test, not failed."""


@contextlib.contextmanager
def fixture_setup(name: str) -> Iterator[None]:
    """Mark the statements run inside as the setup or teardown of the fixture `name` (module docstring). It exempts
    nothing in a test's call, inside a request or under another owner of the hub, and nothing in a thread that does not
    carry this context."""
    if not name:
        raise ValueError("fixture_setup names the fixture")
    token = SETUP.set(name)
    try:
        yield
    finally:
        SETUP.reset(token)


def slow(record: logging.LogRecord) -> bool:
    """`record` names a slow statement: a record of the timing logger whose message starts as `statement_done`'s,
    at any level."""
    return record.name == timing.LOGGER and record.getMessage().startswith(MARK)


def setup_of(record: logging.LogRecord) -> str | None:
    """The fixture whose setup ran the slow statement of `record`, read where the record is made; None unless every
    condition of the module docstring holds, so the statement fails."""
    name = SETUP.get()
    if name is None or IN_CALL.is_set() or timing.CURRENT.get() is not None:
        return None
    if not record.getMessage().startswith(UNOWNED):
        return None
    return name


class SlowStatements(logging.Filter):
    """The `hub.statement` records of the timing logger while a test runs (module docstring): `records` fail the test,
    `setup_records` (each with its fixture) are reported.

    A filter of the logger itself, not a handler: the logger runs it for every record it writes, in the thread and
    context that writes it, whatever its handlers and `propagate` are, and a log configuration a test applies in its
    process (`logging.config.dictConfig`, as `uvicorn.Config` does with `agent_hub.cli.log_config` for a hub served in
    the test's process) replaces the logger's handlers but keeps its filters. It lets every record through."""

    def __init__(self) -> None:
        super().__init__()
        self._lock_records = threading.Lock()
        self._records: list[logging.LogRecord] = []
        self._setup: list[tuple[str, logging.LogRecord]] = []

    def filter(self, record: logging.LogRecord) -> bool:
        if slow(record):
            fixture = setup_of(record)
            with self._lock_records:
                if fixture is None:
                    self._records.append(record)
                else:
                    self._setup.append((fixture, record))
        return True

    @property
    def records(self) -> list[logging.LogRecord]:
        with self._lock_records:
            return list(self._records)

    @property
    def setup_records(self) -> list[tuple[str, logging.LogRecord]]:
        with self._lock_records:
            return list(self._setup)

    def take(self, wanted: Callable[[str], bool], count: int = 1, *, setup: bool = False) -> list[str]:
        """The messages of the records `wanted` selects, removed from the collection (from `setup_records` with
        `setup`): exactly `count` of them, else the test fails. Only for a statement a test of this machinery or of the
        timing made slow on purpose."""
        with self._lock_records:
            if setup:
                found = [record for _, record in self._setup if wanted(record.getMessage())]
                self._setup = [(name, record) for name, record in self._setup if record not in found]
            else:
                found = [record for record in self._records if wanted(record.getMessage())]
                for record in found:
                    self._records.remove(record)
        messages = [record.getMessage() for record in found]
        assert len(messages) == count, f"expected {count} induced slow statement(s), found {messages}"
        return messages


def _always_warns(level: int) -> bool:
    """`isEnabledFor` of the timing logger while a test runs: WARNING and above always, whatever a level of the logger
    or of an ancestor (`caplog.at_level(logging.ERROR)` without a logger raises the root's) or `logging.disable` says,
    so `statement_done` always creates its `hub.statement` record and the collector sees it; below WARNING as before.
    Each handler still decides by its own level what it writes."""
    return level >= logging.WARNING or logging.Logger.isEnabledFor(timing.LOG, level)


_ATTACHED: list[SlowStatements] = []
"""The collectors attached now (the running test's, and one a test of this module attaches beside it)."""


def attach() -> SlowStatements:
    """A collector as a filter of the timing logger (`SlowStatements`), whose WARNING records are always created while a
    collector is attached (`_always_warns`)."""
    collector = SlowStatements()
    timing.LOG.addFilter(collector)
    timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    _ATTACHED.append(collector)
    return collector


def detach(collector: SlowStatements) -> bool:
    """Remove the collector, and `_always_warns` with the last one; whether both were still in place (else a test
    removed one, and an overrun after that would have gone unseen)."""
    attached = collector in timing.LOG.filters and timing.LOG.__dict__.get("isEnabledFor") is _always_warns
    timing.LOG.removeFilter(collector)
    if collector in _ATTACHED:
        _ATTACHED.remove(collector)
    if _ATTACHED:
        timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    else:
        timing.LOG.__dict__.pop("isEnabledFor", None)
    return attached


def report(messages: Iterable[str]) -> str:
    """The failure text: one line per slow statement, with its statement, owner and milliseconds as the hub wrote
    them."""
    lines = list(messages)
    budget = f"{timing.BUDGET_SECONDS * 1000:.0f} ms"
    return (
        f"{len(lines)} hub statement(s) over the {budget} budget (priority 1, CONTRIBUTING.md"
        ' "Priority 1 owner rules"):\n' + "\n".join(f"  {line}" for line in lines)
    )


def fail_on(collector: SlowStatements, *, attached: bool = True) -> None:
    """Fail the running test when the collector holds a slow statement that is no fixture setup, when it was no
    longer attached at the test's end (`detach`), or when the timing logger is `disabled` (its records never reach a
    filter): each of the last two would hide every later overrun. A level or `logging.disable` cannot hide one
    (`_always_warns`)."""
    left = [record.getMessage() for record in collector.records]
    if left:
        pytest.fail(report(left), pytrace=False)
    if not attached:
        pytest.fail(f"the collector of slow statements was removed from {timing.LOGGER}: an overrun would be hidden")
    if timing.LOG.disabled:
        pytest.fail(f"the logger {timing.LOGGER} is disabled: an overrun would be hidden")


def report_setup(collector: SlowStatements, item: pytest.Item | None = None) -> list[str]:
    """Make each slow statement of fixture setup visible with the test: the warning `SlowFixtureStatement` and, with
    `item`, its user property `slow_fixture_statement`; the lines, each with its fixture."""
    lines = [f"fixture {name}: {record.getMessage()}" for name, record in collector.setup_records]
    for line in lines:
        warnings.warn(
            SlowFixtureStatement(f"slow statement of fixture setup, reported (not failed): {line}"), stacklevel=2
        )
        if item is not None:
            item.user_properties.append(("slow_fixture_statement", line))
    return lines


def begin(item: pytest.Item) -> None:
    """Attach the collector of `item` before the first of its fixtures is set up (`pytest_runtest_setup`)."""
    item.stash[COLLECTOR] = attach()


def end(item: pytest.Item) -> None:
    """After the last fixture of `item` is torn down (`pytest_runtest_teardown`, also those of a wider scope that end
    with it): report its fixture setup and fail it on every other slow statement (`fail_on`)."""
    collector = item.stash.get(COLLECTOR, None)
    if collector is None:
        return
    del item.stash[COLLECTOR]
    attached = detach(collector)
    report_setup(collector, item)
    fail_on(collector, attached=attached)


def slow_lines(stderr: str | bytes) -> list[str]:
    """The `hub.statement` lines in the stderr of a hub process, from `hub.statement` to the end of each line."""
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
    return [found.group(0) for line in text.splitlines() if (found := LINE.search(line)) is not None]


def fail_on_slow_statements(stderr: str | bytes) -> None:
    """Fail the running test on every `hub.statement` line of a hub process's stderr: a hub process carries no marker
    of fixture setup, so every such line counts."""
    found = slow_lines(stderr)
    if found:
        pytest.fail(report(found), pytrace=False)
