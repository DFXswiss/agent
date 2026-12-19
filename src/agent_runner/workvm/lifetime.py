"""The hard lifetime of a disposable test or CI VM (ADR-1849; 13-work-vm.md section 12.0b).

The owner fixed one upper bound for the VM of one `test.run` (scope `run`) and the VM of one CI check or central build
(scope `ci`): 90 minutes, `HARD_CAP_SECONDS`. The hub names it in the device state (`run_vm_lifetime_seconds`,
`agent_hub.sessions.run_lifetime`) while its switch `run_vm_lifetime` is on; the runner applies it and has no bound of
its own besides the ceiling: `of` answers None while the hub names none (null: the switch off; absent: an older hub),
and then everything works as before. A value in another form, or one outside `MIN_SECONDS`..`HARD_CAP_SECONDS`, is
`Malformed`: `WorkVms.run_lifetime` logs it and applies the ceiling - never a longer life, never no bound.

**The clock** is the host's monotonic clock (`Deps.monotonic`), never the guest's: a VM root that sets its clock moves
nothing. It starts when the VM is allocated to the run or check (`WorkVms.allocated_at`: its row was inserted with a
slot, or a ready pool entry was assigned), so the time it waited in the device's queue before does not count, and its
boot, the transfer of the workspace or head archive and every setup step do. The value is read once per run, before
its VM is obtained: a later change of the switch never lengthens or shortens a VM that runs.

**The phases** of one VM within its `Lifetime`:

1. setup and the job, until `work_until` = deadline minus `RESERVE_SECONDS`: the job's own time limit is the smaller of
   the requested one (also the default 3600 s of `test.run`, and every shorter limit) and what is left until
   `work_until` (`job_seconds`); the guest's helper gets that limit too, but the host ends it: `bounded` runs the whole
   phase as one task and cancels it at `work_until`, also while the guest does not answer, the transfer hangs or the
   runner's polls go unanswered. The run ends `timed_out` with the reason `lifetime`.
2. finalization (the output tail and the memory timeline), at most `FINALIZE_SECONDS` and never later than deadline
   minus `TEARDOWN_SECONDS` (`finalize_until`); what it could not read in time is taken from the host's mirror of the
   output, or left out - delivering a log never holds the VM.
3. teardown: the VM is deleted at once (`WorkVms.delete`, no idle delay); the deletion is confirmed from the VM's row
   (`WorkVms.gone`), and a deletion that did not go through is reported (`cleanup` `pending`, log line
   `runner.alert run_vm_cleanup_pending`) and repeated by the sweep of `deleting` rows - never reported as done before
   it is.

A retry, a joined duplicate, a lost contact, a restart of the runner, a cancellation or a slow log never moves the
deadline: it is fixed when the VM is allocated, and a joined duplicate shares the run and its VM.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time

FIELD = "run_vm_lifetime_seconds"
"""The field of the device state that names the bound (`agent_hub.sessions.run_lifetime`)."""
HARD_CAP_SECONDS = 5400
"""The owner's fixed upper bound of a test or CI VM: 90 minutes from its allocation (ADR-1849)."""
FINALIZE_SECONDS = 60
"""The most time the tail and the memory timeline of an ended job may take before the VM goes."""
TEARDOWN_SECONDS = 60
"""The time kept for the deletion of the VM before its deadline (deletions took 1.35 s median, 9.9 s at most in the
24 hours to 2026-12-19 19:15 Zurich time, 213 of 213 test VMs)."""
RESERVE_SECONDS = FINALIZE_SECONDS + TEARDOWN_SECONDS
"""Before the deadline: the job ends at least this much earlier, so finalization and teardown fit within it."""
MIN_SECONDS = RESERVE_SECONDS + 60
"""The shortest bound the runner takes from the hub: one minute of setup and job at least."""
TICK_SECONDS = 5.0
"""How often `bounded` looks at the host clock while the work runs."""
CANCEL_GRACE_SECONDS = 10.0
"""How long `bounded` waits for cancelled work to unwind before it goes on without it."""
REASON = "lifetime"
"""The reason of a run or check that the lifetime ended (`timed_out`)."""
SCOPES = frozenset({"run", "ci"})
"""The scopes of the VMs the bound applies to: one `test.run`, one CI check or central build."""


