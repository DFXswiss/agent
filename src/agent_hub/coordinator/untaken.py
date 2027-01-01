"""A resting main session that never takes its job is replaced (ADR-3370; `agent_hub.coordinator.store.wake`).

The device of a resting session takes a job within seconds, resumes the session where it is suspended, and reports the
delivery. A session that rests for `machine.TAKE_WAIT` beside its undelivered job does not come back by itself: before
ADR-3370 the hub told its device once more and then waited without an end, because the session never counted as gone.
`replaced` ends it and starts the task's next main session, as the watchdog does for a person's prompt no session takes
(`agent_hub.failover.watchdog`, "A prompt that is never delivered").

No session is replaced that

- does something, or has a pending operation of its own, whose end wakes it - for at most `machine.CHECKS_WAIT` after
  the order (ADR-4700). The work of its subagents does not count: with several pull requests one of them nearly always
  runs, and the session was never replaced. Those on its device end with it, as with every ended session. A session
  whose turn hangs (`store.hung`) counts as resting and is replaced at once: it takes no job in place. All this holds
  only while the hub leads (`leads`, the setting this pass read, never the one stored with the job); without it every
  pending operation and every running subagent of the task keeps the session without an end, as before ADR-4700, no
  turn hangs, and the job names nothing that keeps it;
- has been resting for less than the bound, counted from the end of its newest turn (`_RESTED`), so a resume that fails
  again and again does not restart it: a device that is away only briefly keeps its session, and one that is away
  for longer loses it to `agent_hub.failover.sweep` first, where another device can take it;
- could not take the job for `DELIVERY_BOUND` without a break (`Order.able_since`, `able`). The time starts again after
  everything that kept the job from it: a model-quota wait, a credit or budget stop (`_holds`), a runner below the
  minimum version for less than `outdated.GRACE`, which is listed no job (ADR-1299 section 3), an outage of
  `DELIVERY_BOUND` or longer, an operation of its own. The job names what keeps the session (`Order.held`), which the
  audit and the next step show. It also starts again when the newest contact of the device a pass saw
  (`Order.able_seen`) is older than `DELIVERY_BOUND`: no pass ran, none saw the outage, or stale facts hid the job that
  long (`machine.hidden`), so the hub cannot tell whether the session could take the job. A hold that began and ended
  between two passes that judge the session, or while the job was hidden, is not seen: a short one starts nothing again.
  Only a device back less than `DELIVERY_BOUND` after that contact, and at most `DELIVERY_BOUND` ago, keeps the time,
  also when it was lost again since: its outage was shorter, whenever the pass runs (`_watched`). So a session gets this
  time to take the job in place, also when the order is hours old. Stale facts that hid the job for a shorter time do
  not stop the time, so the job may have been listed for less than all of it (ADR-3478 point 9). A resume alone keeps
  the time (`resuming`), however long it takes and however often it fails; everything that starts the time again in rest
  does so during it as well;
- rests on a device that is offline or connected less than `DELIVERY_BOUND` ago: a runner that restarts fetches the job
  by itself soon after its connection. A connection that keeps breaking while the passes watch it holds the session no
  longer than `outdated.GRACE` and `DELIVERY_BOUND` after `able_since` (`_steady`), so no job rests without an end;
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

from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg

from agent_hub.coordinator import machine
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.supervision.rules import DELIVERY_BOUND

if TYPE_CHECKING:
    from agent_hub.coordinator.machine import Order
    from agent_hub.coordinator.store import Once
    from agent_hub.scheduler.core import Decision

Connection = psycopg.Connection[Any]
_RESTED = (
    "SELECT min(t.received_at) FROM hub.session_transition t WHERE t.session_id = %(session)s"
    " AND t.state IN ('idle', 'suspended') AND t.seq > COALESCE((SELECT max(w.seq) FROM hub.session_transition w"
    " WHERE w.session_id = %(session)s AND w.state = 'working'), 0)"
)
"""When the session came to rest after its newest turn, or first when it never had one (the table's primary key)."""
_CONTACT = (
    "SELECT p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, COALESCE(p.disconnected_at, p.last_heartbeat_at),"
    " p.connected_at FROM hub.device_presence p WHERE p.device_id = %s"
)
"""Whether the device is online, its last contact and when it connected."""
_OWN_WORK = (
    "SELECT EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = %s AND o.session_id = %s"
    " AND o.state IN ('accepted', 'executing'))"
)
"""An operation of the session has not ended (`openpulls.store.PENDING_OPERATIONS`), through the partial index
`operation_task_running`."""
SEEN_STEP = timedelta(minutes=5)
"""How far `Order.able_seen` may lag behind a device that stays online: every change of the job is a write of the mode's
row, which the hub keeps in its history."""


def _holds(connection: Connection, task: TaskRow, session: UUID, now: datetime) -> bool:
    """The session holds its prompts on purpose (module docstring): its model-quota wait, by the watchdog's rule, or a
    credit or budget stop while the credit or the day's budget is really used up. The reason of the stop alone is no
    hold: it stays on a resting session after the stop is over."""
    from agent_hub.billing import credit  # noqa: PLC0415 - as in `replaced`
    from agent_hub.failover import watchdog  # noqa: PLC0415 - as in `replaced`
    from agent_hub.usage import binding, budget  # noqa: PLC0415 - as in `replaced`

    waits, reason = cast(
        tuple[bool, str | None],
        connection.execute(
            f"SELECT {watchdog.HOLDS_SQL}, s.state_reason FROM hub.session s WHERE s.id = %s", ([], session)
        ).fetchone(),
    )
    if waits:
        return True
    if reason in ("credit_exhausted", "model_quota_exhausted"):
        return credit.exhausted(connection, task.org_id, now)
    limit = binding.budget_limit() if reason == "budget_exceeded" else None
    return limit is not None and not budget.available(connection, task.org_id, now, limit)


def _updating(connection: Connection, device: UUID, now: datetime, online_seconds: int) -> bool:
    """The device is online below the minimum runner version, and for less than `outdated.GRACE` (module docstring)."""
    from agent_hub.failover import outdated  # noqa: PLC0415 - as in `replaced`

    below = str(device) in outdated.devices(connection, now, online_seconds)
    return below and str(device) not in outdated.devices(connection, now, online_seconds, moving=True)


def _due(connection: Connection, main: tuple[Any, ...], ordered: datetime, bound: timedelta) -> datetime | None:
    """When the resting session `main` has rested for `bound` beside the job ordered at `ordered`; None while it does
    not rest."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module

    session, state, device, _changed = main
    if state not in store.TURN_ENDED or device is None:
        return None
    [rested] = cast(tuple[datetime | None], connection.execute(_RESTED, {"session": session}).fetchone())
    return None if rested is None else max(ordered, rested) + bound


def _watched(connection: Connection, order: Order, device: UUID | None, now: datetime, online_seconds: int) -> Order:
    """The job with this pass's contact of the session's device, in rest and during a resume alike (`able`).
    `Order.able_seen` is the newest contact a pass saw, at most `SEEN_STEP` behind while the device stays online. More
    than `DELIVERY_BOUND` after it the time starts again - except when the device's newest return, itself at most
    `DELIVERY_BOUND` ago, came less than `DELIVERY_BOUND` after that contact: then the outage was short and only this
    pass came late, also when the device was lost again since. A short outage changes nothing: it starts no time and
    ends none. One of `DELIVERY_BOUND` or longer ends the time, and it starts again once the device is back."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module
    from agent_hub.scheduler import load  # noqa: PLC0415 - as in `replaced`

    unable = replace(order, able_since=None, able_seen=None)
    row = connection.execute(_CONTACT, (load.online_after(now, online_seconds), device)).fetchone()
    if row is None or (not row[0] and row[1] <= now - DELIVERY_BOUND):
        return unable
    online, last, connected = row
    seen = order.able_seen
    long = seen is not None and connected >= seen + DELIVERY_BOUND  # also at a pass in the moment of the return
    returned = seen is not None and seen < connected and connected >= now - DELIVERY_BOUND
    if seen is None or long or (now - seen > DELIVERY_BOUND and not returned):
        return replace(order, able_since=now, able_seen=now) if online else unable
    # the last contact of a broken connection exactly, so the length of its outage is right
    contact = now if online else store.in_ms(last)
    newer = contact >= seen + SEEN_STEP if online else contact > seen
    return replace(order, able_seen=contact) if newer else order


def able(
    connection: Connection,
    task: TaskRow,
    main: tuple[Any, ...],
    order: Order,
    now: datetime,
    *,
    bound: timedelta,
    online_seconds: int,
    leads: bool,
    once: Once,
) -> Order:
    """The job after this pass (module docstring), with `Order.able_since`: since when the resting session `main` could
    have taken it without a break, at most `DELIVERY_BOUND` before the end of `bound`; None while something keeps the
    job from it. While the session resumes, a time that runs is judged as in rest: what keeps the job from the session
    ends it, and the device's contact goes on being recorded (`_watched`), so a resume of any length alone keeps it. A
    time that does not run yet starts only in rest, and only there it is asked whether the session is due (`_due`).
    `Order.held` names what keeps the job from a session that is due, only while the hub `leads`; one of the time the
    hub led is cleared without it. It also names the turn of a session that did not take the job within
    `DELIVERY_BOUND` (`machine.SESSION_BUSY`): one that hangs takes none until `store.hung` ends it, and nothing else
    says so meanwhile. A job that waits for the end of that turn has a name of its own (`Order.parked`)."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module

    _session, state, device, _changed = main
    order = order if leads else replace(order, held=None)
    unable = replace(order, able_since=None, able_seen=None, held=None)
    if state == "resuming":
        if order.able_since is None:
            return order
    else:
        due = _due(connection, main, order.at, bound)
        if due is None or now <= due - DELIVERY_BOUND:
            turn = leads and state == store.WORKING and not order.parked
            late = now - (order.offered or order.at) > DELIVERY_BOUND
            return replace(unable, held=machine.SESSION_BUSY if turn and late else None)
    held = _held(connection, task, main, order, now, online_seconds=online_seconds, leads=leads, once=once)
    if held is not None:
        return replace(unable, held=held if leads else None)
    watched = _watched(connection, order, device, now, online_seconds)
    return replace(watched, held=machine.SESSION_OFFLINE if leads and watched.able_since is None else None)


def _held(
    connection: Connection,
    task: TaskRow,
    main: tuple[Any, ...],
    order: Order,
    now: datetime,
    *,
    online_seconds: int,
    leads: bool,
    once: Once,
) -> str | None:
    """What keeps the job from the session `main` besides its device's connection (one of `machine.TAKE_HOLDS`); None
    when nothing does. An operation of its own does so for at most `machine.CHECKS_WAIT` after the order: one that never
    ends holds no pull request without an end. Where the hub does not lead (`leads`) every operation and every running
    subagent of the task does, without an end."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module

    session, _state, device, _changed = main
    if not leads:
        if once(store.operating, connection, task.id) or once(store.helpers_of, connection, task.id)[0] is not None:
            return machine.SESSION_BUSY
    elif now - (order.offered or order.at) <= machine.CHECKS_WAIT:
        [works] = cast(tuple[bool], connection.execute(_OWN_WORK, (task.id, session)).fetchone())
        if works:
            return machine.SESSION_BUSY
    if _holds(connection, task, session, now):
        return machine.SESSION_PAUSED
    return machine.SESSION_UPDATING if _updating(connection, device, now, online_seconds) else None


def _steady(connection: Connection, device: UUID, since: datetime, now: datetime, online_seconds: int) -> bool:
    """The device has been connected for `DELIVERY_BOUND`, or its connection has kept breaking for so long after
    `since` (`Order.able_since`) that it holds the session no more (module docstring). The passes watched the device
    all that time: `_watched` starts `since` again after a gap."""
    from agent_hub.failover import outdated  # noqa: PLC0415 - as in `replaced`
    from agent_hub.scheduler import load  # noqa: PLC0415 - as in `replaced`

    if now > since + outdated.GRACE + DELIVERY_BOUND:
        return True
    row = connection.execute(_CONTACT, (load.online_after(now, online_seconds), device)).fetchone()
    return row is not None and bool(row[0] and row[2] <= now - DELIVERY_BOUND)


def ripe(
    connection: Connection, main: tuple[Any, ...], order: Order, now: datetime, *, bound: timedelta, online_seconds: int
) -> bool:
    """The resting session `main` did not take the job `order` within `bound`, though it could for `DELIVERY_BOUND`
    (`order.able_since`, this pass's): it is to be replaced (`replaced`). Read without a lock."""
    since, due = order.able_since, _due(connection, main, order.at, bound)
    if since is None or due is None or now <= due or now < since + DELIVERY_BOUND:
        return False
    return _steady(connection, main[2], since, now, online_seconds)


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
    order: Order,
    now: datetime,
    *,
    bound: timedelta,
    online_seconds: int,
    effects: Effects,
    leads: bool,
    hung: bool = False,
) -> UUID | str | None:
    """The main session started in place of the resting one `main` (`store.Newest`) that did not take the job `order`
    (`ripe`), or at once in place of one whose turn hangs (`hung`), either asked once more under the caller's locks;
    what keeps the hub from the start of one that is due (`machine.NO_DEVICE`, only while the hub `leads`), None while
    it stays (module docstring)."""
    from agent_hub.coordinator import store  # noqa: PLC0415 - it imports this module
    from agent_hub.failover import sweep  # noqa: PLC0415 - the failover area imports the scheduler and the sessions
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - it imports the coordinator
    from agent_hub.scheduler.core import Placement  # noqa: PLC0415 - as above
    from agent_hub.sessions import prompts, recovery  # noqa: PLC0415 - as above

    session, state, device, _changed = main
    due = (
        store.hung(connection, main, now)
        if hung
        else ripe(connection, main, order, now, bound=bound, online_seconds=online_seconds)
    )
    if not due:
        return None
    live = sweep._live(connection, task.id)  # locked; None while another writer holds one of them
    if live is None or (session, state) not in [(item.id, item.state) for item in live]:
        return None  # the session changed since `main` was read
    if not leads and any(item.state not in store.QUIET for item in live):
        return None  # a subagent began since `able` read them
    kind, owner = cast(
        tuple[str, UUID | None],
        connection.execute("SELECT kind, owner_org FROM hub.device WHERE id = %s", (device,)).fetchone(),
    )
    source = sweep.Failed(str(device), kind, None if owner is None else str(owner), now)
    decision: Decision | None = sweep.target(connection, task, source, now, online_seconds)
    decision = decision or _in_place(connection, task, device, now, online_seconds)
    if not isinstance(decision, Placement):
        return machine.NO_DEVICE if leads else None
    there = [item for item in live if item.device_id == str(device)]
    for item in there:
        sweep.end(connection, task, item, now, effects, reason=recovery.STALLED)
    sweep.end_operations(connection, [item.id for item in there], now, effects)
    prompts.carry_over(connection, task, session, now, effects, by_device=False, create=False)
    effects.hint(str(device), sweep.RECONCILE_HINT, {})
    return openpulls.start_main(connection, task, now, online_seconds, effects, decided=decision)
