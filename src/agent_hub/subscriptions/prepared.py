"""The job `subscriptions.prepare_courses` (ADR-1191 section 4; `agent_hub.subscriptions.courses`): the prepared series
of the course of "net free", kept up to date outside any request, so `GET /v1/me/subscriptions/summary` reads no
sample.

**Incremental.** A pass (every `history.SAMPLE_SECONDS`) advances every prepared series of every step of
`courses.STEPS` from the step that held its last preparation to the step that holds now, and from earlier where a
sample was stored since the last pass for an earlier step (`stored_at` of `hub.subscription_sample` and
`hub.operator_sample`, read back `LATE_SECONDS` further than the last pass, so a transaction that committed late is not
missed; page by page along `stored_at`, `DIRTY_PAGE` rows per statement, however long the passes failed before): the
steps before stay as they were prepared. So a pass reads the samples of a few minutes, not of 90 days. A series the
last pass did not prepare (a token file of a user who was no operator then, a record that had a sample of another
owner then) is computed again over its whole window, since that pass read the samples stored meanwhile for every
series (`_start`). A computation
a pass leaves over its budget stays on its series (`redo_from`, `REDO`) and the pass moves on: the next pass computes
those series from there, and what a pass did is done, so passes that each do part of a backlog finish it.

**Scope.** Only two kinds of series are prepared (option 3 of #2028): a record's own samples and a token file. A
record's series reads only the samples stored under the record's owner (`history.record_rows`, as the request reads the
caller's own samples), and only a record without a sample stored under another owner has one (`OWNERS`, `foreign`):
the rows of a record that has such a sample hold no step and the scope `courses.FOREIGN` (`_mark`), and the request
computes that record from its samples, as it does the subscriptions of other owners and a record named like a token
file; the rows keep the record among the known series, so a pass prepares it again once it has no such sample. A
series of a pass that failed before its row (`PASSED`) while no pass has stored one is computed again over its whole
window: no later pass reads the samples stored since it (`unpassed`). A token file's series
reads the samples of the devices of the operator's granted organizations that list the file now. Both change without
any new sample (a transfer of the record to another owner; a device drops or adds the file, a device is added or
removed, an organization is granted or no longer granted).
Each series keeps its scope (`courses.record_scope`, `courses.file_scope`, column `scope`); a pass that finds another
one computes the series again over its whole window, as a first fill, and a request reads no series of another scope
(`agent_hub.subscriptions.courses`). Every scope names the version of the rule the parts are computed by
(`courses.RULE`), so a change of the rule computes every series again the same way.

**Bounded reads.** A statement of a record's piece reads at most `STEP_ROWS` (200) records times steps, one probe of
one row each; a statement of a token file's piece at most `FILE_TRIPLES` (100) triples of file, device and step, two
probes of one row each (at most `STEP_ROWS` rows; a file that more devices list is read in parts of its devices,
`device_parts`); a page of the discovery `DISCOVERY_PAGE` rows and a page of the
samples stored since `DIRTY_PAGE`: whether autovacuum has
marked the pages all-visible decides nothing (a table never vacuumed, the tail after the last vacuum, a table loaded
by a restore, which has the job compute every series again; V11).

**First fill.** A series without a preparation (a record whose first sample came, every record with samples at the
first pass after the release, `SAMPLED`) is computed over the whole span of its step in pieces on the grid of the step,
at most a week and at most `STEP_ROWS` steps of a record (`record_piece`; for token files `file_sizes`), so every
statement reads at most `FILL_BATCH` records (`batch_size`) or `FILE_BATCH` token files and at most the rows of
"Bounded reads". Fills run after the advance and stop starting once the pass has run `BUDGET_SECONDS`; what is left
is filled by the next passes (`discovered` of the pass row stays false until every series is filled); until then the
request computes such a record from its samples, and such a token file has no part.

**The parts** are those of the request's computation (`agent_hub.subscriptions.summary.series_steps` over the samples
as `history.record_rows` and `history.operator_rows` give them): a record's series from the samples stored under its
owner; the token files per operator from the granted organizations (`summary.operator_file_rows`). Reads run in a
transaction of their own per piece, the computation after it, and each batch of series is written in a short
transaction. A series is written whole from the step it is computed from to the window's end at the pass's now, and a
request takes no part of another series into its steps, so each stored step is the computation from the samples at
the series' `prepared_at` (V11).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import courses, history, summary

LOG = logging.getLogger("agent_hub.subscriptions")

BUDGET_SECONDS = 20.0
"""After this a pass starts no further first fill (the advance of the prepared series always runs whole)."""
PIECE_SECONDS = 7 * 86_400
"""The longest piece of a span one statement reads: a week, and at most `STEP_ROWS` steps of one record
(`record_piece`) or the steps `file_sizes` allows."""
BATCH = 50
"""The most records one statement of an advance reads (a few steps each)."""
FILL_BATCH = 4
"""The most records one statement reads over a piece of a week (`RECORD_SECONDS`); within `STEP_ROWS` rows."""
FILE_BATCH = 4
"""The most token files one statement reads (of every device of an organization that lists them)."""
STEP_ROWS = 200
"""The most rows of the samples one statement of a piece reads, one probe each, whatever autovacuum has marked
all-visible: records times steps (`batch_size`, `record_piece`), one probe of one row of `hub.subscription_sample` each
(`history.PIECE_SAMPLES`), or `FILE_TRIPLES` triples of token file, device and step
(`file_sizes`), two probes of one row of `hub.operator_sample` each (`history.LABEL_SAMPLES`). On a table stored in
the order of time each such row may be a page of the table, as each row of a page of `DIRTY_PAGE`: sized from the
figures of the slower one-core VM of the review of 00dec346 (580 rows 31.5 to 65.2 ms cold, a page of 500 rows up to
135.5 ms, one of 200 rows 42.3 to 64.0 ms; V11)."""
FILE_TRIPLES = STEP_ROWS // 2
"""The most triples of token file, device and step one statement reads: two probes each, at most `STEP_ROWS` rows."""
RECORD_SECONDS = FILL_BATCH * PIECE_SECONDS
"""What one statement reads at most, in records times seconds of their span (`batch_size`): 4 records of a week, the
same for an advance after a backlog of days as for a first fill. A token file counts once per device that lists it
(`file_sizes`). Within it `STEP_ROWS` bounds the rows of the table."""


def record_piece(step: int) -> int:
    """The longest piece of a record's series of `step` in seconds: a week, and at most `STEP_ROWS` steps, so one
    record's piece probes at most `STEP_ROWS` rows (at step 300 pieces of 200 steps, at step 1800 too)."""
    return max(step, min(PIECE_SECONDS, STEP_ROWS * step))


