"""The answer of `get_operation` that only the hub can give (ADR-4685): the hub wakes the newest main session of a task
for the end of a step, whichever session and device asked for it, and it ends a step nobody reports.

- `answer(...)`: an operation of the session's own task as the hub registered it. Its result is the signed
  `operation.result` event of the device that ran it (`results.registered_outcome`), in the form the hub stores
  (`contentfree.answer`: content left out is marked). An end the hub set itself has no such event: it is answered with
  the hub's error code. A failure whose event is named but cannot be read, or is no longer stored (ADR-3022), is
  answered with that code as well and says that its details are missing (`NO_DETAILS`). `expired` is answered `failed`, as this device answers its own (`pipeline`). A duplicate did
  nothing and has no result of its own, now or later: it is refused with that reason (`DUPLICATE`), since the hub's
  answer does not name its original.
- `ended(...)`: the same for an operation this device still holds as running, None while the hub does not know its end
  either or cannot be asked. The hub alone knows when it ends an operation, so it is asked every time and this device
  keeps no bound of its own (ADR-820). What the hub decided at the registration (a duplicate, a refusal) reaches this
  device by itself, with more than the hub's list tells: it is no end here.
"""

from __future__ import annotations

from typing import Any

from agent_runner.operations import contentfree, records, results
from agent_runner.operations.pipeline import clean_error
from agent_runner.queries import common, device_api
from agent_runner.queries.rights import ReadRefused
from agent_runner.subagents.extensions import QueryCall

RUNNING = frozenset({"received", "accepted", "executing"})
UNREPORTED = (
    "The platform ended this operation because nobody reported its end in time. What it did is unknown: check before"
    " you ask for it again."
)
UNREADABLE = ReadRefused(
    "unavailable",
    "The operation ended on another device, and its result cannot be read here: either it has not arrived yet, or it is"
    " a read older than 14 days, whose result the platform no longer keeps.",
)
NO_DETAILS = (
    "The operation ended on another device, and the details of its error cannot be read here: either they have not"
    " arrived yet, or it is a read older than 14 days, whose details the platform no longer keeps."
)
DUPLICATE = ReadRefused(
    "not_found",
    "This operation repeated an earlier one, so it did nothing and never has a result of its own. Read the earlier"
    " operation of the same type instead; get_task lists the operations of this task.",
)


async def answer(call: QueryCall, wg_id: str, operation_id: str) -> tuple[dict[str, Any], str] | None:
    """`(answer, operation type)` of an operation of the session's task as the hub registered it; None when the hub
    knows no such operation of the task."""
    context, task_id = call.context, call.session.task_id
    found = await device_api.registered(context, task_id, wg_id, operation_id)
    if found is None:
        return None
    if found.state in RUNNING:
        return {"operation_id": operation_id, "status": "pending"}, found.type
    if found.state == "duplicate":
        raise DUPLICATE
    async with common.store(context) as (_conn, key):
        storage_key = key
    outcome = await results.registered_outcome(
        context, context.pool, found, task_id=task_id, wg_id=wg_id, storage_key=storage_key
    )
    if outcome is not None and outcome.status == "succeeded" and found.state == "succeeded":
        result = contentfree.answer(found.type, records.stripped(outcome.result or {}))
        return {"operation_id": operation_id, "status": "succeeded", "result": result}, found.type
    if found.state == "succeeded":
        raise UNREADABLE
    error = None if outcome is None else outcome.error
    if error is None:
        error = {"code": found.error_code}
        if found.state == "expired":
            error["message"] = UNREPORTED
        elif found.result_event_id is not None:
            error["message"] = NO_DETAILS
    status = found.state if found.state in ("rejected", "denied") else "failed"
    refused = status != "failed"
    return {"operation_id": operation_id, "status": status, "error": clean_error(error, refused=refused)}, found.type


async def ended(call: QueryCall, op: records.Operation) -> dict[str, Any] | None:
    """The end the hub knows of an operation this device still holds as running (module docstring)."""
    try:
        found = await answer(call, op.wg_id, op.id)
    except ReadRefused:
        return None
    return found[0] if found is not None and found[0]["status"] in ("succeeded", "failed") else None
