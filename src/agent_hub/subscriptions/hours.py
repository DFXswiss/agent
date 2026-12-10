"""Token use per hour on "My subscriptions" (SUB-HOURS, ADR-896; 03-api.md section 4.8): the answer of `GET
/v1/me/subscriptions/usage/hours`, from which the bar chart "Token use per hour" of "My subscriptions" is drawn.

The subscriptions are those the page lists (`agent_hub.subscriptions.summary`), each in the line (category and
provider) of the course "net free" it counts in: every subscription record of the caller - `workspace` when it is the
primary record, its use names the pool or an organization (`hub.subscription_use`) or it does not verify (the hub's
own verdict, `verdict_rule`; the rule of `summary._records`), else `view` - and every subscription of the caller's
workspace (`shared.usable_by`, ADR-703, ADR-896), in `workspace`.
Per hour and line the tokens (the sum of the four token counts, the `tokens` of the usage overview) of:

- every row of an own record (everybody's use, ADR-103 section 3);
- every row of a workspace subscription by the sessions of its workspace organizations (`Shared.workspace`) and every
  row of the caller (ADR-896 section 2) - the rows the usage overview shows of it;
- beside them, the line `other`: the caller's own rows on every other subscription of another owner (ADR-103 section 3:
  another person's primary record a prompt of the caller ran on, a further record released no more), listed only when
  it holds tokens in the span.

A line of `workspace` or `view` is listed when its category holds a subscription the page lists, in the order of the
categories (`workspace` first), `other` last; every line has one value per hour. `hours[].tokens` is the sum of the
lines of the hour, so the hours add up to the overview's totals of its subscriptions (`total.tokens`, and the caller's
row on the others) for the answer's span. Only `hub.subscription_usage` holds tokens: a token file of a platform device
(the operator's subscriptions) has no rows there, adds nothing and makes no line (ADR-896 section 7).

The span: `since` (required) and `until` (default now), at most 92 days (`agent_hub.analysis.reads.period`), and
`minute` (default 0): the minute after the full UTC hour at which the viewer's hours begin (a multiple of 5 from 0 to
55; 30 for a zone at UTC+05:30), so the hours are those of the viewer's clock. The first hour is the one that holds
`since` (its start is the answer's `since`); every hour from it up to the one that holds the last instant before
`until` is listed, oldest first, also an hour without use (`tokens` 0). A slot of five minutes (`outbox.SLOT`) lies in
exactly one hour, so the figures are exact; the last hour counts only the slots before `until`.

Numbers only: no person, no session, no subscription.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.analysis.reads import period
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import usable_by
from agent_hub.subscriptions.store import owner_records

Connection = psycopg.Connection[Any]
HOUR = timedelta(hours=1)
MINUTES = frozenset(str(minute) for minute in range(0, 60, 5))
"""The values of `minute`: the slots of five minutes (`outbox.SLOT`) an hour can begin with."""
WORKSPACE, VIEW, OTHER = "workspace", "view", "other"
CATEGORIES = (WORKSPACE, VIEW)
"""The categories of the page (`summary.CATEGORIES`), in the order of the lines."""
PROVIDER = "claude"
SUM = "u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens"
HOUR_OF = "floor(extract(epoch FROM u.slot - %(since)s) / 3600)::int"
SPAN = "u.slot >= %(since)s AND u.slot < %(until)s"
RELEASED = "SELECT credential_id FROM hub.subscription_use WHERE owner_id = %s"
"""The caller's records whose use names the pool or an organization (`summary._records`)."""
HOURS = (
    "SELECT hour, line, sum(tokens) FROM ("
    f" SELECT {HOUR_OF} AS hour,"
    " CASE WHEN u.credential_id = ANY(%(view)s::uuid[]) THEN 'view' ELSE 'workspace' END AS line,"
    f" {SUM} AS tokens FROM hub.subscription_usage u WHERE u.credential_id = ANY(%(own)s::uuid[]) AND {SPAN}"
    " UNION ALL"
    f" SELECT {HOUR_OF}, 'workspace', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.credential_id = ANY(%(shared)s::uuid[]) AND {SPAN} AND (u.user_id = %(caller)s OR EXISTS ("
    " SELECT 1 FROM unnest(%(seen_ids)s::uuid[], %(seen_orgs)s::uuid[]) AS seen(id, org)"
    " WHERE seen.id = u.credential_id AND seen.org = u.org_id))"
    " UNION ALL"
    f" SELECT {HOUR_OF}, 'other', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.user_id = %(caller)s AND {SPAN} AND NOT u.credential_id = ANY(%(listed)s::uuid[])"
    ") AS used GROUP BY hour, line"
)
"""Per hour of the span (its index from `since`) and line the tokens of the rows the module docstring counts: the
caller's records by the primary key (record and slot), the workspace's by the primary key and their workspace
organizations (`seen`: one pair of record and organization each), the caller's rows on every other record by
`subscription_usage_user` (person and slot)."""


