"""The stored course of the chart "net free" (ADR-091 section 3c as amended 2026-12-19; 03-api.md section 4.8; tables
`hub.subscription_course` and `hub.subscription_course_failure`, migration `20261219054002_subscription_course`).

The course was computed inside `GET /v1/me/subscriptions/summary` from one raw sample per subscription and step: at
200 subscriptions over 90 days 72,000 rows, whose read took 275 to 303 ms and whose computation 0.45 to 0.53 s
(violation V11 of `docs/platform/hub-call-inventory.md`). By the Priority 1 owner rule (every request and statement
within 100 ms; longer work leaves the request path and its status is shown through the Agent API) the job
`subscriptions.courses` (`agent_hub.subscriptions.jobs.courses`) computes it now, with the same rule
(`agent_hub.subscriptions.summary.course_charts`), and the route only reads what it stored - it writes nothing:

- `RANGES`: the ranges of the page's chart (`HISTORY_RANGES` of `web/src/core/subscriptions/summary.ts`), each with
  its length and step. `window(range, now)` is the span the course of a range covers at `now`: it ends with the step
  that holds now and starts one step before the range (the lead step, `leadRange` of the web), as the page read it.
  `matching(span)`: the range of a span an older client asks for (the same step, the length of the range with or
  without its lead step), else `400 request_invalid` with the pointer `/step`.
- `digest(rows)`: what the stored course depends on besides the samples - per row that counts (not `unverifiable`),
  in the order of the rows, its key, source, category, provider, verdict and the time of its newest reading - as the
  hex SHA-256 of their canonical JSON. A new reading of any of them, a row added, removed or moved into another
  category or a verdict that changed make it another digest. The rows are those without the keys of the sealed names
  (`summary.rows_of`): the course of a read that sends keys is built from the stored parts (`fold`).
- `status(connection, user, range, rows, now, parts)`: the stored course of the caller and range (one read through
  both primary keys) with whether it is current - its window is the one that holds now and its digest that of the rows
  of this read - and whether the job's computation of a newer one failed since it was stored. A course is current from
  its computation until a row of the read gets a newer reading or the step that holds now ends.
- The job (`agent_hub.subscriptions.jobs.courses`) keeps the course of every user who read the page lately
  (`READERS`: the rows of the read log, `agent_hub.http.readlog`, which the request writes anyway): per range one is
  due (`due`) when none is stored, when its window no longer holds now, or when the digest of the user's rows changed
  and it is at least `REFRESH_SECONDS` old; one whose computation failed waits `RETRY_SECONDS` after its first failure,
  twice as long after each further one, at most `RETRY_MAX_SECONDS` (`waited`). `store` replaces the stored course in
  one short transaction and sets the failures back to 0; `failed` counts a failure. Every commit is a normal, durable
  one. So a page's first read finds no course yet (`as_of` null), and the job's next pass (at most `COURSE_SECONDS` of
  the job later) computes every range of the reader.
- Parts (`Parts`, `pack`, `unpack`, `fold`): for a user shown token files the job stores beside the chart, per row of
  the course and per token file of its samples (by the key of its label, `summary.name_key`), each step's figure of
  both variants, whether it was measured fresh in the step and whether it has a sample at all. A read whose keys of the
  sealed names fold a token file into the record of its name (ADR-091 section 3e, `summary.subscription_rows`) builds
  its own chart from them: the file's row leaves, and the record takes the file's measurement in every step it has no
  sample of its own - the rule of `summary.sources` -, each line's mean summed in the order of the rows as
  `course_charts` sums it. The keys of the names reach the hub only with the read and are never stored.
- `empty(range, now)`: the chart an older client gets for its span while no course is stored: the steps of the window
  without a line (its tool refused an answer without a course).

The answer gives the stored course as it is (`general` and `fable` are the charts the job computed at `computed_at`,
or their fold) and its status in `course {range, as_of, current, failed}`: the page shows what the database holds, with
its time, never a course of its own.
"""

from __future__ import annotations

import hashlib
import json
import sys
import zlib
from array import array
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isnan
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
    def reading(self) -> _Reading | None: ...


