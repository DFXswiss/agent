"""How long a start of a session is without a decision (#4724; 08-monitoring.md section 3).

A start is decided right where it is asked for, or by the scheduler's worker right after the answer. Two kinds of it can
be late, each measured from the time the start was due:

- `order`: a child on a device without its access order, or whose start an open row of `hub.access_pending` holds
  (`agent_hub.sessions.first_start.found`);
- `placement`: a main session without a device that no pass of the scheduler has judged yet. Either a request left it
  for the scheduler's worker (`agent_hub.scheduler.core.AFTER_ANSWER`), so its task names no reason, or it is an
  automatic attempt whose time has come (`agent_hub.sessions.recovery`), so its task still says that it waits for that
  time. A session that waits for a device, for access or for room names that reason, so it is decided and none of these.

An attempt is due at its time (`session.not_before`), but never before this process measured for the first time: the
time the hub did not run is no start that stands still, and a deployment raises no alarm. An attempt a person ended the
wait of (`recovery.hurry`) has no such time any more and is not counted.

The waits come from two sources, kept in the memory of the process (`STATE`, as `agent_hub.scheduler.delivery.STATE`):

- the job `sessions.first_start` measures before each of its passes, so a start is seen before the pass repairs it;
- whoever decides a late start tells how long it had waited (`State.decided`, #5159). The job looks every 5 s, so a
  start that waits 11 s may be seen at 4 s and 9 s and be decided before the next look.

The textfile, written once a minute, names the longest wait of the last `ALARM_SECONDS` per kind (`lines`), on which the
alert rule `agent-hub-start-undecided` fires. A hub that does not measure any more knows of no wait, which is not the
same as none: it names the kinds somebody decided lately and no 0 for the others, and the age of its newest measurement,
on which the rule `agent-hub-start-unmeasured` fires (#5159).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
ORDER, PLACEMENT = "order", "placement"
"""The kinds of a late decision (module docstring)."""
KINDS = (ORDER, PLACEMENT)
ALARM_SECONDS = 240
"""How long a measurement counts for the alarm: four writes of the textfile, whose rule fires at the first one."""
ATTEMPT = "recovering"
"""The reason of a task whose automatic attempt waits for its time (`agent_hub.sessions.recovery.WAITING`)."""

_DUE = (
    "GREATEST(s.created_at, s.not_before, CASE WHEN t.state_reason IS NOT NULL THEN %s::timestamptz END)"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.device_id IS NULL AND s.state = 'requested' AND s.parent_session_id IS NULL"
    " AND (s.not_before IS NULL OR s.not_before <= %s)"
    f" AND (t.state_reason IS NULL OR (t.state_reason = '{ATTEMPT}' AND s.not_before IS NOT NULL))"
)
"""When an undecided main session was due; its first value is the first measurement of this process (module
docstring)."""
UNJUDGED_SQL = f"SELECT min(due) FROM (SELECT {_DUE} AND t.state = 'scheduling') AS undecided (due)"
"""When the oldest start was due that the scheduler has not judged yet, among the waiting main sessions alone
(`session_waiting_ordinary`), each task by its primary key."""
DUE_SQL = f"SELECT {_DUE} AND s.id = %s"
"""The same of one session, by its primary key; no row for a session that is decided."""


class State:
    """What this hub process measured and decided within `ALARM_SECONDS`. The decisions come from the threads of the
    scheduler and of the jobs, the textfile reads on another one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recent: list[tuple[datetime, str, float]] = []
        """The waits above 0, each with its time and its kind."""
        self._first: datetime | None = None
        self._newest: datetime | None = None

    def first(self, now: datetime) -> datetime:
        """The time of the first measurement of this process, `now` before it."""
        return now if self._first is None else self._first

    def _add(self, now: datetime, waits: Mapping[str, datetime]) -> None:
        since = now - timedelta(seconds=ALARM_SECONDS)
        kept = [item for item in self._recent if item[0] >= since]
        found = [(now, kind, (now - due).total_seconds()) for kind, due in waits.items() if due < now]
        self._recent = kept + found

    def keep(self, now: datetime, due: Mapping[str, datetime | None]) -> None:
        """A measurement of the job: per kind the time its oldest undecided start was due."""
        with self._lock:
            self._first = self._first or now
            self._newest = now
            self._add(now, {kind: since for kind, since in due.items() if since is not None})

    def decided(self, kind: str, due: datetime, now: datetime) -> None:
        """A start of `kind` that was due at `due` is decided at `now`. It says nothing about the other starts, so it is
        no measurement (`age`)."""
        with self._lock:
            self._add(now, {kind: due})

    def age(self, now: datetime) -> float | None:
        """The seconds since the newest measurement of the job, None before the first one."""
        newest = self._newest
        return None if newest is None else max(0.0, (now - newest).total_seconds())

    def worst(self, now: datetime) -> dict[str, float]:
        """Per kind the longest wait of the last `ALARM_SECONDS`. 0 for a kind without one while the job measures; once
        its newest measurement is older than that, such a kind is left out, since nobody knows."""
        since, age = now - timedelta(seconds=ALARM_SECONDS), self.age(now)
        found = dict.fromkeys(KINDS, 0.0) if age is not None and age <= ALARM_SECONDS else {}
        with self._lock:
            recent = self._recent
        for at, kind, seconds in recent:
            if at >= since:
                found[kind] = max(seconds, found.get(kind, 0.0))
        return found


STATE = State()
"""What the textfile reads."""


def unjudged(connection: Connection, now: datetime) -> datetime | None:
    """When the oldest start of the kind `placement` was due, None without one."""
    row = connection.execute(UNJUDGED_SQL, (STATE.first(now), now)).fetchone()
    return None if row is None else row[0]


def judged(connection: Connection, session_id: UUID, now: datetime) -> None:
    """The scheduler decides the main session `session_id`, whose task and session rows the caller holds, now: keep how
    long it was without a decision (`State.decided`). Before the decision is written, while the task still names what it
    waited for. When the caller's transaction is rolled back the start did wait that long all the same."""
    row = connection.execute(DUE_SQL, (STATE.first(now), now, session_id)).fetchone()
    if row is not None:
        STATE.decided(PLACEMENT, row[0], now)


def lines(state: State, now: datetime) -> list[str]:
    """The series of the hub's textfile (module docstring)."""
    age = state.age(now)
    return [
        "# HELP agent_hub_start_undecided_seconds Longest time a start was without a decision, last 4 minutes.",
        "# TYPE agent_hub_start_undecided_seconds gauge",
        *(
            f'agent_hub_start_undecided_seconds{{kind="{kind}"}} {round(seconds, 3)}'
            for kind, seconds in state.worst(now).items()
        ),
        "# HELP agent_hub_start_measured_age_seconds Age of the newest measurement of the starts without a decision.",
        "# TYPE agent_hub_start_measured_age_seconds gauge",
        *([] if age is None else [f"agent_hub_start_measured_age_seconds {round(age, 3)}"]),
    ]
