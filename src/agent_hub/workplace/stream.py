"""The check of an end of a placed work VM's calls stream (ML-18 of docs/platform/runner-host-inventory.md; ADR-2020
D-2020-13; the stream itself is `agent_hub.runplace.stream`, its phase `calls`).

The calls of a work VM the hub placed on another device - `workvm_exec`, `workvm_output`, `workvm_sync` both ways and
every other call the session's device makes through its shell - travel as sealed records over the two devices' own
sockets `GET /v1/device/ws`, in the phase `calls` of the frames `run.*`, or over the relay process when both runners
know it (`agent_hub.relay.paths`, ADR-4674). The hub checks an end when it opens (`admitted`); on the device sockets it
then hands the fragments on in memory like those of a placed run and keeps none. While the stream is open it repeats
the check, of the target's end every hour there and of each end at every renewal of its ticket on the relay, so a
stream lasts as long as its placement runs (`agent_hub.runplace.stream`, "The phase `calls`").

**Who may join.** The source of the placement in the role `source`, its target in the role `target` (one device that
is both may join as either, each role once), while the placement runs (`running`: its VM booted) and its lease lives.
Before the start there is no VM to call, and after the end none is left; a placement of another device is `not_found`,
as is a run's attempt (another table) - the answer never tells which.

**The target joins on demand.** The source opens its end when its session makes a call; the hub then hints the target
(`work.call {placement_id}`, content-free) so its end joins within the pairing time (`PAIR_SECONDS`). A target holds no
end while nobody calls, so a device's socket keeps its places for calls (`CALL_ENDS_PER_SOCKET`) for the streams in
use; the places of the runs (`ENDS_PER_SOCKET`) are never taken by calls.

**The switch.** The phase `calls` exists only while the switch `work_vm_anywhere` is on (`agent_hub.runplace.stream`,
`calls`): off, a frame that names it breaks the form as before the phase existed - the socket closes, no statement runs
and no hint is sent. Switching the switch off therefore ends the calls of every running placed VM: the source's calls
fail, and the job `workplace.switched_off` (`agent_hub.workplace.jobs`) ends its placement, unless the source's cancel,
`source_gone` or the lease ended it before; the report and cancel routes keep serving it. The job runs every 60 s and
leaves a ticket another transaction holds, and those beyond 2,000 in one pass, to its next pass.

ADR-1191: one statement over the primary key of `hub.work_placement`, in the worker thread that judges the ends of all
sockets that ask then (`agent_hub.stream.backlog.Asked`), and once an hour for an open stream; no statement per
fragment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.runplace.store import lapsed
from agent_hub.runplace.stream import CALLS, ROLES

HINT = "work.call"
"""The content-free hint that asks the target's runner to join the calls stream of a placement (`placement_id`)."""
ADMIT_SQL = "SELECT source, target, state, expires_at FROM hub.work_placement WHERE id = %s"


def admitted(
    connection: Any, device: UUID, placement: UUID, *, phase: str, role: str, now: datetime
) -> tuple[UUID, UUID]:
    """The source and the target of the placement whose calls stream `device` may join in `role` (module docstring, "Who
    may join"); `not_found` otherwise. One statement over the primary key."""
    if phase != CALLS or role not in ROLES:
        raise HubError("not_found")
    row = connection.execute(ADMIT_SQL, (placement,)).fetchone()
    if row is None:
        raise HubError("not_found")
    source, target, state, expires_at = UUID(str(row[0])), UUID(str(row[1])), str(row[2]), row[3]
    if (source if role == "source" else target) != device:
        raise HubError("not_found")
    if state != "running" or lapsed(expires_at, now):
        raise HubError("not_found")
    return source, target
