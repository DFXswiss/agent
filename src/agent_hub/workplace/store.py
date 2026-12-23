"""Work VMs the hub places on any eligible device with room (ML-18 of docs/platform/runner-host-inventory.md, second
part; ADR-1774 V1, V3 and V4, ADR-2020 D-2020-13 and D-2020-14; the owner's E-78 sharpening of 2026-12-22: "alle VM
muessen austauschbar sein, es muss vollstaendig egal sein auf welchem geraet die vm laeuft").

Behind the switch `work_vm_anywhere` (`agent_hub.features.WORK_VM_ANYWHERE`, off in every environment until the calls
can reach a placed VM) a work start of kind `work` - the work VM and the browser VM of a session, a subagent's as well
- is no longer bound to the session's device. The hub judges every eligible device of the task's workgroup with the
same checks, the session's own device as one candidate among the others (`admit`), and places the start on the first
device by the occupancy order of ADR-1452 that has room: one row of `hub.work_placement` (migration
`20261222222426_work_placement`), and the ticket's grant names that device, which books its RAM and disk there like
every grant. No session or task moves to place one of its VMs (ADR-1774 section 3): `rebalance.consider` is not called
on this path. The module stands on its own: it reads and writes only `hub.work_start`, `hub.work_placement` and what
every admission reads.

**Who takes part.** A start goes this way only while the switch is on and its caller announced `work.placed`
(`agent_hub.device.features.WORK_PLACED`); a target must have announced it as well, take part in the organization's
placements (`PARTICIPANT_SQL`: an active certified platform device or an own device of the task's organization, whose
keys the source reads from its own verified logs) and have a known class. Every other runner keeps today's answers
(`agent_hub.capacity.starts`), and the hub places no start on a target without the feature.

**The life of a placement** (each step one guarded `UPDATE`; a repetition or a race changes nothing twice):

- `placed`: the target lists it in `work_placements` of its desired state (`orders`) and gets the hint `reconcile`.
- `accepted`: its physical check obtained the VM (sized by its own class table); the ticket's grant goes back in the
  same statement, so the boot never holds the target's other starts. A refusal (`refused`) or a lease that ran out
  before the start (`lost`) ends only this placement: the next poll of the source places the start again with that
  device left out for `REFUSAL_HOLD`.
- `running`: the VM booted (`started`); the ticket closes, and the source's poll of the closed ticket answers the
  placement (`closed_answer`), so the source records the target with the VM. The target reports `alive` within
  `ATTEMPT_LEASE`. A lease that runs out while running ends the placement `lost`: the source's VM is lost, as a VM whose
  host went silent on its own device.
- `ended`: the target deleted the VM (`ended`); or `cancelled` by the source (`cancel`: the VM's release or stop, the
  end of its session), or by the hub on the target's next report once the source is gone (`source_gone`: its session
  ended or its task closed; before the start also its ticket's time lapsed), or `withdrawn` before its start when its
  ticket comes back on the path of today's answers (the switch went off, or the source no longer announces
  `work.placed`; `withdraw`, called by `agent_hub.capacity.starts.dispatch`).

The switch gates only new placements (`admit` runs only while it is on): `report`, `cancel` and `orders` serve every
placement that exists, so a placement made while it was on is settled after it went off.

Only metadata is written: IDs, devices, the size, states, reasons and times. The session's calls, their input and output
and the workspace pass between the two devices as sealed records (`agent_runner.workvm.remote`) and are kept nowhere
(rule E-67); the stream that carries them between the devices is not part of this module.

ADR-1191: every function issues a fixed, small number of statements over primary keys or the partial indexes of the
live placements (`work_placement_live`, `work_placement_target`); `admit` reads the workgroup's candidates once and the
bookings of the ranked devices in three statements (`booked`).
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.capacity import disk, room
from agent_hub.crypto import ids
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import WORK_PLACED, announced
from agent_hub.errors import HubError
from agent_hub.features import WORK_VM_ANYWHERE, Switches
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import Candidate, order
from agent_hub.scheduler.health import FAILING_THRESHOLD
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.vm_size import CLASSES, memory_mib

Connection = Any
EVENTS = frozenset({"accepted", "refused", "alive", "started", "ended"})
REASON_CANCEL = frozenset({"released", "stopped", "session_ended", "task_closed", "restart"})
"""Why the source ends its placement (`cancel`): the VM's release or stop, the end of its session or task, or the
source's restart."""
LIVE = ("placed", "accepted", "running")
SESSION_ENDED = ("stopping", "stopped", "failed")
"""The session states in which its placed work VM ends (`source_gone`): only a session that ends."""
ATTEMPT_LEASE = timedelta(seconds=90)
"""How long a target has between two reports of a placement before the hub counts it `lost`: three report intervals
of 30 s."""
REFUSAL_HOLD = timedelta(seconds=60)
"""How long a device that refused or lost a ticket's placement is left out of that ticket's placement: long enough for
the next device to be asked first, never for good."""
REASON_LOST = "device_lost"
SOURCE_GONE = "source_gone"
"""The reason of a placement ended before its start because its source no longer holds its ticket."""
INELIGIBLE = "ineligible"
"""The reason of a ticket no device of the workgroup may take as a placed work VM now (`admit`); judged again every
retry (migration `20261222222426_work_placement` admits it in `hub.work_start.reason`)."""
SERVING_GAP = 20.0
"""Real seconds without a request of placed work VMs after which the hub counts itself as having been away (`served`):
a target reports every 30 s and a source polls a waiting ticket every 2 s, and a hub that was away judges no lease
before a target could report again."""
SERVING_SINCE: datetime | None = None
"""Since when the hub has served requests of placed work VMs without such a gap (`served`); None before the first."""
_SERVED_AT: float | None = None
PARTICIPANT_SQL = "d.state = 'active' AND (d.kind = 'platform' OR (d.kind = 'org' AND d.owner_org = %s))"
"""The devices that may take part in the placed work VMs of an organization's task: active certified platform devices
(their keys are in every runner's verified platform log) and active own devices of that organization (their keys are in
its verified membership log, which every device of its workgroups holds) - each judged alike."""


