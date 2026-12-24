"""The steps of the course of "net free" (migration 20261224090005_subscription_step; slice 1 of 3: written here, read
by no one yet).

The course of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`, ADR-091 section 3c) shows per
subscription and step the figure of its newest sample before the step's end, evaluated at that end. One function
defines that sample: the newest sample that counts for the subscription before a time T - per record and owner the
newest one (`RECORD_BEFORE`; `summary.Series.before`), per device and token file the newest read one, else the newest
one of a device that never read the file (`FILE_BEFORE`; `summary.FileSeries.before`). A step row is that function at
the step's end with the figure the course computes from it (`summary.sample_free`, before the row's verdict); a step
the read cuts at `until` will be the same function at `until` (slice 3).

- The neighbours: the record's sample before and after it whoever's, one row through the primary key each
  (`NEAREST_BEFORE`, `NEAREST_AFTER`); only where that is another owner's (the record changed its owner) the owner's
  own one (`RECORD_BEFORE`, `RECORD_AFTER`, which read the record's samples on the other side).
- `write_record(connection, record, owner, at, values)`: in the transaction that keeps a record's sample
  (`agent_hub.subscriptions.history.store_sample`), the steps of every length (`STEPS`) whose end comes after the
  owner's sample before it (or after this one, without such a sample) and no later than the owner's sample after it
  (without one: the end of the step that holds this one), each with the newest of these samples before its end - the
  only steps this sample can change, the gap after the sample before included, whose steps that sample wrote only up to
  the step that held it. A row takes only a sample that is not older than the one it holds (`UPSERT_RECORD`), and the
  same sample with the same figures rewrites no row. No step older than its length keeps (`KEPT`, from the sample's
  time) is written, and the record's steps older than that are removed (`EXPIRED_RECORD`).
- `write_file(connection, device, label, at, entry)`: the same per device and token file (`hub.operator_step`), with
  the read sample before it as well (a read sample beats a newer one never read) and the next read sample as the end of
  a read one's steps.
- `prune(connection, now, credential, device, batch=BATCH)`: the job `subscriptions.prune_steps` - the steps older than
  their length keeps of the next `batch` records after `credential` and devices after `device` (each found by one
  probe of the primary key), so a subscription no longer measured loses them too; the place to go on from.
- `fill(connection, now, samples=FILL_SAMPLES)`: one step of the backfill, the job `subscriptions.fill_steps`
  (migration 20261224090006_subscription_step_fill): the steps of the samples kept before the write path existed, from
  the oldest step any length keeps at `now` on. A step reads, forwards through the primary key, the sample of one
  record the cursor `hub.subscription_step_fill` names (the one done last), the next `samples` and the one after them
  (every record first, then every token file of a device), and gives each sample the rows the write path gives it
  (`record_rows`, `file_rows`: the same function, no second computation) with its neighbours of the same owner among
  these - the one done last as the sample before the first, looked up as the write path does only at a record's first
  step or where the owner changed (for a token file the cursor keeps its newest read sample) - merged and upserted in
  one statement by the rule of the write path. A sample whose next one of its owner lies beyond the step's writes up to
  the end of its own steps, as the write path does without a next one: the steps go forwards, so that next one is done
  later with this one as the sample before it and writes the steps between. The cursor moves in the same transaction,
  so a step that fails is done again and a stopped hub goes on after the last step done. A live sample written
  meanwhile wins or is equal: the backfill's rows lose to every newer sample (`UPSERT_RECORD`, `UPSERT_FILE`), a live
  sample that commits before a step reads its samples is among them, and one that commits later writes its own steps
  with the neighbours it reads then. The backfill writes no step the write path would not keep (none older than `KEPT`
  at `now`), so the tables stay as flat as the write path keeps them.

Every length keeps its range and two lead steps (`KEPT`: 1 day of 300 s, 7 days of 1800 s, 30 days of 7200 s and 90
days of 21600 s), so a subscription keeps at most 1 352 rows (a token file per device as many).

Concurrency: two samples of one record (or token file) in the same bucket meet on the sample's primary key
(`history.UPSERT_SAMPLE`, `history.UPSERT_OPERATOR`). Two in different buckets do not: each reads its neighbours in
READ COMMITTED and would miss the other's uncommitted sample, leaving the steps between them unwritten. The not-older
rule of the upserts alone does not cover that; it rests on the callers' row locks, taken earlier in the same
transaction and held until its commit, so the second sample's lookups run after the first committed and see it: the
items of one device are ordered by its `hub.device_stream` row (`agent_hub.outbox.process`); across devices a further
or family reading holds the record's `hub.subscription_quota` row (`subscriptions.store.store_reading`,
`store_family_reading`), an own reading the owner's `hub.quota_snapshot` rows (`agent_hub.usage.outbox`), and a
snapshot of token files is one device's. A new caller of `history.store_sample` or `store_file_sample` must take such
a lock first. The backfill needs none: it writes no sample, only rows from committed samples, which the not-older rule
merges with the live ones.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history

Connection = psycopg.Connection[Any]
STEPS = (300, 1800, 7200, 21600)
"""The step lengths of the chart's ranges `24h`, `7d`, `30d` and `90d` (the lengths of `device_capacity_step`)."""
KEPT = {300: 290, 1800: 338, 7200: 362, 21600: 362}
"""The steps each length keeps up to the one that holds the newest time: its range and two lead steps."""
BATCH = 100
"""The records and the devices one pass of the sweep takes (`prune`)."""
NIL = UUID(int=0)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

