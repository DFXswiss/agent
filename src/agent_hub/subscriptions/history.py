"""The course of the subscriptions' readings: what the chart "net free" of "My subscriptions" is computed from
(ADR-091 section 3c; 03-api.md section 4.8; 02-data-model.md section 2.8).

The figure of a provider ("net x% free") is computed by the hub (`agent_hub.subscriptions.summary`, ADR-091 section 3b
as of 2026-12-04) for every point of the chart, from what this module keeps per subscription and measurement: the
reading and the hub's states as `GET /v1/me/subscriptions` gives them at the reading's time. No figure is stored, so a
change of the rule applies to every stored sample at the next read.

A sample keeps the states it was stored with. Since 2026-12-15 (ADR-818 section 6, amendment) a whole window at
100 % or more without a known reset makes a subscription used up for an unknown time
(`agent_hub.models.quotas.subscription_state`); a sample stored before holds `usable` there. Its figure is 0 % free
under both states (the window leaves no share, `agent_hub.subscriptions.summary.window_product`), so the course shows
the same; no sample is rewritten (E-66).

- `record_reading(connection, owner, subscription)`: after a `quota` item (`agent_hub.usage.outbox`) the sample of the
  subscription it measured - the further one (`subscription`), or the owner's primary record (`None`): its reading
  (`agent_hub.subscriptions.store.reading_of`), `state` and `fable_state` at the reading's `fetched_at` (the rule of
  `agent_hub.models.quotas`, the primary record with its latest limit; a limit without a known end keeps it used up
  for an unknown time, so its states name no release, as the list's do once the windows' resets have passed). Nothing
  without a record or a reading; a record of another owner or of the other kind (primary or not) gets no row.
- `record_family_reading(connection, owner, family)`: after a `quota` item with `family` the sample of the owner's
  own subscription login of that family (the second agent program, kept in `subscription_quota`): its reading and
  its states by the rule of a further subscription with the limit of the family's own key (`own:<family>:<owner>`),
  under that record's ID - never mixed into a sample of the first program's records. The course shows it as
  the line of that program.
- `record_program_reading(connection, owner, family, record)`: the same after a `quota` item that names its record
  beside the `family`, for exactly that record of the owner.
- One sample per subscription and `SAMPLE_SECONDS` bucket of its measurement time:
  the newest measurement of the bucket wins. The devices measure every 15 minutes, so every measurement round is a
  sample; the bucket bounds the rows when a device reports more often (288 a day at most).
- `prune(connection, now)`: samples older than `RETENTION` (90 days, the retention of the monitoring's rollups) go
  (job `subscriptions.prune_history`), but the newest of each record: the page counts every subscription with its
  newest reading, whatever its age. A record's samples stay while one of them waits for the steps the job
  `subscriptions.fill_gaps` writes from the sample before it (`hub.subscription_step_gap`,
  `agent_hub.subscriptions.steps`): they go with the next pass after the job's. The samples of the token files that
  counted as subscriptions before 2026-12-27 (`hub.operator_sample`, ADR-538) are written and read no more; they go
  after the same 90 days, each with its copy in `hub.row_history`.
- `checked(since, until, step, now)`: the span of the course of `GET /v1/me/subscriptions/summary`. The span is that
  of `agent_hub.analysis.reads.period` (`since` required, `until` default now, at most 92 days); `step` in seconds,
  at least `SAMPLE_SECONDS`, at most `MAX_POINTS` steps; else `400 request_invalid` with the pointer.
- The samples themselves are read by the write path alone (`agent_hub.subscriptions.steps`): the course is read from
  the rows it prepares with each sample (`agent_hub.subscriptions.stepcourse`, ADR-2721), and no sample leaves the hub
  (the summary sends figures only).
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
from agent_hub.credentials.records import SUBSCRIPTION, load_identity
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.models import limits
from agent_hub.models.quotas import further_usage, own_usage
from agent_hub.monitoring.rollup import BUCKET_SECONDS, ROLLUP_RETENTION, bucket_start
from agent_hub.subscriptions import steps
from agent_hub.subscriptions.store import FAMILY_KINDS, access_keys, family_records, reading_of, readings_of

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
    " state = EXCLUDED.state, fable_state = EXCLUDED.fable_state WHERE hub.subscription_sample.at <= EXCLUDED.at"
    " RETURNING owner_id"
)
"""The sample of a record of the owner; a newer measurement of a bucket replaces the stored one and keeps the stored
row's owner (a bucket the former owner of a transferred record measured stays that owner's), whose sample the course
reads by the owner stored with it: the steps are written under that owner (`store_sample`)."""
PRUNE_OWN = (
    "DELETE FROM hub.subscription_sample s WHERE s.bucket < %(before)s AND EXISTS (SELECT 1 FROM"
    " hub.subscription_sample n WHERE n.credential_id = s.credential_id AND n.bucket > s.bucket)"
    " AND NOT EXISTS (SELECT 1 FROM hub.subscription_step_gap g WHERE g.credential_id = s.credential_id)"
)
"""The samples older than the retention, but the newest of each record: the page counts every subscription with its
newest reading, whatever its age (the samples go with their record). None of a record while it has a gap row
(`hub.subscription_step_gap`, a probe of the prefix of its primary key): the job `subscriptions.fill_gaps` writes the
steps of that sample from the owner's sample before it, which after a long pause is older than the retention, so the
pruning waits for the job's next pass (a gap row lives seconds) and takes those samples with its own next pass."""
PRUNE_OPERATOR = "DELETE FROM hub.operator_sample WHERE bucket < %(before)s"
"""The samples of the token files of earlier (module docstring) older than the retention, the newest included: nothing
lists a token file any more."""
PRUNE_NEWEST_OWN = (
    "DELETE FROM hub.subscription_newest w WHERE w.at < %(before)s AND NOT EXISTS (SELECT 1 FROM"
    " hub.subscription_sample s WHERE s.credential_id = w.credential_id AND s.owner_id = w.owner_id"
    " AND s.bucket > w.at - make_interval(secs => %(sample)s) AND s.bucket <= w.at AND s.at = w.at)"
)
"""The figures of a newest sample (`agent_hub.subscriptions.steps`) go with it: those of a former owner's, whose record
has a newer one."""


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
    store_sample(
        connection,
        subscription,
        owner,
        kind=SUBSCRIPTION,
        primary=primary,
        at=at,
        reading=reading,
        state=state,
        fable=fable,
    )


