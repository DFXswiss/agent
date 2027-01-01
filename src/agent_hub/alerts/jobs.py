"""The job of the alerts area (ADR-027 section 4 `<area>/jobs.py:JOBS`, ADR-4754).

`alerts.evaluate` measures what the platform's alert rules are written over (`agent_hub.alerts.inputs`), judges every
rule (`agent_hub.alerts.evaluate`) and stores the states, all in one transaction; of several hub processes one evaluates
at a time (`EVALUATE_LOCK`), the others leave the pass out. A pass that fails stores nothing, so the rows turn stale and
no reader takes them for current.

A pass begins (KONZEPT E-105):

- **at once on an event**: a device came, went or counts no more (`agent_hub.alerts.signals`, `tell`). Where another
  process evaluates just then, which may have read before the event, the pass follows `BUSY_SECONDS` later;
- **when a pending violation has lasted its rule's `for`**, a moment the pass before knows (`evaluate.due_in`);
- **every `INTERVAL_SECONDS`** for the figures the hub samples, which announce nothing.

Until this process has measured its figures once, an event waits for the first pass (`DELAY_SECONDS`): judged without
them, every rule about a figure would lose its state after each start of the hub.

After the commit every platform admin gets the frame `platform_alerts` with the times of this evaluation and whether the
list changed (`changed`): a page reads the list again on a change and otherwise only knows that what it shows still
holds. The frame names no rule and no device. Nothing here notifies anybody else: an alert is delivered by the
operator's monitoring alone.
"""

from __future__ import annotations

import threading
from typing import Any

from agent_hub.alerts import evaluate, inputs, rules
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.storage import textfile
from agent_hub.stream.publish import Audience, publish

JOB = "alerts.evaluate"
INTERVAL_SECONDS = 60.0
DELAY_SECONDS = 45.0
"""The first pass follows the first one of `storage.textfile`, whose measurement it reads."""
BUSY_SECONDS = 0.2
DUE_MARGIN = 0.05
"""A pass that begins when a `for` ends begins this much later, so it never finds it a moment short."""
EVALUATE_LOCK = 4754_0001
FRAME = "platform_alerts"
ADMINS = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"
_TOLD = threading.Event()
"""An event no pass of this process has begun after yet."""


def tell() -> None:
    """Begin the next pass now, after the commit of an event the rules judge (module docstring)."""
    if textfile.LATEST.get("text"):
        _TOLD.set()
        wake(JOB)


def run(context: Any) -> bool:
    """One pass of `alerts.evaluate` (module docstring); whether the list changed."""
    told = _TOLD.is_set()
    _TOLD.clear()  # before anything is read: an event from here on brings a pass of its own
    now = context.clock()
    if context.config.textfile_dir is None and inputs.aged(now):
        with context.pool.connection() as connection:
            inputs.measure(context, connection, now)
    with transaction(context.pool) as connection:
        free = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (EVALUATE_LOCK,)).fetchone()
        assert free is not None  # one row, always
        if not free[0]:
            if told:
                _TOLD.set()
                wake(JOB, after=BUSY_SECONDS)
            return False
        before = evaluate.load(connection)
        found = inputs.read(connection, now, context.config)
        rows = evaluate.evaluate(rules.RULES, found, before, now)
        evaluate.store(connection, rows, now)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    changed = evaluate.changed(before, rows)
    times = {"evaluated_at": format_time(now), "stale_at": format_time(rows[0].stale_at), "changed": changed}
    for (admin,) in admins:
        publish(Audience("user", admin), FRAME, times)
    due = evaluate.due_in(rules.RULES, rows, now)
    if due is not None and due <= INTERVAL_SECONDS:
        wake(JOB, after=due + DUE_MARGIN)
    return changed


JOBS = (Job(JOB, INTERVAL_SECONDS, run, initial_delay_seconds=DELAY_SECONDS, wakeable=True),)
