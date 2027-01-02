"""Routes of placed work VMs (ML-18 of docs/platform/runner-host-inventory.md, second part; the rules live in
`agent_hub.workplace.store`).

| Route | Right |
|---|---|
| `POST /v1/device/work-placements/report` | `device`: the target of the placement (`404 not_found` for any other) |
| `POST /v1/device/work-placements/cancel` | `device`: the source of the placement (`404 not_found` for any other) |

`cancel` takes three bodies: `{placement_id, reason}` ends one placement; `{placement_id, action}` stops its VM and
keeps the disk (`stop`, `store.stop`) or starts the kept disk again on the same device (`resume`, `store.resume`), and
answers `{state, kept_until, reason, resumed_at}`; and `{held}` is the source's list of every placement it still holds,
sent once a minute per device; the hub ends those with a VM or a kept disk that two reports in a row did not name
(`store.held`) and answers them in `ended`. The list is judged against the caller's own placements alone. The answer's
`standing` says how the named ones stand, so the source polls only those it leaves out (`store.standing`). A report, a
stop and a resume name in `resumed_at` the resume they belong to, so a late one of an older attempt changes nothing
(`store`, "A stopped VM keeps its disk").

The switch `work_vm_anywhere` gates only new placements (`agent_hub.capacity.starts.dispatch`), not these routes: a
placement made while it was on is reported and ended after it went off as before. While the switch is off the job
`workplace.switched_off` (`agent_hub.workplace.jobs`) ends every running or stopped placement, and an unstarted one
whose source fell silent, as `cancelled` with the reason `switched_off`; the target's next report answers that state. So
the switch never strands a live placement; a placement that does not exist is `404 not_found`, and while the switch is
off no new one is made. The work start itself is `POST /v1/device/work-start` (`agent_hub.capacity.starts`), and the
target reads its orders from `work_placements` of its desired state (`agent_hub.workplace.device_state`).

No route carries a call or a file: the session's calls and the workspace pass between the two devices as sealed
records (`agent_runner.workvm.remote`), never through a route of this module.

**Timing (ADR-1191).** `report` and `cancel` are short writes: the placement's row under its primary key and the
ticket's row, a handful of statements, and neither takes the global placement lock; a list of `held` placements is one
statement over the live ones while nothing changes and one over the named ones, and skips a row another request holds.
Neither waits for the global audit lock either: the write log's first row of a key of either route (`request.write`,
`request.refused`) is appended at once while the lock is free, else stored to wait for its place
(`agent_hub.audit.readwait.WORK_PLACEMENT_ROUTES`), and its repeats are counted. M-PR2142 of the hub call inventory
names the figures, measured with the lock held for both: the first row of a window and a repeat in it; it is the entry
of the list as well.

**Audit.** Both are traced by the placement's row and its history (`hub.row_history`, the trigger
`work_placement_history` of migration `20261222222426_work_placement`); their audit is the generic `request.write`
(`agent_hub.audit.generic_routes`): a target reports every live placement every 30 s, so a row of their own each would
only repeat that table.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import WORK_VM_ANYWHERE
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.stream.publish import hint
from agent_hub.workplace import store

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REASON_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
TIME_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReportRequest(Closed):
    """Body of `POST /v1/device/work-placements/report`."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    event: Literal["accepted", "refused", "alive", "started", "stopped", "ending", "ended"]
    reason: Annotated[StrictStr, Field(pattern=REASON_PATTERN)] | None = None
    resumed_at: Annotated[StrictStr, Field(pattern=TIME_PATTERN)] | None = None


class KeepRequest(Closed):
    """The body of `POST /v1/device/work-placements/cancel` that keeps the placement: its VM stops, or runs again."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    action: Literal["stop", "resume"]
    resumed_at: Annotated[StrictStr, Field(pattern=TIME_PATTERN)] | None = None


class CancelRequest(Closed):
    """Body of `POST /v1/device/work-placements/cancel`."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    reason: Literal["released", "stopped", "session_ended", "task_closed", "restart"]


HELD_MAX = 1000
"""The placements of one list: far more than the work VMs of one device's sessions; a longer list is refused whole, so
it ends nothing."""


class HeldRequest(Closed):
    """The other body of `POST /v1/device/work-placements/cancel`: every placement the source holds, also none."""

    held: Annotated[list[Annotated[StrictStr, Field(pattern=UUID_PATTERN)]], Field(max_length=HELD_MAX)]


async def _write[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


@router.post("/v1/device/work-placements/report", auth="device", right="device")
async def post_report(context: Context, principal: ActiveDevice, body: ReportRequest) -> dict[str, Any]:
    """The target's report of a placement (`store.report`). A refusal (also of a resume, which is `stopped` again), a
    lost or ended VM and a VM that booted hint `reconcile` to the source, so its next poll of the work start places the
    VM again or records where it runs. `alive` of a VM that runs changes nothing, so it hints nothing: every target
    sends it every 30 s for each of its VMs."""
    device, now = device_id(principal), context.clock()

    def work(connection: Any) -> tuple[dict[str, Any], UUID]:
        answer = store.report(
            connection,
            device,
            placement_id=UUID(body.placement_id),
            event=body.event,
            now=now,
            reason=body.reason,
            resumed_at=body.resumed_at,
        )
        return answer, store.source_of(connection, UUID(body.placement_id))

    answer, source = await _write(context, work)
    state = answer["state"]
    booted = state == "running" and body.event != "alive"
    if body.event in ("refused", "stopped") or state in ("ended", "cancelled") or booted:
        hint(source, "reconcile")
    return answer


@router.post("/v1/device/work-placements/cancel", auth="device", right="device")
async def post_cancel(
    context: Context, principal: ActiveDevice, body: CancelRequest | KeepRequest | HeldRequest
) -> dict[str, Any]:
    """The source ends its placement (`store.cancel`), stops or resumes its VM (`store.stop`, `store.resume`), or lists
    those it holds: the hub ends the ones it forgot (`store.held`) and answers how the others stand (`store.standing`);
    each target gets the hint `reconcile` and deletes the VM once its orders no longer name the placement."""
    device, now = device_id(principal), context.clock()
    if isinstance(body, HeldRequest):
        placements = [UUID(item) for item in body.held]

        def listed(connection: Any) -> tuple[list[tuple[str, UUID]], list[dict[str, Any]]]:
            ended = store.held(connection, device, placements=placements, now=now)
            return ended, store.standing(connection, device, placements=placements, now=now)

        ended, standing = await _write(context, listed)
        for target in {target for _placement, target in ended}:
            hint(target, "reconcile")
        return {"ended": [placement for placement, _target in ended], "standing": standing}
    placement_id = UUID(body.placement_id)

    def work(connection: Any) -> dict[str, Any]:
        if isinstance(body, CancelRequest):
            return store.cancel(connection, device, placement_id=placement_id, reason=body.reason, now=now)
        if body.action == "stop":
            return store.stop(connection, device, placement_id=placement_id, now=now, resumed_at=body.resumed_at)
        return store.resume(
            connection,
            device,
            placement_id=placement_id,
            now=now,
            online=context.config.device_online_seconds,
            switched_on=context.config.features.enabled(WORK_VM_ANYWHERE),
            resumed_at=body.resumed_at,
        )

    answer = await _write(context, work)
    hint(UUID(answer.pop("target")), "reconcile")
    return answer
