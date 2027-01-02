"""Every hub statement over the budget is named with the hub test that ran it (CONTRIBUTING.md, "Priority 1 owner rules"
and the rule of the maximum response times; ADR-1191).

**Who judges.** A test of the software never fails because a statement took longer than the budget (docs/a38.md,
ADR-3753): only a measuring run of the response times judges it (`JUDGES`, set by `tests/platform/conftest.py` from
`tests/platform/timing_guard.py` `measuring`). In every other run the machinery below collects, stamps and names each
slow statement exactly as it does in a measuring run, but where it would fail a test or the run it reports instead:
the warning `SlowStatement` and the user property `SLOW_PROPERTY` of the test, the run's closing list, and a line on
stderr for one made after the run. What the rest of this text says fails, fails only where `JUDGES` is true.

The hub writes one `hub.statement` warning on the logger `agent_hub.timing` for every statement over its
maximum, the budget: the default, or the higher maximum of its request (`agent_hub.http.maximum`). A test never leaves
such a line out, filters it or tolerates it. One filter of that logger (`ROUTER`) is installed for the whole platform
run when `tests/platform/conftest.py` configures the run, before any test file is collected, and that conftest registers
the hooks of `Plugin` for every test of the platform run - also a test outside `tests/platform/hub` that serves a hub in
its process (`tests/platform/tool/realhub`). They open a test's window before the first fixture of the test is set
up (`begin`) and close it after the last one is torn down (`end`): every record that names a slow statement while
the window is open - in the setup and teardown of its fixtures of every scope, in its call, from any thread - fails
the test with each statement, owner and duration. A record made while no window is open - at collection, between
two tests, in a thread of an earlier test or a process-wide executor - fails the next test; one made after the last
test fails the run (`finish`, `Plugin.pytest_sessionfinish`, also for xdist workers, whose lines the controller
takes in `Plugin.pytest_testnodedown`), after it waited a bounded time for the threads started during the run, daemon
threads included, and named every one still running; one made later still ends the process with status 1 at its exit
(`at_exit`). There is no tolerance, no retry and no marker that lets a test opt out. A hub process a test starts
writes the same line to its stderr; `fail_on_slow_statements` fails the test on each such line of it, wherever it
stands in the line.

**A second channel.** A logger can be switched off and on again within a test (`disabled`, a removed filter, a
replaced `isEnabledFor`), and a record that is never made reaches no filter. So the window also reads the hub's own
count of statements over the budget (`agent_hub.http.timing.TIMINGS`, `over_budget`) when it opens and when it closes:
when the count grew by more than the records the window saw, the test fails (`unseen`).

**Fixture setup.** One kind of statement is told apart, and only when it is identified positively: a statement the code
of a fixture runs to prepare or remove its data, outside any request and outside the test's call. Such code runs inside
`fixture_setup(<name>)`. A slow statement counts as fixture setup only when all of these hold where its record is made:
the marker of `fixture_setup` is set in the context, the test is in its setup or teardown phase (never its call,
`IN_CALL`), the statement has no owner (`agent_hub.http.timing.CURRENT` is empty: no request, job, signal, thread or
task of the hub runs it, so its line names `(unattributed)`), and no code of the hub stands on the stack that runs it
other than its connection plumbing (`PLUMBING`): a job, route or helper of the hub called straight from a fixture has
no owner either, but it is hub work, so it fails. Such a statement does not fail the test but stays
visible: its `hub.statement` line is written as always, the test gets the warning `SlowFixtureStatement` (pytest's
warnings summary, with the test's ID) and the user property `slow_fixture_statement` (the JUnit report). Every other
slow statement fails: one inside a request, one of a job or task, one of unknown origin, one in the call phase also
under the marker, one of another thread that does not carry the marker, one the hub's own code runs. No pattern of
statements decides it. The marker belongs to the fixture whose code sets it: the setup of every fixture starts without
it (`Plugin.pytest_fixture_setup`), so a fixture that another fixture's marked code sets up inherits nothing, and a
`fixture_setup` block still open when its fixture returns or yields - which would leave the marker set for the fixtures
after it - fails the test, as one still open after a teardown or at the start of the call does.

**Origin.** Every line of a statement the hub's timing wrote (`statement_done`) names where it was run, read from the
stack of the thread that ran it (`origin`): the innermost code of the hub outside its plumbing (`hub ...`), or `hub
none` when there is none, and the innermost frames of the tests (`test ...`). A failure and a report of fixture setup
carry it, so each slow statement is told apart as a test's own SQL or as hub work by evidence, not by its text.

**Machine.** The same line names the pressure of the machine when the record was made (`pressure`): the share of the
last 10 s in which a task waited for a CPU or for I/O (Linux's pressure stall information) and the load of the last
minute. It decides nothing and exempts nothing; it shows whether a slow statement met a machine whose CPUs or disk
were saturated (the shards run two workers beside the PostgreSQL service on one runner), so its cause is told apart by
evidence.

**Process.** The line also names how long the garbage collector of this process stopped it while the statement was being
timed (`gc=<ms>/<collections>`, `COLLECTIONS`), and when the statement ended (`ended=`, UTC), which finds its line in
the server's log. The budget is measured in the hub's process: a collection holds every thread of it, so a statement the
server answered at once is slow there by the length of the collection. `tests/platform/heap.py` keeps it short, as the
served hub does: a collection walks only what the running test built. For an `executemany` it adds that word
(`batched`): the hub times the whole batch, while the server's log names each row's statement alone. This decides
nothing and exempts nothing either.

**Waits.** The line ends with what the statement waited for (`waits cause=...`, `tests/platform/hub/server_waits.py`):
the wait events of its server process sampled while it ran, the server's WAL syncs, and the stall times and the disk's
flushes of the machine in the same span. So a red run names the cause of each overrun: the disk, a lock, the CPU or the
test's own process. A statement whose connection cannot be read carries none. This decides nothing and exempts nothing
either.

**Every one named.** A failure text lists every slow statement, the slowest first, each line cut to `SHOWN_CHARS`
(`report`). A test that fails on them also carries one short line per statement (`brief`: milliseconds, owner,
collections, statement) as its user property `SLOW_PROPERTY`, and the run lists them all, the slowest first, with the
test's ID, last before pytest's short summary (`Plugin.pytest_terminal_summary`): a long captured output between the
failure and the end of the run no longer hides one from a kept tail of the output.

Only a test of the timing machinery itself makes a statement slow on purpose (`pg_sleep` on the server) to prove that
the line is written. It takes exactly the records it caused with `SlowStatements.take`, which fails when they are
missing; every other record still fails the test. Only the files of `TAKERS` may take a record: the fixture
`slow_statements` is refused elsewhere, and a `take` in any other test fails it (`end`).
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import gc
import json
import logging
import os
import re
import sys
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_runner.bulkio import GrowingPool
from tests.platform.hub import server_waits

JUDGES = True
"""Whether a slow statement fails its test and the run (module docstring, "Who judges"): true only in a measuring run of
the response times; `tests/platform/conftest.py` sets it for the platform run. True by default, so a test of this
machinery sees it judge."""
MARK = "hub.statement "
"""The start of the message `statement_done` writes."""
UNOWNED = f"{MARK}owner={json.dumps(timing.UNATTRIBUTED)} "
"""The start of the message of a statement without an owner."""
LINE = re.compile(r"hub\.statement owner=.*$")
"""A `hub.statement` line anywhere in a line of a hub process's stderr, with or without a prefix of its handler."""

