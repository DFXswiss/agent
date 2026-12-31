"""What a production rollout needs of the hub about its runner devices (`agent_hub.release.cli`, ADR-075 addendum 12):
closing and reopening a device for one release request, and the release each device runs.

**The pause of a release.** `pause` closes an open device for new sessions as the pause of a platform operator does
(`agent_hub.platform.pause`: the scheduler counts it as offline, what runs goes on), but names the release request
(`placement_paused_release`) in place of a person (`placement_paused_by` NULL). `reopen` opens a device only while its
row names exactly this request. So a rollout never opens a device a person had closed, nor one another request holds,
and a person who closes a device during a rollout takes it over (`agent_hub.platform.pause.set_pause`). The state is
the device row alone: a restart of the hub between the two changes nothing, and a repeated or parallel call finds the
row locked, then done, and writes nothing.

**Two release requests.** A newer request takes the pause of an older one over (the time stays, the request and the
reason become its own), never that of a person. From then on the older one's `reopen` leaves the device closed and the
newer one's opens it, so a rollout that ended early leaves no device closed behind the next one. Which request is newer
is the time its text was issued (`hub.release_request.issued`). Where that proves no order - the hub does not hold both
requests, or both were issued at the same time - `pause` refuses and the device stays closed for the request it names:
the order of the calls proves nothing, a late repeat of the older request would take the pause back and its `reopen`
would open the device in the middle of the newer rollout. An operator then opens the device, or the request that holds
it does.

**Audit.** Each change writes `device.pause` or `device.resume` with the actor `hub` (the platform, never a person) and
the release request and commit in its detail.

**The operations page.** Each change wakes the job that collects its items in every hub process, by a notification of
the same transaction (`agent_hub.stream.bus.wake_job`, ADR-4753): these commands run outside the hub's process.

**The release a device runs.** The runner names the commit of its release directory on every connection
(`agent_hub.device.runner_version`); `runs` proves it only for a device that is online now, whose stored commit is
therefore that of the runner connected now. Online is a heartbeat within the online window, so a runner that vanished
without closing its connection counts until the window ends, and at an unchanged commit a runner that has not restarted
yet looks like one that has. `runs` and `devices` therefore name the time the newest connection began
(`hub.device_presence.connected_at`): a caller that restarted the runner compares it with the time of the restart.

**The platform's own runner devices only.** A device of the kind `org` belongs to an organization and installs its
releases by itself: `pause`, `reopen` and `runs` refuse it (`FOREIGN`) and `devices` leaves it out, so a rollout of the
platform never closes a customer's device. A central executor's host (`agent_hub.platform.fleet.central_hosts`) is no
device here either.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.ops import COLLECT_JOB
from agent_hub.platform.fleet import DEVICES_MAX, central_hosts, pause_json
from agent_hub.platform.pause import DEVICE_ROW_LOCK, PAUSE, RESUME
from agent_hub.scheduler.load import online_after
from agent_hub.stream.bus import wake_job

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Outcome:
    """What a command found or did: `done` (exit 0), and one line without an ID, address or host name; `running`
    (never with `done`): no result yet, ask again (exit 75, `agent_hub.release.canary`); `skipped` (never with either):
    a person closed the device, so it stays as it is (exit 76, `agent_hub.release.update`)."""

    done: bool
    text: str
    running: bool = False
    skipped: bool = False


UNKNOWN = Outcome(False, "The hub knows no such runner device.")
FOREIGN = Outcome(False, "The device belongs to an organization, so no rollout of the platform touches it.")
UNPROVEN = Outcome(
    False,
    "Another release request closed the device and the hub cannot prove which of the two is newer, so it stays closed"
    " for that one.",
)
PLATFORM = "platform"
"""The kind of the platform's own devices, the only ones a rollout touches (module docstring)."""


def _refused(connection: Connection, device: UUID, kind: str | None) -> Outcome | None:
    """Why the device of the stored `kind` (None: no row) is none of a rollout; None for one of its devices."""
    if kind is None or str(device) in central_hosts(connection):
        return UNKNOWN
    return None if kind == PLATFORM else FOREIGN


def refusal(connection: Connection, device: UUID) -> Outcome | None:
    """`_refused` for the stored device; a removed one is unknown."""
    row = connection.execute("SELECT kind FROM hub.device WHERE id = %s AND state <> 'removed'", (device,)).fetchone()
    return _refused(connection, device, None if row is None else row[0])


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


def _locked(connection: Connection, device: UUID) -> tuple[datetime | None, str | None] | Outcome:
    """The pause of the device (since when, for which release request) with its row locked; the refusal for a device
    that is unknown, removed, an organization's or a central executor's host."""
    row = connection.execute(
        "SELECT placement_paused_at, placement_paused_release, kind FROM hub.device"
        f" WHERE id = %s AND state <> 'removed' {DEVICE_ROW_LOCK}",
        (device,),
    ).fetchone()
    refused = _refused(connection, device, None if row is None else row[2])
    if refused is not None or row is None:
        return refused or UNKNOWN
    return row[0], row[1]