def anywhere(db: Connection, switches: Switches | None, device: UUID) -> bool:
    """Whether a start of kind `work` of `device` is placed on any eligible device (module docstring, "Who takes
    part"): the switch is on and the caller announced `work.placed`. No statement while the switch is off, one while it
    is on."""
    return switches is not None and switches.enabled(WORK_VM_ANYWHERE) and announced(db, device, WORK_PLACED)


def served(now: datetime, *, tick: float | None = None) -> datetime:
    """Record a request of placed work VMs at `now` and answer `SERVING_SINCE`: the first request of the process, the
    first after a silence of more than `SERVING_GAP` real seconds, or one whose clock lies before the time recorded (a
    new hub clock) begins a new time of serving. In memory, no statement."""
    global SERVING_SINCE, _SERVED_AT  # noqa: PLW0603 - one value per hub process
    tick = time.monotonic() if tick is None else tick
    if SERVING_SINCE is None or _SERVED_AT is None or tick - _SERVED_AT > SERVING_GAP or now < SERVING_SINCE:
        SERVING_SINCE = now
    _SERVED_AT = tick
    return SERVING_SINCE


def lapsed(expires_at: datetime, now: datetime) -> bool:
    """The lease ran out at `now` - and the hub has served without a gap for at least one whole lease, so a hub that was
    away (restarted or only unreachable) ends no placement before its target could report again."""
    since = served(now)
    return expires_at <= now and now >= since + ATTEMPT_LEASE


@dataclass(frozen=True)
class Placement:
    id: UUID
    work_start: int
    session_id: UUID
    task_id: UUID
    source: UUID
    target: UUID
    cpus: int
    state: str
    expires_at: datetime
    accepted_at: datetime | None


_COLUMNS = "id, work_start, session_id, task_id, source, target, cpus, state, expires_at, accepted_at"


def _placement(row: Sequence[Any]) -> Placement:
    return Placement(*row)


ELIGIBLE_SQL = (
    "SELECT d.id::text, d.vm_class, EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = %s"
    " AND p.target = d.id AND p.state IN ('refused', 'lost') AND p.ended_at > %s) FROM hub.device d"
    f" WHERE d.id = ANY(%s::uuid[]) AND {PARTICIPANT_SQL} AND %s = ANY(d.features)"
)
"""The devices that may take a placed work VM of the ticket (`eligible`): one statement over the device's primary key
and the ticket's placements (`work_placement_ticket`)."""


def eligible(
    db: Connection, caller: str, devices: Sequence[str], work_start: int, now: datetime, *, org: UUID
) -> tuple[dict[str, str], dict[str, str]]:
    """`device -> vm_class` of the devices of `devices` and the caller a work VM of the ticket may be placed on - the
    caller among them, judged like every other (rule E-92) - and of those left out only by a refusal or loss of this
    ticket within `REFUSAL_HOLD` (judged again after it, never for good): devices that take part in placements of
    `org`, of a known class, that announced `work.placed`. Empty while the caller itself is no such device. One
    statement."""
    wanted = sorted({str(item) for item in devices} | {caller})
    rows = db.execute(ELIGIBLE_SQL, (work_start, now - REFUSAL_HOLD, wanted, org, WORK_PLACED)).fetchall()
    if caller not in {str(row[0]) for row in rows}:
        return {}, {}
    known = [row for row in rows if row[1] is not None and row[1] in CLASSES]
    held = {str(row[0]): str(row[1]) for row in known if row[2]}
    return {str(row[0]): str(row[1]) for row in known if not row[2]}, held


