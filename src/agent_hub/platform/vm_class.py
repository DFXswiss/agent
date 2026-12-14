"""The class of a device (`PUT /v1/platform/devices/{device}/vm-class`, 03-api.md section 4.11; owner decision of
2026-12-14, `contracts/vm/packages.json`).

**Right** `platform:operator`, as for closing a device (`agent_hub.platform.pause`): a user who holds the platform role
`operator`; anyone else is `403 forbidden`. An unknown or removed device is `404 not_found`.

`{vm_class}` stores the class (`M6` sold, `M5` the operator's own workspace device, `agent_hub.vm_size.CLASSES`) in
`hub.device.vm_class` and writes the audit row `device.vm_class {vm_class, previous}`; the same class again writes
nothing (`changed: false`). The device row is locked while it changes.

What the class does lies with its readers, on every placement and every booking: the device state names it to the
runner with every session (`vm_class` next to `vm_cpus`, `agent_hub.sessions.device_state`), which creates a new VM with
the class's RAM and disk per core; the scheduler gives an M5 device only the workgroups of its own organization
(`agent_hub.scheduler.load`, `placement_forbidden` for an operator's choice, `agent_hub.placement.service`); and no
runtime of an M5 device is charged (`agent_hub.billing.outbox`). A running VM keeps its size.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.platform.fleet import is_admin
from agent_hub.platform.pause import OPERATOR_ROLES

Connection = psycopg.Connection[Any]
ACTION = "device.vm_class"


def set_class(connection: Connection, user: UUID, device: UUID, *, vm_class: str, now: datetime) -> dict[str, Any]:
    """Store the class of the device (module docstring); the route checked the value."""
    if not is_admin(connection, user, OPERATOR_ROLES):
        raise HubError("forbidden")
    row = connection.execute(
        "SELECT vm_class FROM hub.device WHERE id = %s AND state <> 'removed' FOR UPDATE", (device,)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    previous = str(row[0])
    if previous == vm_class:
        unchanged()  # an idempotent repeat writes no audit row (ADR-063 section 1)
        return {"device_id": str(device), "changed": False, "vm_class": vm_class}
    connection.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", (vm_class, device))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=ACTION,
            result="ok",
            device_id=device,
            target_kind="device",
            target_id=str(device),
            detail={"vm_class": vm_class, "previous": previous},
        ),
    )
    return {"device_id": str(device), "changed": True, "vm_class": vm_class}