SETUP: ContextVar[str | None] = ContextVar("statement_budget_fixture_setup", default=None)
"""The name `fixture_setup` sets for the code of a fixture that prepares or removes its data."""
IN_CALL = threading.Event()
"""Set while a platform test's call runs (`Plugin.pytest_runtest_call`): no statement of that
phase counts as fixture setup."""
COLLECTOR = pytest.StashKey["SlowStatements"]()
"""The collector of the running test (`begin`)."""

_THIS = os.path.realpath(__file__)
_TIMING = os.path.realpath(timing.__file__)
_HUB_SOURCE = os.path.dirname(os.path.dirname(_TIMING))
"""`src/agent_hub`."""
PLUMBING = frozenset({_TIMING, os.path.join(_HUB_SOURCE, "db", "pool.py")})
"""The hub's connection plumbing: the timing of a statement and the pool. A frame of it says nothing about who runs a
statement, so `origin` passes over it."""
_TESTS = os.path.dirname(os.path.dirname(os.path.dirname(_THIS)))
"""`tests`."""
_REPO = os.path.dirname(_TESTS)
TEST_FRAMES = 3
"""How many frames of the tests `origin` names, innermost first."""
ORIGIN = "statement_budget_origin"
"""The attribute of a `hub.statement` record that holds its `Origin` (`stamp`)."""


@functools.cache
def _real(filename: str) -> str:
    return os.path.realpath(filename)


@dataclass(frozen=True)
class Origin:
    """Where a slow statement was run (module docstring, "Origin"): the innermost frame of the hub's own code outside
    its plumbing (`hub`, None when there is none) and the innermost frames of the tests (`tests`); with `machine` also
    the pressure of the machine when its record was made (`pressure`, module docstring, "Machine"), and with `process`
    the collector's share of it and its end (`collected`, module docstring, "Process"), and with `waits` what it waited
    for (module docstring, "Waits")."""

    hub: str | None
    tests: tuple[str, ...]
    machine: str | None = None
    process: str | None = None
    waits: server_waits.Marked | None = None

    def text(self) -> str:
        where = f"hub {self.hub or 'none'}; test {' < '.join(self.tests) or 'none'}"
        waited = None if self.waits is None else self.waits.text()
        for name, found in (("machine", self.machine), ("process", self.process), ("waits", waited)):
            where += f"; {name} {found}" if found else ""
        return f"[{where}]"


PRESSURE = Path("/proc/pressure")
"""Linux's pressure stall information: the share of the last 10 s in which at least one task waited for a CPU or for
I/O (`some`), and in which every non-idle task waited for I/O at once (`full`)."""


def _stall(path: Path, kind: str) -> str:
    """`avg10` of the line `kind` (`some` or `full`) of the pressure file `path`, as `<value>%`; `n/a` when it cannot
    be read."""
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            fields = line.split()
            if fields and fields[0] == kind:
                found = dict(field.split("=", 1) for field in fields[1:] if "=" in field)
                return f"{float(found['avg10']):.1f}%"
    except (OSError, ValueError, KeyError):
        pass
    return "n/a"


def pressure(root: Path = PRESSURE) -> str:
    """The pressure of the machine now (module docstring, "Machine"): the CPU stall share, the I/O stall shares (some
    and full) of the last 10 s and the load average of the last minute; each `n/a` when it cannot be read."""
    try:
        load = f"{os.getloadavg()[0]:.2f}"
    except OSError:
        load = "n/a"
    return (
        f"cpu_some_avg10={_stall(root / 'cpu', 'some')} io_some_avg10={_stall(root / 'io', 'some')}"
        f" io_full_avg10={_stall(root / 'io', 'full')} load1={load}"
    )