def ranked(candidates: Iterable[Candidate], now: datetime) -> list[Candidate]:
    """The targets of a placed work VM in the order of a decision (ADR-1452, `scheduler.core.order`): online, at the
    minimum runner version, not an unpaid platform device, with a fresh load score, and without repeated start failures
    while another one has none (point 8 of `scheduler.core`). Never the points of a new session - its room, its
    subscription, model or keys - which a work VM does not need (ADR-1774 section 1)."""
    rows = [
        (item.load.score, item, item.fit())
        for item in candidates
        if item.online and not item.below_minimum and not item.unpaid and item.load is not None and item.load.fresh(now)
    ]
    failing = {row[1].device_id for row in rows if row[1].start_failures >= FAILING_THRESHOLD}
    if failing and len(failing) < len(rows):
        rows = [row for row in rows if row[1].device_id not in failing]
    weights = occupancy.weights({row[1].device_id: row[1].cores for row in rows})
    return [item for _score, item, _fit in order(rows, weights, strain=False)]


def booked(db: Connection, devices: Sequence[str], now: datetime) -> dict[str, int]:
    """`room.booked_mib` of every device of `devices` at once (ADR-1191): one statement for the moves to all of them,
    one for their open grants and one for their unstarted children, plus `room.need_mib` once per task a move books -
    never a round of statements per device, so every ranked target is weighed."""
    from agent_hub.operations.placement import CHILD_MIB  # noqa: PLC0415 - the placement reads `room` at import

    wanted = sorted({str(device) for device in devices})
    found = dict.fromkeys(wanted, 0)
    if not wanted:
        return found
    rows = db.execute(
        "SELECT s.release_target::text, s.task_id FROM hub.session s WHERE s.release_target = ANY(%s::uuid[])"
        " AND s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL"
        " UNION ALL SELECT s.device_id::text, s.task_id FROM hub.session s WHERE s.device_id = ANY(%s::uuid[])"
        " AND s.moved_from IS NOT NULL AND s.vm_id IS NULL AND s.state NOT IN ('stopped', 'failed')",
        (wanted, wanted),
    ).fetchall()
    needs: dict[str, int] = {}
    for device, task in rows:
        if str(task) not in needs:
            needs[str(task)] = room.need_mib(db, task, now)
        found[str(device)] += needs[str(task)]
    granted = db.execute(
        "SELECT target::text, COALESCE(sum(memory_mib), 0) FROM hub.work_start WHERE target = ANY(%s::uuid[])"
        " AND closed_at IS NULL AND expires_at > %s GROUP BY target",
        (wanted, now),
    ).fetchall()
    for device, mib in granted:
        found[str(device)] += int(mib)
    children = db.execute(
        "SELECT c.device_id::text, count(*) FROM hub.session c LEFT JOIN hub.device_presence d"
        " ON d.device_id = c.device_id WHERE c.device_id = ANY(%s::uuid[]) AND c.parent_session_id IS NOT NULL"
        " AND c.state NOT IN ('stopping', 'stopped', 'failed') AND NOT EXISTS (SELECT 1 FROM hub.session_transition t"
        " WHERE t.session_id = c.id AND t.state = 'vm_ready' AND d.last_heartbeat_at > t.received_at)"
        " GROUP BY c.device_id",
        (wanted,),
    ).fetchall()
    for device, count in children:
        found[str(device)] += int(count) * CHILD_MIB
    return found


Verdict = tuple[str, str | None]


