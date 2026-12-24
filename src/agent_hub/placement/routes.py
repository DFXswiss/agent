"""Routes of the placement area (03-api.md sections 4.5, 4.6; ADR-075 section 6): `GET`/`PUT
/v1/workgroups/{wg}/placement` (`wg:read` / `wg:write`; the stored default with `effective_placement` and
`default_stale`, `service.view`; with `vm_per_task`, the test workgroup of ADR-112, and `session_vm_cpus`, the size of
the workgroup's session VM, which only an admin of its organization changes, `agent_hub.workgroups.session_vm`) and
`PUT /v1/tasks/{task}/placement` (`task:write`).

A changed task choice re-runs the scheduler for the task's workgroup after the commit, so a waiting session follows
it at once ("Choose automatically" of a task that still waits with a reason given before rule E-78), and sends the
task's attention record again with a later `updated_at` (`agent_hub.attention.store.announce`; nothing of the record
depends on the choice any more). While the hub switch `child_anywhere` is on, the request only queues that re-run on
the scheduler's background thread (`agent_hub.scheduler.signals.on_workgroup`) and answers the task as it committed it,
before the re-run; off, it runs the re-run itself before it answers, as `develop` does.
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub.attention import store as attention
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.placement import service
from agent_hub.scheduler import load, reschedule, settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.routes import VM_ID, body_id
from agent_hub.tasks.service import task_for_write
from agent_hub.workgroups import session_vm
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class PlacementRequest(BaseModel):
    """Body of the `PUT …/placement` routes: a device (None = automatic) and optionally one of its VMs."""

    model_config = ConfigDict(extra="forbid")
    device_id: str | None
    vm_id: str | None


class WorkgroupPlacementRequest(PlacementRequest):
    """Body of `PUT /v1/workgroups/{wg}/placement`: also whether the workgroup is a test workgroup (ADR-112) and the
    size of its session VM (`agent_hub.workgroups.session_vm`)."""

    vm_per_task: bool | None = None
    """None (absent): unchanged."""
    session_vm_cpus: Any = None
    """Absent: unchanged; present: an admin of the workgroup's organization sets it (checked by
    `session_vm.requested`, null included)."""


def parsed(body: PlacementRequest) -> tuple[UUID | None, str | None]:
    """The device and VM of a request (`400 request_invalid` with the pointer for a malformed one)."""
    device = None if body.device_id is None else body_id(body.device_id, "/device_id")
    if body.vm_id is not None and VM_ID.fullmatch(body.vm_id) is None:
        raise HubError("request_invalid", detail={"pointers": ["/vm_id"]})
    return device, body.vm_id


def _answer(connection: Any, wg: UUID) -> dict[str, Any]:
    return {
        **service.view(connection, wg),
        "vm_per_task": service.vm_per_task(connection, wg),
        "session_vm_cpus": session_vm.read(connection, wg),
    }


def _get(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        return _answer(connection, wg)


def _put(
    context: HubContext,
    user: UUID,
    wg: UUID,
    device: UUID | None,
    vm: str | None,
    *,
    per_task: bool | None,
    cpus: int | None = None,
) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        if cpus is not None:
            # the size of the session VM is the organization admins' (13-work-vm.md section 2)
            rights.require(connection, user, rights.ORG_ADMIN, org_id=service.org_of(connection, wg), write=True)
        service.set_default(
            connection, user, wg, device=device, vm=vm, now=context.clock(), per_task=per_task, cpus=cpus
        )
        return _answer(connection, wg)


def _put_task(context: HubContext, user: UUID, task_id: UUID, device: UUID | None, vm: str | None) -> dict[str, Any]:
    scheduler_signals.bind(context)
    settings.bind(context.config)
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        task = task_for_write(connection, user, task_id)
        now = context.clock()
        service.set_task(connection, user, (task.id, task.org_id, task.wg_id), device=device, vm=vm, now=now)
        # the record goes out again with the changed task (`attention.store.announce`)
        attention.announce(connection, task.id, now, effects)
        wg = task.wg_id
    effects.flush()
    # The switch as the app bound it (`load.child_anywhere`), the one the placement and the sweep read. On (ML-17,
    # Review 2 of #2046 at 0420519e, finding 4): the request runs no pass of the workgroup, which waits for the rows of
    # other tasks and sessions and for the occupancy lock and grows with the workgroup's waiting sessions (ADR-1191);
    # it queues the workgroup on the scheduler's background thread (`scheduler_signals.on_workgroup`, the path of the
    # presence and capacity signals), which places the waiting sessions, the task's own among them; the request does not
    # wait for that pass, which may run before the task is read below or after the answer (Review 2 at eb162196).
    if load.child_anywhere():
        scheduler_signals.on_workgroup(wg)
    else:
        # off: the pass of `develop` inside the request, except the first children left from a time the switch was on:
        # its read of the waiting sessions leaves them out in its SQL (`reschedule.FIRSTS_OUT`) and reads its partial
        # index, which holds none of them (`session_waiting_ordinary`), and only the background job ends them
        # (`reschedule.end_leftovers`), so their number adds no statement and no row examined to this request
        reschedule.reschedule(context, [wg])
    with context.pool.connection() as connection:
        return {"task": rows.task_json(connection, task_id)}


@router.get("/v1/workgroups/{wg}/placement", auth="browser", right="wg:read", read_resource="workgroup.placement")
async def get_placement(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get, context, user, path_id(wg))


@router.put("/v1/workgroups/{wg}/placement", auth="browser", right="wg:write")
async def put_placement(
    context: Context, principal: CurrentPrincipal, wg: str, body: WorkgroupPlacementRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    device, vm = parsed(body)
    cpus = session_vm.requested(body.session_vm_cpus) if "session_vm_cpus" in body.model_fields_set else None
    put = functools.partial(_put, per_task=body.vm_per_task, cpus=cpus)
    return await asyncio.to_thread(put, context, user, path_id(wg), device, vm)


@router.put("/v1/tasks/{task}/placement", auth="browser", right="task:write")
async def put_task_placement(
    context: Context, principal: CurrentPrincipal, task: str, body: PlacementRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    device, vm = parsed(body)
    return await asyncio.to_thread(_put_task, context, user, path_id(task), device, vm)
