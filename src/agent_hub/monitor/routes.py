"""Routes of monitors (ADR-940 section 8; 03-api.md sections 4.15 and 6.1).

| Route | Right |
|---|---|
| `GET /v1/tasks/{task}/monitor` | `task:read`: the task's monitor (`404` for a task that never had the mode) |
| `PUT /v1/tasks/{task}/monitor` | `wg:write`: pause, resume, interval, bounds (`409 conflict` `monitor_off`) (1) |
| `GET /v1/monitors` | `user`: the monitors of the tasks the user reads, newest change first, by page, with figures |
| `PUT /v1/device/tasks/{task}/monitor/runs/{run}` | `device:wg`: the report of a run ordered for the device |
| `PUT /v1/device/tasks/{task}/monitor/wakes/{wake}` | `device:wg`: the wake was delivered to the session |

(1) The hosted orchestrator's agent sets every field for its user, as the user does (ADR-1528, replacing the limit
of ADR-940 section 7 to pause and resume).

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

import psycopg
from pydantic import Field, StrictBool, StrictInt

from agent_hub.auth.fields import B64u32, Empty, Strict, b64u_text, decode
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import paging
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


@router.put("/v1/tasks/{task}/monitor", auth="browser", right="wg:write")
async def put_task_monitor(
    context: Context, principal: CurrentPrincipal, task: str, body: MonitorChange
) -> dict[str, Any]:
    user, task_id, now = cast(UUID, principal.principal_id), path_id(task), context.clock()
    changes = body.model_dump()
    if all(value is None for value in changes.values()):
        raise HubError("request_invalid")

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


SWITCHED_ON = (
    "hub.task_mode tm CROSS JOIN LATERAL"
    " (SELECT k.wg_id, k.state FROM hub.task k WHERE k.id = tm.task_id OFFSET 0) AS t"
    " WHERE tm.mode = 'monitor' AND tm.state = 'on'"
)
"""The tasks whose mode `monitor` is on (the index `task_mode_monitor`), closed ones included. `OFFSET 0` keeps the
planner from reading every task instead of the few it needs by their primary key."""
ON_SQL = (
    "WITH live AS MATERIALIZED (SELECT tm.task_id, tm.changed_at, t.wg_id, t.state = 'closed' AS closed"
    f" FROM {SWITCHED_ON}),"
    " mine AS MATERIALIZED (SELECT live.task_id, live.changed_at, live.closed, mo.task_id IS NOT NULL AS recorded,"
    " mo.state, mo.updated_at FROM live LEFT JOIN LATERAL (SELECT m.task_id, m.state, m.updated_at FROM hub.monitor m"
    " WHERE m.task_id = live.task_id OFFSET 0) AS mo ON true WHERE live.wg_id IN (SELECT unnest(%(wgs)s::uuid[])))"
)
"""`live`: every switched-on monitor; `mine`: those of the readable workgroups, with their record while one is written
(`recorded`). Both are read once for the figures and the page together, so no record asks for its mode on its own. The
workgroups are a subquery, which PostgreSQL hashes: `= ANY` of the parameter compares each row with the whole array in
the plan of a prepared statement (37 ms instead of 9 for the figures at 2,000 workgroups,
`docs/platform/hub-call-inventory/V-PR2834.md`)."""
MAY_NOT_RUN = "mo.task_id NOT IN (SELECT l.task_id FROM live l WHERE NOT l.closed)"
"""SQL over a record `mo`: its monitor may not run (not `store.ACTIVE`), so it is `off`."""
STATE = "coalesce(mine.state, 'running')"
"""The state of a monitor of `mine` that may run (`agent_hub.sessions.rows.MONITOR_STATE`)."""
HOLDS_SQL = (
    "(SELECT true FROM hub.monitor mo WHERE mo.wg_id = r.wg_id LIMIT 1) IS NOT NULL"
    f" OR r.wg_id IN (SELECT t.wg_id FROM {SWITCHED_ON})"
)
"""The released workgroup `r` holds a monitor (`rights.readable_holding`: a release without one is not read, so no first
access is recorded for it). A subquery with `LIMIT`, as the access in `rights._holding`: PostgreSQL may answer an
`EXISTS` by hashing every monitor of the platform."""
COUNTS_SQL = (
    f"SELECT c.state, least(count(*), %(bound)s) AS number FROM (SELECT {STATE} AS state FROM mine"
    " WHERE NOT mine.closed) AS c GROUP BY c.state"
    " UNION ALL SELECT 'off', count(*) FROM (SELECT 1 FROM ("
    f"(SELECT 1 FROM hub.monitor mo WHERE mo.wg_id = ANY(%(wgs)s::uuid[]) AND {MAY_NOT_RUN} LIMIT %(bound)s)"
    " UNION ALL (SELECT 1 FROM mine WHERE mine.closed AND NOT mine.recorded LIMIT %(bound)s)"
    ") AS o LIMIT %(bound)s) AS c"
)
"""The monitors per state, each state at most `%(bound)s`. Those that may run are grouped before the bound, so a state
with many monitors never hides one with few; they are the rows of `mine`, which the statement reads anyway.
Those that are `off` - a record whose mode is off or whose task is closed, and a closed task without a record - are read
only up to the bound: every monitor that ever ran may be among them."""
STATES = (store.RUNNING, store.DEGRADED, store.STALE, store.PAUSED, store.OFF)
TOTAL_MAX = 1000
"""How many monitors each figure names, the total and every state on its own: `TOTAL_MAX` + 1 says "more than
`TOTAL_MAX`" (ADR-1191, `COUNTS_SQL`)."""


