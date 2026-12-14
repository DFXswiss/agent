"""Executors of `mac.request` and `mac.release` (`<area>/executors.py:EXECUTORS`, ADR-027 section 4, ADR-041;
docs/platform/spec/17-dedicated-mac.md sections 2 and 5, ADR-325).

They run after the hub accepted the operation (the request is audited there). A new dedicated Mac keeps the
operation's acting user as the person who triggered it (ADR-083 section 2). When the hub's answer named a booking
order (`mac_booking`, ADR-1106; the pipeline keeps it with the checks as `register.MAC_BOOKING`), the executor carries
out that order instead of ordering a Mac per task or session.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.mac.manager import NO_STOCK
from agent_runner.mac.service import macs_for
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.register import MAC_BOOKING


def _order(ctx: OperationContext) -> Mapping[str, Any] | None:
    """The hub's booking order of the operation (module docstring), None without one."""
    found = (ctx.operation.checked or {}).get(MAC_BOOKING)
    return found if isinstance(found, Mapping) else None


async def request_mac(ctx: OperationContext) -> dict[str, Any]:
    macs = macs_for(ctx.context)
    if macs is None:
        raise OperationFailed("workvm_unavailable", message=NO_STOCK)
    return await macs.request(ctx.session, ctx.params, triggered_by=ctx.operation.actor_id, order=_order(ctx))


async def release_mac(ctx: OperationContext) -> dict[str, Any]:
    macs = macs_for(ctx.context)
    if macs is None:
        return {"released": False}
    return await macs.release(ctx.session, ctx.params, order=_order(ctx))


EXECUTORS: dict[str, Callable[..., Any]] = {"mac.request": request_mac, "mac.release": release_mac}
