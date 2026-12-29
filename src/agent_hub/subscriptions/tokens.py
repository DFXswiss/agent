"""The token use of every session per five-minute slot, person and access kind (`hub.token_usage`, ADR-896 section 8,
hub migration `20261212095519_token_usage`), and the answer of `GET /v1/orgs/{org}/usage/hours` read from it: the token
use per hour of a whole workspace.

**Recording.** Every `usage` item adds its delta to the row of its slot (the five-minute slot of its request time, the
slot of `hub.subscription_usage`), session, person (`triggered_by` when that person wrote a prompt of the task, else the
session's owner - the rule of `subscription_usage`), access kind and model (`row_of`, `add`). The access
kind (`access_of`):

- a subscription record named by the item (`subscription_id`): `pool` when its use names the operator's pool,
  `own_subscription` when it is the primary record of the session's owner or that person's subscription of a further
  agent program, `shared` when its use names the session's organization or that organization holds it for a further
  agent program (or, for an admin's private organization, an organization of the rule alone, `shared.admin_orgs` with
  `devices` false, ADR-1907 section 5) - in this
  order, the rule by which `subscription_usage` keeps a row;
- else, when the item names a record that serves the session no longer - removed, or its release ended before the usage
  arrived - or the runner says that a subscription it cannot name may have served the request (`subscription_unknown`,
  ADR-103 section 1), `unknown`: `access_origin` is what the session ran on when the runner handled the record, so it
  names neither that subscription nor its kind;
- else whose access the runner reports (`access_origin`): `operator` is `pool` (the operator's token files of before
  2026-12-27, which `subscription_usage` never holds, ADR-896 section 7), `platform` is `platform`, `own` is the
  access the runner priced the request for (`BY_BASIS`: a list price is an own key's, its equivalent an own
  subscription's), because the hub may learn of a change of the session's access later than of the usage; with another
  cost basis the session's access kind (`subscription`: `own_subscription`, else `own_key`);
- else (an older runner) the session's reported access kind (`api_key`: `own_key`, `subscription`:
  `own_subscription`, `platform`: `platform`), a provider's cost without one counts as `platform` (the rule of
  `agent_hub.usage.outbox.platform_work`), anything else `unknown`.

Nothing is dropped: the tokens of a record that may not serve the session count as `unknown`.

**The answer** (`answer`): per hour of the span (the span and hours of `GET /v1/me/subscriptions/usage/hours`,
`agent_hub.subscriptions.hours.checked`) the tokens - the sum of the four token counts - of every session of the
organization, on any access: `hours[].tokens` the hour's total, `people` one line per person with the person's tokens
per hour and `total`, the largest first (then by ID), `categories` one line per access kind that holds tokens, in the
order of `ACCESS`, and `total` the span's sum. Every line adds up to its `total`, the lines of each split add up to
the hours, and the hours to `total`: the hub sums, the client sums nothing. A bar has at most `SERIES` parts, one
colour each: a split with more lines is drawn as its first `SERIES - 1` lines and `people_rest` / `categories_rest`,
the hub's sum of all further lines (`count`, `total`, `tokens` per hour); null while a split has at most `SERIES`
lines. The figures come from the stored day rows (`agent_hub.subscriptions.usagedays`, ADR-2880) and equal the sums of
the five-minute rows; while the hub still sums the past, tokens of it may be missing, and `prepared` says whether they
are (SUB-HOURS-PREPARED). The answer is made after the request (`agent_hub.subscriptions.orders`, SUB-HOURS-ORDER). The
use of a person's sessions in another organization never counts here (`org_id`), so a member's own subscription stays
private outside the workspace.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from functools import partial
from operator import sub
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscriptions import usagedays
from agent_hub.subscriptions.hours import Query, starts
from agent_hub.subscriptions.shared import OWN_RECORD, SERVING_KIND

Connection = psycopg.Connection[Any]
POOL, SHARED, OWN_SUBSCRIPTION, OWN_KEY, PLATFORM, UNKNOWN = (
    "pool",
    "shared",
    "own_subscription",
    "own_key",
    "platform",
    "unknown",
)
ACCESS = (POOL, SHARED, OWN_SUBSCRIPTION, OWN_KEY, PLATFORM, UNKNOWN)
"""The access kinds of `hub.token_usage`, in the order of the lines of `categories`."""
SERIES = 4
"""The parts one bar may have: the series colours of the web theme (`chart-series-1` to `-4`, `web/theme/tokens.ts`),
so no two parts of a bar share a colour (module docstring, `rest`)."""
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_micro_usd")
_ADD = ", ".join(f"{name} = hub.token_usage.{name} + EXCLUDED.{name}" for name in COUNTS)
UPSERT = (
    f"INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, {', '.join(COUNTS)})"
    f" VALUES (%s, %s, %s, %s, %s, %s, {', '.join(['%s'] * len(COUNTS))})"
    f" ON CONFLICT (slot, session_id, user_id, access, model_id) DO UPDATE SET {_ADD}"
)
_RECORD = (
    f"SELECT COALESCE(u.pool, false), {OWN_RECORD.format(owner='%(owner)s')},"
    " COALESCE({named}, false)"
    " FROM hub.credential c LEFT JOIN hub.subscription_use u ON u.credential_id = c.id"
    f" WHERE c.id = %(record)s AND {SERVING_KIND}"
)
RECORD = _RECORD.format(named="u.orgs ? %(org)s")
"""What decides the access kind of a named record: its use names the pool, it is an own record of the session's owner
(`shared.OWN_RECORD`), its use names the session's organization."""
RECORD_SERVED = _RECORD.format(named="u.orgs ?| %(orgs)s::text[]")
"""`RECORD` for a session of an admin's private organization while the switch `admin_private_accesses` is on
(ADR-1907): its use names one of `orgs`, the session's organization and the organizations of the rule alone
(`agent_hub.subscriptions.shared.admin_orgs` with `devices` false, ADR-1907 section 5). Every other session, and every
session while the switch is off, keeps `RECORD`."""
_DAYS = (
    f" SELECT d.user_id, NULL::text, NULL::int, {usagedays.DAYS}"
    f" FROM hub.token_usage_person_day d WHERE d.org_id = %(org)s AND {usagedays.IN_DAYS} GROUP BY 1"
    f" UNION ALL SELECT NULL::uuid, d.access, NULL, {usagedays.DAYS}"
    f" FROM hub.token_usage_access_day d WHERE d.org_id = %(org)s AND {usagedays.IN_DAYS} GROUP BY 2"
    f" UNION ALL SELECT NULL::uuid, NULL, {usagedays.DAY_AT}, {usagedays.DAY_SUMS}, NULL, NULL"
    f" FROM hub.token_usage_access_day d WHERE d.org_id = %(org)s AND {usagedays.IN_DAYS} GROUP BY 3"
    f" UNION ALL SELECT u.user_id, u.access, {usagedays.SLOT_AT}, ARRAY[sum({usagedays.TOKENS})::bigint], NULL, NULL"
    " FROM r JOIN hub.token_usage u ON u.slot >= r.lo AND u.slot < r.hi WHERE u.org_id = %(org)s GROUP BY 1, 2, 3"
    f" UNION ALL SELECT u.user_id, u.access, {usagedays.SLOT_AT}, ARRAY[sum(u.tokens)::bigint], NULL, NULL"
)
_LATE = f" u WHERE u.org_id = %(org)s AND {usagedays.LATE_IN} GROUP BY 1, 2, 3"
_FIRST = (
    "(SELECT u.slot FROM hub.token_usage u WHERE u.org_id = %(org)s AND u.slot >= %(since)s ORDER BY u.slot LIMIT 1)"
)
_SOURCE = usagedays.TOKEN_USAGE.name
HOURS = (
    f"WITH {usagedays.BOUNDED.format(source=_SOURCE)}{_DAYS} FROM l{_LATE}"
    f" UNION ALL SELECT NULL, NULL, NULL, {usagedays.WHOLE.format(first=_FIRST)}, NULL, NULL"
)
"""The tokens of the organization's sessions over the span (`agent_hub.subscriptions.usagedays`): one row
per person and one per access kind with all of their days, and one per day with the 24 hours of all of them, by the
primary keys; per hour, person and access kind the slots that are not summed, by the index `token_usage_org`, and the
late rows, both bounded (`usagedays.BOUNDED`). Each row: person, access kind, the place of its first hour in the span
and the tokens of its hours - of a line's days their places, their figures as text and their sum (`usagedays.DAYS`); one
row more, without a place, holds what is left out (`usagedays.WHOLE`)."""
_SLOTS = f"SELECT u.user_id, u.access, {usagedays.SLOT_AT}, sum({{tokens}})::bigint FROM {{rows}}"
REST = usagedays.Rest(
    _SOURCE,
    after=_SLOTS.format(tokens=usagedays.TOKENS, rows="hub.token_usage")
    + f" u WHERE u.org_id = %(org)s AND {usagedays.AFTER} GROUP BY 1, 2, 3",
    late=f"WITH {usagedays.PAGE.format(source=_SOURCE)} {_SLOTS.format(tokens='u.tokens', rows='l')}{_LATE}",
)
"""The rest of a job that is late, by the same rule (`usagedays.rest`). Each row: person, access kind, the place of the
hour in the span, its tokens."""
FIGURES = ("total", "hours", "people", "categories", "people_rest", "categories_rest")
"""The fields of the answer that hold figures: null in the answer to a request that only leaves an order."""


