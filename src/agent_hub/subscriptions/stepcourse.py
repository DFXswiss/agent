"""The course of "net free" read from prepared rows only (ADR-2721, ADR-091 section 3c, ADR-1191).

`GET /v1/me/subscriptions/summary` with a span shows per line (category and provider) and step the mean figure of its
rows at the step's end - now for the step that holds now -, each row with the newest sample that counts for it before
that end. The request reads no sample and computes no figure from one: `agent_hub.subscriptions.steps` writes both
sources of a value in the transaction that keeps the sample (the job `subscriptions.fill_steps` for the samples kept
before), and every value of the course has exactly one of them:

- a step that ends after the newest sample of a subscription, the one that holds now included: the figure that newest
  sample gives at the step's time (`steps.stretches`: `hub.subscription_newest` per record and owner,
  `hub.operator_newest` per device, token file and whether the sample read it);
- every step before it: its step row, an element of the packed row of its subscription and length
  (`hub.subscription_course`, `hub.operator_course`; ADR-3046).

Which samples count for a row:

- an own record (and the own login of the second agent program): the caller's samples as its owner. A former owner's
  samples count for no step of it, whatever the span: a step before the caller's first sample is null;
- a subscription of another owner (`shared`): the samples of all its owners, per step the newest of them - of the
  owners' step rows and newest samples before the step's end, so a change of owner leaves no gap;
- a token file: the samples of the devices whose current snapshot lists it, in every granted organization, per step the
  newest read one, else the newest one never read;
- a record named like a token file takes the file's where it has no sample of its own before the step's end.

A sample that arrives late writes the steps it is the newest sample before (`steps.write_record`), and the newest row
only when no later one is stored; the next request reads both.

The tables keep four step lengths, each for its range (`steps.KEPT`). `held` gives the span the hub answers for the one
asked for: of the lengths that keep its start the longest one no longer than the step asked for, else the shortest; its
start and end on that length's grid, outwards. A span on the grid of a kept length - every one of the web and the agent
tool - is answered as asked; the answer names its `since`, `until` and `step`. A start before every kept step is
answered in the longest length, null before its first step.

A sample after a stretch without samples longer than `steps.LIVE` steps writes in the request only the steps near it,
and the job `subscriptions.fill_gaps` writes the rest within seconds (`steps.fill_gap`, every `jobs.GAP_SECONDS`).
Until then such a step has no step row and no figure, and after a late sample a step beyond the ones near it keeps the
row of the older sample; the read does not wait for the job, and the course is complete again once its pass is done.

The reads (`read`, in the transaction of the answer): one statement per table for the rows of every subscription of one
page of the course (`agent_hub.subscriptions.coursepages`, ADR-2469) - the step rows from one packed row per
subscription and owner (device and token file) of the span's length, the newest rows, both by the primary key, so a
cold page reads a few blocks per subscription instead of hundreds of index entries (ADR-3046). The rows come as arrays
per subscription, so the computation outside the transaction (`Sums`) takes per line and step the mean of the figures
in the order of the rows. While the backfill of the samples kept before the tables runs, a step may still miss its row:
`Read.prepared` is false then, and the answer says so (`history_page.prepared`).
"""

from __future__ import annotations

import math
import sys
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import history, steps, summary

Connection = psycopg.Connection[Any]

