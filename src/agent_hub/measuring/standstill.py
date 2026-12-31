"""A measuring run that stands still is noticed (ADR-2852, "A run that stands still"), the job `measuring.standstill`.

A run under way stands still once nothing moved it for `rules.STANDS`. What moved it, all from the hub's own rows:

- its start, its plan and the VMs it got to enter its results (`created_at`, `waits_since`);
- a VM of it that a device started, that the platform lost or that ended after its start;
- while it measures or enters, the same of **any** VM of its organization: such a run waits for its turn within the
  bounds (`agent_hub.measuring.place`), however long that takes.

A placement a device refused or never started moves nothing, and neither does a VM the hub gave up without a start.

The job writes the standstill once into the row of the run: since when nothing moved it (`stands_since`), when the hub
noticed (`stands_at`) and why, as far as it knew then (`stands_why`). It empties the three once the run moved again or
ended; `hub.row_history` keeps them (E-66) and each step is in the audit. A pass that finds nothing new writes nothing.
The person responsible for the task of the organization's runs is told once per standstill
(`agent_hub.notifications.rules.standstill_rule`).

It is a job of its own and only reads what the others wrote, so it also notices that one of them does not work. An error
while it looks for the reason costs the reason alone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.centralbuilds.store import owners
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, precedence, rules, settings, store
from agent_hub.notifications.rules import Notification, publish_rows, standstill_rule
from agent_hub.scheduler import load

LOG = logging.getLogger("agent_hub.measuring")
NO_TASK, NO_DEVICE, CHECKS_FIRST = "no_task", "no_device", "checks_first"
NOT_STARTED, NOT_PLACED = "not_started", "not_placed"
UNKNOWN = "unknown"
WITHOUT_VMS = {rules.LISTING: "not_planned", rules.PUBLISHING: "not_published"}
"""The reasons of the states in which a run waits for no VM."""
_LATELY = rules.STANDS + 2 * rules.SILENT
"""How far back a VM may have started whose end still counts: it ends or is lost within `rules.SILENT` of its start."""
_UNDER_WAY = (
    "SELECT r.id, r.org_id, r.state, r.stands_since, greatest(r.created_at, own.at,"
    " CASE WHEN r.state IN ('measuring', 'entering') THEN turn.at END)"
    " FROM hub.measuring_run r,"
    " LATERAL (SELECT greatest(max(j.waits_since), max(j.started_at), max(j.lost_started_at),"
    " max(j.ended_at) FILTER (WHERE j.started_at IS NOT NULL)) AS at"
    " FROM hub.measuring_job j WHERE j.run_id = r.id) own,"
    " LATERAL (SELECT greatest("
    "(SELECT max(s.started_at) FROM hub.measuring_job s WHERE s.org_id = r.org_id AND s.started_at IS NOT NULL),"
    " (SELECT max(l.lost_started_at) FROM hub.measuring_job l"
    " WHERE l.org_id = r.org_id AND l.lost_started_at IS NOT NULL),"
    " (SELECT max(e.ended_at) FROM hub.measuring_job e WHERE e.org_id = r.org_id AND e.started_at > %s)) AS at) turn"
    " WHERE r.ended_at IS NULL ORDER BY r.created_at, r.id FOR UPDATE OF r SKIP LOCKED"
)
"""Every run under way and when something moved it last (module docstring); at most one per repository. The newest
start and loss of the organization are one row each of the indexes `measuring_job_begun` and `measuring_job_lost`."""


@dataclass(frozen=True)
class Run:
    """A run under way whose row this transaction holds."""

    id: UUID
    org_id: UUID
    state: str
    stands_since: datetime | None
    moved_at: datetime


def _why(connection: store.Connection, run: Run, setting: settings.Setting | None, now: datetime, online: int) -> str:
    """Why nothing moved the run, by the first of these the hub's rows show."""
    if run.state in WITHOUT_VMS:
        return WITHOUT_VMS[run.state]
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if owner is None:
        return NO_TASK
    found = load.candidates(connection, owner["wg_id"], now, online, reserved_now=False)
    hosting = place.serving(connection, found, (place.FEATURE,))
    if not hosting:
        return NO_DEVICE
    if hosting <= precedence.held(connection, place.FEATURE, now):
        return CHECKS_FIRST
    given_back = connection.execute(
        "SELECT 1 FROM hub.measuring_job WHERE run_id = %s AND ended_at IS NULL AND refused_at > %s LIMIT 1",
        (run.id, run.moved_at),
    ).fetchone()
    return NOT_PLACED if given_back is None else NOT_STARTED


def _reason(
    connection: store.Connection, run: Run, setting: settings.Setting | None, now: datetime, online: int
) -> str:
    """`_why`, or `UNKNOWN` when it fails: what keeps the placement from working may fail here as well."""
    try:
        with connection.transaction():
            return _why(connection, run, setting, now, online)
    except Exception:
        LOG.exception("measuring.standstill run=%s: the reason could not be read", run.id)
        return UNKNOWN


def _audit(connection: store.Connection, action: str, org_id: UUID, run_id: UUID, now: datetime, **detail: Any) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=action,
            result="ok",
            org_id=org_id,
            target_kind="measuring_run",
            target_id=str(run_id),
            detail=detail,
        ),
    )


def _begin(connection: store.Connection, run: Run, now: datetime, online: int) -> list[Notification]:
    """Write the standstill of a run and tell the person responsible."""
    setting = settings.read(connection, run.org_id)
    reason = _reason(connection, run, setting, now, online)
    connection.execute(
        "UPDATE hub.measuring_run SET stands_since = %s, stands_at = %s, stands_why = %s WHERE id = %s",
        (run.moved_at, now, reason, run.id),
    )
    told = [] if setting is None else standstill_rule(connection, setting.task_id, run.id, now)
    _audit(connection, "measuring_run.standstill", run.org_id, run.id, now, reason=reason, told=bool(told))
    return told


def _over(connection: store.Connection, org_id: UUID, run_id: UUID, now: datetime, *, ended: bool) -> None:
    connection.execute(
        "UPDATE hub.measuring_run SET stands_since = NULL, stands_at = NULL, stands_why = NULL WHERE id = %s", (run_id,)
    )
    _audit(connection, "measuring_run.standstill_over", org_id, run_id, now, ended=ended)


def watch(context: Any) -> int:
    """One pass of the job `measuring.standstill` (module docstring); how many standstills began or ended. A run another
    transaction holds is left to the next pass."""
    now: datetime = context.clock()
    told: list[Notification] = []
    changed = 0
    with transaction(context.pool) as connection:
        for run in [Run(*row) for row in connection.execute(_UNDER_WAY, (now - _LATELY,)).fetchall()]:
            if run.stands_since is None:
                if now - run.moved_at < rules.STANDS:
                    continue
                told += _begin(connection, run, now, context.config.device_online_seconds)
            elif run.moved_at > run.stands_since:
                _over(connection, run.org_id, run.id, now, ended=False)
            else:
                continue
            changed += 1
        ended = connection.execute(
            "SELECT org_id, id FROM hub.measuring_run WHERE stands_at IS NOT NULL AND ended_at IS NOT NULL"
            " ORDER BY id FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for org_id, run_id in ended:
            _over(connection, org_id, run_id, now, ended=True)
    publish_rows(told, context.pool)
    return changed + len(ended)
