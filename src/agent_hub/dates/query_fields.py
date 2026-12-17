"""The query fields of the dates (ADR-906 sections 5 and 6; work package WM-09), entries of the extension point
`<area>/query_fields.py` (`agent_hub.tasks.query`).

- `start` (alias `startdate`) and `due` (alias `duedate`): the start and the due date of a task, of the kind `day` - a
  calendar day without a time zone. A value is a day, now moved by a duration or a function of the reader's day; a
  duration and a function name the day of their instant in the request's time zone (`tz`), so `due < startOfDay()`
  asks for the tasks due before the reader's today. A task without the date has no value (`IS EMPTY`); the hub orders
  the list by both, a task without the date after those with one. The rows carry both (`start_date`, `due_date`), so a
  client evaluates a predicate over them in a client part too.
"""

from __future__ import annotations

from agent_hub.tasks.query import DAY, QueryField

FIELDS = {
    "start": QueryField(DAY, "t.start_date", nullable=True, row="start_date", order=True, aliases=("startdate",)),
    "due": QueryField(DAY, "t.due_date", nullable=True, row="due_date", order=True, aliases=("duedate",)),
}