def list_sql(state: str | None, *, later: bool) -> str:
    """The statement of the figures (`COUNTS_SQL`: the states and their numbers, two arrays) and of one page of the
    monitors of the workgroups `%(wgs)s`, the newest change first (a record's last change, else the time the mode was
    switched on): its time, the task (`TaskRow`) and whether it may run; `later`: only what follows the cursor
    `(%(at)s, %(id)s)`. Every row of the page carries the figures; an empty page is one row without a task.

    Without a state, and for `off`, the records come from the ranges of the index `monitor_wg`, one per workgroup.
    Only a workgroup whose newest record is among the newest `%(limit)s` of these can hold a record of the page, so
    every workgroup gives one record and at most `%(limit)s` of them give a page each. The tasks without a record come
    from `mine`. A state of a monitor that may run is looked for in `mine` alone, never among the records of all
    monitors that ever ran."""

    def after(at: str, task: str) -> str:
        return f" AND ({at}, {task}) < (%(at)s, %(id)s)" if later else ""

    if state is None or state == store.OFF:
        ended, closed = ("", "") if state is None else (f" AND {MAY_NOT_RUN}", " AND mine.closed")

        def newest(wg: str, limit: str) -> str:
            return (
                f"(SELECT mo.task_id, mo.updated_at AS at FROM hub.monitor mo WHERE mo.wg_id = {wg}{ended}"
                f"{after('mo.updated_at', 'mo.task_id')} ORDER BY mo.updated_at DESC, mo.task_id DESC LIMIT {limit})"
            )

        page = (
            "(SELECT r.task_id, r.at FROM (SELECT w.id FROM unnest(%(wgs)s::uuid[]) AS w(id)"
            f" CROSS JOIN LATERAL {newest('w.id', '1')} AS f ORDER BY f.at DESC, f.task_id DESC LIMIT %(limit)s) AS n"
            f" CROSS JOIN LATERAL {newest('n.id', '%(limit)s')} AS r)"
            f" UNION ALL (SELECT mine.task_id, mine.changed_at AS at FROM mine WHERE NOT mine.recorded{closed}"
            f"{after('mine.changed_at', 'mine.task_id')}"
            " ORDER BY mine.changed_at DESC, mine.task_id DESC LIMIT %(limit)s)"
        )
    else:
        changed = "coalesce(mine.updated_at, mine.changed_at)"
        page = (
            f"SELECT mine.task_id, {changed} AS at FROM mine WHERE NOT mine.closed"
            f" AND {STATE} = %(state)s{after(changed, 'mine.task_id')}"
        )
    return (
        f"{ON_SQL} SELECT f.states, f.numbers, q.* FROM"
        f" (SELECT array_agg(n.state) AS states, array_agg(n.number) AS numbers FROM ({COUNTS_SQL}) AS n) AS f"
        " LEFT JOIN (SELECT p.at, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason,"
        f" ({store.ACTIVE}) AS active"
        f" FROM (SELECT x.task_id, x.at FROM ({page}) AS x ORDER BY x.at DESC, x.task_id DESC LIMIT %(limit)s) AS p"
        " JOIN hub.task t ON t.id = p.task_id) AS q ON true ORDER BY q.at DESC, q.id DESC"
    )


