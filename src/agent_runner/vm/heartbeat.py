"""Heartbeat fields of the VM area (05-runner.md section 3.4, 03-api.md section 6.2; `sync/extensions.py`).

- `capacity`: `{vm_memory_budget_mib, vm_memory_used_mib, vm_slots_total, vm_slots_free, pool_ready}` of the shared
  `VmManager` (VMs being cloned or restarted count as used) plus the counters, settings and features of ADR-075
  section 2 (`VmManager.report`), and with the regular heartbeat of the 15 s period the load measurement of the
  device (`cpu_use_pct`, `memory_use_pct`; ADR-819 section 2). An early heartbeat (`WsClient.beat_soon`) carries none.
  A central executor (a valid central certificate names this installation, `central.role.current`; ADR-538 section 1)
  reports `NO_CAPACITY`: it provides no VM for sessions. The central executor's Linux host (`Config.container_host`)
  reports `NO_CAPACITY` and no VM at all, certified or not: it runs no VM (ADR-538 sections 1 and 2).
- `vms`: `[{vm_id, state}]` of every VM that is not deleted, oldest first (all of them, ADR-088 section 3:
  `sync.ws.split_heartbeat` spreads a long list over several frames).
"""

from __future__ import annotations

from typing import Any

from agent_runner.central import role
from agent_runner.sync.extensions import HeartbeatSection
from agent_runner.vm import records
from agent_runner.vm.tasks import manager_for, vm_free

NO_CAPACITY = {
    "vm_memory_budget_mib": 0,
    "vm_memory_used_mib": 0,
    "vm_slots_total": 0,
    "vm_slots_free": 0,
    "pool_ready": 0,
}
"""What a central executor reports (ADR-538 section 1): it runs no session VM and has no VM capacity, so no session
is placed on it; the login VMs of its own logins are no capacity of the platform."""


async def capacity(context: Any, regular: bool = True) -> dict[str, object]:
    """The capacity of a heartbeat; the load of the device is measured with the regular one only (`regular`, ADR-819
    section 2), an early heartbeat carries no measurement."""
    if vm_free(context) or role.current(context):
        return dict(NO_CAPACITY)
    return await manager_for(context).report(measure=regular)


async def vms(context: Any) -> list[dict[str, str]]:
    if vm_free(context):
        return []
    rows = await records.live(manager_for(context).env.db)
    return [{"vm_id": row.id, "state": row.state} for row in rows]


SECTIONS = [HeartbeatSection("capacity", capacity, timed=True), HeartbeatSection("vms", vms)]
