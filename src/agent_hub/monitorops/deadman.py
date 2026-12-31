"""The dead-man alert of a monitor to its owner (ADR-1495 section 2; job `monitor.sweep`).

Independent of the monitor's session: the hub decides and writes a fixed German text, which the owner's hosted
orchestrator passes on word for word through its Telegram channel (`agent_hub.monitorops.messages`, channel
`orchestrator`, handed with the orchestrator's monitor notices of ADR-940 section 7). While the orchestrator's session
is not live the message waits, and the sweep places that session again (`agent_hub.monitorops.orchestrator`).

- **Down** (`judge`): the monitor's mode is on, its task not closed, its check has a version, a person has not paused
  it, and no run succeeded for longer than `rules.stale_after(interval)` (max(3 x interval, 600 s)), counted from the
  last successful run (`last_ok_at`), else from the first published check version (else the monitor's creation), and
  never from before a person's resume (`cap_since`). A pause of a cap (`wake_cap`, `cost_cap`) counts as down.
- **Told state** on `hub.monitor` (`down_since`: the hub's time it told the owner that the monitor is down;
  `down_restart`: `running` or `failed`, what it told of the restart; `down_ok_at`: the monitor's `last_ok_at` at
  that time), so nothing repeats while it is unchanged and a restart of the hub changes nothing.
- **Messages** (German, plain, one per transition):
  - up -> down: `Monitor #<n> läuft seit <HH:MM Europe/Zurich of the time counted from> nicht mehr: <reason>.
    Neustart <läuft|gescheitert>.`
  - while down, once when the restart state goes from `running` to `failed` (it never goes back while down):
    `Monitor #<n>: Neustart gescheitert, bitte prüfen.`
  - down -> up by a successful run newer than the one known when down was told (`recovered`): `Monitor #<n> läuft
    wieder.`
  A monitor that is no longer down without a newer successful run (a person paused or resumed it, or raised its
  interval) ends its told state without a message: the person acted on it.
- **Reasons** in plain German (`reason`): the newest main session waits unplaced -> `keine Maschine frei`; else the
  newest main session that ended (a placement of the same sweep does not hide it) failed `stalled` -> `die Sitzung
  hängt`, failed for want of a VM or device -> `keine Maschine frei`; paused `wake_cap` -> `zu viele Weckrufe,
  pausiert`; `cost_cap` -> `Tageskostengrenze erreicht, pausiert`; a check that keeps failing (`degraded`) -> `die
  Prüfung schlägt fehl`; otherwise `keine Prüfung gemeldet`. "Neustart gescheitert" when the hub places no further
  session by itself and none still starts or runs (`agent_hub.monitorops.placement.restart_state`).
- The hub cannot read task titles (sealed in the event `task.meta`, 04-crypto.md sections 4.3 and 7), so a message
  names the task's number only.
- A message is ordered only while the owner has a hosted orchestrator (`messages.order_orchestrator`); without one the
  in-app notification `monitor.alert` stays the owner's channel. The told state is kept all the same, and cleared
  when the monitor may no longer run (`agent_hub.monitor.store.end_orphans`). The stale and recovered notices to the
  orchestrator stay as they are.

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg

from agent_hub.monitor import rules
from agent_hub.monitor import store as monitors
from agent_hub.monitorops import messages, notices, placement
from agent_hub.sessions.taskstate import TaskRow, lock_task

Connection = psycopg.Connection[Any]
ZONE = ZoneInfo("Europe/Zurich")
RUNNING, FAILED = placement.RUNNING, placement.FAILED
STALLED = "die Sitzung hängt"
NO_MACHINE = "keine Maschine frei"
WAKE_CAP = "zu viele Weckrufe, pausiert"
COST_CAP = "Tageskostengrenze erreicht, pausiert"
CHECK_FAILS = "die Prüfung schlägt fehl"
NO_REPORT = "keine Prüfung gemeldet"
MACHINE_REASONS = frozenset(
    {
        "vm_start_failed",
        "vm_set_aside",
        "capacity_exhausted",
        "device_offline",
        "device_shutdown",
        "device_failed",
        "device_short",
        "unassigned",
    }
)
"""The failure reasons of a session (`contracts/enums/session-failure-reasons.json`) that mean no VM or device was
free for it."""
RESTART_WORDS = {RUNNING: "läuft", FAILED: "gescheitert"}
CAPS = {monitors.WAKE_CAP: WAKE_CAP, monitors.COST_CAP: COST_CAP}
"""The reasons of a pause of a cap."""


@dataclass(frozen=True)
class Down:
    """A monitor that is down: since when no run succeeded, why, and whether a restart can still come."""

    since: datetime
    reason: str
    restart: str


def _first_check(connection: Connection, task_id: UUID) -> datetime | None:
    found = connection.execute("SELECT min(set_at) FROM hub.monitor_check WHERE task_id = %s", (task_id,)).fetchone()
    return None if found is None else cast(datetime | None, found[0])


def reason(connection: Connection, monitor: monitors.Monitor) -> str:
    """Why the monitor is down, in plain German (module docstring)."""
    if monitor.state == monitors.PAUSED and monitor.reason in CAPS:
        return CAPS[monitor.reason]
    newest = placement.newest_main(connection, monitor.task_id)
    if newest is not None and newest[0] == "requested" and newest[2] is None:
        return NO_MACHINE  # the session waits for a device
    ended = placement.newest_main(connection, monitor.task_id, ended=True)
    failure = ended[1] if ended is not None and ended[0] == "failed" else None
    if failure == "stalled":
        return STALLED
    if failure in MACHINE_REASONS:
        return NO_MACHINE
    return CHECK_FAILS if monitor.state == monitors.DEGRADED else NO_REPORT


def judge(connection: Connection, monitor: monitors.Monitor, now: datetime) -> Down | None:
    """The monitor is down (module docstring), else None; the caller checked that it may run (mode on, task open)."""
    if monitor.check_version is None or (monitor.state, monitor.reason) == (monitors.PAUSED, monitors.PERSON):
        return None
    since = monitor.last_ok_at or _first_check(connection, monitor.task_id) or monitor.created_at
    if monitor.cap_since is not None and monitor.cap_since > since:
        since = monitor.cap_since
    if since + rules.stale_after(monitor.interval_s) > now:
        return None
    restart = placement.restart_state(connection, monitor.task_id, monitor, now)
    return Down(since, reason(connection, monitor), restart)


def recovered(monitor: monitors.Monitor, down_ok_at: datetime | None, now: datetime) -> bool:
    """A monitor that `judge` no longer finds down is up again through a successful run: a person has not paused it,
    its check has a version, its newest successful run (`last_ok_at`, not before a person's resume `cap_since`) is
    within the stale time, and that run is a newer one than the hub knew when it told the monitor down (`last_ok_at`
    is distinct from the told `down_ok_at`). Decided from why it is no longer down, never by comparing `last_ok_at`
    (the report's time) with `down_since` (the sweep's time): a run that succeeded just before the sweep told it down
    still ends the episode with `Monitor #<n> läuft wieder.`; a monitor no longer down only because a person raised
    its interval, without a new run, is not told up."""
    if monitor.check_version is None or (monitor.state, monitor.reason) == (monitors.PAUSED, monitors.PERSON):
        return False
    ok = monitor.last_ok_at
    if ok is None or ok == down_ok_at or (monitor.cap_since is not None and ok < monitor.cap_since):
        return False
    return ok + rules.stale_after(monitor.interval_s) > now


def _number(connection: Connection, task_id: UUID) -> str:
    found = connection.execute("SELECT number FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    return "?" if found is None or found[0] is None else str(found[0])


def down_text(number: str, down: Down) -> str:
    clock = down.since.astimezone(ZONE).strftime("%H:%M")
    return f"Monitor #{number} läuft seit {clock} nicht mehr: {down.reason}. Neustart {RESTART_WORDS[down.restart]}."


def restart_failed_text(number: str) -> str:
    return f"Monitor #{number}: Neustart gescheitert, bitte prüfen."


def up_text(number: str) -> str:
    return f"Monitor #{number} läuft wieder."


def _told(connection: Connection, task_id: UUID) -> tuple[datetime | None, str | None, datetime | None]:
    """The told state of a monitor that has a record (module docstring)."""
    found = connection.execute(
        "SELECT down_since, down_restart, down_ok_at FROM hub.monitor WHERE task_id = %s", (task_id,)
    ).fetchone()
    return cast(tuple[datetime | None, str | None, datetime | None], found)


def moves(connection: Connection, monitor: monitors.Monitor, now: datetime) -> bool:
    """Whether `sweep` would tell something or end the told state: its conditions, read without a lock; the caller
    checked that the monitor may run (ADR-4716 section 7)."""
    down_since, down_restart, _down_ok_at = _told(connection, monitor.task_id)
    down = judge(connection, monitor, now)
    if (down_since is None) != (down is None):
        return True
    return down is not None and (down_restart, down.restart) == (RUNNING, FAILED)


def sweep(connection: Connection, task_id: UUID, now: datetime) -> list[UUID]:
    """The dead-man alert of one monitor (module docstring), the task and the monitor locked; the devices to tell of a
    new Telegram message (`notice_now`)."""
    task = lock_task(connection, task_id)
    monitor = monitors.load(connection, task_id, lock=True)
    if task is None or monitor is None or not monitors.active(connection, task):
        return []
    down_since, down_restart, down_ok_at = _told(connection, task_id)
    down = judge(connection, monitor, now)
    number = _number(connection, task_id)
    event: tuple[str, str] | None = None
    if down_since is None and down is not None:
        _tell(connection, task, now, down.restart, monitor.last_ok_at)
        event = (messages.DOWN, down_text(number, down))
    elif down_since is not None and down is None:
        _tell(connection, task, None, None, None)
        if recovered(monitor, down_ok_at, now):
            event = (messages.UP, up_text(number))
    elif down is not None and down_restart == RUNNING and down.restart == FAILED:
        _tell(connection, task, down_since, FAILED, down_ok_at)
        event = (messages.RESTART_FAILED, restart_failed_text(number))
    return [] if event is None else _order(connection, task, *event, now)


def _tell(
    connection: Connection, task: TaskRow, since: datetime | None, restart: str | None, ok_at: datetime | None
) -> None:
    """Store the told state: when the hub told the monitor down, what it told of the restart, and the monitor's
    `last_ok_at` at that time (`down_ok_at`, ADR-1495 section 2); all three None end it."""
    connection.execute(
        "UPDATE hub.monitor SET down_since = %s, down_restart = %s, down_ok_at = %s WHERE task_id = %s",
        (since, restart, ok_at, task.id),
    )


def _order(connection: Connection, task: TaskRow, event: str, text: str, now: datetime) -> list[UUID]:
    if messages.order_orchestrator(connection, task, event, text, now) is None:
        return []
    return notices.owner_devices(connection, task.owner_id)
