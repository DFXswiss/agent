"""U-RUN-operations: the booking of a dedicated Mac (ADR-1106) through the real pipeline with the contract-checking
hub: a `mac.request` names its duration in plaintext only towards a hub that decides bookings (its desired state carries
`mac_bookings`), and the booking order of the hub's answer reaches the executor through the operation's checks."""

from __future__ import annotations

from typing import Any

from agent_runner.operations import register
from agent_runner.operations.extensions import OperationContext

from ..reconcile.rig import Rig
from .kit import run, setup

BOOKING = "01930000-0000-7000-8000-0000000000dd"
ORDER = {"booking_id": BOOKING, "ends_at": "2026-12-15T10:00:00.000Z", "minimum_hours": 24, "holder_seq": 1}
RESULT = {
    "mac_id": "mac-0000000a",
    "state": "assigned",
    "scope": "workgroup",
    "box": "mini-01",
    "model": "Mac mini (M6)",
    "chip": "Apple M6",
    "cpus": 10,
    "memory_gib": 32,
    "disk_gib": 1024,
    "account": "agent-0000000a",
    "until": "2026-12-15T10:00:00.000Z",
    "created": True,
    "ready_ms": 0,
}


def test_the_duration_is_named_and_the_order_reaches_the_executor(rig: Rig) -> None:
    seen: list[Any] = []

    async def request(ctx: OperationContext) -> dict[str, Any]:
        seen.append((ctx.operation.checked or {}).get(register.MAC_BOOKING))
        return dict(RESULT)

    async def release(ctx: OperationContext) -> dict[str, Any]:
        seen.append((ctx.operation.checked or {}).get(register.MAC_BOOKING))
        return {"released": True, "mac_id": "mac-0000000a"}

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors={"mac.request": request, "mac.release": release})
        sid = await kit_.session()
        # a hub without bookings: no duration in plaintext, no order
        kit_.hub.decisions.append({"state": "accepted"})
        op = await kit_.run(sid, "mac.request", {"purpose": "Build the iOS app", "duration_minutes": 60})
        assert "mac_booking" not in kit_.hub.requests[-1]
        assert op.state == "succeeded"
        # a hub that decides bookings
        kit_.pipeline.env.desired = {"mac_bookings": []}
        kit_.hub.decisions.append({"state": "accepted", "mac_booking": dict(ORDER)})
        op = await kit_.run(sid, "mac.request", {"purpose": "Build the iOS app", "duration_minutes": 60})
        assert kit_.hub.requests[-1]["mac_booking"] == {"duration_minutes": 60}
        assert (op.state, op.result) == ("succeeded", RESULT)
        kit_.hub.decisions.append({"state": "accepted", "mac_booking": dict(ORDER)})
        await kit_.run(sid, "mac.request", {"purpose": "Build the iOS app"})
        assert kit_.hub.requests[-1]["mac_booking"] == {}
        kit_.hub.decisions.append({"state": "accepted", "mac_booking": {"booking_id": BOOKING}})
        op = await kit_.run(sid, "mac.release", {})
        assert "mac_booking" not in kit_.hub.requests[-1]
        assert op.state == "succeeded"

    run(rig, body)
    assert seen == [None, ORDER, ORDER, {"booking_id": BOOKING}]
