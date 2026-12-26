"""Choosing device and VM (03-api.md sections 4.5, 4.6; ADR-075 section 6 as rules E-78 and E-79 change it).

**Only a platform operator places a single piece of work by hand** (rule E-78 point 6, E-79 point 4: a customer and a
customer's agent choose no device). A device named for a task - `POST /v1/tasks` with `placement {device_id, vm_id?}`
or `PUT /v1/tasks/{task}/placement` with a device - needs the platform role `operator` (granted by the root in the
platform log and not revoked, `agent_hub.platform.fleet.is_admin` with `OPERATOR_ROLES`, the same right as closing a
device); anyone else is `403 placement_forbidden`. "Choose automatically" (no device, `placement: "automatic"` or the
`PUT` with nulls) stays open to every writer of the task. A choice is a preference, never a bond: the scheduler takes
another device when the chosen one cannot take the work (`agent_hub.scheduler.core.choose`), and a failover or a move
takes the task off it like every other task.

**A workgroup has no default device** (rule E-78 point 6: nothing binds a kind of work to a device). `PUT
/v1/workgroups/{wg}/placement` with a device is `403 placement_forbidden` for everyone, also an operator; with
`device_id` null it clears a stored default (as before; the audit row `wg.placement` keeps every change) and sets
`vm_per_task`. A default stored before (`hub.wg_placement`) is never applied: `view` serves the stored row as
`placement`, `effective_placement` null and `default_stale` true while a row exists, so a client shows that it no
longer holds.

- `check(connection, user, wg, device, vm)`: a chosen device must be named by an operator (above) and be a candidate
  of the workgroup (assigned to it directly or through the organization, an active member of the org,
  `device.state = active`, named in no central certificate): else `403 placement_forbidden`. A device a central
  certificate names (`hub.central_certificate`, any row; rule E-62, ADR-538 section 1) is no candidate, as for the
  scheduler (`agent_hub.scheduler.load`): a central executor runs no session VM. A device whose class does not offer
  the workgroup's session VM size, or that has no class, is never a candidate (`load.SIZE_ALLOWS`, whatever the
  switch); while the switch `vm_classes` is on, a device of class M5 is moreover no candidate of a workgroup of another
  organization than its own (`load.class_allows`, ADR-1085 D15): `403 placement_forbidden`, whoever chooses it. A
  device a platform operator closed
  for new sessions (`device.placement_paused_at`, ADR-075 addendum 11) cannot be chosen: `409 placement_invalid` with
  the pointer of `device_id`. A chosen VM must be a live VM (`hub.vm`, state not `deleted`) of that workgroup on that
  device: else `409 placement_invalid` with the pointer of `vm_id`.
- `for_new_task(connection, user, wg, requested)`: the choice of `POST /v1/tasks` (checked); `AUTOMATIC` and no choice
  are None - the scheduler chooses.
- `set_default` / `default` (`GET`/`PUT /v1/workgroups/{wg}/placement`, audit `wg.placement`) and `set_task`
  (`PUT /v1/tasks/{task}/placement`, audit `task.placement`). A changed choice re-runs the scheduler for the
  workgroup's waiting sessions after the commit (`agent_hub.scheduler.signals`).
- `vm_per_task` (ADR-112): the workgroup is a test workgroup - every task runs in a fresh VM of its own, which the
  device state marks per session (`vm_dedicated`, `sessions.device_state`); set with the same `PUT` (optional
  `vm_per_task`, `hub.wg_vm_policy`), so the workgroup's answer to "where do its tasks run" stays in one place.
- `session_vm_cpus` (13-work-vm.md section 2): the size of the workgroup's session VM in cores, a size of a class table
  (`agent_hub.vm_size`, ADR-1085) with the RAM and disk of the row of the device's class, set with the same `PUT` by
  an admin of the workgroup's organization (optional `session_vm_cpus`, `hub.wg`, `agent_hub.workgroups.session_vm`)
  and named in the audit row `wg.placement`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.errors import HubError
from agent_hub.platform.fleet import is_admin
from agent_hub.platform.pause import OPERATOR_ROLES
from agent_hub.scheduler.load import Pin, class_allows
from agent_hub.workgroups import read, session_vm

Connection = psycopg.Connection[Any]
AUTOMATIC: Literal["automatic"] = "automatic"
"""`placement: "automatic"` of `POST /v1/tasks` (module docstring, `for_new_task`)."""
Requested = tuple[UUID, str | None] | Literal["automatic"] | None
"""The choice a `POST /v1/tasks` names: a device and VM, `AUTOMATIC`, or none (both automatic)."""


def is_candidate(connection: Connection, wg_id: UUID | str, device_id: UUID | str) -> bool:
    """The device is a candidate of the workgroup (module docstring)."""
    row = connection.execute(
        "SELECT 1 FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
        " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
        " WHERE a.wg_id = %s AND a.device_id = %s AND a.unassigned_seq IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = a.device_id)"
        f" AND {class_allows()}",
        (wg_id, device_id),
    ).fetchone()
    return row is not None


def is_paused(connection: Connection, device_id: UUID | str) -> bool:
    """A platform operator closed the device for new sessions (`agent_hub.platform.pause`)."""
    row = connection.execute(
        "SELECT 1 FROM hub.device WHERE id = %s AND placement_paused_at IS NOT NULL", (device_id,)
    ).fetchone()
    return row is not None


def is_live_vm(connection: Connection, wg_id: UUID | str, device_id: UUID | str, vm_id: str) -> bool:
    """`vm_id` is a live VM of the workgroup on the device."""
    row = connection.execute(
        "SELECT 1 FROM hub.vm WHERE id = %s AND device_id = %s AND wg_id = %s AND state <> 'deleted'",
        (vm_id, device_id, wg_id),
    ).fetchone()
    return row is not None


def check(connection: Connection, user: UUID, wg_id: UUID, chosen: tuple[UUID, str | None], pointer: str) -> Pin:
    """A choice that holds (module docstring): `chosen` is the device and VM, `pointer` names the object in the
    request."""
    device_id, vm_id = chosen
    if not is_admin(connection, user, OPERATOR_ROLES) or not is_candidate(connection, wg_id, device_id):
        raise HubError("placement_forbidden", detail={"pointers": [f"{pointer}/device_id"]})
    if is_paused(connection, device_id):
        raise HubError("placement_invalid", detail={"pointers": [f"{pointer}/device_id"]})
    if vm_id is not None and not is_live_vm(connection, wg_id, device_id, vm_id):
        raise HubError("placement_invalid", detail={"pointers": [f"{pointer}/vm_id"]})
    return Pin(str(device_id), vm_id)


def default(connection: Connection, wg_id: UUID) -> Pin | None:
    """The stored default of the workgroup (as stored, unchecked)."""
    row = connection.execute("SELECT device_id, vm_id FROM hub.wg_placement WHERE wg_id = %s", (wg_id,)).fetchone()
    return None if row is None else Pin(str(row[0]), row[1])


def for_new_task(connection: Connection, user: UUID, wg_id: UUID, requested: Requested) -> Pin | None:
    """The choice of a new task (module docstring)."""
    if requested is None or isinstance(requested, str):
        return None
    return check(connection, user, wg_id, requested, "/placement")


def json(pin: Pin | None) -> dict[str, Any] | None:
    """The `placement` object of the API."""
    return None if pin is None else {"device_id": pin.device_id, "vm_id": pin.vm_id}


def shown(stored: Pin | None, effective: Pin | None) -> dict[str, Any]:
    """`placement` (the stored default), `effective_placement` and `default_stale` of the API (module docstring)."""
    return {"placement": json(stored), "effective_placement": json(effective), "default_stale": stored != effective}


def view(connection: Connection, wg_id: UUID) -> dict[str, Any]:
    """`shown` for the workgroup's stored default, which is never applied (module docstring)."""
    return shown(default(connection, wg_id), None)


