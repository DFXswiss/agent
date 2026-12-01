"""Executors of `mac.request` and `mac.release` (`<area>/executors.py:EXECUTORS`, ADR-027 section 4, ADR-041;
docs/platform/spec/17-dedicated-mac.md sections 2 and 5, ADR-325).

They run after the hub accepted the operation (the request is audited there). A new dedicated Mac keeps the
operation's acting user as the person who triggered it (ADR-083 section 2).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.mac.manager import NO_STOCK
from agent_runner.mac.service import macs_for
from agent_runner.operations.extensions import OperationContext, OperationFailed


async def request_mac(ctx: OperationContext) -> dict[str, Any]:
    macs = macs_for(ctx.context)
    if macs is None:
        raise OperationFailed("workvm_unavailable", message=NO_STOCK)
    return await macs.request(ctx.session, ctx.params, triggered_by=ctx.operation.actor_id)


async def release_mac(ctx: OperationContext) -> dict[str, Any]:
    macs = macs_for(ctx.context)
    if macs is None:
        return {"released": False}
    return await macs.release(ctx.session, ctx.params)


EXECUTORS: dict[str, Callable[..., Any]] = {"mac.request": request_mac, "mac.release": release_mac}