NEAREST_BEFORE = (
    "SELECT s.at, s.reading, s.state, s.fable_state, s.owner_id FROM hub.subscription_sample s"
    " WHERE s.credential_id = %(id)s AND s.bucket <= %(bucket)s AND s.at < %(at)s"
    " ORDER BY s.credential_id DESC, s.bucket DESC LIMIT 1"
)
"""The record's newest sample before `at` (the bucket of `at` and older), whoever's: one row backwards through the
primary key. It is the owner's newest one - the one function of a step's value - unless the record changed its owner
since (`RECORD_BEFORE`). On 90 days of samples every 15 minutes: 1.7 to 2.7 ms cold, 0.1 ms warm."""
NEAREST_AFTER = (
    "SELECT s.at, s.owner_id FROM hub.subscription_sample s WHERE s.credential_id = %(id)s AND s.bucket > %(bucket)s"
    " ORDER BY s.credential_id, s.bucket LIMIT 1"
)
"""The record's next sample after the bucket of `at`, whoever's, the same way: where the steps of the sample end."""
RECORD_BEFORE = (
    "SELECT p.at, p.reading, p.state, p.fable_state FROM (SELECT s.bucket, s.at, s.reading, s.state, s.fable_state,"
    " s.owner_id FROM hub.subscription_sample s WHERE s.credential_id = %(id)s AND s.bucket <= %(bucket)s"
    " AND s.at < %(at)s ORDER BY s.bucket DESC OFFSET 0) p WHERE p.owner_id = %(owner)s"
    " ORDER BY p.bucket DESC LIMIT 1"
)
"""The newest sample of the record and owner before `at`, only when the record's newest one (`NEAREST_BEFORE`) is
another owner's: the record's samples from the primary key, the owner checked on them (`OFFSET 0` keeps the planner
from the owner's index `subscription_sample_owner`, 9 to 32 ms for an owner of 1,000 records). It reads every sample of
the record before `at` (a bitmap scan and a sort: 238 ms cold on 90 days of samples every 15 minutes), so it runs once
per change of the record's owner, never for every sample."""
RECORD_AFTER = (
    "SELECT p.at FROM (SELECT s.bucket, s.at, s.owner_id FROM hub.subscription_sample s WHERE s.credential_id = %(id)s"
    " AND s.bucket > %(bucket)s ORDER BY s.bucket OFFSET 0) p WHERE p.owner_id = %(owner)s ORDER BY p.bucket LIMIT 1"
)
"""The record and owner's next sample after the bucket of `at`, only when the record's next one (`NEAREST_AFTER`) is
another owner's (the same way)."""
READ = " AND (o.entry->>'fetched_at') IS NOT NULL"
FILE_BEFORE = (
    "SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket <= %(bucket)s AND o.at < %(at)s{read}"
    " ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1"
)
"""The newest sample of the device's token file before `at` (`{read}`: the newest read one)."""
FILE_AFTER = (
    "SELECT o.at FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket > %(bucket)s{read} ORDER BY o.device_id, o.label, o.bucket LIMIT 1"
)
ROWS = (
    "unnest(%(steps)s::integer[], %(ts)s::timestamptz[], %(at)s::timestamptz[], %(read)s::boolean[],"
    " %(general)s::float8[], %(fable)s::float8[]) AS r(step, ts, at, read, general, fable)"
)
SAME = "(s.general, s.fable) IS DISTINCT FROM (EXCLUDED.general, EXCLUDED.fable)"
UPSERT_RECORD = (
    "INSERT INTO hub.subscription_step AS s (credential_id, step, ts, owner_id, at, general, fable)"
    f" SELECT %(id)s, r.step, r.ts, %(owner)s, r.at, r.general, r.fable FROM {ROWS}"
    " ON CONFLICT (credential_id, step, ts, owner_id) DO UPDATE SET at = EXCLUDED.at, general = EXCLUDED.general,"
    f" fable = EXCLUDED.fable WHERE s.at < EXCLUDED.at OR (s.at = EXCLUDED.at AND {SAME})"
)
"""Every step of a sample in one statement: a row takes only a sample that is not older; the same one with the same
figures rewrites none (no dead row)."""
UPSERT_FILE = (
    "INSERT INTO hub.operator_step AS s (device_id, label, step, ts, at, read, general, fable)"
    f" SELECT %(device)s, %(label)s, r.step, r.ts, r.at, r.read, r.general, r.fable FROM {ROWS}"
    " ON CONFLICT (device_id, label, step, ts) DO UPDATE SET at = EXCLUDED.at, read = EXCLUDED.read,"
    " general = EXCLUDED.general, fable = EXCLUDED.fable WHERE (s.read, s.at) < (EXCLUDED.read, EXCLUDED.at)"
    f" OR (s.read = EXCLUDED.read AND s.at = EXCLUDED.at AND {SAME})"
)
"""The same per device and token file: a read sample beats one never read, then the newer one."""
EXPIRED = " AND ((step = 300 AND ts < %(k300)s) OR (step = 1800 AND ts < %(k1800)s) OR (step = 7200 AND ts < %(k7200)s)"
EXPIRED += " OR (step = 21600 AND ts < %(k21600)s))"
EXPIRED_RECORD = "DELETE FROM hub.subscription_step WHERE credential_id = %(id)s" + EXPIRED
EXPIRED_FILE = "DELETE FROM hub.operator_step WHERE device_id = %(device)s AND label = %(label)s" + EXPIRED
NEXT = (
    "WITH RECURSIVE found(id, n) AS ("
    "SELECT (SELECT s.{key} FROM hub.{table} s WHERE s.{key} > %(after)s ORDER BY s.{key} LIMIT 1), 1"
    " UNION ALL SELECT (SELECT s.{key} FROM hub.{table} s WHERE s.{key} > f.id ORDER BY s.{key} LIMIT 1), f.n + 1"
    " FROM found f WHERE f.id IS NOT NULL AND f.n < %(batch)s) SELECT id FROM found WHERE id IS NOT NULL"
)
"""The next `batch` records (devices) of the table after `after`, one probe of the primary key each."""
NEXT_RECORDS = NEXT.format(key="credential_id", table="subscription_step")
NEXT_DEVICES = NEXT.format(key="device_id", table="operator_step")
SWEEP_RECORDS = "DELETE FROM hub.subscription_step WHERE credential_id = ANY(%(ids)s::uuid[])" + EXPIRED
SWEEP_DEVICES = "DELETE FROM hub.operator_step WHERE device_id = ANY(%(ids)s::uuid[])" + EXPIRED
FILL_SAMPLES = 100
"""The samples one step of the backfill reads (`fill`): one record's or token file's, in the order of their buckets."""
FILL_STATE = (
    "SELECT record_id, record_bucket, records_done, device_id, label, file_bucket, file_read"
    " FROM hub.subscription_step_fill WHERE id = 1 AND NOT done FOR UPDATE SKIP LOCKED"
)
"""The cursor of the backfill, locked by the step that moves it (another hub process skips the step); no row: the
backfill has not started, is done or another process steps it."""
NEXT_RECORD = (
    "SELECT s.credential_id FROM hub.subscription_sample s WHERE s.credential_id > %(after)s"
    " ORDER BY s.credential_id LIMIT 1"
)
"""The next record with a sample, one probe of the primary key."""
RECORD_CHUNK = (
    "SELECT s.bucket, s.at, s.owner_id, s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE s.credential_id = %(id)s AND s.bucket >= %(from)s ORDER BY s.credential_id, s.bucket LIMIT %(samples)s"
)
"""The record's samples from the cursor's (the last one done, read again as the one before the step's) or from the
oldest step any length keeps on, forwards through the primary key: the step's samples and the one after them."""
NEXT_FILE = (
    "SELECT o.device_id, o.label FROM hub.operator_sample o WHERE (o.device_id, o.label) > (%(device)s, %(label)s)"
    " ORDER BY o.device_id, o.label LIMIT 1"
)
"""The next token file of a device with a sample, one probe of the primary key."""
FILE_CHUNK = (
    "SELECT o.bucket, o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket >= %(from)s ORDER BY o.device_id, o.label, o.bucket LIMIT %(samples)s"
)
"""The token file's samples the same way."""
FILE_SAMPLE = (
    "SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket = %(bucket)s"
)
"""The token file's newest read sample before the step's, by the bucket the cursor keeps (`file_read`)."""
FILL_RECORD = (
    "UPDATE hub.subscription_step_fill SET record_id = %(id)s, record_bucket = %(bucket)s, records_done = %(done)s"
    " WHERE id = 1"
)
FILL_FILE = (
    "UPDATE hub.subscription_step_fill SET device_id = %(device)s, label = %(label)s, file_bucket = %(bucket)s,"
    " file_read = %(read)s, done = %(done)s WHERE id = 1"
)