def digest(rows: Iterable[_Row]) -> str:
    """The digest of what the course depends on besides the samples (module docstring)."""
    parts = [
        [row.key, row.source, row.category, row.provider, row.verdict, None if row.reading is None else row.reading.at]
        for row in rows
        if row.verdict != UNVERIFIABLE
    ]
    text = json.dumps(parts, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode()).hexdigest()


# --- the parts of a course with token files ---

RECORD, FILE, OTHER = "record", "file", "other"
"""What a row of the parts is to a fold: a subscription record (by its ID, `ref`), a token file (by the key of its
label) or another row (a subscription of another owner, a login of the second agent program)."""
FRESH, SAMPLED = 1, 2
"""The bits of a flag of the parts: measured fresh in the step (`summary.fresh`, never in a step that starts after the
computation), and with a sample at all before the step's end (`summary.Source.before`)."""
NONE = float("nan")
"""A figure of the parts that is none (`summary._Figures.at` gave None): no figure is NaN."""


@dataclass(frozen=True)
class PartRow:
    """A row of the parts: its kind (`RECORD`, `FILE`, `OTHER`), its reference (the record's ID, the key of the token
    file's label, None) and its line."""

    kind: str
    ref: str | None
    category: str
    provider: str


@dataclass(frozen=True)
class Parts:
    """Per row of the course (the rows that verify, in their order) and per token file of its samples (`labels`, the
    keys of their labels in the order of the samples) each step's figure of both variants (`values`, step after step,
    every row then every file; `NONE` for none) and flag (`flags`, `FRESH`, `SAMPLED`)."""

    rows: tuple[PartRow, ...]
    labels: tuple[str, ...]
    steps: int
    values: Mapping[bool, array[float]]
    flags: bytes

    @property
    def width(self) -> int:
        return len(self.rows) + len(self.labels)


def pack(parts: Parts) -> bytes:
    """The parts as stored in `subscription_course.parts`: a JSON head (the rows, the labels, the steps), then the
    figures of the switch "Fable" off and on (little-endian doubles) and the flags, compressed."""
    head = json.dumps(
        {
            "rows": [[row.kind, row.ref, row.category, row.provider] for row in parts.rows],
            "labels": list(parts.labels),
            "steps": parts.steps,
        },
        separators=(",", ":"),
    ).encode()
    body = bytearray(len(head).to_bytes(4, "little"))
    body += head
    for fable in (False, True):
        values = array("d", parts.values[fable])
        if values.itemsize != 8 or len(values) != parts.steps * parts.width:
            raise ValueError("parts: the figures do not fit the rows and steps")
        body += _little(values).tobytes()
    if len(parts.flags) != parts.steps * parts.width:
        raise ValueError("parts: the flags do not fit the rows and steps")
    body += parts.flags
    return zlib.compress(bytes(body), 1)


def _little(values: array[float]) -> array[float]:
    """The doubles in little-endian order (as stored), whatever the host's order."""
    if sys.byteorder == "big":
        values = array("d", values)
        values.byteswap()
    return values


def unpack(data: bytes) -> Parts:
    """The parts `pack` stored."""
    body = zlib.decompress(data)
    size = int.from_bytes(body[:4], "little")
    head = json.loads(body[4 : 4 + size])
    rows = tuple(
        PartRow(str(kind), None if ref is None else str(ref), str(category), str(provider))
        for kind, ref, category, provider in head["rows"]
    )
    labels = tuple(str(label) for label in head["labels"])
    steps = int(head["steps"])
    width = len(rows) + len(labels)
    at = 4 + size
    values: dict[bool, array[float]] = {}
    for fable in (False, True):
        found = array("d")
        found.frombytes(body[at : at + 8 * steps * width])
        values[fable] = _little(found)
        at += 8 * steps * width
    flags = bytes(body[at : at + steps * width])
    if len(flags) != steps * width or len(values[True]) != steps * width:
        raise ValueError("parts: stored parts are cut short")
    return Parts(rows, labels, steps, values, flags)


def lines_of(rows: Iterable[PartRow], categories: Sequence[str]) -> list[tuple[str, str]]:
    """The lines of `rows` in the order of `summary.lines_of`: by category in the order of `categories`, then by
    provider."""
    found = {(row.category, row.provider) for row in rows}
    return [
        (category, provider)
        for category in categories
        for provider in sorted(provider for kind, provider in found if kind == category)
    ]


