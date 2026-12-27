"""A resting main session that never takes its job is replaced (ADR-3370; `agent_hub.coordinator.store.wake`).

The device of a resting session takes a job within seconds, resumes the session where it is suspended, and reports the
delivery. A session that rests for `machine.TAKE_WAIT` beside its undelivered job does not come back by itself: before
ADR-3370 the hub told its device once more and then waited without an end, because the session never counted as gone.
`replaced` ends it and starts the task's next main session, as the watchdog does for a person's prompt no session takes
(`agent_hub.failover.watchdog`, "A prompt that is never delivered").

No session is replaced that

- does something, or whose task has a running session or a pending operation: its result wakes the session;
- holds its prompts on purpose: a credit or budget stop or a model-quota wait (`watchdog.HOLDS_SQL`), which end by an
  event of their own;
- has been resting for less than the bound: a device that is away only briefly keeps its session, and one that is away
  for longer loses it to `agent_hub.failover.sweep` first, where another device can take it;
- rests on a device below the minimum runner version for less than `outdated.GRACE`: the hub lists it no job until its
  runner is updated, and then the session takes the job in place (ADR-1299 section 3);
- could not be started again: the placement is decided first, on another device the failover may move the session to
  (never from an organization's own device to a DFX device, ADR-087 section 3), else on the same one (`_in_place`);
  without one the session stays, its device is told again and the next pass decides anew.

There is never a second session beside it: the caller holds the task's prompt lock, the audit lock and the task's row,
every live session of the task is locked here, and the old one is `stopped` in the same transaction. Its device gets
the hint `reconcile`, stops it and uploads its last checkpoint; a late report of the old session about the job is
answered `404`, because it is no longer the task's newest one (`agent_hub.notices.coordinator.outcome`). The new session
continues the conversation from the checkpoint and takes over the prompts the old one did not deliver
(`prompts.OPEN_PULL_REASON`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg

from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

if TYPE_CHECKING:
    from agent_hub.scheduler.core import Decision

Connection = psycopg.Connection[Any]


def _holds(connection: Connection, task: TaskRow, session: UUID, now: datetime) -> bool:
    """The session holds its prompts on purpose, by the watchdog's own rule (module docstring)."""
    from agent_hub.billing import credit  # noqa: PLC0415 - as in `replaced`
    from agent_hub.failover import watchdog  # noqa: PLC0415 - as in `replaced`

    holds, quota = cast(
        tuple[bool, bool],
        connection.execute(
            f"SELECT {watchdog.HOLDS_SQL}, {watchdog.QUOTA_PAUSED} FROM hub.session s WHERE s.id = %s",
            (list(watchdog.HOLDING_REASONS), session),
        ).fetchone(),
    )
    return holds or (quota and credit.exhausted(connection, task.org_id, now))


def _updating(connection: Connection, device: UUID, now: datetime, online_seconds: int) -> bool:
    """The device is online below the minimum runner version, and for less than `outdated.GRACE` (module docstring)."""
    from agent_hub.failover import outdated  # noqa: PLC0415 - as in `replaced`

    below = str(device) in outdated.devices(connection, now, online_seconds)
    return below and str(device) not in outdated.devices(connection, now, online_seconds, moving=True)


def _in_place(connection: Connection, task: TaskRow, device: UUID, now: datetime, online_seconds: int) -> Decision:
    """The scheduler's decision (`load.decide`) with the session's own device as the only candidate: another device is
    `sweep.target`'s to name, which keeps an organization's own work on its own devices."""
    from agent_hub.scheduler import load  # noqa: PLC0415 - as in `replaced`

    pin = load.task_pin(connection, task.id)
    found = load.for_model(
        connection,
        load.inputs(
            connection, task.wg_id, now, online_seconds, pin=pin, owner=task.owner_id, task=task.id, reserved_now=False
        ),
        load.task_model(connection, task.id),
    )
    own = [item for item in found.candidates if item.device_id == str(device)]
    keyed = load.with_monitor_keys(connection, own, task.wg_id, task.id)
    return load.choose_reaching(
        connection,
        load.refreshed(connection, keyed),
        task.wg_id,
        task.owner_id,
        task=task.id,
        now=now,
        preferred=found.preferred,
    )


def replaced(
    connection: Connection,
    task: TaskRow,
    main: tuple[Any, ...],
    ordered: datetime,
    now: datetime,
    *,
    bound: timedelta,
    online_seconds: int,
    effects: Effects,
) -> UUID | None:
    """The main session started in place of the resting one `main` (`store.Newest`) that did not take the job ordered
    at `ordered` within `bound`; None while it stays (module docstring)."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module
    from agent_hub.failover import sweep  # noqa: PLC0415 - the failover area imports the scheduler and the sessions
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - it imports the coordinator
    from agent_hub.scheduler.core import Placement  # noqa: PLC0415 - as above
    from agent_hub.sessions import prompts, recovery  # noqa: PLC0415 - as above

    session, state, device, rested = main
    if state not in store.TURN_ENDED or device is None or rested is None or now - max(ordered, rested) <= bound:
        return None
    if store.operating(connection, task.id) or _holds(connection, task, session, now):
        return None
    if _updating(connection, device, now, online_seconds):
        return None
    live = sweep._live(connection, task.id)  # locked; None while another writer holds one of them
    if live is None or any(item.state not in store.QUIET for item in live):
        return None
    kind, owner = cast(
        tuple[str, UUID | None],
        connection.execute("SELECT kind, owner_org FROM hub.device WHERE id = %s", (device,)).fetchone(),
    )
    source = sweep.Failed(str(device), kind, None if owner is None else str(owner), now)
    decision: Decision | None = sweep.target(connection, task, source, now, online_seconds)
    decision = decision or _in_place(connection, task, device, now, online_seconds)
    if not isinstance(decision, Placement):
        return None
    there = [item for item in live if item.device_id == str(device)]
    for item in there:
        sweep.end(connection, task, item, now, effects, reason=recovery.STALLED)
    sweep.end_operations(connection, [item.id for item in there], now, effects)
    prompts.carry_over(connection, task, session, now, effects, by_device=False, create=False)
    effects.hint(str(device), sweep.RECONCILE_HINT, {})
    return openpulls.start_main(connection, task, now, online_seconds, effects, decided=decision)