@dataclass(frozen=True)
class Pruned:
    """One pass of the sweep: the steps removed and where the next pass goes on (None: from the first)."""

    removed: int
    credential: UUID | None
    device: UUID | None


def _summary() -> Any:
    """`agent_hub.subscriptions.summary`, imported at the first write: it imports the outbox modules, which import
    `history`, which imports this module."""
    from agent_hub.subscriptions import summary  # noqa: PLC0415 - a cycle at import time (docstring)

    return summary


def _time(ms: int) -> datetime:
    return EPOCH + timedelta(milliseconds=ms)


def _ms(moment: datetime) -> int:
    """Unix ms of a time, as `summary.ms_of` counts it."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def kept_from(length: int, moment: datetime) -> datetime:
    """The oldest step of `length` kept at `moment`: `KEPT` steps up to the one that holds it."""
    size = length * 1000
    return _time((_ms(moment) // size - KEPT[length] + 1) * size)


def _expired(moment: datetime) -> dict[str, datetime]:
    return {f"k{length}": kept_from(length, moment) for length in STEPS}


def _rows(series: Any, at: datetime, low: int, after: int | None, horizon: datetime) -> dict[str, list[Any]]:
    """The steps of every length whose end comes after `low` and no later than `after` (None: the end of the step that
    holds `at`) and that the length keeps at `horizon`: the newest sample before the end (`series.before`, the one
    function) and the figures it gives then."""
    summary = _summary()
    found: dict[str, list[Any]] = {"steps": [], "ts": [], "at": [], "read": [], "general": [], "fable": []}
    moment = _ms(at)
    for length in STEPS:
        size = length * 1000
        last = moment // size * size if after is None else after - size
        start = max(low // size * size, _ms(kept_from(length, horizon)))
        while start <= last:
            end = start + size
            sample = series.before(end)
            found["steps"].append(length)
            found["ts"].append(_time(start))
            found["at"].append(_time(sample.at))
            found["read"].append(not isinstance(sample, summary.FileSample) or sample.entry["fetched_at"] is not None)
            found["general"].append(summary.sample_free(sample, end, False))
            found["fable"].append(summary.sample_free(sample, end, True))
            start += size
    return found


def write_record(
    connection: Connection,
    credential: UUID,
    owner: UUID,
    at: datetime,
    values: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
) -> None:
    """The steps a record's kept sample changes (module docstring); `values` its reading, state and Fable state."""
    params = {"id": credential, "owner": owner, "at": at, "bucket": bucket_start(at)}
    rows = record_rows(_before(connection, params), at, values, _after(connection, params), at)
    connection.execute(EXPIRED_RECORD, {"id": credential, **_expired(at)})
    connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **rows})


