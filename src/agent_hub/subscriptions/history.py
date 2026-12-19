"""The course of the subscriptions' readings: what the chart "net free" of "My subscriptions" is computed from
(ADR-091 section 3c; 03-api.md section 4.8; 02-data-model.md section 2.8).

The figure of a provider ("net x% free") is computed by the hub (`agent_hub.subscriptions.summary`, ADR-091 section 3b
as of 2026-12-04) for every point of the chart, from what this module keeps per subscription and measurement: the
reading and the hub's states as `GET /v1/me/subscriptions` gives them at the reading's time. No figure is stored, so a
change of the rule applies to every stored sample at the next read.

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
  under that record's ID - never mixed into a sample of the first program's records. The course reads it as the
  course of that row (`record_rows` with the source `program`, `SOURCE_RECORDS`).
- `record_operator(connection, device, snapshot, at)`: after an `operator_quota` item whose snapshot the hub keeps
  (`agent_hub.models.outbox`; an older snapshot changes no sample) the sample of every token file of the snapshot: its
  snapshot entry with its windows, at its `fetched_at` (the snapshot's `at` for a file never read).
- One sample per subscription (token file: per device and label) and `SAMPLE_SECONDS` bucket of its measurement time:
  the newest measurement of the bucket wins. The devices measure every 15 minutes, so every measurement round is a
  sample; the bucket bounds the rows when a device reports more often (288 a day at most).
- `prune(connection, now)`: samples older than `RETENTION` (90 days, the retention of the monitoring's rollups) go
  (job `subscriptions.prune_history`), but the newest of each record and of each file a device lists now: the page
  counts every subscription with its newest reading, whatever its age.
- `checked(since, until, step, now)`: a span of the course. The span is that of `agent_hub.analysis.reads.period`
  (`since` required, `until` default now, at most 92 days); `step` in seconds, at least `SAMPLE_SECONDS`, at most
  `MAX_POINTS` steps; else `400 request_invalid` with the pointer. `GET /v1/me/subscriptions/summary` takes such a span
  only from a client of an older release, as the range of the page with the same step and length
  (`agent_hub.subscriptions.course.matching`).
- `record_rows(connection, source, record, user, query)` and `label_rows(connection, org, label, query)`: the rows of
  the samples of one subscription in the span cut into steps from `since`, as the database gives them (the read alone,
  one subscription per statement, in the short transactions of the job `subscriptions.courses`,
  `agent_hub.subscriptions.course`; the summary builds its samples from them afterwards, `summary.course_of`): first
  its newest sample before the span (when there is one: the page counts every subscription with its newest reading,
  also an older one), then the newest sample of each step with a measurement (`at` in the span), oldest first.
  `record_rows`: one record of a row of the summary by its `source` (`RECORD_SOURCES`) - an own record of the first
  program (`record`), the caller's own subscription login of a further program's family (`program`), or a record of
  another owner the caller's sessions may use (`shared`, ADR-703, `agent_hub.subscriptions.shared.usable_by`, the scope
  of `shared` in `GET /v1/me/subscriptions`); the sample before the span only of a record of that kind and owner, as
  the summary read them per owner before (`SOURCE_RECORDS`). `label_rows`, grouped per label by `operator_grouped`: one
  token file (`label`, one of `labels(connection, org)`) of an organization's active platform devices (the scope of
  `GET /v1/orgs/{org}/quotas`), the newest read of its devices per step (a file never read only without a read one, as
  the page keeps the newest read), only for the devices whose current snapshot lists it (the files the page lists: a
  removed file counts in no point). A token file's sample is its entry of `GET /v1/orgs/{org}/quotas`
  (`operator_entry`) at its time and, as that entry is computed at the time of the request (its fullest window and the
  release for Fable change when a window resets), `later`: the entry from each later reset of its windows on. These
  samples never leave the hub (the summary sends figures only).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_POINTS = 400
"""The most steps of one read: the longest range of the web (90 days in steps of 6 hours) asks for 361 (its 360 and
the lead step before them that holds the left end of the chart's centred axis, `leadRange` of the web)."""
STEP_RE = re.compile(r"^[1-9][0-9]{0,7}$")

UPSERT_SAMPLE = (
    "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
    " SELECT c.id, c.owner_id, %(bucket)s, %(at)s, %(reading)s, %(state)s, %(fable)s FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary = %(primary)s"
    " ON CONFLICT (credential_id, bucket) DO UPDATE SET at = EXCLUDED.at, reading = EXCLUDED.reading,"
    " state = EXCLUDED.state, fable_state = EXCLUDED.fable_state WHERE hub.subscription_sample.at <= EXCLUDED.at"
)
UPSERT_OPERATOR = (
    "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, label, bucket) DO UPDATE SET at = EXCLUDED.at, entry = EXCLUDED.entry"
    " WHERE hub.operator_sample.at <= EXCLUDED.at"
)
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
"""Per record (`which`) the newest sample of each step: one row per bucket, so the newest bucket of a step holds its
newest measurement; chosen on the keys alone, the payload joined through the primary key."""
ONE_SAMPLES = (
    "SELECT s.credential_id, s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s"
    " WHERE s.credential_id = %(id)s AND s.bucket = ANY(ARRAY(SELECT max(p.bucket) FROM hub.subscription_sample p"
    " WHERE p.credential_id = %(id)s AND p.bucket >= %(since)s AND p.bucket < %(until)s"
    " GROUP BY floor(extract(epoch FROM p.bucket - %(since)s) / %(step)s))) ORDER BY s.at"
)
"""The samples in the span of one record (`record_rows`): the newest of each step, chosen on the primary key
`(credential_id, bucket)` alone (an index-only scan), the payload of the chosen ones through it. The span of a range of
the page (`agent_hub.subscriptions.course.window`) starts on a step and its step is a multiple of `SAMPLE_SECONDS`, and
a sample's bucket is the start of the 5-minute bucket of its time (`bucket_start`), so a sample lies in the span and in
a step exactly when its bucket does: the samples `RECORD_SAMPLES` chooses by their time (`aligned`). On 200 records
measured every 15 minutes over 90 days, written in time order, it took 9 to 15 ms per record for 90 days (an empty
cache included) where `RECORD_SAMPLES` of one record took 47 ms, reading every sample's row for its time."""
CURRENT_FILES = (
    "SELECT q.device_id, e.value->>'name' AS label FROM hub.operator_quota q CROSS JOIN LATERAL"
    f" jsonb_array_elements(q.snapshot) e WHERE q.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')})"
)
"""The token files of the organization's devices' current snapshots: the files the page lists."""
LABELS = f"SELECT DISTINCT c.label FROM ({CURRENT_FILES}) c WHERE c.label IS NOT NULL ORDER BY c.label"
"""The labels of the token files the page lists (`labels`), by name."""
UNREAD = "({table}.entry->>'fetched_at') IS NULL"
"""A sample of a file never read: it counts only without a read one (the page keeps the newest read)."""
OPERATOR_SAMPLES = (
    "SELECT o.label, o.at, o.entry FROM hub.operator_sample o JOIN ("
    f"SELECT DISTINCT ON ({STEP_OF.format(table='p')}) p.device_id, p.label, p.bucket"
    f" FROM hub.operator_sample p WHERE p.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')})"
    f" AND p.label = %(label)s AND{IN_SPAN.format(table='p')}"
    f" AND (p.device_id, p.label) IN (SELECT c.device_id, c.label FROM ({CURRENT_FILES}) c)"
    f" ORDER BY {STEP_OF.format(table='p')}, {UNREAD.format(table='p')}, p.at DESC) n"
    " ON o.device_id = n.device_id AND o.label = n.label AND o.bucket = n.bucket ORDER BY o.at"
)
"""Of the token file `label` the page lists (`CURRENT_FILES`: a device and a file of its current snapshot - a device
that dropped the file no longer counts for it, as on the page) the newest read sample of each step, of any of those
devices, chosen on the keys and the read flag, the payload joined through the primary key."""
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
FAMILY_KIND_LIST = list(FAMILY_KINDS.values())
"""The kinds of the owner's own subscription logins of the further programs' families, whose readings have samples
beside the first program's (`record_family_reading`)."""
RECORD_SOURCES = ("record", "program", "shared")
"""The sources of the summary's rows that are records (`agent_hub.subscriptions.summary.Row.source`)."""
SOURCE_RECORDS = {
    "record": (
        "SELECT r.id FROM hub.credential r"
        " WHERE r.id = %(id)s AND r.owner_id = %(user)s AND r.kind = 'claude_subscription'"
    ),
    "program": (
        "SELECT r.id FROM hub.credential r"
        " WHERE r.id = %(id)s AND r.owner_id = %(user)s AND r.kind = ANY(%(kinds)s) AND r.is_primary"
    ),
    "shared": "SELECT r.id FROM hub.credential r WHERE r.id = %(id)s AND r.kind = 'claude_subscription'",
}
"""The record of a row by its source, through the primary key: an own record of the first program, the caller's own
subscription login of a further program's family (`FAMILY_KIND_LIST`, as `agent_hub.subscriptions.store.FAMILY_RECORDS`
reads them), a record of the first program of another owner. A record of another kind or owner has no sample before
the span."""
ONE_BEFORE = {source: RECORD_BEFORE.replace("{records}", records) for source, records in SOURCE_RECORDS.items()}
"""The newest sample before the span of one record of a source (`record_rows`)."""
OPERATOR_BEFORE = (
    f"SELECT DISTINCT ON (f.label) f.label, b.at, b.entry FROM ({CURRENT_FILES}) f"
    " CROSS JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = f.device_id"
    " AND o.label = f.label AND o.bucket <= %(since)s AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    f" WHERE f.label = %(label)s ORDER BY f.label, {UNREAD.format(table='b')}, b.at DESC"
)
"""Of the token file `label` of the devices' current snapshots its newest sample before the span (through the primary
key, one lookup per device), the newest read of the devices."""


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


def aligned(query: Query) -> bool:
    """The span starts on a 5-minute bucket and its step is a whole number of buckets (`ONE_SAMPLES`)."""
    since = (query.since - EPOCH) / timedelta(seconds=1)
    return since % SAMPLE_SECONDS == 0 and query.step % SAMPLE_SECONDS == 0


def record_rows(connection: Connection, source: str, record: UUID, user: UUID, query: Query) -> list[tuple[Any, ...]]:
    """The rows of one record's samples in the span as the database gives them (`(record, at, reading, state,
    fable_state)`, the sample before the span first, then oldest first; module docstring): the read alone, so a
    transaction holds no work of turning them into anything. `source` is the source of the summary's row of the record
    (`RECORD_SOURCES`), `user` the caller; the caller's summary shows figures of a record of another owner only, never a
    reading's measuring device. The span must be `aligned` (`ONE_SAMPLES`), else `ValueError`."""
    if not aligned(query):
        raise ValueError("the span of a record's samples starts on a 5-minute bucket and steps in whole buckets")
    params = _params(query, id=record, user=user)
    return [row for statement in (ONE_BEFORE[source], ONE_SAMPLES) for row in connection.execute(statement, params)]


def labels(connection: Connection, org: UUID) -> list[str]:
    """The labels of the token files of the organization's devices' current snapshots (`LABELS`), by name."""
    return [str(row[0]) for row in connection.execute(LABELS, {"org": org})]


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


def label_rows(connection: Connection, org: UUID, label: str, query: Query) -> list[tuple[Any, ...]]:
    """The rows of the samples of an organization's token file `label` in the span as the database gives them
    (`(label, at, entry)`, the sample before the span first, then oldest first): the read alone (`operator_grouped`
    turns them into samples, outside the transaction)."""
    params = _params(query, org=org, label=label)
    return [row for statement in (OPERATOR_BEFORE, OPERATOR_SAMPLES) for row in connection.execute(statement, params)]


def operator_grouped(
    rows: list[tuple[Any, ...]], until: datetime, pace: Callable[[], None] = lambda: None
) -> list[dict[str, Any]]:
    """The samples of `label_rows` per label (module docstring): `[{label, samples: [{at, entry, later?}]}]`; `pace` is
    called before every row (the job's `agent_hub.subscriptions.jobs.Pace`)."""
    found: dict[str, list[dict[str, Any]]] = {}
    for label, at, entry in rows:
        pace()
        # `file_sample`: today's entry from the snapshot entry, or an older stored entry lifted by `fable_floor`
        found.setdefault(str(label), []).append(file_sample(at, entry, until))
    return [{"label": label, "samples": found[label]} for label in sorted(found)]