def file_sizes(seconds: float, devices: int, step: int) -> tuple[int, int]:
    """How many token files one statement reads over a span of `seconds` when each is listed by up to `devices`
    devices, and the longest piece in seconds: within `RECORD_SECONDS` (files times devices times seconds) and
    `FILE_TRIPLES` (files times devices times steps), at least one file and one step, at most `FILE_BATCH` files and
    `PIECE_SECONDS`. A file that more than `FILE_TRIPLES` devices list is read one step at a time, its devices in parts
    of at most `FILE_TRIPLES` per statement (`device_parts`)."""
    devices = max(devices, 1)
    span = min(max(seconds, 1.0), float(PIECE_SECONDS))
    size = max(1, min(FILE_BATCH, int(RECORD_SECONDS // (span * devices))))
    # and at most `FILE_TRIPLES` triples of file, device and step per statement, two probes each
    # (`history.LABEL_SAMPLES` probes the newest read sample and the newest sample of the step, a row of the table
    # each): at most `STEP_ROWS` rows
    longest = max(step, min(PIECE_SECONDS, RECORD_SECONDS // (devices * size), FILE_TRIPLES * step // devices))
    steps = -(-int(min(span, longest)) // step)
    return max(1, min(size, FILE_TRIPLES // (devices * steps))), longest


def device_parts(listing: Mapping[str, Sequence[str]], labels: Sequence[str], steps: int) -> list[list[str]] | None:
    """The devices that list the token files `labels` in parts, so a statement of a piece of `steps` steps reads at
    most `FILE_TRIPLES` triples of file, device and step (`history.operator_label_rows`), or None when one statement
    reads them all within it (`listing`: per label its devices, `history.file_devices`). Only a file that more than
    `FILE_TRIPLES` devices list needs parts: `file_sizes` then gives one file and one step per piece."""
    triples = sum(len(listing.get(label, ())) for label in labels) * steps
    if triples <= FILE_TRIPLES:
        return None
    devices = sorted({device for label in labels for device in listing.get(label, ())})
    size = max(1, FILE_TRIPLES // (len(labels) * steps))
    return [devices[first : first + size] for first in range(0, len(devices), size)]


WRITE_BATCH = 20
"""The most series one statement writes."""
LATE_SECONDS = 2 * history.SAMPLE_SECONDS
"""How much further back than the last pass a pass looks for samples stored since (a transaction that began before
that pass and committed after it)."""

PASS = "SELECT seen_at, discovered, prepared_at FROM hub.subscription_course_pass WHERE id = 1"
"""The database's time the last pass began (`stored_at` is on that clock), whether it left no series unfilled, and its
hub time (`prepared_at` of every series it prepared: an older one is a series it did not prepare, `_start`)."""
PASSED = (
    "INSERT INTO hub.subscription_course_pass (id, prepared_at, seen_at, discovered, filled_at)"
    " VALUES (1, %(at)s, %(seen)s, %(discovered)s, CASE WHEN %(discovered)s THEN %(at)s END)"
    " ON CONFLICT (id) DO UPDATE SET prepared_at = EXCLUDED.prepared_at, seen_at = EXCLUDED.seen_at,"
    " discovered = EXCLUDED.discovered,"
    " filled_at = coalesce(EXCLUDED.filled_at, hub.subscription_course_pass.filled_at)"
)
"""The pass's row; `filled_at` moves only with a pass that prepared every series with samples."""
KNOWN = (
    "SELECT series, step, since, prepared_at, scope, redo_from FROM hub.subscription_course_series"
    " WHERE (series, step) > (%(series)s, %(step)s) ORDER BY series, step LIMIT %(page)s"
)
"""One page of the prepared series after a key, along the primary key (`_known`), with its scope (`file_scope`) and
the step a pass left to compute again (`redo_from`)."""
KNOWN_PAGE = 200
"""The rows of one page of `KNOWN`: each is read from the table (its scope and times are in no index), a page of the
table per row at most. A first fill lays the rows of a key range together, but on a hub the records arrive over time:
a new series is inserted at the table's end and its updates stay on its page, so a page in the order of the keys
lies on scattered pages (the review of ceb130ce: a cold page of 500 rows read 450 to 474 blocks, 18.8 to 33.5 ms on
a fast VM, a profile that reached 123.9 ms on the slower VM; one of 200 rows 196 blocks), as the pages of `OWNERS`,
`DIRTY_PAGE` and `DISCOVERY_PAGE`. Every pass updates every series, and the table keeps its pages without a vacuum
(`fillfactor` 50 of `20261222130258_subscription_course`: the update stays on the row's page, and a later read of the
page removes the row's former versions), so a page reads about the same pages after any number of passes (V11)."""
FORGET = "UPDATE hub.subscription_course_series SET redo_from = NULL WHERE series = %(series)s AND step = %(step)s"
"""A computation left on a series (`REDO`) that a pass did not take up because it did not prepare the series at all
(`_forget`; one row through the primary key): the series then is one the last pass did not prepare, which the next
pass that prepares it computes again over its whole window (`_start`)."""
REDO = (
    "UPDATE hub.subscription_course_series SET redo_from = least(coalesce(redo_from, %(from)s), %(from)s)"
    " WHERE series = %(series)s AND step = %(step)s"
)
"""A computation a pass left over its budget, kept on its series (one row through the primary key): the next pass
computes the series again from there, whatever samples it reads as stored since; a series not prepared yet has no row
and is filled anyway."""
DIRTY_RECORDS = (
    "SELECT stored_at, credential_id, bucket FROM hub.subscription_sample"
    " WHERE (stored_at, credential_id, bucket) > (%(at)s, %(id)s, %(bucket)s)"
    " ORDER BY stored_at, credential_id, bucket LIMIT %(page)s"
)
"""One page of the samples of records stored since a key, along the index `subscription_sample_stored` (`_dirty`)."""
DIRTY_FILES = (
    "SELECT stored_at, device_id, label, bucket FROM hub.operator_sample"
    " WHERE (stored_at, device_id, label, bucket) > (%(at)s, %(id)s, %(label)s, %(bucket)s)"
    " ORDER BY stored_at, device_id, label, bucket LIMIT %(page)s"
)
"""The same of the token files' samples, along the index `operator_sample_stored`."""
DIRTY_PAGE = 200
"""The rows of one page of `DIRTY_RECORDS` and `DIRTY_FILES`: what one statement reads, however long ago the last
pass began (passes that failed for days). Each is an index-only scan that reads a row from the table while its page is
not all-visible, and rows stored at once (one transaction, `stored_at` alike) follow in the index by record and bucket,
not in the order of the table, so each row of a page may be a page of the table: on a table never vacuumed a page of
500 such rows took 62.7 to 135.5 ms cold on a one-core VM with slower reads (the review of c807b8df); a page of 200
reads 205 pages of the table, 10.3 to 13.9 ms cold right after a load of 2.3 million samples on the VM of #2028 (500
rows there 36.7 to 42.9 ms; V11)."""
NEVER = datetime(1, 1, 1, tzinfo=UTC)
"""A bucket before every bucket: the start of the first page's key."""
SAMPLED = (
    "WITH RECURSIVE r(id, n) AS ("
    "SELECT (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.credential_id > %(after)s"
    " ORDER BY s.credential_id LIMIT 1), 1"
    " UNION ALL SELECT (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.credential_id > r.id"
    " ORDER BY s.credential_id LIMIT 1),"
    " r.n + 1 FROM r WHERE r.id IS NOT NULL AND r.n < %(page)s"
    ") SELECT id FROM r WHERE id IS NOT NULL ORDER BY id"
)
"""One page of the records with a sample after `after`, by a loose scan of the samples' primary key: one probe per
record with samples, never a read of the credentials without any (`_discovered`)."""
OWNERS_PAGE = 200
"""The records of one statement of `OWNERS`: each is a row of `hub.credential` read through its primary key, on a hub
with many credentials a page of the table each (cold, at 100,000 credentials, 2,000 records took up to 186.6 ms and
1,000 up to 100.1 ms; 500 up to 123.9 ms in the minutes after a load on a one-core VM with slower reads, 200 there
35.4 to 40.3 ms; on the VM of #2028 right after the load 200 records 25.0 to 38.0 ms and 500 44.8 to 82.4 ms; V11)."""
DISCOVERY_PAGE = 200
"""The records of one page of `SAMPLED`: each probe reads its key from the table while the page of its sample is not
all-visible (a table never vacuumed or restored, V11), so a page reads at most this many rows of the table. The first
pass after a load of the samples also sets the hint bits of each such row (a page of 500 took 105.5 ms right after
2.3 million samples were loaded, 18.7 ms cold later; V11)."""
SERIES = courses.READ
FOREIGN = (
    "EXISTS (SELECT 1 FROM hub.subscription_sample s WHERE s.credential_id = c.id AND s.owner_id < c.owner_id)"
    " OR EXISTS (SELECT 1 FROM hub.subscription_sample s WHERE s.credential_id = c.id AND s.owner_id > c.owner_id)"
)
"""Whether a record has a sample stored under another owner than its owner now (a transfer moves the record, not its
samples): two probes of the index `subscription_sample_owner_bucket` (`credential_id`, `owner_id`, `bucket`), a range
on its first two columns each that ends at the first row, never a read of the owner's samples (`<>` would read every
key of the record)."""
OWNERS = f"SELECT c.id, c.owner_id, {FOREIGN} FROM hub.credential c WHERE c.id = ANY(%s::uuid[])"
"""The owners of a page of records (`_owners`, `OWNERS_PAGE`), through the primary key of `hub.credential`: the scope
of their series; and whether a record has a sample of another owner (`FOREIGN`): such a record has no series, its
course is computed by the request (option 3 of #2028: its own samples and a former owner's sample before the span, the
rule of develop, would make a stored step depend on the start of the window)."""
STORE = (
    "INSERT INTO hub.subscription_course_series (series, step, since, prepared_at, codes, general, fable, scope)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (series, step) DO UPDATE SET since = EXCLUDED.since,"
    " prepared_at = EXCLUDED.prepared_at, codes = EXCLUDED.codes, general = EXCLUDED.general,"
    " fable = EXCLUDED.fable, scope = EXCLUDED.scope, redo_from = NULL"
    " WHERE hub.subscription_course_series.prepared_at <= EXCLUDED.prepared_at"
)
"""A series replaced by a newer preparation only (a pass that took longer never overwrites a later one); a stored
series has done every computation left on it (`REDO`: its start was at most the left step, `_start`)."""
ZERO = UUID(int=0)


@dataclass
class Pass:
    """What one pass did: series advanced, series filled first, fills left for the next pass, seconds."""

    advanced: int = 0
    filled: int = 0
    left: int = 0
    seconds: float = 0.0


def _step_start(moment: datetime, step: int) -> datetime:
    return datetime.fromtimestamp(int(moment.timestamp()) // step * step, UTC)


def pieces(start: datetime, until: datetime, step: int, longest: int = PIECE_SECONDS) -> Iterator[history.Query]:
    """`[start, until)` in pieces of at most `longest` seconds (at least one step), on the grid of `step`."""
    length = timedelta(seconds=max(step, longest // step * step))
    while start < until:
        end = min(start + length, until)
        yield history.Query(start, end, step)
        start = end


def _plain(record: str) -> summary.Row:
    """A record's row as its series computes it: only its samples count (`summary.series_steps`)."""
    return summary.Row(
        key=record,
        source="record",
        category=summary.VIEW,
        verdict=summary.VERIFIED,
        reading=None,
        usage=None,
        fable_usage=None,
        fable_windows=None,
        name=None,
        entry=None,
    )


@dataclass
class _Parts:
    """A series' parts of consecutive steps, piece after piece (`summary.Columns` joined)."""

    codes: bytearray
    general: list[float]
    fable: list[float]

    def add(self, columns: summary.Columns) -> None:
        self.codes += columns.codes
        self.general.extend(columns.general)
        self.fable.extend(columns.fable)


def _parts() -> _Parts:
    return _Parts(bytearray(), [], [])


def batch_size(seconds: float, step: int | None = None) -> int:
    """How many records one statement reads over a span of `seconds` (each piece at most `PIECE_SECONDS`): at most
    `RECORD_SECONDS` records times seconds, at least one record, at most `BATCH`; with the `step` of the span, whose
    pieces are at most `record_piece(step)` long, also at most `STEP_ROWS` rows of the table, one per step and record
    (`history.PIECE_SAMPLES` probes one row of the table per step, which on a disk where a record's samples lie apart is
    a page each)."""
    piece = min(max(seconds, 1.0), float(PIECE_SECONDS))
    size = max(1, min(BATCH, int(RECORD_SECONDS // piece)))
    if step is not None:
        piece = min(piece, float(record_piece(step)))
        size = max(1, min(size, STEP_ROWS // -(-int(piece) // step)))
    return size


def _record_steps(context: Any, owners: dict[str, str], span: history.Query, now: int) -> dict[str, _Parts]:
    """The parts of the records of `owners` (record -> owner) in `span`, in pieces of at most `record_piece`, of the
    samples stored under the owner, before each piece as inside it (`history.record_rows`): each piece starts with the
    sample the course of every sample takes before it, so the parts do not depend on where a piece, a fill or an
    advance starts."""
    ids = list(owners)
    found = {record: _parts() for record in ids}
    rows = [_plain(record) for record in ids]
    by_id = {UUID(record): UUID(owners[record]) for record in ids}
    for piece in pieces(span.since, span.until, span.step, record_piece(span.step)):
        with transaction(context.pool) as connection:
            read = history.record_rows(connection, by_id, piece)
        course = summary.course_of(summary.Inputs(rows, read, []), piece)
        for record, columns in zip(ids, summary.series_steps(course, rows, piece, now), strict=True):
            found[record].add(columns)
    return found


def _file_steps(
    context: Any,
    scope: _Scope,
    files: summary.CourseRows,
    rows: list[summary.Row],
    span: history.Query,
    *,
    longest: int,
) -> dict[str, _Parts]:
    """The parts of the token files `rows` (a few of an operator's `files`, `file_sizes`) in `span`, in pieces of at
    most `longest` seconds, by label (`history.operator_label_rows`: each piece starts with the sample before it by the
    one rule of a token file, so the parts do not depend on where a piece starts); each organization's piece is read
    once per pass for the same files (`_Scope.reads`)."""
    labels = [row.key.removeprefix("operator:") for row in rows]
    found = {label: _parts() for label in labels}
    for piece in pieces(span.since, span.until, span.step, longest):
        per_org = []
        for org in files.orgs:
            key = (str(org), tuple(labels), piece.since, piece.until, piece.step)
            if key not in scope.reads:
                listing = scope.devices.get(str(org), {})
                parts = device_parts(listing, labels, history.steps_of(piece))
                with transaction(context.pool) as connection:
                    scope.reads[key] = history.operator_label_rows(connection, org, labels, piece, parts)
            per_org.append(scope.reads[key])
        # the later entries up to the end of the whole span, not of the piece: a reset at exactly the piece's end is the
        # entry of its last step (`summary.course_of`)
        course = summary.course_of(summary.Inputs(rows, [], per_org), piece, later_until=span.until)
        for label, columns in zip(
            labels, summary.series_steps(course, rows, piece, summary.ms_of(scope.now)), strict=True
        ):
            found[label].add(columns)
    return found


def _merged(
    old: courses.Series | None, start: datetime, parts: _Parts, window: history.Query
) -> tuple[bytes, bytes, bytes]:
    """The stored form of a series over `window`: the steps before `start` as they were prepared, the rest `parts`."""
    kept = int((start - window.since).total_seconds()) // window.step
    before = summary.prepared_columns(old, history.Query(window.since, start, window.step), kept)
    return courses.encode(
        before.codes + bytes(parts.codes), [*before.general, *parts.general], [*before.fable, *parts.fable]
    )


def _write(
    context: Any,
    window: history.Query,
    now: datetime,
    computed: dict[str, tuple[datetime, _Parts, str]],
) -> None:
    """Store the series `computed` (`key -> (start, steps from start, scope)`) of `window`, merged with what they
    held."""
    keys = sorted(computed)
    for first in range(0, len(keys), WRITE_BATCH):
        batch = keys[first : first + WRITE_BATCH]
        with transaction(context.pool) as connection:
            old = dict(courses.decoded(row) for row in connection.execute(SERIES, (window.step, batch)).fetchall())
            values = []
            for key in batch:
                start, parts, scope = computed[key]
                codes, general, fable = _merged(old.get(key), start, parts, window)
                values.append((key, window.step, window.since, now, codes, general, fable, scope))
            with connection.cursor() as cursor:
                cursor.executemany(STORE, values)


Known = tuple[datetime, datetime, str, datetime | None]
"""A prepared series: its start, its preparation, its scope (`courses.record_scope`, `courses.file_scope`) and the
step a pass left to compute it again from (`REDO`, None: none)."""
file_scope = courses.file_scope


def _start(
    known: Known | None, dirty: datetime | None, window: history.Query, scope: str, last: datetime | None = None
) -> datetime:
    """Where a series is computed again: the window's start without a preparation inside it or with another scope
    (module docstring), or when the last pass (`last`, its hub time) did not prepare it and left nothing on it: such a
    pass read the samples stored since the pass before it for every series but advanced only the series it prepared (not
    a token file of a user who was no operator or a file no longer listed then), so no later pass reads them as stored
    since. Else the step that held its last preparation or,
    earlier, the step of a sample stored since or the step a pass left (`REDO`: a pass that left a computation on a
    series took the samples stored since into it; `_forget` clears it on a series a later pass does not prepare)."""
    if known is None or known[1] < window.since or known[2] != scope:
        return window.since
    if last is not None and known[1] < last and known[3] is None:
        return window.since
    start = _step_start(known[1], window.step)
    for moment in (dirty, known[3]):
        if moment is not None:
            start = min(start, _step_start(moment, window.step))
    return max(start, window.since)


def _discovered(context: Any) -> list[str]:
    """Every record with a sample, page by page (`SAMPLED`)."""
    found: list[str] = []
    after = ZERO
    while True:
        with transaction(context.pool) as connection:
            page = [row[0] for row in connection.execute(SAMPLED, {"after": after, "page": DISCOVERY_PAGE}).fetchall()]
        found.extend(str(record) for record in page)
        if len(page) < DISCOVERY_PAGE:
            return found
        after = page[-1]


def _owner_page(context: Any, records: list[str]) -> list[tuple[Any, ...]]:
    """One statement of `OWNERS`, in a transaction of its own."""
    with transaction(context.pool) as connection:
        return list(connection.execute(OWNERS, (records,)).fetchall())


def _owners(context: Any, records: list[str]) -> tuple[dict[str, str], set[str]]:
    """The owner of every record of `records` now, and those among them with a sample of another owner (`FOREIGN`),
    `OWNERS_PAGE` records per statement (`OWNERS`); a record that is gone is missing."""
    found: dict[str, str] = {}
    foreign: set[str] = set()
    for first in range(0, len(records), OWNERS_PAGE):
        page = _owner_page(context, records[first : first + OWNERS_PAGE])
        found.update({str(record): str(owner) for record, owner, _foreign in page})
        foreign.update(str(record) for record, _owner, is_foreign in page if is_foreign)
    return found, foreign


def _mark(context: Any, now: datetime, known: Mapping[tuple[str, int], Known], records: set[str]) -> None:
    """The rows of the records `records` (each with a sample of another owner) of every step, of the scope
    `courses.FOREIGN` without a step (`STORE`, `WRITE_BATCH` rows per transaction), where a row has another scope or is
    missing: no request takes them, and the record stays among the known series (`KNOWN`), so a later pass prepares it
    again over its whole window (`_start`, another scope) once it has no such sample, also without a new sample
    (Review 2 of #2028 at 46899235: a removed series was neither known nor stored since, and discovery runs once)."""
    values = [
        (key, step, courses.window(step, now).since, now, b"", b"", b"", courses.FOREIGN)
        for key in sorted(courses.record_series(record) for record in records)
        for step in courses.STEPS
        if (key, step) not in known or known[(key, step)][2] != courses.FOREIGN
    ]
    for first in range(0, len(values), WRITE_BATCH):
        with transaction(context.pool) as connection, connection.cursor() as cursor:
            cursor.executemany(STORE, values[first : first + WRITE_BATCH])


def _redo(context: Any, left: dict[tuple[str, int], datetime]) -> None:
    """Keep the computations a pass left on their series (`REDO`), `WRITE_BATCH` series per transaction."""
    keys = sorted(left)
    for first in range(0, len(keys), WRITE_BATCH):
        batch = keys[first : first + WRITE_BATCH]
        with transaction(context.pool) as connection, connection.cursor() as cursor:
            cursor.executemany(REDO, [{"series": key, "step": step, "from": left[(key, step)]} for key, step in batch])


def _forget(context: Any, keys: list[tuple[str, int]]) -> None:
    """Clear the computations left on series this pass did not prepare (`FORGET`), `WRITE_BATCH` series per
    transaction: the samples stored since this pass's start are not in them."""
    for first in range(0, len(keys), WRITE_BATCH):
        batch = sorted(keys)[first : first + WRITE_BATCH]
        with transaction(context.pool) as connection, connection.cursor() as cursor:
            cursor.executemany(FORGET, [{"series": key, "step": step} for key, step in batch])


def _page(context: Any, statement: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
    """One page of `DIRTY_RECORDS` or `DIRTY_FILES`, in a transaction of its own."""
    with transaction(context.pool) as connection:
        return list(connection.execute(statement, {**params, "page": DIRTY_PAGE}).fetchall())


def _dirty(context: Any, since: datetime) -> tuple[dict[str, datetime], dict[str, datetime]]:
    """The samples stored since `since`: per record its earliest bucket, and per token file (by label, of any device)
    the earliest bucket of its samples, read page by page along `stored_at` (`DIRTY_PAGE` rows per statement): a late
    sample of one file computes only that file's series again from its step."""
    records: dict[str, datetime] = {}
    key: dict[str, Any] = {"at": since, "id": ZERO, "bucket": NEVER}
    while page := _page(context, DIRTY_RECORDS, key):
        for _at, record, bucket in page:
            records[str(record)] = min(bucket, records.get(str(record), bucket))
        if len(page) < DIRTY_PAGE:
            break
        key = {"at": page[-1][0], "id": page[-1][1], "bucket": page[-1][2]}
    files: dict[str, datetime] = {}
    key = {"at": since, "id": ZERO, "label": "", "bucket": NEVER}
    while page := _page(context, DIRTY_FILES, key):
        for _at, _device, label, bucket in page:
            files[str(label)] = min(bucket, files.get(str(label), bucket))
        if len(page) < DIRTY_PAGE:
            break
        key = {"at": page[-1][0], "id": page[-1][1], "label": page[-1][2], "bucket": page[-1][3]}
    return records, files


def _known(connection: Any) -> dict[tuple[str, int], Known]:
    """Every prepared series with its start, its preparation and its scope, page by page (`KNOWN`)."""
    found: dict[tuple[str, int], Known] = {}
    after: tuple[str, int] = ("", 0)
    while True:
        page = connection.execute(KNOWN, {"series": after[0], "step": after[1], "page": KNOWN_PAGE}).fetchall()
        found.update({(str(row[0]), int(row[1])): (row[2], row[3], str(row[4]), row[5]) for row in page})
        if len(page) < KNOWN_PAGE:
            return found
        after = (str(page[-1][0]), int(page[-1][1]))


@dataclass(frozen=True)
class _Scope:
    """What every part of one pass shares: its start (for the budget), its now, the prepared series and its counts."""

    began: float
    now: datetime
    known: dict[tuple[str, int], Known]
    done: Pass
    devices: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    """Per granted organization of an operator the devices that list each token file (`history.file_devices`)."""
    reads: dict[tuple[str, tuple[str, ...], datetime, datetime, int], list[tuple[Any, ...]]] = field(
        default_factory=dict
    )
    """An organization's samples of a piece (its span and step) and a few token files, read once per pass for every
    operator shown them."""
    left: dict[tuple[str, int], datetime] = field(default_factory=dict)
    """Per series and step the start of a computation the pass left over its budget (`REDO`)."""
    last: datetime | None = None
    """The hub time of the last pass (`PASS`): a series prepared before it was not prepared by it (`_start`)."""
    taken: set[tuple[str, int]] = field(default_factory=set)
    """The series and steps this pass prepares or leaves over its budget; a computation left on any other is
    cleared (`_forget`)."""
    unpassed: bool = False
    """No pass has stored its row yet (`PASS`): every stored series is of a pass that failed before it, which no later
    pass read the samples stored since for (`_dirty` reads back from the last pass's row only), so each is computed
    again over its whole window (Review 2 of #2028 at 46899235: a late sample of a step before that pass's now stayed
    out)."""

    def start(self, key: str, dirty: datetime | None, window: history.Query, scope: str) -> datetime:
        """Where the series `key` of the step of `window` is computed from (`_start`), taken by this pass."""
        self.taken.add((key, window.step))
        known = None if self.unpassed else self.known.get((key, window.step))
        return _start(known, dirty, window, scope, self.last)

    def leave(self, keys: list[str], step: int, start: datetime) -> None:
        """The computations of the series `keys` from `start`, left over the budget: counted, and kept for a later
        pass (`_redo`)."""
        self.done.left += len(keys)
        for key in keys:
            self.left[(key, step)] = start


def _advance_records(
    context: Any,
    scope: _Scope,
    records: dict[str, datetime | None],
    owners: dict[str, str],
    window: history.Query,
) -> None:
    """The records' series of one step (`records`: per record the earliest bucket stored since the last pass; `owners`:
    each record's owner now, the scope of its series): the advance first, by the start they share, then the first fills
    (also of a series whose record changed its owner) while the budget lasts."""
    at = summary.ms_of(scope.now)
    by_start: dict[datetime, list[str]] = {}
    for record in sorted(records):
        key = courses.record_series(record)
        start = scope.start(key, records[record], window, courses.record_scope(owners[record]))
        by_start.setdefault(start, []).append(record)
    # the shortest spans first; a span longer than a piece (a first fill, a backlog, a late old sample) under the budget
    for start in sorted(by_start, key=lambda moment: -moment.timestamp()):
        group = by_start[start]
        seconds = (window.until - start).total_seconds()
        fill = start == window.since or seconds > PIECE_SECONDS
        size = batch_size(seconds, step=window.step)
        for first in range(0, len(group), size):
            if fill and time.monotonic() - scope.began > BUDGET_SECONDS:
                scope.leave([courses.record_series(record) for record in group[first:]], window.step, start)
                break
            batch = group[first : first + size]
            span = history.Query(start, window.until, window.step)
            mine = {record: owners[record] for record in batch}
            computed: dict[str, tuple[datetime, _Parts, str]] = {
                courses.record_series(record): (start, parts, courses.record_scope(owners[record]))
                for record, parts in _record_steps(context, mine, span, at).items()
            }
            _write(context, window, scope.now, computed)
            if fill:
                scope.done.filled += len(batch)
            else:
                scope.done.advanced += len(batch)


def _advance_files(
    context: Any,
    scope: _Scope,
    user: UUID,
    rows: summary.CourseRows,
    *,
    dirty: dict[str, datetime],
    window: history.Query,
) -> None:
    """An operator's token files of one step, by the start they share, at most `FILE_BATCH` files per statement (fewer
    over a longer span or with more devices, `file_sizes`); a span longer than a piece runs under the pass's budget, as
    a record's. A file whose scope changed since its preparation (`file_scope`) is computed again over the whole window;
    `dirty`: per label the earliest bucket stored since the last pass, so only that file goes back to it."""
    by_start: dict[datetime, list[summary.Row]] = {}
    scopes: dict[str, str] = {}
    for row in rows.rows:
        label = row.key.removeprefix("operator:")
        scopes[label] = file_scope(rows.orgs, scope.devices, label)
        start = scope.start(courses.file_series(user, label), dirty.get(label), window, scopes[label])
        by_start.setdefault(start, []).append(row)
    for start in sorted(by_start, key=lambda moment: -moment.timestamp()):
        group = by_start[start]
        seconds = (window.until - start).total_seconds()
        fill = start == window.since or seconds > PIECE_SECONDS
        devices = max(
            (
                len(scope.devices.get(str(org), {}).get(row.key.removeprefix("operator:"), ())) or 1
                for org in rows.orgs
                for row in group
            ),
            default=1,
        )
        size, longest = file_sizes(seconds, devices, window.step)
        for first in range(0, len(group), size):
            if fill and time.monotonic() - scope.began > BUDGET_SECONDS:
                left = [courses.file_series(user, row.key.removeprefix("operator:")) for row in group[first:]]
                scope.leave(left, window.step, start)
                break
            batch = group[first : first + size]
            span = history.Query(start, window.until, window.step)
            computed: dict[str, tuple[datetime, _Parts, str]] = {
                courses.file_series(user, label): (start, parts, scopes[label])
                for label, parts in _file_steps(context, scope, rows, batch, span, longest=longest).items()
            }
            _write(context, window, scope.now, computed)
            if fill:
                scope.done.filled += len(batch)
            else:
                scope.done.advanced += len(batch)


def prepare_courses(context: Any) -> Pass:
    """One pass on the hub clock (module docstring)."""
    began, now = time.monotonic(), context.clock()
    done = Pass()
    with transaction(context.pool) as connection:
        # the database's time: the clock of `stored_at`, which the next pass reads back from
        seen = connection.execute("SELECT now()").fetchone()
        found = connection.execute(PASS).fetchone()
        last, discovered, passed = (found[0], bool(found[1]), found[2]) if found is not None else (None, False, None)
        known = _known(connection)
        platform = platform_state(connection, context.config.platform_root_key)
        operators = [UUID(user) for user in summary.operators(platform)]
        files = {user: summary.operator_file_rows(connection, user, platform, now) for user in operators}
        orgs = sorted({str(org) for rows in files.values() for org in rows.orgs})
        devices = {org: history.file_devices(connection, UUID(org)) for org in orgs}
    # what was stored since the last pass began, a little earlier for a transaction that committed late
    dirty, dirty_files = ({}, {}) if last is None else _dirty(context, last - timedelta(seconds=LATE_SECONDS))
    records = {key[0][2:] for key in known if key[0].startswith("r:")} | set(dirty)
    if not discovered:
        records |= set(_discovered(context))
    owners, foreign = _owners(context, sorted(records))
    # a record with a sample of another owner has no series (`OWNERS`): its course is computed by the request, and its
    # rows of no step keep it known until it has none (`_mark`)
    _mark(context, now, known, foreign)
    records &= set(owners)  # a record that is gone has no row to show its series
    records -= foreign
    scope = _Scope(began, now, known, done, devices, last=passed, unpassed=found is None)
    for step in courses.STEPS:
        window = courses.window(step, now)
        _advance_records(context, scope, {record: dirty.get(record) for record in records}, owners, window)
        for user, rows in files.items():
            _advance_files(context, scope, user, rows, dirty=dirty_files, window=window)
    # the computations left over the budget stay on their series (`REDO`), so the pass moves on: the next pass does them
    # without reading the samples that asked for them again, and what this pass did is done
    _redo(context, scope.left)
    # a computation left on a series this pass did not take up misses what this pass read as stored since: cleared, so
    # the pass that prepares the series next computes it over its whole window (`_start`)
    _forget(context, [key for key, found in known.items() if found[3] is not None and key not in scope.taken])
    with transaction(context.pool) as connection:
        connection.execute(
            PASSED, {"at": now, "seen": seen[0] if seen is not None else now, "discovered": done.left == 0}
        )
    done.seconds = time.monotonic() - began
    LOG.info(
        "subscriptions.prepare_courses advanced=%d filled=%d left=%d seconds=%.1f",
        done.advanced,
        done.filled,
        done.left,
        done.seconds,
    )
    return done
