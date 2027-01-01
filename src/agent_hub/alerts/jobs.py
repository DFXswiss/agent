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
interval does next to nothing, since `alerts.evaluate` is the safety net. A device that came, left or changed its
connection and that pass finds `SETTLES` later is one no event told: it is stored, and logged as a defect
(`MISSED_METRIC`).

Wakes are no queue: a device that connects and is lost again before a pass reads it gives one pass, which finds it lost
as before. So each pass notes with the row of a lost device what it saw of it (`inputs.Presence.seen`), and a device
with another note than the pass before left was connected in between: both jobs store the end of that violation, which
closes the period in which it fired, and the new one begins anew (`_over`). No time of the presence is compared with one
of a pass for this: a change is stamped before its commit, so a pass may be later than the stamp and not have seen it.

The state of a connection and this note come from one read (`inputs.presences`): a change committed later belongs to the
next pass as a whole, whatever its stamp. The time of the pass is taken right before that read, by the hub's clock,
which also stamps the presence rows: a heartbeat the read does not hold may be newer than that time, so its device is
not taken for silent. PostgreSQL's clock would be a second one. ADR-4754 lists every order of events with its result.

A short pass that finds nothing new stores no row again: a page is told of no such pass, so the row it shows would end
for it before the stored one. The whole pass renews every row and tells the new times. A row that had ended is news.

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
from collections.abc import Collection, Mapping
from dataclasses import replace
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
CONNECTIONS_SPACING_SECONDS = 0.2
"""The least time between the beginnings of two passes of `alerts.connections`: devices that reconnect together, as
after a start of the hub, are at most five passes and frames a second, never one each. Short enough that a change
reaches the operations page in under a second (`agent_hub.ops.SPACING_SECONDS`), also when its first pass has to come
back (`BUSY_SECONDS`)."""
SETTLES = timedelta(seconds=15)
"""How long `alerts.evaluate` leaves a connection change to the event path."""
MISSED_METRIC = "agent_alert_connection_missed_total"
"""One per device whose change `alerts.evaluate` found instead of the event path."""
FRAME = "platform_alerts"
ADMINS = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"
SETTLED = (
    "SELECT d.id::text FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE d.id = ANY(%s::uuid[]) AND CASE WHEN d.state <> 'active' THEN coalesce(d.retired_at, d.updated_at)"
    " WHEN p.device_id IS NULL THEN d.updated_at ELSE coalesce(p.disconnected_at, p.connected_at) END <= %s"
    " AND (d.state <> 'active' OR p.device_id IS NULL OR p.disconnected_at IS NOT NULL OR p.last_heartbeat_at > %s)"
    " ORDER BY d.id"
)
"""Of some devices those whose last change is long enough ago: of one that left, when it left; of one that never
connected, when it was certified; else when its connection began or ended. A silent one has not ended yet: the job
`stream.presence_expire` ends it and tells so."""

Rows = Mapping[evaluate.Key, evaluate.Row]


def run(context: Any) -> bool:
    """One pass of `alerts.evaluate` (module docstring); whether the list changed."""
    if context.config.textfile_dir is None:
        with context.pool.connection() as connection:
            inputs.measure(context, connection, context.clock())
    with transaction(context.pool) as connection:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (ROWS_LOCK,))
        if not _turn(connection, EVALUATE_LOCK):
            return False
        online = context.config.device_online_seconds
        now = context.clock()  # before the read, never after it (module docstring)
        presences = inputs.presences(connection)
        before = evaluate.load(connection)
        found = inputs.read(connection, now, context.config, inputs.connected(presences, now, online))
        over = _over(presences, before, now)
        rows = _noted(presences, evaluate.evaluate(rules.RULES, found, {**before, **over}, now))
        evaluate.store(connection, over.values())
        evaluate.store(connection, rows)
        missed = _missed(connection, before, over, rows, now, online_seconds=online)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    wake(ALERTS_JOB)
    for device in missed:
        LOG.warning("metric %s device=%s: the event path did not tell its change", MISSED_METRIC, device)
    changed = evaluate.changed(before, [*over.values(), *rows])
    _tell(admins, {**before, **over}, rows, changed=changed)
    _wait(rows, now)
    return changed


