"""The course of the subscriptions' readings: what the chart "net free" of "My subscriptions" is computed from
(ADR-091 section 3c; 03-api.md section 4.8; 02-data-model.md section 2.8).

The figure of a provider ("net x% free") is the browser's (ADR-091 section 3b): the mean of the one figure of its
subscriptions, over the rows only the browser knows (sealed names and uses, a token file named like a record is that
record). The hub therefore keeps no figure of its own but, per subscription and measurement, what the browser computes
it from - the reading and the hub's states as `GET /v1/me/subscriptions` gives them at the reading's time - and the
browser computes the figure for every point of the chart with the code of the page.

- `record_reading(connection, owner, subscription)`: after a `quota` item (`agent_hub.usage.outbox`) the sample of the
  subscription it measured - the further one (`subscription`), or the owner's primary record (`None`): its reading
  (`agent_hub.subscriptions.store.reading_of`), `state` and `fable_state` at the reading's `fetched_at` (the rule of
  `agent_hub.models.quotas`, the primary record with its latest limit; a limit without a known end keeps it used up
  for an unknown time, so its states name no release, as the list's do once the windows' resets have passed). Nothing
  without a record or a reading; a record of another owner or of the other kind (primary or not) gets no row.
- `record_operator(connection, device, snapshot, at)`: after an `operator_quota` item whose snapshot the hub keeps
  (`agent_hub.models.outbox`; an older snapshot changes no sample) the sample of every token file of the snapshot: its
  snapshot entry with its windows, at its `fetched_at` (the snapshot's `at` for a file never read).
- One sample per subscription (token file: per device and label) and `SAMPLE_SECONDS` bucket of its measurement time:
  the newest measurement of the bucket wins. The devices measure every 15 minutes, so every measurement round is a
  sample; the bucket bounds the rows when a device reports more often (288 a day at most).
- `prune(connection, now)`: samples older than `RETENTION` (90 days, the retention of the monitoring's rollups) go
  (job `subscriptions.prune_history`), but the newest of each record and of each file a device lists now: the page
  counts every subscription with its newest reading, whatever its age.
- `answer(connection, user, query, platform)`: `GET /v1/me/subscriptions/history?since&until&step`. The span is that
  of `agent_hub.analysis.reads.period` (`since` required, `until` default now, at most 92 days); `step` in seconds,
  at least `SAMPLE_SECONDS`, at most `MAX_POINTS` steps; else `400 request_invalid` with the pointer. The span is cut
  into steps from `since`; per subscription first its newest sample before the span (when there is one: the page counts
  every subscription with its newest reading, also an older one), then the newest sample of each step with a
  measurement (`at` in the span), oldest first. `subscriptions`: the caller's own records (rights and scope of `GET
  /v1/me/subscriptions`), by ID. `shared` (ADR-703): the same of every subscription of another owner the caller's
  sessions may use (`agent_hub.subscriptions.shared.usable_by`, the scope of `shared` in `GET /v1/me/subscriptions`),
  by ID, each reading without its measuring device. `operator`: per organization the caller is an active member of
  (`agent_hub.orgs.logs.member_orgs`) and the verified platform log grants the operator's subscriptions, the token files
  of its active platform devices (the scope of `GET /v1/orgs/{org}/quotas`) per label, the newest read of its devices
  per step (a file never read only without a read one, as the page keeps the newest read), only for the files of the
  devices' current snapshots (the files the page lists: a removed file counts in no point, on the page as in the
  CLI); organizations by ID, labels by name. A token file's sample is its entry of `GET /v1/orgs/{org}/quotas`
  (`operator_entry`) at its time and, as that entry is computed at the time of the request (its fullest window and the
  release for Fable change when a window resets), `later`: the entry from each later reset of its windows on. The
  browser decides gaps (a step in which no subscription of a line - category and provider - was measured recently).
- Pages (`cursor`, 2026-12-04): a user holds up to `MAX_SUBSCRIPTIONS` (200) records, each with up to `MAX_POINTS` + 1
  samples, so the whole answer can be far larger than the 8 MiB the signed clients accept
  (`agent_runner.sync.http.MAX_RESPONSE_BYTES`). With `cursor` (`start` or the `next_cursor` of the page before) the
  answer is one page: the own records and those of `shared` (ADR-703), together by ID after the cursor, as many as
  fit into `PAGE_BYTES` of JSON (but always one, whose samples stay below 2 MiB) - the page's own ones in
  `subscriptions`, its shared ones in `shared` -, `operator` on the first page only (counted against the same bound),
  and `next_cursor` the ID of the page's last record while records follow it, else null. The records are read
  `PAGE_RECORDS` at a time, so a page loads at most that many records beyond the ones it returns. Without `cursor` the
  whole answer as before (clients from before; such a client gets an answer too large for it once a user holds many
  subscriptions, never a silently shortened one).
"""

