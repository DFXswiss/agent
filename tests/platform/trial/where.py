"""Where the time of a slow statement, call or pass of a trial went.

The hub times a statement in its own process (`agent_hub.http.timing`), so its figure includes the wait of a thread for
the interpreter. In a trial the passes, the devices and the stand-in of GitHub share one process and nothing waits for a
network, so that wait can be longer than the work of the server. `Statements` therefore puts the server's own time
beside each statement the hub's timer saw over `maximum.DEFAULT_SECONDS`: the server of the trial logs the duration
of each step of a statement from `FLOOR_MS` on (`SETTINGS`), and the steps of one statement are those of its connection
between its begin and its end.

The server's time is an upper bound: each step that was not logged counts as `FLOOR_MS`, and the whole never as more
than the hub's figure, which includes it. It is unknown, and the hub's figure stays the one that is judged
(`invariants.slow`), for a statement of a pipeline or of `executemany`, for one whose commit the server does not log
(`_logged`), for one that failed, whether the server logged a failure or only the hub's side of it ended in one, and for
every one when the log does not show a statement the trial sends to prove that it can be read.

`Calls` keeps the database time and the number of statements of the slowest call of each route, `Builds` the builds of
each pass of the reader.
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Generator, Iterable, Iterator
from dataclasses import dataclass, replace
from threading import local as thread_state
from typing import Any

import psycopg
from psycopg import pq, sql

from agent_hub.db.whole import WholeCursor
from agent_hub.http import maximum, timing

SERVER_LOG = "/srv/trial/log"
"""The log of the throwaway server, whose lines begin with the time and the connection
(`scripts/coordinator_trial_setup.sh`)."""
FLOOR_MS = 2
"""The shortest step the server logs: the log of a trial stays small, and the writing of it short."""
STEPS = 5
"""The most steps of one statement: the `BEGIN` psycopg sends before it, parse, bind, execute, and the `DEALLOCATE` of
an older prepared statement."""
SETTINGS = {"log_min_duration_statement": f"{FLOOR_MS}ms", "log_parameter_max_length": "0"}
"""What the database of a trial logs: no value of a parameter."""
SLACK = 0.002
"""The seconds the two clocks may differ: the log cuts its times to a millisecond."""
CUT = 0.001
"""The seconds by which a time of the log may lie before the real one: both are read from the clock of one machine, and
the log cuts its own to a millisecond."""
PROBE_MS = 50
"""The length of the statement that proves that the log can be read."""
CHUNK = 8 * 1024 * 1024
LINE = re.compile(rb"(\d+\.\d+) (\d+) (?:LOG:  duration: (\d+\.\d+) ms|(?:ERROR|FATAL|PANIC):  )")
"""The begin of a line of a duration or of a failure. The server begins the further lines of a text with a tab."""
READER = "pulls.read"


@dataclass(frozen=True)
class Slow:
    """One statement the hub's timer saw over its budget, by the clock of the machine; `pid` the server's process of its
    connection, None when its steps cannot be told apart."""

    name: str
    text: str
    seconds: float
    began: float
    ended: float
    pid: int | None


@dataclass(frozen=True)
class Step:
    """A line of the server's log: when the step ended and how long it took, None for a failure."""

    ended: float
    ms: float | None


@dataclass(frozen=True)
class Judged:
    """A slow statement with the most milliseconds the server needed for it; None when that is unknown."""

    name: str
    text: str
    ms: float
    server: float | None

    def __str__(self) -> str:
        server = "unknown" if self.server is None else f"at most {self.server:.1f}"
        return f"{self.ms:.1f} by the hub's timer, {server} at the server: {self.name}: {self.text}"


def steps(chunks: Iterable[bytes], pids: Collection[int]) -> dict[int, list[Step]]:
    """The steps and failures of the connections `pids` in a log."""
    found: dict[int, list[Step]] = {pid: [] for pid in pids}
    rest = b""
    for chunk in chunks:
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            match = LINE.match(line)
            if match is not None and (own := found.get(int(match[2]))) is not None:
                own.append(Step(float(match[1]), None if match[3] is None else float(match[3])))
    return found


