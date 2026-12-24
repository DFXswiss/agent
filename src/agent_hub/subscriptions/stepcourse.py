"""The course of "net free" read from the steps (slice 3 of 3 of the step tables; ADR-091 section 3c, ADR-1191).

`GET /v1/me/subscriptions/summary` with a span shows per line (category and provider) and step the mean figure of its
rows at the step's end, each row with the newest sample that counts for it before that end
(`agent_hub.subscriptions.summary.course_charts`). One function defines that sample: the newest sample before a time T
(`summary.Series.before`, `summary.FileSeries.before`). `agent_hub.subscriptions.steps` keeps that function at the end
of every step of 300, 1800, 7200 and 21600 s with the figures it gives then (`hub.subscription_step` per record and
owner, `hub.operator_step` per device and token file), so the request reads those rows instead of folding every
sample. What the rows do not hold is the same function, read by a probe of the samples:

- the step the request cuts (the one that holds now, or the end `until` within it): the newest sample before
  `min(until, now)`, its figure at `min(end, now)`, as develop evaluates it (`PROBE_*`);
- a step after the step of a subscription's newest sample, which has no row: that newest sample, found by the same
  probe (nothing is newer before the probe's time), its figure at each step's end;
- a step without a row after one with a row (a gap, which the write path leaves only where a record changed owners):
  the sample of the row before it (`GAP_*`, by its time).

Which samples count is develop's (`history.own_rows`, `history.shared_rows`, `history.operator_rows`):

- an own record (and the own login of the second agent program): its samples of the caller as owner, and the newest
  sample before the span of any owner (`history.OWN_BEFORE`): rows of the caller as owner, and that sample
  (`BEFORE_SPAN`) wherever it is newer (only a former owner's can be);
- a subscription of another owner: every sample of any owner - the newest of the rows of its owners (`RECORD_ROWS`
  with every owner);
- a token file: the samples of the devices whose current snapshot lists it, in every granted organization - per step
  the newest read one of its devices, else the newest one (`FileSeries.before` over every sample: per device the row,
  and of the devices the read one before one never read, then the newer);
- a record named like a token file takes the file's when it has no sample of its own before the time (`summary.Source`).

The read runs only where the rows exist (`readable`): a span on the grid of a step length the tables keep, from no
earlier than the oldest step that length keeps now (`steps.kept_from`), and only once the backfill of the samples kept
before the write path is done (`hub.subscription_step_fill`, the job `subscriptions.fill_steps`). Every other span is
computed from the samples as before (`summary.course_charts`); the contract of the answer is the same.

The reads (`read`, in the request's transaction): one statement per table for the rows of every subscription it is
given, each an index-only scan of the covering primary key over the steps of the span; the probes, one lookup of at
most two index rows per subscription (per device and file); a gap's sample by its key. The rows come as arrays per
subscription aligned to the steps, so the computation outside the transaction (`Sums`) touches a step of a
row only where the rows leave it to a probe, and per line and step takes the mean of the figures in the order of the
rows, as `course_charts` does. The route gives `read` the subscriptions of one page of the course
(`agent_hub.subscriptions.coursepages`, ADR-2469) and adds their figures to the sums of the pages before (`Sums`).
"""

from __future__ import annotations

import math
import sys
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, steps, summary

Connection = psycopg.Connection[Any]