class Malformed(Exception):
    """The device state names the bound in a form the runner cannot apply: the ceiling applies (`of`)."""


def of(desired: Mapping[str, Any] | None) -> int | None:
    """The bound the device state names: None while it names none (null: the switch off; absent: an older hub; no
    device state yet). `Malformed` for anything but an integer within `MIN_SECONDS`..`HARD_CAP_SECONDS`."""
    value = (desired or {}).get(FIELD)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise Malformed("no integer")
    if not MIN_SECONDS <= value <= HARD_CAP_SECONDS:
        raise Malformed(f"{value} outside {MIN_SECONDS}..{HARD_CAP_SECONDS}")
    return value


@dataclass(frozen=True)
class Lifetime:
    """The life of one test or CI VM (module docstring): `allocated` on the host's monotonic clock, `allocated_at` the
    same moment on the wall clock (for the result only)."""

    limit: int
    allocated: float
    allocated_at: datetime

    @property
    def deadline(self) -> float:
        return self.allocated + self.limit

    @property
    def work_until(self) -> float:
        """The end of setup and job: the deadline minus finalization and teardown."""
        return self.deadline - RESERVE_SECONDS

    def job_seconds(self, requested: int, now: float) -> int:
        """The job's time limit: the requested one, or what is left until `work_until` when that is shorter; 0 when no
        whole second is left (the job does not start)."""
        return max(0, min(requested, math.floor(self.work_until - now)))

    def finalize_until(self, now: float) -> float:
        """The end of finalization: `FINALIZE_SECONDS` from `now`, never later than the deadline minus teardown."""
        return min(now + FINALIZE_SECONDS, self.deadline - TEARDOWN_SECONDS)

    def body(self, *, reached: bool, cleanup: str) -> dict[str, Any]:
        """The `lifetime` of a result: the bound, the deadline, whether the bound ended the run and whether its VM is
        confirmed deleted (`deleted`) or its deletion is still being repeated (`pending`)."""
        return {
            "limit_seconds": self.limit,
            "deadline_at": format_time(self.allocated_at + timedelta(seconds=self.limit)),
            "reached": reached,
            "cleanup": cleanup,
        }


def lifetime_for(limit: int | None, allocated: float | None, *, now: float, wall: datetime) -> Lifetime | None:
    """The `Lifetime` of a VM obtained just now (`now` on the monotonic clock, `wall` the same moment): from its
    allocation (`WorkVms.allocated_at`), else from `now` - a VM whose allocation is not known counts from when its
    caller got it, never from a later moment. None without a bound."""
    if limit is None:
        return None
    start = now if allocated is None else min(allocated, now)
    return Lifetime(limit=limit, allocated=start, allocated_at=wall - timedelta(seconds=now - start))


async def bounded[T](
    work: Awaitable[T],
    until: float,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
    *,
    tick: float = TICK_SECONDS,
) -> tuple[bool, T | None]:
    """Run `work` until it ends or the host's `clock` reaches `until`: `(True, its result)` (its exception goes on), or
    `(False, None)` once `until` passed - the work is cancelled then and awaited at most `CANCEL_GRACE_SECONDS`. A
    caller that is cancelled cancels the work as well. The clock is looked at every `tick` seconds at least, so a work
    that waits for a guest that never answers ends on time."""
    task = asyncio.ensure_future(work)
    try:
        while not task.done():
            rest = until - clock()
            if rest <= 0:
                break
            sleeper = asyncio.ensure_future(sleep(min(rest, tick)))
            try:
                await asyncio.wait({task, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                sleeper.cancel()
    except BaseException:
        task.cancel()
        raise
    if task.done():
        return True, task.result()
    task.cancel()
    with contextlib.suppress(Exception):
        await asyncio.wait({task}, timeout=CANCEL_GRACE_SECONDS)
    if task.done() and not task.cancelled():
        task.exception()  # retrieved: a work that failed while it was cut must not warn
    return False, None
