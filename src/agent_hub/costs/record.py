"""The recording of the computed costs per UTC hour (`hub.cost_hour`, ADR-1010 section 4).

The counters of ADR-477 carry no time; the hour table does. Each writer of a counter adds the same delta to the hour
it belongs to, in its own transaction, so the hour table and the totals always agree:

- `tokens(...)`: the `usage` item (`agent_hub.usage.outbox.handle_usage`) - its tokens (input + output + cache read +
  cache write) and its `cost_micro_usd` delta to the hour of the request (`request_time`: the item's `at`, never after
  the hub's receive time nor before the session's start - the time `agent_hub.billing.outbox.book_tokens` books the
  real token charge at, so a late outbox puts computed and real costs into the same hour), with the model of the item,
  else the session's (`''` when neither is known);
- `add_reserved(...)`: the `runtime` items of a push (`agent_hub.consumption.outbox.write`) - every quantity they add
  to `reservation_counter`, split over the UTC hours its interval covers in proportion to their length, largest
  remainder first (`hour_parts`, `agent_hub.consumption.prices.shares`), so the parts add up to the quantity; the base
  handler refuses an interval longer than one hour (`agent_hub.billing.outbox.MAX_INTERVAL`), so one item touches at
  most two UTC hours per resource and price;
- the egress fold (`agent_hub.monitoring.rollup.EGRESS_HOURS`): the bytes of each folded bucket to the hour of the
  bucket's start, in SQL beside the fold's own statement.

The recording is not behind the feature switch `cost_monitoring`: it only adds rows, and a period switched on later
must already have its history. A delta of nothing adds no row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption import prices
from agent_hub.costs.periods import HOUR, hour_of
from agent_hub.crypto.encoding import parse_time

Connection = psycopg.Connection[Any]
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
"""The tokens of a `usage` delta that count (as the charges and the consumption count them)."""
UPSERT = (
    "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,"
    " value_micro_usd) SELECT %(hour)s, s.id, s.task_id, s.org_id, s.wg_id, %(source)s, %(model)s, %(price)s,"
    " %(quantity)s, %(value)s FROM hub.session s WHERE s.id = %(session)s"
    " ON CONFLICT (hour, session_id, source, model_id, price_id, spread) DO UPDATE SET"
    " quantity = hub.cost_hour.quantity + EXCLUDED.quantity,"
    " value_micro_usd = hub.cost_hour.value_micro_usd + EXCLUDED.value_micro_usd"
)
"""Add a delta to the hour row of a session (the session's task, organization and workgroup copied, a session never
moves)."""


def add(
    connection: Connection,
    session: UUID | str,
    hour: datetime,
    source: str,
    quantity: int,
    *,
    model: str = "",
    price_id: int = 0,
    value: int = 0,
) -> None:
    """Add `quantity` (and for `tokens` the `value` in micro-USD) to the session's row of the hour; nothing for an
    empty delta."""
    if quantity <= 0 and value <= 0:
        return
    connection.execute(
        UPSERT,
        {
            "hour": hour,
            "session": session,
            "source": source,
            "model": model,
            "price": price_id,
            "quantity": quantity,
            "value": value,
        },
    )


def request_time(now: datetime, reported: str | None, created: datetime) -> datetime:
    """The time of a `usage` item's request: its `at`, never after `now` (the receive time; `now` without one) and never
    before the session was `created` - the rule of `agent_hub.billing.outbox.book_tokens` (`max(measured(...),
    created)`), which this module cannot import (the billing area imports the usage area's handler)."""
    moment = now if reported is None else min(parse_time(reported), now)
    return max(moment, created)


def tokens(connection: Connection, session: UUID | str, at: datetime, model: str | None, delta: Any) -> None:
    """The token delta of a `usage` item to the hour of its request `at` (module docstring)."""
    counted = sum(int(getattr(delta, name)) for name in TOKENS)
    add(connection, session, hour_of(at), "tokens", counted, model=model or "", value=int(delta.cost_micro_usd))


def hours(start: datetime, end: datetime) -> list[tuple[int, datetime, datetime]]:
    """The UTC hours `[start, end)` covers as periods `(0, begin, until)` of `prices.shares`; an empty interval is its
    one hour (also one that starts on a whole hour, which the loop does not enter)."""
    found: list[tuple[int, datetime, datetime]] = []
    hour = hour_of(start)
    while hour < end:
        found.append((0, max(start, hour), min(end, hour + HOUR)))
        hour += HOUR
    return found or [(0, start, start)]


def hour_parts(quantity: int, start: datetime, end: datetime) -> list[tuple[datetime, int]]:
    """`quantity` of the interval `[start, end)` split over its hours (module docstring): `(hour, part)`, without the
    hours that get nothing."""
    periods = hours(start, end)
    parts = zip(prices.shares(quantity, periods), periods, strict=True)
    return [(hour_of(begin), part) for (_none, part), (_zero, begin, _until) in parts if part > 0]


@dataclass(frozen=True)
class Reserved:
    """The key of an hour row of reserved capacity (`add_reserved`), with the session's `(org, workgroup, task)`."""

    hour: datetime
    session: UUID
    scope: tuple[UUID, UUID, UUID]
    source: str
    price_id: int


UPSERT_RESERVED = (
    "INSERT INTO hub.cost_hour (hour, session_id, org_id, wg_id, task_id, source, price_id, quantity)"
    " SELECT * FROM unnest(%s::timestamptz[], %s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s::text[],"
    " %s::bigint[], %s::bigint[]) AS r (hour, session_id, org_id, wg_id, task_id, source, price_id, quantity)"
    " ORDER BY hour, session_id, source, price_id"
    " ON CONFLICT (hour, session_id, source, model_id, price_id, spread) DO UPDATE SET"
    " quantity = hub.cost_hour.quantity + EXCLUDED.quantity"
)
"""Add the reserved capacity of a push to its hour rows in one statement, in the order of their key: two transactions
that write the same rows lock them in the same order (ADR-1191)."""


def add_reserved(connection: Connection, rows: Mapping[Reserved, int]) -> None:
    """Add each quantity (above 0) to its hour row (`UPSERT_RESERVED`)."""
    columns = [
        (row.hour, row.session, *row.scope, row.source, row.price_id, quantity) for row, quantity in rows.items()
    ]
    if columns:
        connection.execute(UPSERT_RESERVED, [list(column) for column in zip(*columns, strict=True)])
