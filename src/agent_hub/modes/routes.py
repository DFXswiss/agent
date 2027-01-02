"""Routes of working modes (ADR-098 sections 1 and 3; 03-api.md sections 4.15 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/modes` | `user`: the catalogue this hub offers (`catalog.offered`) |
| `PUT /v1/tasks/{task}/modes/{mode}` | `task:write`: switch on (ways `web`, `tool`, `inherited`; `modes.choice`) |
| `DELETE /v1/tasks/{task}/modes/{mode}` | `task:write`: switch off |
| `PUT /v1/device/tasks/{task}/modes/{mode}` | `device:wg`: the outcome of an executing `task.mode` (way `sentence`) |
| `PUT /v1/device/tasks/{task}/modes/{mode}/driver` | `device:wg`: the driver state of the mode |

An unknown mode (or a test mode on a hub without `AGENT_HUB_MODES_TEST`) is `404 not_found`; a mode whose needs are
off is `409 mode_needs`; a session's agent that does not pass on a mode of its own task is `403
mode_needs_instruction` (`modes.choice`); the user's hosted orchestrator switches on for its user (way `tool`,
ADR-1528).

**Switching off** is open to every writer of the workgroup and every agent of one (a session agent included: off
fails safe), reason `person` (`session` for a session agent, `modes.choice.session_agent`; the user's hosted
orchestrator acts for its user, reason `person`, ADR-1528). One exception (`stays_on`, ADR-1417 addendum "A session
leaves the mode on"): a session - by its agent or by the operation `task.mode` - never switches `coordinator` off while
the task has an open pull request (`403 mode_stays_on`); a person still does. The task is noted for the job
`coordinator.step` after the commit then (`agent_hub.coordinator.noted`): it tells the session that it leads the task's
pull requests itself (`agent_hub.openpulls.store`, "Left by the hub").

**A held mode.** Every route that writes a mode takes the global audit lock, then the task, then the mode's row, and
never waits for that row, which a decision of the coordinator holds while it waits for the audit lock (`modes.store`).
While the row is held the whole transaction is rolled back, so that decision can end, and done again every
`HELD_RETRY_SECONDS`. After `HELD_SECONDS` the answer is `503 unavailable` with `Retry-After: 1`
(`agent_hub.errors.busy`): nothing changed, and the request is to be sent again. Both stay within the maximum time of
each of these endpoints.

**The device route** accepts the outcome only for an operation `task.mode` of this task that the calling device
registered and that is `accepted` or `executing` (the `executing` transition travels through the outbox and may
arrive later; `404 not_found` otherwise). Switching on needs the operation's `triggered_by` (the verified author of
the instruction the session quoted, checked on the device) to hold `wg:write` now (`403 forbidden`); the chooser is
that person. The quote never reaches the hub (it stays sealed in `operation.params`).

**The driver route** keeps the reported state while the mode is on and answers whether it is on (a driver stops at
its next step boundary when it is not). A mode without a device driver (`catalog.driven`; a mode the hub runs itself,
ADR-1417) is `404 not_found` before any database statement.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import psycopg
from pydantic import StrictBool

from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Empty, Strict, Uuid7
from agent_hub.coordinator import noted
from agent_hub.coordinator import store as coordinator
from agent_hub.device.access import device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError, busy
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes import catalog, store
from agent_hub.modes.choice import announce, choose, offered_mode, session_agent
from agent_hub.modes.store import Choice
from agent_hub.orgs import rights
from agent_hub.release import review_runs
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task
from agent_hub.tasks.service import task_for_write, writable
from agent_hub.workgroups.routes import path_id

router = HubRouter()
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
MODE_TYPE = "task.mode"
OPEN_OPERATION = ("accepted", "executing")
HELD_SECONDS = 0.25
"""How long a route tries again while another transaction holds the mode's row (module docstring, "A held mode"): half
of the 500 ms each of these endpoints has, so the last try and the answer stay within them."""
HELD_RETRY_SECONDS = 0.03
"""The wait between two of these tries, in which no lock is held."""


class DeviceModeBody(Strict):
    """Body of `PUT /v1/device/tasks/{task}/modes/{mode}`."""

    on: StrictBool
    operation_id: Uuid7


class DriverState(Strict):
    step: str
    counters: dict[str, int]
    next_at: str | None
    at: str


class DriverBody(Strict):
    """Body of `PUT /v1/device/tasks/{task}/modes/{mode}/driver` (the contract checks the formats)."""

    driver: DriverState


def mode_name(text: str) -> str:
    """A mode name of a path (`404 not_found` otherwise)."""
    if NAME_RE.fullmatch(text) is None:
        raise HubError("not_found")
    return text


def stays_on(connection: Any, task_id: UUID, name: str, reason: str) -> None:
    """`403 mode_stays_on` for a session that switches the coordinator off while the task has an open pull request
    (module docstring); a mode that is off already stays an unchanged answer."""
    if (
        reason == store.SESSION
        and name == coordinator.MODE
        and store.is_on(connection, task_id, name)
        and coordinator.has_open_pull(connection, task_id)
    ):
        raise HubError("mode_stays_on")


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """`work` in one transaction in a worker thread, done again as a whole while another transaction holds the mode's
    row (module docstring, "A held mode")."""

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    until = time.monotonic() + HELD_SECONDS
    while True:
        try:
            return await asyncio.to_thread(run)
        except psycopg.errors.LockNotAvailable:
            if time.monotonic() >= until:
                raise busy() from None
        await asyncio.sleep(HELD_RETRY_SECONDS)


@router.get("/v1/modes", auth="browser", right="user", read_resource="modes")
async def list_modes(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return {"modes": catalog.offered(context.config.modes_test)}


@router.put("/v1/tasks/{task}/modes/{mode}", auth="browser", right="wg:write")
async def put_task_mode(
    context: Context, principal: CurrentPrincipal, task: str, mode: str, _body: Empty
) -> dict[str, Any]:
    user, task_id, name = cast(UUID, principal.principal_id), path_id(task), mode_name(mode)

    def work(connection: Any) -> tuple[Effects, dict[str, Any]]:
        row = task_for_write(connection, user, task_id)
        effects = Effects()
        choose(context, connection, principal=principal, user=user, task=row, names=[name], effects=effects)
        found = [item for item in store.active(connection, task_id) if item["mode"] == name]
        return effects, found[0]

    effects, record = await _in_transaction(context, work)
    effects.flush()
    return {"mode": record}


@router.delete("/v1/tasks/{task}/modes/{mode}", auth="browser", right="wg:write")
async def delete_task_mode(context: Context, principal: CurrentPrincipal, task: str, mode: str) -> dict[str, Any]:
    user, task_id, name = cast(UUID, principal.principal_id), path_id(task), mode_name(mode)

    changed = False

    def work(connection: Any) -> Effects:
        nonlocal changed
        writable(connection, user, task_id)
        if not store.is_on(connection, task_id, name):
            # a mode that is off already changes nothing: answered without the global audit lock and the task's row,
            # which only a change takes (ADR-1191); `store.switch_off` decides again under them
            unchanged()
            return Effects()
        row = cast(TaskRow, lock_task(connection, task_id))
        reason = store.SESSION if session_agent(connection, principal) else store.PERSON
        stays_on(connection, task_id, name, reason)
        effects = Effects()
        changed = store.switch_off(connection, row, name, actor=Actor("user", user), now=context.clock(), reason=reason)
        if changed:
            announce(connection, effects, row)
        return effects

    (await _in_transaction(context, work)).flush()
    if changed and name == coordinator.MODE:
        noted.note_task(task_id)  # the guard answers for the task's pull requests from now on (ADR-1517)
    return {}


def _device_task(connection: Any, context: HubContext, device: UUID, task_id: UUID) -> TaskRow:
    row = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if row is None or not device_view(connection, device, context.config.platform_root_key).reads_wg(row[0]):
        raise HubError("not_found")
    return cast(TaskRow, lock_task(connection, task_id))


def sentence(
    context: HubContext, connection: Any, *, device: UUID, task_id: UUID, name: str, body: DeviceModeBody
) -> tuple[Effects, dict[str, Any] | None]:
    """`PUT /v1/device/tasks/{task}/modes/{mode}` in the caller's transaction (module docstring)."""
    task = _device_task(connection, context, device, task_id)
    operation = UUID(body.operation_id)
    found = connection.execute(
        "SELECT task_id, device_id, type, state, triggered_by FROM hub.operation WHERE id = %s", (operation,)
    ).fetchone()
    if (
        found is None
        or (found[0], found[1], found[2]) != (task_id, device, MODE_TYPE)
        or found[3] not in OPEN_OPERATION
    ):
        raise HubError("not_found")
    effects, now, actor = Effects(), context.clock(), Actor("device", device)
    record: dict[str, Any] | None = None
    if body.on:
        chooser = found[4]
        if chooser is None or not rights.can(connection, chooser, rights.WG_WRITE, wg_id=task.wg_id):
            raise HubError("forbidden")
        mode = offered_mode(context, name)
        review_runs.require_none(connection, [task_id])  # as `choose`
        choice = Choice(chosen_by=chooser, way=store.SENTENCE, operation_id=operation)
        record, changed = store.switch_on(connection, task, mode, choice, actor=actor, now=now)
    else:
        stays_on(connection, task_id, name, store.SESSION)
        changed = store.switch_off(
            connection, task, name, actor=actor, now=now, reason=store.SESSION, operation_id=operation
        )
    if changed:
        announce(connection, effects, task)
    return effects, record


@router.put("/v1/device/tasks/{task}/modes/{mode}", auth="device", right="device:wg")
async def device_task_mode(
    context: Context, principal: ActiveDevice, task: str, mode: str, body: DeviceModeBody
) -> dict[str, Any]:
    device, task_id, name = device_id(principal), path_id(task), mode_name(mode)
    effects, record = await _in_transaction(
        context, lambda c: sentence(context, c, device=device, task_id=task_id, name=name, body=body)
    )
    effects.flush()
    return {"mode": record}


@router.put("/v1/device/tasks/{task}/modes/{mode}/driver", auth="device", right="device:wg")
async def device_task_mode_driver(
    context: Context, principal: ActiveDevice, task: str, mode: str, body: DriverBody
) -> dict[str, Any]:
    device, task_id, name = device_id(principal), path_id(task), mode_name(mode)
    if not catalog.driven(name):
        # a mode the hub runs itself takes no device report (ADR-1417): refused before any database statement
        raise HubError("not_found")

    def work(connection: Any) -> bool:
        row = _device_task(connection, context, device, task_id)
        state = body.driver.model_dump()
        return store.store_driver(connection, row, name, state, device=device, now=context.clock())

    return {"on": await _in_transaction(context, work)}
