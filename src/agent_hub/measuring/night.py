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
- A night that passes without a run is kept with its reason (`agent_hub.measuring.nights`), of every organization that
  lists a measured repository. The job does so at any hour, so a hub that was down for the whole window names it later.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from agent_hub.db.pool import transaction
from agent_hub.measuring import nights, plan, settings, store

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


def over(now: datetime) -> date:
    """The last night whose window has passed at this moment."""
    local = now.astimezone(ZONE)
    return local.date() if local.hour >= UNTIL else local.date() - timedelta(days=1)


def _start(connection: store.Connection, org_id: UUID, repo_id: UUID, day: date, now: datetime) -> bool:
    """Start and plan the night's run of a repository; False when it had one, or when it cannot start yet, which the
    night keeps."""
    repo = next((repo for repo in plan.repositories(connection, org_id) if repo.id == repo_id), None)
    had = connection.execute("SELECT 1 FROM hub.measuring_run WHERE repo_id = %s AND night = %s", (repo_id, day))
    if repo is None or had.fetchone() is not None:
        return False
    late = now.astimezone(ZONE).time() >= LAST
    if repo.running is not None:
        reason: str | None = nights.RUN_UNDER_WAY
    elif settings.read(connection, org_id) is None:
        reason = plan.NO_TASK
    else:
        reason = plan.held(connection, repo_id, repo.lists)
        if reason is None or late:
            outcome = plan.start(connection, org_id, repo, now, night=day)
            if outcome.started is not None and not outcome.started.joined:
                plan.plan_run(connection, outcome.started.run_id, now)
                return True
            # a run somebody started by hand this moment is joined: the night waits for it
            reason = nights.RUN_UNDER_WAY if outcome.started is not None else outcome.reason
            if late and reason == plan.NOT_READ and plan.unread(connection, org_id, repo_id, day, now):
                return True
    assert reason is not None  # a start that gave no run names the reason
    nights.note(connection, repo_id, day, reason)
    LOG.info("measuring: the night's run of repository %s waits: %s", repo_id, reason)
    return False


def start_waiting(context: Any) -> int:
    """The job `measuring.night`: the number of runs it started, each in a transaction of its own. Before, at any hour,
    it closes the nights that passed and opens the coming one."""
    now = context.clock()
    if context.config.features.environment != ENVIRONMENT:
        return 0
    with transaction(context.pool) as connection:
        measured = plan.measured(connection)
        nights.keep(connection, measured, over(now), now)
    day = night(now)
    if day is None:
        return 0
    count = 0
    failed: list[UUID] = []
    for org, repo_id in measured:
        try:
            with transaction(context.pool) as connection:
                begun = _start(connection, org, repo_id, day, now)
            count += begun
        except Exception:  # the other repositories have their night all the same
            LOG.exception("measuring: the night's run of repository %s did not start", repo_id)
            failed.append(repo_id)
    if failed:
        with transaction(context.pool) as connection:
            for repo_id in failed:
                nights.note(connection, repo_id, day, nights.START_FAILED)
    return count