def at_most(slow: Slow, found: Iterable[Step]) -> float | None:
    """The most milliseconds the server needed for `slow` by the steps `found` of its connection; None when one of them
    failed or belongs to no single statement. A failure is that of another statement only where the log proves it: it
    came before the begin of `slow` even with what the log cut off (`CUT`), or after its end."""
    if slow.pid is None:
        return None
    total, count = 0.0, 0
    for step in found:
        if step.ms is None:
            if step.ended + CUT <= slow.began or step.ended > slow.ended:
                continue
            return None
        if not slow.began - SLACK <= step.ended <= slow.ended + SLACK:
            continue
        if step.ended - step.ms / 1000 < slow.began - SLACK:
            if step.ended <= slow.began + SLACK:
                continue  # the end of the statement before
            return None
        total, count = total + step.ms, count + 1
    return min(total + max(0, STEPS - count) * FLOOR_MS, slow.seconds * 1000)


def _pid(connection: Any) -> int | None:
    """The server's process of a connection; None in a pipeline, which waits for several statements at once."""
    try:
        return None if connection.pgconn.pipeline_status else int(connection.pgconn.backend_pid)
    except psycopg.Error:  # it is closed: the statement itself says so
        return None


def _logged(cursor: Any, params: Any = None, *, prepare: bool | None = None, binary: bool | None = None) -> bool:
    """Whether the server logs the whole time of a statement `cursor` is about to execute.

    In autocommit, outside a transaction block, the statement is its own transaction. Sent in the steps parse, bind and
    execute, it commits only at the `Sync` after them, and PostgreSQL logs no time of that: the steps in the log would
    be too low a bound. Only one simple query has its commit in its logged time. psycopg sends one for a statement
    without parameters, with an answer in text and not prepared; a statement it may prepare after some executions counts
    as not logged whole, since nothing public says whether it did. `WholeCursor` never sends a simple query."""
    connection = cursor.connection
    if not connection.autocommit or connection.pgconn.transaction_status != pq.TransactionStatus.IDLE:
        return True
    if params is not None or binary or cursor.format != pq.Format.TEXT or isinstance(cursor, WholeCursor):
        return False
    return prepare is False or connection.prepare_threshold is None


