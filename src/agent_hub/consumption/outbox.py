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
  runner that does not name it yet: the capacity of the work VM size, none for a workgroup VM - then only `held`);
- `mac`: the share of a dedicated Mac (`vm_kind` `mac`), priced per hour.

Each quantity goes to the price in force over the interval (`agent_hub.consumption.prices.in_force`; an interval that
a new price starts inside is split by length), so consumption keeps the price of its time. Waiting for a VM is no item
and costs nothing.

Every row added to `reservation_counter` is also added to `hub.cost_hour` in the same transaction, split over the UTC
hours of the part of the interval its price was in force (ADR-1010 section 4, `agent_hub.costs.record.reserved`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from agent_hub import vm_size
from agent_hub.consumption import prices
from agent_hub.costs import record
from agent_hub.crypto.encoding import parse_time
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import RuntimeBody

SIZE_CAPACITY: Mapping[str, tuple[int, int, int]] = vm_size.HISTORY_CAPACITY
"""Cores, MiB and disk GiB of each old work VM size (`workvm_size`, history), for an item of an older runner that
names only its size; a runner of the VM packages names the capacity of every item."""
UPSERT = (
    "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.reservation_counter.quantity + EXCLUDED.quantity"
)


def capacity(body: RuntimeBody) -> dict[str, int]:
    """Per priced resource the amount the VM reserved (module docstring)."""
    if body.vm_kind == "mac":
        return {"mac": 1}
    if body.cpus is not None and body.memory_mib is not None:
        found = {"vcpu": body.cpus, "memory": body.memory_mib}
        return found | ({} if body.disk_gib is None else {"disk": body.disk_gib})
    size = SIZE_CAPACITY.get(body.size or "")
    if size is None or body.vm_kind == "session":
        return {}
    return {"vcpu": size[0], "memory": size[1], "disk": size[2]}


def record_reservation(item: ItemContext, body: RuntimeBody) -> None:
    """Add the item's share and reserved capacity to `reservation_counter` and, in the same transaction, to the hours of
    the interval in `hub.cost_hour` (ADR-1010 section 4, `agent_hub.costs.record.reserved`): each quantity over the
    part of `[from, to)` its price was in force."""
    start, end = parse_time(body.from_), parse_time(body.to)
    rows: list[tuple[str, int, int, datetime, datetime]] = [("held", 0, body.runtime_ms, start, end)]
    for resource, amount in capacity(body).items():
        periods = prices.in_force(item.connection, resource, start, end)
        # one share per period, also for a part shorter than a millisecond (a price starts at any microsecond)
        for (price_id, share), (_id, begin, until) in zip(
            prices.shares(body.runtime_ms, periods), periods, strict=True
        ):
            rows.append((resource, price_id, amount * share, begin, until))
    for resource, price_id, quantity, begin, until in rows:
        if quantity > 0:
            item.connection.execute(UPSERT, (body.session_id, body.vm_id, body.vm_kind, resource, price_id, quantity))
            record.reserved(
                item.connection, body.session_id, resource, price_id=price_id, quantity=quantity, start=begin, end=until
            )


HANDLERS: Mapping[str, Handler] = {"runtime": record_reservation}