def fold(
    parts: Parts, names: Mapping[str, str], chart: Mapping[str, Any], categories: Sequence[str]
) -> dict[bool, dict[str, Any]] | None:
    """The chart of both variants with the keys of the sealed names `names` (record ID to key; module docstring), or
    None when they fold nothing (the stored chart is that of the read). `chart` gives the steps (`since`, `until`,
    `step`, `x`)."""
    named = {
        index: names[row.ref]
        for index, row in enumerate(parts.rows)
        if row.kind == RECORD and row.ref is not None and row.ref in names
    }
    keys = set(named.values())
    first: dict[str, int] = {}
    for index, label in enumerate(parts.labels):
        first.setdefault(label, len(parts.rows) + index)
    kept: list[int] = []
    takes: dict[int, int] = {}
    for index, row in enumerate(parts.rows):
        if row.kind == FILE and row.ref in keys:
            continue
        kept.append(index)
        if index in named and named[index] in first:
            takes[index] = first[named[index]]
    if len(kept) == len(parts.rows) and not takes:
        return None
    return combine(parts, kept, takes, chart, categories)


def combine(
    parts: Parts, kept: Sequence[int], takes: Mapping[int, int], chart: Mapping[str, Any], categories: Sequence[str]
) -> dict[bool, dict[str, Any]]:
    """Per line and step the mean of the figures of the rows `kept` (`summary.course_charts`): a line has a value in a
    step only while one of its rows was measured fresh, and a record of `takes` takes the measurement of its token file
    in each step it has no sample of its own."""
    lines = lines_of((parts.rows[index] for index in kept), categories)
    members: dict[tuple[str, str], list[int]] = {line: [] for line in lines}
    for index in kept:
        row = parts.rows[index]
        members[(row.category, row.provider)].append(index)
    width = parts.width
    made: dict[bool, list[list[float | None]]] = {fable: [[] for _ in lines] for fable in (False, True)}
    for step in range(parts.steps):
        base = step * width
        flags = list(parts.flags[base : base + width])
        columns = {fable: parts.values[fable][base : base + width].tolist() for fable in (False, True)}
        for index, label in takes.items():
            if not flags[index] & SAMPLED:
                flags[index] = flags[label]
                for column in columns.values():
                    column[index] = column[label]
        for position, line in enumerate(lines):
            group = members[line]
            measuring = any(flags[index] & FRESH for index in group)
            for fable, column in columns.items():
                if not measuring:
                    made[fable][position].append(None)
                    continue
                counted = [value for value in (column[index] for index in group) if not isnan(value)]
                made[fable][position].append(sum(counted) / len(counted) if counted else None)
    return {
        fable: {
            "since": chart["since"],
            "until": chart["until"],
            "step": chart["step"],
            "x": list(chart["x"]),
            "lines": [
                {"category": line[0], "provider": line[1], "values": values[index]} for index, line in enumerate(lines)
            ],
        }
        for fable, values in made.items()
    }


# --- the stored course ---


@dataclass(frozen=True)
class Stored:
    """A course the job stored: its window, its time, the digest of its rows, the chart of each variant and its parts
    (None: without token files, or not read)."""

    since: datetime
    until: datetime
    step: int
    computed_at: datetime
    rows_digest: str
    general: dict[str, Any]
    fable: dict[str, Any]
    parts: bytes | None = None


@dataclass(frozen=True)
class Status:
    """The course of a read: its range, the stored course (None: none yet) and whether it is current."""

    range: Range
    stored: Stored | None
    current: bool
    failed: bool = False
    """The job's computation of a newer course failed since the last course was stored; the job tries again after a
    wait (`waited`)."""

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
    "SELECT c.since, c.until, c.step, c.computed_at, c.rows_digest, c.general, c.fable,"
    " CASE WHEN %(parts)s THEN c.parts END, f.failures"
    " FROM (SELECT %(user)s::uuid AS user_id, %(range)s::text AS range_id) k"
    " LEFT JOIN hub.subscription_course c ON c.user_id = k.user_id AND c.range_id = k.range_id"
    " LEFT JOIN hub.subscription_course_failure f ON f.user_id = k.user_id AND f.range_id = k.range_id"
)
"""The stored course of a user and range - its parts only for a read that sends keys of names (`fold`) - and the
failures of the job since, through both primary keys. The route writes nothing."""


