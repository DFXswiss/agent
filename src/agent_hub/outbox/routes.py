"""Route of the device outbox: `POST /v1/device/outbox` (03-api.md section 6.1, right `device` plus the item rights).

The device must be `active` (`agent_hub.device.keys.ActiveDevice`, decision HUB-08 2). The body is at most 4 MiB (the
route's body limit, `413 size_exceeded`) with 1 to 500 items (`400 request_invalid`); the pushes of a device are paced
by a token bucket of one push per 100 ms with a reserve of ten (`agent_hub.outbox.pacing`, `429 rate_limited`); the
runner starts a push at most every 100 ms and sends a late push once more at most every 2 s (ADR-050), so the copy
may arrive while the first request is processed or after later pushes (the device's stream row serialises them; a copy
of a push this process still runs waits for its end without a connection, `agent_hub.outbox.copies`). The push
runs in one transaction in a worker thread (`agent_hub.outbox.process`); after the commit its frames, hints and
signals go out through `agent_hub.stream.publish` and `agent_hub.signals`, also in a worker thread (subscribers may do
I/O); then the work an item left for after the commit runs, each call on a connection of its own (`Outcome.follow`). A
push that PostgreSQL aborts as a deadlock victim (the global audit lock meets row locks of other writers,
decision HUB-10 25) is run once more, and so is one whose items' common rows the database refused as data, then item by
item (`agent_hub.outbox.process.RowsRefused`). A push that cannot take its scope heads last after all is run again with
its events first (`agent_hub.outbox.base.HeadsFirst`).
"""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg

from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import ADMIN_PRIVATE_ACCESSES
from agent_hub.http.context import Context
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.outbox.base import HeadsFirst
from agent_hub.outbox.bodies import OutboxRequest
from agent_hub.outbox.chains import chains
from agent_hub.outbox.copies import run_push
from agent_hub.outbox.pacing import pacer_of
from agent_hub.outbox.process import Outcome, RowsRefused, process

router = HubRouter()
chains()  # a broken handler registration stops the start of the hub, never a push


@router.post("/v1/device/outbox", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def post_outbox(context: Context, principal: ActiveDevice, body: OutboxRequest) -> dict[str, Any]:
    device = device_id(principal)
    retry_after = pacer_of(context.limiter, context.clock).admit(device)
    if retry_after is not None:
        raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})
    now, root = context.clock(), context.config.platform_root_key

    def attempt(*, together: bool = True, heads_last: bool = False) -> Outcome:
        with context.pool.connection() as connection, connection.transaction():
            return process(
                connection,
                device,
                body.items,
                now=now,
                root_key=root,
                online_seconds=context.config.device_online_seconds,
                read_log=context.read_log,
                admin=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
                together=together,
                heads_last=heads_last,
            )

    def settled(*, heads_last: bool) -> Outcome:
        try:
            return attempt(heads_last=heads_last)
        except psycopg.errors.DeadlockDetected:
            return attempt(heads_last=heads_last)
        except RowsRefused:
            return attempt(together=False)

    def run() -> Outcome:
        try:
            return settled(heads_last=True)
        except HeadsFirst:
            return settled(heads_last=False)

    outcome = await run_push(device, body.items, run)
    await asyncio.to_thread(outcome.flush)
    await publish_rows_async(context, outcome.notices)
    # what an item left for a connection of its own (the log counts of `handlers_audit`; the `session` frames of the
    # push's `usage` items and a decision of the model access made again are the notification worker's,
    # `usage.outbox.frame_later` and `hub.access_pending`); no thread for a push that left nothing
    if outcome.later:
        await asyncio.to_thread(outcome.follow, context)
    return outcome.answer()