FILLED = "SELECT done FROM hub.subscription_step_fill WHERE id = 1"
"""Whether the backfill of the samples kept before the write path is done (no row: not started)."""
FRESH = "d.at >= d.ts + %(fresh)s::interval"
"""`summary.fresh` at the step's end: a sample in the step or at most `summary.STALE_MS` old at its end - `at >= ts` or
`ts + step - at <= stale`, one comparison with the offset `min(0, step - stale)` (`_params`)."""
FILE_FRESH = f"(d.read AND {FRESH})"
"""The same of a token file's sample, which measures only when it was read (`summary._measurement`)."""
ARRAYS = (
    "count(*) AS n, min(d.ts) AS low, max(d.ts) AS high, array_agg(d.ts ORDER BY d.ts) AS ts,"
    " array_agg(d.at ORDER BY d.ts) AS ats, array_agg(d.general ORDER BY d.ts) AS general,"
    " array_agg(d.fable ORDER BY d.ts) AS fable, array_agg({fresh} ORDER BY d.ts) AS fresh"
)
"""The rows of one subscription in the order of the steps (the order the key gives them in)."""
GAPLESS = "r.high - r.low = make_interval(secs => %(step)s * (r.n - 1))"
"""The rows hold every step from their first to their last."""
RECORD_ROWS = (
    f"SELECT m.i, r.n, r.low, r.ats[r.n], CASE WHEN m.times OR NOT {GAPLESS} THEN r.ts END,"
    f" CASE WHEN m.times OR NOT {GAPLESS} THEN r.ats END, r.general, r.fable, r.fresh"
    " FROM unnest(%(ids)s::uuid[], %(owners)s::uuid[], %(times)s::boolean[]) WITH ORDINALITY AS m(id, owner, times, i)"
    f" CROSS JOIN LATERAL (SELECT {ARRAYS.format(fresh=FRESH)}"
    " FROM (SELECT DISTINCT ON (s.ts) s.ts, s.at, s.general, s.fable FROM hub.subscription_step s"
    " WHERE s.credential_id = m.id AND s.step = %(step)s AND s.ts >= %(since)s AND s.ts < %(until)s"
    " AND (m.owner IS NULL OR s.owner_id = m.owner) ORDER BY s.ts, s.at DESC) d) r WHERE r.n > 0"
)
"""Per record (`ids`) the rows of the span's steps of its owner `owners` (null: of every owner, the newest of them per
step): one index-only range of the primary key of `hub.subscription_step` per record (at most `steps.KEPT` steps of one
length, 362 rows per owner). It sends per record the count, the first step, the time of the last row's sample and the
figures and freshness of every row in the order of the steps; the steps and sample times of every row only where the
computation needs them (`times`: an own record with another owner's sample before the span) or the rows leave a gap.
Sent in binary (`read`): the figures of 200 subscriptions over 361 steps as text took the server and the client more
than the read itself. Never prepared (`prepare=False`, as `agent_hub.prflow.view.read`): psycopg sends it unnamed, which
PostgreSQL always plans with the values of the request (docs/platform/hub-call-inventory/F-PR2469.md)."""
FILE_ROWS = (
    "SELECT m.i, r.n, r.low, r.ats[r.n], r.ts, r.ats, r.general, r.fable, r.fresh, r.read"
    " FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) WITH ORDINALITY AS m(device, label, i) CROSS JOIN LATERAL ("
    f"SELECT {ARRAYS.format(fresh=FILE_FRESH)}, array_agg(d.read ORDER BY d.ts) AS read"
    " FROM (SELECT s.ts, s.at, s.read, s.general, s.fable FROM hub.operator_step s"
    " WHERE s.device_id = m.device AND s.label = m.label AND s.step = %(step)s AND s.ts >= %(since)s"
    " AND s.ts < %(until)s) d) r WHERE r.n > 0"
)
"""Per device and token file the rows of the span's steps, as `RECORD_ROWS` (one index-only range of the primary key
of `hub.operator_step` each), always with the times of every row: the devices of a file are merged per step by the
times of their samples (`file_cells`)."""
PROBE_OWN = (
    "SELECT m.i, p.at, p.reading, p.state, p.fable_state"
    " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS m(id, i) CROSS JOIN LATERAL ("
    "SELECT o.at, o.reading, o.state, o.fable_state FROM (SELECT s.credential_id, s.owner_id, s.bucket, s.at,"
    " s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE (s.credential_id, s.owner_id, s.bucket) <= (m.id, %(owner)s, %(bucket)s)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 2) o"
    " WHERE o.credential_id = m.id AND o.owner_id = %(owner)s AND o.at < %(at)s ORDER BY o.bucket DESC LIMIT 1) p"
)
"""Per own record the caller's newest sample as its owner before `at`: one probe of at most two rows of
`subscription_sample_owner_bucket` each (`steps.RECORD_BEFORE`; the bucket of `at` may hold a later sample)."""
PROBE_ANY = (
    "SELECT m.i, p.at, p.reading, p.state, p.fable_state"
    " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS m(id, i) CROSS JOIN LATERAL ("
    "SELECT s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s WHERE s.credential_id = m.id"
    " AND s.bucket <= %(bucket)s AND s.at < %(at)s ORDER BY s.bucket DESC LIMIT 1) p"
)
"""Per record its newest sample of any owner before `at`, through the primary key (at most two rows each: only the
bucket of `at` can hold a sample at or after it) - with `at` the span's start the sample before the span of
`history.OWN_BEFORE`, with the owner, which only an own record reads (`BEFORE_SPAN`)."""
BEFORE_SPAN = PROBE_ANY.replace("SELECT m.i, p.at,", "SELECT m.i, p.owner_id, p.at,").replace(
    "SELECT s.at,", "SELECT s.owner_id, s.at,"
)
PROBE_FILE = (
    "SELECT m.i, coalesce(r.at, a.at), coalesce(r.entry, a.entry)"
    " FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) WITH ORDINALITY AS m(device, label, i)"
    " LEFT JOIN LATERAL (SELECT o.at, o.entry FROM (SELECT p.device_id, p.label, p.bucket, p.at, p.entry"
    f" FROM hub.operator_sample p WHERE {steps.READ}"
    " AND (p.label, p.device_id, p.bucket) <= (m.label, m.device, %(bucket)s)"
    " ORDER BY p.label DESC, p.device_id DESC, p.bucket DESC LIMIT 2) o"
    " WHERE o.device_id = m.device AND o.label = m.label AND o.at < %(at)s ORDER BY o.bucket DESC LIMIT 1) r ON true"
    " LEFT JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = m.device"
    " AND o.label = m.label AND o.bucket <= %(bucket)s AND o.at < %(at)s"
    " ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1) a ON r.at IS NULL"
)
"""Per device and token file `FileSeries.before(at)` of the device's samples: its newest read sample before `at` (one
probe of at most two rows of `operator_sample_read`, `steps.FILE_BEFORE_READ`), else its newest sample before `at`
(at most two rows of the primary key, `steps.FILE_BEFORE`)."""
GAP_RECORD = (
    "SELECT m.i, s.at, s.reading, s.state, s.fable_state"
    " FROM unnest(%(ids)s::uuid[], %(buckets)s::timestamptz[], %(ats)s::timestamptz[])"
    " WITH ORDINALITY AS m(id, b, at, i)"
    " JOIN hub.subscription_sample s ON s.credential_id = m.id AND s.bucket = m.b AND s.at = m.at"
)
"""The samples a row before a gap holds, by the primary key."""
GAP_FILE = (
    "SELECT m.i, o.at, o.entry FROM unnest(%(devices)s::uuid[], %(labels)s::text[], %(buckets)s::timestamptz[],"
    " %(ats)s::timestamptz[]) WITH ORDINALITY AS m(device, label, b, at, i)"
    " JOIN hub.operator_sample o ON o.device_id = m.device AND o.label = m.label AND o.bucket = m.b AND o.at = m.at"
)
CURRENT_FILES = f"SELECT DISTINCT c.device_id, c.label FROM ({history.CURRENT_FILES}) c ORDER BY c.label, c.device_id"
"""The token files of an organization's devices' current snapshots (the files the page lists)."""


