"""Daemon tasks of the sync area (05-runner.md sections 1.1 and 2.3, ADR-027 section 4).

- `sync`: pushes the outbox (`Pusher.run`) and listens for `NOTIFY runner_outbox` on its own connection to wake the
  push at once after an item was committed (a missed notification costs at most `push.IDLE_POLL_S`). After a fatal
  condition (`origin_seq_conflict`) the task ends and is not restarted. Before its first push it deletes the outbox
  items of a terminal recording that an older runner wrote and the hub never received (`purge_recordings`, E-46): it
  asks the hub for its position first, and when that fails it pushes anyway - the hub refuses such an item
  (`kind_not_allowed`) and the stream goes on.
- `ws`: keeps the device WebSocket connected (`WsClient.run`).

Both end at once on a device that is not enrolled yet, and for good once the device is revoked (`SyncRuntime.revoked`,
set by the task `revocation` after its teardown, `assignments.tasks`): the hub refuses every connection and every push
of its key from then on, so a retry every 30 s would only ask it again for ever (`runner.sync revoked task=<name>`). A
revoked device enrolls again and starts a new daemon; what its outbox still holds stays there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

import psycopg

from agent_runner.registry import TaskSpec
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.outbox import CHANNEL
from agent_runner.sync.push import IDLE_POLL_S, STATE_TARGET, Pusher
from agent_runner.sync.runtime import SyncRuntime, runtime

LISTEN_RETRY_S = 1.0


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.sync {text}\n")
    context.log.flush()


async def listen(context: Any, pusher: Pusher) -> None:
    """Wake `pusher` on every `NOTIFY runner_outbox`; reconnects after a database failure."""
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(context.dsn, autocommit=True) as conn:
                await conn.execute(f"LISTEN {CHANNEL}")
                pusher.notify()
                while True:
                    async for _ in conn.notifies(timeout=IDLE_POLL_S, stop_after=1):
                        pusher.notify()
        except psycopg.Error as exc:
            _line(context, f"listen_failed error={type(exc).__name__}")
        await context.host.sleep(LISTEN_RETRY_S)


async def purge_recordings(context: Any, sync: SyncRuntime) -> int | None:
    """The E-46 purge of the outbox before the first push (module docstring); the number of deleted items, None when
    the hub's position could not be read."""
    try:
        state = await sync.client.request("GET", STATE_TARGET)
    except (HubRefusal, HubTransportError) as error:
        _line(context, f"recordings_purge_skipped error={type(error).__name__}")
        return None
    last = state.get("last_origin_seq")
    if state.get("state") != "active" or type(last) is not int or last < 0:
        _line(context, "recordings_purge_skipped error=position_unavailable")
        return None
    async with context.pool.connection() as conn, conn.transaction():
        removed = await outbox.purge_recordings(conn, sync.storage_key, last)
    if removed:
        _line(context, f"recordings_purged items={removed}")
    return removed


async def until_revoked(context: Any, sync: SyncRuntime, name: str, work: Coroutine[Any, Any, None]) -> None:
    """Run `work` to its end, or until the device is revoked: then it is cancelled and awaited (module docstring). Its
    own failure propagates as before."""
    task = asyncio.ensure_future(work)
    revoked = asyncio.ensure_future(sync.revoked.wait())
    try:
        await asyncio.wait({task, revoked}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        ended = task.done()
        for item in (task, revoked):
            item.cancel()
        await asyncio.gather(task, revoked, return_exceptions=True)
    if ended:
        task.result()
        return
    _line(context, f"revoked task={name}")


async def _push(context: Any, sync: SyncRuntime) -> None:
    await purge_recordings(context, sync)
    listener = asyncio.ensure_future(listen(context, sync.pusher))
    try:
        await sync.pusher.run(context.stopping)
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)


async def run_sync(context: Any) -> None:
    sync = runtime(context)
    if sync is None:
        _line(context, "not_enrolled task=sync")
        return
    await until_revoked(context, sync, "sync", _push(context, sync))


async def run_ws(context: Any) -> None:
    sync = runtime(context)
    if sync is None:
        _line(context, "not_enrolled task=ws")
        return
    await until_revoked(context, sync, "ws", sync.ws.run(context.stopping))


TASKS = [TaskSpec("sync", run_sync), TaskSpec("ws", run_ws)]
