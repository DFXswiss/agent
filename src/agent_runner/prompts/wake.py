"""What every wake of a session by a prompt of the platform shares (the wake of a working mode's driver,
`modes.drivers.wake`, and the wake of a main session for a subagent or an operation it waits for, `pings.wake`).

- `instruction_waits(deliverer, session_id)`: an instruction of a person waits for the session - its delivery waits for
  the session's lock (`Deliverer.wanted`), a delivery row was not handed to the guest yet, or a prompt of the task is
  stored and its routing still on its way (`deliver.HOLD_S`). A wake gives way to it. With `handed` (the hub's
  continuation of an early stop, `notices.delivery.at_turn`) also a row handed to the guest and not accepted yet.
- `wake_vm(deliverer, session_id)`: the running VM of the session, resumed for the wake when it was `suspended`; None
  when it cannot take the wake now (ended, the resume did not succeed, no running VM). A session already `resuming`
  (a delivery resumed it for an instruction just now) is not resumed a second time. The caller holds the session's
  lock (`Deliverer.lock`). The resume carries the reason `records.PLATFORM_WAKE`: no prompt of the runner's queue
  follows it (a monitor run brings none, a wake brings a prompt of the platform), so the journal makes the session
  `idle` once its resumed agent is ready (`records.WAKE_REASONS`, `sessions.journal`) - before, it stayed `resuming`
  until the hub's watchdog failed it `stalled` (ADR-1495 section 7). It resumes through `Resumer.wake`: a resume that
  must be tried again (`retry`) before its request went to a guest (`unsent`) puts the session back to `suspended`,
  where the next round of its caller resumes it again, instead of leaving it `resuming` until the watchdog.
- `wake_aside(deliverer, session)`: the same resume of a `suspended` session for a notice whose caller does not hold the
  session's lock, so an instruction never waits for the VM's start (`github.watch`, `contexts.obligations`); True when
  it resumed. The notice itself is handed in a later round, once the session is `idle`: the callers hand nothing to a
  `resuming` session. Before, these callers resumed without a reason, so the session never left `resuming`: no prompt
  followed, no later round took it, and the hub's watchdog failed it `stalled` after 20 minutes (2026-12-26,
  ADR-1495 section 7, addendum).
- `running_vm(deliverer, session_id)`: the running VM of the session without a resume, for a prompt that answers one
  turn end and must never wake a paused session (the hub's continuation of an early stop, #2194).
"""

from __future__ import annotations

from typing import Any

from agent_runner.prompts import queue
from agent_runner.prompts.deliver import HOLD_S
from agent_runner.prompts.resume import RESUMED, RETRY, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession


async def instruction_waits(deliverer: Any, session_id: str, *, handed: bool = False) -> bool:
    """An instruction of a person waits for the session (module docstring). With `handed` also one already handed to
    the guest that its agent has not accepted yet - a delivery row `registered` or `typed` (`queue.OPEN`): the hand-over
    of a prompt that answers one turn end gives way to it as well (#2310, Review 2 of #2194 finding 1)."""
    if session_id in deliverer.wanted:
        return True
    waiting: tuple[str, ...] = queue.OPEN if handed else ("pending",)
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
        if session is None:
            return False
        if any(row.state in waiting for row in await queue.open_rows(conn, session_id)):
            return True
        return await queue.unrouted_recent(conn, session.task_id, HOLD_S)


PAUSED = frozenset({"suspended", "resuming"})
"""States in which `running_vm` hands nothing: the session is paused or on its way back, and never resumed for it."""


async def running_vm(deliverer: Any, session_id: str) -> Any:
    """The running VM of the session, never resumed: None when it is paused, resuming, ended or has no running VM (the
    hand-over of a prompt that answers one turn end, `modes.drivers.deliver` with `still`)."""
    async with deliverer.env.transaction() as conn:
        found = await records.get(conn, session_id)
    if found is None or found.state in records.FINAL or found.state in PAUSED:
        return None
    return await vm_running(deliverer.env, found)


async def wake_vm(deliverer: Any, session_id: str) -> Any:
    """The running VM of the session, resumed for the wake when it was paused (module docstring)."""
    env = deliverer.env
    async with env.transaction() as conn:
        found = await records.get(conn, session_id)
    if found is None or found.state in records.FINAL:
        return None
    if found.state == "suspended" and await deliverer.resumer.wake(found, reason=records.PLATFORM_WAKE) != RESUMED:
        return None
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    return None if current is None else await vm_running(env, current)


async def wake_aside(deliverer: Any, session: LocalSession) -> bool:
    """Resume the `suspended` session for a notice of the platform without its lock (module docstring); True when it
    resumed. A resume that must be tried again puts it back to `suspended` like `Resumer.wake`, under the lock and only
    while no delivery holds the lock and no instruction waits or was handed over: such a delivery resumes a `resuming`
    session itself, and its request may have reached the guest."""
    outcome = await deliverer.resumer.resume(session, reason=records.PLATFORM_WAKE)
    if outcome == RETRY and not deliverer.lock(session.id).locked():
        async with deliverer.lock(session.id):
            if not await instruction_waits(deliverer, session.id, handed=True):
                await deliverer.resumer.put_back(session)
    return bool(outcome == RESUMED)
