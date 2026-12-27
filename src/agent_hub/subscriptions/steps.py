"""The steps of the course of "net free" (migrations 20261224091001_subscription_step and
20261226203500_subscription_course; written here, read by the course of the summary,
`agent_hub.subscriptions.stepcourse`).

A step row is stored packed (ADR-3046): one row per record, step length and owner (`hub.subscription_course`), per
device, token file and step length (`hub.operator_course`), whose arrays hold one element per step from `since` on (`at`
null: the step has no row). Every write below names its step rows as before (`_values`, `_columns`) and merges them
into the packed rows in one statement per write (`UPSERT_RECORD`, `UPSERT_FILE`, `RESET_FILE`, `_packed`), by the
rule of the step rows element by element (`hub.course_merge`): "a step row" below is such an element. The steps a
length no longer keeps leave the packed row in the same statement, the steps of other owners after it
(`EXPIRED_RECORD`). `hub.subscription_step` and `hub.operator_step` are empty since that migration and no longer used.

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
  is written, and the record's steps older than that are removed (`EXPIRED_RECORD`). The request writes of these steps
  only those near the sample - per length at most `LIVE` on each side of the step that holds it, that one included, so
  at most 48 rows for a sample without a later one, 92 for a late one, whatever the gap before it (ADR-1191: a whole
  snapshot of token files stays far below 100 ms) - and, when the sample changes more, names it in
  `hub.subscription_step_gap` (`GAP_RECORD`, migration 20261226092037_subscription_step_gap).
- `write_file(connection, device, label, at, entry, replaced=...)`: the same per device and token file
  (`hub.operator_course`, `hub.operator_step_gap`), with the read sample before it as well (a read sample beats a newer
  one never read) and the next read sample as the end of a read one's steps - without one, the step of the file's
  newest sample, as a read sample is what `FileSeries.before` gives after it over every newer sample never read. A
  sample never read that replaced a read one of its bucket (`replaced`, `history.store_file_sample`) also sets every
  step that held the replaced one to what the stored samples give now (`RESET_FILE`).
- `fill_gap(connection, busy)`: one step of the job `subscriptions.fill_gaps`, outside every request - the first gap
  row no other step holds of a record no request holds (`GAP_NEXT_RECORD`, then `GAP_NEXT_FILE`, `FOR UPDATE SKIP
  LOCKED`, `Busy`), every step of the sample its
  bucket holds now, written as the write path writes them (the same lookups, the same function, without the bound: at
  most 1,352 rows), and the row deleted, in one transaction. Until then a step the request left has no row, or still
  the row of an older sample after a late one; the course reads such a step as a step without a row
  (`agent_hub.subscriptions.stepcourse`) for the seconds up to the job's next pass.
- `record_rows` and `file_rows` compute those rows from the samples given: the one function the write path, the job
  `subscriptions.fill_gaps` and the backfill use.
- Every lookup of a sample reads at most two index rows (100 ms per statement, ADR-1191): the read samples of a file
  along `operator_sample_read` and an owner's samples of a record along `subscription_sample_owner_bucket`.
- `prune(connection, now, credential, file, batch=BATCH)`: one step of the job `subscriptions.prune_steps` - the steps
  older than their length keeps of the next `batch` records after `credential` and token files after `file` (each
  found by one probe of the primary key), so a subscription no longer measured loses them too, of those whose lock of
  `STEP_LOCK` it gets without waiting (`TAKEN_RECORDS`, `TAKEN_FILES`); the place to go on from. A step is one
  transaction of at most `BATCH` records and `BATCH` token files, and a pass of the job runs several steps
  (`jobs.SWEEP_STEPS`), so no statement and no hold of the locks grows with the number of subscriptions (ADR-1191).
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
  on this database kept samples without them; the check brings the rows up to those samples, then goes over the rows
  themselves and removes those of a pair without any sample, which that hub deleted without them.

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
a lock first. The steps a request leaves to the job keep this: the request writes its gap row in the sample's
transaction, so the job sees it only with the committed sample, and the job writes the rows of a committed sample with
the neighbours it reads then. Every request takes the transaction lock of the record (of the device's token file,
class `STEP_LOCK`, `lock_record`, `lock_file`) before it stores a sample of it and holds it to its commit; a step of
the job only tries that lock (`fill_gap`), leaves the gap rows of a record a request holds to the next pass and goes
on with the next record (`Busy`, at most `GAP_TRIES` tries a step). So the
step reads the samples as the requests committed them, no request replaces one under it - also not the sample before
the gap's at the same time with other figures (Review 2 of #2792) - and the step waits for no lock of a request, so a
push that stores several samples never waits in a circle with it (Review 2 of #2981); a request waits at most for one
step. A job row loses to every newer sample and the same sample gives the same figures (`UPSERT_RECORD`,
`UPSERT_FILE`); and without a later sample in view the job writes no step after the step of the sample (for a read one,
of the file's newest sample), as the write path does. Every other writer of the packed rows outside a request tries
that lock as well and waits for none (Review 2 of #3046 at b1b14b44): a request locks the rows of the lengths of a
record in its own order, so a job that changed them while the request holds them could wait in a circle with it. The
sweep (`prune`) prunes only the records and token files of its batch whose lock it gets and leaves the others, whose
request prunes their rows itself; a step of the backfill (`fill`) whose record or token file is held ends its pass
and does that step in the next one; the deletion of a registration takes the locks of the records it changes first
(`lock_owner`). Apart from that lock the backfill needs none: it writes no
sample, only rows from committed samples, which the not-older rule merges with the live ones - but for a token file,
whose read sample one never read may replace: a step writes a file's rows only while it holds the device's
`hub.device_stream` row and the read samples it used are still stored (`_hold_file`). A deletion of samples does: a
step that read them writes their steps after the deletion looked, so the deletion of an orphaned registration
(`agent_hub.auth.jobs.USER_ROWS`) deletes the gap rows of the user's samples and locks the cursor row first. A step of
the job `subscriptions.fill_gaps` holds its gap row from `GAP_NEXT_RECORD` to its commit and reads only the samples
of that row's owner, so the deletion waits for a step on one of the user's samples and then sees its rows, and a later
step skips the deleted rows. A step of the backfill holds the cursor row from `FILL_STATE` to its commit (the migration
seeds the row, so it is always there): the deletion waits for at most the one step in progress and then sees its rows,
and a later step skips the locked row and then finds none of the deleted samples. A step of `check_newest` holds the
same row (`CHECK_STATE`), also after the backfill is done. A finished backfill locks nothing (`FILL_STATE` reads only a
row not `done`). The pruning of old samples (`history.PRUNE_OWN`, `history.PRUNE_OPERATOR`, the job
`subscriptions.prune_history`) keeps every sample of a record (of a device's token file) while it has a gap row: a
sample more than the retention after the one before it leaves a gap whose steps the job writes from that older sample,
which the pruning would otherwise delete first, and the job would then delete the gap row without those steps. A gap
row the pruning does not see yet is of a sample not yet committed, which the pruning does not see either, so for it the
sample before is still the newest (of a token file its device lists) and stays. The gap rows live seconds, so the
pruning takes those samples with its next pass.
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
BATCH = 5
"""The records and the token files one step of the sweep takes (`prune`), in one transaction that holds their locks of
`STEP_LOCK` to its commit (Review 2 of #3046 at 959f4cd2: a batch of 100 devices with two token files each took
245.6 ms in one statement, with the locks of the whole batch held). The job runs `jobs.SWEEP_STEPS` steps a pass, and
a request of a record a step holds waits for that step alone (Review 1 of #3046 at 959f4cd2). Five, not ten: at the
worst volume (records with all four lengths for three owners) a step of ten took up to 48.8 ms with its locks held and
a request waited up to 46.7 ms for one (docs/platform/hub-call-inventory/F-PR3046.md)."""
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
    "SELECT s.step, s.since + make_interval(secs => s.step * (e.k - 1)) FROM hub.operator_course s"
    " CROSS JOIN LATERAL unnest(s.at, s.read) WITH ORDINALITY AS e(at, read, k)"
    " WHERE s.device_id = %(device)s AND s.label = %(label)s AND e.at = %(replaced)s AND e.read"
)
"""The steps that hold a read sample of the device's token file that a sample never read replaced in its bucket: the
file's four packed rows by the primary key (at most `KEPT` steps of each length, 1,352 elements)."""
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
PACKED = (
    "unnest(%(steps)s::integer[], %(since)s::timestamptz[], %(first)s::integer[], %(last)s::integer[],"
    " %(kept)s::timestamptz[]) AS p(step, since, a, b, kept) CROSS JOIN LATERAL (SELECT p.step, p.since, p.kept,"
    " (%(at)s::timestamptz[])[p.a:p.b] AS at, (%(read)s::boolean[])[p.a:p.b] AS read,"
    " (%(general)s::float8[])[p.a:p.b] AS general, (%(fable)s::float8[])[p.a:p.b] AS fable) g"
)
"""The steps of a write per length (`_packed`): from `since` one element per step (null `at`: none), the slice `a` to
`b` of the flat arrays, and `kept`, the oldest step the length keeps (null: no bound)."""
KEPT_OF = (
    "(SELECT k.kept FROM unnest(%(steps)s::integer[], %(kept)s::timestamptz[]) AS k(step, kept) WHERE k.step = s.step)"
)
_OLD_RECORD = "s.since, s.at, NULL, s.general, s.fable"
_NEW_RECORD = "EXCLUDED.since, EXCLUDED.at, NULL, EXCLUDED.general, EXCLUDED.fable"
_OLD_FILE = "s.since, s.at, s.read, s.general, s.fable"
_NEW_FILE = "EXCLUDED.since, EXCLUDED.at, EXCLUDED.read, EXCLUDED.general, EXCLUDED.fable"


RECORD_COLUMNS = "since, at, general, fable"
FILE_COLUMNS = "since, at, read, general, fable"
_RECORD_INSERT = "INSERT INTO hub.subscription_course AS s (credential_id, owner_id, step, since, at, general, fable)"
_FILE_INSERT = "INSERT INTO hub.operator_course AS s (device_id, label, step, since, at, read, general, fable)"


def _upsert(insert: str, key: str, values: str, file: bool, reset: bool) -> str:
    """The upsert of the packed rows of one write (`PACKED`) by the rule of `hub.course_merge`: a row that changes is
    written once, one that does not change is not written (`hub.course_changes`, no dead row). `insert` names the
    table and its columns (`_RECORD_INSERT`, `_FILE_INSERT`), so the statement names its table in its text."""
    old, new = (_OLD_FILE, _NEW_FILE) if file else (_OLD_RECORD, _NEW_RECORD)
    columns = FILE_COLUMNS if file else RECORD_COLUMNS
    read = "g.read" if file else "NULL"
    args = f"{old}, {new}, s.step, {KEPT_OF}, {'true' if reset else 'false'}"
    merged = ", ".join(f"m.{column}" for column in columns.split(", "))
    return (
        f"{insert} SELECT {values}, g.step, {merged} FROM {PACKED}"
        f" CROSS JOIN LATERAL hub.course_merge(NULL, NULL, NULL, NULL, NULL, g.since, g.at, {read}, g.general,"
        f" g.fable, g.step, g.kept, false) m ON CONFLICT ({key}, step) DO UPDATE SET ({columns}) = (SELECT {merged}"
        f" FROM hub.course_merge({args}) m) WHERE hub.course_changes({args})"
    )


UPSERT_RECORD = _upsert(_RECORD_INSERT, "credential_id, owner_id", "%(id)s, %(owner)s", False, False)
"""Every step of a sample in one statement, one packed row per length (migration 20261226203500_subscription_course):
an element takes only a sample that is not older; the same one with the same figures rewrites no row (no dead row)."""
UPSERT_FILE = _upsert(_FILE_INSERT, "device_id, label", "%(device)s, %(label)s", True, False)
"""The same per device and token file: a read sample beats one never read, then the newer one."""
RESET_FILE = _upsert(_FILE_INSERT, "device_id, label", "%(device)s, %(label)s", True, True)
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
LAST_STEP = "s.since + make_interval(secs => s.step * (cardinality(s.at) - 1))"
"""The start of the last step of a packed row (it holds a value)."""


_RECORD_DELETE = "DELETE FROM hub.subscription_course s"
_RECORD_UPDATE = "UPDATE hub.subscription_course s"
_FILE_DELETE = "DELETE FROM hub.operator_course s"
_FILE_UPDATE = "UPDATE hub.operator_course s"


CUT_FROM = (
    "(SELECT min(e.k) FROM unnest(s.at) WITH ORDINALITY AS e(at, k)"
    " WHERE e.k > (extract(epoch FROM k.kept - s.since) / s.step)::integer AND e.at IS NOT NULL)"
)
"""The first element of a packed row that its length keeps and that holds a value: the elements before `kept` are
`(kept - since) / step` (both on the length's grid), and a row whose last step is not older than `kept` has one, as
its last element holds a value."""


def _expire(delete: str, update: str, rows: str, file: bool) -> str:
    """The steps of the packed rows `rows` (a condition on `s`) that their length no longer keeps (`kept`, per length
    in `%(steps)s` and `%(kept)s`): a row whose last step is older goes, the others lose their older steps and the
    steps without a value after them, as `hub.course_merge` without new elements cuts them. The cut takes array slices
    from the first element it keeps (`CUT_FROM`) instead of that function's loop, which appends element by element
    and took about 1.4 ms a row of 363 elements (Review 1 of #3046 at 959f4cd2); the last element stays, so nothing
    else of the row changes. The count of the rows changed. `delete` and `update` name the table (`_RECORD_DELETE`,
    `_RECORD_UPDATE`; `_FILE_DELETE`, `_FILE_UPDATE`)."""
    columns = FILE_COLUMNS if file else RECORD_COLUMNS
    sliced = ", ".join(f"s.{column}[c.k:]" for column in columns.split(", ")[1:])
    return (
        "WITH k AS (SELECT * FROM unnest(%(steps)s::integer[], %(kept)s::timestamptz[]) AS k(step, kept)),"
        f" gone AS ({delete} USING k WHERE {rows} AND s.step = k.step AND {LAST_STEP} < k.kept"
        f" RETURNING 1), cut AS ({update} SET ({columns}) ="
        f" (SELECT s.since + make_interval(secs => s.step * (c.k - 1)), {sliced}"
        f" FROM (SELECT {CUT_FROM} AS k) c) FROM k"
        f" WHERE {rows} AND s.step = k.step AND s.since < k.kept AND {LAST_STEP} >= k.kept RETURNING 1)"
        " SELECT (SELECT count(*) FROM gone) + (SELECT count(*) FROM cut)"
    )


EXPIRED_RECORD = _expire(_RECORD_DELETE, _RECORD_UPDATE, "s.credential_id = %(id)s", False)
"""The steps of the record's packed rows of every owner older than their length keeps (`_expire`)."""
EXPIRED_FILE = _expire(_FILE_DELETE, _FILE_UPDATE, "s.device_id = %(device)s AND s.label = %(label)s", True)
LATER_FILE = (
    "SELECT at FROM hub.operator_newest WHERE device_id = %(device)s AND label = %(label)s AND read AND at > %(at)s"
)
"""The time of a token file's newest read row when it is later than the read sample a step found (`at`): its sample is
gone, or a push stored it after the step looked (`_newest_file`)."""
NEXT_NEWEST_RECORD = (
    "SELECT w.credential_id, w.owner_id FROM hub.subscription_newest w"
    " WHERE (w.credential_id, w.owner_id) > (%(id)s, %(owner)s) ORDER BY w.credential_id, w.owner_id LIMIT 1"
)
"""The next newest row of a record and owner, one probe of the primary key."""
NEXT_NEWEST_FILE = (
    "SELECT w.device_id, w.label FROM hub.operator_newest w WHERE (w.device_id, w.label) > (%(device)s, %(label)s)"
    " ORDER BY w.device_id, w.label LIMIT 1"
)
"""The next device and token file with a newest row, the same way."""
RECORD_ROW_LOCK = (
    "SELECT 1 FROM hub.subscription_newest WHERE credential_id = %(id)s AND owner_id = %(owner)s FOR UPDATE SKIP LOCKED"
)
"""The newest row of a record and owner; none while a write of a sample of the pair holds it."""
LEFT_RECORD = "DELETE FROM hub.subscription_newest WHERE credential_id = %(id)s AND owner_id = %(owner)s"
"""The newest row of a record and owner without a sample."""
LEFT_FILE = "DELETE FROM hub.operator_newest WHERE device_id = %(device)s AND label = %(label)s"
"""The newest rows of a device's token file without a sample."""
CHECK_STAGES = 4
"""The stages of the check after a start (`check_newest`)."""
NEXT = (
    "WITH RECURSIVE found(id, n) AS ("
    "SELECT (SELECT s.{key} FROM hub.{table} s WHERE s.{key} > %(after)s ORDER BY s.{key} LIMIT 1), 1"
    " UNION ALL SELECT (SELECT s.{key} FROM hub.{table} s WHERE s.{key} > f.id ORDER BY s.{key} LIMIT 1), f.n + 1"
    " FROM found f WHERE f.id IS NOT NULL AND f.n < %(batch)s) SELECT id FROM found WHERE id IS NOT NULL"
)
"""The next `batch` records (devices) of the table after `after`, one probe of the primary key each."""
NEXT_RECORDS = NEXT.format(key="credential_id", table="subscription_course")
NEXT_FILES = (
    "WITH RECURSIVE found(device_id, label, n) AS ("
    "(SELECT s.device_id, s.label, 1 FROM hub.operator_course s"
    " WHERE (s.device_id, s.label) > (%(device)s, %(label)s) ORDER BY s.device_id, s.label LIMIT 1)"
    " UNION ALL SELECT g.device_id, g.label, f.n + 1 FROM found f CROSS JOIN LATERAL (SELECT s.device_id, s.label"
    " FROM hub.operator_course s WHERE (s.device_id, s.label) > (f.device_id, f.label)"
    " ORDER BY s.device_id, s.label LIMIT 1) g WHERE f.n < %(batch)s) SELECT device_id, label FROM found"
)
"""The next `batch` token files (device and label) after (`device`, `label`), one probe of the primary key each: a
step of the sweep counts token files, not devices, so a device with many files does not make it longer."""
TAKEN_RECORDS = (
    "SELECT d.id FROM unnest(%(ids)s::uuid[]) AS d(id)"
    " WHERE pg_catalog.pg_try_advisory_xact_lock(%(lock)s, hashtext('record:' || d.id::text))"
)
"""The records of a batch of the sweep whose lock of `STEP_LOCK` the sweep gets without waiting (the key of
`_record_key`); a record a request (or a step of a job) holds is left out."""
TAKEN_FILES = (
    "SELECT f.device_id, f.label FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) AS f(device_id, label)"
    " WHERE pg_catalog.pg_try_advisory_xact_lock(%(lock)s, hashtext('file:' || f.device_id::text || ':' || f.label))"
)
"""The token files of a batch whose lock the sweep gets the same way (the key of `_file_key`)."""
SWEEP_RECORDS = _expire(_RECORD_DELETE, _RECORD_UPDATE, "s.credential_id = ANY(%(ids)s::uuid[])", False)
SWEEP_FILES = _expire(
    _FILE_DELETE,
    _FILE_UPDATE,
    "s.device_id = ANY(%(devices)s::uuid[])"
    " AND (s.device_id, s.label) IN (SELECT * FROM unnest(%(devices)s::uuid[], %(labels)s::text[]))",
    True,
)
FILL_SAMPLES = 100
"""The samples one step of the backfill reads (`fill`): one record's or token file's, in the order of their buckets."""
ROLL_FORWARD = (
    "TRUNCATE hub.subscription_course, hub.operator_course, hub.subscription_step, hub.operator_step;"
    " UPDATE hub.subscription_step_fill SET record_id = NULL, record_bucket = NULL, records_done = false,"
    " device_id = NULL, label = NULL, file_bucket = NULL, file_read = NULL, done = false WHERE id = 1;"
)
"""What an operator runs as the owner of the schema, with the hub stopped, before this code starts again after a
rollback to the code before ADR-3046 (decision 5; run by no code of the hub, as a rollback runs no migration): it
empties the packed rows and the step tables and lets the backfill (`fill`) write every kept step again from the stored
samples, so the course is again what the samples give. Resetting the cursor alone is not enough: a read sample that a
sample never read replaced during the rollback keeps its steps in the packed rows, because an element keeps a read
sample against one never read (Review 2 of #3046 at 959f4cd2); and the previous code deleted the samples of a user
without their packed rows. The newest rows (`hub.subscription_newest`, `hub.operator_newest`) stay: the previous code
keeps them, and the check after each start (`check_newest`) brings them up to the stored samples."""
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
CHECK_STATE = (
    "SELECT pg_catalog.set_config('synchronous_commit', 'off', true) FROM hub.subscription_step_fill WHERE id = 1"
    " FOR UPDATE SKIP LOCKED"
)
"""The same row, locked by a step of the check of the newest rows (`check_newest`), so the deletion of a registration
(`auth.jobs.USER_ROWS`) waits for the step and then sees its rows, as for a step of the backfill; its commit does not
wait for the disk either: the next start checks every row again."""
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
LIVE = 12
"""The steps of each length a request writes on each side of the step that holds its sample, that one included
(`write_record`, `write_file`): at most 48 rows for a sample without a later one, 92 for a late one, whatever the gap
before it; the job `subscriptions.fill_gaps` writes the rest (`fill_gap`). Twelve steps of 300 s are an hour, so the
samples every 5 to 15 minutes of a device that stays connected write all their steps in the request."""
GAP_RECORD = (
    "INSERT INTO hub.subscription_step_gap (credential_id, bucket) VALUES (%(id)s, %(bucket)s)"
    " ON CONFLICT (credential_id, bucket) DO NOTHING"
)
"""The record's sample of a bucket changes steps the request did not write (migration
20261226092037_subscription_step_gap): one row of the primary key."""
GAP_FILE = (
    "INSERT INTO hub.operator_step_gap (device_id, label, bucket) VALUES (%(device)s, %(label)s, %(bucket)s)"
    " ON CONFLICT (device_id, label, bucket) DO NOTHING"
)
"""The same of a device's token file."""
GAP_NEXT_RECORD = (
    "SELECT g.credential_id, g.bucket FROM hub.subscription_step_gap g"
    " WHERE g.credential_id <> ALL(%(records)s::uuid[])"
    " ORDER BY g.credential_id, g.bucket LIMIT 1 FOR UPDATE SKIP LOCKED"
)
"""The first record's gap no other step holds, locked until the step commits: the first row of the primary key of a
record a request did not hold in this pass (`Busy.records`)."""
GAP_NEXT_FILE = (
    "SELECT g.device_id, g.label, g.bucket FROM hub.operator_step_gap g"
    " WHERE NOT EXISTS (SELECT 1 FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) b(device_id, label)"
    " WHERE b.device_id = g.device_id AND b.label = g.label)"
    " ORDER BY g.device_id, g.label, g.bucket LIMIT 1 FOR UPDATE SKIP LOCKED"
)
"""The same of the token files (`Busy.devices`, `Busy.labels`)."""
GAP_TRIES = 20
"""The locks of `STEP_LOCK` one step of the job tries at most (`fill_gap`): the bound of its scan past the records and
token files a request holds."""
GAP_SAMPLE_RECORD = (
    "SELECT s.owner_id, s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE s.credential_id = %(id)s AND s.bucket = %(bucket)s"
)
"""The sample the gap's bucket holds now (its key), read while the step holds the record's lock (`STEP_LOCK`)."""
GAP_SAMPLE_FILE = (
    "SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = %(device)s AND o.label = %(label)s"
    " AND o.bucket = %(bucket)s"
)
"""The same of a token file, read while the step holds the file's lock."""
STEP_LOCK = 742182981
"""The class of the transaction locks by which the samples of one record (one device's token file) are written one
after the other (`lock_record`, `lock_file`, `fill_gap`; the number of the pull request that brought it, as
`agent_hub.earlystop.store.SESSION_LOCK`)."""
WAIT_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(%(lock)s, hashtext(%(key)s))"
TRY_LOCK = "SELECT pg_catalog.pg_try_advisory_xact_lock(%(lock)s, hashtext(%(key)s))"
_OWNER_RECORDS = (
    " FROM (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.owner_id = %(user)s"
    " UNION SELECT c.id FROM hub.credential c WHERE c.owner_id = %(user)s ORDER BY 1) AS d(id)"
)
TRY_OWNER = (
    "SELECT coalesce(bool_and(pg_catalog.pg_try_advisory_xact_lock(%(lock)s, hashtext('record:' || d.id::text))),"
    " true)" + _OWNER_RECORDS
)
"""The locks of the records of a user's samples and of the user's own records (`lock_owner`), each tried; whether
every one was got (the key of `_record_key`)."""
WAIT_OWNER = "SELECT pg_catalog.pg_advisory_xact_lock(%(lock)s, hashtext('record:' || d.id::text))" + _OWNER_RECORDS
"""The same locks, waited for one after the other in the order of the records."""
GAP_DONE_RECORD = "DELETE FROM hub.subscription_step_gap WHERE credential_id = %(id)s AND bucket = %(bucket)s"
GAP_DONE_FILE = (
    "DELETE FROM hub.operator_step_gap WHERE device_id = %(device)s AND label = %(label)s AND bucket = %(bucket)s"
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
    """One step of the sweep: the steps removed and where the next step goes on (None: from the first) - the last record
    and the last token file (device and label) of its batch."""

    removed: int
    credential: UUID | None
    file: tuple[UUID, str] | None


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


def _expired(moment: datetime) -> dict[str, list[Any]]:
    """The oldest step each length keeps at `moment`, as `_expire` takes them."""
    return {"steps": list(STEPS), "kept": [kept_from(length, moment) for length in STEPS]}


def _packed(rows: dict[str, list[Any]], horizon: datetime | None) -> dict[str, list[Any]]:
    """The steps `rows` (`_values`, `_columns`: per step its length, start, sample time, read and figures, in any
    order) as `PACKED` takes them: per length its first step, one element per step from there to its last (a step
    without a value in between: null), the slice of the flat arrays, and the oldest step the length keeps at `horizon`
    (None: no bound)."""
    by_length: dict[int, dict[int, int]] = {}
    for index, (length, start) in enumerate(zip(rows["steps"], rows["ts"], strict=True)):
        by_length.setdefault(int(length), {})[_ms(start)] = index
    found: dict[str, list[Any]] = {
        name: [] for name in ("steps", "since", "first", "last", "kept", "at", "read", "general", "fable")
    }
    for length in sorted(by_length):
        places, size = by_length[length], length * 1000
        low, high = min(places), max(places)
        found["steps"].append(length)
        found["since"].append(_time(low))
        found["first"].append(len(found["at"]) + 1)
        found["kept"].append(None if horizon is None else kept_from(length, horizon))
        for start in range(low, high + 1, size):
            place = places.get(start)
            for name in ("at", "read", "general", "fable"):
                found[name].append(None if place is None else rows[name][place])
        found["last"].append(len(found["at"]))
    return found


def _ranges(
    at: int, low: int, after: int | None, *, horizon: datetime, top: int | None = None
) -> list[tuple[int, int, int]]:
    """Per length `(length, first, last)`: the starts from `first` to at most `last` (in ms, `first` on the grid) of
    the steps whose end comes after `low` and no later than `after` (None: the end of the step that holds `top`, by
    default `at`) and that the length keeps at `horizon` - every step a sample at `at` changes."""
    newest = at if top is None else top
    found = []
    for length in STEPS:
        size = length * 1000
        first = max(low // size * size, _ms(kept_from(length, horizon)))
        found.append((length, first, newest // size * size if after is None else after - size))
    return found


def _near(ranges: list[tuple[int, int, int]], around: int) -> list[tuple[int, int, int]]:
    """Of `ranges` the steps of each length near the time `around` (ms): at most `LIVE` on each side of the step that
    holds it, that one included."""
    found = []
    for length, first, last in ranges:
        size = length * 1000
        centre = around // size * size
        found.append((length, max(first, centre - (LIVE - 1) * size), min(last, centre + (LIVE - 1) * size)))
    return found


def _count(ranges: list[tuple[int, int, int]]) -> int:
    return sum(len(range(first, last + 1, length * 1000)) for length, first, last in ranges)


def _partial(at: int, low: int, after: int | None, *, horizon: datetime, top: int | None = None) -> bool:
    """Whether a sample at `at` changes steps beyond those near it (`_ranges`, `_near`): the request then names it for
    the job `subscriptions.fill_gaps`."""
    ranges = _ranges(at, low, after, horizon=horizon, top=top)
    return _count(_near(ranges, at)) < _count(ranges)


def _rows(
    series: Any,
    at: datetime,
    low: int,
    after: int | None,
    *,
    horizon: datetime,
    top: int | None = None,
    near: bool = False,
) -> dict[str, list[Any]]:
    """The steps of `_ranges` (with `near` only those near `at`, `_near`): the newest sample before the end
    (`series.before`, the one function) and the figures it gives then."""
    ranges = _ranges(_ms(at), low, after, horizon=horizon, top=top)
    if near:
        ranges = _near(ranges, _ms(at))
    return _values(
        series,
        [(length, start) for length, first, last in ranges for start in range(first, last + 1, length * 1000)],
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
    """The steps a record's kept sample changes near it, and the sample named for the job when it changes more (module
    docstring); `values` its reading, state and Fable state."""
    _write_record(connection, credential, owner, at, values, near=True)


def _write_record(
    connection: Connection,
    credential: UUID,
    owner: UUID,
    at: datetime,
    values: Sequence[dict[str, Any]],
    *,
    near: bool,
) -> int:
    """The steps a record's sample changes (`near`: only those near it, and its gap row when it changes more), from
    the owner's samples before and after it as they are now; the rows the upsert wrote."""
    params = {"id": credential, "owner": owner, "at": at, "bucket": bucket_start(at)}
    before = connection.execute(RECORD_BEFORE, params).fetchone()
    after = connection.execute(RECORD_AFTER, params).fetchone()
    newest = at
    if after is not None:
        # a late sample: the steps the record and owner keep count from their newest sample
        found = connection.execute(RECORD_LAST, params).fetchone()
        newest = max(at, found[0]) if found is not None else at
    after_at = None if after is None else after[0]
    rows = record_rows(before, at, values, after_at, horizon=newest, near=near)
    # the owner's packed rows lose their expired steps in the upsert, every other owner's after it
    written = connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **_packed(rows, newest)}).rowcount
    connection.execute(EXPIRED_RECORD, {"id": credential, **_expired(newest)})
    if after is None:
        sample = _summary().record_sample(_ms(at), *values)
        connection.execute(NEWEST_RECORD, {"id": credential, "owner": owner, **stretches(sample)})
    low = _ms(at if before is None else before[0])
    if near and _partial(_ms(at), low, None if after_at is None else _ms(after_at), horizon=newest):
        connection.execute(GAP_RECORD, params)
    return int(written)


def record_rows(
    before: Sequence[Any] | None,
    at: datetime,
    values: Sequence[dict[str, Any]],
    after: datetime | None,
    *,
    horizon: datetime,
    near: bool = False,
) -> dict[str, list[Any]]:
    """The steps a record's sample at `at` changes (module docstring) and their figures, given the owner's sample
    before it (`(at, reading, state, fable_state)`, None without) and the time of the one after it (None without),
    from the first step `horizon` keeps on (`near`: only those near the sample, `LIVE`): what `write_record` writes
    (`horizon` the sample's time, `near`), the job `subscriptions.fill_gaps` (`fill_gap`, every step) and the backfill
    (`fill`, `horizon` its pass's time)."""
    summary = _summary()
    samples = [summary.record_sample(_ms(before[0]), *before[1:])] if before is not None else []
    samples.append(summary.record_sample(_ms(at), *values))
    after_ms = None if after is None else _ms(after)
    return _rows(summary.Series(samples), at, samples[0].at, after_ms, horizon=horizon, near=near)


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
    connection.execute(UPSERT_RECORD, {"id": credential, "owner": owner, **_packed(found, None)})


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
    """The steps a token file's kept sample changes near it, and the sample named for the job when it changes more
    (module docstring); `replaced`: the time of the read sample of the same bucket this one, never read, replaced
    (`history.store_file_sample`)."""
    _write_file(connection, device, label, at, entry, near=True, replaced=replaced)


def _write_file(
    connection: Connection,
    device: UUID,
    label: str,
    at: datetime,
    entry: dict[str, Any],
    *,
    near: bool,
    replaced: datetime | None = None,
) -> int:
    """The steps a token file's sample changes (`near`: only those near it, and its gap row when it changes more), from
    the device's samples of the file as they are now, and the reset of a replaced read sample; the rows the upsert
    wrote."""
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
    rows = file_rows(before, before_read, at, entry, after_at, horizon=newest, top=top, near=near)
    written = connection.execute(UPSERT_FILE, {"device": device, "label": label, **_packed(rows, newest)}).rowcount
    connection.execute(EXPIRED_FILE, {"device": device, "label": label, **_expired(newest)})
    file = {"device": device, "label": label}
    if after is None:
        _put_newest_file(connection, file, (at, entry))
    low = _ms(at if before is None else before[0])
    after_ms = None if after_at is None else _ms(after_at)
    if near and _partial(_ms(at), low, after_ms, horizon=newest, top=top):
        connection.execute(GAP_FILE, params)
    if replaced is not None:
        _reset_held(connection, params, replaced, before_read)
        gone = connection.execute(REPLACED_FILE, {**file, "replaced": replaced}).rowcount
        if gone and before_read is not None:
            _put_newest_file(connection, file, before_read)
    return int(written)


def file_rows(
    before: Sequence[Any] | None,
    before_read: Sequence[Any] | None,
    at: datetime,
    entry: dict[str, Any],
    after: datetime | None,
    *,
    horizon: datetime,
    top: int | None = None,
    near: bool = False,
) -> dict[str, list[Any]]:
    """The steps a token file's sample at `at` changes and their figures, given the device's sample of the file before
    it and the newest read one before it (`(at, entry)`, None without; the same row when the one before was read), the
    time of the one after it (the next read one for a read sample; None without) and, without one, the time in ms of
    the step up to which it writes (`top`, the file's newest sample for a read one; None: its own), from the first step
    `horizon` keeps on (`near`: only those near the sample): what `write_file` writes, the job
    `subscriptions.fill_gaps` and the backfill (`fill`), as `record_rows`."""
    summary = _summary()
    until = _past(_ms(at) if top is None else top) if after is None else _time(_ms(after) + 1)
    rows_ = {row[0]: row for row in (before_read, before) if row is not None}
    samples = sorted((_file(row, until) for row in rows_.values()), key=lambda sample: sample.at)
    samples.append(_file((at, entry), until))
    low = _ms(before[0]) if before is not None else _ms(at)
    after_ms = None if after is None else _ms(after)
    return _rows(summary.FileSeries(samples), at, low, after_ms, horizon=horizon, top=top, near=near)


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
    connection.execute(RESET_FILE, {"device": params["device"], "label": params["label"], **_packed(rows, None)})


def prune(
    connection: Connection,
    now: datetime,
    credential: UUID | None,
    file: tuple[UUID, str] | None,
    *,
    batch: int = BATCH,
    records: bool = True,
    files: bool = True,
) -> Pruned:
    """One step of the sweep (module docstring): the next `batch` records after `credential` and token files after
    `file` (without `records` or `files` none of that kind), of which it prunes the records and token files whose lock
    of `STEP_LOCK` it gets without waiting (`TAKEN_RECORDS`, `TAKEN_FILES`), holding them to its commit. The step is
    one transaction; its batch is small (`BATCH`), so it holds the locks briefly and each statement stays short, and the
    job runs several steps a pass (`jobs.StepSweep`).

    The sweep waits for no request (Review 2 of #3046 at b1b14b44): a request holds the lock of the record (token file)
    from before it writes the record's packed rows to its commit (`lock_record`, `lock_file`), and every other writer of
    those rows takes it first as well (`fill_gap`, `fill`, the deletion of a user by `lock_owner`). So no row the sweep
    updates or deletes is held by another transaction, and the sweep and a request never lock the rows of different
    lengths of one record in opposite orders. A record (token file) whose lock is held is left: its request prunes its
    rows itself (`EXPIRED_RECORD`, `EXPIRED_FILE`), and the next round of the sweep comes to it again."""
    removed = 0
    params = {"lock": STEP_LOCK}
    found_records: list[UUID] = []
    if records:
        after = {"after": credential or NIL, "batch": batch}
        found_records = [row[0] for row in connection.execute(NEXT_RECORDS, after)]
    taken: list[UUID] = []
    if found_records:
        taken = [row[0] for row in connection.execute(TAKEN_RECORDS, {**params, "ids": found_records})]
    if taken:
        found = connection.execute(SWEEP_RECORDS, {"ids": taken, **_expired(now)}).fetchone()
        removed += 0 if found is None else int(found[0])
    found_files: list[tuple[UUID, str]] = []
    if files:
        device, label = file or (NIL, "")
        place = {"device": device, "label": label, "batch": batch}
        found_files = [(row[0], row[1]) for row in connection.execute(NEXT_FILES, place)]
    pairs = {"devices": [row[0] for row in found_files], "labels": [row[1] for row in found_files]}
    got = connection.execute(TAKEN_FILES, {**params, **pairs}).fetchall() if found_files else []
    if got:
        pairs = {"devices": [row[0] for row in got], "labels": [row[1] for row in got]}
        found = connection.execute(SWEEP_FILES, {**pairs, **_expired(now)}).fetchone()
        removed += 0 if found is None else int(found[0])
    return Pruned(
        removed,
        found_records[-1] if len(found_records) == batch else None,
        found_files[-1] if len(found_files) == batch else None,
    )


def _record_key(credential: UUID) -> dict[str, Any]:
    return {"lock": STEP_LOCK, "key": f"record:{credential}"}


def _file_key(device: UUID, label: str) -> dict[str, Any]:
    return {"lock": STEP_LOCK, "key": f"file:{device}:{label}"}


def _tried(connection: Connection, key: dict[str, Any]) -> bool:
    """Whether the step got the lock `key` (`TRY_LOCK`, without waiting)."""
    row = connection.execute(TRY_LOCK, key).fetchone()
    return row is not None and bool(row[0])


def lock_record(connection: Connection, credential: UUID) -> None:
    """Take the record's lock of the class `STEP_LOCK` for the rest of the transaction, waiting for a step of the job
    that holds it (one step, `fill_gap`): every request takes it before it stores a sample of the record
    (`history.store_sample`), so its samples and their steps change one request after the other and never under a
    step of the job."""
    connection.execute(WAIT_LOCK, _record_key(credential))


def lock_file(connection: Connection, device: UUID, label: str) -> None:
    """The same of a device's token file (`history.store_file_sample`)."""
    connection.execute(WAIT_LOCK, _file_key(device, label))


def lock_owner(connection: Connection, user: UUID, *, wait: bool) -> bool:
    """Take the locks of `STEP_LOCK` of every record whose packed rows the deletion of a user changes
    (`agent_hub.auth.jobs.USER_ROWS`: the records of the user's samples and the user's own records, whose rows go with
    them) for the rest of the transaction, before it changes any of them: without waiting (`TRY_OWNER`; False when a
    request or a step of a job holds one, and the caller leaves the deletion to its next pass), or, for the user's own
    request, waiting in the order of the records (`WAIT_OWNER`), as a request waits for `lock_record`. So the deletion
    never holds a packed row while it waits for one a request holds (Review 2 of #3046 at b1b14b44)."""
    params = {"lock": STEP_LOCK, "user": user}
    if wait:
        connection.execute(WAIT_OWNER, params).fetchall()
        return True
    row = connection.execute(TRY_OWNER, params).fetchone()
    return row is not None and bool(row[0])


@dataclass
class Busy:
    """The records and token files whose lock of `STEP_LOCK` a request held when a step of the job tried it: the steps
    of the same pass pass them over (`fill_gap`), the next pass tries them again first."""

    records: list[UUID]
    devices: list[UUID]
    labels: list[str]

    @classmethod
    def none(cls) -> Busy:
        return cls([], [], [])


def fill_gap(connection: Connection, busy: Busy | None = None) -> int | None:
    """One step of the job `subscriptions.fill_gaps` (module docstring) in the caller's transaction: the first gap row
    no other step holds (a record's first, then a token file's) of a record (a file) whose lock the step gets, locked to
    the commit; every step the sample of its bucket changes, written as the write path writes them (`_write_record`,
    `_write_file`: the same lookups and the same function, without the bound); the row deleted. The rows written (0 for
    a bucket without a sample any more, and 0 as well when the step tried `GAP_TRIES` locks a request held: then it has
    written nothing, and the next step of the pass goes on past them with the same `busy`); None when no row is left
    to take.

    The step tries the lock of `STEP_LOCK` without waiting (`TRY_LOCK`) before it reads a sample. A request takes the
    same lock before it stores a sample of the record (`lock_record`, `lock_file`) and holds it to its commit, so while
    the step holds it no request has an uncommitted sample or step of the record: the step's reads see every sample as
    the requests committed it, and none replaces one under it (Review 2 of #2792). The step waits for no lock of a
    request - the gap row and this lock it only tries, and no request holds a row of the record it writes - so a push
    that stores several samples never waits in a circle with it (Review 2 of #2981), and a request waits at most for
    one step. A record (a file) whose lock a request holds goes into `busy` and its gap rows stay: the step goes on
    with the next record, and so do the later steps of the pass that share `busy`, so a record a request holds again
    and again never holds up the gaps of the others (Review 2 of #2981 at 585f5a9f), also when more than `GAP_TRIES`
    of them are held at once (Review 2 of #2981 at 3c393783); the next pass, with a new `busy`, tries it first again."""
    held = Busy.none() if busy is None else busy
    for _ in range(GAP_TRIES):
        found = connection.execute(GAP_NEXT_RECORD, {"records": held.records}).fetchone()
        if found is not None:
            if not _tried(connection, _record_key(found[0])):
                held.records.append(found[0])
                continue
            params = {"id": found[0], "bucket": found[1]}
            sample = connection.execute(GAP_SAMPLE_RECORD, params).fetchone()
            written = 0
            if sample is not None:
                owner, at, *values = sample
                written = _write_record(connection, found[0], owner, at, values, near=False)
            connection.execute(GAP_DONE_RECORD, params)
            return written
        found = connection.execute(GAP_NEXT_FILE, {"devices": held.devices, "labels": held.labels}).fetchone()
        if found is None:
            return None
        if not _tried(connection, _file_key(found[0], found[1])):
            held.devices.append(found[0])
            held.labels.append(found[1])
            continue
        params = {"device": found[0], "label": found[1], "bucket": found[2]}
        sample = connection.execute(GAP_SAMPLE_FILE, params).fetchone()
        written = 0
        if sample is not None:
            written = _write_file(connection, found[0], found[1], sample[0], sample[1], near=False)
        connection.execute(GAP_DONE_FILE, params)
        return written
    return 0  # every try met a held lock: rows are left, so the pass goes on (Review 2 of #2981 at 3c393783)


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
    not started, another process holds its cursor or a request holds the lock of the step's record or token file
    (`STEP_LOCK`, tried without waiting: the cursor stays, and the next pass does the step)."""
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
    return _still_read(connection, file, {row[0] for row in samples if row[1]["fetched_at"] is not None})


def _still_read(connection: Connection, file: dict[str, Any], times: set[datetime]) -> bool:
    """Whether every read sample of a token file at `times` is still stored (`FILE_STILL`)."""
    ats = sorted(times)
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
    (`LATER_FILE`): one never read replaced it, and its row would beat every read sample before it. A later row whose
    sample is stored stays: a push stored it after this step read the samples, and the rows written here lose to it."""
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
    newest_read = EPOCH if last[1]["fetched_at"] is None else last[0]
    later = connection.execute(LATER_FILE, {**file, "at": newest_read}).fetchone()
    if later is not None and not _still_read(connection, file, {later[0]}):
        connection.execute(REPLACED_FILE, {**file, "replaced": later[0]})
    return file, sum(_put_newest_file(connection, file, sample) for sample in samples)


@dataclass(frozen=True)
class Checked:
    """Where the check of the newest rows goes on (`check_newest`): its stage and the pair of record and owner, or the
    device and token file, done last in it (None: at the stage's beginning)."""

    stage: int = 0
    record: UUID | None = None
    owner: UUID | None = None
    device: UUID | None = None
    label: str | None = None

    @property
    def done(self) -> bool:
        return self.stage == CHECK_STAGES


def check_newest(connection: Connection, place: Checked) -> tuple[Checked, int]:
    """One step of the check of the newest rows after a start of the hub (the job `subscriptions.check_newest`): where
    to go on and how many rows changed. A hub of the release before the migration
    20261224221700_subscription_newest that ran once more on this database (a rollback) kept and deleted samples without
    these rows (ADR-906 section 12, invariant 6). So stage 0 writes the row of the next pair of record and owner with a
    sample, stage 1 those of the next device and token file, as the backfill writes them, and stages 2 and 3 go over
    the rows themselves and remove the next pair's when no sample of it is stored any more. A pair whose rows are right
    changes none. While another transaction holds the backfill's cursor row (`CHECK_STATE`) or the row to remove, or a
    push of the device runs, the step does nothing and stays at its place."""
    if connection.execute(CHECK_STATE).fetchone() is None:
        return place, 0
    changed: int | None
    if place.stage in (0, 2):
        step = _newest_record if place.stage == 0 else _left_record
        pair, changed = step(connection, place.record, place.owner)
        going = None if pair is None else Checked(place.stage, record=pair["id"], owner=pair["owner"])
    else:
        step_file = _newest_file if place.stage == 1 else _left_file
        file, changed = step_file(connection, place.device, place.label)
        going = None if file is None else Checked(place.stage, device=file["device"], label=file["label"])
    if changed is None:
        return place, 0
    return going or Checked(place.stage + 1), changed


def _left_record(
    connection: Connection, record: UUID | None, owner: UUID | None
) -> tuple[dict[str, Any] | None, int | None]:
    """The pair of record and owner of the newest row after the given one (None: of the first), its row removed when no
    sample of the pair is stored; the pair (None: there is none after) and how many rows went, None when a write holds
    the row (`_hold_record_row`): it may still roll back, so the step tries the pair again. The samples are looked for
    again once the step holds the row: a write stores its sample before it takes the row, so the second look finds one
    that committed since, and one still running writes its row after the step."""
    found = connection.execute(NEXT_NEWEST_RECORD, {"id": record or NIL, "owner": owner or NIL}).fetchone()
    if found is None:
        return None, 0
    pair = {"id": found[0], "owner": found[1]}
    if connection.execute(RECORD_LAST, pair).fetchone() is not None:
        return pair, 0
    if not _hold_record_row(connection, pair):
        return pair, None
    if connection.execute(RECORD_LAST, pair).fetchone() is not None:
        return pair, 0
    return pair, connection.execute(LEFT_RECORD, pair).rowcount


def _hold_record_row(connection: Connection, pair: dict[str, Any]) -> bool:
    """Whether the step holds the pair's newest row until its commit (`RECORD_ROW_LOCK`): not while a write of a sample
    of the pair has it."""
    return connection.execute(RECORD_ROW_LOCK, pair).fetchone() is not None


def _left_file(
    connection: Connection, device: UUID | None, label: str | None
) -> tuple[dict[str, Any] | None, int | None]:
    """The same of a device and token file; the number is None when the step may not write now (`_hold_file`). The
    samples are looked for again once no push of the device runs."""
    found = connection.execute(NEXT_NEWEST_FILE, {"device": device or NIL, "label": label or ""}).fetchone()
    if found is None:
        return None, 0
    file = {"device": found[0], "label": found[1]}
    if connection.execute(FILE_LAST, file).fetchone() is not None:
        return file, 0
    if not _hold_file(connection, file, []):
        return file, None
    if connection.execute(FILE_LAST, file).fetchone() is not None:
        return file, 0
    return file, connection.execute(LEFT_FILE, file).rowcount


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
) -> int | None:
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
    if not _tried(connection, _record_key(record)):
        return None  # a request writes the record's rows now: the next pass does this step (`fill`)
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
        # the steps are those `now` keeps; the older steps of a row stay to the prune, as the write path leaves them
        packed = _packed(_columns(found), None)
        written += connection.execute(UPSERT_RECORD, {"id": record, "owner": owner, **packed}).rowcount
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
) -> int | None:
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
    if not _tried(connection, {"lock": STEP_LOCK, "key": f"file:{device}:{label}"}):  # the key of `_file_key`
        return None  # a request writes the file's rows now: the next pass does this step (`fill`)
    written = connection.execute(UPSERT_FILE, {**file, **_packed(_columns(found), None)}).rowcount
    kept_read = None if previous_read is None else bucket_start(previous_read[0])
    connection.execute(FILL_FILE, {**file, "bucket": work[-1][0], "read": kept_read, "done": False})
    return int(written)
