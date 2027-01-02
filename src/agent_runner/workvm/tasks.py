"""Daemon tasks of the work VMs (docs/platform/spec/13-work-vm.md sections 6.4, 7 and 12).

`workvm`: reconciliation after a restart (the
live VMs are taken first; the test runs still `running` go on in their VMs or end `error`, with the log of a run VM that
still runs, which goes after its capture; the VMs of the CI checks that go on are named, `checkkeep.spare`; then every
VM taken that nobody goes on with goes, ADR-087 section 5), then
every `INTERVAL` seconds (and at once after a pool entry was assigned) the
idle pass of the platform browser sessions (`browser_idle`), the test runs of sessions that ended (`ended_pass`), the
idle pass of the work VMs (an idle VM is stopped and gives its slot back), the stopped VMs of suspended sessions that
hold nothing unsaved (`give_back_pass`: their disk is given back), the pressure pass (idle work VMs give way while the
host's really free memory is below the reserve, ADR-364), the slot pass (the slots against the instances Lima lists and
the sessions, ADR-059 addendum 4), the sweep of failed deletions and orphan instances, the space pass (an unused VM goes
while the disk is short, ADR-2928), the warm pool refill, the removal of the result files of test runs whose time
passed (ADR-2488), and at last the look for what ended test runs left (`runremains`, ADR-5898). A volume of the slot
homes that does not hang at its mount point is logged at the start (`volume_missing`, HOT-25); no work VM is offered
until it does. Every round first takes a fresh look at the volume (`volume_pass`, before the retried reconciliations
too: mounted back when it was unmounted, the alarm while it stays away); every deletion a pass decides because something
is absent waits for a fresh look and for the volume to have stayed in place since the pass gathered that evidence
(`WorkVms.volume_gone`). Every pass of this task that stops or deletes VMs is held while the volume is away
(`WorkVms.volume_away`): the reconciliation of the test runs and of the work VMs, the browser idle pass with its sweep,
the idle pass, the pass that gives disks back, the pressure pass, the space pass, the slot pass, the sweep, the pool
refill and the look for remains. The task ends at once on a device without work VMs.

Beside it `workvm_guard` runs the boundary guard every `INTERVAL` seconds (`guard_pass`: every live VM is ended when the
host filter check fails; a session's VM keeps its disk). It is not held while the volume is away: a host filter that no
longer holds is a breach of the boundary, and every VM ends at once whatever the volume (an instance whose deletion
counted as done stays on the volume and the sweep deletes it as an orphan once the volume is back)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable
from typing import Any

from agent_runner.failplace import guarded
from agent_runner.registry import TaskSpec
from agent_runner.workvm import checkkeep, proof
from agent_runner.workvm.service import browsers_of, runs_of, workvms_for

INTERVAL = 60.0


async def _either(first: asyncio.Event, second: asyncio.Event) -> None:
    waits = [asyncio.ensure_future(first.wait()), asyncio.ensure_future(second.wait())]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


async def _round(workvms: Any, name: str, work: Awaitable[Any]) -> None:
    """One pass of a round (HOT-59, `failplace.guarded`: `runner.workvm pass_failed`); the passes catch their failures
    per VM and instance themselves, this is the net below them. Either raises the pass's alarm once
    (`runner.alert pass_failing`, `WorkVms.alarm`), also a failure of the whole device such as `EMFILE`."""
    await guarded(workvms.deps.log, "workvm", name, work, alarm=workvms.alarm)


def _reconciled(workvms: Any) -> bool:
    """Whether the start reconciliation is done - read anew after the pass that may have finished it."""
    return bool(workvms.reconciled)


async def _reconcile_runs(context: Any, workvms: Any) -> None:
    """The test runs the old daemon left `running` go on or end `error` (`TestRuns.reconcile`); while the volume of
    the slot homes is away it answers None and the next round asks again."""
    if await runs_of(context, workvms).reconcile() is not None:
        workvms.runs_reconciled = True


async def run_workvm(context: Any) -> None:
    """The start reconciliation runs once per daemon (`WorkVms.left_over`, `reconciled`, `runs_reconciled`): a restart
    of this task after a failure never takes the VMs and test runs sessions started since for leftovers of the old
    daemon (HOT-59). The work VM reconciliation follows the test runs' only: it deletes the run VMs whose log the test
    runs' keeps first."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    await workvms.check_volume()
    left = await workvms.left_over()
    if not workvms.runs_reconciled:
        await _reconcile_runs(context, workvms)
    if not workvms.reconciled:  # before the first look at the VMs left over, which deletes the CI VMs nobody named
        await checkkeep.spare(workvms, runs_of(context, workvms).keep)
    if workvms.runs_reconciled and not workvms.reconciled:
        await workvms.reconcile(left)
    workvms.taken_up.set()
    browsers = browsers_of(context, workvms)
    while not context.stopping.is_set():
        await _round(workvms, "volume_pass", workvms.volume_pass())  # first: every pass after it reads this look
        if not workvms.runs_reconciled:  # held while the volume was away (`TestRuns.reconcile`)
            await _round(workvms, "runs_reconcile", _reconcile_runs(context, workvms))
        if workvms.runs_reconciled and not workvms.reconciled:  # a leftover whose step failed is tried again
            await _round(workvms, "reconcile", workvms.reconcile(await workvms.left_over()))
            if _reconciled(workvms):  # the pass runs no more: its alarm, if any, ends with it
                workvms.alarm.clear("reconcile")
        await _round(workvms, "browser_idle_pass", browsers.idle_pass())
        await _round(workvms, "run_sessions_pass", runs_of(context, workvms).ended_pass())
        await _round(workvms, "idle_pass", workvms.idle_pass())
        await _round(workvms, "give_back_pass", workvms.give_back_pass())
        await _round(workvms, "pressure_pass", workvms.pressure_pass())
        await _round(workvms, "slot_pass", workvms.slot_pass())
        await _round(workvms, "sweep", workvms.sweep())
        await _round(workvms, "space_pass", workvms.space_pass())
        await _round(workvms, "pool_pass", workvms.pool_pass())
        await _round(workvms, "run_files_pass", runs_of(context, workvms).files_pass())
        await _round(workvms, "remains_pass", runs_of(context, workvms).remains_pass())  # last: after every clean-up
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_either(context.stopping, workvms.pool_wanted), INTERVAL)


