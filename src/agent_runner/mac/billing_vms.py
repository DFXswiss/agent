"""Dedicated Macs in the runtime meter (`<area>/billing_vms.py:VMS` of `agent_runner.billing.meter`; ADR-325 section
10, ADR-062): every assigned Mac of this device is billed to the second as `vm_kind` `mac`, price-list size `mac`, from
its assignment to its release. A task Mac is borne by the task's sessions on this device in a holding state (split
evenly like a task work VM), else by the session that requested it; a session Mac by its session; a Mac of a
workgroup's booking (ADR-1106) by the session that holds it, else by the session that booked it - the hub charges the
booking's minimum period once and only the time after it from these items, whose `booking_id` names the booking
(`MeteredVm.booking_id`, towards a hub of `billing.api >= 4`), so the hub matches them to that booking alone. The
erase of a box afterwards is device overhead and not billed.

Each item carries the box's real hardware as the operator entered it (`runner.mac_box`: cores, RAM and disk, `mac add
--cpus --memory-gib --disk-gib`) as its capacity, towards a hub that records the reserved capacity (ADR-477 section 7):
the hub computes the Mac's cost from that hardware at market prices, while its price stays the one of the price list
(a Mac costs 12 packages, by its kind `mac` and size `mac`)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.billing.meter import HOLDING, MeteredVm

VM_KIND = "mac"
SIZE = "mac"


async def macs(_context: Any, conn: AsyncConnection[Any]) -> list[MeteredVm]:
    """The assigned Macs with the sessions that bear them, the person who requested each and the box's hardware."""
    cursor = await conn.execute(
        "SELECT m.id, m.scope, COALESCE(m.holder_session_id, m.session_id, m.requested_by)::text,"
        " m.triggered_by::text, array_remove(array_agg(s.id::text ORDER BY s.id), NULL),"
        " b.cpus, b.memory_gib, b.disk_gib, m.booking_id::text FROM runner.mac m"
        " LEFT JOIN runner.mac_box b ON b.id = m.box_id"
        " LEFT JOIN runner.session s ON m.scope = 'task' AND s.task_id = m.task_id AND s.state = ANY(%s)"
        " WHERE m.state = 'assigned' GROUP BY m.id, b.cpus, b.memory_gib, b.disk_gib ORDER BY m.id",
        (sorted(HOLDING),),
    )
    found: list[MeteredVm] = []
    for mac_id, scope, own, person, holders, cpus, memory_gib, disk_gib, booking in await cursor.fetchall():
        sessions = tuple(holders) if scope == "task" and holders else (str(own),)
        capacity = None if cpus is None else (int(cpus), int(memory_gib) * 1024, int(disk_gib))
        vm = MeteredVm(str(mac_id), VM_KIND, SIZE, sessions, (person,) * len(sessions), capacity, booking_id=booking)
        found.append(vm)
    return found


VMS = macs
