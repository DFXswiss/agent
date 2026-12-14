"""The duration of every hub request and of every database statement (owner rule of 2026-12-14: every API call of the
hub answers within 100 ms, server-side, per route, for every request; 08-monitoring.md section 3.1).

**Requests.** The outermost hub middleware (`agent_hub.http.headers.SecurityHeaders`) opens the clock of a request
when it arrives (`begin`) and closes it when the response is fully sent - its last body message handed to the server -
or, for a stream, a long poll and a WebSocket, when the response starts (the kind tells them apart; `KINDS`), and
otherwise when the request ends (`RequestClock.finish`). The
request pipeline names the route as the router matched it (`route_found`): the route's template
(`/v1/tasks/{task}`), never the concrete path, never a query string; a request no route serves is `UNMATCHED`, and a
method outside `METHODS` is `OTHER`. Every request then writes one line `hub.request` on the logger `LOGGER` (INFO,
enabled by the hub's log configuration, `agent_hub.cli.log_config`) and adds to the figures of its route in `TIMINGS`.
An HTTP request for which no response start was sent is written with the status `CLIENT_GONE` (499) when it ends; a
client that leaves after its request body was read is written with the status and the full duration of the answer the
hub still produced. A WebSocket is written with 101 when it is accepted, 403 when it is closed before, and 500 when its
app failed before either.

**Statements.** Timed on every connection of the hub's pool (`agent_hub.db.pool.open_pool`): `execute` and
`executemany` of a client-side cursor (`TimedCursor`, installed by `agent_hub.db.pool.configure`), from the call
until the results are transferred, and every command psycopg sends on the connection itself (`TimedConnection`, the
pool's connection class; the complete list is `COMMANDS`): `BEGIN`, `SAVEPOINT`, `RELEASE`, `COMMIT` and `ROLLBACK` of
a `transaction()` block, of `commit()`, `rollback()` and of the end of a `with connection` block - a `COMMIT` waits for
the WAL flush and runs the deferred constraints -, the `FETCH`, `MOVE` and `CLOSE` of a server-side cursor, two-phase
commit and `DEALLOCATE`. Each is added to the figures of its shape (a command by a fixed name, `command_shape`) and
of its owner (`CURRENT`); the `BEGIN` psycopg sends before a cursor's statement outside a transaction is part of that
statement's time. The owner is the request whose clock runs in the context (the worker threads of
`asyncio.to_thread` and of the routes and the tasks a request starts carry it; after its line is written it is named
`(open)` or `(late)`, `Owner.name`), or other work of the process named where it leaves the context (`attributed`,
`owned`, `owned_context`):
`job <name>` (`agent_hub.jobs.runner.JobRunner.run_once`), `signal <area>` (the one worker thread of each signal
area), `thread live_bus.listen` and `thread live_bus.send` (`agent_hub.stream.bus`), `thread pool` (the settings of a
new connection, and the `ROLLBACK` and reset of a returned one, which the pool runs in its own threads,
`agent_hub.db.pool.HubPool`), `task lifespan` (`agent_hub.app`), `task read_log` (`agent_hub.http.readlog`) and `task
live.leases` (`agent_hub.stream.service`). `UNATTRIBUTED` is a statement none of them claims: the running hub has
none. Not timed: the `DECLARE` of a server-side cursor, which runs its query on the server (the cursor sends it
itself; its `FETCH`es, which return the rows, are timed); the commands `agent-hub migrate`, `agent-hub restore` and
`agent-hub storage-reclaim`, which connect as the owner outside the pool, with everything they send (the one `COPY`
of the hub is that of `restore`); and the listening connection of the live bus. A command of the command line that
opens a pool (`agent-hub export`, `rebuild-projections`, `storage-cleanup`, `audit verify`, `billing`, `consumption`
and `ui-health`) times its statements in its own process. A statement over `BUDGET_SECONDS` writes one line
`hub.statement` (WARNING). The shape is the SQL text with every constant replaced by `?` - quoted, escape,
dollar-quoted, bit, hex, national and Unicode strings, and decimal, hex, octal, binary, exponent and underscore numbers
- and the whitespace folded, so it names placeholders as the code wrote them and never a value; a comment inside a
statement (`--`, `/* */`) is part of its shape, as static text of the code; a statement holding a constant the pattern
does not know is named by its hash alone, and a composed query (`psycopg.sql`) keeps its SQL parts and identifiers,
its literals become `?` (`shape_of`).

**Figures.** `Timings` keeps, per route (method, template, kind), the count, the count over the budget, the sum, the
largest duration of the interval and a histogram with the fixed bounds `BUCKETS` (100 ms is one of them); per
statement shape and owner the count, the count over the budget, the sum and the largest of the interval. The interval
of a written maximum begins at the copy behind the file written before (`Timings.snapshot` with `interval`, then
`Timings.written`): no duration falls between two files, also not one that ends while a file is being written, and a
failed write keeps the maximum for the next file.
They are figures of this process since its start: the hub runs as one process per database (hub-operation.md
section 1), and a counter that starts again at 0 after a restart is what Prometheus' `rate` and `increase` expect.
The job `storage.textfile` writes them into `agent_hub.prom` (`prom_lines`), read by the host's node_exporter.
They are measurement, never an answer of the API: no route reads them, and nothing of them is written to the
database. `Snapshot` is an immutable copy of them.

**Rules of the measurement.** No body, header, parameter value, path ID, query string, token or client address
reaches a line or a figure. The measurement holds none of its locks during I/O: the one lock of `Timings` guards only
the counters, and each owner's own lock only its two totals. An exception inside the measurement never reaches the
request or the statement: it is counted (`Timings.failures`, `agent_hub_timing_failures_total`) and logged once per
process.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Generator, Iterable, Iterator
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Self

import psycopg
from psycopg import sql
from psycopg.abc import Params
from starlette.types import Scope

LOGGER = "agent_hub.timing"
LOG = logging.getLogger(LOGGER)
BUDGET_SECONDS = 0.1
"""The owner's bound of an answer (100 ms) and of a statement: a duration above it counts as over the budget."""
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
"""The upper bounds (seconds) of the request histogram; a duration above the last one counts only in `+Inf`."""
UNMATCHED = "(unmatched)"
UNATTRIBUTED = "(unattributed)"
OTHER = "OTHER"
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
KINDS = ("plain", "stream", "long_poll", "websocket")
"""`plain`: timed until the response is fully sent; the others until the response starts (a WebSocket: accepted or
closed); each until the request ends when that never happens."""
CLIENT_GONE = 499
"""The status of an HTTP request for which no response start was sent: its client left while the hub read the request
body (`agent_hub.http.pipeline.ClientGone`), or the request ended without an answer. A client that leaves later is
recorded with the status and the full duration of the answer the hub still produced, which the server drops (it neither
cancels the application nor fails `send`), so 499 does not count every client that left. A WebSocket whose app failed
before it was accepted or closed is recorded with 500 (`agent_hub.http.headers.SecurityHeaders`)."""
MAX_STATEMENT_KEYS = 20_000
"""Statement figures kept at most (shape and owner); beyond, a new pair counts under the shape `OVERFLOW`."""
MAX_SHAPES = 4096
"""Statement texts whose shape is remembered; beyond, a new text is shaped again at each call."""
SQL_SHOWN = 80
"""Characters of a statement's shape shown in a log line and in `agent_hub_statement_info`."""
_LITERALS = re.compile(
    r"\$((?:[A-Za-z_][A-Za-z0-9_]*)?)\$.*?\$\1\$"  # a dollar-quoted string: $$...$$, $tag$...$tag$
    r"|(?<![A-Za-z0-9_])[Ee]'(?:[^'\\]|\\.|'')*'"  # an escape string: E'...\'...'
    r"|(?<![A-Za-z0-9_])(?:[BbXxNn]|[Uu]&)?'(?:[^']|'')*'"  # a string, also B'', X'', N'', U&''
    r"|(?<![A-Za-z0-9_.$])0[xXoObB][0-9A-Fa-f_]+\b"  # 0x1F, 0o17, 0b101
    r"|(?<![A-Za-z0-9_.$])(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\b",  # 12, 1_000, 1.5, .5, 1e5, 2.5E-3
    re.DOTALL,
)
"""The values a statement's text can hold (PostgreSQL's lexical constants); `$1` placeholders stay as written."""
_LEFTOVER = re.compile(r"'|\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
"""A quote or dollar quote left after `_LITERALS` (an unterminated or unusual constant): the shape shows no text."""
_SPACE = re.compile(r"\s+")
EMPTY_STATEMENT = "(empty statement)"
"""The shape of an empty statement: the check psycopg_pool runs on every connection it lends (`execute("")` from
psycopg_pool 3.2.2 on; 3.2.0 and 3.2.1 send `SELECT 1`, shape `SELECT ?`)."""


@dataclass(frozen=True)
class Shape:
    """The shape of a statement: a stable short hash of its text without values, and the start of that text."""

    digest: str
    text: str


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
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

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


CURRENT: ContextVar[Owner | None] = ContextVar("agent_hub_timing_owner", default=None)


@dataclass
class _Route:
    buckets: list[int]
    count: int = 0
    over: int = 0
    seconds: float = 0.0
    largest: float = 0.0
    """The longest of the interval the textfile writes next (since the copy behind the file written before)."""
    recent: float = 0.0
    """The longest since the textfile job took its last copy (`Timings.snapshot` with `interval`)."""


@dataclass
class _Statement:
    count: int = 0
    over: int = 0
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


@dataclass(frozen=True)
class StatementFigures:
    """The figures of one statement shape under one owner."""

    owner: str
    shape: Shape
    count: int
    over: int
    seconds: float
    largest: float


@dataclass(frozen=True)
class Snapshot:
    """An immutable copy of the figures (`Timings.snapshot`)."""

    routes: tuple[RouteFigures, ...]
    statements: tuple[StatementFigures, ...]
    failures: int


class Timings:
    """The figures of one hub process (module docstring)."""

    def __init__(self, max_statements: int = MAX_STATEMENT_KEYS) -> None:
        self._lock = threading.Lock()
        self._max_statements = max_statements
        self._routes: dict[tuple[str, str, str], _Route] = {}
        self._statements: dict[tuple[str, Shape], _Statement] = {}
        self.failures = 0
        self._reported = False

    def request(self, method: str, route: str, kind: str, seconds: float) -> None:
        """Add one request of the route."""
        index = bucket_index(seconds)
        with self._lock:
            found = self._routes.get((method, route, kind))
            if found is None:
                found = self._routes[(method, route, kind)] = _Route(buckets=[0] * (len(BUCKETS) + 1))
            found.buckets[index] += 1
            found.count += 1
            found.over += seconds > BUDGET_SECONDS
            found.seconds += seconds
            found.largest = max(found.largest, seconds)
            found.recent = max(found.recent, seconds)

    def statement(self, owner: str, shape: Shape, seconds: float) -> None:
        """Add one statement of the shape under the owner (`OVERFLOW` once `max_statements` pairs are kept)."""
        with self._lock:
            found = self._statements.get((owner, shape))
            if found is None:
                key = (owner, shape) if len(self._statements) < self._max_statements else (owner, OVERFLOW)
                found = self._statements.setdefault(key, _Statement())
            found.count += 1
            found.over += seconds > BUDGET_SECONDS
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
        with self._lock:
            for found in self._routes.values():
                found.largest = found.recent
            for kept in self._statements.values():
                kept.largest = kept.recent

    def snapshot(self, *, interval: bool = False) -> Snapshot:
        """An immutable copy of the figures; with `interval` (the textfile job, before it writes) the longest duration
        since this copy starts anew (`recent`, see `written`)."""
        with self._lock:
            routes = tuple(
                RouteFigures(
                    method,
                    route,
                    kind,
                    cumulative(found.buckets),
                    found.count,
                    found.over,
                    found.seconds,
                    found.largest,
                )
                for (method, route, kind), found in sorted(self._routes.items())
            )
            statements = tuple(
                StatementFigures(owner, shape, found.count, found.over, found.seconds, found.largest)
                for (owner, shape), found in sorted(self._statements.items(), key=_statement_order)
            )
            if interval:
                for item in self._routes.values():
                    item.recent = 0.0
                for each in self._statements.values():
                    each.recent = 0.0
            return Snapshot(routes, statements, self.failures)


TIMINGS = Timings()
"""The figures of this process."""


def _statement_order(item: tuple[tuple[str, Shape], _Statement]) -> tuple[str, str]:
    (owner, shape), _found = item
    return owner, shape.digest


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
        """The response starts with `status`; a stream, long poll or WebSocket is recorded now."""
        try:
            self.status = status
            if self.owner.kind != "plain":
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
        LOG.info(
            "hub.request method=%s route=%s kind=%s status=%d ms=%.1f budget=%s statements=%d db_ms=%.1f",
            owner.method,
            owner.route,
            owner.kind,
            self.status,
            seconds * 1000,
            "over" if seconds > BUDGET_SECONDS else "ok",
            owner.statements,
            owner.statement_seconds * 1000,
        )
        # what still runs in this context - an open stream or WebSocket, a task the request started - is named apart
        owner.answered = True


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
        return RequestClock(owner, begun, CURRENT.set(owner))
    except Exception:
        TIMINGS.failed()
        return _Unmeasured()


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
        TIMINGS.failed()  # the work goes on unattributed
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
    answered long ago). The task's coroutine runs unchanged (no wrapper that a cancellation before its start could
    leave unawaited); when the owner cannot be set, the copy carries none and the failure is counted."""
    if kind not in OWNER_KINDS:
        raise ValueError(f"an owner kind is one of {OWNER_KINDS}")
    context = contextvars.copy_context()
    try:
        context.run(CURRENT.set, Owner("", name, kind))
    except Exception:
        TIMINGS.failed()  # the task runs unattributed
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


def shape_of(query: object) -> Shape:
    """The shape of a statement (module docstring); a text seen before is looked up, not shaped again."""
    text = query_text(query)
    found = _SHAPES.get(text)
    if found is not None:
        return found
    folded = _SPACE.sub(" ", _LITERALS.sub("?", text)).strip() or EMPTY_STATEMENT
    digest = hashlib.blake2b(folded.encode("utf-8"), digest_size=6).hexdigest()
    # a constant the pattern did not recognise could carry a value: such a statement is named by its hash alone
    shape = Shape(digest, f"(statement {digest})" if _LEFTOVER.search(folded) else folded[:SQL_SHOWN])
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
"""Every command psycopg sends through `Connection._exec_command` (`TimedConnection`), as its source shows in both
releases at the ends of the range `pyproject.toml` admits (psycopg 3.2.0 and 3.3.10, psycopg_pool 3.2.0 and 3.3.4,
which sends none): text prefix -> the fixed name it is counted under, the first match wins.