@dataclass(frozen=True)
class Grid:
    """The span's steps: `count` steps of `size` ms from `since` (Unix ms); `full` of them end before the probe's time
    and have rows; `cut` is the index of the step the request cuts (None: none), `probe` the time of the probes
    (`min(until, now)`), `now` the hub's."""

    since: int
    size: int
    count: int
    full: int
    cut: int | None
    probe: int
    now: int

    def end(self, index: int) -> int:
        return self.since + (index + 1) * self.size

    def start(self, index: int) -> int:
        return self.since + index * self.size

    def evaluated(self, index: int) -> int:
        """The time of a step's figure: its end, now for the step that holds now."""
        return min(self.end(index), self.now)


def grid(span: history.Query, now: datetime) -> Grid:
    since, size = summary.ms_of(span.since), span.step * 1000
    until, at = summary.ms_of(span.until), summary.ms_of(now)
    count = -(-(until - since) // size)
    probe = min(until, at)
    full = 0
    while full < count and since + (full + 1) * size <= probe:
        full += 1
    cut = full if full < count and since + full * size <= at else None
    return Grid(since, size, count, full, cut, probe, at)


def readable(connection: Connection, span: history.Query, now: datetime) -> bool:
    """Whether the rows hold the span (module docstring): a step length the tables keep, a span on its grid from no
    earlier than the oldest step it keeps now, and the backfill done."""
    if span.step not in steps.STEPS:
        return False
    size = span.step * 1000
    since = summary.ms_of(span.since)
    if since % size != 0 or span.since < steps.kept_from(span.step, now):
        return False
    found = connection.execute(FILLED).fetchone()
    return found is not None and bool(found[0])


@dataclass
class Run:
    """The rows of one subscription (one device's token file) over the span's full steps, as the statement gave them:
    the position of the first, their count, the sample time of the last (`last`), and per row its figures and whether
    it counts as a fresh measurement at the step's end; `read` per row for a token file. `idx` and `at` (the positions
    and sample times of every row) only where the statement sent them (`RECORD_ROWS`); without them the rows hold every
    step from the first on."""

    first: int
    count: int
    last: datetime
    general: list[float | None]
    fable: list[float | None]
    fresh: list[bool]
    read: list[bool] | None = None
    idx: list[int] | None = None
    at: list[datetime] | None = None


@dataclass
class RecordPart:
    """What the request read of one record: its rows (`run`), its sample at the probe's time (`probe`: the raw row
    `(at, reading, state, fable_state)`), for an own record the sample before the span when another owner's is the
    newest (`foreign`), and the samples of the rows before a gap by their time (`gaps`)."""

    run: Run | None
    probe: tuple[Any, ...] | None
    foreign: tuple[Any, ...] | None = None
    gaps: dict[int, tuple[Any, ...]] = field(default_factory=dict)


@dataclass
class FilePart:
    """The same of one device's token file (`probe`: `(at, entry)`)."""

    run: Run | None
    probe: tuple[Any, ...] | None
    gaps: dict[int, tuple[Any, ...]] = field(default_factory=dict)


@dataclass
class Read:
    """What `read` read for the course: per record and per label (its devices' files, in the order of the devices)."""

    grid: Grid
    span: history.Query
    records: dict[str, RecordPart]
    labels: dict[str, list[FilePart]]
    label_order: list[str]
    """The labels with a sample, in the order develop's course lists them (`summary._file_samples`: the
    organizations in order, each one's labels by name)."""


def _time(ms: int) -> datetime:
    return summary.EPOCH + timedelta(milliseconds=ms)


def _params(span: history.Query, found: Grid) -> dict[str, Any]:
    return {
        "step": span.step,
        "since": span.since,
        "until": _time(found.since + found.full * found.size),
        "fresh": timedelta(milliseconds=min(0, found.size - summary.STALE_MS)),
        "at": _time(found.probe),
        "bucket": bucket_start(_time(found.probe)),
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


def _gaps(run: Run | None, probe: tuple[Any, ...] | None, found: Grid) -> list[datetime]:
    """The sample times of the rows before a gap of `run` whose sample a probe does not give: a step without a row
    after one with a row, before the probe's sample counts."""
    if run is None:
        return []
    wanted: set[datetime] = set()
    if run.idx is not None and run.at is not None:
        for position in range(1, run.count):
            if run.idx[position] != run.idx[position - 1] + 1:
                wanted.add(run.at[position - 1])
        if run.idx[-1] + 1 < found.full:
            wanted.add(run.last)
    elif run.first + run.count < found.full:
        wanted.add(run.last)
    newest = None if probe is None else probe[0]
    return sorted(at for at in wanted if at != newest)


def read(
    connection: Connection,
    user: UUID,
    rows: Sequence[summary.Row],
    orgs: Sequence[UUID],
    *,
    span: history.Query,
    now: datetime,
) -> Read:
    """The rows and probes of the course of `rows` (module docstring), in the caller's transaction; nothing computed
    yet (`Sums`). Of the token files only those `rows` need: the ones they list, and the ones named like a record of
    them (`summary.Source`), so a page of the course (`agent_hub.subscriptions.coursepages`) reads the files of its
    rows alone."""
    found = grid(span, now)
    params = _params(span, found)
    counted = [row for row in rows if not summary.unverifiable(row)]
    own = [row.key for row in counted if row.source in ("record", "program")]
    shared = [row.key for row in counted if row.source == "shared"]
    listed_labels = {row.key.removeprefix("operator:") for row in counted if row.source == "operator"}
    named = {row.name for row in counted if row.source != "operator" and row.name is not None}
    ids = [UUID(key) for key in [*own, *shared]]
    owners: list[UUID | None] = [user] * len(own) + [None] * len(shared)
    records: dict[str, RecordPart] = {}
    if ids:
        foreign: dict[int, tuple[Any, ...]] = {}
        if own:
            before = {**params, "ids": ids[: len(own)], "at": span.since, "bucket": bucket_start(span.since)}
            for row in connection.execute(BEFORE_SPAN, before):
                if row[1] != user:
                    foreign[int(row[0])] = tuple(row[2:])
        times = [index in foreign for index in range(1, len(ids) + 1)]
        record_params = {**params, "ids": ids, "owners": owners, "times": times}
        runs = {
            int(row[0]): _run(row[1:], found)
            for row in connection.execute(RECORD_ROWS, record_params, binary=True, prepare=False)
        }
        probes: dict[int, tuple[Any, ...]] = {}
        if own:
            for row in connection.execute(PROBE_OWN, {**params, "ids": ids[: len(own)], "owner": user}):
                probes[int(row[0])] = tuple(row[1:])
        if shared:
            for row in connection.execute(PROBE_ANY, {**params, "ids": ids[len(own) :]}):
                probes[int(row[0]) + len(own)] = tuple(row[1:])
        for index, key in enumerate([*own, *shared], start=1):
            records[key] = RecordPart(runs.get(index), probes.get(index), foreign.get(index))
        _record_gaps(connection, records, found)
    listed = [
        [
            (UUID(str(row[0])), str(row[1]))
            for row in connection.execute(CURRENT_FILES, {"org": org})
            if str(row[1]) in listed_labels or summary.name_key(str(row[1])) in named
        ]
        for org in orgs
    ]
    pairs = list(dict.fromkeys(pair for found_in_org in listed for pair in found_in_org))
    parts: dict[tuple[UUID, str], FilePart] = {}
    if pairs:
        file_params = {**params, "devices": [pair[0] for pair in pairs], "labels": [pair[1] for pair in pairs]}
        file_runs = {
            int(row[0]): _run(row[1:], found, file=True)
            for row in connection.execute(FILE_ROWS, file_params, binary=True, prepare=False)
        }
        probes = {
            int(row[0]): (row[1], row[2]) for row in connection.execute(PROBE_FILE, file_params) if row[1] is not None
        }
        parts = {pair: FilePart(file_runs.get(index), probes.get(index)) for index, pair in enumerate(pairs, start=1)}
        _file_gaps(connection, parts, found)
    labels: dict[str, list[FilePart]] = {}
    order: list[str] = []
    for found_in_org in listed:
        # develop's order of the labels (`summary._file_samples` over `history.operator_grouped`): per organization its
        # labels with a sample before the end, by name
        sampled = {pair[1] for pair in found_in_org if parts[pair].probe is not None}
        order.extend(label for label in sorted(sampled) if label not in order)
    for pair, part in parts.items():
        labels.setdefault(pair[1], []).append(part)
    return Read(found, span, records, labels, order)


def _record_gaps(connection: Connection, records: dict[str, RecordPart], found: Grid) -> None:
    wanted = [(key, at) for key, part in records.items() for at in _gaps(part.run, part.probe, found)]
    if not wanted:
        return
    times = [at for _key, at in wanted]
    params = {"ids": [UUID(key) for key, _at in wanted], "ats": times, "buckets": [bucket_start(at) for at in times]}
    for row in connection.execute(GAP_RECORD, params):
        key, at = wanted[int(row[0]) - 1]
        records[key].gaps[summary.ms_of(at)] = tuple(row[1:])


def _file_gaps(connection: Connection, parts: dict[tuple[UUID, str], FilePart], found: Grid) -> None:
    wanted = [(pair, at) for pair, part in parts.items() for at in _gaps(part.run, part.probe, found)]
    if not wanted:
        return
    times = [at for _pair, at in wanted]
    params = {
        "devices": [pair[0] for pair, _at in wanted],
        "labels": [pair[1] for pair, _at in wanted],
        "ats": times,
        "buckets": [bucket_start(at) for at in times],
    }
    for row in connection.execute(GAP_FILE, params):
        pair, at = wanted[int(row[0]) - 1]
        parts[pair].gaps[summary.ms_of(at)] = (row[1], row[2])


# --- the computation, outside the transaction ---


@dataclass
class Cells:
    """One row's course over the span's steps (`Grid.count`): per step the time of its sample (None: no sample), its
    figures with the switch "Fable" off and on, and whether it is a fresh measurement at the step's end. Where the
    rows came without their times (`Run.at` None, every step from the first row to the last), each of their steps
    holds the time of the last row: of those steps only that a sample is there and the last one's time are read
    (`_filled`); the computations that compare the times of single steps (another owner's sample, the devices of a
    token file) get the rows with their times."""

    at: list[int | None]
    general: list[float | None]
    fable: list[float | None]
    fresh: list[bool]
    read: list[bool] | None = None


def _empty(count: int, file: bool = False) -> Cells:
    return Cells([None] * count, [None] * count, [None] * count, [False] * count, [False] * count if file else None)


def _placed(run: Run | None, found: Grid, *, file: bool = False) -> Cells:
    """The rows of a run in their steps: slices where the run is contiguous, which it is but after a change of
    owners."""
    cells = _empty(found.count, file)
    if run is None:
        return cells
    first, size = run.first, run.count
    times = None if run.at is None else [summary.ms_of(at) for at in run.at]
    if run.idx is None or run.idx[-1] - first + 1 == size:
        cells.at[first : first + size] = [summary.ms_of(run.last)] * size if times is None else times
        cells.general[first : first + size] = run.general
        cells.fable[first : first + size] = run.fable
        cells.fresh[first : first + size] = run.fresh
        if file and cells.read is not None and run.read is not None:
            cells.read[first : first + size] = run.read
        return cells
    # a run with a gap comes with its positions and times together (`RECORD_ROWS`)
    for position, index in enumerate(run.idx):
        cells.at[index] = None if times is None else times[position]
        cells.general[index] = run.general[position]
        cells.fable[index] = run.fable[position]
        cells.fresh[index] = run.fresh[position]
        if cells.read is not None and run.read is not None:
            cells.read[index] = run.read[position]
    return cells


def _spread(sample: summary.Sample, ends: Sequence[int], fable: bool) -> list[float | None]:
    """The figure of `sample` at each of the ascending times `ends` (`summary.sample_free`), computed once per stretch
    between two of its `summary.thresholds`, between which it stays the same (`summary._Figures`)."""
    marks = summary.thresholds(sample)
    found: list[float | None] = [None] * len(ends)
    index = 0
    while index < len(ends):
        passed = bisect_left(marks, ends[index] + 1)
        upto = len(ends) if passed == len(marks) else bisect_left(ends, marks[passed], index)
        value = summary.sample_free(sample, ends[index], fable)
        found[index:upto] = [value] * (upto - index)
        index = upto
    return found


def _measures(sample: summary.Sample) -> bool:
    return not isinstance(sample, summary.FileSample) or sample.entry["fetched_at"] is not None


def _put(cells: Cells, indexes: Sequence[int], sample: summary.Sample, found: Grid) -> None:
    """`sample` as the newest sample before the end of each of the steps `indexes` (ascending): its time, figures at
    each step's time and freshness, as `course_charts` takes them."""
    ends = [found.evaluated(index) for index in indexes]
    general, fable = _spread(sample, ends, False), _spread(sample, ends, True)
    measures = _measures(sample)
    read = isinstance(sample, summary.FileSample) and sample.entry["fetched_at"] is not None
    for position, index in enumerate(indexes):
        cells.at[index] = sample.at
        cells.general[index] = general[position]
        cells.fable[index] = fable[position]
        cells.fresh[index] = measures and summary.fresh(sample, found.start(index), ends[position])
        if cells.read is not None:
            cells.read[index] = read


def _filled(cells: Cells, newest: summary.Sample | None, gaps: dict[int, summary.Sample], found: Grid) -> None:
    """The steps the rows leave (module docstring): up to the probe's time a step without a row takes the sample of the
    row before it, or the newest sample when that one is newer and before the step's end; the cut step the newest
    sample at its time."""
    previous: int | None = None
    # per sample (the newest one by -1, a gap's by the time of the row before) the steps it fills
    pending: dict[int, tuple[summary.Sample, list[int]]] = {}
    for index in range(found.full):
        at = cells.at[index]
        if at is not None:
            previous = at
            continue
        end = found.end(index)
        if newest is not None and newest.at < end and (previous is None or newest.at >= previous):
            pending.setdefault(-1, (newest, []))[1].append(index)
        elif previous is not None and previous in gaps:
            pending.setdefault(previous, (gaps[previous], []))[1].append(index)
    for sample, indexes in pending.values():
        _put(cells, indexes, sample, found)
    if found.cut is not None and newest is not None:
        _put(cells, [found.cut], newest, found)


def _record(raw: tuple[Any, ...]) -> summary.RecordSample:
    return summary.record_sample(summary.ms_of(raw[0]), raw[1], raw[2], raw[3])


def _file(raw: tuple[Any, ...], until: datetime) -> summary.FileSample:
    return summary.file_sample_of(summary.ms_of(raw[0]), history.file_sample(raw[0], raw[1], until))


def record_cells(part: RecordPart, found: Grid) -> Cells:
    """A record's course: its rows, the steps they leave and, for an own record, the sample of another owner before the
    span wherever it is newer (develop's `history.own_rows`)."""
    cells = _placed(part.run, found)
    newest = None if part.probe is None else _record(part.probe)
    _filled(cells, newest, {at: _record(raw) for at, raw in part.gaps.items()}, found)
    if part.foreign is not None:
        # another owner's sample before the span (it is before every step's end): wherever the caller's is older
        foreign = _record(part.foreign)
        last = found.full if found.cut is None else found.cut + 1
        older = [index for index in range(last) if (cells.at[index] or -1) < foreign.at]
        _put(cells, older, foreign, found)
    return cells


def file_cells(parts: Sequence[FilePart], found: Grid, until: datetime) -> Cells:
    """A token file's course over its devices: per step the read sample before one never read, then the newer
    (`FileSeries.before` over the samples of every device)."""
    each = []
    for part in parts:
        cells = _placed(part.run, found, file=True)
        newest = None if part.probe is None else _file(part.probe, until)
        _filled(cells, newest, {at: _file(raw, until) for at, raw in part.gaps.items()}, found)
        each.append(cells)
    if len(each) == 1:
        return each[0]
    merged = _empty(found.count)
    reads = [False] * found.count
    for index in range(found.count):
        best: tuple[bool, int, Cells] | None = None
        for cells in each:
            at = cells.at[index]
            if at is None or cells.read is None:
                continue
            key = (cells.read[index], at, cells)
            if best is None or key[:2] > best[:2]:
                best = key
        if best is not None:
            chosen = best[2]
            merged.at[index] = chosen.at[index]
            merged.general[index] = chosen.general[index]
            merged.fable[index] = chosen.fable[index]
            merged.fresh[index] = chosen.fresh[index]
            reads[index] = best[0]
    merged.read = reads
    return merged


def _named(own: Cells, file: Cells) -> Cells:
    """A record named like a token file: the file's step where the record has no sample (`summary.Source`)."""
    for index, at in enumerate(own.at):
        if at is None and file.at[index] is not None:
            own.at[index] = file.at[index]
            own.general[index] = file.general[index]
            own.fable[index] = file.fable[index]
            own.fresh[index] = file.fresh[index]
    return own


def row_cells(found: Read, rows: Sequence[summary.Row]) -> list[Cells]:
    """The course of each of `rows` (rows that verify) from what `read` read for them."""
    grid_, span = found.grid, found.span
    files = {label: file_cells(found.labels[label], grid_, span.until) for label in found.label_order}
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
        own = _empty(grid_.count) if part is None else record_cells(part, grid_)
        named = None if row.name is None else by_key.get(row.name)
        cells.append(own if named is None else _named(own, named))
    return cells


COMPENSATED = sys.version_info >= (3, 12)
"""The interpreter's `sum` of floats compensates its rounding (Neumaier, from Python 3.12)."""


class Running:
    """`sum(values)` of figures given one at a time (`add`), with the interpreter's own arithmetic of `sum` - ints
    summed exactly until the first float, then floats with the compensation of Neumaier from Python 3.12 (as
    `builtin_sum` of CPython does it), so a sum over the figures of several pages is the `sum` of one list of all of
    them (`value`), the mean `summary.course_charts` and `summary.totals` take."""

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
    `charts` the course of them (`summary.course_charts` of the rows added). The pages of
    `agent_hub.subscriptions.coursepages` add their rows one page after the other, in the order of the rows, so the
    sums - and the means - after the last page are those of all rows added at once."""

    lines: list[tuple[str, str]]
    live: int
    sums: dict[bool, list[list[Running]]]
    counts: dict[bool, list[list[int]]]
    measured: list[list[bool]]

    @classmethod
    def of(cls, found: Grid, lines: Sequence[tuple[str, str]], variants: tuple[bool, ...]) -> Sums:
        live = sum(1 for index in range(found.count) if found.start(index) <= found.now)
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
        """`summary.course_charts` of the rows added: per line and step the mean of their figures, null where none of
        them has a fresh measurement or a figure and for a step that starts after now."""
        x = [summary.when(found.start(index)) for index in range(found.count)]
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
