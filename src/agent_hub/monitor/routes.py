"""Routes of monitors (ADR-940 section 8; 03-api.md sections 4.15 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/tasks/{task}/monitor` | `task:read`: the task's monitor (`404` for a task that never had the mode) |
| `PUT /v1/tasks/{task}/monitor` | `wg:write`: pause, resume, interval, bounds (`409 conflict` `monitor_off`) (1) |
| `GET /v1/monitors` | `user`: the monitors of the tasks the user reads, newest change first, `truncated` when cut |
| `PUT /v1/device/tasks/{task}/monitor/runs/{run}` | `device:wg`: the report of a run ordered for the device |
| `PUT /v1/device/tasks/{task}/monitor/wakes/{wake}` | `device:wg`: the wake was delivered to the session |

(1) The hosted orchestrator's agent only pauses and resumes: any other field is `403 forbidden` with the reason
`paused_only` (`admitted`, ADR-940 section 7).

A person's read writes nothing: a task whose mode is on and that has no row yet is shown with the defaults
(`store.virtual`). A person's write takes the row (`store.ensure`). Every change is audited (`monitor.update`,
`monitor.state`, `monitor.wake`) and the notices it wrote go to the owner's browsers and installed apps after the
commit; a write that ordered something tells the devices concerned (`reconcile {}`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt

from agent_hub.agents.scope import orchestrator_agent
from agent_hub.auth.fields import B64u32, Empty, Strict, b64u_text, decode
from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes import store as modes
from agent_hub.monitor import rules, store
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import task_for_write
from agent_hub.workgroups.routes import path_id

router = HubRouter()
LIST_MAX = 100
SEALED_MAX = 1_048_576
STATE_MAX = 393_216
HIT_JSON_MAX = 256
"""Bytes of one reported hit in the body: `{"digest":"<43>","fingerprint":"<43>","severity":"critical"},` is 139."""
FIELDS_JSON_MAX = 1024
"""Bytes of the body besides the hits and the sealed parts: the keys, the outcome, an error code of at most 64, two
times of at most 40, the operations and the JSON punctuation (about 300)."""
REPORT_BODY_MAX = (SEALED_MAX * 4 // 3 + 4) + (STATE_MAX * 4 // 3 + 4) + rules.MAX_HITS * HIT_JSON_MAX + FIELDS_JSON_MAX
"""The body limit of `PUT /v1/device/tasks/{task}/monitor/runs/{run}` (1,936,221 bytes, below the hub's largest,
`event_batch_bytes`): every body `RunReport` accepts fits - the two sealed parts at the longest text `b64u_text`
takes, the most hits and the other fields. The hub's default of 1 MiB does not: the largest report a guest can send
(`agent_guest.monitor`: 50 hits, a key of 200 and a text of 500 characters, data of 8 KiB, a note of 500 characters,
a state of 256 KiB) is in canonical JSON up to 50 x (6 x 200 + 6 x 500 + 8,192 + 64) + 6 x 500 + 64 = 625,864 bytes
of result (6 bytes for a character JSON writes as `\\u00XX`, more than the 4 of UTF-8) and 262,144 + 16 of state,
sealed with 36 bytes each (magic, epoch, nonce, tag) and in base64 4/3 of that: 834,534 + 349,595 bytes, about
1.2 MB with the hits and the fields - within the stored bounds `SEALED_MAX` and `STATE_MAX` and this limit."""
Interval = Annotated[StrictInt, Field(ge=rules.MIN_INTERVAL_S, le=rules.MAX_INTERVAL_S)]
WakesPerHour = Annotated[StrictInt, Field(ge=1, le=rules.MAX_WAKES_PER_HOUR)]
CostCap = Annotated[StrictInt, Field(ge=0, le=rules.MAX_COST_CAP_MICRO_USD)]
ErrorCode = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Time = Annotated[str, Field(min_length=20, max_length=40)]


class MonitorChange(Strict):
    """Body of `PUT /v1/tasks/{task}/monitor`: at least one field."""

    paused: StrictBool | None = None
    interval_s: Interval | None = None
    wakes_per_hour: WakesPerHour | None = None
    daily_cost_cap_micro_usd: CostCap | None = None


class ReportedHit(Strict):
    digest: B64u32
    fingerprint: B64u32
    severity: Literal["info", "warn", "critical"]


class RunReport(Strict):
    """Body of `PUT /v1/device/tasks/{task}/monitor/runs/{run}` (ADR-940 section 3)."""

    outcome: Literal["ok", "error", "timeout"]
    error_code: ErrorCode | None = None
    started_at: Time
    ended_at: Time
    hits: Annotated[list[ReportedHit], Field(max_length=rules.MAX_HITS)]
    operations: Annotated[StrictInt, Field(ge=0, le=10_000)]
    result_sealed: Annotated[str, b64u_text(SEALED_MAX * 4 // 3 + 4)] | None = None
    state_sealed: Annotated[str, b64u_text(STATE_MAX * 4 // 3 + 4)] | None = None


def _time(text: str) -> datetime:
    try:
        return parse_time(text)
    except (CryptoError, ValueError):
        raise HubError("request_invalid") from None


def _sealed(text: str | None, bound: int) -> bytes | None:
    if text is None:
        return None
    raw = decode(text)
    if not raw or len(raw) > bound:
        raise HubError("request_invalid")
    return raw


def checked(body: RunReport) -> store.Report:
    """The stored form of a report; `400 request_invalid` for inconsistent parts (an error code with `ok`, an
    outcome other than `ok` with hits, an end before the start)."""
    started, ended = _time(body.started_at), _time(body.ended_at)
    ok = body.outcome == store.OK
    if ended < started or (ok and body.error_code is not None) or (not ok and body.hits):
        raise HubError("request_invalid")
    hits = [rules.Reported(item.digest, item.fingerprint, item.severity) for item in body.hits]
    return store.Report(
        outcome=body.outcome,
        error_code=body.error_code,
        started_at=started,
        ended_at=ended,
        hits=hits,
        operations=body.operations,
        result_sealed=_sealed(body.result_sealed, SEALED_MAX),
        state_sealed=_sealed(body.state_sealed, STATE_MAX),
    )


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


async def _announce(context: HubContext, notices: list[Notification], effects: Effects) -> None:
    effects.flush()
    if notices:
        await asyncio.to_thread(publish_rows, notices, context.pool)


def read(connection: Any, task: TaskRow, now: datetime) -> dict[str, Any]:
    """The task's monitor in the API form (module docstring); `404 not_found` for a task that never had the mode."""
    on = modes.is_on(connection, task.id, store.MODE)
    monitor = store.load(connection, task.id)
    if monitor is None and not on:
        raise HubError("not_found")
    return store.as_json(connection, monitor or store.virtual(task, now), on=on, now=now)