def status(
    connection: Connection, user: UUID, found: Range, *, rows: Iterable[_Row], now: datetime, parts: bool = False
) -> Status:
    """The stored course of `user` and `found`, whether it is current and whether a newer one failed (module
    docstring); with `parts` also its parts."""
    # the left joins give exactly one row
    [row] = connection.execute(READ, {"user": user, "range": found.id, "parts": parts}).fetchall()
    since, until, step, computed_at, rows_digest, general, fable, stored_parts, failures = row
    stored = (
        None
        if since is None
        else Stored(
            since,
            until,
            int(step),
            computed_at,
            str(rows_digest),
            dict(general),
            dict(fable),
            None if stored_parts is None else bytes(stored_parts),
        )
    )
    current = stored is not None and stored.until == window(found, now).until and stored.rows_digest == digest(rows)
    return Status(found, stored, current, failed=bool(failures))


# --- the job ---

READ_SECONDS = 900
"""How long after a read of the page the job keeps the reader's course: a page reads its figures every minute while it
is open, and the read log writes a row of a reader at least every 5 minutes (`agent_hub.http.readlog`)."""
REFRESH_SECONDS = 300
"""A course whose rows changed (another digest) is computed again once it is this old: as often as the samples are
taken (`history.SAMPLE_SECONDS`)."""
RETRY_SECONDS = 60
"""The wait after the first failure of a course; it doubles with every further failure up to `RETRY_MAX_SECONDS`."""
RETRY_MAX_SECONDS = 3600
DOUBLINGS = 7
"""The failures whose waits still double: `RETRY_SECONDS` times 2 to the 6th is past `RETRY_MAX_SECONDS`, so a count of
failures beyond it changes no wait and the power never grows with it."""
READERS = (
    "SELECT DISTINCT r.actor_id FROM hub.audit r"
    " WHERE r.action = 'read.me.subscriptions.summary' AND r.result = 'ok' AND r.at >= %(since)s"
    " AND r.actor_id IS NOT NULL"
)
"""The users who read the page since `since`, from the partial index `audit_summary_reads` (migration
`20261219054003_audit_summary_reads`): the read log writes at most one row per reader and query in 5 minutes, so the
statement reads a few rows per reader."""
KEPT = (
    "SELECT c.user_id, c.range_id, c.until, c.computed_at, c.rows_digest FROM hub.subscription_course c"
    " WHERE c.user_id = ANY(%(users)s)"
)
"""What the job needs of the stored courses of the readers to decide which are due, without their charts."""
FAILURES = (
    "SELECT f.user_id, f.range_id, f.failed_at, f.failures FROM hub.subscription_course_failure f"
    " WHERE f.user_id = ANY(%(users)s) AND f.failures > 0"
)
STORE = (
    "INSERT INTO hub.subscription_course (user_id, range_id, since, until, step, computed_at, rows_digest, general,"
    " fable, parts) SELECT p.id, %(range)s, %(since)s, %(until)s, %(step)s, %(at)s, %(digest)s, %(general)s, %(fable)s,"
    " %(parts)s FROM hub.principal p WHERE p.id = %(user)s AND p.kind = 'user'"
    " ON CONFLICT (user_id, range_id) DO UPDATE SET since = EXCLUDED.since, until = EXCLUDED.until,"
    " step = EXCLUDED.step, computed_at = EXCLUDED.computed_at, rows_digest = EXCLUDED.rows_digest,"
    " general = EXCLUDED.general, fable = EXCLUDED.fable, parts = EXCLUDED.parts"
)
"""The course the job computed replaces the stored one of the user and range - only while the user is there: an
account removed while the job computed (`agent_hub.auth.jobs.USER_ROWS`) gets no row, and the key to its principal
deletes one stored meanwhile."""
CLEARED = (
    "UPDATE hub.subscription_course_failure SET failures = 0 WHERE user_id = %(user)s AND range_id = %(range)s"
    " AND failures > 0"
)
"""A course stored sets the failures back to 0."""
FAILED = (
    "INSERT INTO hub.subscription_course_failure (user_id, range_id, failed_at, failures)"
    " SELECT p.id, %(range)s, %(at)s, 1 FROM hub.principal p WHERE p.id = %(user)s AND p.kind = 'user'"
    " ON CONFLICT (user_id, range_id) DO UPDATE SET failed_at = EXCLUDED.failed_at,"
    " failures = hub.subscription_course_failure.failures + 1"
)
"""The computation of the course of a user and range failed at `at`: it waits longer before the next try."""


