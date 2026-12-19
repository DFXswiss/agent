"""Routes of placed runs (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776; the rules live in `agent_hub.runplace.store`
and `agent_hub.runplace.stream`).

| Route | Right |
|---|---|
| `POST /v1/device/run-placements/report` | `device`: the target of the attempt (`404 not_found` for any other) |
| `POST /v1/device/run-placements/cancel` | `device`: the source of the attempt (`404 not_found` for any other) |
| `GET /v1/device/run-placements/{placement}/stream/{phase}` (WebSocket) | `device`: the source or the target |

The work start of kind `run` itself is `POST /v1/device/work-start` (`agent_hub.capacity.starts`), and the target
reads its orders from `run_placements` of its desired state (`agent_hub.runplace.device_state`).

**Timing (ADR-1191).** `report` and `cancel` are short writes: the attempt's row under its primary key and the
ticket's row, a handful of statements. The WebSocket is timed to its accept (`agent_hub.http.timing`): before it
accepts, the route reads only the attempt's row (one statement) to decide which side the device is; the stream that
follows the accept is no part of the request, holds no transaction and no connection of the pool, and its records
pass in flight (`agent_hub.runplace.stream`).

**Audit.** `report` and `cancel` are traced by the attempt's row and its history (`hub.row_history`, the trigger of
migration `20261219103000_run_placement`); a stream writes `run_stream.connect {phase}` and `run_stream.close
{phase, reason, seconds, bytes}` with the device as actor and the attempt as target.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.websockets import WebSocket

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.runplace import store, stream
from agent_hub.stream.publish import hint
from agent_hub.vnc import relay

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


@router.post("/v1/device/run-placements/report", auth="device", right="device")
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


@router.post("/v1/device/run-placements/cancel", auth="device", right="device")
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


def _side(connection: Any, device: UUID, placement: UUID, phase: str) -> tuple[str, store.Attempt]:
    """The side the device takes in the phase's stream (`stream.SOURCE` or `stream.TARGET`), `not_found` for a device
    that is neither or an attempt the phase is over for: the workspace streams while the attempt is placed or accepted,
    the result while it runs or once it ended after its start. A placement on the session's own device has both sides
    on one device: the side follows the order of the connections - the first connection of the device is the source,
    whose runner opens the workspace stream; its second, the target. The hub decides nothing else by the device."""
    found = store.of_target_or_source(connection, device, placement)
    if phase == "workspace" and found.state not in ("placed", "accepted"):
        raise HubError("not_found")
    if phase == "result" and found.state not in ("running", "ended"):
        raise HubError("not_found")
    pair = stream.TUNNELS.pairs.get(stream.pair_id(found.id, phase))
    taken = set() if pair is None else set(pair.ends)
    if found.source == device and found.target == device:
        return (stream.TARGET if stream.SOURCE in taken else stream.SOURCE), found
    return (stream.SOURCE if found.source == device else stream.TARGET), found


def _auditor(context: HubContext, device: UUID, placement: UUID, phase: str) -> relay.Audit:
    async def audit(action: str, detail: Mapping[str, int | str]) -> None:
        name = "run_stream." + action.split(".", 1)[1]
        entry = AuditRow(
            at=context.clock(),
            actor_kind="device",
            actor_id=device,
            action=name,
            result="ok",
            device_id=device,
            target_kind="run_placement",
            target_id=str(placement),
            detail={"phase": phase, **detail},
        )

        def write() -> None:
            with transaction(context.pool) as connection:
                append_audit(connection, entry)

        await asyncio.to_thread(write)

    return audit


@router.hub_websocket("/v1/device/run-placements/{placement}/stream/{phase}", auth="device", right="device")
async def run_stream(websocket: WebSocket, principal: ActiveDevice, placement: str, phase: str) -> None:
    """One end of a phase's stream (`agent_hub.runplace.stream`): closed with a policy violation before anything is
    relayed when the device is neither side or the phase is over."""
    context = cast(HubContext, websocket.app.state.hub)
    device = device_id(principal)
    try:
        attempt_id = UUID(placement)
        if phase not in stream.PHASES:
            raise HubError("not_found")

        def load() -> tuple[str, store.Attempt]:
            with transaction(context.pool) as connection:
                return _side(connection, device, attempt_id, phase)

        side, found = await asyncio.to_thread(load)
    except (HubError, ValueError):
        await websocket.close(relay.POLICY_VIOLATION)
        return
    await stream.TUNNELS.run(
        side,
        websocket,
        stream.pair_id(found.id, phase),
        seconds=stream.STREAM_SECONDS,
        audit=_auditor(context, device, found.id, phase),
        prefix="run_stream",
    )