Key = tuple[datetime, UUID, UUID, str, str, str]
"""The slot, session, organization, person, access kind and model of a row of `hub.token_usage`."""
BY_ORIGIN = {"operator": POOL, "platform": PLATFORM}
"""The access kind of a runner's `access_origin` other than `own`, whose kind the cost basis
tells, else the session (`BY_BASIS`)."""
BY_BASIS = {"list_price": OWN_KEY, "subscription_equivalent": OWN_SUBSCRIPTION}
"""The own access a cost basis is of (`agent_runner.model.usage.COST_BASIS`)."""
BY_SESSION = {"api_key": OWN_KEY, "subscription": OWN_SUBSCRIPTION, "platform": PLATFORM}
"""The access kind of a session's reported `model_access`, for an item of an older runner."""


def _of_record(pooled: bool, own: bool, released: bool) -> str | None:
    """The access kind of a named record by the rule `subscription_usage` keeps a row by; None: it may not serve. One
    the session's owner uses for the own sessions is that person's own, whoever else its use names."""
    if own:
        return OWN_SUBSCRIPTION
    if pooled:
        return POOL
    return SHARED if released else None


def access_of(
    record: tuple[bool, bool, bool] | None,
    origin: str | None,
    session_access: str | None,
    cost_basis: str,
    unknown: bool = False,
) -> str:
    """The access kind of a `usage` item (module docstring): `record` the pool, primary-of-owner and organization flags
    of the record it names (None: it names none; all false: one that may not serve, or none the hub keeps), `origin` its
    `access_origin`, `session_access` the session's reported `model_access`, `cost_basis` the item's, `unknown` its
    `subscription_unknown`."""
    if record is not None:
        return _of_record(*record) or UNKNOWN
    if unknown:
        return UNKNOWN
    if origin == "own":
        return BY_BASIS.get(cost_basis) or (OWN_SUBSCRIPTION if session_access == "subscription" else OWN_KEY)
    if origin in BY_ORIGIN:
        return BY_ORIGIN[origin]
    if session_access is None and cost_basis == "provider":
        return PLATFORM
    return BY_SESSION.get(session_access or "", UNKNOWN)


