"""The hard lifetime of a disposable test or CI VM (ADR-1849; 13-work-vm.md section 12.2b).

The owner fixed one upper bound for the VM of one `test.run` (scope `run`) and the VM of one CI check or central build
(scope `ci`): 90 minutes. The hub decides it and names it in the device state while its switch `run_vm_lifetime` is on
(`run_vm_lifetime`, `agent_hub.sessions.run_lifetime`): the bound (`limit_seconds`) and the two windows before its end,
for the output tail and memory timeline (`finalize_seconds`) and for the deletion of the VM (`teardown_seconds`). The
runner applies them and has none of its own (rule E-76): `of` answers None while the hub names none (null: the switch
off; absent: an older hub), and then everything works as before. A value in another form is `PolicyMissing`: the run
or check is refused visibly (`decision_missing run_vm_lifetime`), never run with a bound of the device's own or without
one.

**The clock** is the host's monotonic clock (`Deps.monotonic`), never the guest's: a VM root that sets its clock moves
nothing. It starts when the VM is allocated to the run or check (`WorkVms.allocated_at`: its row was inserted with a
slot, or a ready pool entry was assigned), so the time it waited in the device's queue before does not count, and its
boot, the transfer of the workspace or head archive and every setup step do. The value is read once per run, before
its VM is obtained: a later change of the switch never lengthens or shortens a VM that runs.

**The phases** of one VM within its `Lifetime`:

1. setup and the job, until `work_until` = deadline minus both windows: the job's own time limit is the smaller of the
   requested one (also the default 3600 s of `test.run`, and every shorter limit) and what is left until `work_until`
   (`job_seconds`); the guest's helper gets that limit too, but the host ends it: `bounded` runs the whole phase as one
   task and cancels it at `work_until`, also while the guest does not answer, the transfer hangs or the runner's polls
   go unanswered. The run ends `timed_out` with the reason `lifetime`.
2. finalization (the output tail and the memory timeline), at most `finalize_seconds` and never later than deadline
   minus `teardown_seconds` (`finalize_until`); what it could not read in time is taken from the host's mirror of the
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
import dataclasses
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time

FIELD = "run_vm_lifetime"
"""The field of the device state that names the hub's policy (`agent_hub.sessions.run_lifetime`)."""
KEYS = ("limit_seconds", "finalize_seconds", "teardown_seconds")
"""The keys of that policy, each a positive whole number of seconds."""
TICK_SECONDS = 5.0
"""How often `bounded` looks at the host clock while the work runs (a poll of the runner's own clock)."""
CANCEL_GRACE_SECONDS = 10.0
"""How long `bounded` waits for cancelled work to unwind before it goes on without it (a mechanic of one task)."""
REASON = "lifetime"
"""The reason of a run or check that the lifetime ended (`timed_out`)."""
SCOPES = frozenset({"run", "ci"})
"""The scopes of the VMs the bound applies to: one `test.run`, one CI check or central build."""
MISSING = (
    "decision_missing run_vm_lifetime: the platform's lifetime of test and CI VMs is unreadable on this device, so no"
    " test or CI VM starts now. Try again in a minute; when it stays, tell the person."
)
"""The sentence of a run or check refused for a malformed policy (printable ASCII)."""


class PolicyMissing(Exception):
    """The device state names the policy in a form the runner cannot apply (rule E-76, ADR-820 sections 4 and 5): the
    run or check is refused visibly, never run with a bound of the device's own or without one."""


@dataclass(frozen=True)
class Policy:
    """The hub's lifetime of a test or CI VM (module docstring): the bound and the two windows before its end."""

    limit: int
    finalize: int
    teardown: int


def of(desired: Mapping[str, Any] | None) -> Policy | None:
    """The policy the device state names: None while it names none (null: the switch off; absent: an older hub; no
    device state yet). `PolicyMissing` for anything but an object of exactly `KEYS`, each a positive integer, whose
    windows leave the job at least one second."""
    found = (desired or {}).get(FIELD)
    if found is None:
        return None
    if not isinstance(found, Mapping) or set(found) != set(KEYS):
        raise PolicyMissing("no object of limit_seconds, finalize_seconds and teardown_seconds")
    values = [found[key] for key in KEYS]
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in values):
        raise PolicyMissing("a value is no positive integer")
    policy = Policy(*values)
    if policy.finalize + policy.teardown >= policy.limit:
        raise PolicyMissing("the windows leave no time for the job")
    return policy


@dataclass(frozen=True)
class Lifetime:
    """The life of one test or CI VM (module docstring): `allocated` on the host's monotonic clock, `allocated_at` the
    same moment on the wall clock (for the result only)."""

    policy: Policy
    allocated: float
    allocated_at: datetime

    @property
    def limit(self) -> int:
        return self.policy.limit

    @property
    def deadline(self) -> float:
        return self.allocated + self.policy.limit

    @property
    def work_until(self) -> float:
        """The end of setup and job: the deadline minus finalization and teardown."""
        return self.deadline - self.policy.finalize - self.policy.teardown

    @property
    def teardown_from(self) -> float:
        """The latest start of the VM's deletion: the deadline minus teardown."""
        return self.deadline - self.policy.teardown

    def job_seconds(self, requested: int, now: float) -> int:
        """The job's time limit: the requested one, or what is left until `work_until` when that is shorter; 0 when no
        whole second is left (the job does not start)."""
        return max(0, min(requested, math.floor(self.work_until - now)))

    def finalize_until(self, now: float) -> float:
        """The end of finalization: `finalize_seconds` from `now`, never later than the deadline minus teardown."""
        return min(now + self.policy.finalize, self.teardown_from)

    def body(self, *, reached: bool, cleanup: str) -> dict[str, Any]:
        """The `lifetime` of a result: the bound, the deadline, whether the bound ended the run and whether its VM is
        confirmed deleted (`deleted`) or its deletion is still being repeated (`pending`)."""
        return {
            "limit_seconds": self.policy.limit,
            "deadline_at": format_time(self.allocated_at + timedelta(seconds=self.policy.limit)),
            "reached": reached,
            "cleanup": cleanup,
        }


def lifetime_for(policy: Policy | None, allocated: float | None, *, now: float, wall: datetime) -> Lifetime | None:
    """The `Lifetime` of a VM obtained just now (`now` on the monotonic clock, `wall` the same moment): from its
    allocation (`WorkVms.allocated_at`), else from `now` - a VM whose allocation is not known counts from when its
    caller got it, never from a later moment. None without a policy."""
    if policy is None:
        return None
    start = now if allocated is None else min(allocated, now)
    return Lifetime(policy=policy, allocated=start, allocated_at=wall - timedelta(seconds=now - start))


def kept(life: Lifetime | None) -> dict[str, Any] | None:
    """The lifetime as a record keeps it over a restart of the runner (`taken_up`): the hub's policy as it was read and
    the allocation on the wall clock, since the next process has another monotonic one."""
    if life is None:
        return None
    return {"policy": dataclasses.asdict(life.policy), "allocated_at": life.allocated_at.isoformat()}


def taken_up(record: Mapping[str, Any] | None, now: datetime, clock: float) -> Lifetime | None:
    """The lifetime of a record (`kept`) on this process's clock (`clock` at the moment `now`): the same deadline."""
    if record is None:
        return None
    allocated_at = datetime.fromisoformat(record["allocated_at"])
    if allocated_at.tzinfo is None:
        raise ValueError("no time zone")
    age = max(0.0, (now - allocated_at).total_seconds())
    return Lifetime(Policy(**record["policy"]), clock - age, allocated_at)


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
