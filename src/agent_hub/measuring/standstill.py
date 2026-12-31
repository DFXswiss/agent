"""A measuring run that stands still is noticed (ADR-2852 point 20): once a minute by the job `measuring.night`
(`agent_hub.measuring.jobs`), and its end right after the event that moved the run (`agent_hub.measuring.signals`).

A run under way stands still once nothing moved it for `rules.STANDS`. What moved it, all from the hub's own rows:

- its start, its plan and the VMs it got to enter its results (`created_at`, `waits_since`);
- a VM of it that is there, that ended after its start or that the platform lost;
- the end of its last VM, also of one the hub gave up without a start, once it waits for its pull request
  (`publishing`): that end moved it on, so the time before it says nothing about the pull request;
- while it measures or enters, the same of **any** VM of its organization: such a run waits for its turn within the
  bounds (`agent_hub.measuring.place`), however long that takes.

A VM is there once its device asked for its source (`hub.measuring_source` of the job's placement, `asked_at`): the
device does so only from the VM it obtained. The claim before it (`started_at`) moves nothing, since the device can
still refuse the VM for lack of room. Neither does a placement a device refused or never started, nor, while the run
still has VMs to wait for, one the hub gave up without a start. A loss counts from its own time: the job waits again
since then (`waits_since`), or it ended.

The hub writes the standstill once into the row of the run: since when nothing moved it (`stands_since`), when the hub
noticed (`stands_at`) and why, as far as it knew then (`stands_why`). It empties the three once the run moved again;
`hub.row_history` keeps them (E-66) and both steps are in the audit. A run that ends stands still no more: its row keeps
the three beside `ended_at`, and no reader shows them. The person responsible for the task of the organization's runs is
told once per standstill (`agent_hub.notifications.rules.standstill_rule`). Every one of these changes goes to the
organization's browsers as the frame `pulls` with `measuring` true, and the page of the runs reads them again.

A begin is that time passed, so only the job finds it (`watch`). An end is an event the hub stores itself, so the hub
judges the runs of the organization after the commit of each such event (`moved`), on the notification worker and never
in a device's request; without a standstill that is one statement. The job leaves a movement younger than `SETTLES` to
that look; an older one it missed the job ends, and logs each as a defect of the event path (`MISSED_METRIC`, E-105).

A pass is one statement over the runs under way. It takes no lock and writes nothing; only for a run whose standstill
begins or is over a transaction of its own follows, which waits for no lock: a run or an audit chain another transaction
holds is left to the next pass. An error while it looks for the reason costs the reason alone.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditHeld, AuditRow, try_append_audits
from agent_hub.centralbuilds.store import owners
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, precedence, rules, settings, store
from agent_hub.notifications.rules import Notification, publish_rows, standstill_rule
from agent_hub.scheduler import load
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.measuring")
MISSED_METRIC = "agent_measuring_standstill_missed_total"
"""One per end of a standstill the job wrote instead of the event path (`watch`)."""
SETTLES = timedelta(seconds=15)
"""How long the job leaves a movement to the event path, whose work follows the commit on the notification worker: well
above a pass of `measuring.place`, which may move a run on only then, and `place.RETRY_SECONDS` together."""
NO_TASK, NO_DEVICE, CHECKS_FIRST = "no_task", "no_device", "checks_first"
NOT_STARTED, NOT_PLACED, VM_SILENT = "not_started", "not_placed", "vm_silent"
UNKNOWN = "unknown"
WITHOUT_VMS = {rules.LISTING: "not_planned", rules.PUBLISHING: "not_published"}
"""The reasons of the states in which a run waits for no VM."""
_LATELY = rules.STANDS + 2 * rules.SILENT
"""How far back a VM may have started whose end still counts: it ends or is lost within `rules.SILENT` of its start."""
_THERE = "hub.measuring_source v ON v.job_id = j.id AND v.placement = j.attempts"
"""The proof that the VM of the job `j` is there: its device asked for its source (`measuring.sources.ask`)."""
_MOVED = (
    "SELECT r.id, r.org_id, r.state, r.stands_since,"
    " CASE WHEN r.created_at > %(since)s THEN r.created_at WHEN there.at > %(since)s THEN there.at"
    " ELSE greatest(r.created_at,"
    " (SELECT greatest(max(j.waits_since),"
    " max(j.ended_at) FILTER (WHERE j.started_at IS NOT NULL OR r.state = 'publishing'))"
    " FROM hub.measuring_job j WHERE j.run_id = r.id),"
    " CASE WHEN r.state IN ('measuring', 'entering') THEN greatest("
    "(SELECT max(j.waits_since) FROM hub.measuring_job j WHERE j.org_id = r.org_id AND j.lost_started_at > %(lately)s),"
    f" (SELECT greatest(max(j.ended_at), max(v.asked_at)) FROM hub.measuring_job j LEFT JOIN {_THERE}"
    " WHERE j.org_id = r.org_id AND j.started_at > %(lately)s)) END) END"
    " FROM hub.measuring_run r, LATERAL (SELECT CASE WHEN r.state IN ('measuring', 'entering') THEN"
    f" (SELECT v.asked_at FROM hub.measuring_job j JOIN {_THERE} WHERE j.org_id = r.org_id"
    " AND j.started_at > %(since)s ORDER BY j.started_at DESC LIMIT 1) END AS at) there WHERE r.ended_at IS NULL"
)
"""The runs under way, at most one per repository (`measuring_run_active`), and when something moved each last. While a
VM of the organization that is there started within `rules.STANDS`, that is the newest entry of the index
`measuring_job_begun` with a source, per run; only without one are the VMs of the run and the newest ones of the
organization read."""
_UNDER_WAY = _MOVED + " ORDER BY r.created_at, r.id"
_STANDING = _MOVED + " AND r.org_id = %(org)s AND r.stands_since IS NOT NULL ORDER BY r.created_at, r.id"
_HELD = _MOVED + " AND r.id = %(run)s FOR NO KEY UPDATE OF r SKIP LOCKED"
"""One of them, held for the write unless another transaction holds it."""
_STANDS = (
    "SELECT r.org_id, r.ended_at IS NOT NULL AND r.stands_since IS NOT NULL, EXISTS (SELECT FROM hub.measuring_run s"
    " WHERE s.org_id = r.org_id AND s.ended_at IS NULL AND s.stands_since IS NOT NULL)"
    " FROM hub.measuring_run r WHERE r.id = coalesce(%(run)s::uuid,"
    " (SELECT j.run_id FROM hub.measuring_job j WHERE j.id = %(job)s::uuid))"
)
"""The organization of a run or of a job's run, whether that run ended while it stood still, and whether any run under
way of the organization stands still."""
_PLACED = (
    f"SELECT bool_or(v.job_id IS NOT NULL) FROM hub.measuring_job j LEFT JOIN {_THERE}"
    " WHERE j.org_id = %s AND j.state = 'placed'"
)
"""Whether a placed VM of the organization is there; null without a placed one."""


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
    placed = connection.execute(_PLACED, (run.org_id,)).fetchone()
    there = None if placed is None else placed[0]
    if there:
        return VM_SILENT
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return NO_TASK
    found = load.candidates(connection, owner["wg_id"], now, online, reserved_now=False)
    hosting = place.serving(connection, found, (place.FEATURE,))
    if not hosting:
        return NO_DEVICE
    # a VM of the guaranteed share is placed whatever waits, so waiting checks hold back only the ones beyond it
    waits = hosting <= precedence.held(connection, place.FEATURE, now)
    if waits and place.share_used(connection, run.org_id, setting.bounds, now):
        return CHECKS_FIRST
    # placed or claimed, and the device has no VM; else a device gave one back
    not_started = (
        there is not None
        or connection.execute(
            "SELECT 1 FROM hub.measuring_job WHERE run_id = %s AND ended_at IS NULL AND refused_at > %s LIMIT 1",
            (run.id, run.moved_at),
        ).fetchone()
    )
    return NOT_STARTED if not_started else NOT_PLACED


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


def _times(now: datetime) -> dict[str, Any]:
    return {"now": now, "since": now - rules.STANDS, "lately": now - _LATELY}


def _push(org: UUID) -> None:
    """Tell the organization's browsers that a standstill began or ended: the page of the runs reads them again."""
    publish(Audience("org", org), "pulls", {"org_id": str(org), "measuring": True})


