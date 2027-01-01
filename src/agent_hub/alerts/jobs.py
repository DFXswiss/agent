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
as before. Its presence row still says that it was connected after the violation began - its last sign of life is too
new for the silence, its end too late for the loss the violation is about - so that violation ended: both jobs store
the end, which closes the period in which it fired, and the new violation begins anew (`_over`). The begin of the
connection would not do: it is stamped before its commit, so a pass may judge the device after that time and not see it.
The state of a connection and this past come from one read (`inputs.presences`), and the time of the pass is taken after
it: a change committed later belongs to the next pass as a whole.

The first event of a hub without any row (a new or a restored database) is judged as well. The pass then stores the
other rules without data and already ended (`evaluate.unknown`), so the evaluation is shown as unknown until the first
pass of `alerts.evaluate`.

Both jobs write the rows of that rule, one after the other (`_turn`): `ROWS_LOCK` comes first, which the long pass waits
for and the short one only tries, then both try `EVALUATE_LOCK`, the only lock a hub of the release before takes. A
short pass that finds one of them taken comes back `BUSY_SECONDS` later; a long one leaves the pass out while such a hub
evaluates. Both read the connections, take the time and read the rows after they have the locks, so none stores
something older over something newer.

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
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.alerts import evaluate, inputs, rules
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.ops import ALERTS_JOB, told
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
    " CROSS JOIN LATERAL (SELECT CASE WHEN d.state <> 'active' THEN coalesce(d.retired_at, d.updated_at)"
    " WHEN p.device_id IS NULL THEN d.updated_at ELSE coalesce(p.disconnected_at, p.connected_at) END AS at) c"
    " WHERE d.id = ANY(%s::uuid[]) AND c.at <= %s AND (d.id <> ALL(%s::uuid[]) OR c.at > %s)"
    " AND (d.state <> 'active' OR p.device_id IS NULL OR p.disconnected_at IS NOT NULL OR p.last_heartbeat_at > %s)"
    " ORDER BY d.id"
)
"""Of some devices those whose last change is long enough ago, and for some of these also after a given time: of one
that left, when it left; of one that never connected, when it was certified; else when its connection began or ended. A
silent one has not ended yet: the job `stream.presence_expire` ends it and tells so."""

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
        presences = inputs.presences(connection)
        now = context.clock()
        before = evaluate.load(connection)
        found = inputs.read(connection, now, context.config, inputs.connected(presences, now, online))
        over = _over(presences, before, now, online)
        rows = evaluate.evaluate(rules.RULES, found, {**before, **over}, now)
        evaluate.store(connection, over.values())
        evaluate.store(connection, rows)
        missed = _missed(connection, before, over, rows, now, online_seconds=online)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    told.tell(ALERTS_JOB)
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
        presences = inputs.presences(connection)
        now = context.clock()
        before = evaluate.load(connection)
        if not before:
            others = [rule for rule in rules.RULES if rule is not rules.DISCONNECTED]
            before = {row.key: row for row in evaluate.unknown(others, now)}
            evaluate.store(connection, before.values())
        own = {key: row for key, row in before.items() if row.rule == rules.DISCONNECTED.id}
        found = rules.Inputs(None, {}, rules.Devices(inputs.connected(presences, now, online)))
        over = _over(presences, own, now, online)
        rows = evaluate.evaluate([rules.DISCONNECTED], found, {**own, **over}, now)
        evaluate.store(connection, over.values())
        evaluate.store(connection, rows)
        changed = evaluate.changed(own, [*over.values(), *rows])
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall() if changed else []
    if changed:
        told.tell(ALERTS_JOB)
    _tell(admins, {**before, **over}, rows, changed=changed)
    _wait(rows, now)
    return changed


def _turn(connection: Any, lock: int) -> bool:
    """Take a lock of the writers until the end of the transaction, without waiting; whether it was free."""
    free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (lock,)).fetchone()
    assert free is not None  # one row, always
    return bool(free[0])


def _over(
    presences: Mapping[str, inputs.Presence], before: Rows, now: datetime, online_seconds: int
) -> dict[evaluate.Key, evaluate.Row]:
    """The listed violations that ended although their device may be lost again: it was connected after they began
    (module docstring)."""
    found = ((row, presences.get(_device(row) or "")) for row in _lost(before.values()))
    ended = [row for row, presence in found if presence is not None and presence.stood(row.since, online_seconds)]
    return {row.key: evaluate.over(row, now) for row in ended}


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
    return [row for row in rows if row.rule == rules.DISCONNECTED.id and row.listed and row.labels != evaluate.RULE_ROW]


def _device(row: evaluate.Row) -> str | None:
    """The ID of the device a row names, None for a stored label that is no ID: it must fail no pass."""
    try:
        return str(UUID(str(json.loads(row.labels).get("device"))))
    except ValueError:
        return None


def _missed(
    connection: Any, before: Rows, over: Rows, rows: Collection[evaluate.Row], now: datetime, *, online_seconds: int
) -> list[str]:
    """The devices that changed without an event (module docstring). Where the list had no room for every lost device,
    one that is new in it may only have moved up: it counts when its own change is later than the last evaluation."""
    last = before.get((rules.DISCONNECTED.id, evaluate.RULE_ROW))
    if last is None:
        return []
    listed = {_device(row) for row in _lost(before.values())}
    lost = {_device(row) for row in _lost(rows)}
    changed = (listed ^ lost) | {_device(row) for row in over.values()}
    devices = sorted(device for device in changed if device is not None)
    if not devices:
        return []
    moved = [device for device in devices if device not in listed] if last.reason == rules.MORE_SERIES else []
    online = now - timedelta(seconds=online_seconds)
    found = connection.execute(SETTLED, (devices, now - SETTLES, moved, last.evaluated_at, online)).fetchall()
    return [device for (device,) in found]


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