def admit(
    db: Connection,
    task: TaskRow,
    device: UUID,
    *,
    cpus: int,
    seq: int,
    session_id: UUID,
    now: datetime,
    online: int,
    turn: bool,
) -> tuple[Verdict, dict[str, Any] | None]:
    """A start of kind `work` placed on any eligible device (module docstring): the same checks for every device, the
    caller's own among them, in the order of ADR-1452 (`ranked`) - it offers the size in its own class and holds no
    other open grant (`starts._offering`), is not strained, holds the disk of the size in its class now (`disk.judge`
    with every reservation of the hub, its own workgroup's pending session VMs included: a work VM is no session
    placement), and its reported RAM covers the size and everything booked on it (`room.has_room` with `booked`, read
    for every ranked device at once). The first device that passes gets the placement (`place`), also the caller's own
    device: the VM then takes the same placed path as on any other device.

    Without a device now the ticket waits with its reason - `turn` (an older due ticket of the caller), `ineligible` (no
    device may take it: the feature, the keys, the class), `refused` (only a device held back after its refusal could),
    `disk` (no eligible device holds the disk now), `busy` (one does, but its grant, strain or RAM holds it back) - and
    is judged again after the retry time; `impossible` only when no eligible device can ever hold the disk. Nothing of
    this moves a session or a task."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    caller = str(device)
    if turn:
        return ("waiting", starts.TURN), None
    candidates = load.candidates(db, task.wg_id, now, online)
    classes, held = eligible(db, caller, [item.device_id for item in candidates], seq, now, org=task.org_id)
    sized = {
        item.device_id: cls
        for item in candidates
        if (cls := classes.get(item.device_id)) is not None and cpus in CLASSES[cls].cpus
    }
    if not sized:
        wanted = any(cpus in CLASSES[cls].cpus for cls in held.values())
        return ("waiting", starts.REFUSED if wanted else INELIGIBLE), None
    offering = starts._offering(db, list(sized), cpus, now)
    # the occupancy under the placement lock (the caller holds it) and this decision's round, then the reservations
    # whole: a placed work VM must not take the disk a pending session VM of its own workgroup was promised (#1855)
    fresh = load.refreshed(db, [item for item in candidates if item.device_id in sized])
    reserved = disk.reservations(db, list(sized), now)
    sizes: dict[str, tuple[int, int]] = {}
    fits_somewhere = False
    for item in fresh:
        cls = sized[item.device_id]
        target_disk = disk.clone_mib(item.capacity, disk.need_mib(cpus, cls))
        if disk.judge(item.capacity, target_disk, reserved=reserved.get(item.device_id, disk.NONE)) != disk.FITS:
            continue
        fits_somewhere = True
        if item.device_id in offering and not item.capacity.strain():
            sizes[item.device_id] = (memory_mib(cpus, cls), target_disk)
    order_ = ranked([item for item in fresh if item.device_id in sizes], now)
    bookings = booked(db, [item.device_id for item in order_], now)
    for item in order_:
        need, target_disk = sizes[item.device_id]
        if not room.has_room(item, need, bookings[item.device_id]):
            continue
        found = place(
            db,
            work_start=seq,
            session_id=session_id,
            task_id=task.id,
            source=caller,
            target=item.device_id,
            cpus=cpus,
            memory_mib=need,
            disk_mib=target_disk,
            now=now,
        )
        return ("placed", None), answer(found)
    judged = {**sized, **{key: cls for key, cls in held.items() if cpus in CLASSES[cls].cpus}}
    ever = {
        item.device_id
        for item in candidates
        if item.device_id in judged
        and disk.judge(item.capacity, disk.need_mib(cpus, judged[item.device_id])) != disk.NEVER
    }
    if not ever:
        return (starts.IMPOSSIBLE, starts.DISK), None
    held_only = not fits_somewhere and ever <= set(held)
    return ("waiting", starts.REFUSED if held_only else starts.BUSY if fits_somewhere else starts.DISK), None


def place(
    db: Connection,
    *,
    work_start: int,
    session_id: UUID,
    task_id: UUID,
    source: str,
    target: str,
    cpus: int,
    memory_mib: int,
    disk_mib: int,
    now: datetime,
) -> Placement:
    """Record a placement of the ticket on `target` and grant the ticket there (module docstring). The caller holds the
    placement lock and the ticket's row. Two statements."""
    placement_id = UUID(ids.uuid7())
    expires = now + ATTEMPT_LEASE
    db.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'placed', %s, %s)",
        (placement_id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, now, expires),
    )
    db.execute(
        "UPDATE hub.work_start SET target = %s, granted_at = %s, memory_mib = %s, disk_mib = %s, reason = NULL,"
        " expires_at = %s WHERE seq = %s",
        (target, now, memory_mib, disk_mib, expires, work_start),
    )
    return Placement(
        placement_id, work_start, session_id, task_id, UUID(source), UUID(target), cpus, "placed", expires, None
    )


def answer(found: Placement) -> dict[str, Any]:
    """The source's answer of a ticket whose work VM is placed (on any device, the caller's own included):
    contracts/api/device-work-start.response.json, the answer `placed` of the kind `work`."""
    return _placed(found.id, found.target, found.state, None)