def run_connections(context: Any) -> bool:
    """One pass of `alerts.connections` (module docstring); whether the list changed."""
    with transaction(context.pool) as connection:
        if not (_turn(connection, ROWS_LOCK) and _turn(connection, EVALUATE_LOCK)):
            wake(CONNECTIONS, after=BUSY_SECONDS)
            return False
        online = context.config.device_online_seconds
        now = context.clock()  # before the read, never after it (module docstring)
        presences = inputs.presences(connection)
        before = evaluate.load(connection)
        if not before:
            others = [rule for rule in rules.RULES if rule is not rules.DISCONNECTED]
            before = {row.key: row for row in evaluate.unknown(others, now)}
            evaluate.store(connection, before.values())
        own = {key: row for key, row in before.items() if row.rule == rules.DISCONNECTED.id}
        found = rules.Inputs(None, {}, rules.Devices(inputs.connected(presences, now, online)))
        over = _over(presences, own, now)
        rows = _noted(presences, evaluate.evaluate([rules.DISCONNECTED], found, {**own, **over}, now))
        ended = any(row.listed and row.stale_at < now for row in own.values())  # the page shows these as unknown
        changed = ended or evaluate.changed(own, [*over.values(), *rows])
        evaluate.store(connection, over.values())
        evaluate.store(connection, rows if changed else [row for row in rows if evaluate.new(own, row)])
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall() if changed else []
    if changed:
        wake(ALERTS_JOB)
    _tell(admins, {**before, **over}, rows, changed=changed)
    _wait(rows, now)
    return changed


def _turn(connection: Any, lock: int) -> bool:
    """Take a lock of the writers until the end of the transaction, without waiting; whether it was free."""
    free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (lock,)).fetchone()
    assert free is not None  # one row, always
    return bool(free[0])


def _over(presences: Mapping[str, inputs.Presence], before: Rows, now: datetime) -> dict[evaluate.Key, evaluate.Row]:
    """The violations that ended although their device may be lost again: it was connected after the pass that stored
    them read it (module docstring). A row of the release before has no note and ends by the state alone."""
    found = ((row, presences.get(_device(row) or "")) for row in _lost(before.values()) if row.seen is not None)
    return {row.key: evaluate.over(row, now) for row, presence in found if presence and presence.seen != row.seen}


def _noted(presences: Mapping[str, inputs.Presence], rows: Collection[evaluate.Row]) -> list[evaluate.Row]:
    """The rows of a pass, those of the lost devices with what it saw of them."""
    lost = ((row.key, presences.get(_device(row) or "")) for row in _lost(rows))
    seen = {key: presence.seen for key, presence in lost if presence is not None}
    return [replace(row, seen=seen.get(row.key)) for row in rows]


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
    held = [(now - row.since).total_seconds() for row in _lost(rows) if row.listed and row.state == "pending"]
    left = rules.DISCONNECTED.for_seconds - max(held, default=0.0)
    if held and left < 2 * INTERVAL_SECONDS:
        wake(CONNECTIONS, after=left + 0.05)


def _lost(rows: Collection[evaluate.Row]) -> list[evaluate.Row]:
    """The rows of the devices without a connection, those the list has no room for included."""
    return [row for row in rows if row.rule == rules.DISCONNECTED.id and (evaluate.active(row) or evaluate.waits(row))]


def _device(row: evaluate.Row) -> str | None:
    """The ID of the device a row names, None for a stored label that is no ID: it must fail no pass."""
    try:
        return str(UUID(str(json.loads(row.labels).get("device"))))
    except ValueError:
        return None


def _missed(
    connection: Any, before: Rows, over: Rows, rows: Collection[evaluate.Row], now: datetime, *, online_seconds: int
) -> list[str]:
    """The devices that changed without an event (module docstring). Every lost device has a row, also where the list has
    no room for it, so one that only moves up in the list did not change."""
    last = before.get((rules.DISCONNECTED.id, evaluate.RULE_ROW))
    if last is None:
        return []
    known = _lost(before.values())
    changed = {_device(row) for row in known} ^ {_device(row) for row in _lost(rows)}
    if last.reason == rules.MORE_SERIES and all(row.listed for row in known):
        # a hub of the release before stored that evaluation: it kept no row of a device the list had no room for
        changed &= {_device(row) for row in known}
    changed |= {_device(row) for row in over.values()}
    devices = sorted(device for device in changed if device is not None)
    if not devices:
        return []
    settled = (now - SETTLES, now - timedelta(seconds=online_seconds))
    return [device for (device,) in connection.execute(SETTLED, (devices, *settled)).fetchall()]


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
