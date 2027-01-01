"""The jobs of the alerts area (ADR-027 section 4 `<area>/jobs.py:JOBS`, ADR-4754).

`alerts.evaluate` (every `INTERVAL_SECONDS`) measures what the platform's alert rules are written over
(`agent_hub.alerts.inputs`), judges every rule (`agent_hub.alerts.evaluate`) and stores the states, all in one
transaction; of several hub processes one evaluates at a time (`EVALUATE_LOCK`), the others leave the pass out. A pass
that fails stores nothing, so the rows turn stale and no reader takes them for current.

`alerts.connections` judges one rule alone, `rules.DISCONNECTED`: a device that is certified, connects, loses its
connection or leaves is an event in the hub, so its signal wakes this job (`agent_hub.alerts.signals`, KONZEPT E-105)
and the state is stored within a second; the events of many devices at once are few passes
(`CONNECTIONS_SPACING_SECONDS`). Every other rule is written over figures the hub samples once a minute. A
violation fires by the mere passing of time: for a pending one the job wakes itself at that moment (`_wait`). Its own
interval does next to nothing, since `alerts.evaluate` is the safety net. A connection change of an active device that
pass finds `SETTLES` after it happened is one no event told: it is stored, and logged as a defect (`MISSED_METRIC`).

Both jobs write the rows of that rule, one after the other (`ROWS_LOCK`): the short pass never waits for the long one
but comes back `BUSY_SECONDS` later, and the long one reads the connections after it has the lock, so none stores an
older connection over a newer one.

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
"""One per connection change `alerts.evaluate` found instead of the event path."""
FRAME = "platform_alerts"
ADMINS = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"
SETTLED = (
    "SELECT p.device_id::text FROM hub.device_presence p JOIN hub.device d ON d.id = p.device_id"
    " WHERE p.device_id = ANY(%s::uuid[]) AND d.state = 'active' AND coalesce(p.disconnected_at, p.connected_at) <= %s"
    " AND (p.disconnected_at IS NOT NULL OR p.last_heartbeat_at > %s)"
)
"""Of some devices the active ones whose connection began or ended long enough ago. A silent one has not ended yet: the
job `stream.presence_expire` ends it and tells so."""

Rows = Mapping[evaluate.Key, evaluate.Row]


def run(context: Any) -> bool:
    """One pass of `alerts.evaluate` (module docstring); whether the list changed."""
    now = context.clock()
    if context.config.textfile_dir is None:
        with context.pool.connection() as connection:
            inputs.measure(context, connection, now)
    with transaction(context.pool) as connection:
        free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (EVALUATE_LOCK,)).fetchone()
        assert free is not None  # one row, always
        if not free[0]:
            return False
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (ROWS_LOCK,))
        before = evaluate.load(connection)
        found = inputs.read(connection, now, context.config)
        rows = evaluate.evaluate(rules.RULES, found, before, now)
        evaluate.store(connection, rows, now)
        missed = _missed(connection, before, rows, now, context.config.device_online_seconds)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    wake(ALERTS_JOB)
    for device in missed:
        LOG.warning("metric %s device=%s: the event path did not tell its connection", MISSED_METRIC, device)
    changed = evaluate.changed(before, rows)
    _tell(admins, before, rows, changed=changed)
    _wait(rows, now)
    return changed


def run_connections(context: Any) -> bool:
    """One pass of `alerts.connections` (module docstring); whether the list changed."""
    now = context.clock()
    with transaction(context.pool) as connection:
        free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (ROWS_LOCK,)).fetchone()
        assert free is not None  # one row, always
        if not free[0]:
            wake(CONNECTIONS, after=BUSY_SECONDS)
            return False
        before = evaluate.load(connection)
        if (rules.DISCONNECTED.id, evaluate.RULE_ROW) not in before:
            return False  # the first pass of `alerts.evaluate` begins the list, with every rule
        own = {key: row for key, row in before.items() if row.rule == rules.DISCONNECTED.id}
        connected = inputs.connected(connection, now, context.config.device_online_seconds)
        found = rules.Inputs(None, {}, rules.Devices(connected))
        rows = evaluate.evaluate([rules.DISCONNECTED], found, own, now)
        evaluate.store(connection, rows, now)
        changed = evaluate.changed(own, rows)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall() if changed else []
    if changed:
        wake(ALERTS_JOB)
    _tell(admins, before, rows, changed=changed)
    _wait(rows, now)
    return changed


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


def _missed(
    connection: Any, before: Rows, rows: Collection[evaluate.Row], now: datetime, online_seconds: int
) -> list[str]:
    """The devices whose connection changed without an event (module docstring)."""
    if (rules.DISCONNECTED.id, evaluate.RULE_ROW) not in before:
        return []
    changed = {row.labels for row in _lost(before.values())} ^ {row.labels for row in _lost(rows)}
    if not changed:
        return []
    devices = sorted(json.loads(labels)["device"] for labels in changed)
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
