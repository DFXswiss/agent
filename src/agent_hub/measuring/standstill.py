"""A measuring run that stands still is noticed (ADR-2852 point 20), once a minute by the job `measuring.night`
(`agent_hub.measuring.jobs`).

A run under way stands still once nothing moved it for `rules.STANDS`. What moved it, all from the hub's own rows:

- its start, its plan and the VMs it got to enter its results (`created_at`, `waits_since`);
- a VM of it that a device started, that the platform lost or that ended after its start;
- while it measures or enters, the same of **any** VM of its organization: such a run waits for its turn within the
  bounds (`agent_hub.measuring.place`), however long that takes.

A placement a device refused or never started moves nothing, and neither does a VM the hub gave up without a start.

The hub writes the standstill once into the row of the run: since when nothing moved it (`stands_since`), when the hub
noticed (`stands_at`) and why, as far as it knew then (`stands_why`). It empties the three once the run moved again;
`hub.row_history` keeps them (E-66) and both steps are in the audit. A run that ends stands still no more: its row keeps
the three beside `ended_at`, and no reader shows them. The person responsible for the task of the organization's runs is
told once per standstill (`agent_hub.notifications.rules.standstill_rule`).

A pass is one statement over the runs under way. It takes no lock and writes nothing; only for a run whose standstill
begins or is over a transaction of its own follows, which waits for no lock: a run or an audit chain another transaction
holds is left to the next pass. An error while it looks for the reason costs the reason alone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditHeld, AuditRow, try_append_audits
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
_MOVED = (
    "SELECT r.id, r.org_id, r.state, r.stands_since,"
    " CASE WHEN r.created_at > %(since)s THEN r.created_at WHEN begun.at > %(since)s THEN begun.at"
    " ELSE greatest(r.created_at, begun.at,"
    " (SELECT greatest(max(j.waits_since), max(j.started_at), max(j.lost_started_at),"
    " max(j.ended_at) FILTER (WHERE j.started_at IS NOT NULL)) FROM hub.measuring_job j WHERE j.run_id = r.id),"
    " CASE WHEN r.state IN ('measuring', 'entering') THEN greatest("
    "(SELECT max(l.lost_started_at) FROM hub.measuring_job l"
    " WHERE l.org_id = r.org_id AND l.lost_started_at IS NOT NULL),"
    " (SELECT max(e.ended_at) FROM hub.measuring_job e WHERE e.org_id = r.org_id AND e.started_at > %(lately)s))"
    " END) END"
    " FROM hub.measuring_run r, LATERAL (SELECT CASE WHEN r.state IN ('measuring', 'entering') THEN"
    " (SELECT max(s.started_at) FROM hub.measuring_job s WHERE s.org_id = r.org_id AND s.started_at IS NOT NULL)"
    " END AS at) begun WHERE r.ended_at IS NULL"
)
"""The runs under way, at most one per repository (`measuring_run_active`), and when something moved each last. While a
VM of the organization started within `rules.STANDS` that is one entry of the index `measuring_job_begun` per run; only
without one are the VMs of the run and the newest ones of the organization read."""
_UNDER_WAY = _MOVED + " ORDER BY r.created_at, r.id"
_HELD = _MOVED + " AND r.id = %(run)s FOR NO KEY UPDATE OF r SKIP LOCKED"
"""One of them, held for the write unless another transaction holds it."""


@dataclass(frozen=True)
class Run:
    """A run under way as a pass read it."""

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
        LOG.exception("measuring: why run %s stands still could not be read", run.id)
        return UNKNOWN


def _audit(connection: store.Connection, action: str, run: Run, now: datetime, detail: dict[str, Any]) -> None:
    """The audit row of a step, its last statement; `AuditHeld`, which rolls the step back, while another transaction
    holds the chain."""
    row = AuditRow(
        at=now,
        actor_kind="hub",
        action=action,
        result="ok",
        org_id=run.org_id,
        target_kind="measuring_run",
        target_id=str(run.id),
        detail=detail,
    )
    if try_append_audits(connection, [row]) is None:
        raise AuditHeld


def _keep(connection: store.Connection, run: Run, stands: tuple[datetime, datetime, str] | tuple[None, ...]) -> None:
    connection.execute(
        "UPDATE hub.measuring_run SET stands_since = %s, stands_at = %s, stands_why = %s WHERE id = %s",
        (*stands, run.id),
    )


def _change(connection: store.Connection, run: Run, times: dict[str, Any], online: int) -> list[Notification] | None:
    """Write that the standstill of a run begins or is over; the notices of it, None when nothing was written because
    the run changed since it was read or another transaction holds it. The reason is read before the run is held."""
    now: datetime = times["now"]
    begins = run.stands_since is None
    setting = settings.read(connection, run.org_id) if begins else None
    reason = _reason(connection, run, setting, now, online) if begins else UNKNOWN
    held = connection.execute(_HELD, {**times, "run": run.id}).fetchone()
    if held is None or Run(*held) != run:
        return None
    if not begins:
        _keep(connection, run, (None, None, None))
        _audit(connection, "measuring_run.standstill_over", run, now, {})
        return []
    _keep(connection, run, (run.moved_at, now, reason))
    told = [] if setting is None else standstill_rule(connection, setting.task_id, run.id, now)
    _audit(connection, "measuring_run.standstill", run, now, {"reason": reason, "told": bool(told)})
    return told


def watch(context: Any) -> int:
    """One pass (module docstring); how many standstills began or were over."""
    now: datetime = context.clock()
    times = {"now": now, "since": now - rules.STANDS, "lately": now - _LATELY}
    with transaction(context.pool) as connection:
        runs = [Run(*row) for row in connection.execute(_UNDER_WAY, times).fetchall()]
    count = 0
    for run in runs:
        begins = run.stands_since is None and run.moved_at <= times["since"]
        over = run.stands_since is not None and run.moved_at > run.stands_since
        if not begins and not over:
            continue
        try:
            with transaction(context.pool) as connection:
                told = _change(connection, run, times, context.config.device_online_seconds)
        except AuditHeld:
            LOG.info("measuring: the audit chain is held, the next pass writes the standstill of run %s", run.id)
            continue
        if told:
            publish_rows(told, context.pool)
        count += told is not None
    return count
