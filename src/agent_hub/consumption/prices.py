"""The market prices of the USD equivalent (ADR-477 section 7, 02-data-model.md section 2.8 `market_price`).

A task's USD equivalent prices what it consumed at market prices: a comparison value, never money spent and never a
charge (the charges are `agent_hub.billing`). The list is kept centrally on the hub, one entry per resource and
valid-from, each with its source:

| resource | unit        | what is priced                                        | divisor of the quantity        |
|----------|-------------|-------------------------------------------------------|--------------------------------|
| `vcpu`   | `vcpu_hour` | vCPUs a VM reserved x the time it was held (vCPU-ms)  | 3 600 000 ms per hour          |
| `memory` | `gib_hour`  | memory a VM reserved x that time (MiB-ms)             | 1024 MiB x 3 600 000 ms        |
| `disk`   | `gib_month` | disk a VM reserved x that time (GiB-ms)               | 730 hours per month (the       |
|          |             |                                                       | providers' month) x 3 600 000  |
| `mac`    | `hour`      | the time a dedicated Mac was held (ms)                | 3 600 000 ms per hour          |
| `egress` | `gib`       | network egress of a session or work VM (bytes)        | 2^30 bytes per GiB             |

AI tokens are not in this list: their equivalent is the usage counters' `cost_micro_usd` (the provider's reported cost
or the model catalog's list price, one source of truth with the comparison value of section 3).

- `market(connection, start, end)`: the entries of every resource for a span of time, read once for all the `runtime`
  items of an outbox push (`agent_hub.outbox.runtime`, ADR-1191).
- `in_force(known, resource, start, end)`: the prices of the resource over `[start, end)` from these entries - the
  entry in force at `start` (the greatest `valid_from` at or before it) and every later one starting before `end` - as
  `(price_id, begin, until)` periods covering the interval; `price_id` 0 where no entry was in force.
- `add(connection, entry, now)`: a new entry, valid from now or later (never the past: what was priced keeps its price);
  `entries(connection)`: every entry, newest valid-from first; `page(connection, now, window)`: one page of them;
  `current(connection, now)`: per resource the entry in force now, for the answers with and without a page.
- `AMOUNT_SQL`: the micro-USD of one `reservation_counter` row `r` joined with its price `p`, rounded once per row
  (half away from zero, PostgreSQL's `round(numeric)`): the read and the task list's order use the same expression.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from agent_hub.billing.ticks import Tick
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events import paging, views

Connection = psycopg.Connection[Any]
HOUR_MS = 3_600_000
MICROSECOND = timedelta(microseconds=1)
"""The unit `shares` measures a period in: the resolution of a `timestamptz` and of a market price's valid-from."""
MONTH_HOURS = 730
UNITS: Mapping[str, str] = {
    "vcpu": "vcpu_hour",
    "memory": "gib_hour",
    "disk": "gib_month",
    "egress": "gib",
    "mac": "hour",
}
"""The unit of each resource's price."""
DIVISORS: Mapping[str, int] = {
    "vcpu": HOUR_MS,
    "memory": 1024 * HOUR_MS,
    "disk": MONTH_HOURS * HOUR_MS,
    "mac": HOUR_MS,
    "egress": 2**30,
}
"""Recorded quantity per unit of the price (module docstring)."""
PRICED = tuple(DIVISORS)
"""The resources `reservation_counter` records with a price (besides `held`): the VM meter's reservations
(`agent_hub.consumption.outbox`) and the egress the rollup pass folds (`agent_hub.monitoring.rollup.EGRESS_FOLD`)."""
MAX_PRICE = Decimal(1000)
_TEXT = {"provider": 200, "product": 500, "region": 200}
_URL = re.compile(r"^https://[!-~]{1,1992}$")
"""The https address of a price list: printable ASCII without spaces (as the contract's pattern)."""

PICO = 10**12
"""A price is stored exactly in pico-USD (USD x 10^12; at most 12 decimals)."""
_CASE = " ".join(f"WHEN '{resource}' THEN {divisor}" for resource, divisor in DIVISORS.items())
AMOUNT_SQL = (
    f"round(r.quantity::numeric * p.price_pico_usd / (1000000::numeric * (CASE r.resource {_CASE} END)))::bigint"
)
"""micro-USD of the row `r` of `reservation_counter` with its price `p` (module docstring): quantity x pico-USD per
unit / 10^12 x 10^6 / the quantity per unit, in exact numeric arithmetic."""


