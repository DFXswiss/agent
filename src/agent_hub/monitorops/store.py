"""What the device routes of a monitor's operations write and read (ADR-940 sections 2, 4 and 8; P2).

- **A check version** (`set_check`, the outcome of `monitor.set_check`): the device sealed the script with the
  monitor's key salt under the task's workgroup key; the hub keeps the sealed bytes, their SHA-256 (checked against
  the bytes) and the size of the script as the next version of `hub.monitor_check`, writes the monitor row with the
  defaults if it has none (`agent_hub.monitor.store.ensure`), makes the version the monitor's `check_version` and
  audits `monitor.check_set {version, size, sha256}`. A device that drew a new key salt says so (`first`): that is
  refused with `409 conflict` reason `check_exists` once the task has a version, so every version carries the salt of
  version 1 (the device then reads version 1 and seals again). A version that is not `first` needs version 1.
- **A mute** (`mute`, the outcome of `monitor.mute`): the hit of the digest - the open one, else the newest row of the
  digest, whose mute a new opening carries - is acknowledged (`ack`: no wake for a change) and/or muted: for `hours`,
  or until it clears (`UNTIL_CLEARED`, which the clear of the hit ends, `agent_hub.monitor.store`); `ack` without
  `hours` only acknowledges. A digest the monitor never reported is `404 not_found`. Audited `monitor.mute`.
- **The interval** (`interval`, the outcome of `monitor.configure`): audited `monitor.update {interval_s}` by the
  device when it changes; a brake is never the session's.
- **Sealed reads** (`check`, `run`): a stored check version, and a run with its outcome and its sealed result and
  state, for the device that runs the next check, delivers a wake or executes `monitor.result`. The hub never opens
  them.

Every write needs the mode on and the task open (`409 conflict` reason `monitor_off`). Every write runs in the
caller's transaction, whose route locks the task first; a sealed read is one statement on its own.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.db.arrays import uuid_array
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.modes import store as modes
from agent_hub.monitor import store as monitors
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
OPEN_OPERATION = ("accepted", "executing")
SET_CHECK, MUTE, CONFIGURE = "monitor.set_check", "monitor.mute", "monitor.configure"


def operation(connection: Connection, operation_id: UUID, *, task: TaskRow, device: UUID, op_type: str) -> UUID:
    """The session of an open operation `op_type` of this task that the calling device registered (`404 not_found`
    otherwise: the outcome of an executing operation only, as `PUT /v1/device/tasks/{task}/modes/{mode}`)."""
    found = connection.execute(
        "SELECT task_id, device_id, type, state, session_id FROM hub.operation WHERE id = %s", (operation_id,)
    ).fetchone()
    if found is None or (found[0], found[1], found[2]) != (task.id, device, op_type) or found[3] not in OPEN_OPERATION:
        raise HubError("not_found")
    return cast(UUID, found[4])


def _on(connection: Connection, task: TaskRow) -> None:
    if task.state == "closed" or not modes.is_on(connection, task.id, monitors.MODE):
        raise HubError("conflict", detail={"reason": monitors.MONITOR_OFF})


@dataclass(frozen=True)
class Check:
    """The checked body of `PUT /v1/device/tasks/{task}/monitor/check`."""

    sealed: bytes
    sha256: str
    size: int
    first: bool


def set_check(
    connection: Connection, task: TaskRow, check: Check, *, device: UUID, session: UUID, now: datetime
) -> int:
    """Store the next check version (module docstring); its number."""
    _on(connection, task)
    if hashlib.sha256(check.sealed).hexdigest() != check.sha256:
        raise HubError("request_invalid")
    monitors.ensure(connection, task, now)
    found = connection.execute("SELECT max(version) FROM hub.monitor_check WHERE task_id = %s", (task.id,)).fetchone()
    newest = cast(tuple[int | None], found)[0]
    if check.first and newest is not None:
        raise HubError("conflict", detail={"reason": "check_exists"})
    if not check.first and newest is None:
        raise HubError("request_invalid")
    version = (newest or 0) + 1
    connection.execute(
        "INSERT INTO hub.monitor_check (task_id, version, sealed, sha256, size, set_by_session, set_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (task.id, version, check.sealed, check.sha256, check.size, session, now),
    )
    connection.execute(
        "UPDATE hub.monitor SET check_version = %s, updated_at = %s WHERE task_id = %s", (version, now, task.id)
    )
    detail = {"version": version, "size": check.size, "sha256": check.sha256}
    audit(
        connection,
        Actor("device", device),
        "monitor.check_set",
        task,
        now,
        detail=detail,
        session_id=session,
        device_id=device,
    )
    return version


def mute(
    connection: Connection,
    task: TaskRow,
    digest: str,
    *,
    hours: int | None,
    ack: bool,
    device: UUID,
    session: UUID,
    now: datetime,
) -> tuple[bool, datetime | None]:
    """Acknowledge and/or mute the hit of `digest` (module docstring); its `(acked, muted_until)` afterwards."""
    _on(connection, task)
    found = connection.execute(
        "SELECT id, acked, muted_until FROM hub.monitor_hit WHERE task_id = %s AND digest = %s"
        " ORDER BY state = 'open' DESC, opened_at DESC, id DESC LIMIT 1 FOR UPDATE",
        (task.id, digest),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    acked, muted_until = bool(found[1]) or ack, cast(datetime | None, found[2])
    if hours is not None:
        muted_until = now + timedelta(hours=hours)
    elif not ack:
        muted_until = monitors.UNTIL_CLEARED
    connection.execute(
        "UPDATE hub.monitor_hit SET acked = %s, muted_until = %s WHERE id = %s", (acked, muted_until, found[0])
    )
    audit(
        connection,
        Actor("device", device),
        "monitor.mute",
        task,
        now,
        detail={"digest": digest, "hours": hours, "ack": ack},
        session_id=session,
        device_id=device,
    )
    return acked, muted_until


def interval(
    connection: Connection, task: TaskRow, interval_s: int, *, device: UUID, session: UUID, now: datetime
) -> int:
    """Set the monitor's interval (module docstring); the interval afterwards."""
    _on(connection, task)
    monitor = monitors.ensure(connection, task, now)
    if monitor.interval_s == interval_s:
        unchanged()
        return interval_s
    connection.execute(
        "UPDATE hub.monitor SET interval_s = %s, updated_at = %s WHERE task_id = %s", (interval_s, now, task.id)
    )
    audit(
        connection,
        Actor("device", device),
        "monitor.update",
        task,
        now,
        detail={"interval_s": interval_s},
        session_id=session,
        device_id=device,
    )
    return interval_s


