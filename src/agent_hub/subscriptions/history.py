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
  `agent_hub.models.quotas`, the primary record with its latest limit). Nothing without a record or a reading; a record
  of another owner or of the other kind (primary or not) gets no row.
- `record_operator(connection, device, snapshot, at)`: after an `operator_quota` item (`agent_hub.models.outbox`) the
  sample of every token file of the snapshot: its entry of `GET /v1/orgs/{org}/quotas` (`operator_entry`) at its
  `fetched_at` (the snapshot's `at` for a file never read).
- One sample per subscription (token file: per device and label) and `SAMPLE_SECONDS` bucket of its measurement time:
  the newest measurement of the bucket wins. The devices measure every 15 minutes, so every measurement round is a
  sample; the bucket bounds the rows when a device reports more often (288 a day at most).
- `prune(connection, now)`: samples older than `RETENTION` (90 days, the retention of the monitoring's rollups) go
  (job `subscriptions.prune_history`).
- `answer(connection, user, query, platform)`: `GET /v1/me/subscriptions/history?since&until&step`. The span is that
  of `agent_hub.analysis.reads.period` (`since` required, `until` default now, at most 92 days); `step` in seconds,
  at least `SAMPLE_SECONDS`, at most `MAX_POINTS` steps; else `400 request_invalid` with the pointer. The span is cut
  into steps from `since`; per subscription first its newest sample before the span (when there is one: the page counts
  every subscription with its newest reading, also an older one), then the newest sample of each step with a
  measurement (`at` in the span), oldest first. `subscriptions`: the caller's own records (rights and scope of `GET
  /v1/me/subscriptions`), by ID. `operator`: per organization the caller is an active member of
  (`agent_hub.orgs.logs.member_orgs`) and the verified platform log grants the operator's subscriptions, the token files
  of its active platform devices (the scope of `GET /v1/orgs/{org}/quotas`) per label, the newest of its devices per
  step (the sample before the span only for a file of a device's current snapshot: the files the page lists);
  organizations by ID, labels by name. The browser decides gaps (a step in which no subscription of a provider
  was measured recently).
"""

from __future__ import annotations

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
from agent_hub.log.platform import PlatformState
from agent_hub.models.quotas import OPERATOR_DEVICES, operator_entry, own_usage, subscription_usage
from agent_hub.monitoring.rollup import BUCKET_SECONDS, ROLLUP_RETENTION, bucket_start
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscriptions.store import reading_of

Connection = psycopg.Connection[Any]
SAMPLE_SECONDS = BUCKET_SECONDS
RETENTION = ROLLUP_RETENTION
MAX_POINTS = 400
"""The most steps of one read: the longest range of the web (90 days in steps of 6 hours) asks for 360."""
STEP_RE = re.compile(r"^[1-9][0-9]{0,7}$")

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
OWN_SAMPLES = (
    f"SELECT DISTINCT ON (s.credential_id, {STEP_OF.format(table='s')}) s.credential_id, s.at, s.reading, s.state,"
    f" s.fable_state FROM hub.subscription_sample s WHERE s.owner_id = %(user)s AND{IN_SPAN.format(table='s')}"
    f" ORDER BY s.credential_id, {STEP_OF.format(table='s')}, s.at DESC"
)
OPERATOR_SAMPLES = (
    f"SELECT DISTINCT ON (o.label, {STEP_OF.format(table='o')}) o.label, o.at, o.entry FROM hub.operator_sample o"
    f" WHERE o.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')}) AND{IN_SPAN.format(table='o')}"
    f" ORDER BY o.label, {STEP_OF.format(table='o')}, o.at DESC"
)
OWN_BEFORE = (
    "SELECT c.id, b.at, b.reading, b.state, b.fable_state FROM hub.credential c CROSS JOIN LATERAL ("
    "SELECT s.at, s.reading, s.state, s.fable_state FROM hub.subscription_sample s WHERE s.credential_id = c.id"
    " AND s.bucket <= %(since)s AND s.at < %(since)s ORDER BY s.bucket DESC LIMIT 1) b"
    " WHERE c.owner_id = %(user)s AND c.kind = 'claude_subscription' ORDER BY c.id"
)
"""Per own record its newest sample before the span (through the primary key, one row each)."""
OPERATOR_BEFORE = (
    "SELECT DISTINCT ON (f.label) f.label, b.at, b.entry FROM ("
    "SELECT q.device_id, e.value->>'name' AS label FROM hub.operator_quota q CROSS JOIN LATERAL"
    f" jsonb_array_elements(q.snapshot) e WHERE q.device_id IN ({OPERATOR_DEVICES.replace('%s', '%(org)s')})) f"
    " CROSS JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = f.device_id"
    " AND o.label = f.label AND o.bucket <= %(since)s AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    " ORDER BY f.label, b.at DESC"
)
"""Per token file of the devices' current snapshots its newest sample before the span (through the primary key, one
lookup per device and file), the newest of the devices per label."""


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


def record_operator(connection: Connection, device: UUID, snapshot: list[dict[str, Any]], at: datetime) -> None:
    """The samples of the token files of a device's snapshot (module docstring)."""
    for entry in snapshot:
        measured = at if entry["fetched_at"] is None else parse_time(entry["fetched_at"])
        sample = Jsonb(operator_entry(entry, measured))
        connection.execute(UPSERT_OPERATOR, (device, entry["name"], bucket_start(measured), measured, sample))


def prune(connection: Connection, now: datetime) -> int:
    """Remove the samples older than the retention; how many."""
    before = now - RETENTION
    own = connection.execute("DELETE FROM hub.subscription_sample WHERE bucket < %s", (before,)).rowcount
    files = connection.execute("DELETE FROM hub.operator_sample WHERE bucket < %s", (before,)).rowcount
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
    return {"since": query.since, "until": query.until, "step": query.step, "sample": SAMPLE_SECONDS, **more}


def _own(connection: Connection, user: UUID, query: Query) -> list[dict[str, Any]]:
    found: dict[str, list[dict[str, Any]]] = {}
    params = _params(query, user=user)
    for statement in (OWN_BEFORE, OWN_SAMPLES):
        for record, at, reading, state, fable in connection.execute(statement, params):
            sample = {"at": format_time(at), "reading": reading, "state": state, "fable_state": fable}
            found.setdefault(str(record), []).append(sample)
    return [{"id": record, "samples": found[record]} for record in sorted(found)]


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
            # samples stored before 2026-12-02 carry the Fable value of the old rule
            found.setdefault(str(label), []).append({"at": format_time(at), "entry": fable_floor(entry)})
    return [{"label": label, "samples": found[label]} for label in sorted(found)]


def answer(connection: Connection, user: UUID, query: Query, platform: PlatformState | None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/history` (module docstring)."""
    orgs = [org.id for org in member_orgs(connection, user)]
    granted = [org for org in orgs if platform is not None and platform.operator_subscribed(str(org))]
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "step": query.step,
        "subscriptions": _own(connection, user, query),
        "operator": [{"org_id": str(org), "subscriptions": _operator(connection, org, query)} for org in granted],
    }
