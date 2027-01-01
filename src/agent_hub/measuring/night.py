"""The nightly start of the measuring runs (ADR-2852 point 2): the job `measuring.night` starts one run per measured
repository and night, in every organization that has set the task of its runs.

- The night is the calendar day in Europe/Zurich, and its window is `FROM` to `UNTIL` o'clock there. When the clocks go
  forward at 02:00 the window begins at 03:00; when they go back the hour comes twice, and the night has its run
  already (`measuring_run_night`). A hub that was down at 02:00, as during a release, starts the run when it is back.
- A run starts and is planned in one transaction, and only while the hub holds the two lists of the newest head of
  develop. So a push at that hour costs no night: the next pass starts the run at the newer head. From `LAST` on the
  night gets its run all the same, which the page shows: one that cannot be planned within `plan.LISTS_WITHIN`, or not
  even started (`plan.unread`), ends with the reason. Only a repository whose develop the hub never read has none.
  A list the hub refused holds the night back until then too, since a push may repair the file; its run ends at once.
- A run under way holds the night back until it ended. One that was stopped by hand does not start again. From `LAST` on
  the night takes over from a run that only renews a few rows (`agent_hub.measuring.renewal`): it ends that run and
  measures its rows with all the others, once its own can start (`plan.ready`); the same transaction writes the audit
  row `measuring_run.stop` with the reason `night_began` and stores the rows that need a person anew. A run by hand goes
  on, and so does a renewal whose pull request the hub is writing.
- Only the hub of `ENVIRONMENT` has a night, so no repository gets two pull requests.
- A night that passes without a run is kept with its reason (`agent_hub.measuring.nights`), of every organization that
  lists a measured repository. The job does so at any hour, so a hub that was down for the whole window names it later.
  The runs start first: a record that fails or waits for a lock (`_record`) takes no start away, and what it would have
  recorded is kept and written by a later pass, also after the window (`agent_hub.measuring.observed`).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from agent_hub import signals
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.measuring import nights, observed, plan, rules, settings, store
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.measuring")
ENVIRONMENT = "prd"
"""The one environment (`agent_hub.features.environment_of`, ADR-758) whose hub starts runs at night."""
ZONE = ZoneInfo("Europe/Zurich")
FROM, UNTIL = 2, 5
"""The hours between which a night's run starts; later it would take the devices from the work of the day."""
LAST = time(4, 45)
"""The time from which a run starts without its lists, so that a night without values is seen."""
RECORD_WAIT = "1s"
"""How long a record of a night waits for a lock, so that a blocked one does not hold up the starts of the next pass."""


def night(now: datetime) -> date | None:
    """The night whose runs start at this moment, None outside the window."""
    local = now.astimezone(ZONE)
    return local.date() if FROM <= local.hour < UNTIL else None


def over(now: datetime) -> date:
    """The last night whose window has passed at this moment."""
    local = now.astimezone(ZONE)
    return local.date() if local.hour >= UNTIL else local.date() - timedelta(days=1)


def _start(
    connection: store.Connection,
    org_id: UUID,
    repo_id: UUID,
    day: date,
    now: datetime,
    *,
    freed: dict[UUID, list[UUID]],
) -> tuple[bool, str | None]:
    """Start and plan the night's run of a repository: whether it began, and why it cannot start yet; no reason either
    when the night had its run. `freed` takes the run it took over from with the devices that hold a VM of it."""
    repo = next((repo for repo in plan.repositories(connection, org_id) if repo.id == repo_id), None)
    had = connection.execute("SELECT 1 FROM hub.measuring_run WHERE repo_id = %s AND night = %s", (repo_id, day))
    if repo is None or had.fetchone() is not None:
        return False, None
    late = now.astimezone(ZONE).time() >= LAST
    if late and repo.running is not None and plan.ready(connection, org_id, repo):
        devices = store.overtaken(connection, repo_id, repo.running, now)
        if devices is not None:
            LOG.info("measuring: the night of repository %s takes over from run %s", repo_id, repo.running)
            freed[repo.running] = devices
            repo = replace(repo, running=None)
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
                return True, None
            # a run somebody started by hand this moment is joined: the night waits for it
            reason = nights.RUN_UNDER_WAY if outcome.started is not None else outcome.reason
            if late and reason == plan.NOT_READ and plan.unread(connection, org_id, repo_id, day, now):
                return True, None
    assert reason is not None  # a start that gave no run names the reason
    LOG.info("measuring: the night's run of repository %s waits: %s", repo_id, reason)
    # `hub.measuring_night` takes the reasons of `nights.REASONS` alone; the run from `LAST` on names the refusal
    return False, plan.LISTS_NOT_READ if reason == plan.LISTS_REFUSED else reason