@dataclass(frozen=True)
class Kept:
    """What the job knows of a stored course: its end, its time and its digest."""

    until: datetime
    computed_at: datetime
    rows_digest: str


@dataclass(frozen=True)
class Failure:
    failed_at: datetime
    failures: int


@dataclass(frozen=True)
class Reader:
    """A user who read the page lately with the stored courses and the failures per range."""

    user: UUID
    kept: Mapping[str, Kept]
    failures: Mapping[str, Failure]


def readers(connection: Connection, now: datetime) -> list[Reader]:
    """The users who read the page in the last `READ_SECONDS`, each with what is stored of their courses (the job
    orders them, `jobs.courses`)."""
    users = [
        UUID(str(user)) for (user,) in connection.execute(READERS, {"since": now - timedelta(seconds=READ_SECONDS)})
    ]
    if not users:
        return []
    kept: dict[UUID, dict[str, Kept]] = {user: {} for user in users}
    for user, range_id, until, computed_at, rows_digest in connection.execute(KEPT, {"users": users}):
        kept[UUID(str(user))][str(range_id)] = Kept(until, computed_at, str(rows_digest))
    failures: dict[UUID, dict[str, Failure]] = {user: {} for user in users}
    for user, range_id, failed_at, count in connection.execute(FAILURES, {"users": users}):
        failures[UUID(str(user))][str(range_id)] = Failure(failed_at, int(count))
    return [Reader(user, kept[user], failures[user]) for user in users]


def waited(failure: Failure | None, now: datetime) -> bool:
    """Whether a course may be tried again at `now` after its failures (module docstring)."""
    if failure is None or failure.failures <= 0:
        return True
    wait = min(RETRY_SECONDS * 2 ** (min(failure.failures, DOUBLINGS) - 1), RETRY_MAX_SECONDS)
    return failure.failed_at <= now - timedelta(seconds=wait)


def due(reader: Reader, rows_digest: str | None, now: datetime) -> list[Range]:
    """The ranges of `reader` whose course is due at `now` (module docstring); `rows_digest` is the digest of the
    reader's rows now (None: not read yet - then only the ranges due without it)."""
    found = []
    for item in RANGES.values():
        if not waited(reader.failures.get(item.id), now):
            continue
        kept = reader.kept.get(item.id)
        moved = kept is None or kept.until != window(item, now).until
        changed = (
            kept is not None
            and rows_digest is not None
            and kept.rows_digest != rows_digest
            and kept.computed_at <= now - timedelta(seconds=REFRESH_SECONDS)
        )
        if moved or changed:
            found.append(item)
    return found


def stale(reader: Reader, now: datetime) -> bool:
    """Whether a range of `reader` may be due by its digest (a course at least `REFRESH_SECONDS` old): only then the
    job reads the reader's rows for the digest."""
    return any(
        kept.computed_at <= now - timedelta(seconds=REFRESH_SECONDS)
        for range_id, kept in reader.kept.items()
        if waited(reader.failures.get(range_id), now)
    )


def store(
    connection: Connection,
    user: UUID,
    found: Range,
    span: history.Query,
    *,
    computed_at: datetime,
    rows_digest: str,
    charts: Mapping[bool, dict[str, Any]],
    parts: Parts | None,
) -> None:
    """Store the course the job computed for `user` and `found` and set its failures back to 0 (module docstring)."""
    params = {
        "user": user,
        "range": found.id,
        "since": span.since,
        "until": span.until,
        "step": span.step,
        "at": computed_at,
        "digest": rows_digest,
        "general": Jsonb(charts[False]),
        "fable": Jsonb(charts[True]),
        "parts": None if parts is None else pack(parts),
    }
    connection.execute(STORE, params)
    connection.execute(CLEARED, params)


def failed(connection: Connection, user: UUID, found: Range, at: datetime) -> None:
    """The computation of the course of `user` and `found` failed at `at` (`FAILED`)."""
    connection.execute(FAILED, {"user": user, "range": found.id, "at": at})
