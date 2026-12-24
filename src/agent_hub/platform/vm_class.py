"""The class of a device (`PUT /v1/platform/devices/{device}/vm-class`, 03-api.md section 4.11; owner decision of
2026-12-14, `contracts/vm/packages.json`).

**Right** `platform:operator`, as for closing a device (`agent_hub.platform.pause`): a user who holds the platform role
`operator`; anyone else is `403 forbidden`. An unknown or removed device is `404 not_found`.

`{vm_class}` stores the operator's choice of the class, a class of the catalogue (`agent_hub.vm_size.CLASSES`; another
name is `400 request_invalid`, checked by the route), in `hub.device.vm_class`, the device's one stored class
(`agent_hub.vm_size.class_sql`; the hub derived it once from the chip, ADR-1085 D15), and writes the audit row
`device.vm_class {vm_class, previous}` (`previous` the class the device had, null for none); the same choice again
writes nothing (`changed: false`). The device row is locked while it changes (`agent_hub.platform.pause.DEVICE_ROW_LOCK`,
before the audit lock).

What the class does lies with its readers, on every placement and every booking: the device state names it to the
runner with every session (`vm_class` next to `vm_cpus`, `agent_hub.sessions.device_state`), which creates a new VM with
the RAM and disk of its size in the class's table; the scheduler places a workgroup only on a device whose class offers
its session VM's size (`agent_hub.scheduler.load`); and no runtime of a device of a class that is not sold is charged
(`agent_hub.billing.outbox`). A running VM keeps its size.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.platform.fleet import is_admin
from agent_hub.platform.pause import DEVICE_ROW_LOCK, OPERATOR_ROLES

Connection = psycopg.Connection[Any]
ACTION = "device.vm_class"


def set_class(connection: Connection, user: UUID, device: UUID, *, vm_class: str, now: datetime) -> dict[str, Any]:
    """Store the class of the device (module docstring); the route checked the value."""
    if not is_admin(connection, user, OPERATOR_ROLES):
        raise HubError("forbidden")
    row = connection.execute(
        f"SELECT {vm_size.class_sql('d')} FROM hub.device d WHERE d.id = %s AND d.state <> 'removed'"
        f" {DEVICE_ROW_LOCK}",
        (device,),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    (previous,) = row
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
