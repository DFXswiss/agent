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
- beside them, in `other`: the caller's own rows on every other subscription of another owner (ADR-103 section 3:
  another person's primary record a prompt of the caller ran on, a further record released no more).

Every one of the three is split by the provider of the record (`store.provider_of` of its kind), so no line mixes two
providers. A line of `workspace` or `view` is listed when a subscription the page lists is in it, one of `other` when it
holds tokens; in the order of the categories (`workspace`, `view`, `other`) and in each by the provider's ID, as the
summary orders its lines. Every line has one value per hour. `hours[].tokens` is the sum of the lines of the hour, so
the hours add up to the overview's totals of its subscriptions (`total.tokens`, and the caller's row on the others) for
the answer's span. Only `hub.subscription_usage` holds tokens: a token file of a platform device (the operator's
subscriptions) has no rows there, adds nothing and makes no line (ADR-896 section 7).

The span: `since` (required) and `until` (default now), at most 92 days (`agent_hub.analysis.reads.period`), and
`minute` (default 0): the minute after the full UTC hour at which the viewer's hours begin (a multiple of 5 from 0 to
55; 30 for a zone at UTC+05:30), so the hours are those of the viewer's clock. The first hour is the one that holds
`since` (its start is the answer's `since`); every hour from it up to the one that holds the last instant before
`until` is listed, oldest first, also an hour without use (`tokens` 0). A slot of five minutes (`outbox.SLOT`) lies in
exactly one hour, so the figures are exact; the last hour counts only the slots before `until`.

The figures come from the stored day rows (`agent_hub.subscriptions.usagedays`, ADR-2880) and equal the sums of the
five-minute rows at every moment. With `partial` (`true`, SUB-HOURS-PREPARED) the hub reads a bounded number of rows
whatever it has still to sum, and the answer says with `prepared` whether it holds every hour: false means that tokens
may be missing. Without `partial` the answer has no `prepared` and misses nothing.

Numbers only: no person, no session, no subscription.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.analysis.reads import period
from agent_hub.credentials.records import SUBSCRIPTION
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.subscriptions import outcomes, usagedays
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import usable_by
from agent_hub.subscriptions.store import FAMILY_KINDS, family_records, owner_records, provider_of

Connection = psycopg.Connection[Any]
HOUR = timedelta(hours=1)
MINUTES = frozenset(str(minute) for minute in range(0, 60, 5))
"""The values of `minute`: the slots of five minutes (`outbox.SLOT`) an hour can begin with."""
WORKSPACE, VIEW, OTHER = "workspace", "view", "other"
CATEGORIES = (WORKSPACE, VIEW, OTHER)
"""The categories of the page (`summary.CATEGORIES`) and the caller's use of the others, in the order of the lines."""
RELEASED = "SELECT credential_id FROM hub.subscription_use WHERE owner_id = %s"
"""The caller's records whose use names the pool or an organization (`summary._records`)."""


def _single(rows: str, tokens: str, within: str) -> str:
    """Per hour of the span and line (`line_of`) the tokens of single slots (the five-minute rows or the late rows `u`
    of `rows`, each with its `tokens`): the caller's records, the workspace's records with the sessions of their
    workspace organizations or by the caller, the caller's rows on every other record."""
    return (
        "SELECT s.line, s.at, ARRAY[sum(s.tokens)::bigint] FROM ("
        f" SELECT held.line, {usagedays.SLOT_AT} AS at, {tokens} AS tokens FROM {rows}"
        " JOIN held ON held.id = u.credential_id"
        f" WHERE u.credential_id = ANY(%(own)s::uuid[]) AND {within}"
        f" UNION ALL SELECT held.line, {usagedays.SLOT_AT}, {tokens} FROM {rows}"
        " JOIN held ON held.id = u.credential_id"
        f" WHERE u.credential_id = ANY(%(shared)s::uuid[]) AND {within} AND (u.user_id = %(caller)s"
        " OR (u.credential_id, u.org_id) IN (SELECT seen.id, seen.org FROM seen))"
        f" UNION ALL SELECT 'other:' || c.kind, {usagedays.SLOT_AT}, {tokens} FROM {rows}"
        " JOIN hub.credential c ON c.id = u.credential_id"
        f" WHERE u.user_id = %(caller)s AND {within} AND NOT u.credential_id = ANY(%(listed)s::uuid[])"
        ") s GROUP BY 1, 2"
    )


_SEEN = (
    " seen AS MATERIALIZED (SELECT p.id, p.org FROM unnest(%(seen_ids)s::uuid[], %(seen_orgs)s::uuid[]) AS p(id, org)),"
    " held AS MATERIALIZED (SELECT p.id, p.line FROM unnest(%(listed)s::uuid[], %(lines)s::text[]) AS p(id, line))"
)
"""The workspace's records with each of their workspace organizations; the listed records with the line of each."""
_DAYS = (
    f"{_SEEN} SELECT held.line, {usagedays.DAY_AT}, {usagedays.DAY_SUMS}"
    " FROM hub.subscription_usage_org_day d JOIN held ON held.id = d.credential_id"
    f" WHERE d.credential_id = ANY(%(own)s::uuid[]) AND {usagedays.IN_DAYS} GROUP BY 1, 2"
    f" UNION ALL SELECT held.line, {usagedays.DAY_AT}, {usagedays.DAY_SUMS}"
    " FROM hub.subscription_usage_org_day d JOIN held ON held.id = d.credential_id"
    f" WHERE d.credential_id = ANY(%(shared)s::uuid[]) AND {usagedays.IN_DAYS}"
    " AND (d.credential_id, d.org_id) IN (SELECT seen.id, seen.org FROM seen) GROUP BY 1, 2"
    f" UNION ALL SELECT coalesce(held.line, 'other:' || c.kind), {usagedays.DAY_AT}, {usagedays.DAY_SUMS}"
    " FROM hub.subscription_usage_person_day d JOIN hub.credential c ON c.id = d.credential_id"
    " LEFT JOIN held ON held.id = d.credential_id"
    f" WHERE d.user_id = %(caller)s AND {usagedays.IN_DAYS}"
    " AND CASE WHEN d.credential_id = ANY(%(shared)s::uuid[])"
    " THEN (d.credential_id, d.org_id) NOT IN (SELECT seen.id, seen.org FROM seen)"
    " ELSE NOT d.credential_id = ANY(%(listed)s::uuid[]) END GROUP BY 1, 2"
    " UNION ALL "
    + _single("r JOIN hub.subscription_usage u ON u.slot >= r.lo AND u.slot < r.hi", usagedays.TOKENS, "true")
    + " UNION ALL "
)
_FIRST = (
    "(SELECT min(s.slot) FROM (SELECT o.slot FROM unnest(%(own)s::uuid[]) AS c(id) CROSS JOIN LATERAL"
    " (SELECT u.slot FROM hub.subscription_usage u WHERE u.credential_id = c.id AND u.slot >= %(since)s"
    " ORDER BY u.slot LIMIT 1) o UNION ALL SELECT o.slot FROM seen CROSS JOIN LATERAL"
    " (SELECT u.slot FROM hub.subscription_usage u WHERE u.org_id = seen.org AND u.credential_id = seen.id"
    " AND u.slot >= %(since)s ORDER BY u.slot LIMIT 1) o UNION ALL"
    " (SELECT u.slot FROM hub.subscription_usage u WHERE u.user_id = %(caller)s"
    " AND u.slot >= %(since)s ORDER BY u.slot LIMIT 1)) s)"
)
"""The first slot of the span that counts in the answer: of the rows `_single` counts and no other, so nothing tells of
use the asker does not see (ADR-896 section 2). The caller's records, the workspace's by the same pairs `seen` as the
sums, the caller's rows on every record; each by one look into an index (`subscription_usage_org_credential` for a
pair), so other organizations' rows of a shared record are not even read."""
_SOURCE = usagedays.SUBSCRIPTION_USAGE.name
HOURS = (
    f"WITH {usagedays.RANGES.format(source=_SOURCE)},"
    + _DAYS
    + _single("hub.subscription_usage_late u", "u.tokens", usagedays.LATE_IN)
)
"""The tokens of the rows the module docstring counts over the span, in one statement and so at one moment
(`agent_hub.subscriptions.usagedays`). The 24 hours of each day and line: the caller's records and the workspace's with
their workspace organizations (`seen`: one pair of record and organization each) by the rows per record, the caller's
use of the workspace's records beyond these and of every other record by the rows per person. Then the slots that are
not summed and the late rows, by their record or person and slot. Each row: line (`line_of`), the place of its first
hour in the span, the tokens of its hours. A record's line comes with the parameters (`held`); the kind of a record the
page does not list is read with its rows, which never outlast it (`ON DELETE CASCADE`)."""
BOUNDED_HOURS = (
    f"WITH {usagedays.BOUNDED.format(source=_SOURCE)},"
    + _DAYS
    + _single("l u", "u.tokens", usagedays.LATE_IN)
    + f" UNION ALL SELECT NULL, NULL, {usagedays.WHOLE.format(source=_SOURCE, first=_FIRST)}"
)
"""`HOURS` for a request that takes a partial answer (`usagedays.BOUNDED`); one row more, without a line, holds whether
nothing is missing (`usagedays.WHOLE`)."""


@dataclass(frozen=True)
class Query:
    """The checked span of a request: the start of its first hour, its end, the minute its hours begin at, the time of
    the request (`usagedays.Span.now`) and whether it takes a partial answer."""

    since: datetime
    until: datetime
    minute: int
    now: datetime | None = None
    partial: bool = False


def hour_of(at: datetime, minute: int) -> datetime:
    """The start of the hour that holds `at` for hours that begin `minute` minutes after the full UTC hour."""
    shifted = at - timedelta(minutes=minute)
    return shifted.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=minute)


