"""Connect hook `reconcile` (ADR-028, 03-api.md section 6.2): after every WebSocket (re)connect one reconcile run
completes before the outbox is pushed and the cursors are pulled. It first lets the inbox ask for the wraps of a slot
it found missing again (`inbox.pull`, `wraps_hinted`): a `wraps` hint the hub sent while the device was away is lost
with the connection, and this is the first connect hook, so also a connection that ends before its pull reopens them."""

from __future__ import annotations

from typing import Any

from agent_runner.reconcile.engine import engine_for
from agent_runner.sync.extensions import ConnectHook


async def reconcile_now(context: Any) -> None:
    from agent_runner.inbox.pull import wraps_hinted  # noqa: PLC0415 - the inbox imports the reconcile steps

    wraps_hinted(context)
    engine = engine_for(context)
    if engine is not None:
        await engine.run_once()


HOOKS = [ConnectHook("reconcile", "reconcile", reconcile_now)]