def vm_per_task(connection: Connection, wg_id: UUID) -> bool:
    """The workgroup is a test workgroup: every task runs in a fresh VM of its own (ADR-112)."""
    return read.vm_per_task(connection, wg_id)


def _audit(
    connection: Connection,
    action: str,
    user: UUID,
    now: datetime,
    *,
    org_id: UUID,
    wg_id: UUID,
    pin: Pin | None,
    task_id: UUID | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org_id,
            wg_id=wg_id,
            task_id=task_id,
            device_id=None if pin is None else UUID(pin.device_id),
            target_kind="task" if task_id is not None else "wg",
            target_id=str(task_id if task_id is not None else wg_id),
            detail={
                "device_id": None if pin is None else pin.device_id,
                "vm_id": None if pin is None else pin.vm_id,
                **(extra or {}),
            },
        ),
    )


def set_default(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    device: UUID | None,
    vm: str | None,
    now: datetime,
    per_task: bool | None = None,
    cpus: int | None = None,
) -> Pin | None:
    """Clear the workgroup default (only None is accepted as `device`, module docstring), unless `per_task` is None
    store whether the workgroup is a test workgroup (ADR-112) and unless `cpus` is None the size of its session VM
    (checked by the caller, `agent_hub.workgroups.session_vm`); audit all (`vm_per_task` and `session_vm_cpus` the
    values after the change)."""
    if cpus is not None:
        session_vm.store(connection, [wg_id], cpus)
    if per_task is not None:
        connection.execute(
            "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (wg_id) DO UPDATE SET vm_per_task = EXCLUDED.vm_per_task, set_by = EXCLUDED.set_by,"
            " set_at = EXCLUDED.set_at",
            (wg_id, per_task, user, now),
        )
    if device is not None:
        # no kind of work is bound to a device, not by an operator either (rule E-78 point 6)
        raise HubError("placement_forbidden", detail={"pointers": ["/device_id"]})
    if vm is not None:
        raise HubError("request_invalid", detail={"pointers": ["/vm_id"]})
    # the workgroup default after the global audit lock, as the switch of a VM moves it
    # (`agent_hub.vmswitch.service.apply_report`): never a default row held while waiting for the audit lock
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    connection.execute("DELETE FROM hub.wg_placement WHERE wg_id = %s", (wg_id,))
    pin = None
    _audit(
        connection,
        "wg.placement",
        user,
        now,
        org_id=org_of(connection, wg_id),
        wg_id=wg_id,
        pin=pin,
        extra={"vm_per_task": vm_per_task(connection, wg_id), "session_vm_cpus": session_vm.read(connection, wg_id)},
    )
    return pin