def _placed(placement_id: object, target: object, state: str, reason: str | None) -> dict[str, Any]:
    return {
        "state": "placed",
        "placement_id": str(placement_id),
        "device_id": str(target),
        "placement_state": state,
        "reason": reason,
    }


def source_of(db: Connection, placement_id: UUID) -> UUID:
    """The source device of a placement (one statement over the primary key; the caller found it already)."""
    row = db.execute("SELECT source FROM hub.work_placement WHERE id = %s", (placement_id,)).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def live(db: Connection, work_start: int) -> Placement | None:
    """The ticket's live placement, locked, None without one (one statement, `work_placement_live`)."""
    row = db.execute(
        f"SELECT {_COLUMNS} FROM hub.work_placement WHERE work_start = %s"
        " AND state IN ('placed', 'accepted', 'running') FOR UPDATE",
        (work_start,),
    ).fetchone()
    return None if row is None else _placement(row)


def settle(db: Connection, found: Placement, now: datetime) -> Placement | None:
    """The live placement as it stands at `now`: one whose lease ran out ends `lost` (before its start the ticket's
    grant goes back, so the next poll places the start again; while running the VM is lost and its ticket stays
    closed). Returns it while it lives."""
    if not lapsed(found.expires_at, now):
        return found
    _end(db, found.id, "lost", REASON_LOST, now)
    if found.state != "running":
        _give_back(db, found.work_start, now)
    return None


def closed_answer(db: Connection, work_start: int) -> dict[str, Any] | None:
    """The answer of a closed ticket whose VM started on a placement: its newest placement that started (running, or
    how it ended), so the source records the target with its VM; None without one (one statement)."""
    row = db.execute(
        "SELECT id, target, state, reason FROM hub.work_placement WHERE work_start = %s"
        " AND started_at IS NOT NULL ORDER BY created_at DESC LIMIT 1",
        (work_start,),
    ).fetchone()
    if row is None:
        return None
    return _placed(row[0], row[1], str(row[2]), row[3])


def _give_back(db: Connection, work_start: int, now: datetime) -> None:
    db.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s, reason = 'refused' WHERE seq = %s"
        " AND closed_at IS NULL",
        (now, work_start),
    )


def _end(db: Connection, placement_id: UUID, state: str, reason: str | None, now: datetime) -> bool:
    row = db.execute(
        "UPDATE hub.work_placement SET state = %s, reason = %s, ended_at = %s"
        " WHERE id = %s AND state IN ('placed', 'accepted', 'running') RETURNING id",
        (state, reason, now, placement_id),
    ).fetchone()
    return row is not None


def _locked(db: Connection, placement_id: UUID) -> Placement | None:
    """The placement after its ticket's row, both locked: the order of the source's poll (`dispatch`), so a report or a
    cancel that meets a poll of the same ticket waits for it and never deadlocks with it."""
    db.execute(
        "SELECT 1 FROM hub.work_start WHERE seq = (SELECT work_start FROM hub.work_placement WHERE id = %s) FOR UPDATE",
        (placement_id,),
    )
    row = db.execute(f"SELECT {_COLUMNS} FROM hub.work_placement WHERE id = %s FOR UPDATE", (placement_id,)).fetchone()
    return None if row is None else _placement(row)


def source_gone(db: Connection, found: Placement, now: datetime) -> str | None:
    """Why the source no longer holds the live placement, None while it does (the hub decides, rule E-76): its task
    closed (`task_closed`), its session ending or ended (`session_ended`), or before the start its ticket's time lapsed
    (`SOURCE_GONE`; the source renews it with every poll). One statement over primary keys."""
    row = db.execute(
        "SELECT w.expires_at, s.state, t.state FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id"
        " JOIN hub.task t ON t.id = s.task_id WHERE w.seq = %s",
        (found.work_start,),
    ).fetchone()
    assert row is not None  # the placement's ticket by its foreign key, the ticket's session and task by theirs
    expires, session_state, task_state = row
    if task_state == "closed":
        return "task_closed"
    if session_state in SESSION_ENDED:
        return "session_ended"
    if found.state != "running" and lapsed(expires, now):
        return SOURCE_GONE
    return None