COLLECTIONS: deque[tuple[float, float]] = deque(maxlen=256)
"""The start and end (`time.perf_counter`) of the last garbage collections of this process that took
`COLLECTION_SECONDS` or longer (`collecting`)."""
COLLECTION_SECONDS = 0.001
_COLLECTING: list[float] = []
"""The start of the collection that runs now."""
LONGEST = [0.0]
"""The seconds of the longest collection since `tests/platform/heap.py` set it to 0, before each test."""


def collecting(phase: str, info: dict[str, int]) -> None:
    """The callback of the garbage collector (`gc.callbacks`, `install`): no lock and next to no work, because it runs
    in whatever thread allocates, also in the middle of a statement. Collections never nest."""
    now = time.perf_counter()
    if phase == "start":
        _COLLECTING[:] = [now]
    elif _COLLECTING:
        begun = _COLLECTING.pop()
        LONGEST[0] = max(LONGEST[0], now - begun)
        if now - begun >= COLLECTION_SECONDS:
            COLLECTIONS.append((begun, now))


def collected(record: logging.LogRecord, now: float) -> str:
    """How long collections stopped the process during the statement of `record`, which ended at `now`
    (`time.perf_counter`), their number, and the time of its end (module docstring, "Process")."""
    ended = datetime.fromtimestamp(record.created, UTC).strftime("%H:%M:%S.%f")[:-3]
    args = record.args
    if not isinstance(args, tuple) or len(args) < 2 or not isinstance(args[1], float):
        return f"gc=n/a ended={ended}"
    begun = now - args[1] / 1000
    held = [min(end, now) - max(start, begun) for start, end in list(COLLECTIONS) if end > begun and start < now]
    return f"gc={sum(held) * 1000:.1f}ms/{len(held)} ended={ended}"


def timed_by(frame: FrameType | None) -> FrameType | None:
    """The frame that called `statement_done` for the record made below `frame`: a method of the hub's cursor or
    connection."""
    while frame is not None and frame.f_code is not timing.statement_done.__code__:
        frame = frame.f_back
    return None if frame is None else frame.f_back


def batched(frame: FrameType | None) -> bool:
    """The statement whose record is made below `frame` is an `executemany` of the hub's cursor: that method called
    `statement_done`."""
    caller = timed_by(frame)
    return caller is not None and caller.f_code is timing.TimedCursor.executemany.__code__


def waited(record: logging.LogRecord, frame: FrameType | None, now: float) -> server_waits.Marked | None:
    """What the statement of `record`, which ended at `now` (`time.perf_counter`), waited for (module docstring,
    "Waits"); None when its duration or its connection cannot be read."""
    caller, args = timed_by(frame), record.args
    if caller is None or not isinstance(args, tuple) or len(args) < 2 or not isinstance(args[1], float):
        return None
    timed = caller.f_locals.get("self")
    connection = getattr(timed, "_conn", None) if isinstance(timed, timing.TimedCursor) else timed
    if not isinstance(connection, psycopg.Connection):
        return None
    return server_waits.of(connection, args[1] / 1000, now)


def _where(frame: FrameType, path: str, root: str) -> str:
    return f"{os.path.relpath(path, root)}:{frame.f_lineno} in {frame.f_code.co_name}"


def origin(frame: FrameType | None) -> Origin:
    """The `Origin` of the statement whose record is made in `frame`'s thread, read from `frame` outwards."""
    hub: str | None = None
    tests: list[str] = []
    while frame is not None and (hub is None or len(tests) < TEST_FRAMES):
        path = _real(frame.f_code.co_filename)
        if path in PLUMBING or path == _THIS:
            pass
        elif path.startswith(_HUB_SOURCE + os.sep):
            hub = hub or _where(frame, path, os.path.dirname(_HUB_SOURCE))
        elif path.startswith(_TESTS + os.sep) and len(tests) < TEST_FRAMES:
            tests.append(_where(frame, path, _REPO))
        frame = frame.f_back
    return Origin(hub, tuple(tests))


def stamp(record: logging.LogRecord) -> None:
    """Give a record that `statement_done` wrote its `Origin`, read in the thread that writes it; once."""
    if hasattr(record, ORIGIN) or record.funcName != "statement_done" or _real(record.pathname) != _TIMING:
        return
    now = time.perf_counter()  # first: the clock runs on
    process = collected(record, now) + (" executemany" if batched(sys._getframe(1)) else "")
    waits = waited(record, sys._getframe(1), now)
    setattr(record, ORIGIN, replace(origin(sys._getframe(1)), machine=pressure(), process=process, waits=waits))


def describe(record: logging.LogRecord) -> str:
    """The message of a slow statement's record with its `Origin` where `stamp` gave it one."""
    found: Origin | None = getattr(record, ORIGIN, None)
    message = record.getMessage()
    return message if found is None else f"{message} {found.text()}"


class SlowFixtureStatement(UserWarning):
    """A slow statement of fixture setup (module docstring): reported with the test, not failed."""


class SlowStatement(UserWarning):
    """A slow statement outside a measuring run (module docstring, "Who judges"): reported with the test, not failed."""


