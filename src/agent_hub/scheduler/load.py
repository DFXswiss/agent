"""The scheduler's inputs from the database (03-api.md section 4.6.2, ADR-075).

Candidates are the devices assigned to the workgroup (`wg_device` without `unassigned_seq`: explicit assignments and
assignments through the organization) that are active members of its org and whose `device.state` is `active`; a
device is online while its `device_presence` row belongs to a connection that has not ended (`disconnected_at` NULL)
and its `last_heartbeat_at` is less than `AGENT_HUB_DEVICE_ONLINE_SECONDS` before the hub clock (the presence rule of
HUB-07, `agent_hub.stream.presence`; the row of an ended connection stays with the last contact time) and no
platform operator closed it for new sessions (`device.placement_paused_at`, read here on every placement; ADR-075
addendum 11: a closed device counts exactly as an offline one, also as a chosen device). The workgroup's VMs on a
device come from `hub.vm` (rows reported by the runner; every state but `deleted`: `running`, `stopped`, any other
counts as `other`), each with its occupying sessions (`hub.session` with that `vm_id` in a state of `OCCUPYING`);
the sessions of the workgroup placed on the
device without a VM yet are its *pending* sessions. A device assigned only through the organization (`org_device`, no
explicit assignment batch delivered its keys) needs the wraps of the workgroup's and the org's current keys for itself
(`key_wrap`) and, for a task, of its owner's current credential key (`with_owner`), else it counts with `keys`
False. No fixed number bounds the workgroup's VMs (ADR-075 addendum 2): the devices' free resources decide. A platform
device that joined the org by itself (ADR-471, `agent_hub.platformjoin.sql.self_joined`) is no candidate while the
org has no platform access: every verifier excludes it then (`PlatformState.excluded`). A device a central certificate
names (`hub.central_certificate`, rule E-62, ADR-538 section 1) is never a candidate: a central executor runs no session
VM.

Refusals for lack of capacity (KOR-14, ADR-049; a session the device ended `failed` with `capacity_exhausted`):

- a device that refused any session at or after its last heartbeat counts with `vm_slots_free = 0` (and no ready pool
  VM) until it reports
  again (the stored capacity is older than the refusal; several starts in one heartbeat window, pool refill). A
  (re)connect writes the heartbeat time without a capacity report, so until the first heartbeat after it a refusal
  within the online window before the connect counts. A heartbeat measured before the refusal but received after it
  still clears the rule (the refusal limit bounds that race); a heartbeat with unchanged capacity emits no capacity
  signal, so a waiting attempt is then placed by the 15 s sweep;
- `Candidate.refused`: the newest session of the workgroup on the device was refused (no later session of the
  workgroup was placed there), so a stopped VM of the workgroup does not exempt it from needing a free slot.

A chosen device (`Pin`, ADR-075 section 6) restricts the candidates to it while it is one; a chosen VM that is no
longer a live VM there counts as not chosen. Without any candidate the decision is `no_device`, or
`platform_access_required` when the org has no access to the operator's devices and no device of its own.

Inbox (05-runner.md section 2.3): a device whose last pull in the runner's form did not drain the workgroup's scope
(`device_presence.inbox_drained`, written by `agent_hub.device.pull.record_drained`; NULL after a connect until the
next pull, and void while the connection has ended) counts with `Candidate.catching_up`. The choice uses what the
device already sends: the cursors of its pull, with the hub's answer telling whether events were left behind. A
comparison of the cursor with the scope head would not do, because the pull leaves out watched kinds and the epochs
the device never held.

Starts in flight (ADR-626): the sessions of every workgroup placed on a device in a state of `STARTING` count as
`Candidate.starting`, whose CPU the device's reported load does not hold yet - except a main session that started
without a first prompt and waits in its terminal for the person (`agent_hub.failover.watchdog.at_terminal`): its start
is done, however long the person takes to type (`starting`).

Credit (KOR-31, ADR-062): while the org of the workgroup is exhausted (`agent_hub.billing.credit.exhausted`), its
platform devices are `Candidate.unpaid`.

Work VM queue (until ADR-631): a device whose newest VM start queue (VM-QUEUE, the table `hub.device_vm_queue` every
hub process reads alike) is fresh and holds a work start that had waited longer than `WORK_WAIT_SECONDS` when the
device sampled it counts with `Candidate.work_waits`. Fresh means that the sample's `ts` lies within the monitoring's
stale bound (`agent_hub.monitoring.read.STALE_SECONDS`, the bound of `is_stale`) of the hub's clock, behind or ahead;
the database compares the stored `ts` (`fresh_queues`), so no device-supplied time is formatted, parsed or shifted on
the placement path and the read of one device's row never raises or affects another device's row. The age takes both
times from the device (the sample's `ts` and the entry's `since`), so no clock difference decides the age. Nothing on
this path raises for stored data. The rule fails open - the device is then not passed over - wherever the hub cannot
see a wait:

- a device that never reported a queue, or whose queue is not fresh: a device clock more than the bound behind or
  ahead of the hub's, or samples that arrive later than the bound, switch the rule off for that device. A sample with
  a `ts` far in the future (the outbox accepts any `ts` up to the year 9999) is never fresh, but the store replaces a
  row only with a newer `ts`, so that row stays and the rule stays off for the device until the hub's clock reaches
  that `ts` or the row is deleted - it never passes the device over for ever;
- between two requests of the same task: after a time-out the runner keeps the request's place without an admission
  ticket (`agent_runner.workvm.manager` `Place.kept_until`), so the queue reports no work entry until the next request
  waits, and a placement in that gap goes to the device;
- an entry whose shape or `since` cannot be read (the outbox checks only the pattern of `since`, so a day such as
  02-31 is stored): that entry proves no wait, and the other entries are still judged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.billing import credit
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.platformjoin.sql import self_joined
from agent_hub.scheduler.core import (
    NO_DEVICE,
    OTHER,
    PLATFORM_ACCESS_REQUIRED,
    RUNNING,
    STOPPED,
    WORK_WAIT_SECONDS,
    Candidate,
    Capacity,
    Decision,
    NoPlacement,
    Vm,
    choose,
)

Connection = psycopg.Connection[Any]
OCCUPYING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "idle",
    "resuming",
    "stopping",
)
"""Session states that take a place on a VM (the runner's `ACTIVE_SESSION_STATES`; not `suspended`)."""
STARTING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "resuming",
)
"""Session states of a start in flight (ADR-626): placed on the device, not working yet, so the CPU load the device
reports does not hold the session yet (`Candidate.starting`; a main session waiting at its terminal is left out,
`starting`)."""
WORK = "work"
"""The VM-QUEUE kind of a work VM start."""
WORK_KINDS = frozenset({WORK})
"""The starts that make a device's work starts wait (`work_waits`): work starts only."""