@router.get("/v1/tasks/{task}/monitor", auth="browser", right="task:read", read_resource="task.monitor")
async def get_task_monitor(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user, task_id, now = cast(UUID, principal.principal_id), path_id(task), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        return read(connection, readable_task(connection, user, task_id), now)

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection:
            return work(connection)

    return {"monitor": await asyncio.to_thread(run)}


def admitted(principal: Principal, changes: dict[str, Any]) -> None:
    """`403 forbidden` with the reason `paused_only` for a change of the hosted orchestrator's agent
    (`agents.scope.orchestrator_agent`) that sets anything but `paused`: it pauses and resumes a monitor (ADR-940
    section 7), while the interval and the bounds are a setting of persons (section 6)."""
    if orchestrator_agent(principal) and any(value is not None for name, value in changes.items() if name != "paused"):
        raise HubError("forbidden", detail={"reason": "paused_only"})


@router.put("/v1/tasks/{task}/monitor", auth="browser", right="wg:write")
async def put_task_monitor(
    context: Context, principal: CurrentPrincipal, task: str, body: MonitorChange
) -> dict[str, Any]:
    user, task_id, now = cast(UUID, principal.principal_id), path_id(task), context.clock()
    changes = body.model_dump()
    if all(value is None for value in changes.values()):
        raise HubError("request_invalid")
    admitted(principal, changes)

    def work(connection: Any) -> tuple[dict[str, Any], list[Notification], Effects]:
        row = task_for_write(connection, user, task_id)
        monitor = store.ensure(connection, row, now)
        if monitor is None or not modes.is_on(connection, task_id, store.MODE):
            raise HubError("conflict", detail={"reason": "monitor_off"})
        _monitor, notices = store.update(connection, row, monitor, changes, user=user, now=now)
        effects = Effects()
        for device in modes.devices_of(connection, task_id):
            effects.hint(device, "reconcile", {})
        return read(connection, row, now), notices, effects

    record, notices, effects = await _in_transaction(context, work)
    await _announce(context, notices, effects)
    return {"monitor": record}


@router.get("/v1/monitors", auth="browser", right="user", read_resource="monitors")
async def list_monitors(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection:
            rows = connection.execute(
                "SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason FROM hub.monitor m JOIN hub.task t"
                " ON t.id = m.task_id ORDER BY m.updated_at DESC, m.task_id DESC"
            ).fetchall()
            listed: list[dict[str, Any]] = []
            truncated = False
            for found in rows:
                task = TaskRow(*found)
                if not rights.can(connection, user, rights.TASK_READ, wg_id=task.wg_id):
                    continue
                if len(listed) == LIST_MAX:
                    truncated = True  # one more readable monitor than the list returns: the answer says it was cut
                    break
                listed.append(read(connection, task, now))
            return {"monitors": listed, "truncated": truncated}

    return await asyncio.to_thread(run)


def _device_task(connection: Any, context: HubContext, device: UUID, task_id: UUID) -> TaskRow:
    found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if found is None or not device_view(connection, device, context.config.platform_root_key).reads_wg(found[0]):
        raise HubError("not_found")
    return cast(TaskRow, lock_task(connection, task_id))


@router.put("/v1/device/tasks/{task}/monitor/runs/{run}", auth="device", right="device:wg", max_body=REPORT_BODY_MAX)
async def device_monitor_run(
    context: Context, principal: ActiveDevice, task: str, run: str, body: RunReport
) -> dict[str, Any]:
    device, task_id, run_id, now = device_id(principal), path_id(task), path_id(run), context.clock()
    report = checked(body)

    def work(connection: Any) -> tuple[UUID | None, list[Notification], Effects]:
        row = _device_task(connection, context, device, task_id)
        wake, notices = store.report(connection, row, device=device, run_id=run_id, body=report, now=now)
        effects = Effects()
        serving = None if wake is None else store.wake_device(connection, task_id)
        if serving is not None:
            effects.hint(serving, "reconcile", {})
        return wake, notices, effects

    wake, notices, effects = await _in_transaction(context, work)
    await _announce(context, notices, effects)
    return {"wake_id": None if wake is None else str(wake)}


@router.put("/v1/device/tasks/{task}/monitor/wakes/{wake}", auth="device", right="device:wg")
async def device_monitor_wake(
    context: Context, principal: ActiveDevice, task: str, wake: str, _body: Empty
) -> dict[str, Any]:
    device, task_id, wake_id, now = device_id(principal), path_id(task), path_id(wake), context.clock()

    def work(connection: Any) -> None:
        row = _device_task(connection, context, device, task_id)
        store.delivered(connection, row, wake_id, device, now)

    await _in_transaction(context, work)
    return {}
