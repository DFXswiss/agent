"""The steps of the course of "net free" (migration 20261224091001_subscription_step; slice 1 of 3: written here, read
by no one yet).

The course of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`, ADR-091 section 3c) shows per
subscription and step the figure of its newest sample before the step's end, evaluated at that end. One function
defines that sample: the newest sample that counts for the subscription before a time T - per record and owner the
newest one (`RECORD_BEFORE`; `summary.Series.before`), per device and token file the newest read one, else the newest
one of a device that never read the file (`FILE_BEFORE`; `summary.FileSeries.before`). A step row is that function at
the step's end with the figure the course computes from it (`summary.sample_free`, before the row's verdict); a step
the read cuts at `until` will be the same function at `until` (slice 3).

- `write_record(connection, record, owner, at, values)`: in the transaction that keeps a record's sample
  (`agent_hub.subscriptions.history.store_sample`), the steps of every length (`STEPS`) whose end comes after the
  owner's sample before it (or after this one, without such a sample) and no later than the owner's sample after it
  (without one: the end of the step that holds this one), each with the newest of these samples before its end - the
  only steps this sample can change, the gap after the sample before included, whose steps that sample wrote only up to
  the step that held it. A row takes only a sample that is not older than the one it holds (`UPSERT_RECORD`), and the
  same sample with the same figures rewrites no row. No step older than its length keeps (`KEPT`, from the time of
  the record and owner's newest sample, `RECORD_LAST`, so a late sample writes at most 1,352 steps whatever its age)
  is written, and the record's steps older than that are removed (`EXPIRED_RECORD`).
- `write_file(connection, device, label, at, entry, replaced=...)`: the same per device and token file
  (`hub.operator_step`), with the read sample before it as well (a read sample beats a newer one never read) and the
  next read sample as the end of a read one's steps - without one, the step of the file's newest sample, as a read
  sample is what `FileSeries.before` gives after it over every newer sample never read. A sample never read that
  replaced a read one of its bucket (`replaced`, `history.store_file_sample`) also sets every step that held the
  replaced one to what the stored samples give now (`RESET_FILE`).
- Every lookup of a sample reads at most two index rows (100 ms per statement, ADR-1191): the read samples of a file
  along `operator_sample_read` and an owner's samples of a record along `subscription_sample_owner_bucket`.
- `prune(connection, now, credential, device, batch=BATCH)`: the job `subscriptions.prune_steps` - the steps older than
  their length keeps of the next `batch` records after `credential` and devices after `device` (each found by one
  probe of the primary key), so a subscription no longer measured loses them too; the place to go on from.

Every length keeps its range and two lead steps (`KEPT`: 1 day of 300 s, 7 days of 1800 s, 30 days of 7200 s and 90
days of 21600 s), so a subscription keeps at most 1 352 rows (a token file per device as many).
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

RECORD_BEFORE = (
    "SELECT p.at, p.reading, p.state, p.fable_state FROM (SELECT s.credential_id, s.owner_id, s.bucket, s.at,"
    " s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE (s.credential_id, s.owner_id, s.bucket) <= (%(id)s, %(owner)s, %(bucket)s)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 2) p"
    " WHERE p.credential_id = %(id)s AND p.owner_id = %(owner)s AND p.at < %(at)s ORDER BY p.bucket DESC LIMIT 1"
)
"""The newest sample of the record and owner before `at` (the bucket of `at` and older): the one function of a step's
value. One probe of at most two rows in the order (`credential_id`, `owner_id`, `bucket`) of the index
`subscription_sample_owner_bucket` (migration 20261224091002_subscription_step_indexes), which only that index
answers, as `history.PIECE_BEFORE` of #2028 reads it; record, owner and time are checked on the rows found. Two rows,
as the bucket of `at` may hold this very sample. Along the primary key the read walked back past every sample of the
record when the owner had none yet (the first sample after a transfer: 24.6 ms cold over 8,640 samples, Review 2 of
#2448)."""
RECORD_AFTER = (
    "SELECT p.at FROM (SELECT s.credential_id, s.owner_id, s.at FROM hub.subscription_sample s"
    " WHERE (s.credential_id, s.owner_id, s.bucket) > (%(id)s, %(owner)s, %(bucket)s)"
    " ORDER BY s.credential_id, s.owner_id, s.bucket LIMIT 1) p"
    " WHERE p.credential_id = %(id)s AND p.owner_id = %(owner)s"
)
"""The record and owner's next sample after the bucket of `at`: where the steps of the sample end (one probe of one row
of the same index)."""
RECORD_LAST = (
    "SELECT p.at FROM (SELECT s.credential_id, s.owner_id, s.at FROM hub.subscription_sample s"
    " WHERE (s.credential_id, s.owner_id) <= (%(id)s, %(owner)s)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 1) p"
    " WHERE p.credential_id = %(id)s AND p.owner_id = %(owner)s"
)
"""The record and owner's newest sample, from which the steps they keep count (one probe of one row of the same
index), read for a sample with a later one."""
FILE_BEFORE = (
    "SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket <= %(bucket)s AND o.at < %(at)s ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1"
)
"""The newest sample of the device's token file before `at`, along the primary key (at most two rows: the bucket of
`at` may hold this very sample)."""
FILE_AFTER = (
    "SELECT o.at FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket > %(bucket)s ORDER BY o.device_id, o.label, o.bucket LIMIT 1"
)
"""The next sample of the device's token file after the bucket of `at` (one row of the primary key)."""
FILE_LAST = (
    "SELECT o.at FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1"
)
"""The newest sample of the device's token file (one row of the primary key)."""
READ = "(p.entry->>'fetched_at') IS NOT NULL"
FILE_BEFORE_READ = (
    "SELECT o.at, o.entry FROM (SELECT p.device_id, p.label, p.bucket, p.at, p.entry FROM hub.operator_sample p"
    f" WHERE {READ} AND (p.label, p.device_id, p.bucket) <= (%(label)s, %(device)s, %(bucket)s)"
    " ORDER BY p.label DESC, p.device_id DESC, p.bucket DESC LIMIT 2) o"
    " WHERE o.device_id = %(device)s AND o.label = %(label)s AND o.at < %(at)s ORDER BY o.bucket DESC LIMIT 1"
)
"""The newest read sample of the device's token file before `at`: one probe of at most two rows in the order (`label`,
`device_id`, `bucket`) of the partial index `operator_sample_read` (the samples read; migration
20261224091002_subscription_step_indexes, as `history.LABEL_SAMPLES` of #2028 reads it), an order the primary key does
not have, so only that index answers it; device, file and time are checked on the rows found. Along the primary key
with a filter on the entry the read walked back past every sample of a device that never reads the file (545.4 ms cold
at 25,920 samples of the file, Review 2 of #2448)."""
FILE_AFTER_READ = (
    "SELECT o.at FROM (SELECT p.device_id, p.label, p.at FROM hub.operator_sample p"
    f" WHERE {READ} AND (p.label, p.device_id, p.bucket) > (%(label)s, %(device)s, %(bucket)s)"
    " ORDER BY p.label, p.device_id, p.bucket LIMIT 1) o WHERE o.device_id = %(device)s AND o.label = %(label)s"
)
"""The next read sample of the device's token file after the bucket of `at` (one row of the same index)."""
FILE_HELD = (
    "SELECT s.step, s.ts FROM hub.operator_step s WHERE s.device_id = %(device)s AND s.label = %(label)s"
    " AND s.at = %(replaced)s AND s.read"
)
"""The steps that hold a read sample of the device's token file that a sample never read replaced in its bucket: an
index-only read of the file's steps (at most `KEPT` of each length, 1,352 rows)."""
FILE_NEWEST = (
    "SELECT DISTINCT b.bucket FROM unnest(%(ends)s::timestamptz[]) e(t) CROSS JOIN LATERAL ("
    "SELECT o.bucket FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket < e.t ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1) b"
)
"""Per step end of `ends` the bucket of the device's newest sample before it: one probe of one key of the primary key
each (a bucket before a step end holds a time before it, as the end is on the grid of the buckets)."""
FILE_SAMPLES = (
    "SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket = ANY(%(buckets)s::timestamptz[])"
)
"""The samples of the buckets `FILE_NEWEST` found (each one row of the primary key)."""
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
RESET_FILE = (
    "INSERT INTO hub.operator_step AS s (device_id, label, step, ts, at, read, general, fable)"
    f" SELECT %(device)s, %(label)s, r.step, r.ts, r.at, r.read, r.general, r.fable FROM {ROWS}"
    " ON CONFLICT (device_id, label, step, ts) DO UPDATE SET at = EXCLUDED.at, read = EXCLUDED.read,"
    " general = EXCLUDED.general, fable = EXCLUDED.fable"
    " WHERE (s.at, s.read, s.general, s.fable) IS DISTINCT FROM (EXCLUDED.at, EXCLUDED.read, EXCLUDED.general,"
    " EXCLUDED.fable)"
)
"""The steps of a replaced read sample (`FILE_HELD`) with what the stored samples give now, whatever they held: the
sample they held is gone, so the rule of `UPSERT_FILE` (a read sample beats one never read) no longer holds for them."""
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


def _rows(series: Any, newest: datetime, low: int, after: int | None, top: int) -> dict[str, list[Any]]:
    """The steps of every length whose end comes after `low` and no later than `after` (None: the end of the step that
    holds `top`) and that the length keeps at `newest`, the time of the subscription's newest sample: the newest
    sample before the end (`series.before`, the one function) and the figures it gives then. Kept from the newest
    sample, not from the sample written, so a late sample writes at most `KEPT` steps per length (1,352 together),
    whatever its age."""
    return _values(
        series,
        [
            (length, start)
            for length in STEPS
            for start in range(
                max(low // (length * 1000) * length * 1000, _ms(kept_from(length, newest))),
                (top // (length * 1000) * length * 1000 if after is None else after - length * 1000) + 1,
                length * 1000,
            )
        ],
    )


def _values(series: Any, keys: Sequence[tuple[int, int]]) -> dict[str, list[Any]]:
    """The steps `keys` (`(length, start)` in ms): the newest sample before each end (`series.before`, the one
    function) and the figures it gives then."""
    summary = _summary()
    found: dict[str, list[Any]] = {"steps": [], "ts": [], "at": [], "read": [], "general": [], "fable": []}
    for length, start in keys:
        end = start + length * 1000
        sample = series.before(end)
        found["steps"].append(length)
        found["ts"].append(_time(start))
        found["at"].append(_time(sample.at))
        found["read"].append(not isinstance(sample, summary.FileSample) or sample.entry["fetched_at"] is not None)
        found["general"].append(summary.sample_free(sample, end, False))
        found["fable"].append(summary.sample_free(sample, end, True))
    return found


def write_record(
    connection: Connection,
    credential: UUID,
    owner: UUID,
    at: datetime,
    values: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
) -> None:
    """The steps a record's kept sample changes (module docstring); `values` its reading, state and Fable state."""
    summary = _summary()
    params = {"id": credential, "owner": owner, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(RECORD_BEFORE, params).fetchone()
    after = connection.execute(RECORD_AFTER, params).fetchone()
    newest = at
    if after is not None:
        # a late sample: the steps the record and owner keep count from their newest sample
        found = connection.execute(RECORD_LAST, params).fetchone()
        newest = max(at, found[0]) if found is not None else at
    samples = [summary.record_sample(_ms(before[0]), *before[1:])] if before is not None else []
    samples.append(summary.record_sample(_ms(at), *values))
    low = samples[0].at
    rows = _rows(summary.Series(samples), newest, low, None if after is None else _ms(after[0]), _ms(at))
    connection.execute(EXPIRED_RECORD, {"id": credential, **_expired(newest)})
    connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **rows})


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


def _file(row: tuple[Any, ...], until: datetime) -> Any:
    return _summary().file_sample_of(_ms(row[0]), history.file_sample(row[0], row[1], until))


def _past(moment: int) -> datetime:
    """A time after the end of the longest step that holds `moment`: the later entries of a sample (`file_sample`)
    up to it cover every step end up to that step's."""
    size = STEPS[-1] * 1000
    return _time(moment // size * size + size + 1)


def write_file(
    connection: Connection,
    device: UUID,
    label: str,
    at: datetime,
    entry: dict[str, Any],
    *,
    replaced: datetime | None = None,
) -> None:
    """The steps a token file's kept sample changes (module docstring); `replaced`: the time of the read sample of the
    same bucket this one, never read, replaced (`history.store_file_sample`)."""
    summary = _summary()
    read = entry["fetched_at"] is not None
    params = {"device": device, "label": label, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(FILE_BEFORE, params).fetchone()
    before_read = before
    if before is not None and before[1]["fetched_at"] is None:
        before_read = connection.execute(FILE_BEFORE_READ, params).fetchone()
    after = connection.execute(FILE_AFTER_READ if read else FILE_AFTER, params).fetchone()
    newest = at
    if read or after is not None:
        # a newer sample may exist: the steps the file keeps count from its newest sample
        found = connection.execute(FILE_LAST, params).fetchone()
        newest = max(at, found[0]) if found is not None else at
    # without a later read sample, a read one is what `FileSeries.before` gives at every later step end, also over
    # newer samples never read, up to the step of the newest sample
    top = _ms(newest) if read and after is None else _ms(at)
    until = _past(top) if after is None else _time(_ms(after[0]) + 1)
    rows_ = {row[0]: row for row in (before_read, before) if row is not None}
    samples = sorted((_file(row, until) for row in rows_.values()), key=lambda sample: sample.at)
    samples.append(_file((at, entry), until))
    low = _ms(before[0]) if before is not None else _ms(at)
    rows = _rows(summary.FileSeries(samples), newest, low, None if after is None else _ms(after[0]), top)
    connection.execute(EXPIRED_FILE, {"device": device, "label": label, **_expired(newest)})
    connection.execute(UPSERT_FILE, {"device": device, "label": label, **rows})
    if replaced is not None:
        _reset_held(connection, params, replaced, before_read)


def _reset_held(connection: Connection, params: dict[str, Any], replaced: datetime, before_read: Any) -> None:
    """The steps that held a read sample that a sample never read replaced in its bucket: what `FileSeries.before`
    gives from the stored samples at each end. They held it as the newest read sample before their end, so no read
    sample lies between it and the end: an older read sample (`before_read`) gives every one of them, else the newest
    sample before each end (`FILE_NEWEST`, one probe per step) - every sample there was never read."""
    held = [(row[0], _ms(row[1])) for row in connection.execute(FILE_HELD, {**params, "replaced": replaced})]
    if not held:
        return
    last = max(start + length * 1000 for length, start in held)
    until = _past(last)
    if before_read is not None:
        found: list[tuple[Any, ...]] = [before_read]
    else:
        ends = sorted({_time(start + length * 1000) for length, start in held})
        buckets = [row[0] for row in connection.execute(FILE_NEWEST, {**params, "ends": ends})]
        found = list(connection.execute(FILE_SAMPLES, {**params, "buckets": buckets}))
    samples = sorted((_file(row, until) for row in found), key=lambda sample: sample.at)
    rows = _values(_summary().FileSeries(samples), held)
    connection.execute(RESET_FILE, {"device": params["device"], "label": params["label"], **rows})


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
