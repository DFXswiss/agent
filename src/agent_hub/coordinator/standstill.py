"""The pull requests that stand still by a defect of the hub, for its textfile (ADR-1417, addenda "The hub leads every
pull request", "A review needs no fresh read" and "One failing pull request stops no other").

The machine calls two states an error of the hub: a wait without a named reason for `machine.SILENT_AFTER` (`silent`),
and a review job or light checks that have not started within `machine.LATE_AFTER` (`machine.State.late`: `review_late`,
`light_late`). A decision that keeps failing leaves the old state as it is, so the state does not show it: the fourth
cause, `step_failed`, counts the failures that reached `failing.LIMIT` in a row (`failing.FAILED`). The hub audits
each cause once, when it begins. `measured` counts those that last, from the driver state alone, so a restart of the hub
forgets none and one that ended is gone with the next write of the file. The first three count only while the hub leads
the workgroup of the task (`hubleads.on`): when the leading is switched off, a mode the hub switched on stays on until
`coordinator.withdraw` has run and one a person chose for good, and the state names them until the next decision, so
the setting itself ends them. A decision can fail for every task in the mode, so the fourth counts with and without the
leading.

The job `storage.textfile` writes the gauge `agent_hub_coordinator_standstill`, a line per cause, also with 0; the alert
rule `agent-hub-coordinator-standstill` fires once the count of a cause stays above 0 for 5 minutes. The one statement
is measured by the row `WORK coordinator.standstill` of the response times (ADR-1191 section 6, `measured-work.csv`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import psycopg

from . import failing, hubleads, machine, store

NAME = "agent_hub_coordinator_standstill"
CAUSES = (machine.SILENT, store.REVIEW_LATE, store.LIGHT_LATE, failing.STEP_FAILED)
"""The label `cause`: the words of the audit row (`store._rows`, `store._failed_rows`)."""

_OBJECT = "CASE WHEN jsonb_typeof(tm.driver_state -> '{key}') = 'object' THEN tm.driver_state -> '{key}' END"
"""The object the driver state keeps under `key`, NULL for anything else: a state that is not in its form makes the
decision of its task fail, so it must not make the statement fail that counts this failure."""
_COUNTS = (
    "SELECT count(*) FILTER (WHERE s.state ->> 'wait_reason' = %(silent)s),"
    " count(*) FILTER (WHERE s.state ->> 'late' <> %(light)s),"
    " count(*) FILTER (WHERE s.state ->> 'late' = %(light)s),"
    " count(*) FILTER (WHERE s.failed)"
    " FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id"
    # the state of the task's newest pull request and of every one kept beside it, both only while the hub leads the
    # workgroup now, and each failure that is shown
    " CROSS JOIN LATERAL (SELECT k.state, false AS failed FROM (SELECT tm.driver_state AS state"
    f" UNION ALL SELECT o.value FROM jsonb_each({_OBJECT.format(key=store.OTHERS)}) o) k"
    f" WHERE {hubleads.on('t.wg_id')}"
    f" UNION ALL SELECT NULL, true FROM jsonb_each({_OBJECT.format(key=failing.FAILED)}) f"
    # a whole number alone is a count, as in `failing._count`
    " WHERE CASE WHEN jsonb_typeof(f.value -> 'count') = 'number' AND f.value ->> 'count' ~ '^[0-9]+$'"
    " THEN (f.value ->> 'count')::numeric >= %(limit)s ELSE false END) s"
    " WHERE tm.mode = %(mode)s AND tm.state = 'on' AND t.state <> 'closed'"
)
"""The counts in the order of `CAUSES`, of the tasks the sweep decides (`store.candidates`)."""


def measured(connection: psycopg.Connection[Any]) -> dict[str, int]:
    """The pull requests that stand still now, by cause; one with several causes, for example silent and late, counts
    for each. `step_failed` counts the kept failures, so one of the whole task (`failing.SHARED`) counts once however
    many pull requests it has, and so does one of the newest pull request without a name (`failing.NEWEST`)."""
    named = {"silent": machine.SILENT, "light": machine.LIGHT_MISSING, "mode": store.MODE, "limit": failing.LIMIT}
    row = cast(tuple[int, ...], connection.execute(_COUNTS, named).fetchone())  # an aggregate has one row always
    return dict(zip(CAUSES, row, strict=True))


def lines(found: Mapping[str, int]) -> list[str]:
    """The gauge in the Prometheus text format, a line per cause."""
    return [
        f"# HELP {NAME} Pull requests the hub leads that stand still by a defect of the hub, by cause (ADR-1417).",
        f"# TYPE {NAME} gauge",
        *(f'{NAME}{{cause="{cause}"}} {found.get(cause, 0)}' for cause in CAUSES),
    ]
