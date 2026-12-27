"""The quota of a subscription is read at once after its login (05-runner.md section 10.6).

A subscription that was just created or logged in again is measured by the login itself, not by the next round of the
task `quota`: `soon(context, owner)` runs one round of that task (`quota.tasks.Round`) as soon as this device knows the
new record version. The pollers read a version they have not read yet at once (`further.FurtherPoller`,
`program_quota.ProgramQuotaPoller`), so the read, its item and its log lines are those of the regular round.

- **Called** after the owner's records were read again on the hub's change notice (the hint `credentials`,
  `credentials.hints`; the reconcile step `credentials`), and after this device stored a login itself, because the hub
  sends the writing device no notice (`login.requests`, `login.program_login`, `login.unattended`).
- **Which device reads**: only the one the hub named for the owner (`quota_poll_owners`), as in every round. The first
  subscription of an owner makes the hub name a device for it, and this device's last desired state is from before that:
  a central executor - the only device that measures the second program, and the first program's wherever one is
  eligible - fetches the desired state anew (the start part of a reconcile run, `reconcile.engine.Engine.begin`) and
  reads when it names the owner. Any other device reads with its next regular round.
- One round per owner waits at a time: a notice that comes while one waits is covered by it. It runs in a task of its
  own (`after_limit.schedule`), so neither a hint, nor the reconcile, nor the answer to a login waits for it; without
  the task `quota` (a device that is not enrolled) nothing happens.
"""

from __future__ import annotations

from typing import Any

from agent_runner.central import role
from agent_runner.model.gateways import running_service
from agent_runner.quota import after_limit
from agent_runner.quota.further import owners
from agent_runner.reconcile.engine import engine_for

ATTRIBUTE = "quota_after_login"


def _waiting(context: Any) -> set[str]:
    """The owners whose round has not begun yet (one set per daemon)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, set):
        return found
    created: set[str] = set()
    setattr(context, ATTRIBUTE, created)
    return created


def _named(context: Any, owner: str) -> bool:
    """The last desired state names this device for the owner."""
    service = running_service(context)
    return owner in owners(None if service is None else service.env.desired)


async def _measured_here(context: Any, owner: str) -> bool:
    """This device measures the owner, by a newer desired state when the last one does not say so (module docstring)."""
    if _named(context, owner):
        return True
    engine = engine_for(context)
    if engine is None or not role.current(context):
        return False
    await engine.begin()
    return _named(context, owner)


async def _read(context: Any, owner: str) -> None:
    try:
        try:
            measured = await _measured_here(context, owner)
        finally:
            _waiting(context).discard(owner)
        if measured:
            await getattr(context, after_limit.ROUND).run()
    except Exception as exc:  # the next regular round reads it
        context.log.write(f"runner.quota read_after_login_failed owner={owner} error={type(exc).__name__}\n")
        context.log.flush()


def soon(context: Any, owner: str) -> None:
    """Read the owner's new record versions now (module docstring)."""
    waiting = _waiting(context)
    if getattr(context, after_limit.ROUND, None) is None or owner in waiting:
        return
    waiting.add(owner)
    after_limit.schedule(context, _read(context, owner))