def report(  # noqa: PLR0911, PLR0912 - each event, and a placement whose source is gone, answers apart
    db: Connection, device: UUID, *, placement_id: UUID, event: str, now: datetime, reason: str | None = None
) -> dict[str, Any]:
    """The target's report of a placement (module docstring): `{state}` after it. A report of a placement that ended
    changes nothing and answers its state, so the target deletes the VM; a report of another device is `404
    not_found`."""
    if event not in EVENTS:
        raise HubError("request_invalid")
    served(now)
    found = _locked(db, placement_id)
    if found is None or found.target != device:
        raise HubError("not_found")
    if found.state not in LIVE:
        return _state(db, found.id)
    gone = source_gone(db, found, now)
    if gone is not None:
        _end(db, found.id, "cancelled", gone, now)
        if gone == SOURCE_GONE:
            db.execute(
                "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s WHERE seq = %s"
                " AND closed_at IS NULL",
                (now, found.work_start),
            )
        else:
            db.execute(
                "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
                (now, found.work_start),
            )
        return {"state": "cancelled"}
    lease = now + ATTEMPT_LEASE
    if event == "accepted":
        if found.state == "placed":
            db.execute(ACCEPTED, {"now": now, "lease": lease, "id": found.id})
            return {"state": "accepted"}
        if found.state == "accepted":
            _renew(db, found.id, lease)
        return {"state": found.state}
    if event == "refused":
        if found.state == "running":
            raise HubError("request_invalid")  # a running VM ends with `ended`, never by a refusal
        _end(db, found.id, "refused", reason or "refused", now)
        _give_back(db, found.work_start, now)
        return {"state": "refused"}
    if event == "alive":
        _renew(db, found.id, lease)
        return {"state": found.state}
    if event == "started":
        if found.state == "accepted":
            db.execute(STARTED, {"now": now, "lease": lease, "id": found.id, "seq": found.work_start})
            return {"state": "running"}
        if found.state == "running":
            _renew(db, found.id, lease)
            return {"state": "running"}
        raise HubError("request_invalid")  # a VM boots only after its placement was accepted
    _end(db, found.id, "ended", reason, now)  # ended: the target deleted the VM
    if found.state != "running":
        _give_back(db, found.work_start, now)
    return {"state": "ended"}


ACCEPTED = (
    "WITH a AS (UPDATE hub.work_placement SET state = 'accepted', accepted_at = %(now)s, expires_at = %(lease)s"
    " WHERE id = %(id)s AND state = 'placed' RETURNING work_start)"
    " UPDATE hub.work_start w SET target = NULL FROM a WHERE w.seq = a.work_start AND w.closed_at IS NULL"
)
"""`placed` becomes `accepted` and the ticket gives its grant back, in one statement by primary keys."""
STARTED = (
    "WITH a AS (UPDATE hub.work_placement SET state = 'running', started_at = %(now)s, expires_at = %(lease)s"
    " WHERE id = %(id)s AND state = 'accepted' RETURNING work_start)"
    " UPDATE hub.work_start w SET closed_at = %(now)s, target = NULL FROM a"
    " WHERE w.seq = a.work_start AND w.seq = %(seq)s AND w.closed_at IS NULL"
)
"""`accepted` becomes `running` (the VM booted) and the ticket closes, in one statement by primary keys."""


def _renew(db: Connection, placement_id: UUID, lease: datetime) -> None:
    db.execute("UPDATE hub.work_placement SET expires_at = %s WHERE id = %s", (lease, placement_id))


def _state(db: Connection, placement_id: UUID) -> dict[str, Any]:
    row = db.execute("SELECT state FROM hub.work_placement WHERE id = %s", (placement_id,)).fetchone()
    assert row is not None
    return {"state": str(row[0])}


def cancel(db: Connection, device: UUID, *, placement_id: UUID, reason: str, now: datetime) -> dict[str, Any]:
    """The source ends its placement (the VM's release or stop, the end of its session or task, its restart):
    `cancelled` while it lives and its ticket closed; an ended placement keeps its state. `{state, target}`; the target
    deletes the VM once its orders no longer list the placement."""
    if reason not in REASON_CANCEL:
        raise HubError("request_invalid")
    served(now)
    found = _locked(db, placement_id)
    if found is None or found.source != device:
        raise HubError("not_found")
    if found.state in LIVE:
        _end(db, found.id, "cancelled", reason, now)
        db.execute(
            "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE seq = %s AND closed_at IS NULL",
            (now, found.work_start),
        )
        return {"state": "cancelled", "target": str(found.target)}
    return {**_state(db, found.id), "target": str(found.target)}


# -- the source's ticket (`agent_hub.capacity.starts.dispatch`) --------------------------------------------------------


