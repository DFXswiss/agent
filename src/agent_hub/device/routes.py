"""Routes of the device API (03-api.md section 6.1, without outbox, operations, credentials and requests).

| Route | Right | Module |
|---|---|---|
| `POST /v1/device/enroll` | proof of possession + invitation | `enroll` |
| `GET /v1/device/state` | `device:any` | `state` |
| `GET /v1/device/logs?org&after&limit`, `GET /v1/device/platform-log?after&limit` | `device` | `logs` |
| `GET/POST /v1/device/wraps` | `device` | `wraps` |
| `GET /v1/device/pull?cursor&kinds&limit&task&ref&heads` | `device:wg` / `device:org` | `pull` |
| `GET /v1/device/workgroups/{wg}/tasks?state&before&limit`, `GET /v1/device/tasks/{task}` | `device:wg` | `tasks` |
| `GET /v1/device/tasks/{task}/ci?before&limit` | `device:wg` | `ci` |

Query values follow `contracts/api/device-*.request.json`; anything else is `400 request_invalid` with the pointer of
the parameter. Reads run in one repeatable-read transaction in a worker thread (a consistent snapshot of log heads,
assignments and rows). After a committed change the route publishes through `agent_hub.stream.publish` only: an org
enrollment the frames of its log append (`agent_hub.orgs.routes.publish_append`, which also emits `log.appended` and
thereby the `reconcile` hints of `agent_hub.device.signals`), stored wraps the `wraps` frame/hint. Every GET is read-
logged by the pipeline (`read.device.*`).
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.auth.gate import verify_enrollment
from agent_hub.auth.keys import Principal, ed25519_verifier
from agent_hub.capacity import later, starts
from agent_hub.db.pool import left_unchanged, prepared_at_first_use
from agent_hub.device import ci, enroll, logs, pull, state, tasks, wraps
from agent_hub.device.access import device_view, device_view_read
from agent_hub.device.features import RENEWAL_HEADER, renewal_abilities
from agent_hub.device.keys import ACTIVE, PENDING, ActiveDevice, AnyDevice, device_id, key_id_of
from agent_hub.errors import HubError
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.jobs import wake
from agent_hub.ops import COLLECT_JOB
from agent_hub.orgs.routes import publish_append_async
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.device")
router = HubRouter()
SEQ_RE = re.compile(r"0|[1-9][0-9]{0,15}")
LOG_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}|1000")
LIST_LIMIT_RE = re.compile(r"[1-9][0-9]?|1[0-9]{2}|200")
EPOCH_RE = re.compile(r"[1-9][0-9]{0,9}")
UUID7_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
CURSOR_RE = re.compile(rf"({UUID7_RE.pattern}):({SEQ_RE.pattern})")
KINDS_RE = re.compile(r"[a-z_]+(\.[a-z_]+)?(,[a-z_]+(\.[a-z_]+)?){0,31}")
BEFORE_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")
HEADS_RE = re.compile(r"true")
KEY_SCOPES = frozenset({"org", "wg", "cred"})
MAX_CURSORS = 10000
MAX_EPOCH = 2**31 - 1


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _text(name: str, value: str | None, pattern: re.Pattern[str]) -> str | None:
    if value is not None and (len(value) > 1024 or pattern.fullmatch(value) is None):
        raise _invalid(name)
    return value


def _number(name: str, value: str | None, pattern: re.Pattern[str], default: int) -> int:
    found = _text(name, value, pattern)
    return default if found is None else int(found)


def _uuid(name: str, value: str | None) -> UUID | None:
    found = _text(name, value, UUID7_RE)
    return None if found is None else UUID(found)


def _path_id(value: str) -> UUID:
    """A path ID; anything but a UUIDv7 names nothing the device may read (`404 not_found`)."""
    if UUID7_RE.fullmatch(value) is None:
        raise HubError("not_found")
    return UUID(value)


SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
STATE_SNAPSHOT = f"{SNAPSHOT}; SET LOCAL jit = off; SET LOCAL plan_cache_mode = force_generic_plan"
"""The first command of the device state's transaction (`agent_hub.device.state`), one round trip for all settings, each
of which ends with the transaction:

