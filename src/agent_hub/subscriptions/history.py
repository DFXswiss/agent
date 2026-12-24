"""The course of the subscriptions' readings: what the chart "net free" of "My subscriptions" is computed from
(ADR-091 section 3c; 03-api.md section 4.8; 02-data-model.md section 2.8).

The figure of a provider ("net x% free") is computed by the hub (`agent_hub.subscriptions.summary`, ADR-091 section 3b
as of 2026-12-04) for every point of the chart, from what this module keeps per subscription and measurement: the
reading and the hub's states as `GET /v1/me/subscriptions` gives them at the reading's time. The figures of the course
are prepared from these samples per series and step by the job `subscriptions.prepare_courses`
(`agent_hub.subscriptions.prepared`, `hub.subscription_course_series`, ADR-1191 section 4), and a pass keeps the steps
it prepared before. A change of the rule those figures are computed by raises `courses.RULE`: every prepared series
then has another scope, so the next passes compute each again over its whole window from the stored samples, and until
then a request reads none of it (its row has no figure, as for a series whose record changed its owner).

A sample keeps the states it was stored with. Since 2026-12-15 (ADR-818 section 6, amendment) a whole window at
100 % or more without a known reset makes a subscription used up for an unknown time, and a token file its device calls
usable at 100 % of a whole window is `exhausted` (`agent_hub.models.quotas.subscription_state`, `used_up_file`); a
sample stored before holds `usable` there. Its figure is 0 % free under both states (the window leaves no share,
`agent_hub.subscriptions.summary.window_product`), so the course shows the same; no sample is rewritten (E-66).

- `record_reading(connection, owner, subscription)`: after a `quota` item (`agent_hub.usage.outbox`) the sample of the
  subscription it measured - the further one (`subscription`), or the owner's primary record (`None`): its reading
  (`agent_hub.subscriptions.store.reading_of`), `state` and `fable_state` at the reading's `fetched_at` (the rule of
  `agent_hub.models.quotas`, the primary record with its latest limit; a limit without a known end keeps it used up
  for an unknown time, so its states name no release, as the list's do once the windows' resets have passed). Nothing
  without a record or a reading; a record of another owner or of the other kind (primary or not) gets no row.
- `record_family_reading(connection, owner, family)`: after a `quota` item with `family` the sample of the owner's
  own subscription login of that family (the second agent program, kept in `subscription_quota`): its reading and
  its states by the rule of a further subscription with the limit of the family's own key (`own:<family>:<owner>`),
  under that record's ID - never mixed into a sample of the first program's records. The summary reads it as the
  course of that row (`own_rows` with `families`, `OWN_BEFORE_FAMILIES`: the first program's records from the
  partial index `credential_owner_subscription`, the families' logins from `credential_owner_primary`).
- `record_operator(connection, device, snapshot, at)`: after an `operator_quota` item whose snapshot the hub keeps
  (`agent_hub.models.outbox`; an older snapshot changes no sample) the sample of every token file of the snapshot: its
  snapshot entry with its windows, at its `fetched_at` (the snapshot's `at` for a file never read).
- One sample per subscription (token file: per device and label) and `SAMPLE_SECONDS` bucket of its measurement time:
  the newest measurement of the bucket wins. The devices measure every 15 minutes, so every measurement round is a
  sample; the bucket bounds the rows when a device reports more often (288 a day at most).
- `prune(connection, now)`: samples older than `RETENTION` (90 days, the retention of the monitoring's rollups) go
  (job `subscriptions.prune_history`), but the newest of each record and of each file a device lists now: the page
  counts every subscription with its newest reading, whatever its age.
- `checked(since, until, step, now)`: the span of the course of `GET /v1/me/subscriptions/summary`. The span is that
  of `agent_hub.analysis.reads.period` (`since` required, `until` default now, at most 92 days); `step` in seconds,
  at least `SAMPLE_SECONDS`, at most `MAX_POINTS` steps; else `400 request_invalid` with the pointer.
- `own_rows(connection, user, query)`, `shared_rows(connection, ids, query)`, `named_rows(connection, org, labels,
  query)` and `operator_rows(connection, org, query)`: the rows of the samples of the span cut into steps from `since`,
  as the database gives them (`agent_hub.subscriptions.summary.course_of` builds the samples of them); per subscription
  first its newest sample before the span (when there is one: the page counts every subscription with its newest
  reading, also an older one), then the newest sample of each step with a measurement (`at` in the span), oldest
  first. The request of the summary reads the first three for the rows whose course is not prepared (ADR-1191 section
  4, `agent_hub.subscriptions.summary.read`: the subscriptions of other owners, a record named like a token file, a
  record with a sample stored under another owner or without a prepared series), restricted to those records and
  files and otherwise the statements of the request before #2028. `own_rows`: the samples stored under the caller, of
  the records `records` (`OWN_SAMPLES`), and the newest sample before the span of those of them the caller owns now,
  whoever stored it (`OWN_BEFORE`). `shared_rows` (ADR-703): every sample of the given records of other owners
  (`SHARED_SAMPLES`), those the caller's sessions may use (`agent_hub.subscriptions.shared.usable_by`, the scope of
  `shared` in `GET /v1/me/subscriptions`), and the newest sample before the span of the first program's records among
  them (`SHARED_BEFORE`). `named_rows`: the token files `labels` of an organization (`NAMED_BEFORE`, `NAMED_SAMPLES`:
  per device its newest sample before the span, read or not, then a read one across devices), the file a record named
  like it takes where it has no sample of its own (`summary.sources`). `operator_rows`, grouped per label by
  `operator_grouped`: the token files of an organization's active platform devices (the scope of `GET
  /v1/orgs/{org}/quotas`) per label, the newest read of its devices per step and before the span (a file never read
  only without a read one, as the page keeps the newest read; before the span the newest read sample of any age,
  `OPERATOR_BEFORE`, the decided change of #2028), only for the files of the devices' current snapshots (the files the
  page lists: a removed file counts in no point); labels by name: no request reads it, it is the computation from
  every sample the prepared series of a token file equals (`operator_label_rows`, the job's read).
  A token file's sample is its entry of `GET /v1/orgs/{org}/quotas` (`operator_entry`) at its time and, as that
  entry is computed at the time of the request (its fullest window and the release for Fable change when a window
  resets), `later`: the entry from each later reset of its windows on. These samples never leave the hub (the summary
  sends figures only), so a user with up to `MAX_SUBSCRIPTIONS` (200) records needs no paging of them:
  the `cursor` pages of the removed raw route (2026-12-04) went with it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.analysis.reads import period
from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.models import limits
from agent_hub.models.quotas import OPERATOR_DEVICES, further_usage, operator_entry, own_usage
from agent_hub.monitoring.rollup import BUCKET_SECONDS, ROLLUP_RETENTION, bucket_start
from agent_hub.subscriptions.store import FAMILY_KINDS, family_records, reading_of

Connection = psycopg.Connection[Any]
SAMPLE_SECONDS = BUCKET_SECONDS
RETENTION = ROLLUP_RETENTION
MAX_POINTS = 400
"""The most steps of one read: the longest range of the web (90 days in steps of 6 hours) asks for 361 (its 360 and
the lead step before them that holds the left end of the chart's centred axis, `leadRange` of the web)."""
STEP_RE = re.compile(r"^[1-9][0-9]{0,7}$")

UPSERT_SAMPLE = (
    "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
    " SELECT c.id, c.owner_id, %(bucket)s, %(at)s, %(reading)s, %(state)s, %(fable)s FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary = %(primary)s"
    " ON CONFLICT (credential_id, bucket) DO UPDATE SET at = EXCLUDED.at, reading = EXCLUDED.reading,"
    " state = EXCLUDED.state, fable_state = EXCLUDED.fable_state, stored_at = now()"
    " WHERE hub.subscription_sample.at <= EXCLUDED.at AND (hub.subscription_sample.at,"
    " hub.subscription_sample.reading, hub.subscription_sample.state, hub.subscription_sample.fable_state)"
    " IS DISTINCT FROM (EXCLUDED.at, EXCLUDED.reading, EXCLUDED.state, EXCLUDED.fable_state)"
)
"""`stored_at` (its default on an insert) tells the job that prepares the course which samples it has not seen
(`agent_hub.subscriptions.prepared`): it moves only when the stored sample changes, so a reading reported again
unchanged makes no pass compute its steps again."""
UPSERT_OPERATOR = (
    "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, label, bucket) DO UPDATE SET at = EXCLUDED.at, entry = EXCLUDED.entry,"
    " stored_at = now() WHERE hub.operator_sample.at <= EXCLUDED.at"
    " AND (hub.operator_sample.at, hub.operator_sample.entry) IS DISTINCT FROM (EXCLUDED.at, EXCLUDED.entry)"
)
"""The same per token file: a device re-reports a file's stale reading with every snapshot
(`agent_runner.quota.operator`), which changes no sample and so moves no `stored_at`."""
STEP_OF = "floor(extract(epoch FROM {table}.at - %(since)s) / %(step)s)"
IN_SPAN = (
    " {table}.at >= %(since)s AND {table}.at < %(until)s"
    " AND {table}.bucket >= %(since)s - make_interval(secs => %(sample)s) AND {table}.bucket < %(until)s"
)
RECORD_SAMPLES = (
    "SELECT s.credential_id, s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s JOIN ("
    "SELECT p.credential_id, max(p.bucket) AS bucket FROM hub.subscription_sample p WHERE {which}"
    f" AND{IN_SPAN.format(table='p')} GROUP BY p.credential_id, {STEP_OF.format(table='p')}) n"
    " ON s.credential_id = n.credential_id AND s.bucket = n.bucket ORDER BY s.credential_id, s.at"
)
"""Per record (`which`: the caller's own, or the ones of `ids` of other owners) the newest sample of each step: one
row per bucket, so the newest bucket of a step holds its newest measurement; chosen on the keys alone, the payload
joined through the primary key."""
OWN_SAMPLES = RECORD_SAMPLES.replace("{which}", "p.owner_id = %(user)s")
SHARED_SAMPLES = RECORD_SAMPLES.replace("{which}", "p.credential_id = ANY(%(ids)s::uuid[])")
PIECE_STEPS = (
    "SELECT g.i, %(since)s + make_interval(secs => g.i * %(step)s) AS start,"
    " least(%(since)s + make_interval(secs => (g.i + 1) * %(step)s), %(until)s) AS stop"
    " FROM generate_series(0, %(steps)s - 1) g(i)"
)
"""The steps of a piece (`steps` of `record_rows` and `operator_label_rows`): per step its number, start and end."""
PIECE_SAMPLES = (
    "SELECT n.credential_id, n.at, n.reading, n.state, n.fable_state"
    f" FROM unnest(%(ids)s::uuid[], %(owners)s::uuid[]) w(id, owner) CROSS JOIN ({PIECE_STEPS}) g"
    " CROSS JOIN LATERAL (SELECT s.credential_id, s.owner_id, s.bucket, s.at, s.reading, s.state, s.fable_state"
    " FROM hub.subscription_sample s WHERE (s.credential_id, s.owner_id, s.bucket) < (w.id, w.owner, g.stop)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 1) n"
    " WHERE n.credential_id = w.id AND n.owner_id = w.owner AND n.bucket >= g.start ORDER BY n.credential_id, n.at"
)
"""The samples of the records `ids` of every kind, each only those stored under its owner of `owners` (as
`OWN_SAMPLES` reads the caller's, `p.owner_id = %(user)s`): the job that prepares the course reads a piece of a span
with it (`record_rows`). Per record and step one probe of one row: the newest sample before the step's end along the
index `subscription_sample_owner_bucket` (`credential_id`, `owner_id`, `bucket`, a row comparison in its order, as
`PIECE_BEFORE`), the step's sample when it is the record's, the owner's and inside the step. So a statement reads one
row of the table per record and step, whatever autovacuum has marked all-visible: an index-only scan of the keys of
every sample read each from the table while its page was not all-visible (a table never vacuumed, the tail after the
last vacuum, a restored table), at step 21600 7,204 rows for 4 records of 156 hours, 306 to 346 ms cold (V11).
`RECORD_SAMPLES` places a sample by its `at`, which the table has to be read for, also on a disk where the samples of a
record lie far apart (V11): a piece starts and ends on the 5-minute grid of the buckets (a multiple of its step, which
is one of the buckets), and every sample lies in the bucket of its `at` (`bucket_start`, `bucket <= at < bucket +
SAMPLE_SECONDS`), so its bucket gives the same step and the same span, and the newest bucket of a step its newest
sample."""
CURRENT_FILES = (
    "SELECT q.device_id, e.value->>'name' AS label FROM hub.operator_quota q CROSS JOIN LATERAL"
    f" jsonb_array_elements(q.snapshot) e WHERE q.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')})"
)
"""The token files of the organization's devices' current snapshots: the files the page lists."""
UNREAD = "({table}.entry->>'fetched_at') IS NULL"
"""A sample of a file never read: it counts only without a read one (the page keeps the newest read)."""
OPERATOR_SAMPLES = (
    "SELECT o.label, o.at, o.entry FROM hub.operator_sample o JOIN ("
    f"SELECT DISTINCT ON (p.label, {STEP_OF.format(table='p')}) p.device_id, p.label, p.bucket"
    f" FROM hub.operator_sample p WHERE p.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')})"
    f" AND{IN_SPAN.format(table='p')}"
    f" AND (p.device_id, p.label) IN (SELECT c.device_id, c.label FROM ({CURRENT_FILES}) c)"
    f" ORDER BY p.label, {STEP_OF.format(table='p')}, {UNREAD.format(table='p')}, p.at DESC) n"
    " ON o.device_id = n.device_id AND o.label = n.label AND o.bucket = n.bucket ORDER BY o.label, o.at"
)
"""Per token file the page lists (`CURRENT_FILES`: a device and a file of its current snapshot - a device that dropped
the file no longer counts for it, as on the page) the newest read sample of each step, of any of those devices, chosen
on the keys and the read flag, the payload joined through the primary key."""
NAMED_SAMPLES = OPERATOR_SAMPLES.replace(
    f" AND{IN_SPAN.format(table='p')}", f" AND{IN_SPAN.format(table='p')} AND p.label = ANY(%(labels)s)", 1
)
"""`OPERATOR_SAMPLES` of the token files `labels` only (`named_rows`): the same rows of those files."""
NAMED_BEFORE = (
    f"SELECT DISTINCT ON (f.label) f.label, b.at, b.entry FROM ({CURRENT_FILES}) f"
    " CROSS JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = f.device_id"
    " AND o.label = f.label AND o.bucket <= %(since)s AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    f" WHERE f.label = ANY(%(labels)s) ORDER BY f.label, {UNREAD.format(table='b')}, b.at DESC"
)
"""Per token file of `labels` the devices' current snapshots list its newest sample before the span, the statement of
the request before #2028 for those files (through the primary key, one lookup per device and file): per device its
newest sample, read or not, then the newest read of the devices. The file a record named like it takes (`named_rows`),
which keeps the rule of develop; a token file's own series takes the newest read sample of any age (`OPERATOR_BEFORE`,
the decided change of #2028)."""
PRUNE_OWN = (
    "DELETE FROM hub.subscription_sample s WHERE s.bucket < %(before)s AND EXISTS (SELECT 1 FROM"
    " hub.subscription_sample n WHERE n.credential_id = s.credential_id AND n.bucket > s.bucket)"
)
"""The samples older than the retention, but the newest of each record: the page counts every subscription with its
newest reading, whatever its age (the samples go with their record)."""
PRUNE_OPERATOR = (
    "DELETE FROM hub.operator_sample o WHERE o.bucket < %(before)s AND (EXISTS (SELECT 1 FROM hub.operator_sample n"
    " WHERE n.device_id = o.device_id AND n.label = o.label AND n.bucket > o.bucket) OR NOT EXISTS (SELECT 1 FROM"
    " hub.operator_quota q CROSS JOIN LATERAL jsonb_array_elements(q.snapshot) e WHERE q.device_id = o.device_id"
    " AND e.value->>'name' = o.label))"
)
"""The same per device and token file: the newest stays while the device's current snapshot lists the file."""
RECORD_BEFORE = (
    "SELECT c.id, b.at, b.reading, b.state, b.fable_state FROM ({records}) c CROSS JOIN LATERAL ("
    "SELECT s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s WHERE s.credential_id = c.id"
    " AND s.bucket <= %(since)s AND s.at < %(since)s ORDER BY s.bucket DESC LIMIT 1) b ORDER BY c.id"
)
"""Per record of `records` its newest sample before the span (through the primary key, one row each)."""
OWNED_BEFORE = (
    "SELECT c.id, b.at, b.reading, b.state, b.fable_state FROM ({records}) c"
    " CROSS JOIN LATERAL (SELECT o.at, o.reading, o.state, o.fable_state FROM ("
    "SELECT s.credential_id, s.owner_id, s.bucket, s.at, s.reading, s.state, s.fable_state"
    " FROM hub.subscription_sample s WHERE (s.credential_id, s.owner_id, s.bucket) <= (c.id, c.owner, %(since)s)"
    " ORDER BY s.credential_id DESC, s.owner_id DESC, s.bucket DESC LIMIT 2) o"
    " WHERE o.credential_id = c.id AND o.owner_id = c.owner AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    " ORDER BY c.id"
)
"""Per record of `records` (`id`, `owner`) its newest sample before the span stored under that owner (`PIECE_BEFORE`).
One probe of at most two index rows, a row comparison on (`credential_id`, `owner_id`, `bucket`) in the order of the
index `subscription_sample_owner_bucket`, which only that index answers (an equality on the owner let the planner walk
the primary key past every sample of a former owner when the owner has many samples of other records: at step 21600 of
2.88 million samples 5,907.0 ms cold and 318.7 to 3,880.9 ms cached, V11); credential and owner are checked on the rows
found. Two rows, as the newest bucket at or before a time may end after it (`at < since`; buckets are 5 minutes, so
the second row never does)."""
FIRST_RECORDS = "SELECT r.id FROM hub.credential r WHERE {which} AND r.kind = 'claude_subscription'"
"""The first program's subscription records (`which`, as `RECORD_SAMPLES`): with the literal kind, so the owner's
records come from the partial index `credential_owner_subscription`."""
FAMILY_LOGINS = (
    "SELECT r.id FROM hub.credential r WHERE r.owner_id = %(user)s AND r.kind = ANY(%(kinds)s) AND r.is_primary"
)
"""The owner's own subscription logins of the further programs' families (`FAMILY_KIND_LIST`): one per kind, from the
partial index `credential_owner_primary`, as `agent_hub.subscriptions.store.FAMILY_RECORDS` reads them."""
FAMILY_KIND_LIST = list(FAMILY_KINDS.values())
"""The kinds of the owner's own subscription logins of the further programs' families, whose readings have samples
beside the first program's (`record_family_reading`)."""
OWN_BEFORE = RECORD_BEFORE.replace("{records}", FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s"))
"""The owner's first program's records only: the course while the switch `multi_agent` is off."""
OWN_BEFORE_FAMILIES = RECORD_BEFORE.replace(
    "{records}", FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s") + f" UNION ALL {FAMILY_LOGINS}"
)
"""The same with the owner's own subscription logins of the further programs' families: each branch on its own partial
index, never a read of the whole table."""
SHARED_BEFORE = RECORD_BEFORE.replace("{records}", FIRST_RECORDS.replace("{which}", "r.id = ANY(%(ids)s::uuid[])"))
_OF_RECORDS = " AND p.credential_id = ANY(%(records)s::uuid[])"
OWN_RECORD_SAMPLES = OWN_SAMPLES.replace("p.owner_id = %(user)s", "p.owner_id = %(user)s" + _OF_RECORDS)
"""`OWN_SAMPLES` of the records `records` only (`own_rows` with `records`): the same rows of those records, read along
the primary key (`credential_id`, `bucket`) instead of every sample of the caller."""
OWN_RECORD_BEFORE = RECORD_BEFORE.replace(
    "{records}", FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s AND r.id = ANY(%(records)s::uuid[])")
)
"""`OWN_BEFORE` of the records `records` only."""
OWN_RECORD_BEFORE_FAMILIES = RECORD_BEFORE.replace(
    "{records}",
    FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s AND r.id = ANY(%(records)s::uuid[])")
    + f" UNION ALL {FAMILY_LOGINS} AND r.id = ANY(%(records)s::uuid[])",
)
"""`OWN_BEFORE_FAMILIES` of the records `records` only."""
PIECE_BEFORE = OWNED_BEFORE.replace(
    "{records}", "SELECT DISTINCT w.id, w.owner FROM unnest(%(ids)s::uuid[], %(owners)s::uuid[]) w(id, owner)"
)
"""Per record of `ids`, of any kind, its newest sample before a piece stored under its owner of `owners`
(`record_rows`, `OWNED_BEFORE`): the same sample before every start, so a piece split, a fill, an advance and every
start of a span give a step the same value. The job prepares only the series of a record without a sample stored under
another owner (`agent_hub.subscriptions.prepared.OWNERS`), for which it is the sample `OWN_BEFORE` reads."""
LABEL_KEYS = (
    "SELECT f.label, g.i AS step, o.bucket, o.at, o.entry FROM f CROSS JOIN g CROSS JOIN LATERAL ("
    "SELECT p.device_id, p.label, p.bucket, p.at, p.entry FROM hub.operator_sample p"
    " WHERE {read}({first}, {second}, p.bucket) < ({first_of}, {second_of}, g.stop)"
    " ORDER BY {first} DESC, {second} DESC, p.bucket DESC LIMIT 1) o"
    " WHERE o.device_id = f.device_id AND o.label = f.label AND o.bucket >= g.start"
)
"""A probe of a device's newest sample of a token file before a step's end, in the order of one index: the label first
for the read samples (`operator_sample_read`), the device first for every sample (the primary key)."""
LABEL_SAMPLES = (
    f"WITH f AS MATERIALIZED (SELECT c.device_id, c.label FROM ({CURRENT_FILES}) c WHERE c.label = ANY(%(labels)s)),"
    f" g AS MATERIALIZED ({PIECE_STEPS}),"
    " r AS ("
    + LABEL_KEYS.format(
        read="(p.entry->>'fetched_at') IS NOT NULL AND ",
        first="p.label",
        second="p.device_id",
        first_of="f.label",
        second_of="f.device_id",
    )
    + "), a AS ("
    + LABEL_KEYS.format(read="", first="p.device_id", second="p.label", first_of="f.device_id", second_of="f.label")
    + "), k AS (SELECT r.label, r.step, r.bucket, r.at, r.entry FROM r UNION ALL"
    " SELECT a.label, a.step, a.bucket, a.at, a.entry FROM a"
    " WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.label = a.label AND r.step = a.step))"
    " SELECT n.label, n.at, n.entry FROM (SELECT DISTINCT ON (k.label, k.step) k.label, k.step, k.at, k.entry FROM k"
    " ORDER BY k.label, k.step, k.bucket DESC, k.at DESC) n ORDER BY n.label, n.at"
)
"""`OPERATOR_SAMPLES` of the token files `labels` only (`operator_label_rows`): per file and step the newest sample a
device read, of any device that lists the file now, else, when none was read in the step, the newest sample. As
`PIECE_SAMPLES` (a piece on the grid of the buckets, a sample in the bucket of its time), per device, file and step
two probes of one row each: its newest read sample before the step's end along the partial index
`operator_sample_read` (`label`, `device_id`, `bucket` of the samples read; an order the primary key does not have, so
the planner cannot walk the primary key past unread samples instead) and its newest sample along the primary key, each
the step's when it lies inside it; the newest bucket of the devices wins (a newer bucket holds a later time),
the later `at` deciding between devices of that bucket, as `OPERATOR_SAMPLES` orders them (`UNREAD`, then `at`
descending). So a statement reads at most two rows of the table per device, file and step, whatever autovacuum has
marked all-visible. `OPERATOR_SAMPLES` filters on `at` and orders by `entry`, so it read every sample of the span from
the table."""


def _replaced(text: str, old: str, new: str) -> str:
    """`text` with its one occurrence of `old` replaced (a statement derived from another one, checked at import)."""
    if text.count(old) != 1:
        raise ValueError(old)
    return text.replace(old, new)


_PIECE_STEPS = f" g AS MATERIALIZED ({PIECE_STEPS}),"
_BEFORE_STEP = " g AS MATERIALIZED (SELECT 0 AS i, '-infinity'::timestamptz AS start, %(since)s::timestamptz AS stop),"
LABEL_BEFORE = _replaced(LABEL_SAMPLES, _PIECE_STEPS, _BEFORE_STEP)
"""Per token file of `labels` its sample before a piece (`operator_label_rows`): `LABEL_SAMPLES` of one step that ends
at the piece's start and has no start, so the newest read sample before the piece of any device that lists the file
now, else, when none of them ever read it, the newest sample - the one rule of a token file before a time
(`OPERATOR_BEFORE`, the decided change of Review 1 of #2028 at faa8b03b): inside a span `LABEL_SAMPLES` chooses per
step the newest read sample, else the newest, and `summary.FileSeries.before` takes the newest read one of those before
a time, else the newest, so the newest read sample before any time is the one the course takes there, wherever the
span or the piece starts. The same two probes of one row per device (`operator_sample_read`, the primary key),
whatever autovacuum has marked all-visible."""
OPERATOR_BEFORE = _replaced(LABEL_BEFORE, " c WHERE c.label = ANY(%(labels)s)),", " c),")
"""Per token file of the devices' current snapshots its sample before the span (`operator_rows`): `LABEL_BEFORE` of
every file, the newest read sample of any device that lists the file now, else the newest sample. Until Review 1 of
#2028 at faa8b03b it took per device its newest sample, read or not, and a read one of those across devices, while a
step inside the span prefers a read sample: a device's read sample followed by an unread one (the runner reports
`fetched_at` null after a restart until its next read) counted when the pair lay inside the span and not when it lay
just before it, so a value depended on where the span started (V11). Two probes of one row per device and file."""


_OF_DEVICES = " AND c.device_id = ANY(%(devices)s::uuid[])"
LABEL_SAMPLES_PART = _replaced(
    _replaced(
        _replaced(
            LABEL_SAMPLES,
            "WHERE c.label = ANY(%(labels)s)),",
            f"WHERE c.label = ANY(%(labels)s){_OF_DEVICES}),",
        ),
        "k AS (SELECT r.label, r.step, r.bucket, r.at, r.entry FROM r UNION ALL"
        " SELECT a.label, a.step, a.bucket, a.at, a.entry FROM a",
        "k AS (SELECT r.label, r.step, r.bucket, r.at, r.entry, true AS is_read FROM r UNION ALL"
        " SELECT a.label, a.step, a.bucket, a.at, a.entry, false AS is_read FROM a",
    ),
    " SELECT n.label, n.at, n.entry FROM (SELECT DISTINCT ON (k.label, k.step) k.label, k.step, k.at, k.entry FROM k"
    " ORDER BY k.label, k.step, k.bucket DESC, k.at DESC) n ORDER BY n.label, n.at",
    " SELECT DISTINCT ON (k.label, k.step) k.label, k.step, k.bucket, k.at, k.entry, k.is_read FROM k"
    " ORDER BY k.label, k.step, k.bucket DESC, k.at DESC",
)
"""`LABEL_SAMPLES` of a part of the devices that list the files (`devices`), with the keys its choice across devices
needs: per file and step the part's choice, its bucket and whether it was read (`operator_label_rows` merges the
parts as `LABEL_SAMPLES` chooses across all devices)."""
LABEL_BEFORE_PART = _replaced(LABEL_SAMPLES_PART, _PIECE_STEPS, _BEFORE_STEP)
"""`LABEL_BEFORE` of a part of the devices, with the keys of its choice (`operator_label_rows` merges the parts as
`LABEL_SAMPLES_PART`'s, `_merged_samples`: its one step)."""


def _merged_samples(rows: Iterable[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """The parts' rows of `LABEL_SAMPLES_PART` merged as `LABEL_SAMPLES` chooses across devices: per file and step a
    read sample when any part has one, else any, the newest bucket and then the later `at`; by file and `at`. A part's
    choice is the newest of its read samples when it has one, so the newest of the parts' read choices is the newest
    read sample of every device, and without one the newest of their choices the newest sample."""
    best: dict[tuple[str, int], tuple[tuple[bool, Any, Any], tuple[Any, ...]]] = {}
    for label, step, bucket, at, entry, is_read in rows:
        key = (bool(is_read), bucket, at)
        if (label, step) not in best or key > best[(label, step)][0]:
            best[(label, step)] = (key, (label, at, entry))
    return sorted((row for _key, row in best.values()), key=lambda row: (row[0], row[1]))


FILE_DEVICES = (
    f"SELECT c.label, array_agg(DISTINCT c.device_id::text ORDER BY c.device_id::text) FROM ({CURRENT_FILES}) c"
    " GROUP BY c.label"
)
"""Per token file of an organization the devices that list it now (`file_devices`)."""


def record_reading(connection: Connection, owner: UUID, subscription: UUID | None) -> None:
    """The sample of the subscription a `quota` item measured (module docstring)."""
    primary = subscription is None
    if subscription is None:
        found = connection.execute(
            "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", (owner, SUBSCRIPTION)
        ).fetchone()
        if found is None:
            return
        subscription = UUID(str(found[0]))
    reading = reading_of(connection, subscription, owner, primary)
    if reading is None:
        return
    at = parse_time(reading["fetched_at"])
    windows = reading["windows"]
    if primary:
        state = own_usage(connection, owner, windows, at)
        fable = own_usage(connection, owner, windows, at, fable=True)
        limit = connection.execute("SELECT until FROM hub.quota_limit WHERE owner_id = %s", (owner,)).fetchone()
        if limit is not None and limit[0] is None:
            # limited without a known end: used up for an unknown time, whatever a window's reset (module docstring)
            state, fable = _unknown_release(state), _unknown_release(fable)
    else:
        # with the limit the hub keeps centrally at the time of the reading (ADR-818 section 6): the sample holds the
        # state the page showed then; a sample stored before the central limits existed keeps the state it was
        # stored with - no limit held then, so both rules give it the same state
        limit = limits.of(connection, str(subscription), at)
        state, fable = further_usage(windows, at, limit), further_usage(windows, at, limit, fable=True)
    connection.execute(
        UPSERT_SAMPLE,
        {
            "id": subscription,
            "owner": owner,
            "kind": SUBSCRIPTION,
            "primary": primary,
            "bucket": bucket_start(at),
            "at": at,
            "reading": Jsonb(reading),
            "state": Jsonb(state),
            "fable": Jsonb(fable),
        },
    )


def record_family_reading(connection: Connection, owner: UUID, family: str) -> None:
    """The sample of the owner's own subscription login of a further program's `family` after a `quota` item with
    `family` (module docstring): its newest reading as `store.family_records` gives it, with the states by the rule of
    a further subscription (`further_usage`) and the limit the hub keeps under the family's own key at the reading's
    time (`limits.own_key(owner, family)`, `own:<family>:<owner>`) - the state the summary's row of it shows
    (`agent_hub.subscriptions.summary.program_rows`). Kept with that record's ID, never with a record of the first
    program; nothing without the record or a reading."""
    found = next((item for item in family_records(connection, owner) if item.family == family), None)
    if found is None or found.reading is None:
        return
    reading = found.reading
    at = parse_time(reading["fetched_at"])
    windows = reading["windows"]
    limit = limits.of(connection, limits.own_key(owner, family), at)
    connection.execute(
        UPSERT_SAMPLE,
        {
            "id": found.identity.id,
            "owner": owner,
            "kind": FAMILY_KINDS[family],
            "primary": True,
            "bucket": bucket_start(at),
            "at": at,
            "reading": Jsonb(reading),
            "state": Jsonb(further_usage(windows, at, limit)),
            "fable": Jsonb(further_usage(windows, at, limit, fable=True)),
        },
    )


def _unknown_release(state: dict[str, Any]) -> dict[str, Any]:
    return state if state["usable"] else {**state, "release": None}


def record_operator(connection: Connection, device: UUID, snapshot: list[dict[str, Any]], at: datetime) -> None:
    """The samples of the token files of a device's snapshot (module docstring)."""
    for entry in snapshot:
        measured = at if entry["fetched_at"] is None else parse_time(entry["fetched_at"])
        connection.execute(UPSERT_OPERATOR, (device, entry["name"], bucket_start(measured), measured, Jsonb(entry)))


def file_sample(at: datetime, entry: dict[str, Any], until: datetime) -> dict[str, Any]:
    """The sample of a token file: its entry at its time and, from each later reset of its windows before `until` on,
    the entry then (`later`, only where it changes; module docstring)."""
    if "windows" not in entry:
        # a sample written before the snapshot entry was kept (the computed entry of `GET /v1/orgs/{org}/quotas`),
        # stored before 2026-12-02 with the Fable value of the old rule: lifted to today's (`fable_floor`)
        return {"at": format_time(at), "entry": fable_floor(entry)}
    found: dict[str, Any] = {"at": format_time(at), "entry": operator_entry(entry, at)}
    resets = sorted({parse_time(window["resets_at"]) for window in entry["windows"] if window["resets_at"] is not None})
    later: list[dict[str, Any]] = []
    last = found["entry"]
    for moment in resets:
        if at < moment < until and (changed := operator_entry(entry, moment)) != last:
            later.append({"from": format_time(moment), "entry": changed})
            last = changed
    return {**found, "later": later} if later else found


def prune(connection: Connection, now: datetime) -> int:
    """Remove the samples older than the retention, but the newest of each subscription the page lists; how many."""
    before = {"before": now - RETENTION}
    own = connection.execute(PRUNE_OWN, before).rowcount
    files = connection.execute(PRUNE_OPERATOR, before).rowcount
    return int(own + files)


@dataclass(frozen=True)
class Query:
    """A checked read: the span `[since, until)` cut into steps of `step` seconds."""

    since: datetime
    until: datetime
    step: int


def checked(since: str | None, until: str | None, step: str | None, now: datetime) -> Query:
    """The read of a request (module docstring; `400 request_invalid` with the pointer)."""
    span = period({"since": since, "until": until}, now, since_required=True)
    if step is None or STEP_RE.fullmatch(step) is None:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    seconds = int(step)
    if seconds < SAMPLE_SECONDS or (span.until - span.since) / timedelta(seconds=seconds) > MAX_POINTS:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    return Query(span.since, span.until, seconds)


def _params(query: Query, **more: Any) -> dict[str, Any]:
    return {
        "since": query.since,
        "until": query.until,
        "step": query.step,
        "sample": SAMPLE_SECONDS,
        "kinds": FAMILY_KIND_LIST,
        **more,
    }


def steps_of(query: Query) -> int:
    """The steps of a span, the last one cut at its end (`PIECE_STEPS`), counted from the span's length in ms as the
    course counts its times (`agent_hub.subscriptions.summary.series_steps`, `course_values`): a span that ends half a
    second after a step has that step too (Review 2 of #2028 at 46899235: whole seconds counted one step fewer than the
    chart's times)."""
    length = (query.until - query.since) // timedelta(milliseconds=1)
    return max(0, -(-length // (query.step * 1000)))


def own_rows(
    connection: Connection,
    user: UUID,
    query: Query,
    *,
    families: bool = False,
    records: Sequence[UUID] | None = None,
) -> list[tuple[Any, ...]]:
    """The rows of the caller's own samples in the span as the database gives them (`(record, at, reading, state,
    fable_state)`, the samples before the span first, then oldest first): the read alone, so a transaction holds no
    work of turning them into anything (`agent_hub.subscriptions.summary.read`). The samples before the span are those
    of the first program's records and, with `families` (the switch `multi_agent` on), of the owner's own subscription
    logins of the further programs' families too (`OWN_BEFORE_FAMILIES`); off, that branch is not read. `records`: the
    rows of those records only (`OWN_RECORD_SAMPLES`, `OWN_RECORD_BEFORE`), the records of the summary whose course is
    not prepared; None: every record, as the request of the summary read them before #2028."""
    if records is None:
        params = _params(query, user=user)
        before = OWN_BEFORE_FAMILIES if families else OWN_BEFORE
        return [row for statement in (before, OWN_SAMPLES) for row in connection.execute(statement, params)]
    if not records:
        return []
    params = _params(query, user=user, records=list(records))
    before = OWN_RECORD_BEFORE_FAMILIES if families else OWN_RECORD_BEFORE
    return [row for statement in (before, OWN_RECORD_SAMPLES) for row in connection.execute(statement, params)]


def shared_rows(connection: Connection, ids: list[UUID], query: Query) -> list[tuple[Any, ...]]:
    """The same rows of the records `ids` of other owners (ADR-703: the ones the caller's sessions may use,
    `agent_hub.subscriptions.shared.usable_by`); the caller's summary shows figures of them only, never a
    reading's measuring device."""
    params = _params(query, ids=ids)
    return [row for statement in (SHARED_BEFORE, SHARED_SAMPLES) for row in connection.execute(statement, params)]


def named_rows(connection: Connection, org: UUID, labels: list[str], query: Query) -> list[tuple[Any, ...]]:
    """The rows of an organization's token files `labels` in the span as the database gives them (`(label, at,
    entry)`, `NAMED_BEFORE`, `NAMED_SAMPLES`): the files a record of the summary named like them takes where it has no
    sample of its own (`agent_hub.subscriptions.summary.sources`), as the request of the summary read them before
    #2028 for every file (`operator_grouped` turns them into samples)."""
    if not labels:
        return []
    params = _params(query, org=org, labels=labels)
    return [row for statement in (NAMED_BEFORE, NAMED_SAMPLES) for row in connection.execute(statement, params)]


def file_tail_rows(connection: Connection, org: UUID, labels: list[str], query: Query) -> list[tuple[Any, ...]]:
    """The rows of `operator_rows` of an organization's token files `labels` only (`LABEL_BEFORE`, `NAMED_SAMPLES`),
    in a span on no grid of the buckets: the last step of a request's span that its end cuts, which the request computes
    from the samples of its prepared token files (`agent_hub.subscriptions.summary.last_step`)."""
    if not labels:
        return []
    params = _params(query, org=org, labels=labels)
    return [row for statement in (LABEL_BEFORE, NAMED_SAMPLES) for row in connection.execute(statement, params)]


def file_devices(connection: Connection, org: UUID) -> dict[str, tuple[str, ...]]:
    """Per token file of the organization the devices that list it now, sorted: what one statement of a file reads
    grows with their number (the job that prepares the course sizes its pieces by it), and they are the scope of the
    file's series (`OPERATOR_SAMPLES` reads only them; the job computes a series again when they change)."""
    return {
        str(label): tuple(str(device) for device in devices)
        for label, devices in connection.execute(FILE_DEVICES, {"org": org}).fetchall()
    }


def operator_label_rows(
    connection: Connection,
    org: UUID,
    labels: list[str],
    query: Query,
    parts: Sequence[Sequence[str]] | None = None,
) -> list[tuple[Any, ...]]:
    """The rows of `operator_rows` of the token files `labels` only: the read of one piece of the job that prepares the
    course (`agent_hub.subscriptions.prepared`), a few files of an organization at a time, never of a request. Before
    the piece its sample by the one rule of a token file before a time (`LABEL_BEFORE`, as `OPERATOR_BEFORE`), then the
    piece's steps (`LABEL_SAMPLES`): so every piece split, and every start of a span, gives the course of the samples
    read at once. With `parts` (the devices that list the files, in parts) one statement per part
    (`LABEL_BEFORE_PART`, `LABEL_SAMPLES_PART`), merged as the one statement chooses across devices: so a statement
    reads the rows of a part's devices only, also for a file more devices list than one statement may read
    (`prepared.file_sizes`)."""
    # the samples are placed by their buckets (`LABEL_SAMPLES`): a piece on the grid of the buckets
    assert all(moment.timestamp() % SAMPLE_SECONDS == 0 for moment in (query.since, query.until)), query
    params = _params(query, org=org, labels=labels, steps=steps_of(query))
    if parts is None:
        return [row for statement in (LABEL_BEFORE, LABEL_SAMPLES) for row in connection.execute(statement, params)]
    before: list[tuple[Any, ...]] = []
    samples: list[tuple[Any, ...]] = []
    for part in parts:
        values = {**params, "devices": [UUID(str(device)) for device in part]}
        before.extend(connection.execute(LABEL_BEFORE_PART, values).fetchall())
        samples.extend(connection.execute(LABEL_SAMPLES_PART, values).fetchall())
    return [*_merged_samples(before), *_merged_samples(samples)]


def record_rows(connection: Connection, owners: Mapping[UUID, UUID], query: Query) -> list[tuple[Any, ...]]:
    """The rows of the records of `owners` (record -> its owner) of any kind in the span (`(record, at, reading, state,
    fable_state)`, the newest sample of each before the span first, then the newest of each step, oldest first), only
    the samples stored under the record's owner (`PIECE_BEFORE`, `PIECE_SAMPLES`): for a record without a sample stored
    under another owner the rows `own_rows` gives its owner. The read of one piece of a span of the job that prepares
    the course (`agent_hub.subscriptions.prepared`, which keeps the pieces and the number of records small enough for
    100 ms per statement, and prepares only such records), never of a request."""
    # the samples are placed by their buckets (`PIECE_SAMPLES`): a piece on the grid of the buckets
    assert all(moment.timestamp() % SAMPLE_SECONDS == 0 for moment in (query.since, query.until)), query
    ids = list(owners)
    params = _params(query, ids=ids, owners=[owners[record] for record in ids], steps=steps_of(query))
    return [row for statement in (PIECE_BEFORE, PIECE_SAMPLES) for row in connection.execute(statement, params)]


def fable_floor(entry: dict[str, Any]) -> dict[str, Any]:
    """A stored token-file entry with its Fable value by today's rule (2026-12-02): the fullest of the 5 hours, the week
    and the week of Fable. A sample stored before counted the 5 hours and the week of Fable only, and the general value
    is the fuller of the 5 hours and the week, so today's Fable value is the fuller of the stored Fable value and the
    general one, as `operator_entry` gives it now. A fuller general value comes with its reset; a stored Fable value
    that is fuller or equal keeps the later of the two resets (no reset: never): a sample keeps one window, and a
    window counts as free once its reset has passed, so with the earlier reset Fable would read free while the general
    value still binds. So Fable stays at least as full as the general value at every time, never freer. An entry
    without a measurement or without a Fable part (an older hub) stays."""
    fable, used = entry.get("fable"), entry.get("used_percent")
    if not isinstance(fable, dict) or used is None:
        return entry
    stored, general = fable.get("used_percent"), entry.get("resets_at")
    if stored is None or stored < used:
        return {**entry, "fable": {**fable, "used_percent": used, "resets_at": general}}
    if _not_earlier(fable.get("resets_at"), general):
        return entry
    return {**entry, "fable": {**fable, "resets_at": general}}


def _not_earlier(reset: str | None, other: str | None) -> bool:
    """Whether `reset` comes no earlier than `other`; None (no reset) comes after every time."""
    return reset is None or (other is not None and parse_time(reset) >= parse_time(other))


def operator_rows(connection: Connection, org: UUID, query: Query) -> list[tuple[Any, ...]]:
    """The rows of an organization's token-file samples in the span as the database gives them (`(label, at, entry)`):
    the read alone (`operator_grouped` turns them into samples): the computation from every sample that a token
    file's prepared series equals; no request reads them (module docstring)."""
    params = _params(query, org=org)
    return [row for statement in (OPERATOR_BEFORE, OPERATOR_SAMPLES) for row in connection.execute(statement, params)]


def operator_grouped(rows: list[tuple[Any, ...]], until: datetime) -> list[dict[str, Any]]:
    """The samples of `operator_rows` per label (module docstring): `[{label, samples: [{at, entry, later?}]}]`."""
    found: dict[str, list[dict[str, Any]]] = {}
    for label, at, entry in rows:
        # `file_sample`: today's entry from the snapshot entry, or an older stored entry lifted by `fable_floor`
        found.setdefault(str(label), []).append(file_sample(at, entry, until))
    return [{"label": label, "samples": found[label]} for label in sorted(found)]
