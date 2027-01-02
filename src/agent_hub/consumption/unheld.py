"""The consumption of VMs no session held (owner decision of 2026-12-14: every consumption is computed with its USD
equivalent; `contracts/outbox/objects.json` `body_runtime` `bearer_kind`).

A `runtime` item names who bore the VM. A session bearer goes to `reservation_counter` and `hub.cost_hour` as before
(`agent_hub.consumption.outbox`). Any other bearer goes here, to `hub.unheld_cost_hour`, per UTC hour, pushing device,
bearer, VM, resource and market price (`price_id` 0: none was in force), in the same units as `reservation_counter`:

- `workgroup`: a workgroup VM no session held (idle before its stop), with the workgroup's org;
- `device`: a VM no workgroup held (only a runner from before ADR-5856 keeps one), the pushing device's;
- `mac`: a dedicated Mac no session held (between tasks), the pushing device's.

The rows are additive and never deleted (E-66); the amount is priced at read with `prices.AMOUNT_SQL`, so the
consumption keeps the price of its time. No such row is a charge: the real cost of a VM is charged only to a session
bearer (`agent_hub.billing.outbox`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption import prices

Connection = psycopg.Connection[Any]
UPSERT = (
    "INSERT INTO hub.unheld_cost_hour (hour, device_id, bearer_kind, bearer_id, org_id, wg_id, vm_id, vm_kind,"
    " vm_class, resource, price_id, quantity) SELECT r.hour, %s::uuid, r.kind, r.bearer,"
    " (SELECT org_id FROM hub.wg WHERE id = r.wg), r.wg, r.vm, r.vm_kind, %s::text, r.source, r.price, r.quantity"
    " FROM unnest(%s::timestamptz[], %s::text[], %s::text[], %s::uuid[], %s::text[], %s::text[], %s::text[],"
    " %s::bigint[], %s::bigint[]) AS r (hour, kind, bearer, wg, vm, vm_kind, source, price, quantity)"
    " ORDER BY r.hour, r.kind, r.bearer, r.vm, r.source, r.price"
    " ON CONFLICT (hour, device_id, bearer_kind, bearer_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.unheld_cost_hour.quantity + EXCLUDED.quantity"
)
"""Add the consumption of a push to its rows in one statement, in the order of their key (ADR-1191)."""
TOTALS = (
    "SELECT r.bearer_kind, r.vm_class, r.resource, sum(r.quantity)::bigint,"
    f" coalesce(sum({prices.AMOUNT_SQL}) FILTER (WHERE p.id IS NOT NULL), 0)::bigint"
    " FROM hub.unheld_cost_hour r LEFT JOIN hub.market_price p ON p.id = r.price_id AND r.resource <> 'held'"
    " WHERE r.hour >= %s AND r.hour < %s GROUP BY r.bearer_kind, r.vm_class, r.resource"
    " ORDER BY r.bearer_kind, r.vm_class, r.resource"
)
"""Per bearer kind, class and resource of a span of hours: the quantity and its micro-USD at the price of its time."""


@dataclass(frozen=True)
class Row:
    """The key of a row of one device: the hour, the bearer, the VM, the resource and its price."""

    hour: datetime
    kind: str
    bearer: str
    vm_id: str
    source: str
    price_id: int


def add(connection: Connection, device: UUID, vm_class: str | None, rows: Mapping[Row, tuple[str, int]]) -> None:
    """Add to each row its quantity (above 0) of a VM of the given kind, `(vm_kind, quantity)`; `vm_class` is the class
    of the pushing device (None: it has none). A workgroup bearer's row names its workgroup."""
    columns = [
        (
            row.hour,
            row.kind,
            row.bearer,
            row.bearer if row.kind == "workgroup" else None,
            row.vm_id,
            vm_kind,
            row.source,
            row.price_id,
            quantity,
        )
        for row, (vm_kind, quantity) in rows.items()
    ]
    if columns:
        connection.execute(UPSERT, [device, vm_class, *(list(column) for column in zip(*columns, strict=True))])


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
