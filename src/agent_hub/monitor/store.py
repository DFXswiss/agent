"""The records of monitors and their writers (ADR-940 sections 3, 4, 6, 7 and 9; hub migration
`20261211141501_monitor`).

- **The monitor row** (`hub.monitor`) is written the first time a person changes the monitor (`ensure`, from
  `PUT /v1/tasks/{task}/monitor`) or the session publishes its check (the device route of `monitor.set_check`,
  ADR-940 P2), with the defaults of `agent_hub.monitor.rules`; a read writes nothing (`virtual`). It stays when the
  mode is switched off (rule E-66); the API then shows the state `off`, and nothing is ordered for it.
- **States**: `running`, `degraded` (reason `error` or `timeout`), `stale` and `paused` (reason `person`, `wake_cap`
  or `cost_cap`). Every change goes through `set_state`, which audits `monitor.state` with the state it replaced and
  writes at most one notice (`monitor.alert`) for the task's owner: `degraded`, `stale`, `wake_cap`, `cost_cap`, and
  `recovered` when a successful run ends `degraded` or `stale`; the writer that changed the state (the person route,
  the run report, the sweep) also publishes the `task` frame built in its transaction (`changed_frame`), so the task
  row's `monitor_state` follows. A person's pause and resume send no notice. A person's
  pause replaces a pause of a cap (reason `person`), so the new UTC day does not resume it; a person's resume ends
  every pause, starts the wake cap's window afresh (`cap_since`), which also makes the next run due at once
  (`rules.due`; `last_started_at` stays the true start of the last run) and, when the cost of the day reached the
  daily cost cap, counts that cap afresh from the resume (`cost_base_micro_usd`).
- **Runs** (`sweep`, `report`): the sweep orders a run of every monitor that should run (`running`, `degraded`,
  `stale`), whose check has a version, whose task has a live main session on a device and no run ordered, once its
  interval passed; an ordered run that was not reported within its time limit and `REPORT_GRACE_S` ends `timeout`
  (`error_code` `lost`). The device's report ends an ordered run once (a repeat changes nothing and answers the stored
  wake); the hub's own time of the report is `last_reported_at`, of a successful one also `last_ok_at` (never the
  device's clock). A failed run makes a `running` monitor `degraded` with one wake, and a `stale` one too when the
  device reported the failure (a lost run of a stale monitor changes nothing); further failures send nothing. A
  successful run classifies the hits (`rules.classify`) and writes them.
- **Told hits and wakes** (`hub.monitor_hit.told_at`, `hub.monitor_wake`): a hit the session is to hear of (not quiet)
  stays untold until a wake tells it: a new open hit not told yet, an open hit changed since it was told, and a hit
  cleared after it was told. A quiet hit is marked told when it is written. After a successful run of a monitor that is
  not paused, one wake covers every untold hit - also those a pause or the wake cap held back - unless the wakes since
  `max(now - 1 h, cap_since)` reached `wakes_per_hour`: then the monitor pauses (`wake_cap`) and the hits stay untold.
  A wake is listed in the device state section until the device that serves the task's main session reports it
  delivered (`delivered`). Every telling is kept with the mark it replaced (`hub.monitor_tell`).
- **Mode off or task closed**: a report is stored but classifies, degrades and wakes nothing; the job ends the runs
  still ordered (`error`, `monitor_off`) and cancels the undelivered wakes of such tasks (`end_orphans`). A cancelled
  wake told nothing: each hit it told gets back the newest mark no cancelled wake set (its last delivered or still
  valid telling, a quiet mark, or none), walked back one telling at a time.
- **The daily cost cap**: the cost of the task's sessions since the start of the UTC day (the task's total minus the
  total taken at the day's first look, `cost_base_micro_usd`, or at a person's resume at the cap) pauses a monitor at
  its cap (`cost_cap`); a new UTC day resumes a monitor that only the cap paused.
- **Stale** (the monitor of the monitors): a monitor that should run (`running`, `degraded`) whose runs were not
  reported at all within `rules.stale_after` of its interval (counted from the last report, else from the time it
  entered its state) becomes `stale`. A check that keeps failing is reported and is therefore never stale.

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.modes import store as modes
from agent_hub.monitor import rules
from agent_hub.monitorops import notices
from agent_hub.notifications.rules import Notification, _write
from agent_hub.orgs import rights
from agent_hub.sessions import rows as task_rows
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, lock_task

Connection = psycopg.Connection[Any]
MODE = "monitor"
RUNNING, DEGRADED, STALE, PAUSED, OFF = "running", "degraded", "stale", "paused", "off"
PERSON, WAKE_CAP, COST_CAP, ERROR, TIMEOUT = "person", "wake_cap", "cost_cap", "error", "timeout"
ORDERED, OK = "ordered", "ok"
LOST, MONITOR_OFF = "lost", "monitor_off"
KIND = "monitor.alert"
RECOVERED = "recovered"
UNTIL_CLEARED = datetime(9999, 12, 31, tzinfo=UTC)
"""`muted_until` of a hit muted until it clears (`monitor.mute` without hours, ADR-940 P2): its clear ends the mute,
so a new opening of the digest does not carry it."""
SHOULD_RUN = (RUNNING, DEGRADED, STALE)
LIVE_SESSION = ("sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming")
"""The states of a main session whose VM can run a check (its device holds the VM)."""
ACTIVE = (
    "t.state <> 'closed' AND EXISTS (SELECT 1 FROM hub.task_mode tm WHERE tm.task_id = t.id AND tm.mode = 'monitor'"
    " AND tm.state = 'on')"
)
"""SQL over a task `t`: its monitor may run (the mode on, the task not closed)."""
UNTOLD = (
    "(state = 'open' AND (told_at IS NULL OR told_at < changed_at))"
    " OR (state = 'cleared' AND told_at IS NOT NULL AND told_at < cleared_at)"
)
"""SQL over `hub.monitor_hit`: a hit the session has not heard of in its current state (module docstring); the predicate
of the index `monitor_hit_untold`, so the hits a task told before are not read."""
_OPEN = (
    "INSERT INTO hub.monitor_hit (id, task_id, digest, fingerprint, severity, state, opened_run, opened_at,"
    " muted_until, told_at) SELECT t.id, %(task)s, t.digest, t.fingerprint, t.severity, 'open', %(run)s, %(now)s,"
    " t.muted_until, CASE WHEN t.quiet THEN %(now)s::timestamptz END FROM unnest(%(ids)s::uuid[], %(digests)s::text[],"
    " %(fingerprints)s::text[], %(severities)s::text[], %(mutes)s::timestamptz[], %(quiet)s::boolean[])"
    " AS t(id, digest, fingerprint, severity, muted_until, quiet)"
)
_CHANGE = (
    "UPDATE hub.monitor_hit h SET fingerprint = t.fingerprint, severity = t.severity, changed_run = %(run)s,"
    " changed_at = %(now)s, told_at = CASE WHEN t.quiet THEN %(now)s::timestamptz ELSE h.told_at END,"
    " told_wake = CASE WHEN t.quiet THEN NULL ELSE h.told_wake END"
    " FROM unnest(%(ids)s::uuid[], %(fingerprints)s::text[], %(severities)s::text[], %(quiet)s::boolean[])"
    " AS t(id, fingerprint, severity, quiet) WHERE h.id = t.id AND h.task_id = %(task)s"
)
_CLEAR = (
    "UPDATE hub.monitor_hit h SET state = 'cleared', cleared_run = %(run)s, cleared_at = %(now)s,"
    " told_at = CASE WHEN t.quiet THEN %(now)s::timestamptz ELSE h.told_at END,"
    " told_wake = CASE WHEN t.quiet THEN NULL ELSE h.told_wake END,"
    " muted_until = CASE WHEN h.muted_until = %(until_cleared)s THEN NULL ELSE h.muted_until END"
    " FROM unnest(%(ids)s::uuid[], %(quiet)s::boolean[]) AS t(id, quiet)"
    " WHERE h.id = t.id AND h.task_id = %(task)s"
)
"""The writes of a report's opened, changed and cleared hits (`_write_hits`)."""
_COLUMNS = (
    "task_id, org_id, wg_id, state, reason, interval_s, wakes_per_hour, daily_cost_cap_micro_usd, check_version,"
    " last_started_at, last_ok_at, last_reported_at, last_hit_at, last_error_code, paused_by, cap_since, cost_day,"
    " cost_base_micro_usd, state_at, created_at, updated_at"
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
    last_reported_at: datetime | None
    last_hit_at: datetime | None
    last_error_code: str | None
    paused_by: UUID | None
    cap_since: datetime | None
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
        task_id=task.id,
        org_id=task.org_id,
        wg_id=task.wg_id,
        state=RUNNING,
        reason=None,
        interval_s=rules.DEFAULT_INTERVAL_S,
        wakes_per_hour=rules.DEFAULT_WAKES_PER_HOUR,
        daily_cost_cap_micro_usd=rules.DEFAULT_COST_CAP_MICRO_USD,
        check_version=None,
        last_started_at=None,
        last_ok_at=None,
        last_reported_at=None,
        last_hit_at=None,
        last_error_code=None,
        paused_by=None,
        cap_since=None,
        cost_day=None,
        cost_base_micro_usd=None,
        state_at=now,
        created_at=now,
        updated_at=now,
    )