async def run_workvm_guard(context: Any) -> None:
    """Daemon task `workvm_guard`: every `INTERVAL` seconds the boundary is looked at and, when it does not hold, every
    VM ended (`WorkVms.guard_pass`). A task of its own: a pass of the other task that waits for the store, Lima or a VM
    never keeps a VM running without the boundary. Its first round follows the first try of the start reconciliation
    (`WorkVms.taken_up`), so a leftover test run keeps its log, and waits at most `INTERVAL` for it."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_either(context.stopping, workvms.taken_up), INTERVAL)
    while not context.stopping.is_set():
        await _round(workvms, "guard_pass", workvms.guard_pass())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), INTERVAL)


HEALTH_INTERVAL = 30.0


async def run_workvm_health(context: Any) -> None:
    """Daemon task `workvm_health` (HOT-45): every `HEALTH_INTERVAL` seconds every running work VM is asked once
    (`WorkVms.health_pass`); one silent for `UNRESPONSIVE_SECONDS` raises the alarm. A task of its own, so a slow pass
    of the other task never delays the alarm."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    while not context.stopping.is_set():
        await _round(workvms, "health_pass", workvms.health_pass())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), HEALTH_INTERVAL)


DISK_INTERVAL = 15.0
"""How often `workvm_disk` asks the slots' wrappers (`service.SlotAllocations.refresh`): as often as a heartbeat."""


async def run_workvm_disk(context: Any) -> None:
    """Daemon task `workvm_disk` (#1855): every `DISK_INTERVAL` seconds the slots' wrappers are asked what the work
    VM disks hold (`Deps.refresh_disk`), outside every lock, so the disk figures read under the device's admission lock
    never start a process. A task of its own: a slow wrapper never delays the other passes."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    while not context.stopping.is_set():
        await _round(workvms, "disk_pass", workvms.deps.refresh_disk())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), DISK_INTERVAL)


async def run_workvm_placed(context: Any) -> None:
    """Daemon task `workvm_placed` (ML-18): every `INTERVAL` seconds the sessions' work VMs on other devices are held
    against what the hub says of their placements, and the hub gets the list of the placements this device holds
    (`placed_source.PlacedSource.settle`). A task of its own: a call to
    another device never delays the passes of this device's own VMs, the boundary guard above all."""
    workvms = workvms_for(context)
    if workvms is None or workvms.deps.placed is None:
        return
    while not context.stopping.is_set():
        await _round(workvms, "placed_pass", workvms.deps.placed.settle(workvms))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), INTERVAL)


UNTAKEN_INTERVAL = 5.0
"""How often `workvm_untaken` looks: as little as possible of the teardown window (ADR-1849) passes before the look."""


async def run_workvm_untaken(context: Any) -> None:
    """Daemon task `workvm_untaken`: every `UNTAKEN_INTERVAL` seconds the VMs of other devices' runs
    (`TestRuns.untaken_pass`) and of CI checks (`checkkeep.untaken_pass`) nobody took up after a restart go once their
    time is over. A task of its own: a pass of the other task that takes long, or waits for a disk, never keeps such a
    VM beyond its lifetime."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    while not context.stopping.is_set():
        await _round(workvms, "untaken_pass", runs_of(context, workvms).untaken_pass())
        await _round(workvms, "untaken_checks_pass", checkkeep.untaken_pass(workvms))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), UNTAKEN_INTERVAL)


PROOF_INTERVAL = 5.0
"""How often `workvm_proof` looks for a request: a release waits for the answer."""


async def run_workvm_proof(context: Any) -> None:
    """Daemon task `workvm_proof`: every `PROOF_INTERVAL` seconds a request of `agent-runner workvm prove` is looked for
    and answered (`proof.answer`). A task of its own: the start of the proof's work VM never delays the other passes,
    the boundary guard above all."""
    workvms = workvms_for(context)
    if workvms is None:
        return
    while not context.stopping.is_set():
        await _round(workvms, "proof_pass", proof.answer(workvms))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), PROOF_INTERVAL)


TASKS = [
    TaskSpec("workvm", run_workvm),
    TaskSpec("workvm_guard", run_workvm_guard),
    TaskSpec("workvm_health", run_workvm_health),
    TaskSpec("workvm_disk", run_workvm_disk),
    TaskSpec("workvm_placed", run_workvm_placed),
    TaskSpec("workvm_untaken", run_workvm_untaken),
    TaskSpec("workvm_proof", run_workvm_proof),
]