PEEK_SQL = (
    "SELECT w.closed_at IS NOT NULL, w.retry_at > %s, EXISTS (SELECT 1 FROM hub.work_placement p"
    " WHERE p.work_start = w.seq AND p.state IN ('placed', 'accepted', 'running'))"
    " FROM hub.work_start w WHERE w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s"
)
"""The unlocked read of a placed work ticket (`unjudged`): closed, before its retry time, with a live placement (the
ticket's unique key and the unique index `work_placement_live`)."""
TICKET_SQL = (
    "SELECT seq, cpus, closed_at, retry_at, created_at FROM hub.work_start"
    " WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s FOR UPDATE"
)
AHEAD_SQL = (
    "SELECT 1 FROM hub.work_start WHERE closed_at IS NULL AND target IS NULL AND seq < %s AND caller = %s"
    " AND expires_at > %s AND retry_at BETWEEN %s AND %s AND reason IS DISTINCT FROM %s LIMIT 1"
)
"""An older ticket of the same caller that is due (as `agent_hub.capacity.starts.dispatch`: the device's own starts
keep their order)."""


def sizes(cpus: int) -> tuple[int, int]:
    """The RAM and disk a ticket records before it is placed: the largest of the sizes of `cpus` cores among the classes
    that offer them (the target's class decides once it is placed, `place`); `request_invalid` without such a class."""
    found = [name for name, cls in CLASSES.items() if cpus in cls.cpus]
    if not found:
        raise HubError("request_invalid")
    return max(memory_mib(cpus, name) for name in found), max(disk.need_mib(cpus, name) for name in found)


