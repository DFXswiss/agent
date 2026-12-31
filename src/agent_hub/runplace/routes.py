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
ticket's row, a handful of statements. Once a run began or ended, the record of its task follows after the commit and
outside the request (`run.moved`, `agent_hub.attention.signals`, ADR-4783).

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

from agent_hub import signals
from agent_hub.central.relay import Online
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import PLACED_TEST_RUNS
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.runplace import relay, store
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REASON_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
KEY_PATTERN = r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReportRequest(Closed):
    """Body of `POST /v1/device/run-placements/report`."""

    placement_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    event: Literal["accepted", "refused", "alive", "started", "ended"]
    reason: Annotated[StrictStr, Field(pattern=REASON_PATTERN)] | None = None
    token: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")] | None = None
    outcome: Literal["passed", "failed", "error", "timed_out", "cancelled"] | None = None
    run_key: Annotated[StrictStr, Field(pattern=KEY_PATTERN)] | None = None
    """With `alive` only: the public key the run's VM made for its grant of the central model relay (ADR-2970)."""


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
    of the work start places the run again at once. With `run_key` the answer carries the run's grant of the central
    model relay once it is stored (`agent_hub.runplace.relay.keyed`), and a new key hints `reconcile` to the executors
    that serve the relay; the end of a run that has a grant hints it to the grant's executor, which then ends it."""
    if body.run_key is not None and body.event != "alive":
        raise HubError("request_invalid")
    device, now = device_id(principal), context.clock()
    root, online = context.config.platform_root_key, Online(now, context.config.device_online_seconds)

    def work(connection: Any) -> tuple[dict[str, Any], store.Attempt, list[UUID]]:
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
        attempt = store.of_target(connection, device, UUID(body.placement_id))
        tell: list[UUID] = []
        if body.run_key is not None and attempt.state in relay.KEYED_STATES:
            answer["relay"], tell = relay.keyed(connection, attempt, body.run_key, root, online)
        elif attempt.state in store.ENDED:
            tell = relay.executor_of(connection, attempt.id)
        return answer, attempt, tell

    answer, attempt, tell = await _write(context, work)
    if answer["state"] in ("refused", "ended"):
        hint(attempt.source, "reconcile")
    for executor in tell:
        hint(executor, "reconcile")
    if body.event == "started" or attempt.state in store.ENDED:
        signals.emit(store.MOVED, session_id=attempt.session_id)
    return answer


@router.post("/v1/device/run-placements/cancel", auth="device", right="device", feature=PLACED_TEST_RUNS)
async def post_cancel(context: Context, principal: ActiveDevice, body: CancelRequest) -> dict[str, Any]:
    """The source ends its attempt (`store.cancel`); the target gets the hint `reconcile` and stops once its orders no
    longer name the attempt."""
    device, now, attempt = device_id(principal), context.clock(), UUID(body.placement_id)

    def work(connection: Any) -> tuple[dict[str, Any], list[UUID]]:
        answer = store.cancel(connection, device, attempt_id=attempt, reason=body.reason, now=now)
        return answer, relay.executor_of(connection, attempt)

    answer, tell = await _write(context, work)
    for told in (UUID(answer.pop("target")), *tell):  # the grant's executor ends the grant of a cancelled run at once
        hint(told, "reconcile")
    signals.emit(store.MOVED, session_id=UUID(answer.pop("session")))
    return answer