def row_of(
    connection: Connection,
    *,
    slot: datetime,
    session: tuple[UUID, UUID, UUID, str | None, str | None],
    person: str | None,
    body: Any,
    orgs: list[str] | None = None,
) -> tuple[Key, list[int]]:
    """The row the `usage` item `body` adds to and its counts (`COUNTS`) for `add` (module docstring).
    `session`: the session's ID, organization, owner, reported access kind and model; `person` the attributed person
    (None: the session's owner); `orgs` for a session of an admin's private organization its organization and those of
    the rule alone (`shared.admin_orgs` with `devices` false; `RECORD_SERVED`; None: every other session, `RECORD`)."""
    session_id, org, owner, session_access, session_model = session
    found = None
    if body.subscription_id is not None:
        if orgs is None:
            row = connection.execute(
                RECORD, {"owner": owner, "org": str(org), "record": body.subscription_id}
            ).fetchone()
        else:
            names = {"owner": owner, "orgs": orgs, "record": body.subscription_id}
            row = connection.execute(RECORD_SERVED, names).fetchone()
        found = (False, False, False) if row is None else (bool(row[0]), bool(row[1]), bool(row[2]))
    unknown = body.subscription_unknown is True
    access = access_of(found, body.access_origin, session_access, body.cost_basis, unknown)
    # the base handler keeps the same model in `usage_model_counter` (1-200 characters), or none
    model = body.model or session_model or ""
    key = (slot, session_id, org, str(person or owner), access, model)
    return key, [getattr(body.delta, name) for name in COUNTS]