def unjudged(db: Connection, device: UUID, req: Any, now: datetime, *, task_id: UUID) -> dict[str, Any] | None:
    """The answer to a poll of a placed work ticket that places nothing, without the placement lock (the module
    docstring of `agent_hub.capacity.starts`, "Without the placement lock"), or None when it is to be judged: a closed
    ticket answers its placement, a ticket with a live placement that placement (its lease settled, the ticket's time
    renewed), a ticket before its retry time its wait. A new ticket and an open one without a live placement whose
    retry time passed go to the judged path; one that became due after the unlocked read is handed over the same way,
    after the savepoint is rolled back, so the request takes the placement lock while it holds no row."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    if req.action != "poll":
        return None
    key = (req.session_id, req.ticket, device, req.kind)
    peek = db.execute(PEEK_SQL, (now, *key)).fetchone()
    if peek is None:
        return None
    closed, early, placed = peek
    if not (closed or early or placed):
        return None
    try:
        with db.transaction():
            task, session = starts._lock_owner(db, device, req, task_id)
            _task_id, state, task_state, _depth, _moved, _held = session
            if state not in starts.LIVE or task_state == "closed":
                return close(db, key, now)
            return dispatch(db, device, req, now, 0, task=task, key=key, effects=None, judge=False)
    except starts._Judge:
        return None


def close(db: Connection, key: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    """End the caller's own open ticket and its placement that has not started (the source gave the start up): the
    target deletes the VM once its orders no longer list it. A placement that runs is ended by the VM's release
    (`cancel`), never by the close of a ticket that closed at its start. Two statements."""
    db.execute(
        "UPDATE hub.work_placement p SET state = 'cancelled', reason = 'released', ended_at = %s FROM hub.work_start w"
        " WHERE p.work_start = w.seq AND w.session_id = %s AND w.ticket = %s AND w.caller = %s"
        " AND w.kind = %s AND w.closed_at IS NULL AND p.state IN ('placed', 'accepted')",
        (now, *key),
    )
    db.execute(
        "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE session_id = %s AND ticket = %s AND caller = %s"
        " AND kind = %s AND closed_at IS NULL",
        (now, *key),
    )
    return {"state": "closed"}


WITHDRAWN = "withdrawn"
"""The reason of a placement ended before its start because the hub no longer places its start: the switch
`work_vm_anywhere` went off, or its source no longer announces `work.placed` (`withdraw`)."""


def withdraw(db: Connection, work_start: int, now: datetime) -> None:
    """The ticket's live placement that has not started ends `cancelled` with `WITHDRAWN` (the caller of
    `agent_hub.capacity.starts.dispatch` judges the ticket anew on the path of today's answers, holding its row): the
    target's orders no longer list it, its next report answers `cancelled`, and it deletes the VM. A running placement
    has a closed ticket and never comes here. One statement over `work_placement_live`."""
    db.execute(
        "UPDATE hub.work_placement SET state = 'cancelled', reason = %s, ended_at = %s WHERE work_start = %s"
        " AND state IN ('placed', 'accepted')",
        (WITHDRAWN, now, work_start),
    )


def dispatch(  # noqa: PLR0911 - closed, placed, waiting, ended and unjudged tickets answer apart
    db: Connection,
    device: UUID,
    req: Any,
    now: datetime,
    online: int,
    *,
    task: TaskRow,
    key: tuple[Any, ...],
    effects: Any,
    judge: bool = True,
) -> dict[str, Any]:
    """The admission of a placed work start (module docstring). With `judge` False (`unjudged`, without the placement
    lock) it answers only what places nothing and raises `starts._Judge` where a judgement is due. A refusal of the
    caller (`refuse`) is no word on a placement - only its target refuses one - and is taken as a poll."""
    from agent_hub.capacity import starts  # noqa: PLC0415 - starts calls this module from its dispatch

    served(now)
    need, disk_need = sizes(req.cpus)
    row = db.execute(TICKET_SQL, key).fetchone()
    if row is None:
        if req.action == "close":
            return {"state": "closed"}
        assert judge  # a new ticket comes only through the judged path (`unjudged` read no row)
        inserted = db.execute(
            "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,"
            "expires_at,retry_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq",
            (*key, req.cpus, need, disk_need, now, now + starts.LEASE, now),
        ).fetchone()
        assert inserted is not None
        seq, retry, created = inserted[0], now, now
    else:
        seq, cpus, closed, retry, created = row
        if cpus != req.cpus:
            raise HubError("request_invalid")
        if closed is not None:
            return closed_answer(db, seq) or {"state": "closed"}
        found = live(db, seq)
        if found is not None and settle(db, found, now) is not None:
            db.execute("UPDATE hub.work_start SET expires_at = %s WHERE seq = %s", (now + ATTEMPT_LEASE, seq))
            return answer(found)
    # no live placement: whatever target the row still names (a lapsed placement) is void
    db.execute(
        "UPDATE hub.work_start SET target = NULL, granted_at = NULL, expires_at = %s WHERE seq = %s",
        (now + starts.LEASE, seq),
    )
    if retry > now:
        return {"state": "waiting"}
    if not judge:
        raise starts._Judge
    ahead = db.execute(AHEAD_SQL, (seq, device, now, now - starts.RETRY, now, starts.DISK)).fetchone()
    (result, reason), placed = admit(
        db,
        task,
        device,
        cpus=req.cpus,
        seq=seq,
        session_id=req.session_id,
        now=now,
        online=online,
        turn=ahead is not None,
    )
    if placed is not None:
        db.execute("UPDATE hub.work_start SET retry_at = %s WHERE seq = %s", (now + starts.RETRY, seq))
        if effects is not None:
            effects.hint(placed["device_id"], "reconcile", {})  # the target learns of it at once, after the commit
        return placed
    # without a placement no other device had room for the start now: nothing waits for the session's device alone
    if result == starts.IMPOSSIBLE:
        return starts._end(db, seq, reason, starts.impossible(None, disk_need, req.cpus), now, elsewhere=False)
    if reason in starts.BOUNDED and now - created >= starts.BACKSTOP:
        answered = starts.waited(None, disk_need, req.cpus, now - created, reason)
        return starts._end(db, seq, reason, answered, now, elsewhere=False)
    db.execute(
        f"UPDATE hub.work_start SET retry_at = %s, reason = %s, {starts.ELSEWHERE_SQL} WHERE seq = %s",
        (now + starts.RETRY, reason, False, False, seq),
    )
    return {"state": "waiting"}


ORDERS_SQL = (
    "SELECT p.id, p.session_id, p.task_id, t.org_id, t.wg_id, p.source, p.cpus, p.state, p.expires_at"
    " FROM hub.device d LEFT JOIN (hub.work_placement p JOIN hub.task t ON t.id = p.task_id)"
    " ON p.target = d.id AND p.state IN ('placed', 'accepted', 'running')"
    " WHERE d.id = %s AND %s = ANY(d.features) ORDER BY p.created_at, p.id"
)
"""`work_placements` of a target's desired state: the device by its primary key, its live placements by
`work_placement_target` (one statement)."""


def orders(db: Connection, device: UUID) -> list[dict[str, Any]] | None:
    """`work_placements` of the device's desired state, None for a device that did not announce `work.placed`: its live
    placements with what it needs to hold the VM - the source to serve and to read the call key from, the session and
    task the VM is billed to, the cores; never a command, a workspace or a credential."""
    rows = db.execute(ORDERS_SQL, (device, WORK_PLACED)).fetchall()
    if not rows:
        return None
    return [
        {
            "placement_id": str(row[0]),
            "session_id": str(row[1]),
            "task_id": str(row[2]),
            "org_id": str(row[3]),
            "wg_id": str(row[4]),
            "source": str(row[5]),
            "cpus": int(row[6]),
            "state": str(row[7]),
            "expires_at": format_time(row[8]),
        }
        for row in rows
        if row[0] is not None
    ]
