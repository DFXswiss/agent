"""The duration of every hub request and of every database statement (owner rule of 2026-12-30: every request
answers within the maximum of its endpoint; ADR-1191, 08-monitoring.md section 3.1).
`tests/platform/hub/core/test_timing.py` pins what follows.

**Requests.** The outermost hub middleware (`agent_hub.http.headers.SecurityHeaders`) opens the clock of a request
(`begin`). A `plain` request and a `long_poll` are timed to the last body message of their response, a `stream` to
the response start, a `websocket` to its accept or close; a request that sends none of these is timed to its end
(`KINDS`). The route is the template the router matched (`route_found`); a request no route serves is `UNMATCHED`,
and a method outside `METHODS` is `OTHER`. Every request writes one line `hub.request` on the logger `LOGGER` (INFO)
and adds to the figures of its route. Its status is that of its response start; a WebSocket has 101 when it is
accepted, 403 when it is closed before, and 500 when its app failed before either; a request or WebSocket that ends,
also by a cancellation, without any of these has `CLIENT_GONE` (499). It is over the budget when it took longer than the
maximum of its route (`agent_hub.http.maximum.route_seconds`, the default for a route without one of its own), which its
line names (`max_ms`).

**Statements.** Timed on the connections of a pool of `agent_hub.db.pool.open_pool`, and only there: `execute` and
`executemany` of a client-side cursor (`TimedCursor`) and every command psycopg sends on the connection itself
(`TimedConnection`), named by `COMMANDS`. A command sent while a statement of a `TimedCursor` runs - the `BEGIN`
before a statement outside a transaction - is part of that statement; the `DECLARE` of a server-side cursor is not
timed. In pipeline mode psycopg only queues a statement or command, and the server's time is spent later, in a wait
of the connection (`TimedConnection.wait`: the pipeline's sync, the fetch of its results, its exit); psycopg gives no
duration per statement there. So a statement queued in a pipeline counts its send under its own shape, a command
psycopg queues there counts as part of the wait that sends it, and every wait of the connection while a pipeline is
on, outside a statement of a `TimedCursor`, counts under the fixed shape `PIPELINE_WAIT` - over the budget and with
its line like any statement. `executemany` is one statement also where psycopg runs it in a pipeline of its own.
The statements of a pipeline go out one after the other without asking the system in between, so a pipeline gives up
the interpreter for its results only (`TimedConnection._sending`).

Each statement adds to the figures of its shape and its owner (`CURRENT`): the request whose clock runs in the
context, named `(open)` or `(late)` once its line is written, or the work named where it leaves the context
(`attributed`, `owned`, `owned_context`) - `job <name>`, `signal <area>`, `thread live_bus.listen`, `thread
live_bus.send`, `thread pool`, `thread orgs.later_logs`, `task lifespan`, `task read_log`, `task live.leases`. A
statement of no owner counts under `UNATTRIBUTED`; the running hub has none. A statement is over the budget when it took
longer than the default maximum, or than the maximum of its request where that is higher
(`agent_hub.http.maximum.statement_seconds`); it writes one line `hub.statement` (WARNING). Its shape (`shape_of`) is
the text of the query without its parameters, its quoted and numeric constants replaced by `?`.

**Figures.** `Timings` keeps per route (method, template, kind) the count, the count over the budget, the sum, the
largest of the interval and a histogram with the bounds `BUCKETS`, and per statement shape and owner the same without
the histogram. The interval of a written maximum begins at the copy behind the file written before (`Timings.snapshot`
with `interval`, then `Timings.written`); a failed write keeps the maximum for the next file. The job
`storage.textfile` writes the figures into `agent_hub.prom` (`prom_lines`), each longest duration beside the maximum it
is judged by (`..._limit_seconds`), so the alarms and the operator's view compare the two and hold no number of their
own (08-monitoring.md section 3.1).

**Slow requests.** A request over `SLOW_SECONDS` (`AGENT_HUB_SLOW_REQUEST_MS`, `configure`) writes one more line
`hub.slow` (WARNING) that says where its time went: its statements (`db_ms`), the wait for a connection of the pool
(`pool_wait_ms`, `HubPool.getconn` of `agent_hub.db.pool`, the pool's check of the lent connection included), the wait
of its work for a worker thread (`thread_wait_ms`, `TimedExecutor`, the default executor of the served hub's loop), the
wait for its turn among the device calls that take the audit lock (`turn_wait_ms`, `agent_hub.audit.turns`; of a
request cancelled while its work still waits, the wait so far: `turn_waiting`) and its outbound calls (`outbound_ms`,
`outbound`, `outbound_call`), and how many requests were in flight. A `long_poll` holds on purpose and writes no such
line. The requests still in flight are kept (`in_flight`) for the watch of the served hub (`agent_hub.http.loadwatch`),
which names a request that has not answered yet.

**Rules.** No parameter value, path ID, query string, token or client address reaches a line or a figure. An
exception inside the measurement never reaches the request or the statement: it is counted (`Timings.failures`) and
logged once per process.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Self, cast

import psycopg
from psycopg import Transaction, pq, sql
from psycopg.abc import Params, PQGen
from psycopg.waiting import Ready, Wait
from starlette.types import Scope

from agent_hub.audit.chain import detached
from agent_hub.http import maximum

LOGGER = "agent_hub.timing"
LOG = logging.getLogger(LOGGER)
DEFAULT_SLOW_SECONDS = 1.0
SLOW_SECONDS = DEFAULT_SLOW_SECONDS
"""A request that took longer writes its line `hub.slow` (`configure`, `AGENT_HUB_SLOW_REQUEST_MS`)."""
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
"""The upper bounds (seconds) of the request histogram; a duration above the last one counts only in `+Inf`."""
UNMATCHED = "(unmatched)"
UNATTRIBUTED = "(unattributed)"
OTHER = "OTHER"
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "DELETE"})
"""The methods a route of the hub can have (`agent_hub.http.routing.HubRouter`); every other is `OTHER`."""
KINDS = ("plain", "stream", "long_poll", "websocket")
"""`plain` and `long_poll`: timed to the last body message of the response; `stream`: to the response start;
`websocket`: to its accept or close; each to the end of the request when that never comes."""
AT_START = frozenset({"stream", "websocket"})
"""The kinds recorded at the response start, accept or close (`RequestClock.started`): such a call stays open
after it."""
CLIENT_GONE = 499
"""The status of a request or WebSocket that ended without a response start, accept, close or failure being recorded:
it ended without an answer or was cancelled before one. A client that leaves after its request body was read is
recorded with the answer the hub still produced, so 499 does not count every client that left."""
MAX_STATEMENT_KEYS = 20_000
"""Statement figures kept at most (shape and owner); beyond, a new pair counts under the shape `OVERFLOW`."""
MAX_SHAPES = 4096
"""Statement texts whose shape is remembered; beyond, a new text is shaped again at each call."""
SQL_SHOWN = 80
"""Characters of a statement's shape shown in a log line and in `agent_hub_statement_info`."""
_LITERALS = re.compile(
    r"(?=[$'.\d]|[BbEeNnXx]'|[Uu]&')(?:"  # where a constant can start at all: every other character is passed at once
    r"\$((?:[A-Za-z_][A-Za-z0-9_]*)?)\$.*?\$\1\$"  # a dollar-quoted string: $$...$$, $tag$...$tag$
    r"|(?<![A-Za-z0-9_])[Ee]'(?:[^'\\]|\\.|'')*'"  # an escape string: E'...\'...'
    r"|(?<![A-Za-z0-9_])(?:[BbXxNn]|[Uu]&)?'(?:[^']|'')*'"  # a string, also B'', X'', N'', U&''
    r"|(?<![A-Za-z0-9_.$])0[xXoObB][0-9A-Fa-f_]+\b"  # 0x1F, 0o17, 0b101
    r"|(?<![A-Za-z0-9_.$])(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\b)",  # 12, 1_000, 1.5, .5, 1e5, 2.5E-3
    re.DOTALL,
)
"""The quoted and numeric constants of a statement's text."""
_LEFTOVER = re.compile(r"'|\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
"""A quote or dollar quote left after `_LITERALS` (an unterminated or unusual constant): the shape shows no text."""
_SPACE = re.compile(r"\s+")
EMPTY_STATEMENT = "(empty statement)"
"""The shape of an empty statement."""


@dataclass(frozen=True)
class Shape:
    """The shape of a statement: a stable short hash of its text without values, and the start of that text."""

    digest: str
    text: str
    session: bool = field(default=False, compare=False)
    """Whether the statement may change a setting of its session beyond its transaction (`changes_session`)."""


OVERFLOW = Shape("overflow", "(more statement shapes than the hub keeps)")


OWNER_KINDS = ("job", "signal", "thread", "task")
"""The kinds of an owner that is no request (`attributed`, `owned`): a periodic job (`agent_hub.jobs`), the worker of a
signal area, a thread of the process (the live bus, the pool's own work), and a task of the process (lifespan, read-log
writer, the live service's leases)."""


@dataclass
class Owner:
    """What runs statements: a request (its method and route template) or other work of the process (`method` empty,
    `kind` one of `OWNER_KINDS`, `route` its name); its statements so far. `answered` is set once the request's line is
    written: what still runs in its context afterwards (an open stream or WebSocket, a task it started) is named
    apart."""

    method: str
    route: str
    kind: str = "plain"
    statements: int = 0
    statement_seconds: float = 0.0
    answered: bool = False
    pool_wait_seconds: float = 0.0
    """Time spent waiting for a connection of the pool (`pool_waited`)."""
    thread_wait_seconds: float = 0.0
    """Time its work waited in the queue of the worker threads (`TimedExecutor`)."""
    turn_wait_seconds: float = 0.0
    """Time it waited for its turn before its work was handed to a thread (`agent_hub.audit.turns`, `turn_waiting`)."""
    outbound_seconds: float = 0.0
    """Time of its outbound calls (`outbound_call`)."""
    outbound_calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _turn_waits: list[TurnWait] | None = field(default=None, repr=False)
    """Its waits for a turn that still run (`turn_waiting`): the request's line counts them as far as they are. None
    until it waits for one, which nearly no owner does; made and changed only under `_lock`."""

    @property
    def name(self) -> str:
        """`GET /v1/tasks/{task}` for a request until its line is written, then `GET /v1/x (open)` for a stream, long
        poll or WebSocket and `GET /v1/x (late)` for a plain route; `job monitoring.rollup`, `signal scheduler`,
        `thread live_bus.listen`, `task read_log` for other work."""
        if not self.method:
            return f"{self.kind} {self.route}"
        if not self.answered:
            return f"{self.method} {self.route}"
        return f"{self.method} {self.route} ({'late' if self.kind == 'plain' else 'open'})"

    def add(self, seconds: float) -> None:
        """Count one statement of this owner (several worker threads of one request may run statements)."""
        with self._lock:
            self.statements += 1
            self.statement_seconds += seconds

    def waited(self, what: str, seconds: float) -> None:
        """Count a wait of this owner: `pool` for a connection, `thread` for a worker thread, `outbound` for one
        outbound call. Its wait for a turn is counted while it runs (`turn_waiting`)."""
        with self._lock:
            if what == "pool":
                self.pool_wait_seconds += seconds
            elif what == "thread":
                self.thread_wait_seconds += seconds
            elif what == "outbound":
                self.outbound_seconds += seconds
                self.outbound_calls += 1
            else:
                raise ValueError(f"a wait is one of {WAITS}")

    def turn_waits_so_far(self, now: float) -> None:
        """Count its waits for a turn that still run up to `now`; each goes on from there, so the time it has later is
        counted when it ends and no part of it twice."""
        if not self._turn_waits:  # nearly every request: it waits for no turn when its line is written
            return
        with self._lock:
            for wait in self._turn_waits:
                self.turn_wait_seconds += max(0.0, now - wait.since)
                wait.since = max(wait.since, now)

    def turn_wait_begun(self, wait: TurnWait) -> None:
        """`wait` runs from now on, until `turn_wait_ended` or `turn_wait_dropped`."""
        with self._lock:
            if self._turn_waits is None:
                self._turn_waits = []
            self._turn_waits.append(wait)

    def turn_wait_ended(self, wait: TurnWait, now: float) -> None:
        """`wait` has its turn, or ended without one: count what of it is not counted yet. A wait ends once."""
        with self._lock:
            if self._turn_waits and wait in self._turn_waits:
                self._turn_waits.remove(wait)
                self.turn_wait_seconds += max(0.0, now - wait.since)

    def turn_wait_dropped(self, wait: TurnWait) -> None:
        """`wait` runs no more and what of it is not counted yet stays uncounted: its end could not be measured."""
        with self._lock:
            if self._turn_waits and wait in self._turn_waits:
                self._turn_waits.remove(wait)


class TurnWait:
    """One wait for a turn (`turn_waiting`). `since`: from when it is not counted under its owner yet."""

    __slots__ = ("owner", "since")

    def __init__(self, owner: Owner | None, since: float) -> None:
        self.owner = owner
        self.since = since

    def ended(self) -> None:
        """The wait is over: with its turn, without one, or with its task, whatever ended that (`Turns.run` calls this
        at each of them, and only the first call counts). Never raises (the work goes on unmeasured): a wait whose end
        cannot be measured is dropped, so the request's line never counts the work behind it as waiting."""
        owner = self.owner
        if owner is None:
            return
        try:
            owner.turn_wait_ended(self, time.perf_counter())
        except Exception:
            TIMINGS.failed()
            try:
                owner.turn_wait_dropped(self)
            except Exception:
                TIMINGS.failed()


WAITS = ("pool", "thread", "outbound")
"""The waits an owner counts (`Owner.waited`)."""


CURRENT: ContextVar[Owner | None] = ContextVar("agent_hub_timing_owner", default=None)


@dataclass
class _Route:
    buckets: list[int]
    count: int = 0
    over: int = 0
    limit: float = maximum.DEFAULT_SECONDS
    """The maximum the requests of the route are judged by."""
    seconds: float = 0.0
    largest: float = 0.0
    """The longest of the interval the textfile writes next (since the copy behind the file written before)."""
    recent: float = 0.0
    """The longest since the textfile job took its last copy (`Timings.snapshot` with `interval`)."""


@dataclass
class _Statement:
    count: int = 0
    over: int = 0
    limit: float = maximum.DEFAULT_SECONDS
    seconds: float = 0.0
    largest: float = 0.0
    recent: float = 0.0


@dataclass(frozen=True)
class RouteFigures:
    """The figures of one route: `buckets` cumulative, one per bound of `BUCKETS`, then `+Inf` (equal to `count`)."""

    method: str
    route: str
    kind: str
    buckets: tuple[int, ...]
    count: int
    over: int
    seconds: float
    largest: float
    limit: float = maximum.DEFAULT_SECONDS


@dataclass(frozen=True)
class StatementFigures:
    """The figures of one statement shape under one owner."""

    owner: str
    shape: Shape
    count: int
    over: int
    seconds: float
    largest: float
    limit: float = maximum.DEFAULT_SECONDS


@dataclass(frozen=True)
class Snapshot:
    """An immutable copy of the figures (`Timings.snapshot`)."""

    routes: tuple[RouteFigures, ...]
    statements: tuple[StatementFigures, ...]
    failures: int


FOLD_EVERY = 256
"""How many statements wait in the queue of `Timings.statement` until one of their threads adds them to the figures."""
FOLD_SHARE = 2 * FOLD_EVERY
"""The most statements one thread adds after a statement of its own: more than it waits for, so the queue shrinks."""
MAX_ENDED = 16 * FOLD_EVERY
"""From this many waiting statements on a thread waits for its turn to add a share, so a reader or an adding thread
that stands still never lets the queue grow on: at most one more statement of each thread."""


class Timings:
    """The figures of one hub process (module docstring). A statement is left in a queue and added later with the
    others (`_fold`), so no thread waits for another one after its statement: with one lock for every statement, a
    thread that lost the interpreter while it held that lock kept all others waiting, also one that held the lock of the
    audit chain. Whoever reads the figures adds the waiting statements first."""

    def __init__(self, max_statements: int = MAX_STATEMENT_KEYS) -> None:
        self._lock = threading.Lock()
        self._max_statements = max_statements
        self._routes: dict[tuple[str, str, str], _Route] = {}
        self._statements: dict[tuple[str, Shape], _Statement] = {}
        """Read and changed only under `_folding`, which is taken before `_lock`."""
        self._folding = threading.Lock()
        self._ended: deque[tuple[str, Shape, float, float]] = deque()
        """The statements not added yet: owner, shape, seconds, limit. Any thread appends, only `_fold` takes."""
        self.failures = 0
        self._reported = False

    def request(self, method: str, route: str, kind: str, seconds: float) -> None:
        """Add one request of the route, judged by the maximum of the route."""
        index, limit = bucket_index(seconds), maximum.route_seconds(method, route)
        with self._lock:
            found = self._routes.get((method, route, kind))
            if found is None:
                found = self._routes[(method, route, kind)] = _Route([0] * (len(BUCKETS) + 1), limit=limit)
            found.buckets[index] += 1
            found.count += 1
            found.over += seconds > limit
            found.seconds += seconds
            found.largest = max(found.largest, seconds)
            found.recent = max(found.recent, seconds)

    def statement(self, owner: str, shape: Shape, seconds: float, limit: float = maximum.DEFAULT_SECONDS) -> None:
        """Count one statement of the shape under the owner, judged by `limit`, which is the same for every statement of
        an owner. It waits for no other thread: the one that finds `FOLD_EVERY` statements adds a share of them
        (`FOLD_SHARE`), unless another one is at it; only with `MAX_ENDED` in the queue it waits for its turn."""
        self._ended.append((owner, shape, seconds, limit))
        waiting = len(self._ended)
        if waiting >= FOLD_EVERY and self._folding.acquire(blocking=waiting >= MAX_ENDED):
            try:
                self._fold(FOLD_SHARE)
            finally:
                self._folding.release()

    def _fold(self, most: int | None = None) -> None:
        """Add the statements that wait now, at most `most`, to the figures. The caller holds `_folding` and not
        `_lock`: a statement that cannot be added is counted as a failure (`failed`) and keeps none of the others, nor
        the caller, from going on."""
        waiting = len(self._ended)
        for _ in range(waiting if most is None else min(waiting, most)):
            ended = self._ended.popleft()
            try:
                self._add(*ended)
            except Exception:
                self.failed()

    def _add(self, owner: str, shape: Shape, seconds: float, limit: float) -> None:
        """Add one statement to the figures of its shape and owner (`OVERFLOW` once `max_statements` pairs are kept)."""
        over = seconds > limit  # first: a value that is no number changes no figure
        found = self._statements.get((owner, shape))
        if found is None:
            key = (owner, shape) if len(self._statements) < self._max_statements else (owner, OVERFLOW)
            found = self._statements.setdefault(key, _Statement(limit=limit))
        found.count += 1
        found.over += over
        found.seconds += seconds
        found.largest = max(found.largest, seconds)
        found.recent = max(found.recent, seconds)

    def failed(self) -> None:
        """Count a failure of the measurement; the first one of the process is logged with its trace."""
        with self._lock:
            self.failures += 1
            first, self._reported = not self._reported, True
        if first:
            LOG.error("hub.timing failed; the request or statement went on unmeasured", exc_info=True)

    def written(self) -> None:
        """The copy the textfile job took last (`snapshot` with `interval`) was written: the next written maximum is the
        longest duration since that copy (`recent`), so a request or statement that ended between the copy and the end
        of the write is in the next file, whatever its length. The job calls this only after a successful write; after a
        failed one the maximum keeps everything since the last successful write, the larger of both."""
        with self._folding:
            self._fold()
            with self._lock:
                for found in self._routes.values():
                    found.largest = found.recent
                for kept in self._statements.values():
                    kept.largest = kept.recent

    def snapshot(self, *, interval: bool = False) -> Snapshot:
        """An immutable copy of the figures; with `interval` (the textfile job, before it writes) the longest duration
        since this copy starts anew (`recent`, see `written`). Only the copy of the counters and, with `interval`, the
        reset of `recent` hold the locks; the sorting and the running totals of the buckets are computed after it is
        released."""
        with self._folding:
            self._fold()
            with self._lock:
                kept_routes = [
                    (key, tuple(found.buckets), found.count, found.over, found.seconds, found.largest, found.limit)
                    for key, found in self._routes.items()
                ]
                kept_statements = [
                    StatementFigures(owner, shape, found.count, found.over, found.seconds, found.largest, found.limit)
                    for (owner, shape), found in self._statements.items()
                ]
                failures = self.failures
                if interval:
                    for item in self._routes.values():
                        item.recent = 0.0
                    for each in self._statements.values():
                        each.recent = 0.0
        routes = tuple(
            RouteFigures(*key, cumulative(buckets), count, over, seconds, largest, limit)
            for key, buckets, count, over, seconds, largest, limit in sorted(kept_routes, key=_route_order)
        )
        statements = tuple(sorted(kept_statements, key=_statement_order))
        return Snapshot(routes, statements, failures)


TIMINGS = Timings()
"""The figures of this process."""


def _route_order(
    item: tuple[tuple[str, str, str], tuple[int, ...], int, int, float, float, float],
) -> tuple[str, str, str]:
    return item[0]


def _statement_order(item: StatementFigures) -> tuple[str, str]:
    return item.owner, item.shape.digest


def bucket_index(seconds: float) -> int:
    """The index of the first bound of `BUCKETS` at or above `seconds`; `len(BUCKETS)` for `+Inf`."""
    for index, bound in enumerate(BUCKETS):
        if seconds <= bound:
            return index
    return len(BUCKETS)


def cumulative(counts: Iterable[int]) -> tuple[int, ...]:
    """The running totals of `counts` (a Prometheus histogram's buckets are cumulative)."""
    total = 0
    found: list[int] = []
    for count in counts:
        total += count
        found.append(total)
    return tuple(found)


def method_of(scope: Scope) -> str:
    """The method of a request, `OTHER` for a method no route of the hub can have (a client chooses it freely)."""
    method = str(scope.get("method", "GET"))
    return method if method in METHODS else OTHER


# --- requests --------------------------------------------------------------------------------------------------------


class RequestClock:
    """The clock of one request (`begin`); records exactly once."""

    def __init__(self, owner: Owner, begun: float, token: Token[Owner | None] | None) -> None:
        self.owner = owner
        self.begun = begun
        self._token = token
        self.status = CLIENT_GONE
        self.recorded = False

    def started(self, status: int) -> None:
        """The response starts with `status`; a stream or WebSocket is recorded now (`AT_START`)."""
        try:
            self.status = status
            if self.owner.kind in AT_START:
                self._record(time.perf_counter())
        except Exception:
            TIMINGS.failed()

    def sent(self) -> None:
        """The last body message of the response was handed to the server."""
        try:
            self._record(time.perf_counter())
        except Exception:
            TIMINGS.failed()

    def finish(self) -> None:
        """The request ended (also by an exception): record it unless it was, and leave the context; like
        `attributed`, never raises past the request."""
        try:
            self._record(time.perf_counter())
        except Exception:
            TIMINGS.failed()
        try:
            _left(self)
        except Exception:
            TIMINGS.failed()
        token, self._token = self._token, None
        if token is not None:
            try:
                CURRENT.reset(token)
            except Exception:
                TIMINGS.failed()

    def _record(self, now: float) -> None:
        if self.recorded:
            return
        self.recorded = True
        seconds = max(0.0, now - self.begun)
        owner = self.owner
        TIMINGS.request(owner.method, owner.route, owner.kind, seconds)
        if LOG.isEnabledFor(logging.INFO):  # its arguments are not even computed for a logger that writes no INFO
            limit = maximum.route_seconds(owner.method, owner.route)
            LOG.info(
                "hub.request method=%s route=%s kind=%s status=%d ms=%.1f max_ms=%.10g budget=%s statements=%d"
                " db_ms=%.1f",
                owner.method,
                owner.route,
                owner.kind,
                self.status,
                seconds * 1000,
                limit * 1000,
                "over" if seconds > limit else "ok",
                owner.statements,
                owner.statement_seconds * 1000,
            )
        if seconds > SLOW_SECONDS and owner.kind != "long_poll":
            try:  # a failure of the slow line never changes how the request's later work is named
                owner.turn_waits_so_far(now)  # a cancelled request whose kept work still waits for its turn
                _slow(owner, self.status, seconds)
            except Exception:
                TIMINGS.failed()
        # what still runs in this context - an open stream or WebSocket, a task the request started - is named apart
        owner.answered = True
        _left(self)


class _Unmeasured(RequestClock):
    """The clock of a request whose measurement could not start: it does nothing."""

    def __init__(self) -> None:
        super().__init__(Owner(OTHER, UNMATCHED), 0.0, None)
        self.recorded = True


def begin(scope: Scope, begun: float) -> RequestClock:
    """Open the clock of a request that arrived at `begun` (`time.perf_counter`) and make it the owner of the
    statements that run in its context; a clock that does nothing when that fails."""
    try:
        kind = "websocket" if scope.get("type") == "websocket" else "plain"
        owner = Owner(method_of(scope), UNMATCHED, kind)
        clock = RequestClock(owner, begun, CURRENT.set(owner))
    except Exception:
        TIMINGS.failed()
        return _Unmeasured()
    try:
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT[id(clock)] = clock
    except Exception:
        TIMINGS.failed()
    return clock


_IN_FLIGHT: dict[int, RequestClock] = {}
"""The requests whose line is not written yet, by the identity of their clock (`begin`, `_left`)."""
_IN_FLIGHT_LOCK = threading.Lock()


def _left(clock: RequestClock) -> None:
    """The request's line is written or the request ended: it is no longer in flight."""
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT.pop(id(clock), None)


@dataclass(frozen=True)
class InFlight:
    """The requests in flight now (`in_flight`): their count, and the one waiting longest for its answer among those
    that are no long poll (`oldest_seconds` 0 and `oldest` empty when there is none)."""

    count: int
    oldest_seconds: float
    oldest: str


def in_flight(now: float) -> InFlight:
    """The requests in flight at `now` (`time.perf_counter`); the watch of the served hub reads it from its thread."""
    with _IN_FLIGHT_LOCK:
        clocks = list(_IN_FLIGHT.values())
    waiting = [clock for clock in clocks if clock.owner.kind != "long_poll"]
    if not waiting:
        return InFlight(len(clocks), 0.0, "")
    first = min(waiting, key=lambda clock: clock.begun)
    return InFlight(len(clocks), max(0.0, now - first.begun), f"{first.owner.method} {first.owner.route}")


def configure(*, slow_seconds: float) -> None:
    """Set the bound above which a request writes its line `hub.slow` (`AGENT_HUB_SLOW_REQUEST_MS`, the served hub)."""
    global SLOW_SECONDS  # noqa: PLW0603 - one setting of the process, read on every request
    if not slow_seconds > 0:
        raise ValueError("the bound of a slow request is above 0")
    SLOW_SECONDS = slow_seconds


def _slow(owner: Owner, status: int, seconds: float) -> None:
    """The line `hub.slow` of a request that took `seconds`: where its time went (module docstring)."""
    with _IN_FLIGHT_LOCK:
        count = len(_IN_FLIGHT)
    LOG.warning(
        "hub.slow method=%s route=%s kind=%s status=%d ms=%.1f db_ms=%.1f statements=%d pool_wait_ms=%.1f"
        " thread_wait_ms=%.1f turn_wait_ms=%.1f outbound_ms=%.1f outbound=%d in_flight=%d",
        owner.method,
        owner.route,
        owner.kind,
        status,
        seconds * 1000,
        owner.statement_seconds * 1000,
        owner.statements,
        owner.pool_wait_seconds * 1000,
        owner.thread_wait_seconds * 1000,
        owner.turn_wait_seconds * 1000,
        owner.outbound_seconds * 1000,
        owner.outbound_calls,
        count,
    )


def waited(owner: Owner | None, what: str, seconds: float) -> None:
    """Count a wait (`WAITS`) of `owner`; never raises (the work goes on unmeasured)."""
    try:
        if owner is not None:
            owner.waited(what, seconds)
    except Exception:
        TIMINGS.failed()


def pool_waited(seconds: float) -> None:
    """The work of this context waited `seconds` for a connection of the pool (`agent_hub.db.pool.HubPool`)."""
    try:
        owner = CURRENT.get()
    except Exception:
        TIMINGS.failed()
        return
    waited(owner, "pool", seconds)


def turn_waiting() -> TurnWait:
    """The work of this context waits from now on for its turn among the device calls that take the audit lock
    (`agent_hub.audit.turns.Turns.run`), until `ended` of the answer: no thread, no connection and no statement runs
    meanwhile, so no other part of the line `hub.slow` holds this time. It counts under the request once: what the wait
    had when the request's line `hub.slow` is written is in that line, also of a request that was cancelled while its
    kept work still waits, and only the rest counts when the wait ends. Never raises: a wait that cannot be counted is
    one without an owner."""
    try:
        owner = CURRENT.get()
        wait = TurnWait(owner, time.perf_counter())
        if owner is not None:
            owner.turn_wait_begun(wait)
        return wait
    except Exception:
        TIMINGS.failed()
        return TurnWait(None, 0.0)


@contextlib.contextmanager
def outbound_call() -> Iterator[None]:
    """One outbound call of the work of this context (the log store, GitHub): its time counts as `outbound_ms` of a
    request's line `hub.slow`."""
    begun = time.perf_counter()
    try:
        yield
    finally:
        try:
            owner = CURRENT.get()
        except Exception:
            TIMINGS.failed()
        else:
            waited(owner, "outbound", time.perf_counter() - begun)


DEVICE_ROUTES = "/v1/device/"
"""The route prefix of the device calls (outbox push, pull, GitHub events, work starts, ...): their work runs on the
device lane of `TimedExecutor`, that of the outbox push, of the registrations and of the other writers behind the
audit lock on its report lane (`REPORT_ROUTE`, `REGISTRATION_ROUTE`, `WRITER_ROUTES`) and that of the work starts on
its start lane (`START_ROUTE`)."""


def device_work(owner: Owner | None) -> bool:
    """Whether work handed over in the context of `owner` belongs to the device lane: a request of a route under
    `DEVICE_ROUTES`, also after its answer (a stream still open, a plain request's late work). Threads and tasks of the
    process and every other request run on the general lane; the passes of the periodic jobs run on threads of their own
    (`agent_hub.jobs.runner.JobRunner`), only work a job hands over itself comes here."""
    return owner is not None and bool(owner.method) and owner.route.startswith(DEVICE_ROUTES)


REPORT_ROUTE = "/v1/device/outbox"
"""The route of the devices' reports (the outbox push: the states of their sessions, events, usage): its work runs on
the report lane of `TimedExecutor`."""
REGISTRATION_ROUTE = "/v1/device/operations"
"""The route of the registrations of operations: their work runs on the report lane as well. Like the pushes they wait
for their turn without a thread (`agent_hub.audit.turns`), so few run at once; on the device lane one that had its turn
held it while it waited for a thread behind the polls."""
WRITER_ROUTES = frozenset(
    {
        "/v1/device/contexts/{object}/commit",
        "/v1/device/pr-involvement",
        "/v1/device/pr-links",
        "/v1/device/pr-outcomes",
        "/v1/device/pr-watch",
    }
)
"""The routes whose `POST` takes the audit lock on its way and waits for its turn without a thread
(`agent_hub.audit.turns.WRITERS`): their work runs on the report lane as well, for the same reason."""


def report_work(owner: Owner | None) -> bool:
    """Whether work handed over in the context of `owner` belongs to the report lane: a request of `REPORT_ROUTE` or
    `REGISTRATION_ROUTE` or a `POST` of one of `WRITER_ROUTES`, also after its answer (what the push hands over after
    its commit). It is device work as well (`device_work`): its connections are those of the device calls."""
    if owner is None or not owner.method:
        return False
    if owner.route in (REPORT_ROUTE, REGISTRATION_ROUTE):
        return True
    return owner.method == "POST" and owner.route in WRITER_ROUTES


START_ROUTE = "/v1/device/work-start"
"""The route with which a device asks for the start of a VM and, while it waits, asks again every few seconds: its work
runs on the start lane of `TimedExecutor`."""


def start_work(owner: Owner | None) -> bool:
    """Whether work handed over in the context of `owner` belongs to the start lane: a request of `START_ROUTE`, also
    after its answer. It is device work as well (`device_work`): its connections are those of the device calls."""
    return owner is not None and bool(owner.method) and owner.route == START_ROUTE


class TimedExecutor(ThreadPoolExecutor):
    """The default executor of the served hub's event loop (`asyncio.to_thread` and every `run_in_executor` without
    one): Python's own pool of worker threads, which also counts how long each piece of work waited for a thread
    (under the owner of the context that handed it over: a request's `thread_wait_ms`), how many wait now (`queued`)
    and how many threads work now (`busy`).

    Four lanes. The work of the device calls (`device_work`) runs on a lane of `device_workers` threads of its own
    (`agent-hub-device`), everything else on the `max_workers` threads of this executor (`agent-hub-worker`), so no
    other call waits for a thread a device call holds (ADR-1191). Of the device calls, the reports of the devices
    (`report_work`: the outbox push, and beside it the registrations of operations and `WRITER_ROUTES`) run on a lane
    of `report_workers` threads of their own (`agent-hub-report`): the hub learns the state of every session from
    them, and a push hands its work to a thread several times, so behind the polls of the other device calls (pulls,
    the device state) the states arrived late while those were many. The work starts (`start_work`) run on a lane of
    `start_workers` threads of their own (`agent-hub-start`): every start that waits asks again every few seconds, so
    hundreds of waiting starts filled the device lane, and the calls with which a device reads and confirms the VMs
    placed on it waited behind them while the lease of those ran. The connections follow the first two lanes
    (`agent_hub.db.pool.HubPool`): a report and a work start borrow from the device calls' pool, so the hub opens no
    more connections. The device lane has as many threads as the one lane had before (`device_workers` defaults to
    `max_workers`), and the report lane as many again (`report_workers`): the pushes of one device run one after the
    other, so it is used by as many devices as push at once. The start lane has half as many (`start_workers`), fewer
    than the device calls' pool has connections on a host of up to 14 cores: a poll that waits costs its start a
    moment, a device call behind it costs a placement. `queued` and `busy` count all lanes; `device_queued` and
    `device_busy` the device lane alone, `report_queued` and `report_busy` the report lane alone; `start_queued` and
    `start_busy` the start lane alone; `threads` is the threads of all. The periodic jobs do not run here
    (`agent_hub.jobs.runner`): their passes never take a thread of a request."""

    def __init__(
        self,
        max_workers: int,
        device_workers: int | None = None,
        report_workers: int | None = None,
        start_workers: int | None = None,
    ) -> None:
        super().__init__(max_workers=max_workers, thread_name_prefix="agent-hub-worker")
        self.max_workers = max_workers
        self.device_workers = max_workers if device_workers is None else device_workers
        self.report_workers = max_workers if report_workers is None else report_workers
        self.start_workers = max(1, max_workers // 2) if start_workers is None else start_workers
        self._device = ThreadPoolExecutor(max_workers=self.device_workers, thread_name_prefix="agent-hub-device")
        self._report = ThreadPoolExecutor(max_workers=self.report_workers, thread_name_prefix="agent-hub-report")
        self._start = ThreadPoolExecutor(max_workers=self.start_workers, thread_name_prefix="agent-hub-start")
        self._counts = threading.Lock()
        self.queued = 0
        self.busy = 0
        self.device_queued = 0
        self.device_busy = 0
        self.report_queued = 0
        self.report_busy = 0
        self.start_queued = 0
        self.start_busy = 0

    @property
    def threads(self) -> int:
        """The worker threads of all lanes."""
        return self.max_workers + self.device_workers + self.report_workers + self.start_workers

    def submit[**P, R](self, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> Future[R]:
        try:
            owner = CURRENT.get()
            report = report_work(owner)
            start = start_work(owner)
            device = not report and not start and device_work(owner)
        except Exception:
            TIMINGS.failed()
            owner, device, report, start = None, False, False, False
        handed = time.perf_counter()
        with self._counts:
            self.queued += 1
            self.device_queued += device
            self.report_queued += report
            self.start_queued += start

        def run() -> R:
            with self._counts:
                self.queued -= 1
                self.busy += 1
                self.device_queued -= device
                self.device_busy += device
                self.report_queued -= report
                self.report_busy += report
                self.start_queued -= start
                self.start_busy += start
            waited(owner, "thread", time.perf_counter() - handed)
            try:
                return fn(*args, **kwargs)
            finally:
                with self._counts:
                    self.busy -= 1
                    self.device_busy -= device
                    self.report_busy -= report
                    self.start_busy -= start

        try:
            lane = self._report if report else self._start if start else self._device if device else None
            future = super().submit(run) if lane is None else lane.submit(run)
        except BaseException:
            with self._counts:
                self.queued -= 1
                self.device_queued -= device
                self.report_queued -= report
                self.start_queued -= start
            raise
        # a piece cancelled while it waits (its awaiting task cancelled, `shutdown(cancel_futures=True)`) never runs
        future.add_done_callback(lambda done: self._unqueue_cancelled(done, device=device, report=report, start=start))
        return future

    def _unqueue_cancelled(
        self, future: Future[Any], *, device: bool = False, report: bool = False, start: bool = False
    ) -> None:
        """A future is cancelled only before its work starts (`Future.set_running_or_notify_cancel`): it waits no
        more."""
        if future.cancelled():
            with self._counts:
                self.queued -= 1
                self.device_queued -= device
                self.report_queued -= report
                self.start_queued -= start

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Shut every lane down: each is told first - it takes no new work, and with `cancel_futures` what waits on it
        is cancelled at once -, and only then are their threads awaited. Told one after the other, a lane whose work
        takes long kept the next ones open and running what waited there until its own threads had ended."""
        self._report.shutdown(wait=False, cancel_futures=cancel_futures)
        self._start.shutdown(wait=False, cancel_futures=cancel_futures)
        self._device.shutdown(wait=False, cancel_futures=cancel_futures)
        super().shutdown(wait=False, cancel_futures=cancel_futures)
        if wait:
            self._report.shutdown(wait=True)
            self._start.shutdown(wait=True)
            self._device.shutdown(wait=True)
            super().shutdown(wait=True)


def default_workers() -> int:
    """The worker threads of Python's default executor (`ThreadPoolExecutor` without `max_workers`)."""
    return min(32, (os.cpu_count() or 1) + 4)


def route_found(route: str | None, kind: str) -> None:
    """The pipeline matched the request: `route` is the template (None: no route serves it), `kind` the route's kind
    (`stream`, `long_poll` or `plain`; a WebSocket stays `websocket`)."""
    try:
        owner = CURRENT.get()
        if owner is None or not owner.method:
            return
        owner.route = route or UNMATCHED
        if owner.kind != "websocket":
            owner.kind = kind
    except Exception:
        TIMINGS.failed()


@contextlib.contextmanager
def attributed(name: str, kind: str = "job") -> Iterator[Owner]:
    """Make the work `name` of `kind` (`OWNER_KINDS`) the owner of the statements that run in this context (and in the
    worker threads of `asyncio.to_thread` and the tasks it starts, which copy the context)."""
    if kind not in OWNER_KINDS:
        raise ValueError(f"an owner kind is one of {OWNER_KINDS}")
    owner = Owner("", name, kind)
    token: Token[Owner | None] | None = None
    try:
        token = CURRENT.set(owner)
    except Exception:
        TIMINGS.failed()
    try:
        yield owner
    finally:
        if token is not None:
            try:
                CURRENT.reset(token)
            except Exception:
                TIMINGS.failed()


def owned[**P, R](kind: str, name: str, function: Callable[P, R]) -> Callable[P, R]:
    """`function` run as the owner `<kind> <name>`: for work handed to a thread that does not carry the context
    (`ThreadPoolExecutor.submit`, `threading.Thread`), so its statements are not left `UNATTRIBUTED`."""
    if kind not in OWNER_KINDS:
        raise ValueError(f"an owner kind is one of {OWNER_KINDS}")

    @functools.wraps(function)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        with attributed(name, kind):
            return function(*args, **kwargs)

    return run


def owned_context(kind: str, name: str) -> contextvars.Context:
    """A copy of the current context whose owner is `<kind> <name>`: the `context` of `asyncio.create_task` for a task
    of the process that would otherwise count under whatever context created it (the lifespan, or a request that has
    answered long ago). Such a task is no part of the request's write, so the copy drops the check of that write
    (`agent_hub.audit.chain.detached`). When the owner cannot be set, the failure is counted and the task still
    runs."""
    if kind not in OWNER_KINDS:
        raise ValueError(f"an owner kind is one of {OWNER_KINDS}")
    context = detached(contextvars.copy_context())
    try:
        context.run(CURRENT.set, Owner("", name, kind))
    except Exception:
        TIMINGS.failed()
    return context


# --- statements ------------------------------------------------------------------------------------------------------


_SHAPES: dict[str, Shape] = {}
_SHAPES_LOCK = threading.Lock()


def composed_text(query: sql.Composable) -> str:
    """The SQL of a composed query without its values: SQL parts and identifiers as written, every literal `?`,
    placeholders as written."""
    if isinstance(query, sql.Composed):
        return "".join(composed_text(part) for part in query)
    if isinstance(query, sql.SQL | sql.Identifier | sql.Placeholder):
        return query.as_string(None)
    return "?"


def query_text(query: object) -> str:
    """The SQL text of a query without values: a text as it is (its quoted strings and numbers are replaced by
    `shape_of`), a composed query by `composed_text`, a template string (`string.templatelib.Template`) by its literal
    parts with `?` for each interpolation; anything else by its type alone (its `str` could carry values)."""
    if isinstance(query, str):
        return query
    if isinstance(query, bytes):
        return query.decode("utf-8", "replace")
    if isinstance(query, sql.Composable):
        return composed_text(query)
    strings = getattr(query, "strings", None)
    if isinstance(strings, tuple) and all(isinstance(part, str) for part in strings):
        return "?".join(strings)
    return f"({type(query).__name__})"


_COMPOSED: dict[object, Shape] = {}
"""The shapes of composed statements, by `composed_key`; at most `MAX_SHAPES`, like `_SHAPES`."""
_COMPOSED_TAG = 0
_PLACEHOLDER_TAG = 1


def composed_key(query: sql.Composable) -> object:
    """The key under which the shape of a composed query is remembered, without rendering its text: an SQL part is its
    text (a `str`), an identifier its names (a `tuple` of `str`), a composition `(_COMPOSED_TAG, <keys of its parts>)`,
    a placeholder `(_PLACEHOLDER_TAG, <its text>)`, and every other part - a `sql.Literal` and anything else
    `composed_text` writes as `?` - `None`. The five forms differ in type or first item, so no value reaches the key,
    and two queries share a key only when `composed_text` gives both the same text. It reads psycopg's own field
    `_obj` of each part (`test_timing.test_the_composed_key_reads_psycopgs_parts` fails when it moves); the exact types
    come first, as they are what the hub builds, and `_composed_key_of` decides every other part."""
    kind = type(query)
    if kind is sql.SQL:
        return query._obj
    if kind is sql.Composed:
        return (_COMPOSED_TAG, *[composed_key(part) for part in query._obj])
    if kind is sql.Identifier:
        return query._obj
    if kind is sql.Literal:
        return None
    return _composed_key_of(query)


def _composed_key_of(query: sql.Composable) -> object:
    """`composed_key` of a part of another type than the four it checks first: by the same order as `composed_text`."""
    if isinstance(query, sql.Composed):
        return (_COMPOSED_TAG, *[composed_key(part) for part in query._obj])
    if isinstance(query, sql.SQL | sql.Identifier):
        return query._obj
    if isinstance(query, sql.Placeholder):
        return (_PLACEHOLDER_TAG, query.as_string(None))
    return None


_SETS = re.compile(
    r"(?:^|;|\*/)\s*(?:SET\s+(?!(?:LOCAL|TRANSACTION|CONSTRAINTS)\b)|(?:RESET|DISCARD|DO|CALL|LISTEN|LOAD)\b|SET/\*|--)"
    r"|^\(\w+\)$",  # a query `query_text` names by its type alone
    re.IGNORECASE,
)
_CONFIG = re.compile(r"\bset_config\s*\(", re.IGNORECASE)
_CONFIG_LOCAL = re.compile(r"\bset_config\s*\((?:[^()]|\([^()]*\))*,\s*true\s*\)", re.IGNORECASE)


def changes_session(text: str) -> bool:
    """Whether the statements of `text` may change a setting or the role of the session beyond their transaction: a
    `SET` other than `SET LOCAL`, `SET TRANSACTION` and `SET CONSTRAINTS`, a `set_config` whose last argument is not
    the word `true`, or a command or query whose work the text does not show (`DO`, `CALL`). In doubt it says
    yes: the pool then sets the connection up again after its borrower (`agent_hub.db.pool.reset`)."""
    return _SETS.search(text) is not None or len(_CONFIG.findall(text)) != len(_CONFIG_LOCAL.findall(text))


def _shape(text: str) -> Shape:
    # `split` folds the spaces `_SPACE` names, in a quarter of its time: right after a restart of the hub a request
    # shapes the text of each of its statements for the first time (ADR-1191)
    folded = " ".join(_LITERALS.sub("?", text).split()) or EMPTY_STATEMENT
    digest = hashlib.blake2b(folded.encode("utf-8"), digest_size=6).hexdigest()
    # a constant the pattern did not recognise could carry a value: such a statement is named by its hash alone
    shown = f"(statement {digest})" if _LEFTOVER.search(folded) else folded[:SQL_SHOWN]
    return Shape(digest, shown, changes_session(text))


def shape_of(query: object) -> Shape:
    """The shape of a statement (module docstring); a text seen before is looked up, not shaped again, and so is a
    composed query of the same structure (`composed_key`), without rendering its text again."""
    if isinstance(query, sql.Composable):
        key = composed_key(query)
        known = _COMPOSED.get(key)
        if known is not None:
            return known
        shape = _shape(composed_text(query))
        with _SHAPES_LOCK:
            if len(_COMPOSED) < MAX_SHAPES:
                _COMPOSED[key] = shape
        return shape
    text = query_text(query)
    found = _SHAPES.get(text)
    if found is not None:
        return found
    shape = _shape(text)
    with _SHAPES_LOCK:
        if len(_SHAPES) < MAX_SHAPES:
            _SHAPES[text] = shape
    return shape


COMMANDS = (
    ("COMMIT PREPARED", "COMMIT PREPARED"),
    ("ROLLBACK PREPARED", "ROLLBACK PREPARED"),
    ("ROLLBACK TO", "ROLLBACK TO SAVEPOINT"),
    ("PREPARE TRANSACTION", "PREPARE TRANSACTION"),
    ("BEGIN", "BEGIN"),
    ("COMMIT", "COMMIT"),
    ("ROLLBACK", "ROLLBACK"),
    ("SAVEPOINT", "SAVEPOINT"),
    ("RELEASE", "RELEASE"),
    ("DEALLOCATE", "DEALLOCATE"),
    ("FETCH", "FETCH"),
    ("MOVE", "MOVE"),
    ("CLOSE", "CLOSE"),
    ("SELECT 1 FROM PG_CATALOG.PG_CURSORS", "SELECT PG_CURSORS"),
)
"""The commands psycopg sends through its private hook `Connection._exec_command` (`TimedConnection`): text prefix ->
the fixed name it is counted under, the first match wins. A name, a number or an xid after the prefix never reaches a
label; any other text counts as `OTHER_COMMAND`."""
OTHER_COMMAND = "OTHER COMMAND"
_COMMAND_SHAPES = {
    name: Shape(hashlib.blake2b(name.encode("ascii"), digest_size=6).hexdigest(), name)
    for name in (*dict.fromkeys(name for _, name in COMMANDS), OTHER_COMMAND)
}


PIPELINE_WAIT = "PIPELINE WAIT"
"""The fixed name of a wait of a connection for the server while a pipeline is on (`TimedConnection.wait`)."""
PIPELINE_SHAPE = Shape(hashlib.blake2b(PIPELINE_WAIT.encode("ascii"), digest_size=6).hexdigest(), PIPELINE_WAIT)


_COMMAND_SEEN: dict[str | bytes, Shape] = {}


def command_shape(command: object) -> Shape:
    """The shape of a command the connection sends itself (`TimedConnection`): the fixed name of its prefix in
    `COMMANDS`, else `OTHER_COMMAND` - never the savepoint, cursor, statement or transaction name that follows it. A
    command text or bytes seen before is looked up (at most `MAX_SHAPES`; the remembered texts never reach a line or a
    figure)."""
    known = _COMMAND_SEEN.get(command) if isinstance(command, str | bytes) else None
    if known is not None:
        return known
    text = _SPACE.sub(" ", query_text(command)).strip().upper()
    shape = _COMMAND_SHAPES[OTHER_COMMAND]
    for prefix, name in COMMANDS:
        if text == prefix or text.startswith(prefix + " "):
            shape = _COMMAND_SHAPES[name]
            break
    if isinstance(command, str | bytes):
        with _SHAPES_LOCK:
            if len(_COMMAND_SEEN) < MAX_SHAPES:
                _COMMAND_SEEN[command] = shape
    return shape


def _note_session(connection: TimedConnection, query: Any) -> None:
    """Note on `connection` that a statement it ran may have changed its session (`TimedConnection.altered`), also one
    nobody could judge; never raises."""
    try:
        if shape_of(query).session:
            connection.altered = True
    except Exception:
        connection.altered = True


def statement_done(query: Any, seconds: float, *, command: bool = False, fixed: Shape | None = None) -> None:
    """Add one statement (a command of the connection itself with `command`, a wait of a pipeline with `fixed`) that
    took `seconds` to the figures of its shape and owner; never raises."""
    try:
        owner = CURRENT.get()
        name = owner.name if owner is not None else UNATTRIBUTED
        shape = fixed if fixed is not None else command_shape(query) if command else shape_of(query)
        limit = maximum.DEFAULT_SECONDS if owner is None else maximum.statement_seconds(owner.method, owner.route)
        TIMINGS.statement(name, shape, seconds, limit)
        if owner is not None:
            owner.add(seconds)
        if seconds > limit:
            LOG.warning(
                "hub.statement owner=%s ms=%.1f statement=%s sql=%s",
                json.dumps(name),
                seconds * 1000,
                shape.digest,
                json.dumps(shape.text),
            )
    except Exception:
        TIMINGS.failed()


class TimedCursor(psycopg.Cursor[Any]):
    """The client-side cursor of the hub's pooled connections: times `execute` and `executemany` (module docstring)."""

    def execute(
        self,
        query: Any,
        params: Params | None = None,
        *,
        prepare: bool | None = None,
        binary: bool | None = None,
    ) -> Self:
        timed = self._conn if isinstance(self._conn, TimedConnection) else None
        begun = time.perf_counter()
        if timed is not None:  # the `BEGIN` psycopg sends before the statement is part of it (`inside_statement`)
            timed.inside_statement += 1
        try:
            super().execute(query, params, prepare=prepare, binary=binary)
        finally:
            if timed is not None:
                timed.inside_statement -= 1
                _note_session(timed, query)
            statement_done(query, time.perf_counter() - begun)
        return self

    def executemany(self, query: Any, params_seq: Iterable[Params], *, returning: bool = False) -> None:
        timed = self._conn if isinstance(self._conn, TimedConnection) else None
        begun = time.perf_counter()
        if timed is not None:
            timed.inside_statement += 1
        try:
            super().executemany(query, params_seq, returning=returning)
        finally:
            if timed is not None:
                timed.inside_statement -= 1
                _note_session(timed, query)
            statement_done(query, time.perf_counter() - begun)


class TimedConnection(psycopg.Connection[Any]):
    """The connection class of the pools of `agent_hub.db.pool.open_pool`: times every command psycopg sends through
    its private hook `_exec_command` outside a statement of a `TimedCursor` (`COMMANDS`), and every wait for the server
    while a pipeline is on (`wait`, `PIPELINE_WAIT`).
    `test_timing.test_every_transaction_command_passes_the_hook` fails when the hook is no longer called, and
    `test_timing.test_a_slow_statement_in_a_pipeline_counts_under_the_pipeline_wait` when a pipeline no longer waits
    through `wait`."""

    altered = False
    """Whether a statement since the pool last set the session up may have changed it (`changes_session`): only then the
    pool sets it up again before it lends the connection to the next borrower (`agent_hub.db.pool.reset`)."""
    inside_statement = 0
    """How many statements of a `TimedCursor` or timed waits of a pipeline run on the connection now: a command sent
    inside one is timed as part of it (the `BEGIN` psycopg sends before a statement outside a transaction, the commands
    psycopg queues in a pipeline), not as a command of its own, and a wait inside one is part of it."""

    carrier: Callable[[Sequence[str]], object] | None = None
    """Who sends the event notifications of this connection's transactions once they are committed: the live bus of this
    process, set by the pool at every lending (`agent_hub.db.pool.HubPool.carry`); None without one, and the storing
    statement then notifies itself (`agent_hub.events.notify.carried`)."""
    held: tuple[str, ...] = ()
    """The notifications that wait for the commit of the running transaction (`hold`)."""

    def hold(self, texts: Sequence[str]) -> None:
        """Hand `texts` to the `carrier` once the running transaction is committed; a rollback, also one of the
        savepoint they belong to, drops them."""
        self.held = (*self.held, *texts)
        self._hand_over()

    def _hand_over(self) -> None:
        """Give the held notifications to the carrier when no transaction runs any more: a `COMMIT` still on its way in
        a pipeline is not done, and a released savepoint commits nothing."""
        if self.held and self.pgconn.transaction_status == pq.TransactionStatus.IDLE:
            texts, self.held = self.held, ()
            if self.carrier is not None:
                self.carrier(texts)

    def _drop_failed(self) -> None:
        """Drop what a failed transaction held: the server answers its `COMMIT` with a rollback and no error."""
        if self.held and self.pgconn.transaction_status == pq.TransactionStatus.INERROR:
            self.held = ()

    def commit(self) -> None:
        self._drop_failed()
        try:
            super().commit()
        except BaseException:
            self.held = ()
            raise
        self._hand_over()

    def rollback(self) -> None:
        self.held = ()
        super().rollback()

    @contextlib.contextmanager
    def transaction(self, savepoint_name: str | None = None, force_rollback: bool = False) -> Iterator[Transaction]:
        """psycopg's own block; what was held inside it is dropped when it is rolled back (`hold`)."""
        before = self.held
        kept = ended = False
        try:
            with super().transaction(savepoint_name, force_rollback) as running:
                yield running
                self._drop_failed()
                ended = True
            kept = ended and not force_rollback  # psycopg swallows a `Rollback` raised in the block
        finally:
            if not kept:
                self.held = before
            self._hand_over()

    def _exec_command(self, command: Any, *args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
        """psycopg's own generator for a command inside a statement (no wrapper), else `_timed_command`."""
        if self.inside_statement:
            return super()._exec_command(command, *args, **kwargs)
        return self._timed_command(command, *args, **kwargs)

    def _timed_command(self, command: Any, *args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
        begun = time.perf_counter()
        try:
            return (yield from super()._exec_command(command, *args, **kwargs))
        finally:
            statement_done(command, time.perf_counter() - begun, command=True)

    def wait[RV](self, gen: PQGen[RV], *args: Any, **kwargs: Any) -> RV:
        """psycopg's own wait inside a statement or a timed wait, or while no pipeline is on; else `_timed_wait`. Every
        wait of a pipeline for the server passes here: its sync, the fetch of its results and its exit."""
        sending = self._sending(gen)
        if self.inside_statement or not self.pipeline_on():
            return super().wait(sending, *args, **kwargs)
        return self._timed_wait(sending, *args, **kwargs)

    def _sending[RV](self, gen: PQGen[RV]) -> PQGen[RV]:
        """`gen`, without asking the system whether the connection takes more while it does. psycopg asks twice for
        every statement of a pipeline, and each time the thread gives up the interpreter and has to get it back from
        the other threads of the process - outside a pipeline once per statement -, so a pipeline cost more the busier
        the process was (ADR-1191, V1). Only when the connection takes no more is the system asked, for both
        directions: the results the server sent so far are then read."""
        try:
            asked = next(gen)
            while True:
                free = asked == Wait.RW and self.pgconn.flush() == 0
                asked = gen.send(Ready.W if free else (yield asked))
        except StopIteration as end:
            return cast(RV, end.value)

    def pipeline_on(self) -> bool:
        """Whether the connection is in pipeline mode (`pgconn.pipeline_status`, psycopg's public field: on or
        aborted); False, with the failure counted, when it cannot be read."""
        try:
            return bool(self.pgconn.pipeline_status)
        except Exception:
            TIMINGS.failed()
            return False

    def _timed_wait[RV](self, gen: PQGen[RV], *args: Any, **kwargs: Any) -> RV:
        begun = time.perf_counter()
        self.inside_statement += 1
        try:
            return super().wait(gen, *args, **kwargs)
        finally:
            self.inside_statement -= 1
            statement_done(None, time.perf_counter() - begun, fixed=PIPELINE_SHAPE)


# --- textfile --------------------------------------------------------------------------------------------------------


def label(value: str) -> str:
    """A label value of the text format (backslash, double quote and line feed escaped)."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _seconds(value: float) -> str:
    return f"{value:.6f}"


def prom_lines(found: Snapshot) -> list[str]:
    """The lines of the figures in `agent_hub.prom` (08-monitoring.md section 3.1)."""
    lines = [
        "# HELP agent_hub_request_duration_seconds Server-side duration of hub requests by route (to the response"
        " fully sent; stream and WebSocket to the response start).",
        "# TYPE agent_hub_request_duration_seconds histogram",
    ]
    for item in found.routes:
        named = f'method="{item.method}",route="{label(item.route)}",kind="{item.kind}"'
        for bound, count in zip((*BUCKETS, None), item.buckets, strict=True):
            le = "+Inf" if bound is None else f"{bound:g}"
            lines.append(f'agent_hub_request_duration_seconds_bucket{{{named},le="{le}"}} {count}')
        lines.append(f"agent_hub_request_duration_seconds_sum{{{named}}} {_seconds(item.seconds)}")
        lines.append(f"agent_hub_request_duration_seconds_count{{{named}}} {item.count}")
    lines += [
        "# HELP agent_hub_requests_over_budget_total Hub requests by route that took longer than the maximum of"
        " their endpoint.",
        "# TYPE agent_hub_requests_over_budget_total counter",
        *(
            f'agent_hub_requests_over_budget_total{{method="{i.method}",route="{label(i.route)}",kind="{i.kind}"}}'
            f" {i.over}"
            for i in found.routes
        ),
        "# HELP agent_hub_request_duration_seconds_max Longest hub request by route since the copy of the file before.",
        "# TYPE agent_hub_request_duration_seconds_max gauge",
        *(
            f'agent_hub_request_duration_seconds_max{{method="{i.method}",route="{label(i.route)}",kind="{i.kind}"}}'
            f" {_seconds(i.largest)}"
            for i in found.routes
        ),
        "# HELP agent_hub_request_limit_seconds The maximum response time of the endpoint of those requests.",
        "# TYPE agent_hub_request_limit_seconds gauge",
        *(
            f'agent_hub_request_limit_seconds{{method="{i.method}",route="{label(i.route)}",kind="{i.kind}"}}'
            f" {_seconds(i.limit)}"
            for i in found.routes
        ),
    ]
    statements = [(f'owner="{label(i.owner)}",statement="{i.shape.digest}"', i) for i in found.statements]
    lines += [
        "# HELP agent_hub_statements_total Database statements and transaction commands of the hub by owner and shape.",
        "# TYPE agent_hub_statements_total counter",
        *(f"agent_hub_statements_total{{{named}}} {i.count}" for named, i in statements),
        "# HELP agent_hub_statement_seconds_total Time of those statements.",
        "# TYPE agent_hub_statement_seconds_total counter",
        *(f"agent_hub_statement_seconds_total{{{named}}} {_seconds(i.seconds)}" for named, i in statements),
        "# HELP agent_hub_statements_over_budget_total Those statements that took longer than the default maximum"
        " or the higher one of their request.",
        "# TYPE agent_hub_statements_over_budget_total counter",
        *(f"agent_hub_statements_over_budget_total{{{named}}} {i.over}" for named, i in statements),
        "# HELP agent_hub_statement_duration_seconds_max Longest such statement since the copy of the file before.",
        "# TYPE agent_hub_statement_duration_seconds_max gauge",
        *(f"agent_hub_statement_duration_seconds_max{{{named}}} {_seconds(i.largest)}" for named, i in statements),
        "# HELP agent_hub_statement_limit_seconds The maximum those statements are judged by.",
        "# TYPE agent_hub_statement_limit_seconds gauge",
        *(f"agent_hub_statement_limit_seconds{{{named}}} {_seconds(i.limit)}" for named, i in statements),
        "# HELP agent_hub_statement_info The start of a statement shape's text.",
        "# TYPE agent_hub_statement_info gauge",
        *(
            f'agent_hub_statement_info{{statement="{shape.digest}",sql="{label(shape.text)}"}} 1'
            for shape in sorted({i.shape for i in found.statements}, key=lambda shape: shape.digest)
        ),
        "# HELP agent_hub_timing_failures_total Failures of the hub's duration measurement (the work went on).",
        "# TYPE agent_hub_timing_failures_total counter",
        f"agent_hub_timing_failures_total {found.failures}",
    ]
    return lines
