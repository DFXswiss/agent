"""The size of a workgroup's session VM (13-work-vm.md section 2, 03-api.md section 4.5; owner rule of 2026-12-14).

The hub owns the number: `hub.wg.session_vm_cpus`, the cores of a size of a class table (`agent_hub.vm_size`), sent
with every session of the device state as `vm_cpus` (`agent_hub.sessions.device_state`). A runner creates a new
workgroup VM of exactly that size with the RAM and disk of its device's class; a running one keeps its size and its
sessions until it is replaced. An organization may order the sizes of the class sold and those of the classes of the
devices it owns (`allowed`, ADR-1085 D15); the scheduler places the workgroup only on a device whose class offers the
size (`agent_hub.scheduler.load`).

- Creating a workgroup names it: `POST /v1/orgs` for the default workgroup of the genesis and `POST /v1/orgs/{org}/log`
  for every `wg_create` of the batch take `session_vm_cpus`, checked before anything is stored (`requested`) and
  written in the transaction of the append (`store`). The signed log carries no size, so its projection inserts the
  row with the column default 4 first. Missing, out of range or a size name: `400 vm_size_invalid` with the pointer
  `/session_vm_cpus` and the reason (`agent_hub.vm_size`); a batch without a `wg_create` that names it:
  `400 request_invalid`.
- An admin of the workgroup's organization changes it with `PUT /v1/workgroups/{wg}/placement` (optional
  `session_vm_cpus`, `agent_hub.placement.routes`), audited with the row `wg.placement`; every reader of the workgroup
  sees it (`GET /v1/workgroups/{wg}` and the placement answers, `read`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
POINTER = "/session_vm_cpus"


def requested(value: object) -> int:
    """The size a request names (module docstring), or `400 vm_size_invalid`: one of the sizes of any class
    (`vm_size.ALL_SIZES`); whether the workgroup's organization may order it, `store` decides."""
    try:
        return vm_size.check_cpus(value, vm_size.ALL_SIZES)
    except vm_size.VmSizeInvalid as error:
        raise vm_size.invalid(error, POINTER) from None


OWN_CLASSES = (
    f"SELECT DISTINCT {vm_size.class_sql('d')} FROM hub.device d"
    " WHERE d.kind = 'org' AND d.owner_org = %s AND d.state <> 'removed'"
)
"""The classes of the devices an organization owns (its own workspace devices)."""


def allowed(connection: Connection, org_id: UUID | str) -> tuple[int, ...]:
    """The sizes the organization may order (ADR-1085 D15): those of the class sold, and the sizes of the classes of
    the devices it owns (the operator's workspace devices of class M5); another organization only those sold."""
    own = [row[0] for row in connection.execute(OWN_CLASSES, (org_id,)).fetchall() if row[0] is not None]
    return vm_size.offered([vm_size.SOLD, *own])


def created(entries: Iterable[Mapping[str, Any]]) -> list[str]:
    """The workgroups the `wg_create` entries of a batch create, in order."""
    bodies = [entry.get("body") for entry in entries]
    return [str(body["wg"]) for body in bodies if isinstance(body, dict) and body.get("type") == "wg_create"]


def for_batch(entries: Sequence[Mapping[str, Any]], value: object, present: bool) -> int | None:
    """The size of the workgroups a `POST /v1/orgs/{org}/log` batch creates (module docstring): required with a
    `wg_create`, refused without one; None when the batch creates none."""
    if not created(entries):
        if present:
            raise HubError("request_invalid", detail={"pointers": [POINTER]})
        return None
    return requested(value)


def store(connection: Connection, wg_ids: Sequence[UUID | str], cpus: int) -> None:
    """Write the size of the workgroups (their rows exist: the projection of the same transaction inserted them), or
    `400 vm_size_invalid` (`cores_not_offered`) when the organization of one of them may not order it (`allowed`)."""
    orgs = connection.execute(
        "SELECT DISTINCT org_id FROM hub.wg WHERE id = ANY(%s::uuid[])", ([str(wg) for wg in wg_ids],)
    ).fetchall()
    for (org_id,) in orgs:
        try:
            vm_size.check_cpus(cpus, allowed(connection, org_id))
        except vm_size.VmSizeInvalid as error:
            raise vm_size.invalid(error, POINTER) from None
    connection.execute(
        "UPDATE hub.wg SET session_vm_cpus = %s WHERE id = ANY(%s::uuid[])", (cpus, [str(wg) for wg in wg_ids])
    )


def read(connection: Connection, wg_id: UUID | str) -> int:
    """The size of an existing workgroup's session VM."""
    row = connection.execute("SELECT session_vm_cpus FROM hub.wg WHERE id = %s", (wg_id,)).fetchone()
    return int(cast(tuple[int], row)[0])
