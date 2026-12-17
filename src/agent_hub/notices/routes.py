"""Routes of the hub's notices to sessions (ADR-1316 P4; `agent_hub.notices`, 03-api.md section 6.1):

| Route | Right and purpose |
|---|---|
| `GET /v1/device/notices` | `device:any`: the open notices the device is to hand to sessions it runs |
| `POST /v1/device/notices/{id}` | `device:any`: the device's outcome of one of them |

Each kind of `KINDS` lists its notices and takes its outcomes in its own module: `monitor` (the orchestrator notices
and the restart prompts of monitors), `telegram` (the monitors' messages the device sends to the owner's Telegram
chats, ADR-1495) and `coordinator`; the refusal's `code` is stored for `telegram` only. A notice of another device, an
unknown one or one of an unknown kind is `404 not_found`; the reads are audited `read.device.notices`. A device whose
runner is below the minimum runner version (KONZEPT E-89, `agent_hub.device.runner_version`) is listed no notice - new
work - while its outcome of a notice handed before is still taken.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.device import runner_version
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.monitorops.notices import LIST_MAX
from agent_hub.workgroups.routes import path_id

from . import coordinator, monitor, telegram

router = HubRouter()
NOTICE_HINT = "notice_now"
"""The content-free hint to the device that is to hand a notice now (`03-api.md` section 6.2)."""
KINDS = (monitor.KIND, coordinator.KIND, telegram.KIND)
OUTCOMES = ("delivered", "held", "refused")
OUTCOMES_OF: dict[str, Callable[..., dict[str, Any]]] = {
    monitor.KIND: monitor.outcome,
    coordinator.KIND: coordinator.outcome,
    telegram.KIND: telegram.outcome,
}
"""The function of each kind that takes the device's outcome of one of its notices."""
CODE_MAX = 64


class OutcomeBody(Strict):
    """Body of `POST /v1/device/notices/{id}`: the kind, the outcome, the session the prompt went to, the stored notices
    it carried (the listed `covers`) and the guest's code of a refusal."""

    kind: Literal["monitor", "coordinator", "telegram"]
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
    device = device_id(principal)
    return {"notices": await _in_transaction(context, lambda connection: _listed(connection, device), read=True)}


def _listed(connection: Any, device: UUID) -> list[dict[str, Any]]:
    # KONZEPT E-89: a notice is new work, and a device below the minimum runner version gets none; it still reports
    # the outcome of a notice it was handed before
    if runner_version.device_below(connection, device):
        return []
    # one answer holds at most LIST_MAX notices: the Telegram messages and then the coordinator's jobs take the room the
    # monitor notices leave, and the rest are listed with a later fetch once these are delivered
    found = monitor.listed(connection, device, LIST_MAX)
    found += telegram.listed(connection, device, LIST_MAX - len(found))
    return [*found, *coordinator.listed(connection, device, LIST_MAX - len(found))]


@router.post("/v1/device/notices/{id}", auth="device", right="device:any")
async def post_notice(context: Context, principal: ActiveDevice, id: str, body: OutcomeBody) -> dict[str, Any]:
    """The device's outcome of the notice `id` of the kind `body.kind` (module docstring)."""
    device, key, now = device_id(principal), path_id(id), context.clock()
    covers = [UUID(item) for item in body.covers]
    return await _in_transaction(
        context,
        lambda connection: OUTCOMES_OF[body.kind](
            connection, device, key, body.outcome, session=UUID(body.session_id), covers=covers, now=now, code=body.code
        ),
    )
