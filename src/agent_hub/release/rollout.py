"""What a production rollout needs of the hub about its runner devices (`agent_hub.release.cli`, ADR-075 addendum 12):
closing and reopening a device for one release request, and the release each device runs.

**The pause of a release.** `pause` closes an open device for new sessions as the pause of a platform operator does
(`agent_hub.platform.pause`: the scheduler counts it as offline, what runs goes on), but names the release request
(`placement_paused_release`) in place of a person (`placement_paused_by` NULL). `reopen` opens a device only while its
row names exactly this request. So a rollout never opens a device a person had closed, nor one another request closed,
and a person who closes a device during a rollout takes it over (`agent_hub.platform.pause.set_pause`). The state is
the device row alone: a restart of the hub between the two changes nothing, and a repeated or parallel call finds the
row locked, then done, and writes nothing.

**Audit.** Each change writes `device.pause` or `device.resume` with the actor `hub` (the platform, never a person) and
the release request and commit in its detail.

**The release a device runs.** The runner names the commit of its release directory on every connection
(`agent_hub.device.runner_version`); `runs` proves it only for a device that is online now, whose stored commit is
therefore that of the runner connected now.

Runner devices only: a central executor's host (`agent_hub.platform.fleet.central_hosts`) is no device here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.platform.fleet import DEVICES_MAX, central_hosts, pause_json
from agent_hub.platform.pause import PAUSE, RESUME
from agent_hub.scheduler.load import online_after

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Outcome:
    """What a command found or did: `done` (exit 0), and one sentence without an ID, address or host name; `running`
    (never with `done`): no result yet, ask again (exit 75, `agent_hub.release.canary`)."""

    done: bool
    text: str
    running: bool = False


UNKNOWN = Outcome(False, "The hub knows no such runner device.")


def _known(connection: Connection, device: UUID) -> bool:
    return str(device) not in central_hosts(connection)


def _audit(connection: Connection, action: str, device: UUID, now: datetime, **detail: str) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=action,
            result="ok",
            device_id=device,
            target_kind="device",
            target_id=str(device),
            detail=dict(detail),
        ),
    )


def _locked(connection: Connection, device: UUID) -> tuple[datetime | None, str | None] | None:
    """The pause of the device (since when, for which release request) with its row locked; None for a device that is
    unknown, removed or a central executor's host."""
    row = connection.execute(
        "SELECT placement_paused_at, placement_paused_release FROM hub.device"
        " WHERE id = %s AND state <> 'removed' FOR UPDATE",
        (device,),
    ).fetchone()
    return None if row is None or not _known(connection, device) else (row[0], row[1])


def pause(connection: Connection, device: UUID, commit: str, request: str, now: datetime) -> Outcome:
    """Close the device for `request` (module docstring). Done whenever the device is closed afterwards; one that a
    person or another request had closed is left as it is."""
    found = _locked(connection, device)
    if found is None:
        return UNKNOWN
    since, release = found
    if since is not None:
        if release == request:
            return Outcome(True, "The device is closed for this release already.")
        by = "a platform operator" if release is None else "another release request"
        return Outcome(True, f"The device was closed by {by} before and stays so after this release.")
    connection.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_release = %s, placement_pause_reason = %s"
        " WHERE id = %s",
        (now, request, f"Production release {commit[:12]}", device),
    )
    _audit(connection, PAUSE, device, now, release=request, commit=commit)
    return Outcome(True, "The device is closed for new sessions.")


def reopen(connection: Connection, device: UUID, commit: str, request: str, now: datetime) -> Outcome:
    """Open the device again if `request` closed it (module docstring); every other device is left as it is."""
    found = _locked(connection, device)
    if found is None:
        return UNKNOWN
    since, release = found
    if since is None:
        return Outcome(True, "The device is open already.")
    if release != request:
        by = "a platform operator" if release is None else "another release request"
        return Outcome(True, f"The device stays closed because {by} closed it.")
    connection.execute(
        "UPDATE hub.device SET placement_paused_at = NULL, placement_paused_release = NULL,"
        " placement_pause_reason = NULL WHERE id = %s",
        (device,),
    )
    _audit(connection, RESUME, device, now, since=format_time(since), release=request, commit=commit)
    return Outcome(True, "The device is open for new sessions again.")


ONLINE = "coalesce(p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, false)"


def runs(connection: Connection, device: UUID, commit: str, now: datetime, online_seconds: int) -> Outcome:
    """Whether the runner connected now runs exactly `commit` (module docstring)."""
    row = connection.execute(
        f"SELECT {ONLINE}, d.runner_commit FROM hub.device d"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id WHERE d.id = %s AND d.state <> 'removed'",
        (online_after(now, online_seconds), device),
    ).fetchone()
    if row is None or not _known(connection, device):
        return UNKNOWN
    online, running = row
    if not online:
        return Outcome(False, "The device is not connected to the hub.")
    if running is None:
        return Outcome(False, "The runner of the device names no release commit.")
    if running != commit:
        return Outcome(False, f"The device runs the release {running[:12]}.")
    return Outcome(True, "The device is connected and runs this release.")


def devices(connection: Connection, now: datetime, online_seconds: int) -> list[dict[str, Any]]:
    """Every runner device that is not removed, newest enrolment first (at most `DEVICES_MAX`): its ID, kind and state,
    whether it is online, the release commit its runner named (null: none) and its `pause` as the platform overview
    shows it."""
    rows = connection.execute(
        f"SELECT d.id::text, d.kind, d.state, {ONLINE}, d.runner_commit, d.placement_paused_at,"
        " d.placement_paused_by, d.placement_pause_reason, d.placement_paused_release"
        " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state <> 'removed' AND NOT (d.id = ANY(%s::uuid[]))"
        " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %s",
        (online_after(now, online_seconds), central_hosts(connection), DEVICES_MAX),
    ).fetchall()
    return [
        {
            "device_id": row[0],
            "kind": row[1],
            "state": row[2],
            "online": row[3],
            "runner_commit": row[4],
            "pause": pause_json(*row[5:]),
        }
        for row in rows
    ]
