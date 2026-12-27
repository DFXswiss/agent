"""The nightly start of the measuring runs (ADR-2852 point 2): the job `measuring.night` starts one run per measured
repository and night, in every organization that has set the task of its runs.

- The night is the calendar day in Europe/Zurich, and its window is `FROM` to `UNTIL` o'clock there. When the clocks go
  forward at 02:00 the window begins at 03:00; when they go back the hour comes twice, and the night has its run
  already (`measuring_run_night`). A hub that was down at 02:00, as during a release, starts the run when it is back.
- A run starts and is planned in one transaction, and only while the hub holds the two lists of the newest head of
  develop. So a push at that hour costs no night: the next pass starts the run at the newer head. From `LAST` on the
  night gets its run all the same, which the page shows: one that cannot be planned within `plan.LISTS_WITHIN`, or not
  even started (`plan.unread`), ends with the reason. Only a repository whose develop the hub never read has none.
- A run by hand under way holds the night back until it ended. One that was stopped by hand does not start again.
- Only the hub of `ENVIRONMENT` has a night, so no repository gets two pull requests.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from agent_hub.db.pool import transaction
from agent_hub.measuring import plan, store

LOG = logging.getLogger("agent_hub.measuring")
ENVIRONMENT = "prd"
"""The one environment (`agent_hub.features.environment_of`, ADR-758) whose hub starts runs at night."""
ZONE = ZoneInfo("Europe/Zurich")
FROM, UNTIL = 2, 5
"""The hours between which a night's run starts; later it would take the devices from the work of the day."""
LAST = time(4, 45)
"""The time from which a run starts without its lists, so that a night without values is seen."""


def night(now: datetime) -> date | None:
    """The night whose runs start at this moment, None outside the window."""
    local = now.astimezone(ZONE)
    return local.date() if FROM <= local.hour < UNTIL else None


def _start(connection: store.Connection, org_id: UUID, repo_id: UUID, day: date, now: datetime) -> bool:
    """Start and plan the night's run of a repository; False when it had one, or when it cannot start yet."""
    repo = next((repo for repo in plan.repositories(connection, org_id) if repo.id == repo_id), None)
    had = connection.execute("SELECT 1 FROM hub.measuring_run WHERE repo_id = %s AND night = %s", (repo_id, day))
    if repo is None or repo.running is not None or had.fetchone() is not None:
        return False
    reason = plan.held(connection, repo_id, repo.lists)
    late = now.astimezone(ZONE).time() >= LAST
    if reason is None or late:
        outcome = plan.start(connection, org_id, repo, now, night=day)
        if outcome.started is not None:
            if not outcome.started.joined:
                plan.plan_run(connection, outcome.started.run_id, now)
            return not outcome.started.joined  # one somebody started by hand this moment: the night waits for it
        reason = outcome.reason
        if late and reason == plan.NOT_READ and plan.unread(connection, org_id, repo_id, day, now):
            return True
    LOG.info("measuring: the night's run of repository %s waits: %s", repo_id, reason)
    return False


def start_waiting(context: Any) -> int:
    """The job `measuring.night`: the number of runs it started, each in a transaction of its own."""
    now = context.clock()
    day = night(now)
    if day is None or context.config.features.environment != ENVIRONMENT:
        return 0
    with transaction(context.pool) as connection:
        orgs = [row[0] for row in connection.execute("SELECT org_id FROM hub.measuring_setting ORDER BY org_id")]
        waiting = [(org, repo.id) for org in orgs for repo in plan.repositories(connection, org)]
    count = 0
    for org, repo_id in waiting:
        try:
            with transaction(context.pool) as connection:
                begun = _start(connection, org, repo_id, day, now)
            count += begun
        except Exception:  # the other repositories have their night all the same
            LOG.exception("measuring: the night's run of repository %s did not start", repo_id)
    return count
