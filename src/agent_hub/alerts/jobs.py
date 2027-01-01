"""The jobs of the alerts area (ADR-027 section 4 `<area>/jobs.py:JOBS`, ADR-4754).

`alerts.evaluate` (every `INTERVAL_SECONDS`) measures what the platform's alert rules are written over
(`agent_hub.alerts.inputs`), judges every rule (`agent_hub.alerts.evaluate`) and stores the states, all in one
transaction; of several hub processes one evaluates at a time. A pass that fails stores nothing, so the rows turn stale
and no reader takes them for current.

`alerts.connections` judges one rule alone, `rules.DISCONNECTED`: a device that is certified, connects, loses its
connection or leaves is an event in the hub, so its signal wakes this job (`agent_hub.alerts.signals`, KONZEPT E-105)
and the state is stored within a second; the events of many devices at once are few passes
(`CONNECTIONS_SPACING_SECONDS`). Every other rule is written over figures the hub samples once a minute. A
violation fires by the mere passing of time: for a pending one the job wakes itself at that moment (`_wait`). Its own
interval does next to nothing, since `alerts.evaluate` is the safety net (`_missed`).

Wakes are no queue, and a change is stamped before its commit: a device can connect and be lost again between two
passes, or a pass can be later than a stamp it did not see. So no pass works out what happened since the one before.
Since when a device is lost is a fact of its stored times (`inputs.Presence.lost_at`), which every pass takes anew, and
the state follows from it alone (`agent_hub.alerts.evaluate`). A connection in between moves that begin, so a pending
violation waits again and a firing period ends, with the pass that stores so. Rows a hub of the release before wrote are
judged like all others.

All a pass says about connections comes from one read (`inputs.presences`): a change committed later belongs to the next
pass as a whole, whatever its stamp. The time of the pass is PostgreSQL's (`inputs.clock`), taken under the locks and
right before that read: a heartbeat the read does not hold may be newer than that time, so its device is not taken for
silent. All hub processes share that clock, and the history dates the end of a firing period by it. The presences are
stamped by the hub's clock, so the begin of a loss is off by the difference between the two. A loss stamped between
the time and the read begins a moment after the pass. ADR-4754 lists the orders of events with their results.

A short pass that changes nothing in the list stores nothing: a page is told of no such pass, so the row it shows would
end for it before the stored one. The whole pass renews every row and tells the new times. A row that had ended is news.

The first event of a hub without any row (a new or a restored database) is judged as well. The pass then stores the
other rules without data and already ended (`evaluate.unknown`), so the evaluation is shown as unknown until the first
pass of `alerts.evaluate`.

Both jobs write the rows of that rule, one after the other (`_turn`): `ROWS_LOCK` comes first, which the long pass waits
for and the short one only tries, then both try `EVALUATE_LOCK`, the only lock a hub of the release before takes. A
short pass that finds one of them taken comes back `BUSY_SECONDS` later; a long one leaves the pass out while such a hub
evaluates. Both take the time and read the connections and the rows after they have the locks, so none stores something
older over something newer.

After the commit every platform admin gets the frame `platform_alerts` with the times the whole list counts from and
until (those of its oldest row) and whether the list changed (`changed`): a page reads the list again on a change and
otherwise only knows that what it shows still holds. `alerts.connections` sends it on a change only. The frame names no
rule and no device. With the frame the commit also wakes the job that shows the firing alerts on the operations page
(`agent_hub.ops.ALERTS_JOB`, ADR-4753): after every pass of `alerts.evaluate`, and after one of `alerts.connections`
that changed the list. Nothing here notifies anybody else: an alert is delivered by the operator's monitoring alone.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Collection, Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.alerts import evaluate, inputs, rules
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.ops import ALERTS_JOB
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.alerts")
INTERVAL_SECONDS = 60.0
DELAY_SECONDS = 45.0
"""The first pass follows the first one of `storage.textfile`, whose measurement it reads."""
CONNECTIONS = "alerts.connections"
CONNECTIONS_SECONDS = 3600.0
CONNECTIONS_DELAY_SECONDS = 5.0
"""A connection that changed while no hub process ran is judged soon after the start."""
EVALUATE_LOCK = 4754_0001
ROWS_LOCK = 4754_0002
BUSY_SECONDS = 0.2
AHEAD_SECONDS = 1.0
"""The most a pass waits for PostgreSQL's clock (`_now`)."""
CONNECTIONS_SPACING_SECONDS = 0.2
"""The least time between the beginnings of two passes of `alerts.connections`: devices that reconnect together, as
after a start of the hub, are at most five passes and frames a second, never one each. Short enough that a change
reaches the operations page in under a second (`agent_hub.ops.SPACING_SECONDS`), also when its first pass has to come
back (`BUSY_SECONDS`)."""
SETTLES = timedelta(seconds=15)
"""How long `alerts.evaluate` leaves a connection change to the event path: its commit after the stamp, the spacing of
the job and a pass it has to wait for take about a second together. No proof: a longer delay is logged wrongly."""
MISSED_METRIC = "agent_alert_connection_missed_total"
"""One per device whose change `alerts.evaluate` found instead of the event path."""
FRAME = "platform_alerts"
ADMINS = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"