def ensure(connection: Connection, task: TaskRow, now: datetime) -> Monitor:
    """The task's monitor row, locked, written with the defaults when none exists (module docstring); the caller checked
    that the monitor may run (`active`), so a monitor that may not run never gets a record by a write."""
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
    return cast(Monitor, load(connection, task.id, lock=True))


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


def wakes_in_window(connection: Connection, monitor: Monitor, now: datetime) -> int:
    """The wakes of the wake cap's window: the last hour, from a person's resume at the earliest."""
    since = now - rules.CAP_WINDOW
    if monitor.cap_since is not None and monitor.cap_since > since:
        since = monitor.cap_since
    found = connection.execute(
        "SELECT count(*) FROM hub.monitor_wake WHERE task_id = %s AND ordered_at > %s", (monitor.task_id, since)
    ).fetchone()
    return int(cast(tuple[int], found)[0])


def open_hits(connection: Connection, task_id: UUID) -> list[rules.Open]:
    rows = connection.execute(
        "SELECT id, digest, fingerprint, severity, acked, muted_until FROM hub.monitor_hit WHERE task_id = %s"
        " AND state = 'open' ORDER BY opened_at, id",
        (task_id,),
    ).fetchall()
    return [rules.Open(str(row[0]), row[1], row[2], row[3], row[4], row[5]) for row in rows]