def _took_over(org_id: UUID, run: UUID, now: datetime) -> AuditRow:
    """The audit row of a run the night ended: a stop by the hub, with the reason the run ended with."""
    return AuditRow(
        at=now,
        actor_kind="hub",
        action="measuring_run.stop",
        result="ok",
        org_id=org_id,
        target_kind="measuring_run",
        target_id=str(run),
        detail={"reason": rules.NIGHT_BEGAN},
    )


def _starts(
    context: Any, measured: Sequence[tuple[UUID, UUID]], day: date, now: datetime
) -> tuple[int, list[tuple[UUID, str]]]:
    """Start the night's runs, each in a transaction of its own: their number, and why the others did not begin."""
    from agent_hub.measuring import renewal  # noqa: PLC0415 - it imports this module

    count = 0
    waits: list[tuple[UUID, str]] = []
    for org_id, repo_id in measured:
        reason: str | None
        freed: dict[UUID, list[UUID]] = {}
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                begun, reason = _start(connection, org_id, repo_id, day, now, freed=freed)
                if freed:  # a row that waited for a VM of the renewal is the night's now
                    renewal.keep(connection, org_id, now, effects=effects)
                for run in freed:  # last: it takes the lock of the audit log
                    append_audit(connection, _took_over(org_id, run, now))
            effects.flush()
            count += begun
            for run, devices in freed.items():
                for device in devices:
                    hint(device, "reconcile")
                signals.emit(rules.MOVED, run_id=run)
        except Exception:  # the other repositories have their night all the same
            LOG.exception("measuring: the night's run of repository %s did not start", repo_id)
            reason = nights.START_FAILED
        if reason is not None:
            waits.append((repo_id, reason))
    return count, waits


def _record(
    context: Any, measured: Sequence[tuple[UUID, UUID]], waits: Sequence[tuple[UUID, str]], now: datetime
) -> None:
    """Record what this pass saw, after what earlier ones could not (`agent_hub.measuring.observed`): one transaction
    per night, which waits `RECORD_WAIT` for a lock at most. The first one that fails ends it: that night and the later
    ones stay kept for the next pass."""
    kept = observed.kept(context.pool)
    kept.add(over(now), measured, waits, now)
    for seen in kept.oldest_first():
        try:
            with transaction(context.pool) as connection:
                connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (RECORD_WAIT,))
                seen.write(connection)
        except Exception:  # the runs have begun; the next pass records it
            LOG.exception("measuring: the nights without a run were not recorded")
            return
        kept.written(seen)


def start_waiting(context: Any) -> int:
    """The job `measuring.night`: the number of runs it started, each in a transaction of its own. Only then, and at any
    hour, it records the nights: it closes those that passed, opens the coming one and notes why a run did not begin."""
    now = context.clock()
    if context.config.features.environment != ENVIRONMENT:
        return 0
    with transaction(context.pool) as connection:
        measured = plan.measured(connection)
    day = night(now)
    count = 0
    waits: list[tuple[UUID, str]] = []
    if day is not None:
        count, waits = _starts(context, measured, day, now)
    _record(context, measured, waits, now)
    return count