def set_task(
    connection: Connection,
    user: UUID,
    task: tuple[UUID, UUID, UUID],
    *,
    device: UUID | None,
    vm: str | None,
    now: datetime,
) -> Pin | None:
    """Store the choice of a task (`task` = id, org, workgroup; the caller holds the task row) and audit it."""
    task_id, org_id, wg_id = task
    if device is None and vm is not None:
        raise HubError("request_invalid", detail={"pointers": ["/vm_id"]})
    pin = None if device is None else check(connection, user, wg_id, (device, vm), "")
    connection.execute(
        "UPDATE hub.task SET placement_device_id = %s, placement_vm_id = %s WHERE id = %s",
        (device, None if pin is None else pin.vm_id, task_id),
    )
    _audit(connection, "task.placement", user, now, org_id=org_id, wg_id=wg_id, pin=pin, task_id=task_id)
    return pin


def store_for_new_task(
    connection: Connection, user: UUID, task: tuple[UUID, UUID, UUID], pin: Pin | None, *, now: datetime
) -> None:
    """Store the choice of a just created task (`task` = id, org, workgroup) and audit it as `task.placement`, the row
    `agent_hub.scheduler.load.task_pin` reads the operator's choice from; nothing without a choice."""
    if pin is not None:
        task_id, org_id, wg_id = task
        connection.execute(
            "UPDATE hub.task SET placement_device_id = %s, placement_vm_id = %s WHERE id = %s",
            (pin.device_id, pin.vm_id, task_id),
        )
        _audit(connection, "task.placement", user, now, org_id=org_id, wg_id=wg_id, pin=pin, task_id=task_id)


def org_of(connection: Connection, wg_id: UUID) -> UUID:
    """The org of an existing workgroup."""
    return cast(
        UUID,
        cast(tuple[Any, ...], connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg_id,)).fetchone())[0],
    )