@dataclass(frozen=True)
class Query:
    """The checked span of a request: the start of its first hour, its end and the minute its hours begin at."""

    since: datetime
    until: datetime
    minute: int


def hour_of(at: datetime, minute: int) -> datetime:
    """The start of the hour that holds `at` for hours that begin `minute` minutes after the full UTC hour."""
    shifted = at - timedelta(minutes=minute)
    return shifted.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=minute)


def checked(since: str | None, until: str | None, minute: str | None, now: datetime) -> Query:
    """The span of a request (`400 request_invalid` with the pointer of a malformed value)."""
    found = period({"since": since, "until": until}, now, since_required=True)
    if minute is not None and minute not in MINUTES:
        raise HubError("request_invalid", detail={"pointers": ["/minute"]})
    shift = 0 if minute is None else int(minute)
    return Query(hour_of(found.since, shift), found.until, shift)


@dataclass(frozen=True)
class Listed:
    """The subscriptions the page lists (module docstring): the caller's records by category, the workspace's with
    their workspace organizations."""

    own: dict[UUID, str]
    shared: dict[UUID, list[str]]

    def categories(self) -> list[str]:
        """The categories that hold a listed subscription, in the order of the lines."""
        held = {*self.own.values(), *([WORKSPACE] if self.shared else [])}
        return [category for category in CATEGORIES if category in held]


def listed(connection: Connection, caller: UUID, platform: PlatformState | None) -> Listed:
    """The subscriptions the page lists for the caller (module docstring)."""
    released = {row[0] for row in connection.execute(RELEASED, (caller,)).fetchall()}
    stored = owner_records(connection, caller)
    # the hub's own verdict of every record, as `summary._records` judges it (`verdict_rule`)
    verdicts = verdict_rule.verdicts(connection, caller, stored, platform)
    own = {
        identity.id: WORKSPACE
        if identity.primary or identity.id in released or verdicts.get(identity.id) != verdict_rule.VERIFIED
        else VIEW
        for identity in stored
    }
    shared = {item.id: item.workspace() for item in usable_by(connection, caller, platform)}
    return Listed(own, shared)


def answer(connection: Connection, caller: UUID, query: Query, platform: PlatformState | None = None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage/hours` (module docstring); `platform` the verified platform state (the
    operator's pool counts for the caller's workspace only with it)."""
    found = listed(connection, caller, platform)
    pairs = [(record, org) for record, orgs in found.shared.items() for org in orgs]
    params = {
        "caller": caller,
        "since": query.since,
        "until": query.until,
        "own": list(found.own),
        "view": [record for record, category in found.own.items() if category == VIEW],
        "shared": list(found.shared),
        "seen_ids": [record for record, _org in pairs],
        "seen_orgs": [org for _record, org in pairs],
        "listed": [*found.own, *found.shared],
    }
    used: dict[str, dict[int, int]] = {}
    for hour, line, tokens in connection.execute(HOURS, params).fetchall():
        used.setdefault(line, {})[int(hour)] = int(tokens)
    count = -(-(query.until - query.since) // HOUR)  # every hour that begins before `until`
    categories = found.categories() + ([OTHER] if any(used.get(OTHER, {}).values()) else [])
    lines = [
        {
            "category": category,
            "provider": PROVIDER,
            "tokens": [used.get(category, {}).get(index, 0) for index in range(count)],
        }
        for category in categories
    ]
    hours = [
        {
            "start": format_time(query.since + index * HOUR),
            "tokens": sum(values.get(index, 0) for values in used.values()),
        }
        for index in range(count)
    ]
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        "hours": hours,
        "lines": lines,
    }