class PriceInvalid(ValueError):
    """An entry that is not a valid market price; the message names the field."""


@dataclass(frozen=True)
class Entry:
    resource: str
    price_usd: Decimal
    provider: str
    product: str
    region: str
    url: str
    read_on: date
    valid_from: datetime


def checked(
    resource: str,
    price_usd: str,
    source: Mapping[str, str],
    read_on: str,
    valid_from: datetime,
) -> Entry:
    """An `Entry` of the operator's input, or `PriceInvalid` naming the field: a price without its source is refused."""
    if resource not in UNITS:
        raise PriceInvalid(f"resource must be one of {', '.join(UNITS)}")
    try:
        price = Decimal(price_usd)
    except InvalidOperation:
        raise PriceInvalid("price must be a number in USD") from None
    if not price.is_finite() or price < 0 or price > MAX_PRICE or price != price.quantize(Decimal("1e-12")):
        raise PriceInvalid(f"price must be a number from 0 to {MAX_PRICE} USD with at most 12 decimals")
    for name, longest in _TEXT.items():
        value = source.get(name, "").strip()
        if not 1 <= len(value) <= longest:
            raise PriceInvalid(f"{name} must name the source in 1 to {longest} characters")
    if not _URL.fullmatch(source.get("url", "")):
        raise PriceInvalid("url must be the https address of the provider's price list")
    try:
        day = date.fromisoformat(read_on)
    except ValueError:
        raise PriceInvalid("read-on must be the day the price was read, YYYY-MM-DD") from None
    return Entry(
        resource=resource,
        price_usd=price,
        provider=source["provider"].strip(),
        product=source["product"].strip(),
        region=source["region"].strip(),
        url=source["url"],
        read_on=day,
        valid_from=valid_from,
    )