- no compilation (`jit`): its reads name the rows they want by ID and take a few milliseconds, compiling one takes 80 to
  165 ms (`agent_hub.subscriptions.shared.released_in`, which so needs no savepoint and no setting of its own there);
- one plan per statement for all values (`plan_cache_mode`): by itself PostgreSQL plans the first five uses of a
  prepared statement for their values, a few that stay dearer in its estimate at every use, and planning these about
  sixty statements takes longer than running them. No statement of the state reads worse with it
  (`tests/platform/hub/device/test_state_plans.py`)."""


async def _read[T](context: HubContext, work: Callable[[Any], T], begin: str = SNAPSHOT) -> T:
    """`work(connection)` in a worker thread inside one repeatable-read transaction (`begin`)."""

    def run() -> T:
        with context.pool.connection() as connection:
            if begin != SNAPSHOT:
                with connection.transaction():
                    connection.execute(begin, prepare=False)  # two commands, which nothing prepares
                    return work(connection)
            # the `BEGIN` itself names the level (ADR-1191): no round trip of its own for it
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            try:
                with connection.transaction():
                    found = work(connection)
                left_unchanged(connection)
            finally:
                if not connection.closed:
                    connection.isolation_level = None
            return found

    return await asyncio.to_thread(run)


def _encoded(found: dict[str, Any]) -> bytes:
    """The body of the answer for `found`, as the framework's JSON response writes a value of plain JSON types: the
    state holds nothing else, and a value of another type raises here (`TypeError`) rather than be written in a form
    the device does not expect."""
    return json.dumps(found, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


async def _read_state(
    context: HubContext, device: UUID, kind: str | None, named: frozenset[str] | None = None
) -> bytes:
    """The state of an active device at the hub clock of now, in one transaction (`STATE_SNAPSHOT`), as the body of its
    answer. Its statements are prepared at their first use (`agent_hub.db.pool.prepared_at_first_use`): a connection
    without them - the pool opened it in place of a broken one, or a transaction or savepoint on it rolled back - plans
    them in the first request that reads the state on it, not in each of the first six (V1 of the hub call inventory,
    ADR-1191). The body is encoded here, in the worker thread of the read and once for every request that shares it
    (`_coalesced_state`): encoded per request on the event loop, the state of a device with a hundred sessions held up
    every other request of the hub. What a section has to store because of the read follows in a transaction of its own,
    before the answer; most reads have nothing of it. The answer does not depend on it: when it fails, the fault is
    logged, the device gets its state all the same, and the next read finds the same to store."""
    now = context.clock()
    after: list[state.After] = []

    def work(connection: Any) -> bytes:
        with prepared_at_first_use(connection):
            found = state.active_state(
                connection, device, context.config, now, device_kind=kind, named=named, after=after
            )
        return _encoded(found)

    def store(connection: Any) -> None:
        for write in after:
            write(connection)

    body = await _read(context, work, STATE_SNAPSHOT)
    if after:
        try:
            await _write(context, store)
        except Exception:
            LOG.error("what the state of device %s has to store was not stored", device, exc_info=True)
    return body


async def _write[T](context: HubContext, work: Callable[[Any], T]) -> T:
    """`work(connection)` in a worker thread inside one transaction."""

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


@router.post("/v1/device/enroll", auth="device_enroll", right="invite_proof")
async def post_enroll(request: Request, context: Context, body: enroll.EnrollRequest) -> dict[str, Any]:
    body.check_form()
    principal = Principal(
        kind="device",
        key_id=key_id_of(body.device_id),
        principal_id=UUID(body.device_id),
        actor_kind="device",
        attributes={"state": ACTIVE if body.kind == "org" else PENDING},
    )
    await verify_enrollment(request, context, ed25519_verifier(body.sig_public()), principal)
    now, root = context.clock(), context.config.platform_root_key
    handler = enroll.enroll_org if body.kind == "org" else enroll.enroll_platform
    enrolled = await _write(context, lambda connection: handler(connection, body, now=now, root_key=root))
    wake(COLLECT_JOB)  # the operations page lists the new device now (ADR-4753)
    if enrolled.append is not None:
        await publish_append_async(context, enrolled.append)
    return enrolled.answer


@dataclass
class _Batch:
    """The requests of one device that wait for the same next read of its state (`_StateFlight`)."""

    answer: asyncio.Future[bytes]
    origin: contextvars.Context
    """The context of the batch's first request: its read's statements count under that request (ADR-1191)."""


@dataclass
class _StateFlight:
    """The reads of one active device's state in this process (`_coalesced_state`): the batch being read and the batch
    that waits for the next read."""

    reading: bool = False
    waiting: _Batch | None = None
    task: asyncio.Task[None] | None = None
    """The running read, kept while it runs."""


_Key = tuple[int, UUID, frozenset[str] | None]
_FLIGHTS: dict[_Key, _StateFlight] = {}
"""The flights of this process by event loop, device and the abilities its requests name; an entry lives only while a
read of that device runs."""


async def _coalesced_state(
    context: HubContext, device: UUID, kind: str | None = None, named: frozenset[str] | None = None
) -> bytes:
    """The state of an active device, read for this request, as the body of its answer (ADR-1191, V1).

    A request that arrives while no read of the device runs starts one at once. A request that arrives while one runs
    waits for the next read, which starts as soon as the running one ends, in a new repeatable-read snapshot and with
    the hub clock of its start - after the arrival of every request it answers, as if they had waited for a worker
    thread; no answer is ever given from a read that started before the request arrived, and nothing is kept after the
    read. Only requests of the same device of this process and event loop share a read: each was authenticated and
    checked by the pipeline (signature, nonce, the right `device:any`, the device's active state) and is read-logged on
    its own; the state depends on nothing but the device, the abilities the request names (`named`: requests that name
    others share no read), the hub's configuration and the clock. The requests of a batch get the same body, encoded
    once by the read (`_read_state`) and never changed: no request copies or encodes the state on the event loop. A
    request that is cancelled leaves the read for the others; a read that fails fails the requests of its batch alike.
    `kind` is the device's kind its key names (`keys.resolve_device`), the same for every request of the device."""
    loop = asyncio.get_running_loop()
    key = (id(loop), device, named)
    flight = _FLIGHTS.setdefault(key, _StateFlight())
    batch = flight.waiting
    if batch is None:
        batch = _Batch(loop.create_future(), contextvars.copy_context())
        batch.answer.add_done_callback(_consume)
        flight.waiting = batch
    if not flight.reading:
        _start(context, key, flight, kind)
    return await asyncio.shield(batch.answer)


def _consume(answer: asyncio.Future[bytes]) -> None:
    """Retrieve a batch's outcome, so a failure whose requests were all cancelled is not reported as never retrieved."""
    if not answer.cancelled():
        answer.exception()


def _start(context: HubContext, key: _Key, flight: _StateFlight, kind: str | None = None) -> None:
    """Read the waiting batch of the flight now, in the context of its first request."""
    batch = flight.waiting
    if batch is None:
        del _FLIGHTS[key]
        return
    flight.waiting, flight.reading = None, True

    async def read() -> None:
        try:
            found = await _read_state(context, key[1], kind, key[2])
        except Exception as error:  # every failure reaches the requests of the batch alike
            batch.answer.set_exception(error)
        except BaseException:  # the read was cancelled (the hub stops): its requests end cancelled too
            batch.answer.cancel()
            raise
        else:
            batch.answer.set_result(found)
        finally:
            # only this read completes the batch's answer, and every request waits through `asyncio.shield`
            flight.reading, flight.task = False, None
            _start(context, key, flight, kind)

    flight.task = asyncio.get_running_loop().create_task(read(), context=batch.origin)


@router.get("/v1/device/state", auth="device", right="device:any", read_resource="device.state")
async def get_state(request: Request, context: Context, principal: AnyDevice) -> Response:
    if principal.attributes.get("state") != ACTIVE:
        return Response(content=_encoded(state.pending_state(context.clock())), media_type="application/json")
    kind = principal.attributes.get("kind")  # read with the key: no further statement (`keys.resolve_device`)
    named = renewal_abilities(request.headers.get(RENEWAL_HEADER))
    body = await _coalesced_state(context, device_id(principal), kind, named)
    return Response(content=body, media_type="application/json")


@router.get("/v1/device/logs", auth="device", right="device", read_resource="device.logs")
async def get_logs(
    context: Context,
    principal: ActiveDevice,
    org: str | None = None,
    after: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    org_id = _uuid("org", org)
    if org_id is None:
        raise _invalid("org")
    start = _number("after", after, SEQ_RE, -1)
    size = _number("limit", limit, LOG_LIMIT_RE, logs.PAGE_DEFAULT)
    device = device_id(principal)
    root = context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        return logs.org_log_page(connection, device_view(connection, device, root), org_id, start, size)

    return await _read(context, work)


@router.get("/v1/device/platform-log", auth="device", right="device", read_resource="device.platform_log")
async def get_platform_log(
    context: Context, principal: ActiveDevice, after: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    start = _number("after", after, SEQ_RE, -1)
    size = _number("limit", limit, LOG_LIMIT_RE, logs.PAGE_DEFAULT)
    return await _read(context, lambda connection: logs.platform_log_page(connection, start, size))


@router.get("/v1/device/wraps", auth="device", right="device", read_resource="device.wraps")
async def get_wraps(
    context: Context,
    principal: ActiveDevice,
    scope: str | None = None,
    scope_id: str | None = None,
    epoch: str | None = None,
) -> dict[str, Any]:
    if scope is not None and scope not in KEY_SCOPES:
        raise _invalid("scope")
    scope_uuid = _uuid("scope_id", scope_id)
    number = None if epoch is None else _number("epoch", epoch, EPOCH_RE, 0)
    if number is not None and number > MAX_EPOCH:
        raise _invalid("epoch")
    device = device_id(principal)
    found = await _read(
        context,
        lambda connection: wraps.list_wraps(
            connection,
            device,
            scope=scope,
            scope_id=None if scope_uuid is None else str(scope_uuid),
            epoch=number,
        ),
    )
    return {"wraps": found}


class WrapsRequest(BaseModel):
    """Body of `POST /v1/device/wraps`; every wrap is checked by the wrap rules (W3)."""

    model_config = ConfigDict(extra="forbid")
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


@router.post("/v1/device/wraps", auth="device", right="device")
async def post_wraps(context: Context, principal: ActiveDevice, body: WrapsRequest) -> dict[str, Any]:
    device = device_id(principal)
    now, root = context.clock(), context.config.platform_root_key
    stored, kinds = await _write(
        context, lambda connection: wraps.store(connection, device, body.wraps, now=now, root_key=root)
    )
    wraps.publish_wraps(stored, kinds)
    return {"stored": stored.stored, "ignored": stored.ignored}


def _cursors(values: list[str]) -> list[pull.Cursor]:
    if len(values) > MAX_CURSORS:
        raise _invalid("cursor")
    found: list[pull.Cursor] = []
    seen: set[str] = set()
    for value in values:
        match = CURSOR_RE.fullmatch(value)
        if match is None or match.group(1) in seen:
            raise _invalid("cursor")
        seen.add(match.group(1))
        found.append(pull.Cursor(UUID(match.group(1)), int(match.group(2))))
    return found


@router.get(
    "/v1/device/pull",
    auth="device",
    right=("device:wg", "device:org"),
    read_resource="device.pull",
    read_cursor=("cursor", "kinds", "limit", "ref", "heads"),
)
async def get_pull(
    context: Context,
    principal: ActiveDevice,
    *,
    cursor: Annotated[list[str] | None, Query()] = None,
    kinds: str | None = None,
    limit: str | None = None,
    task: str | None = None,
    ref: str | None = None,
    heads: str | None = None,
) -> dict[str, Any]:
    cursors = _cursors(cursor or [])
    selected = _text("kinds", kinds, KINDS_RE)
    size = _number("limit", limit, LOG_LIMIT_RE, pull.PAGE_DEFAULT)
    task_id, ref_id = _uuid("task", task), _uuid("ref", ref)
    with_heads = _text("heads", heads, HEADS_RE) is not None
    device = device_id(principal)
    root = context.config.platform_root_key
    names = None if selected is None else selected.split(",")

    def work(connection: Any) -> pull.PullPage:
        view = device_view_read(connection, device, root)
        return pull.pull_page(
            connection,
            view,
            cursors,
            kinds=names,
            limit=size,
            task=task_id,
            ref=None if ref_id is None else str(ref_id),
            heads=with_heads,
        )

    page = await _read(context, work)
    narrowed = task_id is not None or ref_id is not None
    if cursors and names is None and not narrowed:  # an older runner's form; the record is kept, nothing decides by it
        await _write(context, lambda connection: pull.record_drained(connection, device, page.drained))
    return page.answer


@router.get(
    "/v1/device/workgroups/{wg}/tasks", auth="device", right="device:wg", read_resource="device.workgroup.tasks"
)
async def get_workgroup_tasks(
    context: Context,
    principal: ActiveDevice,
    *,
    wg: str,
    state: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    wg_id = _path_id(wg)
    if state is not None and state not in tasks.TASK_STATES:
        raise _invalid("state")
    cursor = _text("before", before, BEFORE_RE)
    size = _number("limit", limit, LIST_LIMIT_RE, tasks.LIST_DEFAULT)
    device = device_id(principal)
    root = context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        view = device_view(connection, device, root)
        return tasks.list_tasks(connection, view, wg_id, state=state, before=cursor, limit=size)

    return await _read(context, work)


@router.get("/v1/device/tasks/{task}", auth="device", right="device:wg", read_resource="device.task")
async def get_task(context: Context, principal: ActiveDevice, task: str) -> Response:
    task_id = _path_id(task)
    device = device_id(principal)
    root = context.config.platform_root_key

    def work(connection: Any) -> bytes:
        return tasks.get_task(connection, device_view(connection, device, root), task_id)

    return Response(content=await _read(context, work), media_type="application/json")


@router.get("/v1/device/tasks/{task}/ci", auth="device", right="device:wg", read_resource="device.task.ci")
async def get_task_ci(
    context: Context,
    principal: ActiveDevice,
    task: str,
    *,
    before: str | None = None,
    ref: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    task_id = _path_id(task)
    below = _text("before", before, SEQ_RE)
    run = _uuid("ref", ref)
    size = _number("limit", limit, LIST_LIMIT_RE, ci.PAGE_DEFAULT)
    device = device_id(principal)
    root = context.config.platform_root_key

    def work(connection: Any) -> dict[str, Any]:
        view = device_view(connection, device, root)
        older = None if below is None else int(below)
        return ci.task_checks(connection, view, task_id, before=older, limit=size, run=run)

    return await _read(context, work)


@router.post("/v1/device/work-start", auth="device", right="device")
async def work_start(context: Context, principal: ActiveDevice, body: starts.Request) -> dict[str, Any]:
    """Collect, relinquish or cancel a work VM start reservation. A start that is to be judged waits: its judgement
    follows right after this answer (`agent_hub.capacity.later`)."""
    effects = Effects()
    device = device_id(principal)
    result = await _write(
        context,
        lambda db: starts.dispatch(
            db,
            device,
            body,
            context.clock(),
            context.config.device_online_seconds,
            effects=effects,
            switches=context.config.features,
        ),
    )
    effects.flush()
    later.after(context, device, body, result)
    return result