FRESH = "d.at >= d.ts + %(fresh)s::interval"
"""Whether the sample is a fresh measurement at the step's end: in the step or at most
`summary.STALE_MS` old at its end - `at >= ts` or
`ts + step - at <= stale`, one comparison with the offset `min(0, step - stale)` (`_params`)."""
FILE_FRESH = f"(d.read AND {FRESH})"
"""The same of a token file's sample, which measures only when it was read."""
ARRAYS = (
    "count(*) AS n, min(d.ts) AS low, max(d.ts) AS high, array_agg(d.ts ORDER BY d.ts) AS ts,"
    " array_agg(d.at ORDER BY d.ts) AS ats, array_agg(d.general ORDER BY d.ts) AS general,"
    " array_agg(d.fable ORDER BY d.ts) AS fable, array_agg({fresh} ORDER BY d.ts) AS fresh"
)
"""The rows of one subscription in the order of the steps (the order the key gives them in)."""
GAPLESS = "r.high - r.low = make_interval(secs => %(step)s * (r.n - 1))"
"""The rows hold every step from their first to their last."""
UNPACKED = (
    " CROSS JOIN LATERAL (SELECT s.since + make_interval(secs => s.step * (e.k - 1)) AS ts, e.at,{read} e.general,"
    " e.fable FROM unnest(s.at,{array} s.general, s.fable) WITH ORDINALITY AS e(at,{alias} general, fable, k)"
    " WHERE e.at IS NOT NULL) u"
)
"""The step rows of a packed row (migration 20261226203500_subscription_course): its elements that hold a value, each
with the start of its step."""
RECORD_ROWS = (
    f"SELECT m.i, r.n, r.low, r.ats[r.n], CASE WHEN m.times OR NOT {GAPLESS} THEN r.ts END,"
    f" CASE WHEN m.times OR NOT {GAPLESS} THEN r.ats END, r.general, r.fable, r.fresh"
    " FROM unnest(%(ids)s::uuid[], %(owners)s::uuid[], %(times)s::boolean[]) WITH ORDINALITY AS m(id, owner, times, i)"
    f" CROSS JOIN LATERAL (SELECT {ARRAYS.format(fresh=FRESH)}"
    " FROM (SELECT DISTINCT ON (u.ts) u.ts, u.at, u.general, u.fable FROM hub.subscription_course s"
    + UNPACKED.format(read="", array="", alias="")
    + " WHERE s.credential_id = m.id AND s.step = %(step)s AND u.ts >= %(since)s AND u.ts < %(until)s"
    " AND (m.owner IS NULL OR s.owner_id = m.owner) ORDER BY u.ts, u.at DESC) d) r WHERE r.n > 0"
)
"""Per record (`ids`) the rows of the span's steps of its owner `owners` (null: of every owner, the newest of them per
step): the packed rows of the record and the span's length by the primary key, one per owner (at most `steps.KEPT`
steps of one length, 362 elements each; ADR-3046), unpacked in the statement. It sends per record the count, the first
step, the time of the last row's sample and the figures and freshness of every row in the order of the steps; the steps
and sample times of every row only where the computation needs them (`times`: a record with the newest samples of
several owners) or the rows leave a gap. Sent in binary (`read`): the figures of 200 subscriptions over 361 steps as
text took the server and the client more than the read itself. Never prepared (`prepare=False`, as
`agent_hub.prflow.view.read`): psycopg sends it unnamed, which PostgreSQL always plans with the values of the request
(docs/platform/hub-call-inventory/F-PR2469.md)."""
FILE_ROWS = (
    "SELECT m.i, r.n, r.low, r.ats[r.n], r.ts, r.ats, r.general, r.fable, r.fresh, r.read"
    " FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) WITH ORDINALITY AS m(device, label, i) CROSS JOIN LATERAL ("
    f"SELECT {ARRAYS.format(fresh=FILE_FRESH)}, array_agg(d.read ORDER BY d.ts) AS read"
    " FROM (SELECT u.ts, u.at, u.read, u.general, u.fable FROM hub.operator_course s"
    + UNPACKED.format(read=" e.read,", array=" s.read,", alias=" read,")
    + " WHERE s.device_id = m.device AND s.label = m.label AND s.step = %(step)s AND u.ts >= %(since)s"
    " AND u.ts < %(until)s) d) r WHERE r.n > 0"
)
"""Per device and token file the rows of the span's steps, as `RECORD_ROWS` (its one packed row of the span's length by
the primary key), always with the times of every row: the devices of a file are merged per step by the times of their
samples (`file_cells`)."""
RECORD_NEWEST = (
    "SELECT m.i, n.at, n.starts, n.general, n.fable, true"
    " FROM unnest(%(ids)s::uuid[], %(owners)s::uuid[]) WITH ORDINALITY AS m(id, owner, i) CROSS JOIN LATERAL ("
    "SELECT w.at, w.starts, w.general, w.fable FROM hub.subscription_newest w WHERE w.credential_id = m.id"
    " AND (m.owner IS NULL OR w.owner_id = m.owner)) n"
)
"""Per record the newest sample's figures of its owner (null: of every owner it had), by the primary key."""
FILE_NEWEST = (
    "SELECT m.i, n.at, n.starts, n.general, n.fable, n.read"
    " FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) WITH ORDINALITY AS m(device, label, i) CROSS JOIN LATERAL ("
    "SELECT w.at, w.starts, w.general, w.fable, w.read FROM hub.operator_newest w WHERE w.device_id = m.device"
    " AND w.label = m.label) n"
)
"""Per device and token file the figures of its newest read sample and of its newest one never read (at most two rows of
the primary key)."""
CURRENT_FILES = f"SELECT DISTINCT c.device_id, c.label FROM ({history.CURRENT_FILES}) c ORDER BY c.label, c.device_id"
"""The token files of an organization's devices' current snapshots (the files the page lists)."""