def load_all(connection: Connection, task_ids: list[UUID]) -> dict[UUID, Monitor]:
    """The records of the tasks that have one, by task, in one statement."""
    rows = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.monitor WHERE task_id = ANY(%s::uuid[])", (task_ids,)
    ).fetchall()
    return {row[0]: Monitor(*row) for row in rows}


@dataclass(frozen=True)
class _Figures:
    """What the API form of a monitor names besides its record: the open hits, the last run, the wakes of the last
    hour and the cost of all sessions of the task."""

    hits: list[tuple[Any, ...]]
    last: tuple[Any, ...] | None
    wakes: int
    cost: int


def _figures(connection: Connection, monitors: Sequence[Monitor], now: datetime) -> dict[UUID, _Figures]:
    """The figures of every monitor of `monitors`, each kind in one statement for all of them, so a list costs four
    statements whatever its length (ADR-1191). The cost is read only for a monitor whose base was taken today: for
    every other one `cost_today` is 0 whatever the sessions cost."""
    tasks = [monitor.task_id for monitor in monitors]
    hits: dict[UUID, list[tuple[Any, ...]]] = {task: [] for task in tasks}
    for row in connection.execute(
        "SELECT h.* FROM unnest(%s::uuid[]) AS x(id) CROSS JOIN LATERAL (SELECT task_id, digest, severity, opened_at,"
        " acked, muted_until, id FROM hub.monitor_hit WHERE task_id = x.id AND state = 'open'"
        " ORDER BY opened_at DESC, id DESC LIMIT %s) AS h ORDER BY h.opened_at DESC, h.id DESC",
        (tasks, rules.MAX_HITS),
    ).fetchall():
        hits[row[0]].append(row[1:6])
    runs = connection.execute(
        "SELECT r.* FROM unnest(%s::uuid[]) AS x(id) CROSS JOIN LATERAL (SELECT task_id, id, state, error_code,"
        " ordered_at, ended_at, hits FROM hub.monitor_run WHERE task_id = x.id"
        " ORDER BY ordered_at DESC, id DESC LIMIT 1) AS r",
        (tasks,),
    ).fetchall()
    last = {row[0]: row[1:] for row in runs}
    wakes = dict(
        connection.execute(
            "SELECT task_id, count(*) FROM hub.monitor_wake WHERE task_id = ANY(%s::uuid[]) AND ordered_at > %s"
            " GROUP BY task_id",
            (tasks, now - rules.CAP_WINDOW),
        ).fetchall()
    )
    today = now.astimezone(UTC).date()
    costs = dict(
        connection.execute(
            "SELECT s.task_id, sum(u.cost_micro_usd) FROM hub.session s JOIN hub.usage_counter u ON u.session_id = s.id"
            " WHERE s.task_id = ANY(%s::uuid[]) GROUP BY s.task_id",
            ([monitor.task_id for monitor in monitors if monitor.cost_day == today],),
        ).fetchall()
    )
    return {
        task: _Figures(hits[task], last.get(task), int(wakes.get(task, 0)), int(costs.get(task) or 0)) for task in tasks
    }


