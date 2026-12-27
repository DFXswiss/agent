"""The lists of `GET /v1/orgs/{org}/billing` with `limit` or `part` (12-billing.md section 6,
contracts/changes/LISTS-BILLING.md), and the rows the billing answers share.

- **With `limit` alone** (`preview`): the figures of the whole answer and at most `limit` rows of each list, beside
  `totals`, the number of rows of each whole list: the newest credit entries, the newest days, the workgroups and the
  people with the largest amounts and the first token prices of the price list. `series` carries the amounts of every
  day with consumption of the last `DAYS` days, oldest first, for the chart of the days: a chart shows its whole
  course, whatever the table beside it shows. The operator's document (`price_list.body`) is left out, because it holds
  every price.
- **With `part`** (`page`): one page of that list alone (`limit`, default `paging.LIST_DEFAULT`) with its `total` and
  `next_before`, in the order of the preview. The cursor names the last row by what orders the list: the number of the
  credit entry, the day, the amount and the ID, or the version and place in the price list. A price list never changes,
  so its pages stay in the version the first page showed; a cursor of a version that was never in force - it has not
  begun, or a higher version with the same `valid_from` replaced it - is refused like one of an unknown version.

The total and the rows of a list come from one statement and are counted under the same condition. The credit entries
are counted up to `TOTAL_MAX` + 1, which says "more than `TOTAL_MAX`"; the other lists are grouped rows the statement
holds anyway, and their totals are cut at the same figure.

The amounts of a page are those of its request, so a workgroup or person may move between two pages: one whose amount
rises above the cursor, because consumption goes on, is missing until the list is read again, and one whose amount falls
below it, because the oldest day left the window at midnight UTC, comes a second time. Credit entries never move.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.billing import credit, prices
from agent_hub.billing.outbox import NO_WG, UNATTRIBUTED
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_count
from agent_hub.usage.budget import utc_day

Connection = psycopg.Connection[Any]
DAYS = 30
TOTAL_MAX = 10_000
"""The most rows a total counts exactly; a total of `TOTAL_MAX` + 1 says "more than `TOTAL_MAX`"."""
CREDITS, BY_DAY, WORKGROUPS, PEOPLE, TOKEN_PRICES = "credits", "days", "workgroups", "people", "token_prices"
PARTS = (CREDITS, BY_DAY, WORKGROUPS, PEOPLE, TOKEN_PRICES)
_EACH = {
    "tokens_usd": "COALESCE(sum(amount_micro_usd) FILTER (WHERE kind = 'tokens'), 0)",
    "runtime_usd": "COALESCE(sum(amount_micro_usd) FILTER (WHERE kind = 'runtime'), 0)",
    "tokens": "COALESCE(sum(quantity) FILTER (WHERE kind = 'tokens'), 0)",
    "runtime_ms": "COALESCE(sum(quantity) FILTER (WHERE kind = 'runtime'), 0)",
}
SUMS = ", ".join(_EACH.values())
"""The four sums of a consumption row (`sums`) over `hub.charge_daily` or `hub.charge_person_daily`."""
CHARGE_SUMS = (
    "COALESCE(sum(amount_micro_usd) FILTER (WHERE kind = 'tokens'), 0) AS tokens_usd,"
    " COALESCE(sum(amount_micro_usd) FILTER (WHERE kind = 'runtime'), 0) AS runtime_usd,"
    " COALESCE(sum((quantity->>'input_tokens')::bigint + (quantity->>'output_tokens')::bigint"
    " + (quantity->>'cache_read_tokens')::bigint + (quantity->>'cache_write_tokens')::bigint)"
    " FILTER (WHERE kind = 'tokens'), 0) AS tokens,"
    " COALESCE(sum((quantity->>'runtime_ms')::bigint) FILTER (WHERE kind = 'runtime'), 0) AS runtime_ms"
)
"""The four sums of a consumption row (`sums`) over `hub.charge`."""
CREDIT_COLUMNS = (
    "e.at, e.kind, e.amount_micro_usd, e.balance_micro_usd, e.reason, e.actor,"
    " (SELECT array_agg(DISTINCT r.invite_id ORDER BY r.invite_id) FROM hub.referral_earning r"
    " WHERE r.org_id = e.org_id AND r.booked_entry_n = e.n) AS invites"
)
"""The columns of `credit_entry` of a row `e` of `hub.credit_entry`."""
_CREDITS = (
    "SELECT t.total, r.n, r.at, r.kind, r.amount_micro_usd, r.balance_micro_usd, r.reason, r.actor, r.invites"
    " FROM (SELECT count(*) AS total FROM (SELECT 1 FROM hub.credit_entry WHERE org_id = %(org)s"
    " ORDER BY n DESC LIMIT %(bound)s) AS c) AS t"
    f" LEFT JOIN LATERAL (SELECT e.n, {CREDIT_COLUMNS} FROM hub.credit_entry e WHERE e.org_id = %(org)s"
    " AND (%(n)s::bigint IS NULL OR e.n < %(n)s::bigint) ORDER BY e.n DESC LIMIT %(limit)s) AS r ON true"
)
_GROUPED = (
    "WITH g AS (SELECT {key} AS id, {sums} FROM hub.{table} WHERE org_id = %(org)s AND day >= %(first)s{where}"
    " GROUP BY {key}), s AS (SELECT id, tokens_usd + runtime_usd AS spent, tokens_usd, runtime_usd, tokens, runtime_ms"
    " FROM g) SELECT t.total, r.id, r.spent, r.tokens_usd, r.runtime_usd, r.tokens, r.runtime_ms"
    " FROM (SELECT least(count(*), %(bound)s) AS total FROM s) AS t"
    " LEFT JOIN LATERAL (SELECT * FROM s WHERE %(spent)s::numeric IS NULL OR spent < %(spent)s::numeric"
    " OR (spent = %(spent)s::numeric AND id > %(id)s::uuid) ORDER BY spent DESC, id LIMIT %(limit)s) AS r ON true"
)
"""The groups with the largest amount first, then by ID: the unattributed consumption (`UNATTRIBUTED`, the smallest ID)
before a person of the same amount, as `people` orders them."""
_CURSORS = {
    CREDITS: re.compile(r"([0-9]{1,10})"),
    BY_DAY: re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})"),
    WORKGROUPS: re.compile(r"([0-9]{1,18})_([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"),
    PEOPLE: re.compile(r"([0-9]{1,18})_([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"),
    TOKEN_PRICES: re.compile(r"([0-9]{1,9})_([0-9]{1,4})"),
}


# --- the rows of every billing answer ---


def sums(row: tuple[Any, ...]) -> dict[str, int]:
    """A consumption row: the token and runtime charges, their total, the tokens and the runtime."""
    tokens_usd, runtime_usd, tokens, runtime_ms = (int(value) for value in row)
    return {
        "tokens_micro_usd": tokens_usd,
        "runtime_micro_usd": runtime_usd,
        "total_micro_usd": tokens_usd + runtime_usd,
        "tokens": tokens,
        "runtime_ms": runtime_ms,
    }


def person(user: UUID | None) -> str | None:
    """The `user_id` of a `charge_person` entry: null for unattributed consumption (`UNATTRIBUTED` or NULL)."""
    return None if user is None or user == UNATTRIBUTED else str(user)


def people(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """`charge_person` entries of `(user, *sums)` rows, largest amount first (then by user)."""
    found = [{"user_id": person(row[0]), **sums(row[1:])} for row in rows]
    return sorted(found, key=lambda item: (-item["total_micro_usd"], item["user_id"] or ""))


def since(now: datetime) -> datetime:
    """The first moment of the window of the last `DAYS` UTC days (today included)."""
    return datetime.combine(utc_day(now) - timedelta(days=DAYS - 1), datetime.min.time(), now.tzinfo)


def credit_entry(row: tuple[Any, ...]) -> dict[str, Any]:
    """A row of the credit history (`CREDIT_COLUMNS`)."""
    at, kind, amount, after, reason, actor, invites = row
    return {
        "at": format_time(at),
        "kind": kind,
        "amount_micro_usd": int(amount),
        "balance_micro_usd": int(after),
        "reason": reason,
        "actor": actor,
        **({} if invites is None else {"referral": {"invite_ids": list(invites)}}),
    }


# --- the request ---


@dataclass(frozen=True)
class Asked:
    """What a request with a parameter asks for: the rows per list (`part` None) or one page of `part`, after the
    values of its cursor."""

    part: str | None
    limit: int
    after: tuple[str, ...] | None = None


def asked(part: str | None, before: str | None, limit: str | None) -> Asked | None:
    """The request of the parameters, None without one; `400 request_invalid` for a value of another form and for a
    cursor without its list."""
    if part is None and before is None and limit is None:
        return None
    if part is not None and part not in PARTS:
        raise HubError("request_invalid", detail={"pointers": ["/part"]})
    if limit is not None and len(limit) > len(str(paging.LIST_MAX)):
        # before the conversion, which does not convert a text of thousands of digits
        raise HubError("request_invalid")
    count = parse_count(limit, paging.LIST_DEFAULT, 1, paging.LIST_MAX)
    if before is None:
        return Asked(part, count)
    found = None if part is None else _CURSORS[part].fullmatch(before)
    if found is None:
        raise _malformed()
    return Asked(part, count, found.groups())


def _malformed() -> HubError:
    return HubError("request_invalid", detail={"pointers": ["/before"]})


# --- the lists ---


@dataclass(frozen=True)
class Rows:
    """Rows of a list, its total and the cursor after them (null at the end)."""

    total: int
    rows: list[dict[str, Any]]
    next_before: str | None


def _credits(connection: Connection, org: UUID, limit: int, after: tuple[str, ...] | None) -> Rows:
    found = connection.execute(
        _CREDITS,
        {"org": org, "n": None if after is None else int(after[0]), "limit": limit + 1, "bound": TOTAL_MAX + 1},
    ).fetchall()
    listed = sorted((row[1:] for row in found if row[1] is not None), key=lambda row: -row[0])
    rows, more = paging.cut(listed, limit)
    return Rows(int(found[0][0]), [credit_entry(row[1:]) for row in rows], str(rows[-1][0]) if more else None)


def _grouped(
    connection: Connection, part: str, org: UUID, now: datetime, *, limit: int, after: tuple[str, ...] | None = None
) -> Rows:
    """The workgroups or the people of the last `DAYS` days, largest amount first."""
    workgroups = part == WORKGROUPS
    statement = _GROUPED.format(
        key="wg_id" if workgroups else "user_id",
        table="charge_daily" if workgroups else "charge_person_daily",
        where=" AND wg_id <> %(no_wg)s" if workgroups else "",
        sums=", ".join(f"{column} AS {name}" for name, column in _EACH.items()),
    )
    values = {
        "org": org,
        "first": utc_day(since(now)),
        "no_wg": NO_WG,
        "spent": None if after is None else int(after[0]),
        "id": None if after is None else after[1],
        "limit": limit + 1,
        "bound": TOTAL_MAX + 1,
    }
    found = connection.execute(statement, values).fetchall()
    listed = sorted((row[1:] for row in found if row[1] is not None), key=lambda row: (-row[1], row[0]))
    rows, more = paging.cut(listed, limit)
    return Rows(
        total=int(found[0][0]),
        rows=[
            {**({"wg_id": str(row[0])} if workgroups else {"user_id": person(row[0])}), **sums(row[2:])} for row in rows
        ],
        next_before=f"{int(rows[-1][1])}_{rows[-1][0]}" if more else None,
    )


def _days(connection: Connection, org: UUID, now: datetime) -> list[dict[str, Any]]:
    """The days with consumption of the last `DAYS` days, newest first."""
    rows = connection.execute(
        f"SELECT day, {SUMS} FROM hub.charge_daily WHERE org_id = %s AND day >= %s GROUP BY day ORDER BY day DESC",
        (org, utc_day(since(now))),
    ).fetchall()
    return [{"day": day.isoformat(), **sums(tuple(row))} for day, *row in rows]


def _newest_days(days: list[dict[str, Any]], limit: int, after: tuple[str, ...] | None) -> Rows:
    if after is not None:
        try:
            date.fromisoformat(after[0])
        except ValueError:
            raise _malformed() from None
    rows, more = paging.cut([row for row in days if after is None or row["day"] < after[0]], limit)
    return Rows(len(days), rows, rows[-1]["day"] if more else None)


def _token_prices(version: prices.Version | None, limit: int, start: int = 0) -> tuple[dict[str, Any] | None, Rows]:
    """The customer's prices of the version (null without one) with its token prices from the place `start` on, in the
    order of its document, and these as a list."""
    if version is None:
        return None, Rows(0, [], None)
    customer = prices.customer_prices(version.prices)
    rows, more = paging.cut(customer["tokens"][start:], limit)
    listed = Rows(len(customer["tokens"]), rows, f"{version.version}_{start + limit}" if more else None)
    return {**customer, "tokens": rows}, listed


# --- the answers ---


def answer(connection: Connection, org: UUID, now: datetime, wanted: Asked) -> dict[str, Any]:
    """The answer to a request with a parameter (module docstring)."""
    if wanted.part is None:
        return preview(connection, org, now, wanted.limit)
    return page(connection, org, now, wanted.part, limit=wanted.limit, after=wanted.after)


def preview(connection: Connection, org: UUID, now: datetime, limit: int) -> dict[str, Any]:
    """At most `limit` rows of every list beside the totals of the whole lists (module docstring)."""
    version = prices.in_force(connection, now)
    course = _days(connection, org, now)
    found = {
        CREDITS: _credits(connection, org, limit, None),
        BY_DAY: _newest_days(course, limit, None),
        WORKGROUPS: _grouped(connection, WORKGROUPS, org, now, limit=limit),
        PEOPLE: _grouped(connection, PEOPLE, org, now, limit=limit),
    }
    customer, tokens = _token_prices(version, limit)
    balance = credit.balance(connection, org)
    return {
        "currency": prices.CURRENCY,
        "balance_micro_usd": balance,
        "exhausted": version is not None and balance <= 0,
        "billing_active": version is not None,
        "price_list": None
        if version is None
        else {
            "version": version.version,
            "valid_from": format_time(version.valid_from),
            "customer": customer,
        },
        **{part: listed.rows for part, listed in found.items()},
        "series": {
            "days": [day["day"] for day in reversed(course)],
            **{name: [day[name] for day in reversed(course)] for name in ("tokens_micro_usd", "runtime_micro_usd")},
        },
        "totals": {**{part: listed.total for part, listed in found.items()}, TOKEN_PRICES: tokens.total},
    }


def page(
    connection: Connection, org: UUID, now: datetime, part: str, *, limit: int, after: tuple[str, ...] | None
) -> dict[str, Any]:
    """One page of one list (module docstring)."""
    if part == CREDITS:
        found = _credits(connection, org, limit, after)
    elif part == BY_DAY:
        found = _newest_days(_days(connection, org, now), limit, after)
    elif part == TOKEN_PRICES and after is None:
        _customer, found = _token_prices(prices.in_force(connection, now), limit)
    elif part == TOKEN_PRICES and after is not None:
        version = prices.stored(connection, int(after[0]), now)
        if version is None:
            raise _malformed()
        _customer, found = _token_prices(version, limit, int(after[1]))
    else:
        found = _grouped(connection, part, org, now, limit=limit, after=after)
    return {
        "currency": prices.CURRENCY,
        "part": part,
        part: found.rows,
        "next_before": found.next_before,
        "total": found.total,
    }
