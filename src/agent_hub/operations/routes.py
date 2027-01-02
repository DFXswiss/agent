"""Routes of the operations area (03-api.md sections 4.7 and 8.3).

| Route | Right | Module |
|---|---|---|
| `POST /v1/device/operations` | `device:session` | `register` |
| `POST /v1/device/operations/answer` | `device` | `later` |
| `GET /v1/tasks/{task}/operations?before&limit` | `task:read` | `read` |
| `GET /v1/operations/{id}` | `task:read` | `read` |

The registration runs in one transaction in a worker thread, once it is its turn (`agent_hub.audit.turns`: until then it
holds neither a thread nor a connection; run once more when PostgreSQL aborts it as a deadlock
victim, like the outbox push, and once more when another call stored its params event since the checks, in either order;
for a `task.capture`, which may capture a task, a second deadlock or a serialization failure is
`409 conflict` with `detail.reason` `hierarchy`, `agent_hub.workitems.store.concurrent`); a verdict that waits for an
observation of the hub is `503 unavailable`, and when it first came is kept after the rollback
(`agent_hub.records.awaited.keep`, one insert by key); its frames, hints and signals
go out after the commit through `agent_hub.stream.publish` and `agent_hub.signals`, and the ticket of the Git mirror is
signed then as well (`agent_hub.gitmirror.grant`, ADR-4717). The reads answer `404 not_found` for
unknown, malformed and foreign IDs alike and are read-logged by the pipeline (`read.task.operations`, `read.operation`).
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import turns
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.db import snapshot
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.gitmirror import grant
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.merging import requests as merge_requests
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.operations import copies, later, read
from agent_hub.operations.register import Outcome, RegistrationRequest, register
from agent_hub.operations.types import TASK_CAPTURE
from agent_hub.orgs import rights
from agent_hub.records import awaited
from agent_hub.workgroups.routes import path_id
from agent_hub.workitems import store as trees

router = HubRouter()


@router.post("/v1/device/operations", auth="device", right="device:session")
async def post_operation(context: Context, principal: ActiveDevice, body: RegistrationRequest) -> dict[str, Any]:
    device = device_id(principal)
    now, root = context.clock(), context.config.platform_root_key

    def attempt() -> Outcome:
        with context.pool.connection() as connection, turns.next_writer(), connection.transaction():
            return register(
                connection,
                device,
                body,
                now=now,
                root_key=root,
                subagent_limits=context.config.subagent_limits,
                online_seconds=context.config.device_online_seconds,
                switches=context.config.features,
                origin=context.config.public.origin,
            )

    # the registration of a type that may capture a task (ADR-906 section 3, WM-05): a deadlock after the one retry, or
    # a serialization failure, is `409 conflict` (`hierarchy`) like every other inserter of a task
    guard = trees.concurrent if body.type == TASK_CAPTURE else nullcontext

    def run() -> Outcome:
        deadlocked = overtaken = False
        while True:
            try:
                with guard() if deadlocked else nullcontext():
                    return attempt()
            except psycopg.errors.DeadlockDetected:
                if deadlocked:
                    raise
                deadlocked = True
            except psycopg.errors.UniqueViolation as error:
                if overtaken or error.diag.table_name != "event":
                    raise
                # another call stored the same params event since the checks: the next run finds it (E9)
                overtaken = True
            except psycopg.errors.SerializationFailure:
                with guard():
                    raise
            except awaited.Waits as waits:
                # nothing of the registration stays: when the verdict first came is kept in a transaction of its own
                with context.pool.connection() as connection, connection.transaction():
                    awaited.keep(connection, waits.waiting)
                raise

    async def registered() -> dict[str, Any]:
        # it takes the audit lock: no thread and no connection before its turn
        outcome = await turns.REGISTRATIONS.run(run)

        def committed() -> None:
            # ADR-4717: the ticket of the Git mirror, one signature without a statement, a connection or a lock
            ticket = grant.answer(
                context.config.git_mirror,
                context.signer,
                body.git_mirror,
                outcome.body,
                device=device,
                kind=principal.attributes.get("kind"),
                operation=body.operation_id,
                now=context.clock(),  # the ticket's time runs from here, however long the registration waited
            )
            outcome.body.update(ticket)
            outcome.effects.flush()
            for ended in outcome.ended_merges:  # the coordinator's next step; a failed note is only logged
                merge_requests.note_ended(context.pool, ended)

        await asyncio.to_thread(committed)
        await publish_rows_async(context, outcome.notices)  # a milestone's transition (ADR-1049 section 8)
        return outcome.body

    # a request that is cancelled leaves the registration running: its frames and notices go out all the same, and the
    # runner's repeat joins it
    return await copies.joined(device, body, registered)


class AnswerRequest(Strict):
    """Body of `POST /v1/device/operations/answer` (`contracts/api/device-operations-answer.request.json`)."""

    operation_id: Uuid7


@router.post("/v1/device/operations/answer", auth="device", right="device")
async def post_operation_answer(context: Context, principal: ActiveDevice, body: AnswerRequest) -> dict[str, Any]:
    return await later.ask(device_id(principal), str(body.operation_id))


def _task_wg(connection: Any, user: UUID, query: str, key: UUID) -> None:
    """`task:read` on the workgroup of the task/operation found by `query` (`404 not_found` otherwise)."""
    found = connection.execute(query, (key,)).fetchone()
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.TASK_READ, wg_id=found[0])


def _list(context: HubContext, user: UUID, task: UUID, before: str | None, limit: int) -> dict[str, Any]:
    # one snapshot for the page and its total
    def work(connection: Any) -> dict[str, Any]:
        _task_wg(connection, user, "SELECT wg_id FROM hub.task WHERE id = %s", task)
        return read.list_operations(connection, task, before=before, limit=limit)

    return snapshot.read(context.pool, work)


@router.get("/v1/tasks/{task}/operations", auth="browser", right="task:read", read_resource="task.operations")
async def list_operations(
    context: Context, principal: CurrentPrincipal, task: str, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    count = parse_count(limit, read.LIST_DEFAULT, 1, read.LIST_MAX)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_list, context, user, path_id(task), before, count)


def _get(context: HubContext, user: UUID, operation: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        _task_wg(connection, user, "SELECT wg_id FROM hub.operation WHERE id = %s", operation)
        return read.get_operation(connection, operation)


@router.get("/v1/operations/{id}", auth="browser", right="task:read", read_resource="operation")
async def get_operation(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get, context, user, path_id(id))