def as_json(connection: Connection, monitor: Monitor, *, on: bool, now: datetime) -> dict[str, Any]:
    """The API form of a monitor (`common.json#/$defs/monitor`)."""
    return as_jsons(connection, [(monitor, on)], now=now)[0]


def as_jsons(
    connection: Connection, monitors: Sequence[tuple[Monitor, bool]], *, now: datetime
) -> list[dict[str, Any]]:
    """The API form of every monitor, each with whether it may run (`active`), in their order."""
    figures = _figures(connection, [monitor for monitor, _on in monitors], now)
    return [_json(monitor, figures[monitor.task_id], on=on, now=now) for monitor, on in monitors]


def _json(monitor: Monitor, figures: _Figures, *, on: bool, now: datetime) -> dict[str, Any]:
    last = figures.last
    return {
        "task_id": str(monitor.task_id),
        "org_id": str(monitor.org_id),
        "wg_id": str(monitor.wg_id),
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
            for row in figures.hits
        ],
        "wakes_last_hour": figures.wakes,
        "cost_today_micro_usd": cost_today(monitor, figures.cost, now),
    }


def alert(connection: Connection, task: TaskRow, event: str, now: datetime) -> list[Notification]:
    """One `monitor.alert` for the task's owner while the owner reads the task's workgroup (`ref` = the event), and the
    same event as a notice to the owner's hosted orchestrator while the owner has one (`agent_hub.monitorops.notices`,
    ADR-940 section 7)."""
    if not rights.can(connection, task.owner_id, rights.TASK_READ, wg_id=task.wg_id):
        return []
    notices.order(connection, task, event, now)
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


def changed_frame(connection: Connection, task: TaskRow, before: str) -> dict[str, Any] | None:
    """The `task` frame (`rows.task_json`, with its `monitor_state`) when the state of the task's monitor is no longer
    `before`, else None: every change of the state (`set_state`) is published with the task row, so the task list's
    chip follows it. The caller's monitor exists."""
    if cast(Monitor, load(connection, task.id)).state == before:
        return None
    return cast(dict[str, Any], task_rows.task_json(connection, task.id))


def _event(before: Monitor, state: str, reason: str | None) -> str | None:
    if state in (DEGRADED, STALE):
        return state
    if state == PAUSED:
        return reason if reason in (WAKE_CAP, COST_CAP) else None
    return RECOVERED if before.state in (DEGRADED, STALE) else None


def update(
    connection: Connection, task: TaskRow, monitor: Monitor, changes: dict[str, Any], *, user: UUID, now: datetime
) -> tuple[Monitor, list[Notification]]:
    """A person's change (`PUT /v1/tasks/{task}/monitor`): the settings and pause/resume (module docstring); audited
    `monitor.update` with the fields that changed."""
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
    if paused is True and (current.state, current.reason) != (PAUSED, PERSON):
        current, notices = set_state(connection, task, current, PAUSED, PERSON, actor=actor, now=now, paused_by=user)
        changed["paused"] = True
    elif paused is False and current.state == PAUSED:
        total = task_cost(connection, task.id)
        if cost_today(current, total, now) >= current.daily_cost_cap_micro_usd:
            connection.execute(
                "UPDATE hub.monitor SET cost_day = %s, cost_base_micro_usd = %s WHERE task_id = %s",
                (now.astimezone(UTC).date(), total, task.id),
            )
        current, notices = set_state(connection, task, current, RUNNING, None, actor=actor, now=now)
        # the resume time makes the next run due at once (`rules.due`); `last_started_at` stays the true start
        connection.execute("UPDATE hub.monitor SET cap_since = %s WHERE task_id = %s", (now, task.id))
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


def active(connection: Connection, task: TaskRow) -> bool:
    """The monitor may run: its mode on and its task not closed (`ACTIVE`; the API names any other monitor `off`, as
    `agent_hub.sessions.rows.MONITOR_STATE` does)."""
    return task.state != "closed" and modes.is_on(connection, task.id, MODE)


