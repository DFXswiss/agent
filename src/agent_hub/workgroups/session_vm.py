"""The size of a workgroup's session VM (13-work-vm.md section 2, 03-api.md section 4.5; owner rule of 2026-12-14).

The hub owns the number: `hub.wg.session_vm_cpus`, 1 to 12 packages of 1 CPU core and 2 GiB RAM, sent with every
session of the device state as `vm_cpus` (`agent_hub.sessions.device_state`). A runner creates a new workgroup VM of
exactly that size; a running one keeps its size and its sessions until it is replaced.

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
    """The size a request names (module docstring), or `400 vm_size_invalid`."""
    try:
        return vm_size.check_cpus(value)
    except vm_size.VmSizeInvalid as error:
        raise vm_size.invalid(error, POINTER) from None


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
    """Write the size of the workgroups (their rows exist: the projection of the same transaction inserted them)."""
    connection.execute(
        "UPDATE hub.wg SET session_vm_cpus = %s WHERE id = ANY(%s::uuid[])", (cpus, [str(wg) for wg in wg_ids])
    )


def read(connection: Connection, wg_id: UUID | str) -> int:
    """The size of an existing workgroup's session VM."""
    row = connection.execute("SELECT session_vm_cpus FROM hub.wg WHERE id = %s", (wg_id,)).fetchone()
    return int(cast(tuple[int], row)[0])
