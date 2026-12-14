"""The consumption of VMs no session held (owner decision of 2026-12-14: every consumption is computed with its USD
equivalent; `contracts/outbox/objects.json` `body_runtime` `bearer_kind`).

A `runtime` item names who bore the VM. A session bearer goes to `reservation_counter` and `hub.cost_hour` as before
(`agent_hub.consumption.outbox`). Any other bearer goes here, to `hub.unheld_cost_hour`, per UTC hour, pushing device,
bearer, VM, resource and market price (`price_id` 0: none was in force), in the same units as `reservation_counter`:

- `workgroup`: a workgroup VM no session held (idle before its stop), with the workgroup's org;
- `device`: a VM no workgroup held (the warm pool), the pushing device's;
- `mac`: a dedicated Mac no session held (between tasks), the pushing device's.

The rows are additive and never deleted (E-66); the amount is priced at read with `prices.AMOUNT_SQL`, so the
consumption keeps the price of its time. No such row is a charge: the real cost of a VM is charged only to a session
bearer (`agent_hub.billing.outbox`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from agent_hub.consumption import prices
from agent_hub.costs.periods import hour_of
from agent_hub.costs.record import hours

Connection = psycopg.Connection[Any]
UPSERT = (
    "INSERT INTO hub.unheld_cost_hour (hour, device_id, bearer_kind, bearer_id, org_id, wg_id, vm_id, vm_kind,"
    " vm_class, resource, price_id, quantity) VALUES (%(hour)s, %(device)s, %(kind)s, %(bearer)s,"
    " (SELECT org_id FROM hub.wg WHERE id = %(wg)s), %(wg)s, %(vm)s, %(vm_kind)s, %(class)s, %(source)s, %(price)s,"
    " %(quantity)s) ON CONFLICT (hour, device_id, bearer_kind, bearer_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.unheld_cost_hour.quantity + EXCLUDED.quantity"
)
TOTALS = (
    "SELECT r.bearer_kind, r.vm_class, r.resource, sum(r.quantity)::bigint,"
    f" coalesce(sum({prices.AMOUNT_SQL}) FILTER (WHERE p.id IS NOT NULL), 0)::bigint"
    " FROM hub.unheld_cost_hour r LEFT JOIN hub.market_price p ON p.id = r.price_id AND r.resource <> 'held'"
    " WHERE r.hour >= %s AND r.hour < %s GROUP BY r.bearer_kind, r.vm_class, r.resource"
    " ORDER BY r.bearer_kind, r.vm_class, r.resource"
)
"""Per bearer kind, class and resource of a span of hours: the quantity and its micro-USD at the price of its time."""


def record(
    connection: Connection,
    *,
    device: str,
    kind: str,
    bearer: str,
    wg: str | None,
    vm: tuple[str, str, str | None],
    source: str,
    price_id: int,
    quantity: int,
    start: datetime,
    end: datetime,
) -> None:
    """Add a quantity of the interval `[start, end)` to the hours it covers, split by their length (as
    `agent_hub.costs.record.reserved`); `vm` is the VM's id, kind and class (None: the device has no class)."""
    periods = hours(start, end)
    vm_id, vm_kind, vm_class = vm
    for (_none, part), (_zero, begin, _until) in zip(prices.shares(quantity, periods), periods, strict=True):
        if part <= 0:
            continue
        connection.execute(
            UPSERT,
            {
                "hour": hour_of(begin),
                "device": device,
                "kind": kind,
                "bearer": bearer,
                "wg": wg,
                "vm": vm_id,
                "vm_kind": vm_kind,
                "class": vm_class,
                "source": source,
                "price": price_id,
                "quantity": part,
            },
        )


def totals(connection: Connection, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """The consumption of VMs no session held in the hours `[start, end)` with its USD equivalent (`TOTALS`)."""
    return [
        {
            "bearer_kind": kind,
            "vm_class": vm_class,
            "resource": source,
            "quantity": int(quantity),
            "micro_usd": int(usd),
        }
        for kind, vm_class, source, quantity, usd in connection.execute(TOTALS, (start, end)).fetchall()
    ]