def _write(context: Any, runs: Iterable[Run], times: dict[str, Any], *, job: bool = False) -> tuple[int, bool]:
    """Write each standstill of `runs` that begins or is over, in a transaction of its own, and send its notices and its
    frame; how many there were, and whether one was left to a later look. The `job` leaves an end to the event path for
    `SETTLES` after the movement. One it writes is one that path did not write in that time: a hub process that ended
    before its work ran, a run or chain held for too long, or an event in the moment the begin was written. It is logged
    as a defect of that path, by the ID of the run alone. An error of one run is logged and holds no other: the job
    looks at that run again with its next pass."""
    count, left = 0, False
    for run in runs:
        begins = run.stands_since is None and run.moved_at <= times["since"]
        settling = job and run.moved_at > times["now"] - SETTLES
        over = run.stands_since is not None and run.moved_at > run.stands_since and not settling
        if not begins and not over:
            continue
        try:
            with transaction(context.pool) as connection:
                told = _change(connection, run, times, context.config.device_online_seconds)
            if told is not None:
                count += 1
                if job and over:
                    LOG.warning("metric %s run=%s: the event path did not end the standstill", MISSED_METRIC, run.id)
                _push(run.org_id)
                if told:
                    publish_rows(told, context.pool)
                continue
        except AuditHeld:
            pass
        except Exception:  # one run's failure never holds the others
            LOG.exception("measuring: the standstill of run %s failed", run.id)
            continue
        LOG.info("measuring: the standstill of run %s is left to a later look", run.id)
        left = True
    return count, left


def watch(context: Any) -> int:
    """One pass of the job (module docstring); how many standstills began or were over."""
    times = _times(context.clock())
    with transaction(context.pool) as connection:
        runs = [Run(*row) for row in connection.execute(_UNDER_WAY, times).fetchall()]
    return _write(context, runs, times, job=True)[0]


def moved(context: Any, *, run: UUID | None = None, job: UUID | None = None) -> None:
    """Something moved a run, or the run of a job, or ended it, and is committed: end every standstill of its
    organization that is over by it. It looks again for at most `place.RETRY_SECONDS` while another transaction holds
    the run or the audit chain; what is left then the job ends."""
    with transaction(context.pool) as connection:
        found = connection.execute(_STANDS, {"run": run, "job": job}).fetchone()
    if found is None:
        return
    org, ended, stands = found
    if ended:
        _push(org)
    until = time.monotonic() + place.RETRY_SECONDS
    while stands:
        times = _times(context.clock())
        with transaction(context.pool) as connection:
            runs = [Run(*row) for row in connection.execute(_STANDING, {**times, "org": org}).fetchall()]
        _count, left = _write(context, runs, times)
        if not left or time.monotonic() + place.PAUSE_SECONDS > until:
            return
        time.sleep(place.PAUSE_SECONDS)
