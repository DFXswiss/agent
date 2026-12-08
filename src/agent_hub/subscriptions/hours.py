"""Token use per hour on the caller's Claude subscriptions (SUB-HOURS; 03-api.md section 4.8): the answer of `GET
/v1/me/subscriptions/usage/hours`, from which the bar chart "Token use per hour" of "My subscriptions" is drawn.

The rows are exactly those the usage overview counts (`agent_hub.subscriptions.usage`, ADR-103 section 3): every row
of a subscription the caller **owns** (every person's use) and the caller's own rows on a subscription of another
owner. `tokens` is the sum of their four token counts, the `tokens` of the overview, so the hours of an answer add up
to the overview's `total.tokens` of the own subscriptions plus the caller's `tokens` on the others for the answer's
span (`period=range` from the answer's `since` - the start of the first hour - to its `until`). Only
`hub.subscription_usage` holds tokens: a token file of a platform device (the operator's subscriptions) has no rows
there, so it adds nothing.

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

Connection = psycopg.Connection[Any]
HOUR = timedelta(hours=1)
MINUTES = frozenset(str(minute) for minute in range(0, 60, 5))
"""The values of `minute`: the slots of five minutes (`outbox.SLOT`) an hour can begin with."""
SUM = "input_tokens + output_tokens + cache_read_tokens + cache_write_tokens"
HOURS = (
    "SELECT hour, sum(tokens) FROM ("
    f" SELECT floor(extract(epoch FROM slot - %(since)s) / 3600)::int AS hour, {SUM} AS tokens"
    " FROM hub.subscription_usage WHERE credential_id IN (SELECT id FROM hub.credential WHERE owner_id = %(caller)s)"
    " AND slot >= %(since)s AND slot < %(until)s"
    " UNION ALL"
    f" SELECT floor(extract(epoch FROM slot - %(since)s) / 3600)::int, {SUM}"
    " FROM hub.subscription_usage WHERE user_id = %(caller)s AND owner_id <> %(caller)s"
    " AND slot >= %(since)s AND slot < %(until)s"
    ") AS used GROUP BY hour"
)
"""Per hour of the span (its index from `since`) the tokens of the rows the usage overview counts (module docstring):
the rows of the caller's own records by the primary key (record and slot, as the overview reads them; a row's
`owner_id` is its record's owner), the caller's rows on other owners' records by `subscription_usage_user` (person and
slot)."""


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


def answer(connection: Connection, caller: UUID, query: Query) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage/hours` (module docstring)."""
    params = {"caller": caller, "since": query.since, "until": query.until}
    used = {int(hour): int(tokens) for hour, tokens in connection.execute(HOURS, params).fetchall()}
    count = -(-(query.until - query.since) // HOUR)  # every hour that begins before `until`
    hours = [{"start": format_time(query.since + index * HOUR), "tokens": used.get(index, 0)} for index in range(count)]
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        "hours": hours,
    }
