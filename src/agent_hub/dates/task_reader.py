"""`overdue` of the per-reader object (`agent_hub.tasks.reader`, `<area>/task_reader.py:FIELDS`; ADR-906 section 5,
work package WM-09).

A task is overdue for a reader when it is in no `completed` status and its due date lies before the reader's day: the
day of the time zone the request names (`tz`), UTC without one (`agent_hub.tasks.reader.Reading.day`; ADR-906 section
12, invariant 15). A task without a due date and a completed task are never overdue, whatever the day. The state
depends on the reader's day, so it stands in the per-reader object and never in the row, which is the same for every
reader; every task of an answer has it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from uuid import UUID

from agent_hub.tasks import reader
from agent_hub.tasks.reader import Connection


def overdue(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, bool]:
    """Whether each task is overdue on the reader's day (module docstring), in one statement for the page."""
    today = reader.current().day
    found = connection.execute(
        "SELECT id, COALESCE(due_date < %s AND status <> 'completed', FALSE) FROM hub.task WHERE id = ANY(%s::uuid[])",
        (today, list(tasks)),
    ).fetchall()
    return {row[0]: bool(row[1]) for row in found}


FIELDS = {"overdue": overdue}