def report_over(lines: Iterable[str]) -> list[str]:
    """Report the lines a measuring run would fail on as the warning `SlowStatement` (module docstring, "Who
    judges"), one per line; the lines."""
    found = list(lines)
    for line in found:
        warnings.warn(SlowStatement(f"hub statement over the budget, reported (not failed): {line}"), stacklevel=2)
    return found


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
    found: Origin | None = getattr(record, ORIGIN, None)
    if found is None or found.hub is not None:  # no stack read, or the hub's own code ran it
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
        self.outside: list[str] = []
        """The slow statements made outside any test's window before this test (`Router`): they fail it too."""
        self.taken: list[str] = []
        """The messages `take` removed: allowed only in `TAKERS` (`end`)."""
        self.seen = 0
        """How many slow-statement records this collector saw (`unseen`)."""
        self.started: tuple[timing.Timings, int] | None = None
        """The hub's count of statements over the budget when the window opened (`over_budget`, `begin`)."""
        self.ended: tuple[timing.Timings, int] | None = None
        """The same count read before the window closed (`end`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if slow(record):
            stamp(record)
            fixture = setup_of(record)
            with self._lock_records:
                self.seen += 1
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
        self.taken.extend(messages)
        assert len(messages) == count, f"expected {count} induced slow statement(s), found {messages}"
        return messages


class Router(logging.Filter):
    """The one filter of the timing logger for the whole hub run (`install`): it hands every slow statement to the
    collector of the test whose window is open (`begin` to `end`), and keeps every one made while no window is open -
    at collection, between two tests, in a thread of an earlier test or a process-wide executor, after the last test -
    in `outside`. The next test fails on them (`begin`); what is left at the end of the run fails the run (`finish`).
    It lets every record through."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self.current: SlowStatements | None = None
        self.outside: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        if slow(record):
            stamp(record)
            with self._lock:
                if self.current is not None:
                    self.current.filter(record)  # classified in the thread and context that wrote it
                else:
                    self.outside.append(record)
        return True

    def open(self, collector: SlowStatements) -> None:
        """Open the window of a test: the statements kept outside so far move to its collector."""
        with self._lock:
            collector.outside = [describe(record) for record in self.outside]
            self.outside.clear()
            self.current = collector

    def close(self, collector: SlowStatements) -> None:
        with self._lock:
            if self.current is collector:
                self.current = None

    def drain(self) -> list[str]:
        with self._lock:
            messages = [describe(record) for record in self.outside]
            self.outside.clear()
        return messages


ROUTER = Router()
TAKERS = frozenset({"core/test_timing.py", "test_statement_budget.py"})
"""The test files below `tests/platform/hub` that may `take` a record: the tests of the timing machinery and of this
module, which make a statement slow on purpose. A `take` in any other test fails it (`end`)."""
HUB_TESTS = Path(__file__).resolve().parent
OUTSIDE_TESTS = "slow_statements_outside_tests"
"""The key of the lines `finish` leaves: in `config.workeroutput` of an xdist worker, read by the controller
(`tests/platform/conftest.py`), and the attribute of the config that run's summary prints."""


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
    if _ATTACHED or ROUTER in timing.LOG.filters:
        timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    else:
        timing.LOG.__dict__.pop("isEnabledFor", None)
    return attached


SHOWN_CHARS = 1200
"""Characters of one line of a failure text (`report`): the owner, duration and statement stand first in a line, so a
cut keeps them; a longer line ends in `...`. Room for the longest statement shown, its origin and its waits."""
BRIEF_CHARS = 200
"""Characters of one line of the run's closing list (`brief`, `Plugin.pytest_terminal_summary`)."""
SLOW_PROPERTY = "slow_statement"
"""The user property of a test that failed on slow statements, one per statement (`note`): its teardown report carries
them to the run's closing list, also from an xdist worker (`Plugin.pytest_runtest_logreport`)."""
_STRING = r'"(?:[^"\\]|\\.)*"'
_WRITTEN = re.compile(
    rf"^{re.escape(MARK)}owner=(?P<owner>{_STRING}) ms=(?P<ms>\d+(?:\.\d+)?) statement=\S+ sql=(?P<sql>{_STRING})"
)
"""The start of a line `statement_done` wrote: its owner, milliseconds and statement."""
_COLLECTED = re.compile(r"; process (gc=\S+)")
_CAUSED = re.compile(r"; waits (cause=\S+)")
_LEADING_MS = re.compile(r"^(\d+(?:\.\d+)?) ms ")


def _shown(line: str, chars: int) -> str:
    return line if len(line) <= chars else line[: chars - 3] + "..."


def duration(line: str) -> float:
    """The milliseconds a `hub.statement` line names, or a line of `brief` starts with; -1 for any other line, which
    sorts last."""
    written = _WRITTEN.match(line)
    if written is not None:
        return float(written.group("ms"))
    leading = _LEADING_MS.match(line)
    return -1.0 if leading is None else float(leading.group(1))


def ranked(lines: Iterable[str], chars: int = SHOWN_CHARS) -> list[str]:
    """`lines`, the slowest first (`duration`; equal ones in their order), each cut to `chars`."""
    return [_shown(line, chars) for line in sorted(lines, key=duration, reverse=True)]


