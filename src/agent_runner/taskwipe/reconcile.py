"""Reconcile step `task_wipe` (order 90, after every step that ends sessions, VMs and operations; ADR-776).

On every desired state: the tasks it names closed are recorded for their wipe and the wipes of tasks it lists open again
are dropped (`Wiper.note`); the tasks held here without a listed session are asked about at the hub at most
every `wipe.SWEEP_S` (`Wiper.sweep`, `taskwipe.hubstate`); then at most `PER_RUN` due wipes are attempted
(`Wiper.attempt`, `taskwipe.wipe`). A task whose sessions the desired state still lists waits (`listed`). An attempt
never raises: its failure is recorded, alerted and retried (`taskwipe.wipe`), so the step never halts the run.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_runner.github import gitmirror_sessions
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.sessions.service import service_for
from agent_runner.taskwipe import guest, hubstate
from agent_runner.taskwipe.wipe import Wiper, stats
from agent_runner.workvm import resultfiles
from agent_runner.workvm.reconcile import closed_tasks

ATTRIBUTE = "task_wiper"
PER_RUN = 4
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def listed_tasks(desired: Mapping[str, Any]) -> frozenset[str]:
    """Every task the desired state lists a session of (malformed entries are ignored)."""
    sessions = desired.get("sessions")
    found: set[str] = set()
    for item in sessions if isinstance(sessions, list) else []:
        task_id = item.get("task_id") if isinstance(item, Mapping) else None
        if isinstance(task_id, str) and _UUID_RE.fullmatch(task_id):
            found.add(task_id)
    return frozenset(found)


def wiper_for(run: Run) -> Wiper:
    """The daemon's wiper (built once per context)."""
    context = run.context
    found = vars(context).get(ATTRIBUTE)
    if isinstance(found, Wiper):
        return found

    async def purge(vms: Any, task_id: str) -> tuple[int, int]:
        service = service_for(context)
        # no session service (not enrolled): no guest can be asked, but a deleted VM took its sessions with it
        env = service.env if service is not None else SimpleNamespace(db=context.pool, client=None)
        return await guest.purge(env, vms, task_id)

    built = Wiper(
        pool=context.pool,
        enqueue=run.sync.enqueue,
        # with the result files of the task's test runs (ADR-2488) and its commits the Git mirror did not confirm
        # (ADR-5951), both named by the task
        roots=(
            context.config.tmp_dir,
            context.config.contexts_dir,
            resultfiles.directory(context.config.tmp_dir),
            gitmirror_sessions.directory(context.config.tmp_dir),
        ),
        blobs=Path(context.config.contexts_dir) / "blobs",  # `ContextEnv.blobs`
        purge=purge,
        wall=run.sync.wall,
        log=context.log,
        stats=stats(context),
    )
    vars(context)[ATTRIBUTE] = built
    return built


async def step(run: Run) -> None:
    if run.desired is None:
        return
    wiper = wiper_for(run)
    listed = listed_tasks(run.desired)
    closed = closed_tasks(run.desired)
    await wiper.note(closed, listed - set(closed))
    client = run.sync.client

    async def ask(task_id: str) -> str | None:
        return await hubstate.task_state(client, task_id)

    await wiper.sweep(listed, ask)
    named = frozenset(listed | set(closed))
    for row in await wiper.due(PER_RUN):
        await wiper.attempt(row, listed, named=named, ask=ask)


STEPS = [ReconcileStep(90, "task_wipe", step)]
