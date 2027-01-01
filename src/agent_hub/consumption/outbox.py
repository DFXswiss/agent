"""Extension handler of the outbox item `runtime` (ADR-477 section 7; ADR-027 section 4 `<area>/outbox.py:HANDLERS`,
ADR-037): the capacity a VM reserved for a session, priced at market prices.

The base handler (`agent_hub.billing.outbox.book_runtime`) checks the item - the session belongs to an org the pushing
device serves, the interval is valid - and charges a platform device's runtime. This extension then records, for every
device (an org device is own hardware: it has an equivalent all the same), what the item's session bore of the VM:

- `held`: the item's `runtime_ms` - the session's share of the interval `[from, to)`. The runner's meter splits a VM
  several sessions hold evenly among them (largest remainder, `agent_runner.billing.meter.split`): a workgroup VM among
  the sessions on it, a task's work VM or Mac among the task's sessions; a session's own work VM, a test run's VM or a
  CI VM is borne by its session. So the parts add up to the VM's time and nothing counts twice.
- `vcpu`, `memory`, `disk`: the share times the VM's capacity the item names (`cpus`, `memory_mib`, `disk_gib`; a
  part it leaves out follows from the cores and the size table of the class of the pushing device,
  `agent_hub.vm_size.CLASSES`; an item
  of an older runner without any capacity counts the capacity of its former work VM size - an unknown one the
  largest - or, for a workgroup VM, the former device default `SESSION_CAPACITY`);
- `mac`: the share of a dedicated Mac (`vm_kind` `mac`), priced per hour.

Not charged never means not computed (owner decision of 2026-12-14): every valid item of every device - a platform
device or a device of an organization, class M6 or M5, charged or not (`agent_hub.billing.outbox`) - records its
consumption here with its USD equivalent at the market prices; the charge against the credit is the separate real
cost. An item whose bearer is no session (`bearer_kind` workgroup, device or mac: a VM no session held) records the
same rows by its bearer in `hub.unheld_cost_hour` (`agent_hub.consumption.unheld`) instead of a session's counters.

Each quantity goes to the price in force over the interval (`agent_hub.consumption.prices.in_force`; the tick of the
item that a new price starts inside is split by length, `agent_hub.consumption.prices.spread`), so consumption keeps
the price of its time. Waiting for a VM is no item
and costs nothing.

Every row added to `reservation_counter` is also added to `hub.cost_hour` in the same transaction, split over the UTC
hours of the part of the interval its price was in force (ADR-1010 section 4, `agent_hub.costs.record.hour_parts`).

The rows of all `runtime` items of a push are written together at its end, one statement per table (`write`), and what
the items read is read once per push (`agent_hub.outbox.runtime`, ADR-1191). No item runs while the push holds the scope
head of its workgroup (`agent_hub.outbox.process`, rule 2); the rows written at the end stand behind that head when the
same part stores events, so they may wait there for a push of another device that writes the same `hub.cost_hour` row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from agent_hub import vm_size
from agent_hub.billing import ticks
from agent_hub.consumption import prices, unheld
from agent_hub.costs import record
from agent_hub.crypto.encoding import parse_time
from agent_hub.outbox import runtime
from agent_hub.outbox.base import Handler, ItemContext, PushContext
from agent_hub.outbox.bodies import RuntimeBody

SIZE_CAPACITY: Mapping[str, tuple[int, int, int]] = vm_size.HISTORY_CAPACITY
"""Cores, MiB and disk GiB of each old work VM size (`workvm_size`, history), for an item of an older runner that
names only its size; a runner of the VM packages names the capacity of every item."""
UPSERT = (
    "INSERT INTO hub.reservation_counter (session_id, vm_id, resource, price_id, vm_kind, quantity)"
    " SELECT * FROM unnest(%s::uuid[], %s::text[], %s::text[], %s::bigint[], %s::text[], %s::bigint[])"
    " AS r (session_id, vm_id, resource, price_id, vm_kind, quantity) ORDER BY session_id, vm_id, resource, price_id"
    " ON CONFLICT (session_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.reservation_counter.quantity + EXCLUDED.quantity"
)
"""Add what a push reserved to its counter rows in one statement, in the order of their key: two transactions that write
the same rows lock them in the same order (ADR-1191)."""


SESSION_CAPACITY = (vm_size.DEFAULT_SESSION_CPUS, 8192, 20)
"""Cores, MiB and disk GiB of a workgroup VM before the VM packages (the device defaults `VM_CPUS`, `VM_MEMORY_MIB` and
`VM_DISK_GIB`), for an item of an older runner that names no capacity."""


def capacity(body: RuntimeBody, vm_class: str | None = vm_size.SOLD) -> dict[str, int]:
    """Per priced resource the amount the VM reserved (module docstring): never nothing for a VM - every consumption
    has its USD equivalent, also on a device that is never charged (owner decision of 2026-12-14). A part the item
    leaves out on a device without a class (`vm_class` None) counts 2 GiB RAM and 15 GiB disk per core, the figures the
    hub keeps for a size no table holds - never the table of another class."""
    if body.vm_kind == "mac":
        return {"mac": 1}
    if body.cpus is not None:
        # a part the item leaves out follows from the cores and the class of the pushing device
        table = vm_class if vm_class is not None and vm_class in vm_size.CLASSES else None
        memory, disk = body.memory_mib, body.disk_gib
        if memory is None:
            memory = vm_size.MIB_PER_CPU * body.cpus if table is None else vm_size.memory_mib(body.cpus, table)
        if disk is None:
            disk = vm_size.DISK_GIB_PER_CPU * body.cpus if table is None else vm_size.disk_gib(body.cpus, table)
        return {"vcpu": body.cpus, "memory": memory, "disk": disk}
    if body.vm_kind == "session":
        cpus, memory, disk = SESSION_CAPACITY
    else:
        # an unknown former size counts as the largest one, as the price lists of the size form charged it
        cpus, memory, disk = SIZE_CAPACITY.get(body.size or "", max(SIZE_CAPACITY.values()))
    return {"vcpu": cpus, "memory": memory, "disk": disk}


@dataclass(frozen=True)
class Reservation:
    """What an item reserved of one resource at one price: the quantity over `[start, end)`, the part of the item's
    interval the price was in force."""

    body: RuntimeBody
    resource: str
    price_id: int
    quantity: int
    start: datetime
    end: datetime


def record_reservation(item: ItemContext, body: RuntimeBody) -> None:
    """Leave the item's share and reserved capacity for the end of the push (`write`): each quantity over the part of
    `[from, to)` its price was in force, by the prices and the device's class read once per push
    (`agent_hub.outbox.runtime`); the market prices are the same in every class."""
    start, end = parse_time(body.from_), parse_time(body.to)
    measured = ticks.of(start, end, body.runtime_ms, body.ticks)
    assert measured is not None  # the base handler checked them
    rows = [Reservation(body, "held", 0, body.runtime_ms, start, end)]
    for resource, amount in capacity(body, runtime.device_class(item.push)).items():
        periods = prices.in_force(item.push.market, resource, start, end)
        for (price_id, begin, until), ran in zip(periods, prices.spread(measured, periods), strict=True):
            share = sum(tick.runtime_ms for tick in ran)
            rows.append(Reservation(body, resource, price_id, amount * share, begin, until))
    item.together(write, [row for row in rows if row.quantity > 0])


def write(push: PushContext, rows: list[Reservation]) -> None:
    """Add what the items of the push reserved to `reservation_counter` and, in the same transaction, to the hours of
    their intervals in `hub.cost_hour` (ADR-1010 section 4, `agent_hub.costs.record.add_reserved`); a VM no session held
    to `hub.unheld_cost_hour` by its bearer (`agent_hub.consumption.unheld`), never to a session's counters. One
    statement per table, always in this order; rows of one key are summed, and the first names the VM's kind, as the
    first of several statements would."""
    counters: dict[tuple[str, str, str, int], tuple[str, int]] = {}
    hours: dict[record.Reserved, int] = {}
    idle: dict[unheld.Row, tuple[str, int]] = {}
    for row in rows:
        body, bearer = row.body, row.body.bearer_id
        parts = record.hour_parts(row.quantity, row.start, row.end)
        if body.bearer_kind != "session":
            for hour, part in parts:
                key = unheld.Row(hour, body.bearer_kind, bearer, body.vm_id, row.resource, row.price_id)
                kind, sum_ = idle.get(key, (body.vm_kind, 0))
                idle[key] = (kind, sum_ + part)
            continue
        counter = (bearer, body.vm_id, row.resource, row.price_id)
        kind, sum_ = counters.get(counter, (body.vm_kind, 0))
        counters[counter] = (kind, sum_ + row.quantity)
        org, wg, task, session = push.sessions[bearer]
        for hour, part in parts:
            reserved = record.Reserved(hour, session, (org, wg, task), row.resource, row.price_id)
            hours[reserved] = hours.get(reserved, 0) + part
    if counters:
        columns = [(*counter, kind, sum_) for counter, (kind, sum_) in counters.items()]
        push.connection.execute(UPSERT, [list(column) for column in zip(*columns, strict=True)])
    record.add_reserved(push.connection, hours)
    unheld.add(push.connection, push.device, runtime.device_class(push), idle)


HANDLERS: Mapping[str, Handler] = {"runtime": record_reservation}
