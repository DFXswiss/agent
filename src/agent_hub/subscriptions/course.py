"""The stored course of the chart "net free" (ADR-091 section 3c as amended 2026-12-19; 03-api.md section 4.8; tables
`hub.subscription_course` and `hub.subscription_course_ask`, migration `20261219054002_subscription_course`).

The course was computed inside `GET /v1/me/subscriptions/summary` from one raw sample per subscription and step: at
200 subscriptions over 90 days 72,000 rows, whose read took 275 to 303 ms and whose computation 0.45 to 0.53 s
(violation V11 of `docs/platform/hub-call-inventory.md`). By the Priority 1 owner rule (every request and statement
within 100 ms; longer work leaves the request path and its status is shown through the Agent API) the job
`subscriptions.courses` (`agent_hub.subscriptions.jobs.courses`) computes it now, with the same rule
(`agent_hub.subscriptions.summary.course_charts`), and the route serves what it stored:

- `RANGES`: the ranges of the page's chart (`HISTORY_RANGES` of `web/src/core/subscriptions/summary.ts`), each with
  its length and step. `window(range, now)` is the span the course of a range covers at `now`: it ends with the step
  that holds now and starts one step before the range (the lead step, `leadRange` of the web), as the page read it.
  `matching(span)`: the range of a span an older client asks for (the same step, the length of the range with or
  without its lead step), else `400 request_invalid` with the pointer `/step`.
- `digest(rows)`: what the stored course depends on besides the samples - per row that counts (not `unverifiable`),
  in the order of the rows, its key, source, category, provider, verdict, the key of its name and the time of its
  newest reading - as the hex SHA-256 of their canonical JSON. A new reading of any of them, a row added, removed or
  moved into another category, a verdict that changed or another name key make it another digest.
- `status(connection, user, range, names, rows, now)`: the stored course of the caller and range with whether it is
  current: its window is the one that holds now and its digest that of the rows of this read. A read whose course is
  missing or not current asks the job for it (`ASK`, the keys of the names it sent with it), unless an ask with the
  same keys still waits; so a page that is read again while nothing changed writes nothing. A course is current from
  the read after its computation until a row of the read gets a newer reading or the step that holds now ends, so
  without new readings up to one step (5 minutes for 1, 5 and 24 hours, 30 minutes for 7 days, 2 hours for 30 days,
  6 hours for 90 days). `failed`: the computation of a newer course failed since the last one was stored (the job tries
  again after a wait, `DUE`).
- `due(connection, limit, now)`, `store(connection, ...)`, `failed(connection, ask, at)`: the asks the job has not
  handled since they were made (the ones that did not fail first, oldest first; one that failed waits `RETRY_SECONDS`,
  twice as long after each further failure, at most `RETRY_MAX_SECONDS`), the stored course with the ask marked handled
  at the time it was computed (an ask made after that time stays due; its failures are forgotten), and a failure of
  its computation; a handled ask keeps no key of a name, and an ask removed meanwhile (the account's removal) stores
  nothing.
- `empty(range, now)`: the chart an older client gets for its span while no course is stored: the steps of the window
  without a line (its tool refused an answer without a course).

The answer gives the stored course as it is (`general` and `fable` are the charts `course_charts` gave at
`computed_at`) and its status in `course {range, as_of, current, failed}`: the page shows what the database holds, with
its time, never a course of its own.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import history
from agent_hub.subscriptions.verdict import UNVERIFIABLE

Connection = psycopg.Connection[Any]
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Range:
    """A range of the page's chart: its ID, its length and its step in seconds."""

    id: str
    seconds: int
    step: int


RANGES: Mapping[str, Range] = {
    item.id: item
    for item in (
        Range("1h", 3_600, 300),
        Range("5h", 18_000, 300),
        Range("24h", 86_400, 300),
        Range("7d", 604_800, 1_800),
        Range("30d", 2_592_000, 7_200),
        Range("90d", 7_776_000, 21_600),
    )
}
"""The ranges of the chart, as the page and the agent tool name them (1, 5 and 24 hours in the samples' 5 minutes, 7,
30 and 90 days in the steps of the monitoring's rollups)."""


def by_id(value: str) -> Range:
    """The range `value` of a query; `400 request_invalid` with the pointer `/range` for another one."""
    found = RANGES.get(value)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/range"]})
    return found