def starting(connection: Connection, device_ids: list[str]) -> dict[str, int]:
    """The starts in flight per device (module docstring): its sessions of every workgroup in a state of `STARTING`,
    less the main sessions that wait in their terminal for the person - `prompt_delivering` without a routed prompt to
    deliver, the watchdog's `at_terminal`."""
    # the watchdog and the prompt routing import this module
    from agent_hub.failover.watchdog import at_terminal  # noqa: PLC0415
    from agent_hub.sessions import prompts  # noqa: PLC0415

    found = connection.execute(
        "SELECT s.id, s.task_id, s.device_id, s.state, s.depth FROM hub.session s"
        " WHERE s.device_id = ANY(%s::uuid[]) AND s.state = ANY(%s)",
        (device_ids, list(STARTING)),
    ).fetchall()
    # only a main session in `prompt_delivering` can wait at its terminal: route the prompts of those tasks
    tasks = sorted({str(row[1]) for row in found if at_terminal(row[3], row[4], None)})
    routed = prompts.routing(connection, tasks) if tasks else {}
    counts: dict[str, int] = {}
    for session_id, _task_id, device_id, state, depth in found:
        item = routed.get(str(session_id))
        waited = item.pending[0].received_at if item is not None and item.pending else None
        if not at_terminal(state, depth, waited):
            counts[str(device_id)] = counts.get(str(device_id), 0) + 1
    return counts


