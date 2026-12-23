"""Routes of placed runs (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776; the rules live in `agent_hub.runplace.store`
and `agent_hub.runplace.stream`).

| Route | Right |
|---|---|
| `POST /v1/device/run-placements/report` | `device`: the target of the attempt (`404 not_found` for any other) |
| `POST /v1/device/run-placements/cancel` | `device`: the source of the attempt (`404 not_found` for any other) |

The work start of kind `run` itself is `POST /v1/device/work-start` (`agent_hub.capacity.starts`), and the target
reads its orders from `run_placements` of its desired state (`agent_hub.runplace.device_state`).

No route carries a transfer: the order, the workspace and the result pass in flight over the two devices' own sockets
`GET /v1/device/ws` (`agent_hub.runplace.stream`), as background work of those sockets.

Both routes exist only while the switch `placed_test_runs` is on (`agent_hub.features.PLACED_TEST_RUNS`); off, they
are no route (`404`), as before ADR-1776.

**Timing (ADR-1191).** `report` and `cancel` are short writes: the attempt's row under its primary key and the
ticket's row, a handful of statements. The reports `accepted` and `alive` commit without waiting for the disk (a lost
acceptance is restored by the target's next report); every other report and the cancel wait for it
(`agent_hub.runplace.store`, "No wait for the disk").

**Audit.** `report` and `cancel` are traced by the attempt's row and its history (`hub.row_history`, the trigger of
migration `20261219103000_run_placement`); a stream writes `run_stream.connect {phase}` and `run_stream.close
{phase, reason, seconds, bytes}` with the device as actor and the attempt as target (`agent_hub.stream.service`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import PLACED_TEST_RUNS
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.runplace import store
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REASON_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReportRequest(Closed):
    """Body of `POST /v1/device/run-placements/report`."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    event: Literal["accepted", "refused", "alive", "started", "ended"]
    reason: Annotated[StrictStr, Field(pattern=REASON_PATTERN)] | None = None
    token: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    outcome: Literal["passed", "failed", "error", "timed_out", "cancelled"] | None = None


class CancelRequest(Closed):
    """Body of `POST /v1/device/run-placements/cancel`."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    reason: Literal["operation_ended", "session_ended", "task_closed", "credit_exhausted", "restart"]


async def _write[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


@router.post("/v1/device/run-placements/report", auth="device", right="device", feature=PLACED_TEST_RUNS)
async def post_report(context: Context, principal: ActiveDevice, body: ReportRequest) -> dict[str, Any]:
    """The target's report of an attempt (`store.report`). A refusal hints `reconcile` to the source, so its next poll
    of the work start places the run again at once."""
    device, now = device_id(principal), context.clock()

    def work(connection: Any) -> tuple[dict[str, Any], UUID]:
        answer = store.report(
            connection,
            device,
            attempt_id=UUID(body.placement_id),
            event=body.event,
            now=now,
            reason=body.reason,
            token=body.token,
            outcome=body.outcome,
        )
        return answer, store.of_target(connection, device, UUID(body.placement_id)).source

    answer, source = await _write(context, work)
    if answer["state"] in ("refused", "ended"):
        hint(source, "reconcile")
    return answer


@router.post("/v1/device/run-placements/cancel", auth="device", right="device", feature=PLACED_TEST_RUNS)
async def post_cancel(context: Context, principal: ActiveDevice, body: CancelRequest) -> dict[str, Any]:
    """The source ends its attempt (`store.cancel`); the target gets the hint `reconcile` and stops once its orders no
    longer name the attempt."""
    device, now = device_id(principal), context.clock()
    answer = await _write(
        context,
        lambda connection: store.cancel(
            connection, device, attempt_id=UUID(body.placement_id), reason=body.reason, now=now
        ),
    )
    hint(UUID(answer.pop("target")), "reconcile")
    return answer
