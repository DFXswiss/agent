"""Daemon task `workvm` (docs/platform/spec/13-work-vm.md sections 6.4, 7 and 12): reconciliation after a restart (the
live VMs are taken first; the test runs still `running` end `error`, with the log of a run VM that still runs, which
goes after its capture; then every VM taken goes, ADR-087 section 5), then every `INTERVAL` seconds (and at once after a
pool entry was assigned) the boundary guard (every live VM and pool entry goes when the host filter check fails), the
idle pass of the platform browser sessions (`browser_idle`) and of the work VMs (an idle VM is stopped and gives its
slot back), the pressure pass (idle work VMs give way while the host's really free memory is below the reserve,
ADR-364), the slot pass (the slots against the instances Lima lists and the sessions, ADR-059 addendum 4), the sweep
of failed deletions and orphan instances, and the warm pool refill. A volume of the slot homes that does not hang at
its mount point is logged at the start (`volume_missing`, HOT-25); no work VM is offered until it does. The task ends
at once on a device without work VMs."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from agent_runner.failplace import describe
from agent_runner.registry import TaskSpec
from agent_runner.workvm.service import browsers_of, runs_of, workvms_for

INTERVAL = 60.0


async def _either(first: asyncio.Event, second: asyncio.Event) -> None:
    waits = [asyncio.ensure_future(first.wait()), asyncio.ensure_future(second.wait())]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


async def _round(log: Callable[[str], None], name: str, work: Awaitable[Any]) -> None:
    """One pass of a round (HOT-59): a failure the pass did not handle itself is logged with its place
    (`runner.workvm pass_failed pass=<name> error= at=`) and the round goes on with the next pass; the next round tries
    again. The passes catch their failures per VM and instance themselves; this is the net below them."""
    try:
        await work
    except Exception as error:
        log(f"runner.workvm pass_failed pass={name} {describe(error)}")


async def run_workvm(context: Any) -> None:
    """The start reconciliation runs once per daemon (`WorkVms.left_over`, `reconciled`, `runs_reconciled`): a restart
    of this task after a failure never takes the VMs and test runs sessions started since for leftovers of the old
    daemon (HOT-59)."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    await workvms.check_volume()
    left = await workvms.left_over()
    if not workvms.runs_reconciled:
        await runs_of(context, workvms).reconcile()
        workvms.runs_reconciled = True
    if not workvms.reconciled:
        await workvms.reconcile(left)
    browsers = browsers_of(context, workvms)
    log = workvms.deps.log
    while not context.stopping.is_set():
        await _round(log, "guard_pass", workvms.guard_pass())
        await _round(log, "browser_idle_pass", browsers.idle_pass())
        await _round(log, "idle_pass", workvms.idle_pass())
        await _round(log, "pressure_pass", workvms.pressure_pass())
        await _round(log, "slot_pass", workvms.slot_pass())
        await _round(log, "sweep", workvms.sweep())
        await _round(log, "pool_pass", workvms.pool_pass())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_either(context.stopping, workvms.pool_wanted), INTERVAL)


HEALTH_INTERVAL = 30.0


async def run_workvm_health(context: Any) -> None:
    """Daemon task `workvm_health` (HOT-45): every `HEALTH_INTERVAL` seconds every running work VM is asked once
    (`WorkVms.health_pass`); one silent for `UNRESPONSIVE_SECONDS` raises the alarm. A task of its own, so a slow pass
    of the other task never delays the alarm."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    while not context.stopping.is_set():
        await _round(workvms.deps.log, "health_pass", workvms.health_pass())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), HEALTH_INTERVAL)


TASKS = [TaskSpec("workvm", run_workvm), TaskSpec("workvm_health", run_workvm_health)]
