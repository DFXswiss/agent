"""Closing a device for new sessions (`PUT /v1/platform/devices/{device}/pause`, 03-api.md sections 4.6.2 and 4.11,
ADR-075 addendum 11; CLI `agent-platform device pause|resume`).

**Right** `platform:operator`: a user who holds the platform role `operator` (granted by the root in the platform log
and not revoked, `agent_hub.platform.fleet.is_admin` with `OPERATOR_ROLES`); `inviter` is not enough. Anyone else is
`403 forbidden`. An unknown or removed device is `404 not_found`.

- `{paused: true, reason}` closes the device: `placement_paused_at` (hub clock), `placement_paused_by` (the operator)
  and `placement_pause_reason` are stored and the audit row `device.pause` is written. A device that is closed already
  keeps its time, operator and reason; nothing is written (`changed: false`).
- `{paused: false}` opens it again: the three columns are cleared and the audit row `device.resume {since}` is written
  (`since`: when it was closed). A device that is open: nothing is written (`changed: false`).
- A device a release request closed (`placement_paused_release`, `agent_hub.release.rollout`, ADR-075 addendum 12) is
  closed for no person yet: `{paused: true, reason}` takes it over (the time stays, the operator and reason replace
  the request, `changed: true`), so the end of that rollout does not open it; its audit row `device.pause {replaced}`
  names the release request it replaced. `{paused: false}` opens it like any other.

The answer is `{device_id, changed, pause}` (`pause` as in the platform overview, `fleet.pause_json`). The device row is
locked while it changes (`DEVICE_ROW_LOCK`, before the audit lock), so two operators at the same time get one change and
one `changed: false`.

What the switch does lies with the readers of the column, which read it on every placement (two hubs, restarts): the
scheduler counts a closed device as offline (`agent_hub.scheduler.load`), and a new choice of it as a task's or a
workgroup's device is refused (`agent_hub.placement.service.check`). Running sessions, their prompts, subagents (a
closed parent device has no room, so a new subagent goes to a device with room, else it stays there,
`agent_hub.operations.placement`), work VMs and resumes on a session's own VM are not touched: it is no drain.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.platform.fleet import is_admin, pause_json

Connection = psycopg.Connection[Any]
OPERATOR_ROLES = ("operator",)
REASON_MAX = 200
"""Characters of a reason: one line an operator reads in the platform overview beside the device, short enough for
every row of that list (the database refuses more, migration `0091_device_placement_pause`)."""
PAUSE = "device.pause"
RESUME = "device.resume"
DEVICE_ROW_LOCK = "FOR NO KEY UPDATE"
"""The row lock of every writer of a device row that audits after it (the pause, the class, a decision, the retirement,
a release's pause): `FOR NO KEY UPDATE`, never `FOR UPDATE`, since none of them changes a key of the row. Device rows
come before the global audit lock - the order of the presence writers (`agent_hub.stream.presence`: connect, heartbeat,
disconnect and expiry hold the device row and then audit), so the audit lock first would close a cycle with them. A
writer under the audit lock never locks a device row to write it, but it inserts rows that name the device (a work
start's ticket, `agent_hub.capacity.starts`, under the placement lock, which is the audit lock): the foreign key's check
takes `FOR KEY SHARE` on the device row, which `FOR UPDATE` blocks. A pause that held `FOR UPDATE` and waited for the
audit lock while a work start of that device held the audit lock and waited for the share closed a cycle (Review 2 of
#2562: of 12 concurrent pauses 8 answered `503` after `DeadlockDetected`); `FOR NO KEY UPDATE` never conflicts with the
share (`tests/platform/hub/contexts/test_row_locks.py` keeps the rule)."""


def set_pause(
    connection: Connection, user: UUID, device: UUID, *, paused: bool, reason: str | None, now: datetime
) -> dict[str, Any]:
    """Close (`paused`) or open the device for new sessions (module docstring)."""
    if not is_admin(connection, user, OPERATOR_ROLES):
        raise HubError("forbidden")
    if paused == (reason is None):
        # a reason belongs to a close and only to a close
        raise HubError("request_invalid", detail={"pointers": ["/reason"]})
    row = connection.execute(
        "SELECT placement_paused_at, placement_paused_by, placement_pause_reason, placement_paused_release"
        f" FROM hub.device WHERE id = %s AND state <> 'removed' {DEVICE_ROW_LOCK}",
        (device,),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    since, release = row[0], row[3]
    if (since is not None) == paused and not (paused and release is not None):
        unchanged()  # an idempotent repeat writes no audit row (ADR-063 section 1)
        return {"device_id": str(device), "changed": False, "pause": pause_json(*row)}
    # a person who closes a device a release closed takes it over: closed since then, now by this person
    stored = (since or now, user, reason) if paused else (None, None, None)
    connection.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_pause_reason = %s,"
        " placement_paused_release = NULL WHERE id = %s",
        (*stored, device),
    )
    closed: dict[str, Any] = {} if release is None else {"replaced": release}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=PAUSE if paused else RESUME,
            result="ok",
            device_id=device,
            target_kind="device",
            target_id=str(device),
            detail=closed if paused else {"since": format_time(since)},
        ),
    )
    return {"device_id": str(device), "changed": True, "pause": pause_json(*stored)}