def window(found: Range, now: datetime) -> history.Query:
    """The span of the course of `found` at `now` (module docstring): it ends with the step that holds now and holds
    the lead step before the range."""
    step = found.step * 1000
    until = ((now - EPOCH) // timedelta(milliseconds=1) // step + 1) * step
    end = EPOCH + timedelta(milliseconds=until)
    return history.Query(end - timedelta(seconds=found.seconds + found.step), end, found.step)


def empty(found: Range, now: datetime) -> dict[str, Any]:
    """The chart of the window of `found` at `now` without a line (module docstring): `since`, `until`, `step` and the
    start of every step, as `summary.course_charts` gives them."""
    span = window(found, now)
    steps = (span.until - span.since) // timedelta(seconds=found.step)
    return {
        "since": format_time(span.since),
        "until": format_time(span.until),
        "step": found.step,
        "x": [format_time(span.since + index * timedelta(seconds=found.step)) for index in range(steps)],
        "lines": [],
    }


def matching(span: history.Query) -> Range:
    """The range of a span of an older client (module docstring); `400 request_invalid` at `/step` for another span."""
    length = (span.until - span.since) // timedelta(seconds=1)
    for found in RANGES.values():
        if found.step == span.step and length in (found.seconds, found.seconds + found.step):
            return found
    raise HubError("request_invalid", detail={"pointers": ["/step"]})


class _Reading(Protocol):
    @property
    def at(self) -> int: ...


class _Row(Protocol):
    """What `digest` reads of a row of `agent_hub.subscriptions.summary` (`Row`)."""

    @property
    def key(self) -> str: ...
    @property
    def source(self) -> str: ...
    @property
    def category(self) -> str: ...
    @property
    def provider(self) -> str: ...
    @property
    def verdict(self) -> str: ...
    @property
    def name(self) -> str | None: ...
    @property
    def reading(self) -> _Reading | None: ...


def digest(rows: Iterable[_Row]) -> str:
    """The digest of what the course depends on besides the samples (module docstring)."""
    parts = [
        [
            row.key,
            row.source,
            row.category,
            row.provider,
            row.verdict,
            row.name,
            None if row.reading is None else row.reading.at,
        ]
        for row in rows
        if row.verdict != UNVERIFIABLE
    ]
    text = json.dumps(parts, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Stored:
    """A course the job stored: its window, its time, the digest of its rows and the chart of each variant."""

    since: datetime
    until: datetime
    step: int
    computed_at: datetime
    rows_digest: str
    general: dict[str, Any]
    fable: dict[str, Any]


@dataclass(frozen=True)
class Status:
    """The course of a read: its range, the stored course (None: none yet) and whether it is current."""

    range: Range
    stored: Stored | None
    current: bool
    failed: bool = False
    """The computation of a newer course failed since the last course was stored; the job tries again after a wait
    (`DUE`)."""

    def answer(self) -> dict[str, Any]:
        """`course` of the answer: the range, the time of the stored course (null: none yet), whether it is current and
        whether the computation of a newer one failed."""
        return {
            "range": self.range.id,
            "as_of": None if self.stored is None else format_time(self.stored.computed_at),
            "current": self.current,
            "failed": self.failed,
        }


READ = (
    "SELECT c.since, c.until, c.step, c.computed_at, c.rows_digest, c.general, c.fable, a.names, a.asked_at,"
    " a.handled_at, a.failures FROM (SELECT %(user)s::uuid AS user_id, %(range)s::text AS range_id) k"
    " LEFT JOIN hub.subscription_course c ON c.user_id = k.user_id AND c.range_id = k.range_id"
    " LEFT JOIN hub.subscription_course_ask a ON a.user_id = k.user_id AND a.range_id = k.range_id"
)
"""The stored course of a user and range and the newest ask for it, through both primary keys."""
NO_FLUSH = "(SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
"""`synchronous_commit` off for the transaction of the statement only (as `agent_hub.http.nonces.INSERT`): its commit
does not wait until PostgreSQL has flushed it to the disk (a commit of the route that waited for a flush took 284 ms on
a work VM while the disk was busy). An ask and a stored course are passing and derived: a crash of the database within
the next flush of the log writer (at most three times `wal_writer_delay`) forgets them, and the next read asks again
and the job computes again; nothing else is lost."""
ASK = (
    "INSERT INTO hub.subscription_course_ask (user_id, range_id, names, asked_at) SELECT %(user)s, %(range)s,"
    f" %(names)s, %(at)s FROM {NO_FLUSH} ON CONFLICT (user_id, range_id) DO UPDATE SET names = EXCLUDED.names,"
    " asked_at = EXCLUDED.asked_at, handled_at = NULL"
)
"""A read asks the job for the course of its range with the keys of the names it sent; the ask is due whatever time the
job stored a course at meanwhile (a course stored after the read began, which the read did not find current, handles no
later ask). Its failures stay: it keeps its wait. The read's transaction writes nothing else, and its commit waits for
no flush (`NO_FLUSH`)."""
RETRY_SECONDS = 60
"""The wait of an ask after its first failure; it doubles with every further failure up to `RETRY_MAX_SECONDS`."""
RETRY_MAX_SECONDS = 3600
DOUBLINGS = 7
"""The failures whose waits still double: `RETRY_SECONDS` times 2 to the 6th is past `RETRY_MAX_SECONDS`, so a count of
failures beyond it changes no wait and the power never grows with it (any count of failures gives a finite wait)."""
DUE = (
    "SELECT a.user_id, a.range_id, a.names FROM hub.subscription_course_ask a"
    " WHERE (a.handled_at IS NULL OR a.handled_at < a.asked_at)"
    " AND (a.failed_at IS NULL OR a.failed_at <= %(now)s"
    " - make_interval(secs => least(%(retry)s * power(2, least(a.failures, %(doublings)s) - 1), %(retry_max)s)))"
    " ORDER BY a.failures, a.asked_at LIMIT %(limit)s"
)
"""The asks not handled since they were made, from the partial index `subscription_course_ask_due`: the ones that did
not fail first, oldest first; one that failed only once its wait since the failure has passed."""
FAILED = (
    "UPDATE hub.subscription_course_ask a SET failed_at = %(at)s, failures = a.failures + 1"
    f" FROM {NO_FLUSH} WHERE a.user_id = %(user)s AND a.range_id = %(range)s"
)
"""The computation of the ask failed at `at`: it waits longer before the next try (`DUE`)."""
STORE = (
    "INSERT INTO hub.subscription_course (user_id, range_id, since, until, step, computed_at, rows_digest, general,"
    " fable) SELECT a.user_id, a.range_id, %(since)s, %(until)s, %(step)s, %(at)s, %(digest)s, %(general)s, %(fable)s"
    f" FROM hub.subscription_course_ask a, {NO_FLUSH} WHERE a.user_id = %(user)s AND a.range_id = %(range)s"
    " ON CONFLICT (user_id, range_id) DO UPDATE SET since = EXCLUDED.since, until = EXCLUDED.until,"
    " step = EXCLUDED.step, computed_at = EXCLUDED.computed_at, rows_digest = EXCLUDED.rows_digest,"
    " general = EXCLUDED.general, fable = EXCLUDED.fable"
)
"""The course the job computed replaces the stored one of the user and range - only while the ask is there: an account
removed while the job computed its course (`agent_hub.auth.jobs.USER_ROWS`, which removes the asks too) gets no row.
Its transaction (with `HANDLED`) waits for no flush (`NO_FLUSH`)."""
HANDLED = (
    "UPDATE hub.subscription_course_ask SET handled_at = %(at)s, failed_at = NULL, failures = 0,"
    " names = CASE WHEN asked_at <= %(at)s THEN '{}'::jsonb ELSE names END"
    " WHERE user_id = %(user)s AND range_id = %(range)s"
)
"""The ask is handled at the time of the course: one made after that time stays due (`DUE`) with its keys of the names;
a handled ask keeps no key of a name (the keys stay sealed, ADR-091 section 3e: the hub keeps them only while it needs
them for the job)."""


def status(
    connection: Connection, user: UUID, found: Range, *, names: Mapping[str, str], rows: Iterable[_Row], now: datetime
) -> Status:
    """The stored course of `user` and `found` and whether it is current; a read whose course is not current asks the
    job for it (module docstring)."""
    # the left joins give exactly one row
    [row] = connection.execute(READ, {"user": user, "range": found.id}).fetchall()
    since, until, step, computed_at, rows_digest, general, fable, asked_names, asked_at, handled_at, failures = row
    stored = (
        None
        if since is None
        else Stored(since, until, int(step), computed_at, str(rows_digest), dict(general), dict(fable))
    )
    current = stored is not None and stored.until == window(found, now).until and stored.rows_digest == digest(rows)
    waiting = asked_at is not None and (handled_at is None or handled_at < asked_at) and asked_names == dict(names)
    if not current and not waiting:
        connection.execute(ASK, {"user": user, "range": found.id, "names": Jsonb(dict(names)), "at": now})
    # the failures are counted since the last course and kept by a new ask (`FAILED`, `HANDLED`)
    return Status(found, stored, current, failed=not current and bool(failures))


@dataclass(frozen=True)
class Ask:
    """An ask the job has not handled since it was made."""

    user: UUID
    range: Range
    names: dict[str, str]


def due(connection: Connection, limit: int, now: datetime) -> list[Ask]:
    """The asks the job has not handled since they were made at `now` (`DUE`), at most `limit`."""
    params = {
        "limit": limit,
        "now": now,
        "retry": RETRY_SECONDS,
        "retry_max": RETRY_MAX_SECONDS,
        "doublings": DOUBLINGS,
    }
    return [
        Ask(UUID(str(user)), RANGES[str(range_id)], {str(key): str(value) for key, value in dict(names).items()})
        for user, range_id, names in connection.execute(DUE, params)
    ]


def failed(connection: Connection, ask: Ask, at: datetime) -> None:
    """The computation of `ask` failed at `at` (`FAILED`)."""
    connection.execute(FAILED, {"user": ask.user, "range": ask.range.id, "at": at})


def store(
    connection: Connection,
    ask: Ask,
    span: history.Query,
    *,
    computed_at: datetime,
    rows_digest: str,
    charts: Mapping[bool, dict[str, Any]],
) -> None:
    """Store the course the job computed for `ask` and mark the ask handled at `computed_at` (module docstring)."""
    params = {
        "user": ask.user,
        "range": ask.range.id,
        "since": span.since,
        "until": span.until,
        "step": span.step,
        "at": computed_at,
        "digest": rows_digest,
        "general": Jsonb(charts[False]),
        "fable": Jsonb(charts[True]),
    }
    connection.execute(STORE, params)
    connection.execute(HANDLED, params)
