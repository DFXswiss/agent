"""The records of monitors and their writers (ADR-940 sections 3, 4, 6, 7 and 9; hub migration
`20261211141500_monitor`).

- **The monitor row** (`hub.monitor`) is written the first time the hub needs it for a task whose mode `monitor` is
  on (`ensure`: a person's read or write, the sweep), with the defaults of `agent_hub.monitor.rules`. It stays when the
  mode is switched off (rule E-66); the API then shows the state `off`, and nothing is ordered for it.
- **States**: `running`, `degraded` (reason `error` or `timeout`), `stale` and `paused` (reason `person`, `wake_cap`
  or `cost_cap`). Every change goes through `set_state`, which audits `monitor.state` with the state it replaced and
  writes at most one notice (`monitor.alert`) for the task's owner: `degraded`, `stale`, `wake_cap`, `cost_cap`, and
  `recovered` when a successful run ends `degraded` or `stale`. A person's pause and resume send none.
- **Runs** (`order_due`, `lose_overdue`, `report`): the sweep orders a run of every monitor that should run, whose
  check has a version, whose task has a live main session on a device and no run ordered, once its interval passed;
  an ordered run that was not reported within its time limit and `REPORT_GRACE_S` ends `timeout` (`error_code`
  `lost`). The device's report ends an ordered run once: its outcome, times, counts and sealed parts are stored, a
  successful run moves `last_ok_at`, the hits are classified (`rules.classify`) and written, and a wake is ordered
  when the classification wakes or the run made the monitor `degraded` - unless the wakes of the last hour reached the
  monitor's `wakes_per_hour`: then the monitor pauses (`wake_cap`) instead. A repeated report of the same run changes
  nothing and answers the stored wake.
- **Wakes** (`hub.monitor_wake`): ordered by a report, listed in the device state section until the device that
  serves the task's main session reports it delivered (`delivered`).
- **The daily cost cap** (`cost_sweep`): the cost of the task's sessions since the start of the UTC day (the task's
  total minus the total taken at the day's first look, `cost_base_micro_usd`) pauses a monitor at its cap
  (`cost_cap`); a new UTC day resumes a monitor that only the cap paused.
- **Stale** (`stale_sweep`): a monitor that should run (`running`, `degraded`) and has not succeeded within
  `rules.stale_after` of its interval (counted from its last success, else from the time it entered its state)
  becomes `stale`.

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.modes import store as modes
from agent_hub.monitor import rules
from agent_hub.notifications.rules import Notification, _write
from agent_hub.orgs import rights
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, lock_task

Connection = psycopg.Connection[Any]
MODE = "monitor"
RUNNING, DEGRADED, STALE, PAUSED, OFF = "running", "degraded", "stale", "paused", "off"
PERSON, WAKE_CAP, COST_CAP, ERROR, TIMEOUT = "person", "wake_cap", "cost_cap", "error", "timeout"
ORDERED, OK = "ordered", "ok"
LOST = "lost"
KIND = "monitor.alert"
RECOVERED = "recovered"
SHOULD_RUN = (RUNNING, DEGRADED, STALE)
LIVE_SESSION = ("sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming")
"""The states of a main session whose VM can run a check (its device holds the VM)."""
_COLUMNS = (
    "task_id, org_id, wg_id, state, reason, interval_s, wakes_per_hour, daily_cost_cap_micro_usd, check_version,"
    " last_started_at, last_ok_at, last_hit_at, last_error_code, paused_by, cost_day, cost_base_micro_usd, state_at,"
    " created_at, updated_at"
)


@dataclass(frozen=True)
class Monitor:
    """One row of `hub.monitor` in the order of `_COLUMNS`."""

    task_id: UUID
    org_id: UUID
    wg_id: UUID
    state: str
    reason: str | None
    interval_s: int
    wakes_per_hour: int
    daily_cost_cap_micro_usd: int
    check_version: int | None
    last_started_at: datetime | None
    last_ok_at: datetime | None
    last_hit_at: datetime | None
    last_error_code: str | None
    paused_by: UUID | None
    cost_day: date | None
    cost_base_micro_usd: int | None
    state_at: datetime
    created_at: datetime
    updated_at: datetime


def load(connection: Connection, task_id: UUID, *, lock: bool = False) -> Monitor | None:
    found = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.monitor WHERE task_id = %s" + (" FOR UPDATE" if lock else ""), (task_id,)
    ).fetchone()
    return None if found is None else Monitor(*found)


def virtual(task: TaskRow, now: datetime) -> Monitor:
    """The monitor a task with the mode on and no row yet has: the defaults (a read writes nothing)."""
    return Monitor(
        task.id,
        task.org_id,
        task.wg_id,
        RUNNING,
        None,
        rules.DEFAULT_INTERVAL_S,
        rules.DEFAULT_WAKES_PER_HOUR,
        rules.DEFAULT_COST_CAP_MICRO_USD,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        now,
        now,
        now,
    )


def ensure(connection: Connection, task: TaskRow, now: datetime) -> Monitor | None:
    """The task's monitor row, written with the defaults while the mode is on and none exists (module docstring);
    None for a task that never had the mode on."""
    if modes.is_on(connection, task.id, MODE):
        connection.execute(
            "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour,"
            " daily_cost_cap_micro_usd, state_at, created_at, updated_at) VALUES (%s, %s, %s, 'running', %s, %s, %s,"
            " %s, %s, %s) ON CONFLICT (task_id) DO NOTHING",
            (
                task.id,
                task.org_id,
                task.wg_id,
                rules.DEFAULT_INTERVAL_S,
                rules.DEFAULT_WAKES_PER_HOUR,
                rules.DEFAULT_COST_CAP_MICRO_USD,
                now,
                now,
                now,
            ),
        )
    return load(connection, task.id, lock=True)


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def task_cost(connection: Connection, task_id: UUID) -> int:
    """The cost the hub counted for all sessions of the task (micro USD)."""
    found = connection.execute(
        "SELECT COALESCE(sum(u.cost_micro_usd), 0) FROM hub.usage_counter u JOIN hub.session s ON s.id = u.session_id"
        " WHERE s.task_id = %s",
        (task_id,),
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def cost_today(monitor: Monitor, total: int, now: datetime) -> int:
    """The cost of the UTC day of `now` (0 before the day's base is taken)."""
    if monitor.cost_day != now.astimezone(UTC).date() or monitor.cost_base_micro_usd is None:
        return 0
    return max(0, total - monitor.cost_base_micro_usd)


def wakes_last_hour(connection: Connection, task_id: UUID, now: datetime) -> int:
    found = connection.execute(
        "SELECT count(*) FROM hub.monitor_wake WHERE task_id = %s AND ordered_at > %s",
        (task_id, now - timedelta(hours=1)),
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def open_hits(connection: Connection, task_id: UUID) -> list[rules.Open]:
    rows = connection.execute(
        "SELECT id, digest, fingerprint, severity, acked, muted_until FROM hub.monitor_hit WHERE task_id = %s"
        " AND state = 'open' ORDER BY opened_at, id",
        (task_id,),
    ).fetchall()
    return [rules.Open(str(row[0]), row[1], row[2], row[3], row[4], row[5]) for row in rows]


def as_json(connection: Connection, monitor: Monitor, *, on: bool, now: datetime) -> dict[str, Any]:
    """The API form of a monitor (`common.json#/$defs/monitor`)."""
    hits = connection.execute(
        "SELECT digest, severity, opened_at, acked, muted_until FROM hub.monitor_hit WHERE task_id = %s"
        " AND state = 'open' ORDER BY opened_at DESC, id DESC LIMIT %s",
        (monitor.task_id, rules.MAX_HITS),
    ).fetchall()
    last = connection.execute(
        "SELECT id, state, error_code, ordered_at, ended_at, hits FROM hub.monitor_run WHERE task_id = %s"
        " ORDER BY ordered_at DESC, id DESC LIMIT 1",
        (monitor.task_id,),
    ).fetchone()
    return {
        "task_id": str(monitor.task_id),
        "state": monitor.state if on else OFF,
        "reason": monitor.reason if on else None,
        "state_at": format_time(monitor.state_at),
        "interval_s": monitor.interval_s,
        "wakes_per_hour": monitor.wakes_per_hour,
        "daily_cost_cap_micro_usd": monitor.daily_cost_cap_micro_usd,
        "check_version": monitor.check_version,
        "last_started_at": _time(monitor.last_started_at),
        "last_ok_at": _time(monitor.last_ok_at),
        "last_hit_at": _time(monitor.last_hit_at),
        "last_error_code": monitor.last_error_code,
        "last_run": None
        if last is None
        else {
            "run_id": str(last[0]),
            "state": last[1],
            "error_code": last[2],
            "ordered_at": format_time(last[3]),
            "ended_at": _time(last[4]),
            "hits": last[5],
        },
        "open_hits": [
            {
                "digest": row[0],
                "severity": row[1],
                "opened_at": format_time(row[2]),
                "acked": row[3],
                "muted_until": _time(row[4]),
            }
            for row in hits
        ],
        "wakes_last_hour": wakes_last_hour(connection, monitor.task_id, now),
        "cost_today_micro_usd": cost_today(monitor, task_cost(connection, monitor.task_id), now),
    }


def alert(connection: Connection, task: TaskRow, event: str, now: datetime) -> list[Notification]:
    """One `monitor.alert` for the task's owner while the owner reads the task's workgroup (`ref` = the event)."""
    if not rights.can(connection, task.owner_id, rights.TASK_READ, wg_id=task.wg_id):
        return []
    return _write(
        connection, task.owner_id, KIND, now, org_id=task.org_id, wg_id=task.wg_id, task_id=task.id, ref=event
    )


def set_state(
    connection: Connection,
    task: TaskRow,
    monitor: Monitor,
    state: str,
    reason: str | None,
    *,
    actor: Actor,
    now: datetime,
    paused_by: UUID | None = None,
) -> tuple[Monitor, list[Notification]]:
    """Move the monitor to another `state` or reason (module docstring; every caller checks that it changes)."""
    connection.execute(
        "UPDATE hub.monitor SET state = %s, reason = %s, paused_by = %s, state_at = %s, updated_at = %s"
        " WHERE task_id = %s",
        (state, reason, paused_by if state == PAUSED else None, now, now, task.id),
    )
    audit(
        connection,
        actor,
        "monitor.state",
        task,
        now,
        detail={"state": state, "reason": reason, "from_state": monitor.state, "from_reason": monitor.reason},
    )
    event = _event(monitor, state, reason)
    notices = [] if event is None else alert(connection, task, event, now)
    return cast(Monitor, load(connection, task.id)), notices


def _event(before: Monitor, state: str, reason: str | None) -> str | None:
    if state == DEGRADED:
        return DEGRADED if before.state != DEGRADED else None
    if state == STALE:
        return STALE
    if state == PAUSED:
        return reason if reason in (WAKE_CAP, COST_CAP) else None
    if before.state in (DEGRADED, STALE):
        return RECOVERED
    return None


def update(
    connection: Connection, task: TaskRow, monitor: Monitor, changes: dict[str, Any], *, user: UUID, now: datetime
) -> tuple[Monitor, list[Notification]]:
    """A person's change (`PUT /v1/tasks/{task}/monitor`): the settings and pause/resume; audited `monitor.update`
    with the fields that changed."""
    actor = Actor("user", user)
    changed: dict[str, Any] = {}
    for name in ("interval_s", "wakes_per_hour", "daily_cost_cap_micro_usd"):
        value = changes.get(name)
        if value is not None and value != getattr(monitor, name):
            changed[name] = value
    if changed:
        assignments = ", ".join(f"{name} = %s" for name in changed)
        connection.execute(
            f"UPDATE hub.monitor SET {assignments}, updated_at = %s WHERE task_id = %s",
            (*changed.values(), now, task.id),
        )
    paused = changes.get("paused")
    notices: list[Notification] = []
    current = cast(Monitor, load(connection, task.id))
    if paused is True and current.state != PAUSED:
        current, notices = set_state(connection, task, current, PAUSED, PERSON, actor=actor, now=now, paused_by=user)
        changed["paused"] = True
    elif paused is False and current.state == PAUSED:
        current, notices = set_state(connection, task, current, RUNNING, None, actor=actor, now=now)
        connection.execute("UPDATE hub.monitor SET last_started_at = NULL WHERE task_id = %s", (task.id,))
        changed["paused"] = False
        current = cast(Monitor, load(connection, task.id))
    if changed:
        audit(connection, actor, "monitor.update", task, now, detail=changed)
    else:
        unchanged()
    return current, notices


def live_main_session(connection: Connection, task_id: UUID) -> tuple[UUID, UUID] | None:
    """The newest main session of the task that is live on a device, with its device."""
    found = connection.execute(
        "SELECT id, device_id FROM hub.session WHERE task_id = %s AND depth = 0 AND device_id IS NOT NULL"
        " AND state = ANY(%s) ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id, list(LIVE_SESSION)),
    ).fetchone()
    return None if found is None else (cast(UUID, found[0]), cast(UUID, found[1]))


def candidates(connection: Connection) -> list[UUID]:
    """The tasks whose monitor the sweep looks at: the mode on, the task not closed."""
    rows = connection.execute(
        "SELECT m.task_id FROM hub.monitor m JOIN hub.task t ON t.id = m.task_id JOIN hub.task_mode tm ON"
        " tm.task_id = m.task_id AND tm.mode = %s AND tm.state = 'on' WHERE t.state <> 'closed' ORDER BY m.task_id",
        (MODE,),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


@dataclass
class Swept:
    """What one sweep of a monitor changed: the notices to publish and the devices to tell (`reconcile`)."""

    notices: list[Notification]
    devices: list[UUID]


def sweep(connection: Connection, task_id: UUID, now: datetime) -> Swept:
    """One sweep of the task's monitor, the task locked first (the lock order of the tasks area): the daily cost cap,
    a lost run, a stale monitor and the next run (module docstring)."""
    swept = Swept([], [])
    task = lock_task(connection, task_id)
    monitor = load(connection, task_id, lock=True)
    if task is None or monitor is None or task.state == "closed" or not modes.is_on(connection, task_id, MODE):
        return swept
    swept.notices += _cost(connection, task, monitor, now)
    wake, notices = _lose_overdue(connection, task, now)
    swept.notices += notices
    if wake is not None:
        swept.devices += [device for device in [_wake_device(connection, task_id)] if device is not None]
    swept.notices += _stale(connection, task, now)
    ordered = _order_due(connection, task, now)
    if ordered is not None:
        swept.devices.append(ordered)
    return swept


def _wake_device(connection: Connection, task_id: UUID) -> UUID | None:
    live = live_main_session(connection, task_id)
    return None if live is None else live[1]


def _order_due(connection: Connection, task: TaskRow, now: datetime) -> UUID | None:
    """Order the task's next run when it is due (module docstring); the device that is to run it."""
    monitor = cast(Monitor, load(connection, task.id))
    if monitor.state not in SHOULD_RUN or monitor.check_version is None:
        return None
    if not rules.due(monitor.last_started_at, monitor.interval_s, now):
        return None
    pending = connection.execute(
        "SELECT 1 FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'", (task.id,)
    ).fetchone()
    live = live_main_session(connection, task.id)
    if pending is not None or live is None:
        return None
    session, device = live
    connection.execute(
        "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ordered', %s, %s)",
        (uuid7(), task.id, session, device, monitor.check_version, rules.timeout_s(monitor.interval_s), now),
    )
    connection.execute(
        "UPDATE hub.monitor SET last_started_at = %s, updated_at = %s WHERE task_id = %s", (now, now, task.id)
    )
    return device


def _lose_overdue(connection: Connection, task: TaskRow, now: datetime) -> tuple[UUID | None, list[Notification]]:
    """End the task's ordered run as `timeout` (`lost`) once it is overdue; the wake it ordered and the notices."""
    found = connection.execute(
        "SELECT id, ordered_at, timeout_s FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered' FOR UPDATE",
        (task.id,),
    ).fetchone()
    if found is None or found[1] + rules.lost_after(found[2]) > now:
        return None, []
    connection.execute(
        "UPDATE hub.monitor_run SET state = 'timeout', error_code = %s, reported_at = %s WHERE id = %s",
        (LOST, now, found[0]),
    )
    monitor = cast(Monitor, load(connection, task.id))
    run_id = cast(UUID, found[0])
    return _failed(connection, task, monitor, run_id=run_id, reason=TIMEOUT, code=LOST, now=now, actor=HUB)


def _failed(
    connection: Connection,
    task: TaskRow,
    monitor: Monitor,
    *,
    run_id: UUID,
    reason: str,
    code: str | None,
    now: datetime,
    actor: Actor,
) -> tuple[UUID | None, list[Notification]]:
    """A run that failed: the error code kept, and a monitor that should run becomes `degraded` once, with one wake;
    the wake and the notices."""
    connection.execute(
        "UPDATE hub.monitor SET last_error_code = %s, updated_at = %s WHERE task_id = %s",
        (code or reason, now, task.id),
    )
    if monitor.state not in (RUNNING, STALE):
        return None, []
    current, notices = set_state(connection, task, monitor, DEGRADED, reason, actor=actor, now=now)
    wake, more = _order_wake(connection, task, current, run_id=run_id, kind="degraded", counts=(0, 0, 0), now=now)
    return wake, notices + more


def _order_wake(
    connection: Connection,
    task: TaskRow,
    monitor: Monitor,
    *,
    run_id: UUID,
    kind: str,
    counts: tuple[int, int, int],
    now: datetime,
) -> tuple[UUID | None, list[Notification]]:
    """Order a wake, or pause the monitor at its wake cap (module docstring)."""
    if wakes_last_hour(connection, task.id, now) >= monitor.wakes_per_hour:
        _current, notices = set_state(connection, task, monitor, PAUSED, WAKE_CAP, actor=HUB, now=now)
        return None, notices
    wake = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, run_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (wake, task.id, run_id, kind, *counts, now),
    )
    connection.execute("UPDATE hub.monitor_run SET woke = true WHERE id = %s", (run_id,))
    audit(
        connection,
        HUB,
        "monitor.wake",
        task,
        now,
        detail={
            "wake_id": str(wake),
            "run_id": str(run_id),
            "kind": kind,
            "new": counts[0],
            "changed": counts[1],
            "cleared": counts[2],
        },
    )
    return wake, []


@dataclass(frozen=True)
class Report:
    """The checked body of a run's report (`PUT /v1/device/tasks/{task}/monitor/runs/{run}`)."""

    outcome: str
    error_code: str | None
    started_at: datetime
    ended_at: datetime
    hits: Sequence[rules.Reported]
    operations: int
    result_sealed: bytes | None
    state_sealed: bytes | None


def report(
    connection: Connection, task: TaskRow, *, device: UUID, run_id: UUID, body: Report, now: datetime
) -> tuple[UUID | None, list[Notification]]:
    """Store a run's report (module docstring); the wake it ordered and the notices."""
    found = connection.execute(
        "SELECT task_id, device_id, state FROM hub.monitor_run WHERE id = %s FOR UPDATE", (run_id,)
    ).fetchone()
    if found is None or found[0] != task.id or found[1] != device:
        raise HubError("not_found")
    if found[2] != ORDERED:
        unchanged()
        wake = connection.execute("SELECT id FROM hub.monitor_wake WHERE run_id = %s", (run_id,)).fetchone()
        return (None if wake is None else cast(UUID, wake[0])), []
    monitor = cast(Monitor, load(connection, task.id, lock=True))
    ok = body.outcome == OK
    audit(
        connection,
        Actor("device", device),
        "monitor.run",
        task,
        now,
        detail={
            "run_id": str(run_id),
            "outcome": body.outcome,
            "error_code": None if ok else body.error_code,
            "hits": len(body.hits),
            "operations": body.operations,
        },
        device_id=device,
    )
    connection.execute(
        "UPDATE hub.monitor_run SET state = %s, error_code = %s, started_at = %s, ended_at = %s, reported_at = %s,"
        " operations = %s, hits = %s, result_sealed = %s, state_sealed = %s WHERE id = %s",
        (
            body.outcome,
            None if ok else body.error_code,
            body.started_at,
            body.ended_at,
            now,
            body.operations,
            len(body.hits),
            body.result_sealed,
            body.state_sealed if ok else None,
            run_id,
        ),
    )
    if not ok:
        actor = Actor("device", device)
        return _failed(
            connection, task, monitor, run_id=run_id, reason=body.outcome, code=body.error_code, now=now, actor=actor
        )
    return _succeeded(connection, task, monitor, run_id=run_id, body=body, now=now, device=device)


def _succeeded(
    connection: Connection, task: TaskRow, monitor: Monitor, *, run_id: UUID, body: Report, now: datetime, device: UUID
) -> tuple[UUID | None, list[Notification]]:
    connection.execute(
        "UPDATE hub.monitor SET last_ok_at = %s, last_error_code = NULL, updated_at = %s WHERE task_id = %s",
        (body.ended_at, now, task.id),
    )
    notices: list[Notification] = []
    if monitor.state in (DEGRADED, STALE):
        monitor, notices = set_state(connection, task, monitor, RUNNING, None, actor=Actor("device", device), now=now)
    current = open_hits(connection, task.id)
    mutes = _mutes(connection, task.id, [item.digest for item in body.hits])
    result = rules.classify(current, body.hits, ok=True, now=now, mutes=mutes)
    for item, muted in result.opened:
        connection.execute(
            "INSERT INTO hub.monitor_hit (id, task_id, digest, fingerprint, severity, state, opened_run, opened_at,"
            " muted_until) VALUES (%s, %s, %s, %s, %s, 'open', %s, %s, %s)",
            (uuid7(), task.id, item.digest, item.fingerprint, item.severity, run_id, now, muted),
        )
    for hit, item in result.changed:
        connection.execute(
            "UPDATE hub.monitor_hit SET fingerprint = %s, severity = %s, changed_run = %s, changed_at = %s"
            " WHERE id = %s",
            (item.fingerprint, item.severity, run_id, now, hit.id),
        )
    for hit in result.cleared:
        connection.execute(
            "UPDATE hub.monitor_hit SET state = 'cleared', cleared_run = %s, cleared_at = %s WHERE id = %s",
            (run_id, now, hit.id),
        )
    if result.opened or result.changed:
        connection.execute("UPDATE hub.monitor SET last_hit_at = %s WHERE task_id = %s", (now, task.id))
    if not result.wakes or monitor.state == PAUSED:
        return None, notices
    counts = (result.waking_new, result.waking_changed, result.waking_cleared)
    wake, more = _order_wake(connection, task, monitor, run_id=run_id, kind="hits", counts=counts, now=now)
    return wake, notices + more


def _mutes(connection: Connection, task_id: UUID, digests: list[str]) -> dict[str, datetime | None]:
    """The `muted_until` of the newest row of each digest (a mute is carried into a new opening, module docstring)."""
    if not digests:
        return {}
    rows = connection.execute(
        "SELECT DISTINCT ON (digest) digest, muted_until FROM hub.monitor_hit WHERE task_id = %s AND digest = ANY(%s)"
        " ORDER BY digest, opened_at DESC, id DESC",
        (task_id, digests),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def delivered(connection: Connection, task: TaskRow, wake_id: UUID, device: UUID, now: datetime) -> None:
    """The device delivered the wake (`404 not_found` for a wake of another task); a repeat changes nothing."""
    found = connection.execute(
        "SELECT task_id, delivered_at FROM hub.monitor_wake WHERE id = %s FOR UPDATE", (wake_id,)
    ).fetchone()
    if found is None or found[0] != task.id:
        raise HubError("not_found")
    if found[1] is not None:
        unchanged()
        return
    connection.execute(
        "UPDATE hub.monitor_wake SET delivered_at = %s, delivered_by = %s WHERE id = %s", (now, device, wake_id)
    )
    audit(
        connection,
        Actor("device", device),
        "monitor.delivered",
        task,
        now,
        detail={"wake_id": str(wake_id)},
        device_id=device,
    )


def _cost(connection: Connection, task: TaskRow, monitor: Monitor, now: datetime) -> list[Notification]:
    """The daily cost cap of one monitor (module docstring)."""
    today = now.astimezone(UTC).date()
    total = task_cost(connection, task.id)
    if monitor.cost_day != today:
        connection.execute(
            "UPDATE hub.monitor SET cost_day = %s, cost_base_micro_usd = %s, updated_at = %s WHERE task_id = %s",
            (today, total, now, task.id),
        )
        if (monitor.state, monitor.reason) == (PAUSED, COST_CAP):
            set_state(connection, task, monitor, RUNNING, None, actor=HUB, now=now)
        return []
    if monitor.state == PAUSED or cost_today(monitor, total, now) < monitor.daily_cost_cap_micro_usd:
        return []
    return set_state(connection, task, monitor, PAUSED, COST_CAP, actor=HUB, now=now)[1]


def _stale(connection: Connection, task: TaskRow, now: datetime) -> list[Notification]:
    """Mark the monitor `stale` when it should run and has not succeeded for too long (module docstring)."""
    monitor = cast(Monitor, load(connection, task.id))
    if monitor.state not in (RUNNING, DEGRADED) or monitor.check_version is None:
        return []
    since = max(monitor.last_ok_at or monitor.state_at, monitor.state_at)
    if since + rules.stale_after(monitor.interval_s) > now:
        return []
    return set_state(connection, task, monitor, STALE, None, actor=HUB, now=now)[1]