from __future__ import annotations

import json
import re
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
from agent_hub.events.read import PAGE_BYTES  # the JSON of one page at most, well below the 8 MiB of signed clients
from agent_hub.log.platform import PlatformState
from agent_hub.models.quotas import OPERATOR_DEVICES, operator_entry, own_usage, subscription_usage
from agent_hub.monitoring.rollup import BUCKET_SECONDS, ROLLUP_RETENTION, bucket_start
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscriptions.shared import usable_by, without_device
from agent_hub.subscriptions.store import reading_of

Connection = psycopg.Connection[Any]
SAMPLE_SECONDS = BUCKET_SECONDS
RETENTION = ROLLUP_RETENTION
MAX_POINTS = 400
"""The most steps of one read: the longest range of the web (90 days in steps of 6 hours) asks for 361 (its 360 and
the lead step before them that holds the left end of the chart's centred axis, `leadRange` of the web)."""
STEP_RE = re.compile(r"^[1-9][0-9]{0,7}$")
FIRST = "start"
"""The `cursor` of the first page (module docstring)."""
CURSOR_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PAGE_RECORDS = 20
"""Records (own and shared, ADR-703) read from the store at a time while a page is filled."""
_IDS = "(%(ids)s::uuid[] IS NULL OR {column} = ANY(%(ids)s::uuid[]))"
"""Only the records of `ids` (a page's), or every record of the owner (`ids` None)."""