class Statements:
    """The slow statements of the hub and the server's own time of each (module docstring)."""

    def __init__(self, log: str = SERVER_LOG) -> None:
        self._log = log
        self._from = 0
        self._here = thread_state()
        self._lock = threading.Lock()
        self.slow: list[Slow] = []

    def begin(self, admin: psycopg.Connection[Any], database: str) -> None:
        """Have the server log the steps of every later connection to `database`; what is in the log now is not read."""
        for name, value in SETTINGS.items():
            command = sql.SQL("ALTER DATABASE {} SET {} = {}")
            admin.execute(command.format(sql.Identifier(database), sql.Identifier(name), sql.Literal(value)))
        self._from = self._size(admin)

    # --- in the hub's threads ---

    @contextlib.contextmanager
    def _on(self, connection: Any, *, logged: bool = True) -> Iterator[None]:
        """A statement runs on `connection`. The hub's timer tells of its end (`done`) before its failure is seen here,
        and a failure on the hub's side alone leaves no line in the log: the time of a failed one is unknown."""
        self._here.pid, self._here.began = _pid(connection) if logged else None, time.time()
        self._here.kept = None
        try:
            yield
        except BaseException:
            self._unknown(self._here.kept)
            raise
        finally:
            self._here.pid = self._here.kept = None

    def _unknown(self, failed: Slow | None) -> None:
        """The steps of the kept statement `failed` are no longer told apart."""
        with self._lock:
            self.slow = [replace(one, pid=None) if one is failed else one for one in self.slow]

    def executing(self, execute: Callable[..., Any]) -> Callable[..., Any]:
        """`execute` of the hub's cursors, which also says on which connection it runs."""

        def run(cursor: Any, query: Any, params: Any = None, **options: Any) -> Any:
            with self._on(cursor.connection, logged=_logged(cursor, params, **options)):
                return execute(cursor, query, params, **options)

        return run

    def commanding(self, command: Callable[..., Generator[Any, Any, Any]]) -> Callable[..., Generator[Any, Any, Any]]:
        """The same for the commands a connection sends itself, such as its `COMMIT`, each one simple query."""

        def run(connection: Any, *args: Any, **options: Any) -> Generator[Any, Any, Any]:
            with self._on(connection):
                return (yield from command(connection, *args, **options))

        return run

    def done(self, query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
        """A statement was answered (`agent_hub.http.timing.statement_done`); a slow one is kept."""
        if seconds <= maximum.DEFAULT_SECONDS:
            return
        owner = timing.CURRENT.get()
        shape = fixed or (timing.command_shape(query) if command else timing.shape_of(query))
        name = f"{timing.UNATTRIBUTED if owner is None else owner.name} {shape.digest}"
        pid = None if fixed is not None else getattr(self._here, "pid", None)
        began = getattr(self._here, "began", 0.0)
        found = self._here.kept = Slow(name, shape.text, seconds, began, time.time(), pid)
        with self._lock:
            self.slow.append(found)

    # --- at the end ---

    def _size(self, admin: psycopg.Connection[Any]) -> int:
        row = admin.execute("SELECT size FROM pg_stat_file(%s, true)", (self._log,)).fetchone()
        return 0 if row is None or row[0] is None else int(row[0])

    def _chunks(self, admin: psycopg.Connection[Any], until: int) -> Iterator[bytes]:
        for start in range(self._from, until, CHUNK):
            size = min(CHUNK, until - start)
            query = "SELECT pg_read_binary_file(%s, %s, %s)"
            row = admin.execute(query, (self._log, start, size), binary=True).fetchone()
            yield b"" if row is None else bytes(row[0])

    def _read(self, admin: psycopg.Connection[Any], slow: Iterable[Slow]) -> dict[int, list[Step]] | None:
        """The steps of the connections of the statements `slow`; None when the log does not show what was just sent."""
        own = admin.info.backend_pid
        try:
            admin.execute("SELECT pg_sleep(%s)", (PROBE_MS / 1000,))
            found = steps(self._chunks(admin, self._size(admin)), {own, *(one.pid for one in slow if one.pid)})
        except psycopg.Error:
            return None
        return found if any(step.ms is not None and step.ms >= PROBE_MS for step in found[own]) else None

    def judged(self, admin: psycopg.Connection[Any]) -> list[Judged]:
        """Every slow statement with the server's own time, the longest by the hub's timer first. `admin` is a new
        connection of a superuser to the database of `begin`. One that a thread of the hub ends meanwhile is left out:
        the log is read for the connections of those known at the start."""
        with self._lock:
            slow = sorted(self.slow, key=lambda one: -one.seconds)
        found = self._read(admin, slow)
        return [
            Judged(
                one.name,
                one.text,
                one.seconds * 1000,
                None if found is None or one.pid is None else at_most(one, found[one.pid]),
            )
            for one in slow
        ]


@dataclass(frozen=True)
class Call:
    """A call of the hub with the time of its statements by the hub's timer, and their number."""

    seconds: float
    database: float
    statements: int


class Calls:
    """The slowest call of each route."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.slowest: dict[str, Call] = {}

    def recording(self, record: Callable[[Any, float], None]) -> Callable[[Any, float], None]:
        """`record` of the hub's clock of a request, which writes the figures of each request once."""

        def run(clock: Any, now: float) -> None:
            first, owner = not clock.recorded, clock.owner
            call = Call(max(0.0, now - clock.begun), owner.statement_seconds, owner.statements)
            record(clock, now)
            if first:
                self._kept(f"{owner.method} {owner.route}", call)

        return run

    def _kept(self, name: str, call: Call) -> None:
        with self._lock:
            known = self.slowest.get(name)
            if known is None or call.seconds > known.seconds:
                self.slowest[name] = call


class Builds:
    """The builds of facts in the passes of the reader (`READER`). Up to `hubfacts.CONCURRENT` of them run at once on
    one thread, so the time of one includes its waits for the others."""

    def __init__(self) -> None:
        self.seconds: list[float] = []
        self.passes: list[tuple[float, int]] = []
        """The seconds and the number of builds of each pass; the seconds are the driver's own, by which the pass is
        judged (`driver.Passes`), so that the longest one here is the longest one there."""
        self._counted = 0

    def building(self, build: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
        """`build` of one pull request, timed when a pass of the reader runs it."""

        async def run(*args: Any, **options: Any) -> None:
            owner = timing.CURRENT.get()
            begun = time.perf_counter()
            try:
                await build(*args, **options)
            finally:
                if owner is not None and owner.name == f"job {READER}":
                    self.seconds.append(time.perf_counter() - begun)

        return run

    @contextlib.contextmanager
    def of_pass(self, job: str) -> Iterator[None]:
        """The work of a pass of `job`; only the builds of the reader's are counted, until `passed` says how long it
        was."""
        before = len(self.seconds)
        try:
            yield
        finally:
            if job == READER:
                self._counted = len(self.seconds) - before

    def passed(self, job: str, seconds: float) -> None:
        """A pass of `job` ended after `seconds` (`driver.Driver.on_pass`). Two passes of one job never overlap, so the
        builds counted last are its own."""
        if job == READER:
            self.passes.append((seconds, self._counted))
            self._counted = 0