def _before(connection: Connection, params: dict[str, Any]) -> tuple[Any, ...] | None:
    """The owner's newest sample of the record before `params["at"]`: the record's newest (`NEAREST_BEFORE`), else -
    another owner's - the owner's own one from before (`RECORD_BEFORE`)."""
    found = connection.execute(NEAREST_BEFORE, params).fetchone()
    if found is None:
        return None
    if found[4] == params["owner"]:
        return tuple(found[:4])
    other = connection.execute(RECORD_BEFORE, params).fetchone()
    return None if other is None else tuple(other)


def _after(connection: Connection, params: dict[str, Any]) -> datetime | None:
    """The time of the owner's next sample of the record after the bucket of `params["at"]`, the same way."""
    found = connection.execute(NEAREST_AFTER, params).fetchone()
    if found is None:
        return None
    row = found if found[1] == params["owner"] else connection.execute(RECORD_AFTER, params).fetchone()
    if row is None:
        return None
    moment: datetime = row[0]
    return moment


def record_rows(
    before: Sequence[Any] | None,
    at: datetime,
    values: Sequence[dict[str, Any]],
    after: datetime | None,
    horizon: datetime,
) -> dict[str, list[Any]]:
    """The steps a record's sample at `at` changes (module docstring) and their figures, given the owner's sample
    before it (`(at, reading, state, fable_state)`, None without) and the time of the one after it (None without),
    from the first step `horizon` keeps on: what `write_record` writes (`horizon` the sample's time) and the backfill
    (`fill`, `horizon` its pass's time)."""
    summary = _summary()
    samples = [summary.record_sample(_ms(before[0]), *before[1:])] if before is not None else []
    samples.append(summary.record_sample(_ms(at), *values))
    return _rows(summary.Series(samples), at, samples[0].at, None if after is None else _ms(after), horizon)


