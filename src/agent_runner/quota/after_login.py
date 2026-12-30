"""The quota of a subscription is read at once after its login (05-runner.md section 10.6).

A subscription that was just created or logged in again is measured by the login itself, not by the next round of the
task `quota`: `soon(context, owner)` runs one round of that task (`quota.tasks.Round`) as soon as this device knows the
new record version. The pollers read a version they have not read yet at once (`subscription.SubscriptionPoller`,
`further.FurtherPoller`, `program_quota.ProgramQuotaPoller`), so the read, its item and its log lines are those of the
regular round.

- **Called** after the owner's records were read again on the hub's change notice (the hint `credentials`,
  `credentials.hints`; the reconcile step `credentials`), and after this device stored a login itself, because the hub
  sends the writing device no notice (`login.requests`, `login.program_login`, `login.unattended`).
- **Which device reads**: only the one the hub named for the owner (`quota_poll_owners`), as in every round. The first
  subscription of an owner makes the hub name a device for it, and this device's last desired state is from before that:
  a central executor - the device that measures both programs wherever one is eligible - fetches the desired state anew
  (the start part of a reconcile run, `reconcile.engine.Engine.begin`) and reads when it names the owner. Any other
  device reads with its next regular round, for both programs.
- **Ahead of the rest** (`quota.ahead`): from the notice to the end of that round the pollers read only logins they have
  not read yet, so slow reads of other subscriptions do not hold the new one up.
- **One pass per daemon** (`ahead.Pass`) serves every notice: all owners that wait share one state read and one round.
  An owner waits until a round that reads it has begun (`Round.run` holds its lock), so a notice before that is covered
  by this round and one during the round gets the next. The pass runs in a task of its own (`after_limit.schedule`), so
  neither a hint, nor the reconcile, nor the answer to a login waits for it; without the task `quota` (a device that is
  not enrolled) nothing happens.
"""

from __future__ import annotations

from typing import Any

from agent_runner.central import role
from agent_runner.model.gateways import running_service
from agent_runner.quota import after_limit, ahead
from agent_runner.quota.further import owners
from agent_runner.reconcile.engine import engine_for


def _named(context: Any) -> set[str]:
    """The owners the last desired state names this device for."""
    service = running_service(context)
    return set(owners(None if service is None else service.env.desired))


async def _ask_hub(context: Any, waiting: set[str]) -> None:
    """The waiting owners the last desired state does not name wait on only when a newer one names them (module
    docstring); a notice that comes during the state read waits for the next one."""
    asked = waiting - _named(context)
    if not asked:
        return
    waiting -= asked
    engine = engine_for(context)
    if engine is None or not role.current(context):
        return
    await engine.begin()
    waiting |= asked & _named(context)


def _failed(context: Any, exc: Exception) -> None:
    """The next regular round reads what this pass could not."""
    context.log.write(f"runner.quota read_after_login_failed error={type(exc).__name__}\n")
    context.log.flush()


async def _serve(context: Any) -> None:
    found = ahead.of(context)
    due: set[str] = set()

    def begun() -> None:
        nonlocal due
        found.waiting -= _named(context)
        found.reading = True
        due = set()

    try:
        while found.waiting:
            try:
                await _ask_hub(context, found.waiting)
            except Exception as exc:
                _failed(context, exc)
            due = found.waiting & _named(context)
            if not due:
                continue  # nobody waits any more, or only a notice that came during the state read: asked for next
            try:
                await getattr(context, after_limit.ROUND).run(begun)
            except Exception as exc:
                found.waiting -= due  # empty once the round began; one that failed before is not tried in a circle
                _failed(context, exc)
            finally:
                found.reading = False
    finally:
        found.running = False


def soon(context: Any, owner: str) -> None:
    """Read the owner's new record versions now (module docstring)."""
    if getattr(context, after_limit.ROUND, None) is None:
        return
    found = ahead.of(context)
    found.waiting.add(owner)
    if not found.running:
        found.running = True
        after_limit.schedule(context, _serve(context))