Rows = Mapping[evaluate.Key, evaluate.Row]
Presences = Mapping[str, inputs.Presence]


def run(context: Any) -> bool:
    """One pass of `alerts.evaluate` (module docstring); whether the list changed."""
    if context.config.textfile_dir is None:
        with context.pool.connection() as connection:
            inputs.measure(context, connection, context.clock())
    with transaction(context.pool) as connection:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (ROWS_LOCK,))
        if not _turn(connection, EVALUATE_LOCK):
            return False
        window = timedelta(seconds=context.config.device_online_seconds)
        before = evaluate.load(connection)
        now = _now(connection, before)  # before the read, never after it (module docstring)
        presences = inputs.presences(connection)
        found = inputs.read(connection, now, context.config, inputs.connections(presences, now, window))
        rows = evaluate.store(connection, evaluate.evaluate(rules.RULES, found, before, now), before)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    wake(ALERTS_JOB)
    for device in _missed(presences, before, now, window):
        LOG.warning("metric %s device=%s: the event path did not tell its change", MISSED_METRIC, device)
    changed = evaluate.changed(before, rows)
    _tell(admins, before, rows, changed=changed)
    _wait(rows, now)
    return changed


def run_connections(context: Any) -> bool:
    """One pass of `alerts.connections` (module docstring); whether the list changed."""
    with transaction(context.pool) as connection:
        if not (_turn(connection, ROWS_LOCK) and _turn(connection, EVALUATE_LOCK)):
            wake(CONNECTIONS, after=BUSY_SECONDS)
            return False
        window = timedelta(seconds=context.config.device_online_seconds)
        before = evaluate.load(connection)
        now = _now(connection, before)  # before the read, never after it (module docstring)
        presences = inputs.presences(connection)
        if not before:
            others = [rule for rule in rules.RULES if rule is not rules.DISCONNECTED]
            before = {row.key: row for row in evaluate.unknown(others, now)}
            evaluate.store(connection, before.values(), {})
        own = {key: row for key, row in before.items() if row.rule == rules.DISCONNECTED.id}
        found = rules.Inputs(None, {}, rules.Devices(inputs.connections(presences, now, window)))
        rows = evaluate.evaluate([rules.DISCONNECTED], found, own, now)
        ended = any(row.listed and row.stale_at < now for row in own.values())  # the page shows these as unknown
        changed = ended or evaluate.changed(own, rows)
        if changed:
            rows = evaluate.store(connection, rows, own)
            admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    if changed:
        wake(ALERTS_JOB)
        _tell(admins, before, rows, changed=True)
    _wait(rows, now)
    return changed


def _turn(connection: Any, lock: int) -> bool:
    """Take a lock of the writers until the end of the transaction, without waiting; whether it was free."""
    free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (lock,)).fetchone()
    assert free is not None  # one row, always
    return bool(free[0])


