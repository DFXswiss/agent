"""Device routes of a monitor's operations (ADR-940 sections 2, 3, 4 and 8, P2; 03-api.md section 6.1).

| Route | Right |
|---|---|
| `PUT /v1/device/tasks/{task}/monitor/check` | `device:wg`: the outcome of an executing `monitor.set_check` |
| `GET /v1/device/tasks/{task}/monitor/check/{version}` | `device:wg`: a sealed check version |
| `GET /v1/device/tasks/{task}/monitor/runs/{run}/sealed` | `device:wg`: a run's sealed result and state |
| `PUT /v1/device/tasks/{task}/monitor/mutes/{digest}` | `device:wg`: the outcome of an executing `monitor.mute` |
| `PUT /v1/device/tasks/{task}/monitor/interval` | `device:wg`: the outcome of an executing `monitor.configure` |
| `PUT /v1/device/monitor/notices/{notice}` | `device:any`: a notice delivered to the owner's hosted orchestrator (P3) |
| `PUT /v1/device/tasks/{task}/monitor/turns/{ref}` | `device:wg`: a watched turn ended (P3, `notices`) |

Every route answers `404 not_found` for a task outside the device's workgroups. A write accepts the outcome only for an
open operation of its type of this task that the calling device registered (`store.operation`). The hub stores what
is sealed and never opens it (ADR-940 section 5); what the routes write is in `agent_hub.monitorops.store`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt

from agent_hub.auth.fields import Empty, Strict, Uuid7, b64u_text, decode
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.device.access import device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.monitor import rules
from agent_hub.monitor import store as monitor_store
from agent_hub.monitorops import notices, store
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.workgroups.routes import path_id

router = HubRouter()
SEALED_MAX = 393_216
SCRIPT_MAX = 262_144
MUTE_HOURS_MAX = 8_760
VERSION_RE = re.compile(r"[1-9][0-9]{0,9}")
DIGEST_RE = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")


class CheckBody(Strict):
    """Body of `PUT /v1/device/tasks/{task}/monitor/check`."""

    operation_id: Uuid7
    sealed: Annotated[str, b64u_text(SEALED_MAX * 4 // 3 + 4)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    size: Annotated[StrictInt, Field(ge=1, le=SCRIPT_MAX)]
    first: StrictBool


class MuteBody(Strict):
    """Body of `PUT /v1/device/tasks/{task}/monitor/mutes/{digest}`."""

    operation_id: Uuid7
    hours: Annotated[StrictInt, Field(ge=1, le=MUTE_HOURS_MAX)] | None = None
    ack: StrictBool


class IntervalBody(Strict):
    """Body of `PUT /v1/device/tasks/{task}/monitor/interval`."""

    operation_id: Uuid7
    interval_s: Annotated[StrictInt, Field(ge=rules.MIN_INTERVAL_S, le=rules.MAX_INTERVAL_S)]


class NoticesBody(Strict):
    """Body of `PUT /v1/device/monitor/notices/{notice}`: every notice the one prompt carried (the path's among
    them)."""

    notices: Annotated[list[Uuid7], Field(min_length=1, max_length=notices.LIST_MAX)]


def version_of(text: str) -> int:
    """A check version of a path (`404 not_found` otherwise)."""
    if VERSION_RE.fullmatch(text) is None:
        raise HubError("not_found")
    return int(text)


def digest_of(text: str) -> str:
    """A hit digest of a path (`404 not_found` otherwise)."""
    if DIGEST_RE.fullmatch(text) is None:
        raise HubError("not_found")
    return text


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


def _readable(connection: Any, context: HubContext, device: UUID, task_id: UUID) -> None:
    found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if found is None or not device_view(connection, device, context.config.platform_root_key).reads_wg(found[0]):
        raise HubError("not_found")


def _task(connection: Any, context: HubContext, device: UUID, task_id: UUID) -> TaskRow:
    _readable(connection, context, device, task_id)
    return cast(TaskRow, lock_task(connection, task_id))


def _sealed(text: str) -> bytes:
    raw = decode(text)
    if not raw or len(raw) > SEALED_MAX:
        raise HubError("request_invalid")
    return raw


def _text(raw: bytes | None) -> str | None:
    return None if raw is None else b64u_encode(raw)


@router.put("/v1/device/tasks/{task}/monitor/check", auth="device", right="device:wg")
async def put_check(context: Context, principal: ActiveDevice, task: str, body: CheckBody) -> dict[str, Any]:
    device, task_id, now = device_id(principal), path_id(task), context.clock()
    check = store.Check(sealed=_sealed(body.sealed), sha256=body.sha256, size=body.size, first=body.first)

    def work(connection: Any) -> int:
        row = _task(connection, context, device, task_id)
        operation = UUID(body.operation_id)
        session = store.operation(connection, operation, task=row, device=device, op_type=store.SET_CHECK)
        return store.set_check(connection, row, check, device=device, session=session, now=now)

    return {"version": await _in_transaction(context, work)}


@router.get(
    "/v1/device/tasks/{task}/monitor/check/{version}",
    auth="device",
    right="device:wg",
    read_resource="device.monitor.check",
)
async def get_check(context: Context, principal: ActiveDevice, task: str, version: str) -> dict[str, Any]:
    device, task_id, number = device_id(principal), path_id(task), version_of(version)

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection:
            _readable(connection, context, device, task_id)
            return store.check(connection, task_id, number)

    found = await asyncio.to_thread(run)
    return {**found, "sealed": b64u_encode(found["sealed"])}


@router.get(
    "/v1/device/tasks/{task}/monitor/runs/{run}/sealed",
    auth="device",
    right="device:wg",
    read_resource="device.monitor.run",
)
async def get_run(context: Context, principal: ActiveDevice, task: str, run: str) -> dict[str, Any]:
    device, task_id, run_id = device_id(principal), path_id(task), path_id(run)

    def work() -> dict[str, Any]:
        with context.pool.connection() as connection:
            _readable(connection, context, device, task_id)
            return store.run(connection, task_id, run_id)

    found = await asyncio.to_thread(work)
    return {
        **found,
        "run_id": str(found["run_id"]),
        "result_sealed": _text(found["result_sealed"]),
        "state_sealed": _text(found["state_sealed"]),
    }


@router.put("/v1/device/tasks/{task}/monitor/mutes/{digest}", auth="device", right="device:wg")
async def put_mute(context: Context, principal: ActiveDevice, task: str, digest: str, body: MuteBody) -> dict[str, Any]:
    device, task_id, key, now = device_id(principal), path_id(task), digest_of(digest), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        row = _task(connection, context, device, task_id)
        operation = UUID(body.operation_id)
        session = store.operation(connection, operation, task=row, device=device, op_type=store.MUTE)
        acked, until = store.mute(
            connection, row, key, hours=body.hours, ack=body.ack, device=device, session=session, now=now
        )
        return {"acked": acked, "muted_until": None if until is None else format_time(until)}

    return await _in_transaction(context, work)


@router.put("/v1/device/monitor/notices/{notice}", auth="device", right="device:any")
async def put_notice(context: Context, principal: ActiveDevice, notice: str, body: NoticesBody) -> dict[str, Any]:
    """The listed notices were delivered to the owner's hosted orchestrator as one prompt, `notice` the newest of them
    (`agent_hub.monitorops.notices.delivered`)."""
    device, notice_id, now = device_id(principal), path_id(notice), context.clock()
    carried = [UUID(item) for item in body.notices]
    await _in_transaction(context, lambda connection: notices.delivered(connection, notice_id, carried, device, now))
    return {}


@router.put("/v1/device/tasks/{task}/monitor/turns/{ref}", auth="device", right="device:wg")
async def put_turn(context: Context, principal: ActiveDevice, task: str, ref: str, _body: Empty) -> dict[str, Any]:
    """The turn the wake or the orchestrator's prompt `ref` started ended (`agent_hub.monitorops.notices.turn_reported`;
    `404 not_found` from a device that does not serve the task's main session); the device of the owner's
    orchestrator is told of the notice after the commit."""
    device, task_id, turn, now = device_id(principal), path_id(task), path_id(ref), context.clock()

    def work(connection: Any) -> Effects:
        row = _task(connection, context, device, task_id)
        if monitor_store.wake_device(connection, task_id) != device:
            raise HubError("not_found")
        effects = Effects()
        ordered = notices.turn_reported(connection, row, turn, device, now)
        for serving in [] if ordered is None else notices.devices_of(connection, ordered):
            effects.hint(serving, "reconcile", {})
        return effects

    (await _in_transaction(context, work)).flush()
    return {}


@router.put("/v1/device/tasks/{task}/monitor/interval", auth="device", right="device:wg")
async def put_interval(context: Context, principal: ActiveDevice, task: str, body: IntervalBody) -> dict[str, Any]:
    device, task_id, now = device_id(principal), path_id(task), context.clock()

    def work(connection: Any) -> int:
        row = _task(connection, context, device, task_id)
        operation = UUID(body.operation_id)
        session = store.operation(connection, operation, task=row, device=device, op_type=store.CONFIGURE)
        return store.interval(connection, row, body.interval_s, device=device, session=session, now=now)

    return {"interval_s": await _in_transaction(context, work)}
