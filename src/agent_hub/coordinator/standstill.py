"""The pull requests that stand still by a defect of the hub, for its textfile (ADR-1417, addenda "The hub leads every
pull request" and "A review needs no fresh read").

The machine calls two states an error of the hub: a wait without a named reason for `machine.SILENT_AFTER` (`silent`),
and a review job or light checks that have not started within `machine.LATE_AFTER` (`machine.State.late`: `review_late`,
`light_late`). `store.step` logs and audits each once, when it begins. `measured` counts those that last, from the kept
states alone, so a restart of the hub forgets none and one that ended is gone with the next write of the file. Only a
hub that leads names either state (`machine.decide`), so without one every count is 0.

The job `storage.textfile` writes the gauge `agent_hub_coordinator_standstill`, a line per cause, also with 0; the alert
rule `agent-hub-coordinator-standstill` fires once the count of a cause stays above 0 for 5 minutes. The one statement
is measured by the row `WORK coordinator.standstill` of the response times (ADR-1191 section 6, `measured-work.csv`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import psycopg

from . import machine, store

NAME = "agent_hub_coordinator_standstill"
CAUSES = (machine.SILENT, store.REVIEW_LATE, store.LIGHT_LATE)
"""The label `cause`: the words of the audit row (`store._rows`)."""

_COUNTS = (
    "SELECT count(*) FILTER (WHERE s.state ->> 'wait_reason' = %(silent)s),"
    " count(*) FILTER (WHERE s.state ->> 'late' <> %(light)s),"
    " count(*) FILTER (WHERE s.state ->> 'late' = %(light)s)"
    " FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id"
    # the state of the task's newest pull request and of every one kept beside it
    " CROSS JOIN LATERAL (SELECT tm.driver_state AS state UNION ALL SELECT o.value FROM"
    f" jsonb_each(coalesce(tm.driver_state -> '{store.OTHERS}', '{{}}'::jsonb)) o) s"
    " WHERE tm.mode = %(mode)s AND tm.state = 'on' AND t.state <> 'closed'"
)
"""The counts in the order of `CAUSES`, of the tasks the sweep decides (`store.candidates`)."""


def measured(connection: psycopg.Connection[Any]) -> dict[str, int]:
    """The pull requests that stand still now, by cause; one that is silent and late counts for both."""
    named = {"silent": machine.SILENT, "light": machine.LIGHT_MISSING, "mode": store.MODE}
    row = cast(tuple[int, ...], connection.execute(_COUNTS, named).fetchone())  # an aggregate has one row always
    return dict(zip(CAUSES, row, strict=True))


def lines(found: Mapping[str, int]) -> list[str]:
    """The gauge in the Prometheus text format, a line per cause."""
    return [
        f"# HELP {NAME} Pull requests the hub leads that stand still by a defect of the hub, by cause (ADR-1417).",
        f"# TYPE {NAME} gauge",
        *(f'{NAME}{{cause="{cause}"}} {found.get(cause, 0)}' for cause in CAUSES),
    ]