def brief(line: str) -> str:
    """One slow statement for the run's closing list: its milliseconds, owner, the collections that stopped its process
    (module docstring, "Process"), its cause (module docstring, "Waits") and its statement, cut to `BRIEF_CHARS`;
    another line only cut."""
    found = _WRITTEN.match(line)
    if found is None:
        return _shown(line, BRIEF_CHARS)
    named = "".join(f" {part.group(1)}" for part in (_COLLECTED.search(line), _CAUSED.search(line)) if part)
    owner, sql = json.loads(found.group("owner")), json.loads(found.group("sql"))
    return _shown(f"{float(found.group('ms')):.1f} ms {owner}{named}: {sql}", BRIEF_CHARS)


def report(messages: Iterable[str]) -> str:
    """The failure text: one line per slow statement, the slowest first, with its statement, owner and milliseconds as
    the hub wrote them, each cut to `SHOWN_CHARS`; every statement is listed."""
    lines = ranked(messages)
    return (
        f"{len(lines)} hub statement(s) over the budget (the default {maximum.DEFAULT_MS:.0f} ms, or the higher maximum"
        " of the request; priority 1, CONTRIBUTING.md"
        ' "Priority 1 owner rules"):\n' + "\n".join(f"  {line}" for line in lines)
    )


def over_budget() -> tuple[timing.Timings, int]:
    """The hub's figures of this process and its count of statements over the budget so far (module docstring, "A
    second channel"). Summed under the figures' own lock of the statements, without the sorted copy of
    `Timings.snapshot`, which costs tens of milliseconds per call once a worker kept thousands of statement shapes."""
    figures = timing.TIMINGS
    with figures._folding:
        figures._fold()  # also those no thread has added yet
        return figures, sum(found.over for found in figures._statements.values())


def unseen(collector: SlowStatements) -> int:
    """How many statements over the budget the hub counted while the collector's window was open beyond the records it
    saw: each made no record a filter could see. Zero for a window opened without a count, or while a test has put
    other figures in place of the hub's (the count of those figures is not the window's)."""
    if collector.started is None:
        return 0
    figures, before = collector.started
    now_figures, now = collector.ended or over_budget()
    if now_figures is not figures:
        return 0
    return max(0, now - before - collector.seen)


def failing(collector: SlowStatements) -> list[str]:
    """The lines the collector's test fails on: the slow statements made outside any window before it, its own that
    are no fixture setup, and a line for the statements the hub counted without a record (`unseen`)."""
    left = [describe(record) for record in collector.records]
    before = [f"{line} (made outside any test's window before this test)" for line in collector.outside]
    missing = unseen(collector)
    if missing:
        left.append(
            f"{missing} statement(s) the hub counted over the budget wrote no {timing.LOGGER} record a filter saw (the"
            " logger was disabled, its filter removed or its level check replaced during the test)"
        )
    return before + left


def note(item: pytest.Item, lines: Iterable[str]) -> None:
    """Give `item` one user property `SLOW_PROPERTY` per line it fails on, as `brief` shows it: its report carries them
    to the run's closing list."""
    item.user_properties.extend((SLOW_PROPERTY, brief(line)) for line in lines)


def fail_on(collector: SlowStatements, *, attached: bool = True) -> None:
    """Fail the running test when the collector holds a slow statement that is no fixture setup, when the hub counted
    a statement over the budget that made no record (`unseen`), when it was no longer attached at the test's end
    (`detach`), or when the timing logger is `disabled` (its records never reach a filter): each of the last two would
    hide every later overrun. A level or `logging.disable` cannot hide one (`_always_warns`)."""
    lines = failing(collector)
    if lines:
        pytest.fail(report(lines), pytrace=False)
    if not attached:
        pytest.fail(f"the collector of slow statements was removed from {timing.LOGGER}: an overrun would be hidden")
    if timing.LOG.disabled:
        pytest.fail(f"the logger {timing.LOGGER} is disabled: an overrun would be hidden")


def report_setup(collector: SlowStatements, item: pytest.Item | None = None) -> list[str]:
    """Make each slow statement of fixture setup visible with the test: the warning `SlowFixtureStatement` and, with
    `item`, its user property `slow_fixture_statement`; the lines, each with its fixture."""
    lines = [f"fixture {name}: {describe(record)}" for name, record in collector.setup_records]
    for line in lines:
        warnings.warn(
            SlowFixtureStatement(f"slow statement of fixture setup, reported (not failed): {line}"), stacklevel=2
        )
        if item is not None:
            item.user_properties.append(("slow_fixture_statement", line))
    return lines


GRACE_SECONDS = 5.0
"""How long `finish` waits in all for the threads started during the run that still run at its end."""
_BASELINE: set[threading.Thread] = set()
"""The threads alive when the router was installed (the runner's own)."""
_AT_EXIT: list[bool] = []


def install() -> None:
    """Make `ROUTER` a filter of the timing logger for the rest of the run, with `_always_warns` (`pytest_configure` of
    `tests/platform/conftest.py`, before any test file is collected), time the garbage collections (`collecting`), and
    register the last check at the
    process's exit (`at_exit`)."""
    if ROUTER not in timing.LOG.filters:
        timing.LOG.addFilter(ROUTER)
    timing.LOG.isEnabledFor = _always_warns  # type: ignore[method-assign]
    if collecting not in gc.callbacks:
        gc.callbacks.append(collecting)
    if not _AT_EXIT:
        _AT_EXIT.append(True)
        _BASELINE.update(threading.enumerate())
        atexit.register(at_exit)