def put_record(connection: Connection, credential: UUID, owner: UUID, rows: Sequence[tuple[Any, ...]]) -> None:
    """Upsert given steps `(step, ts, at, general, fable)` of a record and owner by the rule of `UPSERT_RECORD`."""
    found = {
        "steps": [row[0] for row in rows],
        "ts": [row[1] for row in rows],
        "at": [row[2] for row in rows],
        "read": [True for _row in rows],
        "general": [row[3] for row in rows],
        "fable": [row[4] for row in rows],
    }
    connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **found})


def _file(row: Sequence[Any], until: datetime) -> Any:
    return _summary().file_sample_of(_ms(row[0]), history.file_sample(row[0], row[1], until))


def write_file(connection: Connection, device: UUID, label: str, at: datetime, entry: dict[str, Any]) -> None:
    """The steps a token file's kept sample changes (module docstring)."""
    read = entry["fetched_at"] is not None
    params = {"device": device, "label": label, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(FILE_BEFORE.format(read=""), params).fetchone()
    before_read = before
    if before is not None and before[1]["fetched_at"] is None:
        before_read = connection.execute(FILE_BEFORE.format(read=READ), params).fetchone()
    after = connection.execute(FILE_AFTER.format(read=READ if read else ""), params).fetchone()
    rows = file_rows(before, before_read, at, entry, None if after is None else after[0], horizon=at)
    connection.execute(EXPIRED_FILE, {"device": device, "label": label, **_expired(at)})
    connection.execute(UPSERT_FILE, {"device": device, "label": label, **rows})


def file_rows(
    before: Sequence[Any] | None,
    before_read: Sequence[Any] | None,
    at: datetime,
    entry: dict[str, Any],
    after: datetime | None,
    *,
    horizon: datetime,
) -> dict[str, list[Any]]:
    """The steps a token file's sample at `at` changes and their figures, given the device's sample of the file before
    it and the newest read one before it (`(at, entry)`, None without; the same row when the one before was read) and
    the time of the one after it (the next read one for a read sample; None without), from the first step `horizon`
    keeps on: what `write_file` writes and the backfill (`fill`), as `record_rows`."""
    summary = _summary()
    end = _ms(at) // (STEPS[-1] * 1000) * (STEPS[-1] * 1000) + STEPS[-1] * 1000
    until = _time(end + 1 if after is None else _ms(after) + 1)
    rows_ = {row[0]: row for row in (before_read, before) if row is not None}
    samples = sorted((_file(row, until) for row in rows_.values()), key=lambda sample: sample.at)
    samples.append(_file((at, entry), until))
    low = _ms(before[0]) if before is not None else _ms(at)
    return _rows(summary.FileSeries(samples), at, low, None if after is None else _ms(after), horizon)


def prune(
    connection: Connection, now: datetime, credential: UUID | None, device: UUID | None, *, batch: int = BATCH
) -> Pruned:
    """One pass of the sweep (module docstring)."""
    removed = 0
    places: list[UUID | None] = []
    for after, nexts, sweep in ((credential, NEXT_RECORDS, SWEEP_RECORDS), (device, NEXT_DEVICES, SWEEP_DEVICES)):
        ids = [row[0] for row in connection.execute(nexts, {"after": after or NIL, "batch": batch})]
        if ids:
            removed += connection.execute(sweep, {"ids": ids, **_expired(now)}).rowcount
        places.append(ids[-1] if len(ids) == batch else None)
    return Pruned(removed, places[0], places[1])


Found = dict[tuple[int, datetime], tuple[datetime, bool, float | None, float | None]]


def _merge(found: Found, rows: dict[str, list[Any]]) -> None:
    """Add the rows of one sample to those of a step of the backfill by the rule of the upserts: a row takes only a
    sample that is not older (a read one before one never read); the same sample gives the same figures."""
    for key in zip(rows["steps"], rows["ts"], rows["at"], rows["read"], rows["general"], rows["fable"], strict=True):
        length, ts, at, read, general, fable = key
        known = found.get((length, ts))
        if known is None or (known[1], known[0]) < (read, at):
            found[(length, ts)] = (at, read, general, fable)


def _columns(found: Found) -> dict[str, list[Any]]:
    keys = sorted(found)
    return {
        "steps": [key[0] for key in keys],
        "ts": [key[1] for key in keys],
        "at": [found[key][0] for key in keys],
        "read": [found[key][1] for key in keys],
        "general": [found[key][2] for key in keys],
        "fable": [found[key][3] for key in keys],
    }


def fill(connection: Connection, now: datetime, *, samples: int = FILL_SAMPLES) -> int | None:
    """One step of the backfill (module docstring) in the caller's transaction: the next `samples` samples of one
    record after the cursor (then of one token file, once every record is done) and the steps each of them writes
    through `record_rows` / `file_rows`, upserted by the rule of the write path, with the cursor moved in the same
    transaction. The rows written (0 for a step that only moves to the next record or file); None when nothing is left,
    the backfill has not started or another process holds its cursor."""
    state = connection.execute(FILL_STATE).fetchone()
    if state is None:
        return None
    record, bucket, records_done, device, label, file_bucket, file_read = state
    start = kept_from(STEPS[-1], now)
    if not records_done:
        return _fill_record(connection, now, (record, bucket), start=start, samples=samples)
    return _fill_file(connection, now, (device, label, file_bucket, file_read), start=start, samples=samples)


def _window(
    rows: list[tuple[Any, ...]], bucket: datetime | None, samples: int
) -> tuple[tuple[Any, ...] | None, list[tuple[Any, ...]], tuple[Any, ...] | None]:
    """A step's samples from the rows of `RECORD_CHUNK` / `FILE_CHUNK`: the one done last (the cursor's, None at the
    first step of a record or file), at most `samples` to do, and the one after them (None: the last was the newest)."""
    context = rows[0] if bucket is not None and rows and rows[0][0] == bucket else None
    work = rows[1:] if context is not None else rows
    return context, work[:samples], work[samples] if len(work) > samples else None


def _fill_record(
    connection: Connection,
    now: datetime,
    place: tuple[UUID | None, datetime | None],
    *,
    start: datetime,
    samples: int,
) -> int:
    record, bucket = place
    if record is None:
        first = connection.execute(NEXT_RECORD, {"after": NIL}).fetchone()
        if first is None:
            connection.execute(FILL_RECORD, {"id": None, "bucket": None, "done": True})
            return 0
        record = first[0]
    rows = connection.execute(RECORD_CHUNK, {"id": record, "from": bucket or start, "samples": samples + 2}).fetchall()
    context, work, beyond = _window(rows, bucket, samples)
    if not work:
        following = connection.execute(NEXT_RECORD, {"after": record}).fetchone()
        going = record if following is None else following[0]
        connection.execute(FILL_RECORD, {"id": going, "bucket": None, "done": following is None})
        return 0
    owners: dict[UUID, list[tuple[Any, ...]]] = {}
    for row in work:
        owners.setdefault(row[2], []).append(row)
    written = 0
    for owner, group in owners.items():
        # the owner's sample before the first: the one done last when it is the owner's, else looked up (the first
        # step of a record, or a record that changed its owner)
        if context is not None and context[2] == owner:
            before: Sequence[Any] | None = (context[1], *context[3:])
        else:
            before = _before(connection, {"id": record, "owner": owner, "at": group[0][1], "bucket": group[0][0]})
        # the owner's next sample after the last: the one after the step's when it is the owner's; else a later step
        # writes from that sample on, with this one as the sample before it (the steps go forwards)
        after = beyond[1] if beyond is not None and beyond[2] == owner else None
        found: Found = {}
        for index, row in enumerate(group):
            previous = before if index == 0 else (group[index - 1][1], *group[index - 1][3:])
            following = group[index + 1][1] if index + 1 < len(group) else after
            _merge(found, record_rows(previous, row[1], row[3:], following, now))
        written += connection.execute(UPSERT_RECORD, {"id": record, "owner": owner, **_columns(found)}).rowcount
    connection.execute(FILL_RECORD, {"id": record, "bucket": work[-1][0], "done": False})
    return int(written)


def _fill_file(
    connection: Connection,
    now: datetime,
    place: tuple[UUID | None, str | None, datetime | None, datetime | None],
    *,
    start: datetime,
    samples: int,
) -> int:
    device, label, bucket, read_bucket = place
    if device is None:
        first = connection.execute(NEXT_FILE, {"device": NIL, "label": ""}).fetchone()
        if first is None:
            connection.execute(FILL_FILE, {"device": None, "label": None, "bucket": None, "read": None, "done": True})
            return 0
        device, label = first
    rows = connection.execute(
        FILE_CHUNK, {"device": device, "label": label, "from": bucket or start, "samples": samples + 2}
    ).fetchall()
    context, work, beyond = _window(rows, bucket, samples)
    if not work:
        following = connection.execute(NEXT_FILE, {"device": device, "label": label}).fetchone()
        going = (device, label) if following is None else (following[0], following[1])
        moved = {"device": going[0], "label": going[1], "bucket": None, "read": None, "done": following is None}
        connection.execute(FILL_FILE, moved)
        return 0
    file = {"device": device, "label": label}
    previous: Sequence[Any] | None
    previous_read: Sequence[Any] | None
    if context is not None:
        # the sample done last, and the newest read one by the bucket the cursor keeps
        previous = context[1:]
        previous_read = previous if context[2]["fetched_at"] is not None else None
        if previous_read is None and read_bucket is not None:
            previous_read = connection.execute(FILE_SAMPLE, {**file, "bucket": read_bucket}).fetchone()
    else:
        # the first step of the file: the samples before the oldest kept step, looked up as the write path does
        params = {**file, "at": work[0][1], "bucket": work[0][0]}
        previous = connection.execute(FILE_BEFORE.format(read=""), params).fetchone()
        previous_read = previous
        if previous is not None and previous[1]["fetched_at"] is None:
            previous_read = connection.execute(FILE_BEFORE.format(read=READ), params).fetchone()
    # the time of the next read sample in the step after each of its samples, from the last one backwards
    next_read: list[datetime | None] = [None] * len(work)
    upcoming: datetime | None = None
    for index in range(len(work) - 1, -1, -1):
        next_read[index] = upcoming
        if work[index][2]["fetched_at"] is not None:
            upcoming = work[index][1]
    after = None if beyond is None else beyond[1]
    found: Found = {}
    for index, (_bucket, at, entry) in enumerate(work):
        read = entry["fetched_at"] is not None
        # a read sample's steps end at the next read one; beyond the step's samples at the next one, whose step writes
        # on with this one as the read sample before it (the steps go forwards)
        following = next_read[index] if read else None
        if following is None:
            following = work[index + 1][1] if index + 1 < len(work) else after
        _merge(found, file_rows(previous, previous_read, at, entry, following, horizon=now))
        previous = (at, entry)
        if read:
            previous_read = previous
    written = connection.execute(UPSERT_FILE, {**file, **_columns(found)}).rowcount
    kept_read = None if previous_read is None else bucket_start(previous_read[0])
    connection.execute(FILL_FILE, {**file, "bucket": work[-1][0], "read": kept_read, "done": False})
    return int(written)