@dataclass(frozen=True)
class Pin:
    """A chosen device and optionally one of its VMs."""

    device_id: str
    vm_id: str | None = None


@dataclass(frozen=True)
class Inputs:
    """The candidates and whether a chosen device counts."""

    candidates: list[Candidate]
    pinned: bool = False


def online_after(now: datetime, online_seconds: int) -> datetime:
    """The oldest heartbeat time that still counts as online."""
    return now - timedelta(seconds=online_seconds)


def _state(state: str) -> str:
    return state if state in (RUNNING, STOPPED) else OTHER


def _capacity(stored: Any, *, stale: bool) -> Capacity:
    """The stored capacity; without free slots while a refusal is newer than the last heartbeat."""
    found = Capacity.of(stored)
    return replace(found, vm_slots_free=0, pool_ready=0) if stale else found


def _vms(connection: Connection, wg_id: UUID | str) -> dict[str, list[Vm]]:
    """The live VMs of the workgroup per device with their occupying sessions, ordered by VM ID."""
    found: dict[str, list[Vm]] = {}
    for device, vm_id, state, sessions in connection.execute(
        "SELECT v.device_id, v.id, v.state, (SELECT count(*) FROM hub.session s WHERE s.vm_id = v.id"
        " AND s.state = ANY(%s)) FROM hub.vm v WHERE v.wg_id = %s AND v.state <> 'deleted' ORDER BY v.id",
        (list(OCCUPYING), wg_id),
    ):
        found.setdefault(str(device), []).append(Vm(str(vm_id), _state(str(state)), int(sessions)))
    return found


def _rows(connection: Connection, wg_id: UUID | str, now: datetime, online_seconds: int) -> list[tuple[Any, ...]]:
    return connection.execute(
        # a device a platform operator closed for new sessions counts as offline (`placement_paused_at`, ADR-075
        # addendum 11)
        "SELECT d.id, d.capacity, p.disconnected_at IS NULL AND p.last_heartbeat_at > %s"
        " AND d.placement_paused_at IS NULL,"
        " EXISTS (SELECT 1 FROM hub.session r WHERE r.device_id = d.id AND r.state = 'failed'"
        " AND r.state_reason = 'capacity_exhausted' AND r.ended_at >= CASE WHEN p.last_heartbeat_at > p.connected_at"
        " THEN p.last_heartbeat_at ELSE p.connected_at - make_interval(secs => %s) END),"
        " COALESCE((SELECT r.state = 'failed' AND r.state_reason IS NOT DISTINCT FROM 'capacity_exhausted'"
        " FROM hub.session r WHERE r.device_id = d.id AND r.wg_id = a.wg_id"
        " ORDER BY r.created_at DESC, r.id DESC LIMIT 1), false),"
        " (SELECT count(*) FROM hub.session s WHERE s.device_id = d.id AND s.wg_id = a.wg_id AND s.vm_id IS NULL"
        " AND s.state = ANY(%s)),"
        " EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = w.org_id AND o.device_id = d.id"
        " AND o.unassigned_seq IS NULL),"
        " EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'wg' AND k.scope_id = a.wg_id"
        " AND k.recipient_id = d.id AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'wg'"
        " AND e.scope_id = a.wg_id))"
        " AND EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'org' AND k.scope_id = w.org_id"
        " AND k.recipient_id = d.id AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'org'"
        " AND e.scope_id = w.org_id)), d.kind, w.org_id,"
        " COALESCE(p.disconnected_at IS NULL AND a.wg_id = ANY(p.inbox_drained), false)"
        " FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
        " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL"
        # ADR-471: a platform device that joined by itself is no candidate while the org has no platform access (every
        # verifier excludes it then, `PlatformState.excluded`)
        " AND NOT (NOT (SELECT g.platform_access FROM hub.org g WHERE g.id = w.org_id)"
        f" AND {self_joined('w.org_id', 'd.id')})"
        # ADR-538 section 1: a device a central certificate names runs no session VM, so no session is placed on it
        " AND NOT EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = d.id)"
        " ORDER BY d.id",
        (online_after(now, online_seconds), online_seconds, list(OCCUPYING), wg_id),
    ).fetchall()