def add(connection: Connection, rows: Mapping[Key, Sequence[int]]) -> None:
    """Add the counts (`COUNTS`) to their rows, in the order of their keys (ADR-1191); no answer is read."""
    for key, counts in sorted(rows.items()):
        connection.execute(UPSERT, (*key, *counts))


Written = tuple[str, int, str]
"""A line of a split: the person's ID or the access kind, its total, its tokens per hour separated by commas."""


def _text(figures: Iterable[int]) -> str:
    return ",".join(map(str, figures))


def _used(lines: Mapping[Any, usagedays.Line]) -> list[Written]:
    """The lines of a split that hold tokens."""
    written = ((str(name), *line.written()) for name, line in lines.items())
    return [(name, total, figures) for name, figures, total in written if total > 0]


def _lines(name: str, lines: Sequence[Written]) -> str:
    """The lines of a split as JSON; `name` is the field of their person or access kind, whose text needs no escape."""
    found = (f'{{"{name}":"{line}","total":{total},"tokens":[{figures}]}}' for line, total, figures in lines)
    return f"[{','.join(found)}]"


def rest(lines: Sequence[Written], hours: Sequence[int]) -> str:
    """The hub's sum of the lines after the first `SERIES - 1` of a split with more than `SERIES` lines (module
    docstring) as JSON, else `null`: the number of lines it stands for, their total and their tokens per hour. All
    lines of a split add up to `hours`, so these are the hours without the first lines."""
    if len(lines) <= SERIES:
        return "null"
    beyond: Iterable[int] = hours
    for _line, _total, figures in lines[: SERIES - 1]:
        beyond = map(sub, beyond, map(int, figures.split(",")))
    found = list(beyond)
    return f'{{"count":{len(lines) - SERIES + 1},"total":{sum(found)},"tokens":[{_text(found)}]}}'


def answer(connection: Connection, org: UUID, query: Query) -> bytes:
    """`GET /v1/orgs/{org}/usage/hours` (module docstring) for the checked span `query`, as JSON. It is put together
    from the days' text (`usagedays.Line`), not from its numbers (ADR-2880 point 8)."""
    span = usagedays.span_of(query.since, query.until, query.minute, query.now)
    people: dict[UUID, usagedays.Line] = defaultdict(partial(usagedays.Line, span))
    kinds: dict[str, usagedays.Line] = defaultdict(partial(usagedays.Line, span))
    hours = span.line()  # every token has one person and one access kind, so the lines of either split add up to it
    left: usagedays.Left = (1, None, None)
    params = {"org": org, **span.params}
    connection.execute(usagedays.NO_JIT)
    for user, access, at, figures, text, total in connection.execute(HOURS, params).fetchall():
        if text is not None:
            line = kinds[access] if user is None else people[user]
            line.put(figures, text, total)
            continue
        if at is None:
            left = figures
            continue
        span.put(hours, at, figures)
        if user is not None:
            people[user].add(at, figures[0])
            kinds[access].add(at, figures[0])
    for user, access, at, tokens in usagedays.rest(connection, REST, params, left):
        hours[at] += tokens
        people[user].add(at, tokens)
        kinds[access].add(at, tokens)
    persons = sorted(_used(people), key=lambda line: (-line[1], line[0]))
    categories = sorted(_used(kinds), key=lambda line: ACCESS.index(line[0]))
    bars = (
        f'{{"start":"{start}","tokens":{found}}}' for start, found in zip(starts(query, span.count), hours, strict=True)
    )
    return (
        f'{{"since":"{format_time(query.since)}","until":"{format_time(query.until)}","minute":{query.minute},'
        f'"total":{sum(hours)},"hours":[{",".join(bars)}],"people":{_lines("user_id", persons)},'
        f'"categories":{_lines("category", categories)},"people_rest":{rest(persons, hours)},'
        f'"categories_rest":{rest(categories, hours)},"prepared":{"true" if left[0] == 1 else "false"}}}'
    ).encode()
