"""The token use of a subscription per UTC hour (`hub.subscription_usage_hour`, migration
`20261225031248_subscription_usage_hour`; ADR-103 section 6, ADR-1191): what `shared` of `GET /v1/me/subscriptions`
sums for a running five hours and a running week, and `GET /v1/me/subscriptions/usage` for its spans, instead of the
five-minute rows of `hub.subscription_usage`.

A trigger of that table adds every written row to its hour, so no writer names the hours. Here are:

- `USED_SPANS`, the start of the reads (`agent_hub.subscriptions.usage`): the pairs of a subscription and a span the
  caller used at all, each with the first hour (`lo`) the sums answer for it. A span is read in three parts that never
  overlap: the five-minute rows from its start to `lo`, the hours from `lo` to the hour of now, the five-minute rows
  from there.
  `lo` is the first whole hour of the span, or the back-fill's `filled_from` when that is later, read in the same
  statement: the figures are those of the five-minute rows alone at every moment. `LISTED_SPANS` is the same for every
  pair, used by the caller or not, and `SPAN_PARTS` the three parts.
- the back-fill of the hours stored before the trigger existed, for the job `subscriptions.fill_usage_hours`: `enter`
  writes its row once, `fill` sums the hour before `filled_from` under that hour's exclusive lock and moves the mark in
  the same transaction, until `filled_to`. `SPAN` is a day longer than the longest running window, so every
  window after the back-fill reads the sums; of a longer span (`period=range`, up to 92 days) the hours before
  `filled_from` come from the five-minute rows.

**No wait for the disk.** The back-fill's transactions commit with `synchronous_commit` off, each for itself only, set
in the statement that enters or locks the mark, as a step of `agent_hub.reports.projection`: a commit that waits for
the flush of the write-ahead log took over 100 ms while others wrote (ADR-1191). The sums and the mark change in one
transaction, so a crash of the database before the next flush forgets the step as a whole, and the job sums the same
hour again from the five-minute rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from agent_hub.subscriptions.shared import SERVING_KIND

Connection = psycopg.Connection[Any]

HOUR = timedelta(hours=1)
SPAN = timedelta(days=8)
"""How far back the back-fill sums: the running week and a day more."""

FILLED = (
    "f AS MATERIALIZED (SELECT coalesce((SELECT filled_from FROM hub.subscription_usage_hour_fill WHERE id = 1),"
    " 'infinity'::timestamptz) AS at)"
)
"""The hour the sums are complete from (`at`), read in the statement that reads the sums."""
SPAN_PARTS = (
    ("subscription_usage_hour", "r.hour >= s.lo AND r.hour < %(last)s"),
    ("subscription_usage", "r.slot >= s.since AND r.slot < least(s.lo, %(until)s)"),
    ("subscription_usage", "r.slot >= greatest(s.lo, %(last)s) AND r.slot < %(until)s"),
)
"""The three parts of a span `s` of `USED_SPANS` or `LISTED_SPANS`: its whole hours up to the hour of its end from the
sums, the five-minute rows before and after them (module docstring)."""
LISTED_SPANS = (
    f"WITH {FILLED}, s AS MATERIALIZED"
    " (SELECT p.id, p.since, p.k, p.own, p.orgs::uuid[] AS orgs, greatest(p.whole, f.at) AS lo"
    " FROM unnest(%(ids)s::uuid[], %(sinces)s::timestamptz[], %(wholes)s::timestamptz[], %(own)s::boolean[],"
    " %(orgs)s::text[]) WITH ORDINALITY AS p(id, since, whole, own, orgs, k) CROSS JOIN f)"
)
"""Every pair `k` (from 1) of `ids` and `sinces`, with whether the caller owns the subscription and the organizations
whose sessions' use of it the caller sees (`agent_hub.subscriptions.usage.USES`)."""
USED_SPANS = (
    f"WITH {FILLED},"
    " used AS MATERIALIZED (SELECT h.credential_id FROM hub.subscription_usage_hour h WHERE h.user_id = %(caller)s"
    " AND h.credential_id = ANY(%(ids)s::uuid[]) AND h.hour >= %(first)s"
    " UNION SELECT u.credential_id FROM f JOIN hub.subscription_usage u ON u.user_id = %(caller)s"
    " AND u.slot >= %(first)s AND u.slot < f.at WHERE u.credential_id = ANY(%(ids)s::uuid[])),"
    " s AS MATERIALIZED (SELECT p.id, p.since, p.k, greatest(p.whole, f.at) AS lo"
    " FROM unnest(%(ids)s::uuid[], %(sinces)s::timestamptz[], %(wholes)s::timestamptz[])"
    " WITH ORDINALITY AS p(id, since, whole, k) JOIN used ON used.credential_id = p.id CROSS JOIN f)"
)
"""The pairs `k` (from 1) of `ids` and `sinces` whose subscription the caller used since `first`, the hour of the
earliest start: only they need a read, as the figures of every other pair are zero."""