def starts(query: Query, count: int) -> list[str]:
    """The start of each of the `count` hours from the span's first one, as `format_time` writes it: that once per UTC
    day, with the hour of the day put in."""
    first = query.since.astimezone(UTC).hour
    found: list[str] = []
    for day in range(-(-(first + count) // 24)):
        text = format_time(query.since + (24 * day - first) * HOUR)
        found += [f"{text[:11]}{hour:02}{text[13:]}" for hour in range(24)]
    return found[first : first + count]


def checked(
    since: str | None, until: str | None, minute: str | None, now: datetime, partial: str | None = None
) -> Query:
    """The span of a request (`400 request_invalid` with the pointer of a malformed value)."""
    found = period({"since": since, "until": until}, now, since_required=True)
    if minute is not None and minute not in MINUTES:
        raise HubError("request_invalid", detail={"pointers": ["/minute"]})
    if partial not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/partial"]})
    shift = 0 if minute is None else int(minute)
    return Query(hour_of(found.since, shift), found.until, shift, now, partial is not None)


def line_of(category: str, kind: str) -> str:
    """The line of a record of `kind` in `category` as the statements name it."""
    return f"{category}:{kind}"


def ordered(lines: Iterable[str]) -> list[tuple[str, str, str]]:
    """Each of `lines` (`line_of`) once, with its category and provider, in the order of the answer (module
    docstring)."""
    found = []
    for line in set(lines):
        category, _colon, kind = line.partition(":")
        found.append((line, category, provider_of(kind)))
    return sorted(found, key=lambda entry: (CATEGORIES.index(entry[1]), entry[2]))


@dataclass(frozen=True)
class Listed:
    """The subscriptions the page lists (module docstring): the caller's records by category, the workspace's with
    their workspace organizations, and the kind of each."""

    own: dict[UUID, str]
    shared: dict[UUID, list[str]]
    kinds: dict[UUID, str]

    def lines(self) -> dict[UUID, str]:
        """The line (`line_of`) of every listed record."""
        return {
            **{record: line_of(category, self.kinds[record]) for record, category in self.own.items()},
            **{record: line_of(WORKSPACE, self.kinds[record]) for record in self.shared},
        }


def listed(connection: Connection, caller: UUID, platform: PlatformState | None) -> Listed:
    """The subscriptions the page lists for the caller (module docstring)."""
    released = {row[0] for row in connection.execute(RELEASED, (caller,)).fetchall()}
    stored = owner_records(connection, caller)
    # in no list before its measurement has an outcome (ADR-1892 section 6d)
    waiting = outcomes.pending(connection, [identity.id for identity in stored])
    stored = [identity for identity in stored if identity.id not in waiting]
    # the hub's own verdict of every record, as `summary._records` judges it (`verdict_rule`)
    verdicts = verdict_rule.verdicts(connection, caller, stored, platform)
    own = {
        identity.id: WORKSPACE
        if identity.primary or identity.id in released or verdicts.get(identity.id) != verdict_rule.VERIFIED
        else VIEW
        for identity in stored
    }
    kinds = {identity.id: identity.kind for identity in stored}
    # the caller's own subscription of a further agent program serves the caller's sessions without a release
    for record in family_records(connection, caller):
        own[record.identity.id], kinds[record.identity.id] = WORKSPACE, record.identity.kind
    shared = {}
    for item in usable_by(connection, caller, platform):
        shared[item.id] = item.workspace()
        kinds[item.id] = SUBSCRIPTION if item.family is None else FAMILY_KINDS[item.family]
    return Listed(own, shared, kinds)


def answer(connection: Connection, caller: UUID, query: Query, platform: PlatformState | None = None) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage/hours` (module docstring); `platform` the verified platform state (the
    operator's pool counts for the caller's workspace only with it)."""
    found = listed(connection, caller, platform)
    held = found.lines()
    pairs = [(record, org) for record, orgs in found.shared.items() for org in orgs]
    span = usagedays.span_of(query.since, query.until, query.minute, query.now)
    params = {
        "caller": caller,
        "own": list(found.own),
        "shared": list(found.shared),
        "seen_ids": [record for record, _org in pairs],
        "seen_orgs": [org for _record, org in pairs],
        "listed": list(held),
        "lines": list(held.values()),
        **span.params,
    }
    used: dict[str, list[int]] = defaultdict(span.line)
    prepared = True
    connection.execute(usagedays.NO_JIT)
    for line, at, figures in connection.execute(BOUNDED_HOURS if query.partial else HOURS, params).fetchall():
        if line is None:
            prepared = figures == [1]
            continue
        span.put(used[line], at, figures)
    lines = ordered([*held.values(), *(line for line, values in used.items() if any(values))])
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        "hours": [
            {"start": start, "tokens": sum(values)}
            for start, *values in zip(starts(query, span.count), *used.values(), strict=True)
        ],
        "lines": [
            {"category": category, "provider": provider, "tokens": used[line]} for line, category, provider in lines
        ],
        **({"prepared": prepared} if query.partial else {}),
    }
