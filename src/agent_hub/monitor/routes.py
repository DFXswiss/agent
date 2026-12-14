"""Routes of monitors (ADR-940 section 8; 03-api.md sections 4.15 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/tasks/{task}/monitor` | `task:read`: the task's monitor (`404` for a task that never had the mode) |
| `PUT /v1/tasks/{task}/monitor` | `wg:write`: pause, resume, interval, bounds (`409 conflict` `monitor_off`) (1) |
| `GET /v1/monitors` | `user`: the monitors of the tasks the user reads, newest change first, with their figures |
| `PUT /v1/device/tasks/{task}/monitor/runs/{run}` | `device:wg`: the report of a run ordered for the device |
| `PUT /v1/device/tasks/{task}/monitor/wakes/{wake}` | `device:wg`: the wake was delivered to the session |

(1) The hosted orchestrator's agent only pauses and resumes: any other field is `403 forbidden` with the reason
`paused_only` (`admitted`, ADR-940 section 7).

A person's read writes nothing: a task whose mode is on and that has no row yet is shown with the defaults
(`store.virtual`). A person's write takes the row (`store.ensure`) only while the monitor may run (`store.active`:
the mode on, the task not closed); otherwise it is `409 conflict` `monitor_off` and writes nothing. Every change is
audited (`monitor.update`, `monitor.state`, `monitor.wake`) and the notices it wrote go to the owner's browsers and
installed apps after the commit; a write that ordered something tells the devices concerned (`reconcile {}`).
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
from agent_hub.sessions import rows as task_rows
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


def _frame(effects: Effects, frame: dict[str, Any] | None) -> None:
    """The `task` frame of a changed monitor state (`store.changed_frame`) to the browsers of the org, after the
    commit."""
    if frame is not None:
        effects.org_frame(frame["org_id"], "task", frame)


def read(connection: Any, task: TaskRow, now: datetime) -> dict[str, Any]:
    """The task's monitor in the API form (module docstring); `404 not_found` for a task that never had the mode. Its
    state is `off` unless it may run (`store.active`: the mode on, the task not closed - the rule of
    `agent_hub.sessions.rows.MONITOR_STATE`)."""
    monitor = store.load(connection, task.id)
    if monitor is None and not modes.is_on(connection, task.id, store.MODE):
        raise HubError("not_found")
    on = store.active(connection, task)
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
        # a monitor that may not run (the mode off, the task closed) takes no change and no record
        if not store.active(connection, row):
            raise HubError("conflict", detail={"reason": store.MONITOR_OFF})
        monitor = store.ensure(connection, row, now)
        _monitor, notices = store.update(connection, row, monitor, changes, user=user, now=now)
        effects = Effects()
        _frame(effects, store.changed_frame(connection, row, monitor.state))
        for device in modes.devices_of(connection, task_id):
            effects.hint(device, "reconcile", {})
        return read(connection, row, now), notices, effects

    record, notices, effects = await _in_transaction(context, work)
    await _announce(context, notices, effects)
    return {"monitor": record}


MONITORS = f"hub.task t {task_rows.monitor_joins('t.id')} WHERE (mo.task_id IS NOT NULL OR tm.task_id IS NOT NULL)"
"""The tasks that have a monitor: a record, or the mode on without a record yet (`store.virtual`) - the tasks whose row
names a `monitor_state` (`agent_hub.sessions.rows.MONITOR_STATE`, the one derivation of the state)."""
LISTED_FROM = f"{MONITORS} AND t.wg_id = ANY(%s)"
"""The monitors of the tasks of the workgroups given as the parameter."""
LISTED_ORDER = "coalesce(mo.updated_at, tm.changed_at) DESC, t.id DESC"
"""The newest change first: a record's last change, else the time the mode was switched on."""


def listed(connection: Any, user: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/monitors`: the newest `LIST_MAX` monitors of the tasks the user reads, the `total` of
    those monitors, their number per state (`by_state`, the state of the task row's `monitor_state`) and `truncated`
    when the list leaves some out - all from the database at request time, with one readability rule for the items and
    the figures (`task:read` on the task's workgroup, asked once per workgroup). A task with the mode on and no record
    yet is listed with the defaults (`read`, `store.virtual`). The caller reads it in one `REPEATABLE READ` transaction,
    so the figures and the items come from one snapshot."""
    wgs = connection.execute(f"SELECT DISTINCT t.wg_id FROM {MONITORS} ORDER BY t.wg_id").fetchall()
    readable = [wg for (wg,) in wgs if rights.can(connection, user, rights.TASK_READ, wg_id=wg)]
    by_state = dict.fromkeys((store.RUNNING, store.DEGRADED, store.STALE, store.PAUSED, store.OFF), 0)
    for state, count in connection.execute(
        f"SELECT {task_rows.MONITOR_STATE}, count(*) FROM {LISTED_FROM} GROUP BY 1", (readable,)
    ).fetchall():
        by_state[state] += count
    rows = connection.execute(
        f"SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason FROM {LISTED_FROM}"
        f" ORDER BY {LISTED_ORDER} LIMIT %s",
        (readable, LIST_MAX),
    ).fetchall()
    monitors = [read(connection, TaskRow(*found), now) for found in rows]
    total = sum(by_state.values())
    return {"monitors": monitors, "total": total, "by_state": by_state, "truncated": total > len(monitors)}


@router.get("/v1/monitors", auth="browser", right="user", read_resource="monitors")
async def list_monitors(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()

    def run() -> dict[str, Any]:
        # one snapshot: the figures and the items see the same commits, so they never disagree in one answer
        with context.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return listed(connection, user, now)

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
        before = store.load(connection, task_id)
        wake, notices = store.report(connection, row, device=device, run_id=run_id, body=report, now=now)
        effects = Effects()
        # a run of the task exists (`report` refuses another), so its monitor record does too
        _frame(effects, store.changed_frame(connection, row, cast(store.Monitor, before).state))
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
