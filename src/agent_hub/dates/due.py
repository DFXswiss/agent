"""The due-day job (ADR-906 section 9; work package WM-09): the one job that finds the tasks whose due day is reached,
sends the notification of a due day and records the event for the rules of section 8.

**The day.** The job runs without a reader, so its day is the UTC day of the hub's clock (ADR-906 section 12,
invariant 15). A task's due day is reached on the UTC day that equals its `due_date`. Only that day counts: a task
whose due day passed while the job did not run (the hub was down that whole day) is not told on a later day, because
that would be the wrong day.

**One step** (`step`), in one transaction: the open tasks (in no `completed` status) whose due date is today and that
have no row of today in `hub.task_due_day` get one - at most `BATCH` of them, in the order of the index
`task_due_open` -; the insert takes a row another run committed meanwhile as present (`ON CONFLICT DO NOTHING`), and
only the rows this step inserted go on. For each of them:

- the notification `task.due` (`agent_hub.dates.notification_kinds`, reference the day) to the person the task is
  assigned to, through the mechanism of WM-16a (`agent_hub.notifications.work.notify`, no acting person): only while
  that person reads the task now, has not switched the preference `due` off, and the feature is on - a task without a
  person tells nobody;
- one audit row `task.due` `{day, notified}` of the hub on the task (`notified`: the number of rows written, 0 or 1).

The row of `hub.task_due_day` is the record of "once" and the event a rule of section 8 consumes (WM-14: the trigger
"a due day reached" reads it through its audit row `task.due` of the same transaction, in the order of the audit
chain, `agent_hub.automation.engine`; `at` is this job's clock taken before the insert, so its order is not the order
of the commits). Two runs at once insert each task and day
once - the second waits for the first's commit on the key and then inserts nothing -, and a run that ends with a
crash rolls its step back whole, so the next run does that step again: every task is told exactly once per due day.

**A pass** (`run`, the job `dates.due`) makes at most `PASS_STEPS` steps, so its work is bounded; what is left is done
by the next pass. While the feature `work_management` is off the job does nothing (ADR-906 section 12, invariant 10):
no row, no notification, no audit row. The rows of a step are published after its commit.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

import psycopg

from agent_hub.audit.chain import append_audits
from agent_hub.dates.notification_kinds import TASK_DUE
from agent_hub.db.pool import transaction
from agent_hub.features import WORK_MANAGEMENT, Switches
from agent_hub.notifications import work
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.sessions.taskstate import HUB, TaskRow, audit_row

LOG = logging.getLogger("agent_hub.dates")
Connection = psycopg.Connection[Any]
BATCH = 200
"""The tasks one step records at most."""
PASS_STEPS = 10
"""The steps of one pass: at most 2000 tasks per pass."""
INTERVAL_SECONDS = 300.0
"""The time between two passes: a due day is told within five minutes after 00:00 UTC, and a due date set to the
current day within five minutes after it was set."""


def today(now: datetime) -> date:
    """The hub's day without a reader: the UTC day of `now`."""
    return now.astimezone(UTC).date()


def step(connection: Connection, switches: Switches, now: datetime) -> tuple[list[Notification], int]:
    """One step (module docstring): the notifications written and the number of tasks recorded."""
    day = today(now)
    inserted = [
        row[0]
        for row in connection.execute(
            "INSERT INTO hub.task_due_day (task_id, day, org_id, wg_id, at)"
            " SELECT t.id, %s, t.org_id, t.wg_id, %s FROM hub.task t"
            " WHERE t.due_date = %s AND t.status <> 'completed'"
            " AND NOT EXISTS (SELECT 1 FROM hub.task_due_day d WHERE d.task_id = t.id AND d.day = %s)"
            " ORDER BY t.due_date, t.id LIMIT %s"
            " ON CONFLICT (task_id, day) DO NOTHING RETURNING task_id",
            (day, now, day, day, BATCH),
        ).fetchall()
    ]
    if not inserted:
        return [], 0
    found = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason, assignee_id FROM hub.task"
        " WHERE id = ANY(%s::uuid[]) ORDER BY id",
        (inserted,),
    ).fetchall()
    written: list[Notification] = []
    audited = []
    for row in found:
        task, assignee = TaskRow(*row[:6]), row[6]
        told = work.notify(
            connection,
            switches,
            TASK_DUE,
            task,
            [assignee] if assignee is not None else [],
            actor=None,
            now=now,
            ref=day.isoformat(),
        )
        written += told
        audited.append(audit_row(HUB, "task.due", task, now, detail={"day": day.isoformat(), "notified": len(told)}))
    append_audits(connection, audited)
    return written, len(inserted)


def run(context: Any) -> int:
    """One pass of the job `dates.due` (module docstring); the number of tasks recorded (logged when there were
    some)."""
    switches: Switches = context.config.features
    if not switches.enabled(WORK_MANAGEMENT):
        return 0
    total = 0
    for _ in range(PASS_STEPS):
        with transaction(context.pool) as connection:
            written, count = step(connection, switches, context.clock())
        publish_rows(written, context.pool)
        if not count:
            break
        total += count
    if total:
        LOG.info("dates.due recorded=%d", total)
    return total