def add(connection: Connection, entry: Entry, now: datetime) -> int:
    """Store the entry (module docstring); its ID."""
    if entry.valid_from < now:
        raise PriceInvalid("valid-from must not lie in the past: consumption already priced keeps its price")
    if entry.read_on > now.date():
        raise PriceInvalid("read-on must not lie in the future")
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.market_price'))")
    taken = connection.execute(
        "SELECT 1 FROM hub.market_price WHERE resource = %s AND valid_from = %s", (entry.resource, entry.valid_from)
    ).fetchone()
    if taken is not None:
        raise PriceInvalid("an entry of this resource is already valid from that time")
    row = connection.execute(
        f"INSERT INTO hub.market_price ({_COLUMNS}) SELECT COALESCE(max(id), 0) + 1, %s::text, %s::text, %s::bigint,"
        " %s::text, %s::text, %s::text, %s::text, %s::date, %s::timestamptz, %s::timestamptz"
        " FROM hub.market_price RETURNING id",
        (
            entry.resource,
            UNITS[entry.resource],
            int(entry.price_usd * PICO),
            entry.provider,
            entry.product,
            entry.region,
            entry.url,
            entry.read_on,
            entry.valid_from,
            now,
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


_COLUMNS = "id, resource, unit, price_pico_usd, provider, product, region, price_page, read_on, valid_from, created_at"


def usd_text(pico: int) -> str:
    """A price in pico-USD as an exact decimal string of USD (`0.02290217`, `0.1`, `1000`)."""
    return format((Decimal(pico) / PICO).normalize(), "f")


def entry_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """One entry of `market_price` as the API and the CLI show it (the price as a decimal string, exact)."""
    price_id, resource, unit, pico, provider, product, region, url, read_on, valid_from, created = row
    return {
        "price_id": int(price_id),
        "resource": resource,
        "unit": unit,
        "price_usd": usd_text(int(pico)),
        "source": {"provider": provider, "product": product, "region": region, "url": url},
        "read_on": read_on.isoformat(),
        "valid_from": format_time(valid_from),
        "created_at": format_time(created),
    }


def entries(connection: Connection) -> list[dict[str, Any]]:
    """Every entry, newest valid-from first (then resource)."""
    rows = connection.execute(f"SELECT {_COLUMNS} FROM hub.market_price ORDER BY valid_from DESC, resource").fetchall()
    return [entry_json(row) for row in rows]


TOTAL_MAX = 10_000
"""The most entries `page` counts exactly; a total of `TOTAL_MAX` + 1 says "more than `TOTAL_MAX`"."""
_LISTED = ", ".join(f"r.{name.strip()}" for name in _COLUMNS.split(","))
_WALK = (
    f"SELECT t.total, {_LISTED} FROM (SELECT count(*) AS total FROM (SELECT 1 FROM hub.market_price"
    " ORDER BY resource, valid_from LIMIT %(bound)s) AS c)"
    " AS t LEFT JOIN LATERAL (SELECT n.* FROM unnest(%(resources)s::text[]) AS u(name) CROSS JOIN LATERAL"
    f" (SELECT {_COLUMNS} FROM hub.market_price WHERE resource = u.name"
    " AND valid_from {side}= COALESCE(%(at)s::timestamptz, '{first}')"
    " AND (valid_from {side} COALESCE(%(at)s::timestamptz, '{first}') OR resource > %(resource)s::text)"
    " ORDER BY valid_from {way} LIMIT %(limit)s) AS n"
    " ORDER BY n.valid_from {way}, n.resource LIMIT %(limit)s) AS r ON true"
)
_PAGE = _WALK.format(side="<", first="infinity", way="DESC")
"""A page: the newest entries of each resource before the cursor, at most a page of each, and of these the newest. The
unique index on resource and valid-from holds them in this order, so a page reads its rows and not the whole table."""
_OLDEST_PAGE = _WALK.format(side=">", first="-infinity", way="ASC")
"""The same from the oldest entry on (`sort=oldest`); the resources of one valid-from keep the order of their names."""
_NOW = (
    "SELECT u.resource, (SELECT p.id FROM hub.market_price p WHERE p.resource = u.resource AND p.valid_from <= %(now)s"
    " ORDER BY p.valid_from DESC LIMIT 1) FROM unnest(%(resources)s::text[]) AS u(resource)"
)


def current(connection: Connection, now: datetime) -> dict[str, int | None]:
    """Per resource the entry in force at `now`: the greatest valid-from at or before it, None where none has begun.
    PostgreSQL compares the exact times, to the microsecond; the answer's own times are cut to milliseconds."""
    force = dict(connection.execute(_NOW, {"now": now, "resources": list(UNITS)}).fetchall())
    return {name: force[name] for name in UNITS}


def encode_cursor(at: datetime, resource: str, asked: views.View = views.PLAIN) -> str:
    """The cursor of an entry in the view `asked`, that of `paging.encode_cursor`. A valid-from after the year 2255 is
    more microseconds than canonical JSON has integers for: its cursor holds them as text."""
    micros = (at - paging.EPOCH) // MICROSECOND
    named = f"{asked.mark}{resource}"
    return b64u_encode(canonical({"at": micros if micros <= MAX_SAFE_INTEGER else str(micros), "id": named}))


def decode_cursor(text: str, asked: views.View = views.PLAIN) -> tuple[datetime, str]:
    """`(valid_from, resource)` of a cursor of `encode_cursor` of the same view; anything else is
    `400 request_invalid`."""
    try:
        data = json.loads(b64u_decode(text))
        at = paging.EPOCH + timedelta(microseconds=int(data["at"]))
        resource = asked.key(str)(str(data["id"]))
        if resource not in UNITS or encode_cursor(at, resource, asked) != text:
            raise ValueError("not a cursor")
        return at, resource
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def page(
    connection: Connection, now: datetime, window: paging.Window, asked: views.View = views.PLAIN
) -> dict[str, Any]:
    """One page of `entries` in the same order, or from the oldest valid-from on (`asked`), with `next_before`, the
    `total` of all entries, counted in the same statement up to `TOTAL_MAX` + 1, and `in_force`, per resource the entry
    in force at `now` whatever the page holds (contracts/changes/LISTS-BILLING.md). An entry is unique by its valid-from
    and resource: these are its cursor, and the count reads the index of that constraint in its order."""
    oldest = asked.sort == views.OLDEST
    at, resource = (None, None) if window.before is None else window.before
    found = connection.execute(
        _OLDEST_PAGE if oldest else _PAGE,
        {
            "at": at,
            "resource": resource,
            "resources": list(UNITS),
            "limit": window.limit + 1,
            "bound": TOTAL_MAX + 1,
        },
    ).fetchall()
    listed = sorted((row[1:] for row in found if row[1] is not None), key=lambda row: row[1])
    listed.sort(key=lambda row: row[9], reverse=not oldest)
    rows, more = paging.cut(listed, window.limit)
    return {
        "prices": [entry_json(row) for row in rows],
        "in_force": current(connection, now),
        "next_before": encode_cursor(rows[-1][9], rows[-1][1], asked) if more else None,
        "total": int(found[0][0]),
    }


Market = Mapping[str, list[tuple[int, datetime]]]
"""Per resource its entries `(price_id, valid_from)` that matter for a span of time, oldest first (`market`)."""
MARKET = (
    "SELECT p.resource, p.id, p.valid_from FROM hub.market_price p WHERE p.valid_from <= %(end)s"
    " AND p.valid_from >= COALESCE((SELECT max(q.valid_from) FROM hub.market_price q"
    " WHERE q.resource = p.resource AND q.valid_from <= %(start)s), p.valid_from) ORDER BY p.resource, p.valid_from"
)


def market(connection: Connection, start: datetime, end: datetime) -> Market:
    """The entries of every resource that are in force at any time from `start` to `end`, in one read (`MARKET`)."""
    return market_sent(connection, start, end)()


def market_sent(connection: Connection, start: datetime, end: datetime) -> Callable[[], Market]:
    """`market` with its answer read by the returned call, for a statement that goes out in a pipeline."""
    asked = connection.execute(MARKET, {"start": start, "end": end})

    def read() -> Market:
        found: dict[str, list[tuple[int, datetime]]] = {}
        for resource, price_id, valid_from in asked.fetchall():
            found.setdefault(str(resource), []).append((int(price_id), valid_from))
        return found

    return read


def in_force(known: Market, resource: str, start: datetime, end: datetime) -> list[tuple[int, datetime, datetime]]:
    """The periods of `[start, end)` with the price of the resource in force (module docstring); `known` was read for
    a span that covers the interval (`market`)."""
    periods: list[tuple[int, datetime, datetime]] = []
    current, since = 0, start
    for price_id, valid_from in known.get(resource, []):
        if valid_from >= end and valid_from > start:
            break
        if valid_from > since:
            periods.append((current, since, valid_from))
            since = valid_from
        current = price_id
    periods.append((current, since, end))
    return periods


def shares(total: int, periods: list[tuple[int, datetime, datetime]]) -> list[tuple[int, int]]:
    """`total` (the milliseconds of an interval a session bore) split over the periods by their exact length in
    microseconds, largest remainder first so the shares add up to `total`: `(price_id, share)` per period, always one
    per period (several periods of one price are one share each). A price may start at any microsecond, so a period
    may be shorter than a millisecond; periods of no length at all give `total` to the last one."""
    lengths = [max((until - begin) // MICROSECOND, 0) for _id, begin, until in periods]
    whole = sum(lengths)
    if whole == 0:
        return [(price_id, 0) for price_id, _begin, _until in periods[:-1]] + [(periods[-1][0], total)]
    exact = [total * length for length in lengths]
    found = [value // whole for value in exact]
    rest = total - sum(found)
    for index in sorted(range(len(periods)), key=lambda index: (-(exact[index] % whole), index))[:rest]:
        found[index] += 1
    return [(periods[index][0], found[index]) for index in range(len(periods))]


def spread(ticks: Sequence[Tick], periods: list[tuple[int, datetime, datetime]]) -> list[list[Tick]]:
    """Per period of `in_force` what falls into it of the `ticks` of the same interval: a tick a period holds as it is,
    one that several periods share divided by `shares`, as if it were an interval of its own; no part without a
    millisecond."""
    if len(periods) == 1:
        return [list(ticks)]
    found: list[list[Tick]] = [[] for _ in periods]
    for tick in ticks:
        held = [
            (index, max(begin, tick.begin), min(until, tick.end))
            for index, (_id, begin, until) in enumerate(periods)
            if begin < tick.end and until > tick.begin
        ]
        for (index, share), (_index, begin, until) in zip(shares(tick.runtime_ms, held), held, strict=True):
            if share > 0:
                found[index].append(Tick(begin, until, share))
    return found
