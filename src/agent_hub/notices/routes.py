"""Routes of the hub's notices to sessions (ADR-1316 P4; `agent_hub.notices`, 03-api.md section 6.1):

| Route | Right and purpose |
|---|---|
| `GET /v1/device/notices` | `device:any`: the open notices the device is to hand to sessions it runs |
| `POST /v1/device/notices/{id}` | `device:any`: the device's outcome of one of them |

Each kind of `KINDS` lists its notices and takes its outcomes in its own module. A notice of another device, an
unknown one or one of an unknown kind is `404 not_found`; the reads are audited `read.device.notices`. A device whose
runner is below the minimum runner version (KONZEPT E-89, `agent_hub.device.runner_version`) is listed no notice - new
work - while its outcome of a notice handed before is still taken.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.device import runner_version
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import busy
from agent_hub.features import COORDINATOR_CHECK_TRIAGE, FINDING_CLASSES, RECORDS_DECIDE, WORK_THROUGH, Switches
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.monitorops.notices import LIST_MAX
from agent_hub.records import outside, outside_read
from agent_hub.workgroups.routes import path_id

from . import coordinator, early_stop, model_wake, monitor, moved_target, note, pull, repair, row_repair, supervision

router = HubRouter()
NOTICE_HINT = "notice_now"
"""The content-free hint to the device that is to hand a notice now (`03-api.md` section 6.2)."""
KINDS = (monitor.KIND, coordinator.KIND, pull.KIND, supervision.KIND, moved_target.KIND, early_stop.KIND, note.KIND)
OUTCOMES = ("delivered", "held", "refused")


def _note(connection: Any, device: UUID, key: UUID, outcome: str, **named: Any) -> dict[str, Any]:
    """The outcome of a notice of the kind `note`: an order of the repair of a red branch or of a row of a list, or
    notes of other tasks. Only an order of the calling device is taken as one, so the answer for an order of another
    device is the one for an ID nobody has."""
    if repair.takes(connection, device, key):
        return repair.outcome(connection, device, key, outcome, **named)
    if row_repair.takes(connection, device, key):
        return row_repair.outcome(connection, device, key, outcome, session=named["session"], covers=named["covers"])
    return note.outcome(connection, device, key, outcome, **named)


OUTCOMES_OF: dict[str, Callable[..., dict[str, Any]]] = {
    monitor.KIND: monitor.outcome,
    coordinator.KIND: coordinator.outcome,
    pull.KIND: pull.outcome,
    supervision.KIND: supervision.outcome,
    moved_target.KIND: moved_target.outcome,
    early_stop.KIND: early_stop.outcome,
    note.KIND: _note,
}
"""The function of each kind that takes the device's outcome of one of its notices."""
CODE_MAX = 64


class OutcomeBody(Strict):
    """Body of `POST /v1/device/notices/{id}`: the kind, the outcome, the session the prompt went to, the stored notices
    it carried (the listed `covers`) and the guest's code of a refusal."""

    kind: Literal["monitor", "coordinator", "pull", "supervision", "moved_target", "early_stop", "note"]
    outcome: Literal["delivered", "held", "refused"]
    session_id: Uuid7
    covers: Annotated[list[Uuid7], Field(min_length=1, max_length=LIST_MAX)]
    code: Annotated[str | None, Field(default=None, min_length=1, max_length=CODE_MAX, pattern=r"^[a-z0-9_]+$")]


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T], *, read: bool = False) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            if read:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return work(connection)

    return await asyncio.to_thread(run)


@router.get("/v1/device/notices", auth="device", right="device:any", read_resource="device.notices")
async def get_notices(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """`{notices}`: every kind's open notices of the calling device (module docstring)."""
    device, switches, now = device_id(principal), context.config.features, context.clock()
    listed = await _in_transaction(context, lambda connection: _listed(connection, device, switches, now), read=True)
    return {"notices": listed}


def _shared(notices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """These notices may share a turn with others that wait for the session (ADR-5761 no. 4). The mark belongs to the
    source, not to the kind: the orders of a repair travel as `note` and the continuation after a refusal of the model
    provider as `supervision`, and each of them keeps a turn of its own, as does every source without the mark."""
    return [{**notice, "shared": True} for notice in notices]


def _listed(connection: Any, device: UUID, switches: Switches, now: datetime) -> list[dict[str, Any]]:
    # KONZEPT E-89: a notice is new work, and a device below the minimum runner version gets none; it still reports
    # the outcome of a notice it was handed before
    if runner_version.device_below(connection, device):
        return []
    # one answer holds at most LIST_MAX notices: the coordinator's jobs take the room the monitor notices leave, the
    # guard's notices of open pull requests (ADR-1517) the room left after both, the supervision's wakes (ADR-1490) the
    # room left after all three, the answers of the moved-target check (ADR-1316 P9b) the room left after all four, the
    # continuations of the early-stop check (#2194) the room left after all five, the notes of other tasks about a
    # task's pull requests (ADR-2925) the room left after all six, the orders of the repair of a red branch (ADR-4983)
    # and those of a task started to repair a row of a list (ADR-5456) the room left after all seven, and the rest are
    # listed with a later fetch once these are delivered
    found = monitor.listed(connection, device, now)
    found += coordinator.listed(
        connection,
        device,
        LIST_MAX - len(found),
        now,
        classes=switches.enabled(FINDING_CLASSES),
        outside=outside.on(switches),
        hub=outside_read.acting(switches),
        records=switches.enabled(RECORDS_DECIDE),
        continued=now if switches.enabled(WORK_THROUGH) else None,
        triage=switches.enabled(COORDINATOR_CHECK_TRIAGE),
    )
    found += _shared(pull.listed(connection, device, LIST_MAX - len(found), switches, now))
    found += _shared(supervision.listed(connection, device, LIST_MAX - len(found), now))
    found += moved_target.listed(connection, device, LIST_MAX - len(found), now)
    found += early_stop.listed(connection, device, LIST_MAX - len(found), now, switches)
    found += _shared(note.listed(connection, device, LIST_MAX - len(found)))
    found += repair.listed(connection, device, LIST_MAX - len(found))
    found += row_repair.listed(connection, device, LIST_MAX - len(found))
    # the hub's continuations after a refusal of the model provider (ADR-4686), of the kind `supervision`, the room left
    return [*found, *model_wake.listed(connection, device, LIST_MAX - len(found), now)]


@router.post("/v1/device/notices/{id}", auth="device", right="device:any")
async def post_notice(context: Context, principal: ActiveDevice, id: str, body: OutcomeBody) -> dict[str, Any]:
    """The device's outcome of the notice `id` of the kind `body.kind` (module docstring)."""
    device, key, now = device_id(principal), path_id(id), context.clock()
    covers = [UUID(item) for item in body.covers]
    answer = await _in_transaction(
        context,
        lambda connection: OUTCOMES_OF[body.kind](
            connection, device, key, body.outcome, session=UUID(body.session_id), covers=covers, now=now
        ),
    )
    if answer.get("state") == coordinator.AGAIN:
        raise busy()  # after the commit: what could be kept of the report stays kept
    return answer