def listed(connection: Any, user: UUID, now: datetime, window: paging.Window, state: str | None) -> dict[str, Any]:
    """The answer of `GET /v1/monitors`: the monitors of the tasks the user reads, the newest change first - the newest
    `LIST_MAX`, or the page of `window` with its `next_before` -, only those of `state` when it is named; their `total`
    under the same filter, the number per state without it (`by_state`, the state of the task row's `monitor_state`),
    the total and each state counted up to `TOTAL_MAX` + 1, and `truncated` when more follow - all from the database at
    request time, with one readability rule for the items and the figures (`task:read` on the task's workgroup,
    `rights.readable_holding`). A task with the mode on and no record yet is listed with the defaults (`read`,
    `store.virtual`). The number of statements grows neither with the list nor with the workgroups the user reads,
    their own or released ones; one more records the first accesses of a support person together. The caller
    reads it in one `REPEATABLE READ` transaction, so the figures and the items come from one snapshot. It runs without
    JIT: compiling costs more than these reads take (`agent_hub.monitoring.capacity._no_jit`)."""
    connection.execute("SET LOCAL jit = off")
    values: dict[str, Any] = {"wgs": rights.readable_holding(connection, user, HOLDS_SQL)}
    values |= {"limit": window.limit + 1, "state": state, "bound": TOTAL_MAX + 1}
    if window.before is not None:
        values |= {"at": window.before[0], "id": window.before[1]}
    found = connection.execute(list_sql(state, later=window.before is not None), values).fetchall()
    by_state = dict.fromkeys(STATES, 0)
    for name, number in zip(*found[0][:2], strict=True):
        by_state[name] += number
    rows, more = paging.cut([row[2:] for row in found if row[2] is not None], window.limit)
    records = store.load_all(connection, [row[1] for row in rows])
    monitors = [(records.get(row[1]) or store.virtual(TaskRow(*row[1:7]), now), row[7]) for row in rows]
    answer: dict[str, Any] = {
        "monitors": store.as_jsons(connection, monitors, now=now),
        "total": min(sum(by_state.values()), TOTAL_MAX + 1) if state is None else by_state[state],
        "by_state": by_state,
    }
    if window.paged:
        answer |= window.extra((rows[-1][0], str(rows[-1][1])) if more else None)
    return {**answer, "truncated": more}


@router.get("/v1/monitors", auth="browser", right="user", read_resource="monitors")
async def list_monitors(
    context: Context,
    principal: CurrentPrincipal,
    state: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()
    if state is not None and state not in STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    window = paging.bounded_window(before, limit, LIST_MAX, UUID, most=LIST_MAX)

    def run() -> dict[str, Any]:
        # one snapshot: the figures and the items see the same commits, so they never disagree in one answer
        with context.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return listed(connection, user, now, window, state)

    def settled() -> dict[str, Any]:
        try:
            return run()
        except psycopg.errors.SerializationFailure:
            # another call recorded the first access of the same support person meanwhile: a new snapshot sees it
            return run()

    return await asyncio.to_thread(settled)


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