def executor_of(thread: threading.Thread) -> ThreadPoolExecutor | None:
    """The `ThreadPoolExecutor` `thread` is a worker of (its target is the executor's `_worker`, its first argument a
    weak reference to the executor); None for any other thread or an executor no longer referenced."""
    target = getattr(thread, "_target", None)
    if getattr(target, "__module__", "") != "concurrent.futures.thread":
        return None
    args: tuple[object, ...] = tuple(getattr(thread, "_args", ()))
    reference = args[0] if args else None
    executor = reference() if callable(reference) else None
    return executor if isinstance(executor, ThreadPoolExecutor) else None


def drained(
    executors: dict[ThreadPoolExecutor, int],
    deadline: float,
    meanwhile: Callable[[set[ThreadPoolExecutor]], None] = lambda shut: None,
    quiet: Callable[[], list[str]] = list,
) -> tuple[set[ThreadPoolExecutor], set[ThreadPoolExecutor], list[str] | None]:
    """The late executors of those given (each with the number of no-ops it gets), of which not every job submitted
    before now has finished by `deadline`; the shut ones, which were shut down and take no job any more; and what
    `quiet` found at the one moment every worker of every executor held its no-op (None when that moment never came).
    One no-op per possible worker of every executor joins one barrier of all of them and of the caller, so each worker
    must take one, and a queue hands them out after every earlier job; reads no counter of an executor. While the
    barrier holds, no worker of any executor runs a job, so `quiet` (the barrier's action) sees a state no executor can
    change. A shut executor (also one shut down with `wait=False` while a job of it still runs) takes no no-op: its
    workers end after its queued jobs, and `meanwhile` (run after the no-ops are submitted, before the caller waits at
    the barrier, with the shut executors) joins them like the plain threads."""
    shut = {executor for executor in executors if getattr(executor, "_shutdown", False)}
    live = {executor: workers for executor, workers in executors.items() if executor not in shut}
    found: list[list[str]] = []
    barrier = threading.Barrier(sum(live.values()) + 1, action=lambda: found.append(quiet()))
    arrived = dict.fromkeys(live, 0)
    counting = threading.Lock()

    def meet(executor: ThreadPoolExecutor) -> None:
        with counting:
            arrived[executor] += 1
        barrier.wait(max(0.0, deadline - time.monotonic()))

    for executor, workers in live.items():
        try:
            for _ in range(workers):
                executor.submit(meet, executor)
        except RuntimeError:  # shut down between the check and a submit: its no-ops never all arrive
            shut.add(executor)
            barrier.abort()
    meanwhile(shut)
    with contextlib.suppress(threading.BrokenBarrierError):
        barrier.wait(max(0.0, deadline - time.monotonic()))
    barrier.abort()  # a broken or passed barrier: no later no-op waits for it
    with counting:
        late = {executor for executor, workers in live.items() if executor not in shut and arrived[executor] < workers}
    return late, shut, found[0] if found else None


def settle() -> tuple[list[str], bool]:
    """Wait up to `GRACE_SECONDS` in all for the threads started during the run, daemon threads included, until the
    run is quiet: the names of those still running after it, and whether a pass found the run quiet. `finish` fails
    the run on a name and on a run never found quiet, also when its last pass named nothing: a slow statement made
    later would be seen only at the process's exit, which an xdist controller does not read, and a daemon thread may
    not even reach that exit. One
    pass (`settle_pass`) joins the plain and daemon threads, drains the executors (`drained`) and waits for the
    process-wide `GrowingPool`s until each is idle (the runner's pool for file work keeps an idle thread for
    `bulkio.IDLE_S`, longer than the grace time; an idle one runs nothing). A job, step or thread that handed work on
    during a pass - to an executor already drained, to a pool, to a new thread - leaves the run not quiet, so passes
    repeat until one finds it quiet or the deadline names what still runs."""
    deadline = time.monotonic() + GRACE_SECONDS
    while True:
        alive, quiet = settle_pass(deadline)
        if quiet or time.monotonic() >= deadline:
            return alive, quiet


def settle_pass(deadline: float) -> tuple[list[str], bool]:
    """One pass of `settle`: the names of the threads still running at its end, and whether the run was quiet at the
    moment every executor held its no-ops: every plain thread and every worker of a shut executor ended, every queue
    of an executor empty, every pool idle and no thread started that the pass did not know."""
    alive: list[str] = []
    executors: dict[ThreadPoolExecutor, list[threading.Thread]] = {}
    plain: list[threading.Thread] = []
    pools = growing_pools()
    pooled = {thread for found in pools for thread in list(found.threads)}
    for thread in threading.enumerate():
        if thread is threading.current_thread() or thread in _BASELINE or thread in pooled:
            continue
        executor = executor_of(thread)
        if executor is not None:
            executors.setdefault(executor, []).append(thread)
        else:
            plain.append(thread)
    for thread in threading.enumerate():  # every worker of those executors, also one alive before the run
        executor = executor_of(thread)
        if executor in executors and thread not in executors[executor]:
            executors[executor].append(thread)
    known = {threading.current_thread(), *_BASELINE, *pooled, *plain, *(t for ws in executors.values() for t in ws)}
    shut_threads: list[threading.Thread] = []
    shut_executors: set[ThreadPoolExecutor] = set()

    def meanwhile(shut: set[ThreadPoolExecutor]) -> None:
        shut_executors.update(shut)
        shut_threads.extend(thread for executor in shut for thread in executors[executor])
        for thread in [*plain, *shut_threads]:  # a shut executor's workers end after its queued jobs
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                alive.append(thread.name)
        for found in busy_pools(pools, deadline):
            alive.extend(sorted(thread.name for thread in list(found.threads) if thread not in _BASELINE))

    def quiet() -> list[str]:
        """What still runs or was handed on, read while every executor's workers hold their no-ops."""
        names = [thread.name for thread in [*plain, *shut_threads] if thread.is_alive()]
        for executor, workers in executors.items():
            if executor not in shut_executors and not executor._work_queue.empty():
                names.extend(thread.name for thread in workers if thread.is_alive())
        for found in pools:
            if not idle(found):
                names.extend(thread.name for thread in list(found.threads))
        names.extend(  # a thread started during the pass; a new worker of a drained executor holds a no-op
            thread.name
            for thread in threading.enumerate()
            if thread not in known and executor_of(thread) not in executors
        )
        return names

    # as many no-ops as an executor may have workers: a submit that finds no idle worker starts a new one, so fewer
    # could meet on new workers while an old one is still busy
    sizes = {
        executor: max(len(workers), int(getattr(executor, "_max_workers", len(workers))))
        for executor, workers in executors.items()
    }
    late, _shut, found = drained(sizes, deadline, meanwhile, quiet)
    for executor in late:
        alive.extend(thread.name for thread in executors[executor] if thread.is_alive())
    alive.extend(found or [])
    unique = list(dict.fromkeys(alive))
    return unique, found == [] and not late