@dataclass(frozen=True)
class Grid:
    """The span's steps: `count` steps of `size` ms from `since` (Unix ms); `live` of them start no later than `now`,
    the hub's time of the course."""

    since: int
    size: int
    count: int
    live: int
    now: int

    def start(self, index: int) -> int:
        return self.since + index * self.size

    def evaluated(self, index: int) -> int:
        """The time of a step's figure: its end, now for the step that holds now."""
        return min(self.since + (index + 1) * self.size, self.now)


def grid(span: history.Query, now: datetime) -> Grid:
    since, size, at = summary.ms_of(span.since), span.step * 1000, summary.ms_of(now)
    count = -(-(summary.ms_of(span.until) - since) // size)
    return Grid(since, size, count, max(0, min(count, (at - since) // size + 1)), at)


def held(span: history.Query, now: datetime) -> history.Query:
    """The span the tables hold for the one asked for (module docstring), of at most `history.MAX_POINTS` steps."""
    since, until = summary.ms_of(span.since), summary.ms_of(span.until)

    def on(length: int) -> tuple[int, int]:
        size = length * 1000
        return since // size * size, -(-until // size) * size

    def holds(length: int) -> bool:
        low, high = on(length)
        kept = summary.ms_of(steps.kept_from(length, now))
        return low >= kept and (high - low) // (length * 1000) <= history.MAX_POINTS

    lengths = [length for length in steps.STEPS if holds(length)]
    chosen = max((length for length in lengths if length <= span.step), default=min(lengths, default=steps.STEPS[-1]))
    low, high = on(chosen)
    return history.Query(_time(low), _time(high), chosen)


@dataclass
class Run:
    """The step rows of one subscription (one device's token file) over the span, as the statement gave them: the
    position of the first, their count, the sample time of the last (`last`), and per row its figures and whether it
    counts as a fresh measurement at the step's end; `read` per row for a token file. `idx` and `at` (the positions and
    sample times of every row) only where the statement sent them (`RECORD_ROWS`); without them the rows hold every step
    from the first on."""

    first: int
    count: int
    last: datetime
    general: list[float | None]
    fable: list[float | None]
    fresh: list[bool]
    read: list[bool] | None = None
    idx: list[int] | None = None
    at: list[datetime] | None = None


@dataclass(frozen=True)
class Newest:
    """The figures of a newest sample from its time `at` on (`steps.stretches`, times in Unix ms): from `starts[i]` on
    `general[i]` and `fable[i]`; `read`: it is a measurement (false: a token file's sample that never read it)."""

    at: int
    starts: list[int]
    general: list[float | None]
    fable: list[float | None]
    read: bool


@dataclass
class Part:
    """What the request read of one record or of one device's token file: its step rows and its newest samples' figures
    (a record's per owner, a token file's read and never read)."""

    run: Run | None
    newest: list[Newest]


@dataclass
class Read:
    """What `read` read for the course: per record and per label (its devices' files, in the order of the devices)."""

    grid: Grid
    span: history.Query
    records: dict[str, Part]
    labels: dict[str, list[Part]]
    label_order: list[str]
    """The labels with a sample: the organizations in order, each one's labels by name. Of two labels of one name key
    the first names a record (`row_cells`)."""
    prepared: bool
    """Whether every sample kept before the tables has its rows (`steps.FILLED`)."""


@lru_cache(maxsize=16)
def _starts(since: int, size: int, count: int) -> tuple[str | None, ...]:
    """The start of every step of a grid as the answer names it: every course of the same range within a step asks
    for the same ones."""
    return tuple(summary.when(since + index * size) for index in range(count))


def _time(ms: int) -> datetime:
    return summary.EPOCH + timedelta(milliseconds=ms)


def _params(span: history.Query) -> dict[str, Any]:
    return {
        "step": span.step,
        "since": span.since,
        "until": span.until,
        "fresh": timedelta(milliseconds=min(0, span.step * 1000 - summary.STALE_MS)),
    }


def _run(row: Sequence[Any], found: Grid, *, file: bool = False) -> Run:
    """A row of `RECORD_ROWS` (`FILE_ROWS` with `file`) without its first column."""
    first = (summary.ms_of(row[1]) - found.since) // found.size
    idx = None if row[3] is None else [(summary.ms_of(ts) - found.since) // found.size for ts in row[3]]
    return Run(
        first,
        int(row[0]),
        row[2],
        list(row[5]),
        list(row[6]),
        list(row[7]),
        list(row[8]) if file else None,
        idx,
        None if row[4] is None else list(row[4]),
    )


def _newest(connection: Connection, statement: str, params: dict[str, Any]) -> dict[int, list[Newest]]:
    """Per position of the asked records (files) their newest samples' figures."""
    found: dict[int, list[Newest]] = {}
    for index, at, starts, general, fable, read_ in connection.execute(statement, params, binary=True):
        figures = Newest(
            summary.ms_of(at), [summary.ms_of(start) for start in starts], list(general), list(fable), bool(read_)
        )
        found.setdefault(int(index), []).append(figures)
    return found


def record_parts(
    connection: Connection, span: history.Query, found: Grid, ids: Sequence[UUID], owners: Sequence[UUID | None]
) -> list[Part]:
    """What the tables hold over `span` of the records `ids`, each of its owner in `owners` (None: of every owner)."""
    asked: dict[str, Any] = {**_params(span), "ids": list(ids), "owners": list(owners)}
    newest = _newest(connection, RECORD_NEWEST, asked)
    # the times of every step where the newest samples of several owners are compared with the rows
    asked["times"] = [len(newest.get(index, ())) > 1 for index in range(1, len(ids) + 1)]
    rows = connection.execute(RECORD_ROWS, asked, binary=True, prepare=False)
    runs = {int(row[0]): _run(row[1:], found) for row in rows}
    return [Part(runs.get(index), newest.get(index, [])) for index in range(1, len(ids) + 1)]


def file_parts(
    connection: Connection, span: history.Query, found: Grid, pairs: Sequence[tuple[UUID, str]]
) -> dict[tuple[UUID, str], Part]:
    """The same of the devices' token files `pairs` (device and label)."""
    asked = {**_params(span), "devices": [pair[0] for pair in pairs], "labels": [pair[1] for pair in pairs]}
    rows = connection.execute(FILE_ROWS, asked, binary=True, prepare=False)
    runs = {int(row[0]): _run(row[1:], found, file=True) for row in rows}
    newest = _newest(connection, FILE_NEWEST, asked)
    return {pair: Part(runs.get(index), newest.get(index, [])) for index, pair in enumerate(pairs, start=1)}


def read(
    connection: Connection,
    user: UUID,
    rows: Sequence[summary.Row],
    orgs: Sequence[UUID],
    *,
    span: history.Query,
    now: datetime,
) -> Read:
    """The prepared rows of the course of `rows` over `span` (one of `held`), in the caller's transaction; nothing
    computed yet (`Sums`). Of the token files only those `rows` need: the ones they list, and the ones named like a
    record of them, so a page of the course (`agent_hub.subscriptions.coursepages`) reads the files of its rows
    alone."""
    # before the rows: a backfill that ends while they are read leaves the page not prepared, never the other way
    state = connection.execute(steps.FILLED).fetchone()
    found = grid(span, now)
    counted = [row for row in rows if not summary.unverifiable(row)]
    listed_labels = {row.key.removeprefix("operator:") for row in counted if row.source == "operator"}
    named = {row.name for row in counted if row.source != "operator" and row.name is not None}
    keyed = [row for row in counted if row.source != "operator"]
    records: dict[str, Part] = {}
    if keyed:
        # a subscription of another owner counts every owner's samples, an own one the caller's
        owners = [None if row.source == "shared" else user for row in keyed]
        parts_ = record_parts(connection, span, found, [UUID(row.key) for row in keyed], owners)
        records = {row.key: part for row, part in zip(keyed, parts_, strict=True)}
    listed = [
        [
            (UUID(str(row[0])), str(row[1]))
            for row in connection.execute(CURRENT_FILES, {"org": org})
            if str(row[1]) in listed_labels or summary.name_key(str(row[1])) in named
        ]
        for org in orgs
    ]
    pairs = list(dict.fromkeys(pair for found_in_org in listed for pair in found_in_org))
    parts = file_parts(connection, span, found, pairs) if pairs else {}
    labels: dict[str, list[Part]] = {}
    order: list[str] = []
    for found_in_org in listed:
        sampled = {pair[1] for pair in found_in_org if parts[pair].newest or parts[pair].run is not None}
        order.extend(label for label in sorted(sampled) if label not in order)
    for pair, part in parts.items():
        labels.setdefault(pair[1], []).append(part)
    return Read(found, span, records, labels, order, state is not None and bool(state[0]))


# --- the computation, outside the transaction ---


@dataclass
class Cells:
    """One row's course over the span's steps (`Grid.count`): per step the time of its sample (None: no sample), its
    figures with the switch "Fable" off and on, whether it is a fresh measurement at the step's end and whether it is a
    measurement at all (`read`, false only for a token file's sample that never read it). Where the rows came without
    their times (`Run.at` None, every step from the first row to the last), each of their steps holds the time of the
    last row, which is no later than the one newest sample such a row is compared with (`_put`)."""

    at: list[int | None]
    general: list[float | None]
    fable: list[float | None]
    fresh: list[bool]
    read: list[bool]


def _empty(count: int) -> Cells:
    return Cells([None] * count, [None] * count, [None] * count, [False] * count, [False] * count)


def _placed(run: Run | None, found: Grid) -> Cells:
    """The rows of a run in their steps: slices where the run is contiguous."""
    cells = _empty(found.count)
    if run is None:
        return cells
    first, size = run.first, run.count
    times = [summary.ms_of(run.last)] * size if run.at is None else [summary.ms_of(at) for at in run.at]
    reads = [True] * size if run.read is None else run.read
    if run.idx is None or run.idx[-1] - first + 1 == size:
        cells.at[first : first + size] = times
        cells.general[first : first + size] = run.general
        cells.fable[first : first + size] = run.fable
        cells.fresh[first : first + size] = run.fresh
        cells.read[first : first + size] = reads
        return cells
    for position, index in enumerate(run.idx):
        cells.at[index] = times[position]
        cells.general[index] = run.general[position]
        cells.fable[index] = run.fable[position]
        cells.fresh[index] = run.fresh[position]
        cells.read[index] = reads[position]
    return cells


def _put(cells: Cells, newest: Newest, found: Grid) -> None:
    """The figures of a newest sample at the time of every step up to now that ends after it, unless the step holds a
    sample that counts before it (a read one before one never read, then the newer)."""
    for index in range(max(0, (newest.at - found.since) // found.size), found.live):
        known = cells.at[index]
        if known is not None and (cells.read[index], known) > (newest.read, newest.at):
            continue
        at = found.evaluated(index)
        stretch = max(0, bisect_right(newest.starts, at) - 1)
        cells.at[index] = newest.at
        cells.general[index] = newest.general[stretch]
        cells.fable[index] = newest.fable[stretch]
        cells.fresh[index] = newest.read and (newest.at >= found.start(index) or at - newest.at <= summary.STALE_MS)
        cells.read[index] = newest.read


def part_cells(part: Part, found: Grid) -> Cells:
    """The course of one record or of one device's token file (module docstring)."""
    cells = _placed(part.run, found)
    for newest in part.newest:
        _put(cells, newest, found)
    return cells


def file_cells(parts: Sequence[Part], found: Grid) -> Cells:
    """A token file's course over its devices: per step the read sample before one never read, then the newer."""
    each = [part_cells(part, found) for part in parts]
    if len(each) == 1:
        return each[0]
    merged = _empty(found.count)
    for cells in each:
        for index, at in enumerate(cells.at):
            known = merged.at[index]
            if at is None or (known is not None and (merged.read[index], known) >= (cells.read[index], at)):
                continue
            _copy(merged, cells, index)
    return merged


def _copy(to: Cells, cells: Cells, index: int) -> None:
    to.at[index] = cells.at[index]
    to.general[index] = cells.general[index]
    to.fable[index] = cells.fable[index]
    to.fresh[index] = cells.fresh[index]
    to.read[index] = cells.read[index]


def _named(own: Cells, file: Cells) -> Cells:
    """A record named like a token file: the file's step where the record has no sample."""
    for index, at in enumerate(own.at):
        if at is None and file.at[index] is not None:
            _copy(own, file, index)
    return own


def row_cells(found: Read, rows: Sequence[summary.Row]) -> list[Cells]:
    """The course of each of `rows` (rows that verify) from what `read` read for them."""
    grid_ = found.grid
    files = {label: file_cells(found.labels[label], grid_) for label in found.label_order}
    by_key: dict[str, Cells] = {}
    for label in found.label_order:
        by_key.setdefault(summary.name_key(label), files[label])
    cells: list[Cells] = []
    for row in rows:
        if row.source == "operator":
            label = row.key.removeprefix("operator:")
            cells.append(files.get(label) or _empty(grid_.count))
            continue
        part = found.records.get(row.key)
        own = _empty(grid_.count) if part is None else part_cells(part, grid_)
        named = None if row.name is None else by_key.get(row.name)
        cells.append(own if named is None else _named(own, named))
    return cells


COMPENSATED = sys.version_info >= (3, 12)
"""The interpreter's `sum` of floats compensates its rounding (Neumaier, from Python 3.12)."""


class Running:
    """`sum(values)` of figures given one at a time (`add`), with the interpreter's own arithmetic of `sum` - ints
    summed exactly until the first float, then floats with the compensation of Neumaier from Python 3.12 (as
    `builtin_sum` of CPython does it), so a sum over the figures of several pages is the `sum` of one list of all of
    them (`value`), the mean `summary.totals` takes."""

    __slots__ = ("compensation", "exact", "total")

    def __init__(self) -> None:
        self.exact: int | None = 0
        self.total = 0.0
        self.compensation = 0.0

    def add(self, value: float) -> None:
        if self.exact is not None:
            if isinstance(value, int):
                self.exact += value
                return
            self.total, self.exact = self.exact + value, None
            return
        if not COMPENSATED or not isinstance(value, float):
            self.total += value
            return
        added = self.total + value
        if abs(self.total) >= abs(value):
            self.compensation += (self.total - added) + value
        else:
            self.compensation += (value - added) + self.total
        self.total = added

    def value(self) -> float:
        if self.exact is not None:
            return self.exact
        if self.compensation and math.isfinite(self.compensation):
            return self.total + self.compensation
        return self.total


@dataclass
class Sums:
    """Per line and step what the rows added so far give (`add`): per variant the sum of their figures in the order of
    the rows (`Running`) and how many there are, and whether one of them is a fresh measurement at the step's end;
    `charts` the course of them. The pages of `agent_hub.subscriptions.coursepages` add their rows one page after the
    other, in the order of the rows, so the sums - and the means - after the last page are those of all rows added at
    once."""

    lines: list[tuple[str, str]]
    live: int
    sums: dict[bool, list[list[Running]]]
    counts: dict[bool, list[list[int]]]
    measured: list[list[bool]]

    @classmethod
    def of(cls, found: Grid, lines: Sequence[tuple[str, str]], variants: tuple[bool, ...]) -> Sums:
        live = found.live
        return cls(
            list(lines),
            live,
            {fable: [[Running() for _ in range(live)] for _ in lines] for fable in variants},
            {fable: [[0] * live for _ in lines] for fable in variants},
            [[False] * live for _ in lines],
        )

    def add(self, found: Read, rows: Sequence[summary.Row]) -> None:
        """The figures of `rows` (rows that verify, in their order) at every step up to now."""
        position = {line: index for index, line in enumerate(self.lines)}
        live = self.live
        for row, cells in zip(rows, row_cells(found, rows), strict=True):
            line = position.get((row.category, row.provider))
            if line is None:
                continue
            measured = self.measured[line]
            for step, fresh in enumerate(cells.fresh[:live]):
                if fresh:
                    measured[step] = True
            for fable, sums in self.sums.items():
                total, count = sums[line], self.counts[fable][line]
                for step, value in enumerate((cells.fable if fable else cells.general)[:live]):
                    if value is not None:
                        total[step].add(value)
                        count[step] += 1

    def charts(self, found: Grid, span: history.Query) -> dict[bool, dict[str, Any]]:
        """The course of the rows added: per line and step the mean of their figures, null where none of them has a
        fresh measurement or a figure and for a step that starts after now."""
        x = list(_starts(found.since, found.size, found.count))
        after = [None] * (found.count - self.live)
        return {
            fable: {
                "since": format_time(span.since),
                "until": format_time(span.until),
                "step": span.step,
                "x": x,
                "lines": [
                    {
                        "category": line[0],
                        "provider": line[1],
                        "values": [
                            total.value() / count if measured and count else None
                            for total, count, measured in zip(
                                sums[index], self.counts[fable][index], self.measured[index], strict=True
                            )
                        ]
                        + after,
                    }
                    for index, line in enumerate(self.lines)
                ],
            }
            for fable, sums in self.sums.items()
        }
