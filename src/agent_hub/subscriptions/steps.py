"""The steps of the course of "net free" (migration 20261224091001_subscription_step; written here, read by the course
of the summary, `agent_hub.subscriptions.stepcourse`).

The course of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`, ADR-091 section 3c) shows per
subscription and step the figure of its newest sample before the step's end, evaluated at that end. One function
defines that sample: the newest sample that counts for the subscription before a time T - per record and owner the
newest one (`RECORD_BEFORE`; `summary.Series.before`), per device and token file the newest read one, else the newest
one of a device that never read the file (`FILE_BEFORE`; `summary.FileSeries.before`). A step row is that function at
the step's end with the figure the course computes from it (`summary.sample_free`, before the row's verdict).

After its newest sample a subscription has no step row, and the step that holds now shows the figure of now, not of its
end. Both are the newest sample's figure at a time after it, which changes only at the sample's own times
(`summary.thresholds`): the write path keeps it as the stretches between them (`stretches`), per record and owner in
`hub.subscription_newest`, per device, token file and whether the sample read it in `hub.operator_newest` (migration
20261224221700_subscription_newest, ADR-2721). So the read of the course takes prepared rows only (`stepcourse`). A
sample writes its row only when no later one of its owner (its file; for a read sample no later read one) is stored,
and a row takes only a sample that is not older; a sample never read that replaced a read one of its bucket takes the
file's newest read row back to the read sample before it.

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
- `record_rows` and `file_rows` compute those rows from the samples given: the one function both the write path and
  the backfill use.
- Every lookup of a sample reads at most two index rows (100 ms per statement, ADR-1191): the read samples of a file
  along `operator_sample_read` and an owner's samples of a record along `subscription_sample_owner_bucket`.
- `prune(connection, now, credential, device, batch=BATCH)`: the job `subscriptions.prune_steps` - the steps older than
  their length keeps of the next `batch` records after `credential` and devices after `device` (each found by one
  probe of the primary key), so a subscription no longer measured loses them too; the place to go on from.
- `fill(connection, now, samples=FILL_SAMPLES)`: one step of the backfill, the job `subscriptions.fill_steps`
  (migration 20261224093006_subscription_step_fill): the steps of the samples kept before the write path existed, from
  the oldest step any length keeps at `now` on. A step reads, forwards through the primary key, the sample of one
  record the cursor `hub.subscription_step_fill` names (the one done last), the next `samples` and the one after them
  (every record first, then every token file of a device), and gives each sample the rows the write path gives it
  (`record_rows`, `file_rows`: the same function, no second computation) with its neighbours of the same owner among
  these - the one done last as the sample before the first, looked up as the write path does only at a record's first
  step or where the owner changed (for a token file the cursor keeps its newest read sample) - merged and upserted in
  one statement by the rule of the write path. A sample whose next one of its owner lies beyond the step's writes up to
  the end of its own steps, as the write path does without a next one: the steps go forwards, so that next one is done
  later with this one as the sample before it and writes the steps between (for a token file a sample never read after
  a read one writes the read one's steps on, as it does in the write path). The cursor moves in the same transaction,
  so a step that fails is done again and a stopped hub goes on after the last step done. A live sample written
  meanwhile wins or is equal: the backfill's rows lose to every newer sample (`UPSERT_RECORD`, `UPSERT_FILE`), a live
  sample that commits before a step reads its samples is among them, and one that commits later writes its own steps
  with the neighbours it reads then. The backfill writes no step the write path would not keep (none older than `KEPT`
  at `now`), so the tables stay as flat as the write path keeps them. Once the steps are done, further steps write the
  rows of the newest samples kept before (`_fill_newest`): backwards through the owner index of the samples (the
  primary key of the token files' samples) from the last pair of record and owner (device and file) done, whose next
  row is the newest sample of the pair before it - one probe of one row, one pair per step: a step holds no row of
  another pair, so it never waits in a circle with a write that stores several samples in its own order.

- `check_newest(connection, place)`: one step of the check after each start of the hub, the job
  `subscriptions.check_newest`: the newest rows of every pair again from the stored samples, with the functions of the
  backfill (`_newest_record`, `_newest_file`) and a place in the process. A hub of an older release that ran once more
  on this database kept samples without them; the check brings the rows up to those samples.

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
merges with the live ones - but for a token file, whose read sample one never read may replace: a step writes a
file's rows only while it holds the device's `hub.device_stream` row and the read samples it used are still stored
(`_hold_file`). A deletion of samples does: a step that read them writes their steps after the deletion
looked, so the deletion of an orphaned registration (`agent_hub.auth.jobs.USER_ROWS`) locks the cursor row first,
which a step holds from `FILL_STATE` to its commit (the migration seeds the row, so it is always there): the deletion
waits for at most the one step in progress and then sees its rows, and a later step skips the locked row and then finds
none of the deleted samples. A finished backfill locks nothing (`FILL_STATE` reads only a row not `done`).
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
LAST = UUID(int=2**128 - 1)
"""After every ID: where the backfill of the newest samples begins, backwards."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
FOREVER = datetime(9999, 12, 31, tzinfo=UTC)
"""An end after every reset: the figures of a newest sample have none (`stretches`)."""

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
_NEWEST_SET = (
    " DO UPDATE SET at = EXCLUDED.at, starts = EXCLUDED.starts, general = EXCLUDED.general, fable = EXCLUDED.fable"
    " WHERE s.at < EXCLUDED.at OR (s.at = EXCLUDED.at AND (s.starts, s.general, s.fable) IS DISTINCT FROM"
    " (EXCLUDED.starts, EXCLUDED.general, EXCLUDED.fable))"
)
_NEWEST_VALUES = "%(at)s, %(starts)s::timestamptz[], %(general)s::float8[], %(fable)s::float8[])"
NEWEST_RECORD = (
    "INSERT INTO hub.subscription_newest AS s (credential_id, owner_id, at, starts, general, fable)"
    f" VALUES (%(id)s, %(owner)s, {_NEWEST_VALUES} ON CONFLICT (credential_id, owner_id){_NEWEST_SET}"
)
"""The figures of a record and owner's newest sample from its time on (`stretches`): a row takes only a sample that is
not older, and the same one with the same figures rewrites none."""
NEWEST_FILE = (
    "INSERT INTO hub.operator_newest AS s (device_id, label, read, at, starts, general, fable)"
    f" VALUES (%(device)s, %(label)s, %(read)s, {_NEWEST_VALUES} ON CONFLICT (device_id, label, read){_NEWEST_SET}"
)
"""The same per device, token file and whether the sample read the file."""
REPLACED_FILE = (
    "DELETE FROM hub.operator_newest WHERE device_id = %(device)s AND label = %(label)s AND read AND at = %(replaced)s"
)
"""The newest read row of a token file whose sample one never read replaced in its bucket."""
GONE_FILE = (
    "DELETE FROM hub.operator_newest WHERE device_id = %(device)s AND label = %(label)s AND read AND at > %(at)s"
)
"""The newest read row of a token file of a later time than its newest stored read sample (`at`): its sample is gone."""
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
FILLED = "SELECT done AND newest_done FROM hub.subscription_step_fill WHERE id = 1"
"""Whether every sample kept before the write path has its steps and its newest row (no row: not started)."""
FILL_STATE = (
    "SELECT record_id, record_bucket, records_done, device_id, label, file_bucket, file_read, done,"
    " newest_record, newest_owner, newest_records_done, newest_device, newest_label,"
    " pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.subscription_step_fill WHERE id = 1 AND NOT (done AND newest_done) FOR UPDATE SKIP LOCKED"
)
"""The cursor of the backfill, locked by the step that moves it (another hub process, or the deletion of
`auth.jobs.USER_ROWS` holding the row, makes the step skip); no row: the backfill is done or the row is locked. The
step's transaction commits without waiting for the disk (`synchronous_commit` off for it alone, as a step of
`agent_hub.reports.projection`): its rows and the cursor change together, so a crash of the database before the next
flush of the write-ahead log forgets the step as a whole, and it is done again."""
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
DEVICE_LOCK = "SELECT 1 FROM hub.device_stream WHERE device_id = %(device)s FOR UPDATE SKIP LOCKED"
"""The row by which the pushes of one device follow each other (`agent_hub.outbox.process`); none while one runs."""
DEVICE_KNOWN = "SELECT 1 FROM hub.device_stream WHERE device_id = %(device)s"
"""Whether the device has that row at all: one without it never pushed, so nothing can replace its samples."""
FILE_STILL = (
    "SELECT count(*) FROM unnest(%(buckets)s::timestamptz[], %(ats)s::timestamptz[]) g(bucket, at)"
    " JOIN hub.operator_sample p ON p.device_id = %(device)s AND p.label = %(label)s AND p.bucket = g.bucket"
    f" AND p.at = g.at AND {READ}"
)
"""How many of the given read samples of the token file are still stored (one probe of the primary key each)."""
FILL_RECORD = (
    "UPDATE hub.subscription_step_fill SET record_id = %(id)s, record_bucket = %(bucket)s, records_done = %(done)s"
    " WHERE id = 1"
)
FILL_FILE = (
    "UPDATE hub.subscription_step_fill SET device_id = %(device)s, label = %(label)s, file_bucket = %(bucket)s,"
    " file_read = %(read)s, done = %(done)s WHERE id = 1"
)
PREVIOUS_RECORD = (
    "SELECT s.credential_id, s.owner_id, s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE (s.credential_id, s.owner_id) < (%(id)s, %(owner)s)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 1"
)
"""The newest sample of the record and owner before the given pair: one row of `subscription_sample_owner_bucket`."""
PREVIOUS_FILE = (
    "SELECT o.device_id, o.label, o.at, o.entry FROM hub.operator_sample o"
    " WHERE (o.device_id, o.label) < (%(device)s, %(label)s)"
    " ORDER BY o.device_id DESC, o.label DESC, o.bucket DESC LIMIT 1"
)
"""The newest sample of the device and token file before the given pair: one row of the primary key."""
FILL_NEWEST_RECORD = (
    "UPDATE hub.subscription_step_fill SET newest_record = %(id)s, newest_owner = %(owner)s,"
    " newest_records_done = %(done)s WHERE id = 1"
)
FILL_NEWEST_FILE = (
    "UPDATE hub.subscription_step_fill SET newest_device = %(device)s, newest_label = %(label)s,"
    " newest_done = %(done)s WHERE id = 1"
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


def _rows(
    series: Any, at: datetime, low: int, after: int | None, *, horizon: datetime, top: int | None = None
) -> dict[str, list[Any]]:
    """The steps of every length whose end comes after `low` and no later than `after` (None: the end of the step that
    holds `top`, by default `at`) and that the length keeps at `horizon`: the newest sample before the end
    (`series.before`, the one function) and the figures it gives then."""
    newest = _ms(at) if top is None else top
    return _values(
        series,
        [
            (length, start)
            for length in STEPS
            for start in range(
                max(low // (length * 1000) * length * 1000, _ms(kept_from(length, horizon))),
                (newest // (length * 1000) * length * 1000 if after is None else after - length * 1000) + 1,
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


def stretches(sample: Any) -> dict[str, Any]:
    """The figures `sample` gives from its time on (module docstring): `starts`, the first its own time, and per start
    the figure with the switch "Fable" off and on until the next one. A figure changes only at a threshold of the
    sample (`summary.thresholds`), which counts as passed at its own time (`summary.sample_free`); a threshold that
    changes neither figure begins no stretch."""
    summary = _summary()
    starts: list[datetime] = []
    general: list[float | None] = []
    fable: list[float | None] = []
    for start in [sample.at, *(mark for mark in summary.thresholds(sample) if mark > sample.at)]:
        off, on = summary.sample_free(sample, start, False), summary.sample_free(sample, start, True)
        if starts and (off, on) == (general[-1], fable[-1]):
            continue
        starts.append(_time(start))
        general.append(off)
        fable.append(on)
    return {"at": _time(sample.at), "starts": starts, "general": general, "fable": fable}


def _put_newest_file(connection: Connection, file: dict[str, Any], row: Sequence[Any]) -> int:
    """The newest row of a token file's sample `(at, entry)` (`NEWEST_FILE`); how many rows changed."""
    read = row[1]["fetched_at"] is not None
    values = {**file, "read": read, **stretches(_file(row, FOREVER))}
    return connection.execute(NEWEST_FILE, values).rowcount


def write_record(
    connection: Connection,
    credential: UUID,
    owner: UUID,
    at: datetime,
    values: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
) -> None:
    """The steps a record's kept sample changes (module docstring); `values` its reading, state and Fable state."""
    params = {"id": credential, "owner": owner, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(RECORD_BEFORE, params).fetchone()
    after = connection.execute(RECORD_AFTER, params).fetchone()
    newest = at
    if after is not None:
        # a late sample: the steps the record and owner keep count from their newest sample
        found = connection.execute(RECORD_LAST, params).fetchone()
        newest = max(at, found[0]) if found is not None else at
    rows = record_rows(before, at, values, None if after is None else after[0], horizon=newest)
    connection.execute(EXPIRED_RECORD, {"id": credential, **_expired(newest)})
    connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **rows})
    if after is None:
        sample = _summary().record_sample(_ms(at), *values)
        connection.execute(NEWEST_RECORD, {"id": credential, "owner": owner, **stretches(sample)})


def record_rows(
    before: Sequence[Any] | None,
    at: datetime,
    values: Sequence[dict[str, Any]],
    after: datetime | None,
    *,
    horizon: datetime,
) -> dict[str, list[Any]]:
    """The steps a record's sample at `at` changes (module docstring) and their figures, given the owner's sample
    before it (`(at, reading, state, fable_state)`, None without) and the time of the one after it (None without),
    from the first step `horizon` keeps on: what `write_record` writes (`horizon` the sample's time) and the backfill
    (`fill`, `horizon` its pass's time)."""
    summary = _summary()
    samples = [summary.record_sample(_ms(before[0]), *before[1:])] if before is not None else []
    samples.append(summary.record_sample(_ms(at), *values))
    return _rows(summary.Series(samples), at, samples[0].at, None if after is None else _ms(after), horizon=horizon)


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
    top = _ms(newest) if read and after is None else None
    after_at = None if after is None else after[0]
    rows = file_rows(before, before_read, at, entry, after_at, horizon=newest, top=top)
    connection.execute(EXPIRED_FILE, {"device": device, "label": label, **_expired(newest)})
    connection.execute(UPSERT_FILE, {"device": device, "label": label, **rows})
    file = {"device": device, "label": label}
    if after is None:
        _put_newest_file(connection, file, (at, entry))
    if replaced is not None:
        _reset_held(connection, params, replaced, before_read)
        gone = connection.execute(REPLACED_FILE, {**file, "replaced": replaced}).rowcount
        if gone and before_read is not None:
            _put_newest_file(connection, file, before_read)


def file_rows(
    before: Sequence[Any] | None,
    before_read: Sequence[Any] | None,
    at: datetime,
    entry: dict[str, Any],
    after: datetime | None,
    *,
    horizon: datetime,
    top: int | None = None,
) -> dict[str, list[Any]]:
    """The steps a token file's sample at `at` changes and their figures, given the device's sample of the file before
    it and the newest read one before it (`(at, entry)`, None without; the same row when the one before was read), the
    time of the one after it (the next read one for a read sample; None without) and, without one, the time in ms of
    the step up to which it writes (`top`, the file's newest sample for a read one; None: its own), from the first step
    `horizon` keeps on: what `write_file` writes and the backfill (`fill`), as `record_rows`."""
    summary = _summary()
    until = _past(_ms(at) if top is None else top) if after is None else _time(_ms(after) + 1)
    rows_ = {row[0]: row for row in (before_read, before) if row is not None}
    samples = sorted((_file(row, until) for row in rows_.values()), key=lambda sample: sample.at)
    samples.append(_file((at, entry), until))
    low = _ms(before[0]) if before is not None else _ms(at)
    after_ms = None if after is None else _ms(after)
    return _rows(summary.FileSeries(samples), at, low, after_ms, horizon=horizon, top=top)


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
    transaction; once all of them are done, the rows of the next newest sample (`_fill_newest`). The
    rows written (0 for a step that only moves to the next record or file); None when nothing is left, the backfill has
    not started or another process holds its cursor."""
    state = connection.execute(FILL_STATE).fetchone()
    if state is None:
        return None
    record, bucket, records_done, device, label, file_bucket, file_read, done = state[:8]
    if done:
        return _fill_newest(connection, state[8:13])
    start = kept_from(STEPS[-1], now)
    if not records_done:
        return _fill_record(connection, now, (record, bucket), start=start, samples=samples)
    return _fill_file(connection, now, (device, label, file_bucket, file_read), start=start, samples=samples)


def _hold_file(connection: Connection, file: dict[str, Any], samples: Sequence[Sequence[Any]]) -> bool:
    """Whether a step of the backfill may write the rows it computed from `samples` (`(at, entry)`) of a token file:
    no push of the device runs, none starts before the step's commit (`DEVICE_LOCK`), and every read sample among
    them is still stored. A sample never read that replaced a read one of its bucket took the read one's rows back
    already (`write_file`), and a read sample beats one never read, so rows written from the replaced one would
    stay. When not, the step writes nothing and leaves its cursor: the next one reads the samples again. The lock
    comes after the computation, so a push waits at most for the step's last statements."""
    if connection.execute(DEVICE_LOCK, file).fetchone() is None and connection.execute(DEVICE_KNOWN, file).fetchone():
        return False
    ats = sorted({row[0] for row in samples if row[1]["fetched_at"] is not None})
    probe = {**file, "ats": ats, "buckets": [bucket_start(at) for at in ats]}
    found = connection.execute(FILE_STILL, probe).fetchone()
    return found is not None and found[0] == len(ats)


def _fill_newest(connection: Connection, place: Sequence[Any]) -> int:
    """One step of the newest samples' rows (module docstring): of the record and owner before the cursor, then,
    once none is left, of the device and token file. A token file whose newest sample was never read also gets the
    row of its newest read one (`FILE_BEFORE_READ`). The rows are those of the write path (`stretches`) and lose to
    every newer sample it wrote meanwhile."""
    record, owner, records_done, device, label = place
    if not records_done:
        pair, written = _newest_record(connection, record, owner)
        if pair is None:
            connection.execute(FILL_NEWEST_RECORD, {"id": record, "owner": owner, "done": True})
            return 0
        connection.execute(FILL_NEWEST_RECORD, {**pair, "done": False})
        return written
    file, changed = _newest_file(connection, device, label)
    if file is None:
        connection.execute(FILL_NEWEST_FILE, {"device": device, "label": label, "done": True})
    elif changed is not None:
        connection.execute(FILL_NEWEST_FILE, {**file, "done": False})
    return changed or 0


def _newest_record(
    connection: Connection, record: UUID | None, owner: UUID | None
) -> tuple[dict[str, Any] | None, int]:
    """The newest row of the pair of record and owner before the given one (None: of the last pair), written from its
    newest sample: the pair (None: there is none before) and how many rows changed."""
    found = connection.execute(PREVIOUS_RECORD, {"id": record or LAST, "owner": owner or LAST}).fetchone()
    if found is None:
        return None, 0
    pair = {"id": found[0], "owner": found[1]}
    sample = _summary().record_sample(_ms(found[2]), *found[3:])
    return pair, connection.execute(NEWEST_RECORD, {**pair, **stretches(sample)}).rowcount


def _newest_file(
    connection: Connection, device: UUID | None, label: str | None
) -> tuple[dict[str, Any] | None, int | None]:
    """The same of the device and token file before the given one, with the row of its newest read sample; the number is
    None when the step may not write now (`_hold_file`). A row of a read sample that is no longer stored goes first
    (`GONE_FILE`): one never read replaced it, and its row would beat every read sample before it."""
    found = connection.execute(PREVIOUS_FILE, {"device": device or LAST, "label": label or ""}).fetchone()
    if found is None:
        return None, 0
    file = {"device": found[0], "label": found[1]}
    samples = [found[2:]]
    if found[3]["fetched_at"] is None:
        newest = {**file, "at": found[2], "bucket": bucket_start(found[2])}
        read = connection.execute(FILE_BEFORE_READ, newest).fetchone()
        if read is not None:
            samples.append(read)
    if not _hold_file(connection, file, samples):
        return file, None
    last = samples[-1]
    connection.execute(GONE_FILE, {**file, "at": EPOCH if last[1]["fetched_at"] is None else last[0]})
    return file, sum(_put_newest_file(connection, file, sample) for sample in samples)


@dataclass(frozen=True)
class Checked:
    """Where the check of the newest rows goes on (`check_newest`): the pair of record and owner done last, once all of
    them are done the device and token file; `done` when none is left."""

    record: UUID | None = None
    owner: UUID | None = None
    records_done: bool = False
    device: UUID | None = None
    label: str | None = None
    done: bool = False


def check_newest(connection: Connection, place: Checked) -> tuple[Checked, int]:
    """One step of the check of the newest rows after a start of the hub (the job `subscriptions.check_newest`): the
    row of the next pair after `place`, as the backfill writes it; where to go on and how many rows changed. A hub of
    the release before the migration 20261224221700_subscription_newest that ran once more on this database (a
    rollback) kept samples without these rows (ADR-906 section 12, invariant 6). A pair whose rows are right changes
    none."""
    connection.execute("SELECT pg_catalog.set_config('synchronous_commit', 'off', true)")
    if not place.records_done:
        pair, written = _newest_record(connection, place.record, place.owner)
        return (Checked(records_done=True) if pair is None else Checked(pair["id"], pair["owner"])), written
    file, changed = _newest_file(connection, place.device, place.label)
    if file is None:
        return Checked(records_done=True, done=True), 0
    if changed is None:
        return place, 0
    return Checked(records_done=True, device=file["device"], label=file["label"]), changed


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
        # the owner's sample before the first: the one done last when it is the owner's, else looked up as the write
        # path does (the first step of a record, or a record that changed its owner)
        if context is not None and context[2] == owner:
            before: Sequence[Any] | None = (context[1], *context[3:])
        else:
            params = {"id": record, "owner": owner, "at": group[0][1], "bucket": group[0][0]}
            before = connection.execute(RECORD_BEFORE, params).fetchone()
        # the owner's next sample after the last: the one after the step's when it is the owner's; else a later step
        # writes from that sample on, with this one as the sample before it (the steps go forwards)
        after = beyond[1] if beyond is not None and beyond[2] == owner else None
        found: Found = {}
        for index, row in enumerate(group):
            previous = before if index == 0 else (group[index - 1][1], *group[index - 1][3:])
            following = group[index + 1][1] if index + 1 < len(group) else after
            _merge(found, record_rows(previous, row[1], row[3:], following, horizon=now))
        written += connection.execute(UPSERT_RECORD, {"id": record, "owner": owner, **_columns(found)}).rowcount
    connection.execute(FILL_RECORD, {"id": record, "bucket": work[-1][0], "done": False})
    return int(written)


def _before_step(
    connection: Connection,
    file: dict[str, Any],
    context: tuple[Any, ...] | None,
    first: tuple[Any, ...],
    read_bucket: datetime | None,
) -> tuple[Sequence[Any] | None, Sequence[Any] | None]:
    """The token file's sample before the `first` of a step and its newest read one (`(at, entry)`): the one done last
    (`context`) and the read one by the bucket the cursor keeps (`read_bucket`), or, at the first step of the file, the
    samples before the oldest kept step, looked up as the write path does."""
    if context is not None:
        if context[2]["fetched_at"] is not None or read_bucket is None:
            return context[1:], context[1:] if context[2]["fetched_at"] is not None else None
        return context[1:], connection.execute(FILE_SAMPLE, {**file, "bucket": read_bucket}).fetchone()
    params = {**file, "at": first[1], "bucket": first[0]}
    previous = connection.execute(FILE_BEFORE, params).fetchone()
    if previous is None or previous[1]["fetched_at"] is not None:
        return previous, previous
    return previous, connection.execute(FILE_BEFORE_READ, params).fetchone()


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
    previous, previous_read = _before_step(connection, file, context, work[0], read_bucket)
    used = [row for row in (previous, previous_read, *(row[1:] for row in work)) if row is not None]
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
        # a read sample's steps end at the next read one; else at the next sample, which writes them on with this one
        # as the read sample before it (in the step, or a later one: the steps go forwards); the file's newest sample
        # writes up to its own step, as the write path does for it
        following = next_read[index] if read else None
        if following is None:
            following = work[index + 1][1] if index + 1 < len(work) else after
        _merge(found, file_rows(previous, previous_read, at, entry, following, horizon=now))
        previous = (at, entry)
        if read:
            previous_read = previous
    if not _hold_file(connection, file, used):
        return 0
    written = connection.execute(UPSERT_FILE, {**file, **_columns(found)}).rowcount
    kept_read = None if previous_read is None else bucket_start(previous_read[0])
    connection.execute(FILL_FILE, {**file, "bucket": work[-1][0], "read": kept_read, "done": False})
    return int(written)