def growing_pools() -> list[GrowingPool]:
    """The `GrowingPool`s that module attributes hold (`bulkio._pool`), found as `tests/platform/threadcheck.py`
    finds them."""
    found: list[GrowingPool] = []
    for module in list(sys.modules.values()):
        for value in list(getattr(module, "__dict__", {}).values()):
            if isinstance(value, GrowingPool) and value not in found:
                found.append(value)
    return found


def idle(found: GrowingPool) -> bool:
    """Every live thread of the pool waits for a step: none runs one."""
    with found.lock:
        return len(found.waiting) >= len(found.threads)


def busy_pools(pools: list[GrowingPool], deadline: float) -> list[GrowingPool]:
    """The pools of which a thread still runs a step at `deadline`."""
    busy = list(pools)
    while busy:
        busy = [found for found in busy if not idle(found)]
        if not busy or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    return busy


def at_exit() -> None:
    """The last check, when the interpreter exits (after its non-daemon threads and executor workers have ended): a
    slow statement made after `finish` is written to stderr and the process exits with status 1. An xdist controller
    has the worker's result before this runs, so the run's own check is `finish`: `settle` leaves no thread of the run,
    daemon or not, running unnamed, and this only catches work started after it."""
    lines = ROUTER.drain()
    if lines:
        sys.stderr.write(report(lines) + "\n  (made after the end of the run)\n")
        sys.stderr.flush()
        if JUDGES:
            os._exit(1)


def router_in_place() -> bool:
    return ROUTER in timing.LOG.filters and timing.LOG.__dict__.get("isEnabledFor") is _always_warns


def begin(item: pytest.Item) -> None:
    """Open the window of `item` before the first of its fixtures is set up (`pytest_runtest_setup`); it fails on
    every slow statement made outside any window before it."""
    install()
    server_waits.start()
    collector = SlowStatements()
    ROUTER.open(collector)
    collector.started = over_budget()  # after the window opened: a statement counted is also one it sees
    item.stash[COLLECTOR] = collector


def taker(item: pytest.Item) -> bool:
    """`item` lies in a file of `TAKERS`."""
    try:
        return item.path.resolve().relative_to(HUB_TESTS).as_posix() in TAKERS
    except ValueError:
        return False


def end(item: pytest.Item) -> None:
    """After the last fixture of `item` is torn down (`pytest_runtest_teardown`, also those of a wider scope that end
    with it): close its window, report its fixture setup and fail it on every other slow statement (`fail_on`), on a
    `take` outside `TAKERS`, and when the router was removed from the timing logger."""
    collector = item.stash.get(COLLECTOR, None)
    if collector is None:
        return
    del item.stash[COLLECTOR]
    collector.ended = over_budget()  # before the window closes: a statement it counts has its record in the window
    ROUTER.close(collector)
    attached = router_in_place()
    install()
    report_setup(collector, item)
    if collector.taken and not taker(item):
        pytest.fail(
            "only the tests of the timing machinery may take a slow statement (statement_budget.TAKERS); this test "
            "took:\n" + "\n".join(f"  {line}" for line in collector.taken),
            pytrace=False,
        )
    lines = failing(collector)
    note(item, lines)
    if JUDGES:
        fail_on(collector, attached=attached)
    else:
        report_over(lines)


STILL_RUNS = "thread "
UNSEEN = "a slow statement it makes would go unseen by the run"
NOT_QUIET = "the run was not quiet at the end of the grace time (work of it may still run or have been handed on)"


def report_outside(lines: Iterable[str]) -> str:
    """The text of the run's end (`finish`): the slow statements under `report`'s header, the threads still running
    under their own."""
    found = list(lines)
    threads = [line for line in found if line.endswith(UNSEEN)]
    statements = [line for line in found if line not in threads]
    parts = [report(statements)] if statements else []
    if threads:
        parts.append(
            f"{len(threads)} thread(s) of the run still running after the last test (priority 1, CONTRIBUTING.md"
            ' "Priority 1 owner rules"):\n' + "\n".join(f"  {line}" for line in threads)
        )
    return "\n".join(parts)


