"""How long a start of a session is without a decision (#4724; 08-monitoring.md section 3).

A start is decided right where it is asked for, or by the scheduler's worker right after the answer. Two kinds of it can
be late, each measured from the time the start was due:

- `order`: a child on a device without its access order, or whose start an open row of `hub.access_pending` holds
  (`agent_hub.sessions.first_start.found`);
- `placement`: a session a request left for the scheduler's worker (`agent_hub.scheduler.core.AFTER_ANSWER`) that no
  pass has judged yet: it waits without a device and its task names no reason. A session that waits for a device, for
  access or for room names that reason, so it is decided and none of these.

The job `sessions.first_start` measures before each of its passes, so a start is seen before the pass repairs it, and
keeps the measurements in the memory of the process (`STATE`, as `agent_hub.scheduler.delivery.STATE`). The textfile,
written once a minute, names the longest wait of the last `ALARM_SECONDS` per kind (`lines`), on which the alert rule
`agent-hub-start-undecided` fires.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
ORDER, PLACEMENT = "order", "placement"
"""The kinds of a late decision (module docstring)."""
KINDS = (ORDER, PLACEMENT)
ALARM_SECONDS = 240
"""How long a measurement counts for the alarm: four writes of the textfile, whose rule fires after two minutes."""

UNJUDGED_SQL = (
    "SELECT min(GREATEST(s.created_at, COALESCE(s.not_before, s.created_at)))"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.device_id IS NULL AND s.state = 'requested' AND s.parent_session_id IS NULL"
    " AND (s.not_before IS NULL OR s.not_before <= %s) AND t.state = 'scheduling' AND t.state_reason IS NULL"
)
"""When the oldest start was due that the scheduler's worker has not judged yet, among the waiting main sessions alone
(`session_waiting_ordinary`), each task by its primary key."""


def unjudged(connection: Connection, now: datetime) -> datetime | None:
    """When the oldest start of the kind `placement` was due, None without one."""
    row = connection.execute(UNJUDGED_SQL, (now,)).fetchone()
    return None if row is None else row[0]


class State:
    """The measurements of this hub process within `ALARM_SECONDS`."""

    def __init__(self) -> None:
        self._recent: tuple[tuple[datetime, Mapping[str, float]], ...] = ()

    def keep(self, now: datetime, due: Mapping[str, datetime | None]) -> None:
        """Add a measurement: per kind the time its oldest undecided start was due. The tuple is replaced as one
        object, so a reader on another thread sees the old one or the new one."""
        waits = {kind: max(0.0, (now - since).total_seconds()) for kind, since in due.items() if since is not None}
        since = now - timedelta(seconds=ALARM_SECONDS)
        self._recent = (*(item for item in self._recent if item[0] >= since), (now, waits))

    def worst(self, now: datetime) -> dict[str, float]:
        """Per kind the longest wait measured within the last `ALARM_SECONDS`, 0 without one."""
        since = now - timedelta(seconds=ALARM_SECONDS)
        recent = [waits for at, waits in self._recent if at >= since]
        return {kind: max((waits.get(kind, 0.0) for waits in recent), default=0.0) for kind in KINDS}


STATE = State()
"""The measurements the textfile reads."""


def lines(state: State, now: datetime) -> list[str]:
    """The series of the hub's textfile: both kinds always, 0 while no start is without a decision."""
    return [
        "# HELP agent_hub_start_undecided_seconds Longest time a start was without a decision, last 4 minutes.",
        "# TYPE agent_hub_start_undecided_seconds gauge",
        *(
            f'agent_hub_start_undecided_seconds{{kind="{kind}"}} {round(seconds, 3)}'
            for kind, seconds in state.worst(now).items()
        ),
    ]
