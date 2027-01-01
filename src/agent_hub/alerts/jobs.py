"""The job of the alerts area (ADR-027 section 4 `<area>/jobs.py:JOBS`, ADR-4754).

`alerts.evaluate` (every `INTERVAL_SECONDS`) measures what the platform's alert rules are written over
(`agent_hub.alerts.inputs`), judges every rule (`agent_hub.alerts.evaluate`) and stores the states, all in one
transaction; of several hub processes one evaluates at a time (`EVALUATE_LOCK`), the others leave the pass out. A pass
that fails stores nothing, so the rows turn stale and no reader takes them for current.

After the commit every platform admin gets the frame `platform_alerts` with the times of this evaluation and whether the
list changed (`changed`): a page reads the list again on a change and otherwise only knows that what it shows still
holds. The frame names no rule and no device. The commit also wakes the job that shows the firing alerts on the
operations page (`agent_hub.ops.ALERTS_JOB`, ADR-4753). Nothing here notifies anybody else: an alert is delivered by the
operator's monitoring alone.
"""

from __future__ import annotations

from typing import Any

from agent_hub.alerts import evaluate, inputs, rules
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.ops import ALERTS_JOB
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.stream.publish import Audience, publish

INTERVAL_SECONDS = 60.0
DELAY_SECONDS = 45.0
"""The first pass follows the first one of `storage.textfile`, whose measurement it reads."""
EVALUATE_LOCK = 4754_0001
FRAME = "platform_alerts"
ADMINS = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"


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
        before = evaluate.load(connection)
        found = inputs.read(connection, now, context.config)
        rows = evaluate.evaluate(rules.RULES, found, before, now)
        evaluate.store(connection, rows, now)
        admins = connection.execute(ADMINS, (list(ADMIN_ROLES),)).fetchall()
    wake(ALERTS_JOB)
    changed = evaluate.changed(before, rows)
    times = {"evaluated_at": format_time(now), "stale_at": format_time(rows[0].stale_at), "changed": changed}
    for (admin,) in admins:
        publish(Audience("user", admin), FRAME, times)
    return changed


JOBS = (Job("alerts.evaluate", INTERVAL_SECONDS, run, initial_delay_seconds=DELAY_SECONDS),)