def _now(connection: Any, before: Rows) -> datetime:
    """The time of a pass, never before a firing period in the rows `before` began, so none ends before it begins: a hub
    of the release before begins one by its own clock, and the pass waits for what that is ahead, up to
    `AHEAD_SECONDS`."""
    now = inputs.clock(connection)
    begun = max((row.since for row in before.values() if row.state == "firing"), default=now)
    ahead = (begun - now).total_seconds()
    if not 0 < ahead <= AHEAD_SECONDS:
        return now
    time.sleep(ahead + 0.001)
    return inputs.clock(connection)


def _tell(admins: Collection[tuple[Any, ...]], before: Rows, rows: Collection[evaluate.Row], *, changed: bool) -> None:
    """The frame to the admins: the list counts as long as its oldest row does."""
    listed = [row for row in {**before, **{row.key: row for row in rows}}.values() if row.listed]
    times = {
        "evaluated_at": format_time(min(row.evaluated_at for row in listed)),
        "stale_at": format_time(min(row.stale_at for row in listed)),
        "changed": changed,
    }
    for (admin,) in admins:
        publish(Audience("user", admin), FRAME, times)


def _wait(rows: Collection[evaluate.Row], now: datetime) -> None:
    """Wake `alerts.connections` at the moment the next pending row has lasted the rule's `for`. One that is due only
    after the next two passes of `alerts.evaluate` is left to them, so a row has at most two such timers."""
    held = [(now - row.since).total_seconds() for row in _lost(rows) if row.state == "pending"]
    left = rules.DISCONNECTED.for_seconds - max(held, default=0.0)
    if held and left < 2 * INTERVAL_SECONDS:
        wake(CONNECTIONS, after=left + 0.05)


def _lost(rows: Collection[evaluate.Row]) -> list[evaluate.Row]:
    """The listed rows of the devices without a connection."""
    return [row for row in rows if row.rule == rules.DISCONNECTED.id and evaluate.active(row)]


def _device(row: evaluate.Row) -> str | None:
    """The ID of the device a row names, None for a stored label that is no ID: it must fail no pass."""
    try:
        return str(UUID(str(json.loads(row.labels).get("device"))))
    except ValueError:
        return None


def _missed(presences: Presences, before: Rows, now: datetime, window: timedelta) -> list[str]:
    """The devices that are lost, back or gone at `now` and were not so in the rows `before`, `SETTLES` or more after
    the event of that change: no pass of `alerts.connections` stored it. It counts less than was missed: changes between
    two passes that cancel each other leave no difference, a change a whole pass finds earlier is stored and differs no
    more, and with more than `evaluate.SERIES_MAX` lost devices one outside the list has no row: nobody knows whether
    one that is new to the list was lost before, and one that is back or gone without having been listed is not seen."""
    last = before.get((rules.DISCONNECTED.id, evaluate.RULE_ROW))
    if last is None:
        return []
    known = {device: row for row in _lost(before.values()) if (device := _device(row)) is not None}

    def changes() -> Iterator[tuple[str, datetime | None]]:
        for device, presence in presences.items():
            row = known.get(device)
            if presence.left_at is not None:
                yield device, presence.left_at if row is not None else None
            elif presence.stands(now, window):
                yield device, _returned_at(presence, row, window) if row is not None else None
            elif row is None and last.reason != rules.MORE_SERIES:
                yield device, presence.loss_told_at(window)

    return sorted(device for device, at in changes() if at is not None and at <= now - SETTLES)


def _returned_at(presence: inputs.Presence, row: evaluate.Row, window: timedelta) -> datetime | None:
    """When a device that was lost in `row` connected; None for a silent connection that is heard again: it began before
    the last heartbeat that row knew, and its return is no event."""
    begun = row.since if row.state == "pending" else row.since - timedelta(seconds=rules.DISCONNECTED.for_seconds)
    at = presence.connected_at
    return at if at is not None and at > begun - window else None


JOBS = (
    Job("alerts.evaluate", INTERVAL_SECONDS, run, initial_delay_seconds=DELAY_SECONDS),
    Job(
        CONNECTIONS,
        CONNECTIONS_SECONDS,
        run_connections,
        initial_delay_seconds=CONNECTIONS_DELAY_SECONDS,
        wakeable=True,
        spacing_seconds=CONNECTIONS_SPACING_SECONDS,
    ),
)