def store_sample(
    connection: Connection,
    record: UUID,
    owner: UUID,
    *,
    kind: str,
    primary: bool,
    at: datetime,
    reading: dict[str, Any],
    state: dict[str, Any],
    fable: dict[str, Any],
) -> bool:
    """Keep the sample of a record of the owner (`UPSERT_SAMPLE`: nothing for a record of another owner or kind, nor
    for an older measurement of its bucket) and, when it was kept, write its steps in the same transaction under the
    owner the stored row keeps (`agent_hub.subscriptions.steps.write_record`); whether it was kept. The record's lock
    of the steps comes first (`steps.lock_record`): a step of the job `subscriptions.fill_gaps` that holds it ends
    before this sample is stored, and none starts on the record before this transaction commits."""
    steps.lock_record(connection, record)
    stored = connection.execute(
        UPSERT_SAMPLE,
        {
            "id": record,
            "owner": owner,
            "kind": kind,
            "primary": primary,
            "bucket": bucket_start(at),
            "at": at,
            "reading": Jsonb(reading),
            "state": Jsonb(state),
            "fable": Jsonb(fable),
        },
    ).fetchone()
    if stored is not None:
        steps.write_record(connection, record, UUID(str(stored[0])), at, (reading, state, fable))
    return stored is not None


def record_program_reading(connection: Connection, owner: UUID, family: str, record: UUID) -> None:
    """The sample of exactly the owner's record `record` of a further program's `family`, after a `quota` item that
    names both (module docstring): its newest reading with the states every reader of the record sees
    (`store.rows_for`), by the limits kept under its keys (`store.access_keys`) at the reading's time. Nothing without
    the record or a reading."""
    kind = FAMILY_KINDS[family]
    identity = load_identity(connection, record, kind)
    if identity is None or identity.owner.id != owner:
        return
    reading = readings_of(connection, [record]).get(record)
    if reading is None:
        return
    at, windows = parse_time(reading["fetched_at"]), reading["windows"]
    held = limits.active(connection, access_keys(identity), at)
    limit = limits.state([found for of_key in held.values() for found in of_key])
    store_sample(
        connection,
        record,
        owner,
        kind=kind,
        primary=identity.primary,
        at=at,
        reading=reading,
        state=further_usage(windows, at, limit),
        fable=further_usage(windows, at, limit, fable=True),
    )


def record_family_reading(connection: Connection, owner: UUID, family: str) -> None:
    """The sample of the owner's primary subscription login of a further program's `family` after a `quota` item with
    `family` (module docstring): its newest reading as `store.family_records` gives it, with the states by the rule of
    a further subscription (`further_usage`) and the limit the hub keeps under the family's own key at the reading's
    time (`limits.own_key(owner, family)`, `own:<family>:<owner>`) - the state the summary's row of it shows
    (`agent_hub.subscriptions.summary.program_rows`). Kept with that record's ID, never with a record of the first
    program; nothing without the record or a reading."""
    own = [item for item in family_records(connection, owner) if item.identity.primary]
    found = next((item for item in own if item.family == family), None)
    if found is None or found.reading is None:
        return
    reading = found.reading
    at = parse_time(reading["fetched_at"])
    windows = reading["windows"]
    limit = limits.of(connection, limits.own_key(owner, family), at)
    store_sample(
        connection,
        UUID(str(found.identity.id)),
        owner,
        kind=FAMILY_KINDS[family],
        primary=True,
        at=at,
        reading=reading,
        state=further_usage(windows, at, limit),
        fable=further_usage(windows, at, limit, fable=True),
    )


def _unknown_release(state: dict[str, Any]) -> dict[str, Any]:
    return state if state["usable"] else {**state, "release": None}


def prune(connection: Connection, now: datetime) -> int:
    """Remove the samples older than the retention, but the newest of each subscription, and the figures of the newest
    samples that went; how many samples."""
    before = {"before": now - RETENTION}
    own = connection.execute(PRUNE_OWN, before).rowcount
    files = connection.execute(PRUNE_OPERATOR, before).rowcount
    connection.execute(PRUNE_NEWEST_OWN, {**before, "sample": SAMPLE_SECONDS})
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