def _readable_time(text: object) -> datetime | None:
    """A stored contract time, or None when it cannot be read (an impossible date, another type)."""
    try:
        return parse_time(text)
    except CryptoError:
        return None


def waited_long(sampled: datetime, entry: object, kinds: frozenset[str] = WORK_KINDS) -> bool:
    """Whether one entry of a queue is a start of one of `kinds` (default a work start, `WORK_KINDS`) that had waited
    longer than `WORK_WAIT_SECONDS` at `sampled`; an entry of another kind, of an unexpected shape or with an unreadable
    `since` proves no wait. Never raises: also the short device of ADR-631 judges each entry with it
    (`agent_hub.capacity.room.slow_work`)."""
    if not isinstance(entry, Mapping) or entry.get("kind") not in kinds:
        return False
    since = _readable_time(entry.get("since"))
    return since is not None and (sampled - since).total_seconds() > WORK_WAIT_SECONDS


def work_waits(sampled: datetime, entries: object, *, kinds: frozenset[str] = WORK_KINDS) -> bool:
    """Whether a fresh VM start queue sampled at `sampled` (`fresh_queues`) holds a start of one of `kinds` (default a
    work start, `WORK_KINDS`) that had waited longer than `WORK_WAIT_SECONDS` then (module docstring). Never raises for
    stored entries: an entry list of another type proves no wait, an unreadable entry is passed over and the others are
    still judged."""
    if not isinstance(entries, list):
        return False
    return any(waited_long(sampled, entry, kinds) for entry in entries)


def fresh_queues(connection: Connection, device_ids: list[Any], now: datetime) -> dict[Any, tuple[datetime, object]]:
    """The sample time and the entries of the newest VM start queue of each of `device_ids` whose `ts` lies within the
    monitoring's stale bound of the hub's clock, behind or ahead (module docstring). The database judges the stored
    `ts`, so no device-supplied time is formatted, parsed or shifted here: a row out of range is simply not returned
    and never affects the row of another device."""
    # the monitoring reads import this module (`agent_hub.workgroups.read`): imported here, not at the top
    from agent_hub.monitoring.read import STALE_SECONDS  # noqa: PLC0415

    bound = timedelta(seconds=STALE_SECONDS)
    rows = connection.execute(
        "SELECT device_id, ts, entries FROM hub.device_vm_queue WHERE device_id = ANY(%s) AND ts BETWEEN %s AND %s",
        (device_ids, now - bound, now + bound),
    ).fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


def candidates(connection: Connection, wg_id: UUID | str, now: datetime, online_seconds: int) -> list[Candidate]:
    """The active devices assigned to the workgroup with presence, capacity, VMs, pending sessions and whether their
    work starts wait (`work_waits`)."""
    vms = _vms(connection, wg_id)
    found = _rows(connection, wg_id, now, online_seconds)
    unpaid = bool(found) and credit.exhausted(connection, found[0][9], now)
    waiting = fresh_queues(connection, [row[0] for row in found], now)
    starts = starting(connection, [str(row[0]) for row in found])
    return [
        Candidate(
            device_id=str(row[0]),
            online=bool(row[2]),
            capacity=_capacity(row[1], stale=bool(row[3])),
            vms=tuple(vms.get(str(row[0]), ())),
            pending=int(row[5]),
            refused=bool(row[4]),
            keys=not row[6] or bool(row[7]),
            org_only=bool(row[6]),
            unpaid=unpaid and row[8] == "platform",
            catching_up=not row[10],
            work_waits=row[0] in waiting and work_waits(*waiting[row[0]]),
            starting=starts.get(str(row[0]), 0),
        )
        for row in found
    ]


