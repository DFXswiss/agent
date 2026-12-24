"""The steps of the course of "net free" (migration 20261224090005_subscription_step; slice 1 of 3: written here, read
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
  same sample with the same figures rewrites no row. No step older than its length keeps (`KEPT`, from the sample's
  time) is written, and the record's steps older than that are removed (`EXPIRED_RECORD`).
- `write_file(connection, device, label, at, entry)`: the same per device and token file (`hub.operator_step`), with
  the read sample before it as well (a read sample beats a newer one never read) and the next read sample as the end of
  a read one's steps.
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
    "SELECT p.at, p.reading, p.state, p.fable_state FROM (SELECT s.bucket, s.at, s.reading, s.state, s.fable_state,"
    " s.owner_id FROM hub.subscription_sample s WHERE s.credential_id = %(id)s AND s.bucket <= %(bucket)s"
    " AND s.at < %(at)s ORDER BY s.bucket DESC OFFSET 0) p WHERE p.owner_id = %(owner)s"
    " ORDER BY p.bucket DESC LIMIT 1"
)
"""The newest sample of the record and owner before `at` (the bucket of `at` and older): the one function of a step's
value. The record's samples come backwards through the primary key and the owner is checked on them (`OFFSET 0` keeps
the planner from taking the owner's index `subscription_sample_owner`, which holds every record of an owner with many
and took 9 to 32 ms for an owner of 1,000 records); a record changes its owner rarely, so the scan stops at once."""
RECORD_AFTER = (
    "SELECT p.at FROM (SELECT s.bucket, s.at, s.owner_id FROM hub.subscription_sample s WHERE s.credential_id = %(id)s"
    " AND s.bucket > %(bucket)s ORDER BY s.bucket OFFSET 0) p WHERE p.owner_id = %(owner)s ORDER BY p.bucket LIMIT 1"
)
"""The record and owner's next sample after the bucket of `at`: where the steps of the sample end (the same way)."""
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


def _rows(series: Any, at: datetime, low: int, after: int | None) -> dict[str, list[Any]]:
    """The steps of every length whose end comes after `low` and no later than `after` (None: the end of the step that
    holds `at`) and that the length keeps at `at`: the newest sample before the end (`series.before`, the one
    function) and the figures it gives then."""
    summary = _summary()
    found: dict[str, list[Any]] = {"steps": [], "ts": [], "at": [], "read": [], "general": [], "fable": []}
    moment = _ms(at)
    for length in STEPS:
        size = length * 1000
        last = moment // size * size if after is None else after - size
        start = max(low // size * size, _ms(kept_from(length, at)))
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
    summary = _summary()
    params = {"id": credential, "owner": owner, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(RECORD_BEFORE, params).fetchone()
    after = connection.execute(RECORD_AFTER, params).fetchone()
    samples = [summary.record_sample(_ms(before[0]), *before[1:])] if before is not None else []
    samples.append(summary.record_sample(_ms(at), *values))
    low = samples[0].at
    rows = _rows(summary.Series(samples), at, low, None if after is None else _ms(after[0]))
    connection.execute(EXPIRED_RECORD, {"id": credential, **_expired(at)})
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


def write_file(connection: Connection, device: UUID, label: str, at: datetime, entry: dict[str, Any]) -> None:
    """The steps a token file's kept sample changes (module docstring)."""
    summary = _summary()
    read = entry["fetched_at"] is not None
    params = {"device": device, "label": label, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(FILE_BEFORE.format(read=""), params).fetchone()
    before_read = before
    if before is not None and before[1]["fetched_at"] is None:
        before_read = connection.execute(FILE_BEFORE.format(read=READ), params).fetchone()
    after = connection.execute(FILE_AFTER.format(read=READ if read else ""), params).fetchone()
    end = _ms(at) // (STEPS[-1] * 1000) * (STEPS[-1] * 1000) + STEPS[-1] * 1000
    until = _time(end + 1 if after is None else _ms(after[0]) + 1)
    rows_ = {row[0]: row for row in (before_read, before) if row is not None}
    samples = sorted((_file(row, until) for row in rows_.values()), key=lambda sample: sample.at)
    samples.append(_file((at, entry), until))
    low = _ms(before[0]) if before is not None else _ms(at)
    rows = _rows(summary.FileSeries(samples), at, low, None if after is None else _ms(after[0]))
    connection.execute(EXPIRED_FILE, {"device": device, "label": label, **_expired(at)})
    connection.execute(UPSERT_FILE, {"device": device, "label": label, **rows})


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