def _newer(connection: Connection, request: str, holder: str) -> bool | None:
    """Whether `request` was issued after `holder`; None when the hub cannot prove the order (module docstring, "Two
    release requests"). A release request is one row per release, so the table is small."""
    rows = connection.execute(
        "SELECT request_id, max(issued) FROM hub.release_request WHERE request_id = ANY(%s) GROUP BY request_id",
        ([request, holder],),
    ).fetchall()
    issued = {str(row[0]): row[1] for row in rows}
    if request not in issued or holder not in issued or issued[request] == issued[holder]:
        return None
    return bool(issued[request] > issued[holder])


def pause(connection: Connection, device: UUID, commit: str, request: str, now: datetime) -> Outcome:
    """Close the device for `request` (module docstring). The pause of an older request is taken over; one of a person
    or of a newer request is left as it is, which is done as well; one of a request whose order to this one the hub
    cannot prove is left as it is and refused (`UNPROVEN`)."""
    found = _locked(connection, device)
    if isinstance(found, Outcome):
        return found
    since, release = found
    if since is not None:
        if release == request:
            return Outcome(True, "The device is closed for this release already.")
        newer = None if release is None else _newer(connection, request, release)
        if release is not None and newer is None:
            return UNPROVEN
        if not newer:
            by = "a platform operator" if release is None else "a newer release request"
            return Outcome(True, f"The device was closed by {by} before and stays so after this release.")
    connection.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_release = %s, placement_pause_reason = %s"
        " WHERE id = %s",
        (since or now, request, f"Production release {commit[:12]}", device),
    )
    _audit(connection, PAUSE, device, now, release=request, commit=commit)
    wake_job(connection, COLLECT_JOB)
    if since is not None:
        return Outcome(True, "The device was closed by an older release request and is closed for this release now.")
    return Outcome(True, "The device is closed for new sessions.")


def reopen(connection: Connection, device: UUID, commit: str, request: str, now: datetime) -> Outcome:
    """Open the device again if it is closed for `request` (module docstring); every other device is left as it is."""
    found = _locked(connection, device)
    if isinstance(found, Outcome):
        return found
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
    wake_job(connection, COLLECT_JOB)
    return Outcome(True, "The device is open for new sessions again.")


ONLINE = "coalesce(p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, false)"


def runs(connection: Connection, device: UUID, commit: str, now: datetime, online_seconds: int) -> Outcome:
    """Whether the runner connected now runs exactly `commit`, and since when it is connected (module docstring)."""
    row = connection.execute(
        f"SELECT {ONLINE}, d.runner_commit, d.kind, p.connected_at FROM hub.device d"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id WHERE d.id = %s AND d.state <> 'removed'",
        (online_after(now, online_seconds), device),
    ).fetchone()
    refused = _refused(connection, device, None if row is None else row[2])
    if refused is not None or row is None:
        return refused or UNKNOWN
    online, running, _kind, connected = row
    if not online:
        return Outcome(False, "The device is not connected to the hub.")
    since = f"Connected since {format_time(connected)}."
    if running is None:
        return Outcome(False, f"The runner of the device names no release commit. {since}")
    if running != commit:
        return Outcome(False, f"The device runs the release {running[:12]}. {since}")
    return Outcome(True, f"The device is connected and runs this release. {since}")


def devices(connection: Connection, now: datetime, online_seconds: int) -> list[dict[str, Any]]:
    """Every runner device of the platform (never an organization's) that is not removed, newest enrolment first (at
    most `DEVICES_MAX`): its ID, kind and state, whether it is online, when its newest connection began, ended or not
    (null: it never connected), the release commit its runner named (null: none) and its `pause` as the platform
    overview shows it."""
    rows = connection.execute(
        f"SELECT d.id::text, d.kind, d.state, {ONLINE}, p.connected_at, d.runner_commit, d.placement_paused_at,"
        " d.placement_paused_by, d.placement_pause_reason, d.placement_paused_release"
        " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state <> 'removed' AND d.kind = %s AND NOT (d.id = ANY(%s::uuid[]))"
        " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %s",
        (online_after(now, online_seconds), PLATFORM, central_hosts(connection), DEVICES_MAX),
    ).fetchall()
    return [
        {
            "device_id": row[0],
            "kind": row[1],
            "state": row[2],
            "online": row[3],
            "connected_at": None if row[4] is None else format_time(row[4]),
            "runner_commit": row[5],
            "pause": pause_json(*row[6:]),
        }
        for row in rows
    ]