def candidates(connection: Connection) -> list[UUID]:
    """The tasks whose monitor the sweep looks at: the mode on, the task not closed."""
    rows = connection.execute(
        f"SELECT m.task_id FROM hub.monitor m JOIN hub.task t ON t.id = m.task_id WHERE {ACTIVE} ORDER BY m.task_id"
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def end_orphans(connection: Connection, now: datetime) -> int:
    """End the runs still ordered and cancel the undelivered wakes of monitors that may no longer run (the mode off,
    the task closed), and clear the dead-man state the hub told of them (`down_since`, `down_restart`, `down_ok_at`,
    ADR-1495 section 2: a monitor switched on again while still without a run is told down once more, never left
    silent); the number of runs and wakes ended."""
    runs = connection.execute(
        "UPDATE hub.monitor_run r SET state = 'error', error_code = %s, reported_at = %s FROM hub.task t"
        f" WHERE t.id = r.task_id AND r.state = 'ordered' AND NOT ({ACTIVE})",
        (MONITOR_OFF, now),
    ).rowcount
    connection.execute(
        "UPDATE hub.monitor m SET down_since = NULL, down_restart = NULL, down_ok_at = NULL FROM hub.task t"
        f" WHERE t.id = m.task_id AND m.down_since IS NOT NULL AND NOT ({ACTIVE})"
    )
    cancelled = connection.execute(
        "UPDATE hub.monitor_wake w SET cancelled_at = %s FROM hub.task t WHERE t.id = w.task_id"
        f" AND w.delivered_at IS NULL AND w.cancelled_at IS NULL AND NOT ({ACTIVE}) RETURNING w.task_id",
        (now,),
    ).fetchall()
    tasks = sorted({row[0] for row in cancelled})
    # a cancelled wake told nothing: a hit whose mark is a cancelled wake's gets back the mark that wake replaced,
    # one telling per step, until its mark is a delivered or still valid wake's, a quiet mark or none
    while connection.execute(
        "UPDATE hub.monitor_hit h SET told_at = t.before_at, told_wake = t.before_wake FROM hub.monitor_tell t"
        " JOIN hub.monitor_wake w ON w.id = t.wake_id WHERE h.task_id = ANY(%s) AND t.wake_id = h.told_wake"
        " AND t.hit_id = h.id AND w.cancelled_at IS NOT NULL",
        (tasks,),
    ).rowcount:
        pass
    return runs + len(cancelled)


@dataclass
class Swept:
    """What one sweep of a monitor changed: the notices to publish, the devices to tell (`reconcile`) and, when it
    swept, the task with its monitor's state before the sweep (`before`), from which the job builds the `task` frame of
    a changed state (`changed_frame`) after the placement of the same transaction, so that frame carries the current
    row."""

    notices: list[Notification]
    devices: list[UUID]
    before: tuple[TaskRow, str] | None = None
    notified: list[UUID] = field(default_factory=list)
    """The devices to tell of a notice to the owner's hosted orchestrator (`notice_now`, ADR-1316 P4)."""


def moves(connection: Connection, monitor: Monitor, now: datetime) -> bool:
    """Whether `sweep` would write something for the monitor: its conditions, read without a lock (ADR-4716 section
    7). The caller checked that the monitor may run (`active`). The answer is a look, not the decision: `sweep` reads
    everything again under the locks."""
    return (
        _cost_moves(monitor, task_cost(connection, monitor.task_id), now)
        or _silent(monitor, now)
        or _overdue(connection, monitor.task_id, now) is not None
        or notices.has_ended(connection, monitor.task_id)
        or _next_run(connection, monitor, now) is not None
    )


def sweep(connection: Connection, task_id: UUID, now: datetime) -> Swept:
    """One sweep of the task's monitor, the task locked first (the lock order of the tasks area): the daily cost cap,
    a lost run, a stale monitor, the watched turns of sessions that ended (`notices.close_ended`, their notices' device
    told with `notice_now`) and the next run (module docstring)."""
    swept = Swept([], [])
    task = lock_task(connection, task_id)
    monitor = load(connection, task_id, lock=True)
    if task is None or monitor is None or not active(connection, task):
        return swept
    swept.notices += _cost(connection, task, monitor, now)
    wake, lost = _lose_overdue(connection, task, now)
    swept.notices += lost
    if wake is not None:
        swept.devices += [device for device in [wake_device(connection, task_id)] if device is not None]
    swept.notices += _stale(connection, task, now)
    for notice in notices.close_ended(connection, task, now):
        swept.notified += notices.devices_of(connection, notice)
    ordered = _order_due(connection, task, now)
    if ordered is not None:
        swept.devices.append(ordered)
    swept.before = (task, monitor.state)
    return swept


def wake_device(connection: Connection, task_id: UUID) -> UUID | None:
    """The device that serves the task's live main session, which delivers its wakes (none without one)."""
    live = live_main_session(connection, task_id)
    return None if live is None else live[1]


def has_ordered(connection: Connection, task_id: UUID) -> bool:
    """Whether a run of the task is ordered and not reported yet."""
    found = connection.execute(
        "SELECT 1 FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'", (task_id,)
    ).fetchone()
    return found is not None


def _next_run(connection: Connection, monitor: Monitor, now: datetime) -> tuple[UUID, UUID] | None:
    """The session and the device of the monitor's next run when it is due and can be ordered now (module docstring)."""
    if monitor.state not in SHOULD_RUN or monitor.check_version is None:
        return None
    if not rules.due(monitor.last_started_at, monitor.interval_s, now, resumed_at=monitor.cap_since):
        return None
    live = live_main_session(connection, monitor.task_id)
    if live is None or has_ordered(connection, monitor.task_id):
        return None
    # KONZEPT E-89: no run for a device below the minimum runner version; the failover sweep continues the resting
    # session on another device (`agent_hub.failover.outdated`), where the next sweep orders the run
    return None if runner_version.device_below(connection, live[1]) else live


def _order_due(connection: Connection, task: TaskRow, now: datetime) -> UUID | None:
    """Order the task's next run when it is due (module docstring); the device that is to run it."""
    monitor = cast(Monitor, load(connection, task.id))
    found = _next_run(connection, monitor, now)
    if found is None:
        return None
    session, device = found
    connection.execute(
        "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ordered', %s, %s)",
        (uuid7(), task.id, session, device, monitor.check_version, rules.timeout_s(monitor.interval_s), now),
    )
    connection.execute(
        "UPDATE hub.monitor SET last_started_at = %s, updated_at = %s WHERE task_id = %s", (now, now, task.id)
    )
    return device


def _overdue(connection: Connection, task_id: UUID, now: datetime, *, lock: bool = False) -> UUID | None:
    """The task's ordered run once it is overdue."""
    found = connection.execute(
        "SELECT id, ordered_at, timeout_s FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'"
        + (" FOR UPDATE" if lock else ""),
        (task_id,),
    ).fetchone()
    return None if found is None or found[1] + rules.lost_after(found[2]) > now else cast(UUID, found[0])


def _lose_overdue(connection: Connection, task: TaskRow, now: datetime) -> tuple[UUID | None, list[Notification]]:
    """End the task's ordered run as `timeout` (`lost`) once it is overdue; the wake it ordered and the notices."""
    run_id = _overdue(connection, task.id, now, lock=True)
    if run_id is None:
        return None, []
    connection.execute(
        "UPDATE hub.monitor_run SET state = 'timeout', error_code = %s, reported_at = %s WHERE id = %s",
        (LOST, now, run_id),
    )
    monitor = cast(Monitor, load(connection, task.id))
    failure = _Failure(run_id=run_id, reason=TIMEOUT, code=LOST, reported=False)
    return _failed(connection, task, monitor, failure, now=now, actor=HUB)


@dataclass(frozen=True)
class _Failure:
    run_id: UUID
    reason: str
    code: str | None
    reported: bool


def _failed(
    connection: Connection, task: TaskRow, monitor: Monitor, failure: _Failure, *, now: datetime, actor: Actor
) -> tuple[UUID | None, list[Notification]]:
    """A run that failed (module docstring): the error code kept; a `running` monitor, and a `stale` one whose device
    reported the failure, becomes `degraded` with one wake; the wake and the notices."""
    connection.execute(
        "UPDATE hub.monitor SET last_error_code = %s, updated_at = %s WHERE task_id = %s",
        (failure.code or failure.reason, now, task.id),
    )
    if not (monitor.state == RUNNING or (monitor.state == STALE and failure.reported)):
        return None, []
    current, notices = set_state(connection, task, monitor, DEGRADED, failure.reason, actor=actor, now=now)
    wake, more = _order_wake(connection, task, current, run_id=failure.run_id, kind="degraded", now=now)
    return wake, notices + more


def _untold(connection: Connection, task_id: UUID) -> tuple[int, int, int]:
    found = connection.execute(
        "SELECT count(*) FILTER (WHERE state = 'open' AND told_at IS NULL),"
        " count(*) FILTER (WHERE state = 'open' AND told_at < changed_at),"
        " count(*) FILTER (WHERE state = 'cleared' AND told_at IS NOT NULL AND told_at < cleared_at)"
        f" FROM hub.monitor_hit WHERE task_id = %s AND ({UNTOLD})",
        (task_id,),
    ).fetchone()
    new, changed, cleared = cast(tuple[int, int, int], found)
    return int(new), int(changed), int(cleared)


def _order_wake(
    connection: Connection, task: TaskRow, monitor: Monitor, *, run_id: UUID, kind: str, now: datetime
) -> tuple[UUID | None, list[Notification]]:
    """Order a wake that tells every untold hit, or pause the monitor at its wake cap (module docstring); a run with
    nothing to tell orders nothing and is no wake."""
    hits = kind == "hits"
    counts = _untold(connection, task.id) if hits else (0, 0, 0)
    if hits and counts == (0, 0, 0):
        return None, []
    if wakes_in_window(connection, monitor, now) >= monitor.wakes_per_hour:
        _current, notices = set_state(connection, task, monitor, PAUSED, WAKE_CAP, actor=HUB, now=now)
        return None, notices
    wake = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, run_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (wake, task.id, run_id, kind, *counts, now),
    )
    if hits:
        # each telling is kept with the mark it replaced, so a cancellation can give it back (`end_orphans`)
        connection.execute(
            "INSERT INTO hub.monitor_tell (wake_id, hit_id, task_id, before_at, before_wake, told_at)"
            f" SELECT %s, id, task_id, told_at, told_wake, %s FROM hub.monitor_hit WHERE task_id = %s AND ({UNTOLD})",
            (wake, now, task.id),
        )
        connection.execute(
            "UPDATE hub.monitor_hit h SET told_at = %s, told_wake = %s FROM hub.monitor_tell t"
            " WHERE t.wake_id = %s AND t.hit_id = h.id",
            (now, wake, wake),
        )
    connection.execute("UPDATE hub.monitor_run SET woke = true WHERE id = %s", (run_id,))
    detail: dict[str, Any] = {"wake_id": str(wake), "run_id": str(run_id), "kind": kind}
    detail.update(new=counts[0], changed=counts[1], cleared=counts[2])
    audit(connection, HUB, "monitor.wake", task, now, detail=detail)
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
    actor = Actor("device", device)
    detail: dict[str, Any] = {
        "run_id": str(run_id),
        "outcome": body.outcome,
        "error_code": None if ok else body.error_code,
    }
    detail.update(hits=len(body.hits), operations=body.operations)
    audit(connection, actor, "monitor.run", task, now, detail=detail, device_id=device)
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
    connection.execute(
        "UPDATE hub.monitor SET last_reported_at = %s, updated_at = %s WHERE task_id = %s", (now, now, task.id)
    )
    if not active(connection, task):
        return None, []
    if not ok:
        failure = _Failure(run_id=run_id, reason=body.outcome, code=body.error_code, reported=True)
        return _failed(connection, task, monitor, failure, now=now, actor=actor)
    return _succeeded(connection, task, monitor, run_id=run_id, body=body, now=now, actor=actor)


