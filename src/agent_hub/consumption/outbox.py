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

Each quantity goes to the price in force over the interval (`agent_hub.consumption.prices.in_force`; an interval that
a new price starts inside is split by length), so consumption keeps the price of its time. Waiting for a VM is no item
and costs nothing.

Every row added to `reservation_counter` is also added to `hub.cost_hour` in the same transaction, split over the UTC
hours of the part of the interval its price was in force (ADR-1010 section 4, `agent_hub.costs.record.reserved`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast

from agent_hub import vm_size
from agent_hub.consumption import prices, unheld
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


def device_class(item: ItemContext) -> str | None:
    """The stored class of the pushing device (`agent_hub.vm_size.class_sql`; its row exists: the signature gate
    admitted it), None for a device without a class. Such a device gets no new VM, but a VM it still runs is computed
    all the same and recorded with an unknown class (NULL) - never with a fallback class and never with the class its
    runner reports (E-76: a device decides nothing); the market prices are the same in every class."""
    query = f"SELECT {vm_size.class_sql('d')} FROM hub.device d WHERE d.id = %s"
    return cast(tuple[str | None], item.connection.execute(query, (item.device,)).fetchone())[0]


CI_VM = "INSERT INTO hub.ci_vm (vm_id, session_id, seen_at) VALUES (%s, %s, %s) ON CONFLICT (vm_id) DO NOTHING"
"""Remember a CI VM at its first `runtime` item (migration `20261215132200_runner_usage_hour`): the runner samples it as
a work VM, and the hourly charts of the used device capacity count its CPU as CI by this row
(`agent_hub.monitoring.rollup.HOURS_FILL`)."""


def record_reservation(item: ItemContext, body: RuntimeBody) -> None:
    """Add the item's share and reserved capacity to `reservation_counter` and, in the same transaction, to the hours of
    the interval in `hub.cost_hour` (ADR-1010 section 4, `agent_hub.costs.record.reserved`): each quantity over the
    part of `[from, to)` its price was in force. A CI VM is remembered in `hub.ci_vm` (`CI_VM`), whoever bore it."""
    start, end = parse_time(body.from_), parse_time(body.to)
    if body.vm_kind == "ci":
        # the session that bore it (the one that created the pull request), none for another bearer
        bearer = body.bearer_id if body.bearer_kind == "session" else None
        item.connection.execute(CI_VM, (body.vm_id, bearer, start))
    vm_class = device_class(item)
    rows: list[tuple[str, int, int, datetime, datetime]] = [("held", 0, body.runtime_ms, start, end)]
    for resource, amount in capacity(body, vm_class).items():
        periods = prices.in_force(item.connection, resource, start, end)
        # one share per period, also for a part shorter than a millisecond (a price starts at any microsecond)
        for (price_id, share), (_id, begin, until) in zip(
            prices.shares(body.runtime_ms, periods), periods, strict=True
        ):
            rows.append((resource, price_id, amount * share, begin, until))
    if body.bearer_kind != "session":
        # a VM no session held: its consumption by bearer (`agent_hub.consumption.unheld`), never a session's
        for resource, price_id, quantity, begin, until in rows:
            unheld.record(
                item.connection,
                device=str(item.device),
                kind=body.bearer_kind,
                bearer=body.bearer_id,
                wg=None if body.wg_id is None else str(body.wg_id),
                vm=(body.vm_id, body.vm_kind, vm_class),
                source=resource,
                price_id=price_id,
                quantity=quantity,
                start=begin,
                end=until,
            )
        return
    session = body.bearer_id
    for resource, price_id, quantity, begin, until in rows:
        if quantity > 0:
            item.connection.execute(UPSERT, (session, body.vm_id, body.vm_kind, resource, price_id, quantity))
            record.reserved(
                item.connection, session, resource, price_id=price_id, quantity=quantity, start=begin, end=until
            )


HANDLERS: Mapping[str, Handler] = {"runtime": record_reservation}