def finish(config: pytest.Config) -> list[str]:
    """At the end of the run (`pytest_sessionfinish`): the slow statements made outside any window after the last
    test, as failure lines. An xdist worker hands them to the controller in `config.workeroutput`; a run without
    workers keeps them on the config. The caller fails the run on any. First it waits for the threads started during
    the run (`settle`); one still alive after that fails the run too, named."""
    alive, quiet = settle()
    lines = ROUTER.drain() + [f"{STILL_RUNS}{name!r} still runs after the last test: {UNSEEN}" for name in alive]
    if not quiet:
        lines.append(f"{NOT_QUIET}: {UNSEEN}")
    if lines:
        found = [*getattr(config, OUTSIDE_TESTS, []), *lines]
        setattr(config, OUTSIDE_TESTS, found)
        workeroutput = getattr(config, "workeroutput", None)
        if isinstance(workeroutput, dict):
            workeroutput[OUTSIDE_TESTS] = found
    return lines


def slow_lines(stderr: str | bytes) -> list[str]:
    """The `hub.statement` lines in the stderr of a hub process, from `hub.statement` to the end of each line."""
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
    return [found.group(0) for line in text.splitlines() if (found := LINE.search(line)) is not None]


def fail_on_slow_statements(stderr: str | bytes) -> None:
    """Fail the running test on every `hub.statement` line of a hub process's stderr: a hub process carries no marker
    of fixture setup, so every such line counts. Outside a measuring run each line is reported instead (`JUDGES`)."""
    found = slow_lines(stderr)
    if found and JUDGES:
        pytest.fail(report(found), pytrace=False)
    report_over(found)


def still_open(name: str, where: str) -> None:
    """Fail the running test: the `fixture_setup` block `name` is still open `where` (module docstring, "Fixture
    setup")."""
    pytest.fail(
        f"fixture_setup({name!r}) is still open {where}: the marker would cover statements its fixture's code does not"
        " run (close the block before the fixture returns or yields)",
        pytrace=False,
    )


def closed(where: str) -> None:
    """Fail the running test when a `fixture_setup` block is still open `where`; the marker is cleared first, so it
    covers nothing after this point."""
    name = SETUP.get()
    if name is not None:
        SETUP.set(None)
        still_open(name, where)


PLUGIN = "statement_budget"
"""The name `tests/platform/conftest.py` registers `Plugin` under."""


class Plugin:
    """The hooks of the statement budget for every test of the platform run (module docstring), registered by
    `tests/platform/conftest.py` as `PLUGIN`."""

    def __init__(self) -> None:
        self.listed: list[str] = []
        """Every slow statement a test of the run failed on (`brief`, with the test's ID), for the closing list."""

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Take the slow statements a test failed on from its teardown report (`note`), in this process or from an
        xdist worker."""
        if report.when == "teardown":
            self.listed.extend(
                f"{value} [{report.nodeid}]" for name, value in report.user_properties if name == SLOW_PROPERTY
            )

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None, None, None]:
        """Priority 1 (CONTRIBUTING.md, ADR-1191): the window opens before the first fixture of the test is set up."""
        begin(item)
        return (yield)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, None, None]:
        """The call of a test: no statement in it counts as fixture setup (`IN_CALL`), and no marker is open."""
        closed("at the start of the test's call")
        IN_CALL.set()
        try:
            return (yield)
        finally:
            IN_CALL.clear()

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None, None, None]:
        """After the last fixture of the test is torn down (those of a wider scope that end with it included): report
        its slow fixture setup and fail it on every other slow statement (`end`)."""
        try:
            return (yield)
        finally:
            end(item)

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(self, fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest) -> Any:
        """The setup of every fixture starts without the marker, whatever the code that set it up had set, and a block
        of its own still open when it returns or yields fails the test."""
        token = SETUP.set(None)
        try:
            result = yield
        finally:
            left = SETUP.get()
            SETUP.reset(token)
        if left is not None:  # the marker is the one from before this setup again
            still_open(left, f"after the setup of the fixture {fixturedef.argname!r}")
        return result

    def pytest_fixture_post_finalizer(self, fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest) -> None:
        closed(f"after the teardown of the fixture {fixturedef.argname!r}")

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: object, error: object) -> None:
        """The controller of xdist workers takes the slow statements a worker saw outside any test's window after its
        last test (`finish`)."""
        found = getattr(node, "workeroutput", {}).get(OUTSIDE_TESTS, [])
        if found:
            config: pytest.Config = node.config  # type: ignore[attr-defined]
            setattr(config, OUTSIDE_TESTS, [*getattr(config, OUTSIDE_TESTS, []), *found])

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        """A slow statement outside any test's window after the last test fails the run (a run without workers, a
        worker and the controller of xdist workers alike); outside a measuring run it is only listed (`JUDGES`)."""
        finish(session.config)
        server_waits.stop()
        if JUDGES and getattr(session.config, OUTSIDE_TESTS, []) and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        """Last before the short summary, so the end of a long output names them: every slow statement a test failed
        on, the slowest first, one short line each (`brief`), then those made outside any test."""
        if self.listed:
            terminalreporter.section("hub statements over the budget in tests (priority 1), slowest first", red=True)
            for line in sorted(self.listed, key=duration, reverse=True):
                terminalreporter.write_line(line)
        found = getattr(terminalreporter.config, OUTSIDE_TESTS, [])
        if found:
            terminalreporter.section("hub statements over the budget outside any test (priority 1)", red=True)
            terminalreporter.write_line(report_outside(found))