def _succeeded(
    connection: Connection, task: TaskRow, monitor: Monitor, *, run_id: UUID, body: Report, now: datetime, actor: Actor
) -> tuple[UUID | None, list[Notification]]:
    connection.execute(
        "UPDATE hub.monitor SET last_ok_at = %s, updated_at = %s WHERE task_id = %s", (now, now, task.id)
    )
    notices: list[Notification] = []
    if monitor.state in (DEGRADED, STALE):
        monitor, notices = set_state(connection, task, monitor, RUNNING, None, actor=actor, now=now)
    mutes = _mutes(connection, task.id, [item.digest for item in body.hits])
    result = rules.classify(open_hits(connection, task.id), body.hits, now=now, mutes=mutes)
    _write_hits(connection, task.id, result, run_id=run_id, now=now)
    if result.opened or result.changed:
        connection.execute("UPDATE hub.monitor SET last_hit_at = %s WHERE task_id = %s", (now, task.id))
    if monitor.state == PAUSED:
        return None, notices
    wake, more = _order_wake(connection, task, monitor, run_id=run_id, kind="hits", now=now)
    return wake, notices + more


def _write_hits(
    connection: Connection, task_id: UUID, result: rules.Classified, *, run_id: UUID, now: datetime
) -> None:
    """Write what a report changes, one statement each for the opened, the changed and the cleared hits, whatever their
    number (a report of `rules.MAX_HITS` hits that replaces as many made 100 statements)."""
    values = {"task": task_id, "run": run_id, "now": now}
    if result.opened:
        opened = result.opened
        connection.execute(
            _OPEN,
            {
                **values,
                "ids": [uuid7() for _ in opened],
                "digests": [new.item.digest for new in opened],
                "fingerprints": [new.item.fingerprint for new in opened],
                "severities": [new.item.severity for new in opened],
                "mutes": [new.muted_until for new in opened],
                "quiet": [new.quiet for new in opened],
            },
        )
    if result.changed:
        changed = result.changed
        connection.execute(
            _CHANGE,
            {
                **values,
                "ids": [known.hit.id for known in changed],
                "fingerprints": [known.item.fingerprint for known in changed],
                "severities": [known.item.severity for known in changed],
                "quiet": [known.quiet for known in changed],
            },
        )
    if result.cleared:
        gone = result.cleared
        connection.execute(
            _CLEAR,
            {
                **values,
                "ids": [hit.hit.id for hit in gone],
                "quiet": [hit.quiet for hit in gone],
                "until_cleared": UNTIL_CLEARED,
            },
        )