- `BEGIN ...` (`_connection_base._start_query`, `tpc_begin`, `transaction.Transaction` entering), `COMMIT` and
  `ROLLBACK` (`commit`, `rollback`, a transaction block's end), `SAVEPOINT <name>`, `RELEASE <name>` and
  `ROLLBACK TO <name>` (a nested block);
- `PREPARE TRANSACTION <xid>`, `COMMIT PREPARED <xid>`, `ROLLBACK PREPARED <xid>` (two-phase commit);
- `DEALLOCATE <name>` and `DEALLOCATE ALL` (the prepared-statement cache);
- `FETCH FORWARD <n> FROM <name>`, `MOVE [ABSOLUTE] <n> FROM <name>`, `CLOSE <name>` and the check `SELECT 1 FROM
  pg_catalog.pg_cursors WHERE name = <name>` before closing a cursor psycopg did not declare (a server-side cursor,
  `_server_cursor_base`; its `DECLARE` is sent by the cursor itself and passes no hook).

A name, a number or an xid after the prefix never reaches a label; any other text counts as `OTHER_COMMAND`."""
OTHER_COMMAND = "OTHER COMMAND"
_COMMAND_SHAPES = {
    name: Shape(hashlib.blake2b(name.encode("ascii"), digest_size=6).hexdigest(), name)
    for name in (*dict.fromkeys(name for _, name in COMMANDS), OTHER_COMMAND)
}


def command_shape(command: object) -> Shape:
    """The shape of a command the connection sends itself (`TimedConnection`): the fixed name of its prefix in
    `COMMANDS`, else `OTHER_COMMAND` - never the savepoint, cursor, statement or transaction name that follows it."""
    text = _SPACE.sub(" ", query_text(command)).strip().upper()
    for prefix, name in COMMANDS:
        if text == prefix or text.startswith(prefix + " "):
            return _COMMAND_SHAPES[name]
    return _COMMAND_SHAPES[OTHER_COMMAND]


def statement_done(query: Any, seconds: float, *, command: bool = False) -> None:
    """Add one statement (a command of the connection itself with `command`) that took `seconds` to the figures of its
    shape and owner; never raises."""
    try:
        owner = CURRENT.get()
        name = owner.name if owner is not None else UNATTRIBUTED
        shape = command_shape(query) if command else shape_of(query)
        TIMINGS.statement(name, shape, seconds)
        if owner is not None:
            owner.add(seconds)
        if seconds > BUDGET_SECONDS:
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
        begun = time.perf_counter()
        try:
            with _inside(self.connection):
                super().execute(query, params, prepare=prepare, binary=binary)
        finally:
            statement_done(query, time.perf_counter() - begun)
        return self

    def executemany(self, query: Any, params_seq: Iterable[Params], *, returning: bool = False) -> None:
        begun = time.perf_counter()
        try:
            with _inside(self.connection):
                super().executemany(query, params_seq, returning=returning)
        finally:
            statement_done(query, time.perf_counter() - begun)


@contextlib.contextmanager
def _inside(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """A statement of a `TimedCursor` runs on `connection`: the `BEGIN` psycopg sends before it (outside a transaction)
    is part of the statement's time, not a command of its own (`TimedConnection` does not count it twice)."""
    if not isinstance(connection, TimedConnection):
        yield
        return
    connection.inside_statement += 1
    try:
        yield
    finally:
        connection.inside_statement -= 1


class TimedConnection(psycopg.Connection[Any]):
    """The connection class of the hub's pool (`agent_hub.db.pool.open_pool`): times every command psycopg sends on
    the connection itself, outside a client-side cursor (the complete list is `COMMANDS`) - `COMMIT` and `ROLLBACK`
    (`commit`, `rollback`, the end of a `with connection` block, which `pool.connection()` uses), `BEGIN`, `SAVEPOINT`,
    `RELEASE` and `ROLLBACK TO SAVEPOINT` of a `transaction()` block, the `FETCH`, `MOVE` and `CLOSE` of a server-side
    cursor, two-phase commit and `DEALLOCATE`. A `COMMIT` waits for the WAL flush and runs the deferred constraints, so
    it can take long.

    All of them go through the one generator `_exec_command` (psycopg 3.2 and 3.3, the versions `pyproject.toml`
    admits: `psycopg>=3.2`), a private hook: no public method covers the commands of a transaction block.
    `test_timing.test_every_transaction_command_passes_the_hook` fails when it stops being called. The hub uses no
    pipeline mode; in it the generator returns at once and the command is timed when it is queued."""

    inside_statement = 0
    """How many statements of a `TimedCursor` run on the connection now (psycopg lets one thread use it at a time): a
    command sent inside one - the `BEGIN` before a statement outside a transaction - is timed as part of it."""

    def _exec_command(self, command: Any, *args: Any, **kwargs: Any) -> Generator[Any, Any, Any]:
        if self.inside_statement:
            return (yield from super()._exec_command(command, *args, **kwargs))
        begun = time.perf_counter()
        try:
            return (yield from super()._exec_command(command, *args, **kwargs))
        finally:
            statement_done(command, time.perf_counter() - begun, command=True)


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
        " fully sent; stream, long poll and WebSocket to the response start).",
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
        "# HELP agent_hub_requests_over_budget_total Hub requests by route that took longer than 100 ms.",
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
    ]
    statements = [(f'owner="{label(i.owner)}",statement="{i.shape.digest}"', i) for i in found.statements]
    lines += [
        "# HELP agent_hub_statements_total Database statements and transaction commands of the hub by owner and shape.",
        "# TYPE agent_hub_statements_total counter",
        *(f"agent_hub_statements_total{{{named}}} {i.count}" for named, i in statements),
        "# HELP agent_hub_statement_seconds_total Time of those statements.",
        "# TYPE agent_hub_statement_seconds_total counter",
        *(f"agent_hub_statement_seconds_total{{{named}}} {_seconds(i.seconds)}" for named, i in statements),
        "# HELP agent_hub_statements_over_budget_total Those statements that took longer than 100 ms.",
        "# TYPE agent_hub_statements_over_budget_total counter",
        *(f"agent_hub_statements_over_budget_total{{{named}}} {i.over}" for named, i in statements),
        "# HELP agent_hub_statement_duration_seconds_max Longest such statement since the copy of the file before.",
        "# TYPE agent_hub_statement_duration_seconds_max gauge",
        *(f"agent_hub_statement_duration_seconds_max{{{named}}} {_seconds(i.largest)}" for named, i in statements),
        "# HELP agent_hub_statement_info The start of a statement shape's text (values replaced by ?).",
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