UPSERT_SAMPLE = (
    "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
    " SELECT c.id, c.owner_id, %(bucket)s, %(at)s, %(reading)s, %(state)s, %(fable)s FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = 'claude_subscription' AND c.is_primary = %(primary)s"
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
"""Per record (`which`: the caller's own - only those of `ids` when given -, or the shared ones of `ids`) the newest
sample of each step: one row per bucket, so the newest bucket of a step holds its newest measurement; chosen on the
keys alone, the payload joined through the primary key."""
OWN_SAMPLES = RECORD_SAMPLES.replace("{which}", f"p.owner_id = %(user)s AND {_IDS.format(column='p.credential_id')}")
SHARED_SAMPLES = RECORD_SAMPLES.replace("{which}", "p.credential_id = ANY(%(ids)s::uuid[])")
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
    "SELECT c.id, b.at, b.reading, b.state, b.fable_state FROM hub.credential c CROSS JOIN LATERAL ("
    "SELECT s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s WHERE s.credential_id = c.id"
    " AND s.bucket <= %(since)s AND s.at < %(since)s ORDER BY s.bucket DESC LIMIT 1) b"
    " WHERE {which} AND c.kind = 'claude_subscription' ORDER BY c.id"
)
"""Per record (`which`, as `RECORD_SAMPLES`) its newest sample before the span (through the primary key, one row
each)."""
OWN_BEFORE = RECORD_BEFORE.replace("{which}", f"c.owner_id = %(user)s AND {_IDS.format(column='c.id')}")
SHARED_BEFORE = RECORD_BEFORE.replace("{which}", "c.id = ANY(%(ids)s::uuid[])")
OWN_IDS = (
    "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription'"
    " AND (%s::uuid IS NULL OR id > %s::uuid) ORDER BY id"
)
"""The IDs of the own records after a cursor (None: all), by ID: the order of the answer and of its pages."""
OPERATOR_BEFORE = (
    f"SELECT DISTINCT ON (f.label) f.label, b.at, b.entry FROM ({CURRENT_FILES}) f"
    " CROSS JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = f.device_id"
    " AND o.label = f.label AND o.bucket <= %(since)s AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    f" ORDER BY f.label, {UNREAD.format(table='b')}, b.at DESC"
)
"""Per token file of the devices' current snapshots its newest sample before the span (through the primary key, one
lookup per device and file), the newest read of the devices per label."""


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
        state, fable = subscription_usage(windows, at), subscription_usage(windows, at, fable=True)
    connection.execute(
        UPSERT_SAMPLE,
        {
            "id": subscription,
            "owner": owner,
            "primary": primary,
            "bucket": bucket_start(at),
            "at": at,
            "reading": Jsonb(reading),
            "state": Jsonb(state),
            "fable": Jsonb(fable),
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
    cursor: str | None = None
    """`FIRST`, the ID a page continues after, or None for the whole answer (module docstring)."""


def checked(since: str | None, until: str | None, step: str | None, now: datetime, cursor: str | None = None) -> Query:
    """The read of a request (module docstring; `400 request_invalid` with the pointer)."""
    span = period({"since": since, "until": until}, now, since_required=True)
    if step is None or STEP_RE.fullmatch(step) is None:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    seconds = int(step)
    if seconds < SAMPLE_SECONDS or (span.until - span.since) / timedelta(seconds=seconds) > MAX_POINTS:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    if cursor is not None and cursor != FIRST and CURSOR_RE.fullmatch(cursor) is None:
        raise HubError("request_invalid", detail={"pointers": ["/cursor"]})
    return Query(span.since, span.until, seconds, cursor)


def _params(query: Query, **more: Any) -> dict[str, Any]:
    return {"since": query.since, "until": query.until, "step": query.step, "sample": SAMPLE_SECONDS, **more}


def _records(
    connection: Connection, statements: tuple[str, str], params: dict[str, Any], *, own: bool
) -> list[dict[str, Any]]:
    """The samples of the records `statements` choose, by ID; the reading of another owner's record without its
    measuring device (`agent_hub.subscriptions.shared.without_device`)."""
    found: dict[str, list[dict[str, Any]]] = {}
    for statement in statements:
        for record, at, reading, state, fable in connection.execute(statement, params):
            shown = reading if own else without_device(reading)
            sample = {"at": format_time(at), "reading": shown, "state": state, "fable_state": fable}
            found.setdefault(str(record), []).append(sample)
    return [{"id": record, "samples": found[record]} for record in sorted(found)]


def _own(connection: Connection, user: UUID, query: Query, ids: list[UUID] | None = None) -> list[dict[str, Any]]:
    """The entries of the own records (only those of `ids` when given) with a sample, by ID."""
    return _records(connection, (OWN_BEFORE, OWN_SAMPLES), _params(query, user=user, ids=ids), own=True)


def _shared(connection: Connection, query: Query, ids: list[UUID]) -> list[dict[str, Any]]:
    """The entries of the shared records of `ids` with a sample, by ID, each reading without its device."""
    return _records(connection, (SHARED_BEFORE, SHARED_SAMPLES), _params(query, ids=ids), own=False)


def _size(value: Any) -> int:
    """The bytes of `value` as JSON (the bound of a page)."""
    return len(json.dumps(value, separators=(",", ":")))


def _page(
    connection: Connection, user: UUID, query: Query, shared: list[UUID], room: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """One page after the cursor of the own records and the `shared` ones (ADR-703), together by ID: as many as fit
    into `room` bytes, at least one; the own ones, the shared ones and the cursor of the next page (None on the last
    one; module docstring)."""
    after = None if query.cursor in (None, FIRST) else query.cursor
    own = {UUID(str(row[0])) for row in connection.execute(OWN_IDS, (user, after, after))}
    ids = sorted(own | {found for found in shared if after is None or found > UUID(after)})
    page: list[tuple[bool, dict[str, Any]]] = []
    used = 0
    for start in range(0, len(ids), PAGE_RECORDS):
        chunk = ids[start : start + PAGE_RECORDS]
        mine = [found for found in chunk if found in own]
        others = [found for found in chunk if found not in own]
        entries = [(True, entry) for entry in _own(connection, user, query, mine)] if mine else []
        entries += [(False, entry) for entry in _shared(connection, query, others)] if others else []
        for is_own, entry in sorted(entries, key=lambda item: UUID(item[1]["id"])):
            size = _size(entry)
            if page and used + size > room:
                return (*_split(page), page[-1][1]["id"])
            page.append((is_own, entry))
            used += size
    return (*_split(page), None)


def _split(page: list[tuple[bool, dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return [entry for is_own, entry in page if is_own], [entry for is_own, entry in page if not is_own]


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


def _operator(connection: Connection, org: UUID, query: Query) -> list[dict[str, Any]]:
    found: dict[str, list[dict[str, Any]]] = {}
    params = _params(query, org=org)
    for statement in (OPERATOR_BEFORE, OPERATOR_SAMPLES):
        for label, at, entry in connection.execute(statement, params):
            # `file_sample`: today's entry from the snapshot entry, or an older stored entry lifted by `fable_floor`
            found.setdefault(str(label), []).append(file_sample(at, entry, query.until))
    return [{"label": label, "samples": found[label]} for label in sorted(found)]


def answer(connection: Connection, user: UUID, query: Query, platform: PlatformState | None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/history` (module docstring)."""
    orgs = [org.id for org in member_orgs(connection, user)]
    granted = [org for org in orgs if platform is not None and platform.operator_subscribed(str(org))]
    first = query.cursor in (None, FIRST)
    operator = (
        [{"org_id": str(org), "subscriptions": _operator(connection, org, query)} for org in granted] if first else []
    )
    shared = [found.id for found in usable_by(connection, user, platform).found]
    found: dict[str, Any] = {"since": format_time(query.since), "until": format_time(query.until), "step": query.step}
    if query.cursor is None:
        whole = _shared(connection, query, shared) if shared else []
        return {**found, "subscriptions": _own(connection, user, query), "shared": whole, "operator": operator}
    own, others, following = _page(connection, user, query, shared, PAGE_BYTES - _size(operator))
    return {**found, "subscriptions": own, "shared": others, "next_cursor": following, "operator": operator}