STATE = "SELECT filled_from, filled_to FROM hub.subscription_usage_hour_fill WHERE id = 1"
ENTER = (
    "INSERT INTO hub.subscription_usage_hour_fill (id, filled_from, filled_to)"
    " SELECT 1, %(start)s::timestamptz, %(end)s::timestamptz"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s ON CONFLICT (id) DO NOTHING"
)
NEXT = (
    "SELECT filled_from, pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.subscription_usage_hour_fill WHERE id = 1 AND filled_from > filled_to FOR UPDATE SKIP LOCKED"
)
"""Locks the mark and lets the step's transaction commit without waiting for the disk (module docstring)."""
LOCK = (
    "SELECT pg_try_advisory_xact_lock(hashtext('hub.subscription_usage_hour'),"
    " (extract(epoch FROM %(hour)s::timestamptz) / 3600)::integer)"
)
"""The hour's exclusive lock against its writers, whose trigger holds the shared one."""
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
SUM = (
    "INSERT INTO hub.subscription_usage_hour (credential_id, hour, user_id, session_id, last_slot,"
    f" {', '.join(COUNTS)})"
    f" SELECT c.id, %(hour)s, u.user_id, u.session_id, u.last_slot, {', '.join(f'u.{name}' for name in COUNTS)}"
    " FROM hub.credential c CROSS JOIN LATERAL (SELECT r.user_id, r.session_id, max(r.slot) AS last_slot, "
    + ", ".join(f"sum(r.{name})::bigint AS {name}" for name in COUNTS)
    + " FROM hub.subscription_usage r WHERE r.credential_id = c.id AND r.slot >= %(hour)s AND r.slot < %(next)s"
    f" GROUP BY r.user_id, r.session_id) u WHERE {SERVING_KIND}"
    " ON CONFLICT (credential_id, hour, user_id, session_id) DO UPDATE SET last_slot = EXCLUDED.last_slot, "
    + ", ".join(f"{name} = EXCLUDED.{name}" for name in COUNTS)
)
"""The sums of one hour from its five-minute rows, a range of their primary key per subscription. Only a
subscription that serves sessions has such rows (`shared.SERVING_KIND`, `agent_hub.subscriptions.outbox`), so the other
credentials - the most of the table - are not looked up. A sum the trigger began for a late row is replaced: the
five-minute rows hold that row too."""
MOVE = "UPDATE hub.subscription_usage_hour_fill SET filled_from = %(hour)s WHERE id = 1"


def hour_of(at: datetime) -> datetime:
    """The start of the UTC hour of `at`."""
    return at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def whole_from(since: datetime) -> datetime:
    """The start of the first UTC hour that lies wholly after `since`."""
    hour = hour_of(since)
    return hour if hour == since else hour + HOUR


def enter(connection: Connection, now: datetime) -> bool:
    """Write the back-fill's row when it is missing - every hour after now is the trigger's alone -; whether hours are
    left to sum."""
    row = connection.execute(STATE).fetchone()
    if row is not None:
        return bool(row[0] > row[1])
    start = whole_from(now)
    connection.execute(ENTER, {"start": start, "end": start - SPAN})
    return True


def fill(connection: Connection) -> bool:
    """Sum the hour before the mark and move the mark; false when none is left, another hub process holds the mark or a
    writer holds the hour (the job's next pass goes on)."""
    row = connection.execute(NEXT).fetchone()
    if row is None:
        return False
    hour = row[0] - HOUR
    locked = connection.execute(LOCK, {"hour": hour}).fetchone()
    if locked is None or not locked[0]:
        return False
    connection.execute(SUM, {"hour": hour, "next": row[0]})
    connection.execute(MOVE, {"hour": hour})
    return True
