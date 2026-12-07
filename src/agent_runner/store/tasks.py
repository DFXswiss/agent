"""Daemon task `store-watch` (05-runner.md section 1.4): the daemon recovers by itself when its database is gone.

Every `WATCH_S` the task asks whether the daemon's own cluster runs (`ClusterTools.running`, `pg_ctl status`). When it
does not - stopped from outside, crashed, or ended by a `pg_ctl stop` of another process - it starts it again with the
daemon's tools (`store.cluster.start_store`: the same cluster, the same port, the durable `wal_sync_method`) and logs
`runner.store restarted`; a start that fails is logged as `runner.store restart_failed code=...` and tried again at the
next round. The pool's broken connections are then replaced (`pool.check()`), so the other tasks continue without a
restart of the daemon. Only the device's own cluster is watched (`ClusterTools.own_server`); tools of a test that hand
out a shared server watch nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.registry import TaskSpec
from agent_runner.spawner import SpawnRefused
from agent_runner.store.cluster import start_store

WATCH_S = 5.0


def _probe(tools: Any) -> Any:
    """The probe of the device's own cluster; None for tools of a shared server (or without a probe)."""
    return getattr(tools, "running", None) if getattr(tools, "own_server", False) else None


async def check_once(context: Any) -> str:
    """One round of the watch: `running`, `restarted`, `restart_failed`, `unknown` (the probe's start was refused,
    `spawner.SpawnRefused`: logged, the cluster is left as it is) or `unwatched`."""
    tools = context.host.cluster
    probe = _probe(tools)
    if probe is None:
        return "unwatched"
    try:
        alive = await asyncio.to_thread(probe, context.config.pg_dir)
    except SpawnRefused as refused:  # `pg_ctl status` never ran: no answer, so nothing is restarted this round
        context.log.write(f"runner.store probe_refused reason={refused.name}\n")
        return "unknown"
    except Exception:  # a probe that fails counts as a cluster that does not run
        alive = False
    if alive:
        return "running"
    try:
        await asyncio.to_thread(start_store, context.config.pg_dir, tools)
    except RunnerError as error:
        context.log.write(f"runner.store restart_failed code={error.code}\n")
        return "restart_failed"
    context.log.write("runner.store restarted\n")
    check = getattr(context.pool, "check", None)
    if check is not None:
        with contextlib.suppress(Exception):  # the pool replaces what it cannot use on its own as well
            await check()
    return "restarted"


async def run_watch(context: Any) -> None:
    if _probe(context.host.cluster) is None:
        return
    while not context.stopping.is_set():
        await check_once(context)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), WATCH_S)


TASKS = [TaskSpec("store-watch", run_watch)]