def _mutes(connection: Connection, task_id: UUID, digests: list[str]) -> dict[str, datetime | None]:
    """The `muted_until` of the newest row of each digest (a mute is carried into a new opening, module docstring): one
    probe of the index `monitor_hit_newest` per digest, whatever the number of hits the task had."""
    if not digests:
        return {}
    rows = connection.execute(
        "SELECT d.digest, h.muted_until FROM unnest(%s::text[]) AS d(digest) CROSS JOIN LATERAL (SELECT x.muted_until"
        " FROM hub.monitor_hit x WHERE x.task_id = %s AND x.digest = d.digest ORDER BY x.opened_at DESC, x.id DESC"
        " LIMIT 1) h",
        (sorted(set(digests)), task_id),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def delivered(connection: Connection, task: TaskRow, wake_id: UUID, device: UUID, now: datetime) -> None:
    """The device that serves the task's main session delivered the wake (`404 not_found` for a wake of another task,
    a cancelled one or another device); a repeat changes nothing. The wake's turn is watched in the session it went to
    (`turn_session`), whose end is reported apart (`agent_hub.monitorops.notices.turn_reported`)."""
    found = connection.execute(
        "SELECT task_id, delivered_at, cancelled_at FROM hub.monitor_wake WHERE id = %s FOR UPDATE", (wake_id,)
    ).fetchone()
    live = live_main_session(connection, task.id)
    if found is None or found[0] != task.id or found[2] is not None or live is None or live[1] != device:
        raise HubError("not_found")
    if found[1] is not None:
        unchanged()
        return
    connection.execute(
        "UPDATE hub.monitor_wake SET delivered_at = %s, delivered_by = %s, turn_session = %s WHERE id = %s",
        (now, device, live[0], wake_id),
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


def _cost_moves(monitor: Monitor, total: int, now: datetime) -> bool:
    """Whether the daily cost cap changes something: the first look of a UTC day, or the cost reached the cap."""
    if monitor.cost_day != now.astimezone(UTC).date():
        return True
    return monitor.state != PAUSED and cost_today(monitor, total, now) >= monitor.daily_cost_cap_micro_usd


def _cost(connection: Connection, task: TaskRow, monitor: Monitor, now: datetime) -> list[Notification]:
    """The daily cost cap of one monitor (module docstring)."""
    today = now.astimezone(UTC).date()
    total = task_cost(connection, task.id)
    if not _cost_moves(monitor, total, now):
        return []
    if monitor.cost_day != today:
        connection.execute(
            "UPDATE hub.monitor SET cost_day = %s, cost_base_micro_usd = %s, updated_at = %s WHERE task_id = %s",
            (today, total, now, task.id),
        )
        if (monitor.state, monitor.reason) == (PAUSED, COST_CAP):
            set_state(connection, task, monitor, RUNNING, None, actor=HUB, now=now)
        return []
    return set_state(connection, task, monitor, PAUSED, COST_CAP, actor=HUB, now=now)[1]


def _silent(monitor: Monitor, now: datetime) -> bool:
    """Whether the monitor should run and none of its runs was reported for too long (module docstring)."""
    if monitor.state not in (RUNNING, DEGRADED) or monitor.check_version is None:
        return False
    since = max(monitor.last_reported_at or monitor.state_at, monitor.state_at)
    return since + rules.stale_after(monitor.interval_s) <= now


def _stale(connection: Connection, task: TaskRow, now: datetime) -> list[Notification]:
    """Mark the monitor `stale` when it is silent (`_silent`)."""
    monitor = cast(Monitor, load(connection, task.id))
    if not _silent(monitor, now):
        return []
    return set_state(connection, task, monitor, STALE, None, actor=HUB, now=now)[1]