def with_owner(connection: Connection, found: list[Candidate], owner: UUID | str | None) -> list[Candidate]:
    """The candidates for a task of `owner`: a device assigned only through the organization also needs the wrap of
    the owner's current credential key (its subscription or API key), else it counts with `keys` False."""
    if owner is None:
        return found
    devices = [item.device_id for item in found if item.org_only and item.keys]
    if not devices:
        return found
    ready = {
        str(row[0])
        for row in connection.execute(
            "SELECT k.recipient_id FROM hub.key_wrap k WHERE k.scope = 'cred' AND k.scope_id = %s"
            " AND k.recipient_id = ANY(%s::uuid[]) AND k.epoch = (SELECT max(c.epoch) FROM hub.key_wrap c"
            " WHERE c.scope = 'cred' AND c.scope_id = %s)",
            (owner, devices, owner),
        )
    }
    return [
        replace(item, keys=False) if item.org_only and item.keys and item.device_id not in ready else item
        for item in found
    ]


def pinned(found: list[Candidate], pin: Pin | None) -> tuple[list[Candidate], bool]:
    """The candidates restricted to a chosen device while it is one (a chosen VM only while it is live there)."""
    if pin is None:
        return found, False
    for item in found:
        if item.device_id == pin.device_id:
            vm = pin.vm_id if any(vm.vm_id == pin.vm_id for vm in item.vms) else None
            return [replace(item, pinned_vm=vm)], True
    return found, False


def inputs(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    pin: Pin | None = None,
    owner: UUID | str | None = None,
) -> Inputs:
    """The scheduler's inputs for a new session of the workgroup (module docstring)."""
    found = with_owner(connection, candidates(connection, wg_id, now, online_seconds), owner)
    found, is_pinned = pinned(found, pin)
    return Inputs(found, is_pinned)


@dataclass(frozen=True)
class Source:
    """The device a task leaves: its ID, its kind and the organization that owns it (an org device)."""

    device_id: str
    kind: str
    owner_org: str | None


def elsewhere(
    connection: Connection,
    wg_id: UUID | str,
    source: Source,
    now: datetime,
    *,
    task_id: UUID | str,
    owner: UUID | str,
    online_seconds: int,
) -> Inputs:
    """The scheduler's candidates for a task of `owner` without the `source` device (with the task's chosen device),
    only devices of the same organization when the source is an organization's own: the devices a task may move to
    off a failed device (ADR-087 section 3, points 1-2) or off a device short of room (ADR-631 section 1)."""
    found = inputs(connection, wg_id, now, online_seconds, pin=task_pin(connection, task_id), owner=owner)
    rest = [item for item in found.candidates if item.device_id != source.device_id]
    if source.kind == "org" and rest:
        own = {
            str(row[0])
            for row in connection.execute(
                "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'org' AND owner_org = %s",
                ([item.device_id for item in rest], source.owner_org),
            )
        }
        rest = [item for item in rest if item.device_id in own]
    return Inputs(rest, found.pinned)


def without_device(connection: Connection, wg_id: UUID | str) -> NoPlacement:
    """The reason of a workgroup without an active assigned device: `platform_access_required` when its org has no
    access to the operator's devices and no device of its own, else `no_device`."""
    row = connection.execute(
        "SELECT o.platform_access, EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
        " WHERE m.org_id = o.id AND m.kind = 'device' AND m.removed_seq IS NULL AND d.kind = 'org'"
        " AND d.state = 'active') FROM hub.wg w JOIN hub.org o ON o.id = w.org_id WHERE w.id = %s",
        (wg_id,),
    ).fetchone()
    if row is not None and not row[0] and not row[1]:
        return NoPlacement(PLATFORM_ACCESS_REQUIRED)
    return NoPlacement(NO_DEVICE)


def task_pin(connection: Connection, task_id: UUID | str) -> Pin | None:
    """The chosen device and VM of a task."""
    row = connection.execute(
        "SELECT placement_device_id, placement_vm_id FROM hub.task WHERE id = %s", (task_id,)
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return Pin(str(row[0]), None if row[1] is None else str(row[1]))


def decide(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    pin: Pin | None = None,
    owner: UUID | str | None = None,
) -> Decision:
    """The scheduler's decision for a new session of the workgroup (module docstring)."""
    found = inputs(connection, wg_id, now, online_seconds, pin=pin, owner=owner)
    if not found.candidates:
        return without_device(connection, wg_id)
    return choose(found.candidates, pinned=found.pinned)