CHECK = (
    "SELECT c.sealed, c.sha256, c.size FROM hub.task t JOIN hub.monitor_check c ON c.task_id = t.id AND c.version = %s"
    " WHERE t.id = %s AND t.wg_id = ANY(%s::uuid[])"
)
RUN = (
    "SELECT r.state, r.error_code, r.check_version, r.result_sealed, r.state_sealed FROM hub.task t"
    " JOIN hub.monitor_run r ON r.task_id = t.id AND r.id = %s WHERE t.id = %s AND t.wg_id = ANY(%s::uuid[])"
)
"""The two sealed reads, each with its right in one statement: the task in one of the device's workgroups. Their
answers come in PostgreSQL's binary format: a sealed part holds up to 384 KiB, and its text form is twice as long
(ADR-1191)."""


def check(connection: Connection, view: DeviceView, task_id: UUID, version: int) -> dict[str, Any]:
    """A stored check version of a task in the device's workgroups (`404 not_found` for none)."""
    found = connection.execute(CHECK, (version, task_id, _wgs(view)), binary=True).fetchone()
    if found is None:
        raise HubError("not_found")
    return {"version": version, "sealed": bytes(found[0]), "sha256": found[1], "size": found[2]}


def _wgs(view: DeviceView) -> str:
    return uuid_array(wg for _org, wg in view.assigned())


def run(connection: Connection, view: DeviceView, task_id: UUID, run_id: UUID) -> dict[str, Any]:
    """A run of a task in the device's workgroups with its sealed parts (`404 not_found` for a run of another task or
    none)."""
    found = connection.execute(RUN, (run_id, task_id, _wgs(view)), binary=True).fetchone()
    if found is None:
        raise HubError("not_found")
    state, error_code, version, result, kept = found
    return {
        "run_id": run_id,
        "state": state,
        "error_code": error_code,
        "check_version": version,
        "result_sealed": None if result is None else bytes(result),
        "state_sealed": None if kept is None else bytes(kept),
    }
