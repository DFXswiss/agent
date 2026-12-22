"""The placement of a CI check on any eligible device with room (ML-20 of docs/platform/runner-host-inventory.md,
ADR-2020 D-2020-14, ADR-1774 V6; the table `hub.ci_placement`, migration `20261222190103_ci_placement`).

The owner's decision of 2026-12-22 (E-78 point 6): it must not matter on which device a VM runs. A CI check whose
controller's device has no room for its VM is therefore not bound to that device any more: the device's CI area asks
the hub, and the hub hands the check to an eligible device of the pull request's workgroup that has room now.

**Who may ask** (`_owned`): the controller's device for a session of a workgroup it is assigned to whose pull request a
session registered (`hub.pr_link`) - the same condition under which the hub admits the CI VM of that session on a
device (`agent_hub.capacity.starts._owner`, kind `ci`), so the target the hub chooses is admitted there as well.

**Eligible** (`eligible`): the devices of the session's workgroup (`agent_hub.scheduler.load.candidates`) that are
online, assigned to the workgroup itself (not only through the organization), meet the minimum runner version, are not
closed for the workgroup after a refusal, the organization's credit is not used up, announced `FEATURE`, whose class
offers the check's cores, did not refuse this check's VM before (`refused`), and that have room for it. The room is the
room the hub's other placements of single VMs judge by today (the central builds, `agent_hub.centralbuilds.store
.device_for`): a free VM slot and 2 GiB of the device's VM memory budget per core, after the checks placed there that
have not started yet. The free figure of ML-21 (#2059) is not on the base branch yet; once it is, ML-22 orders this
placement by it like every other. The caller's own device is one candidate like every other: no device is preferred.

**Order** (ADR-1452): the smallest occupancy once it takes the check (the placed checks count, `occupancy.counts`),
then the lowest load score, then the turn of the round - the order of every automatic placement of the hub.

**Lifecycle** (`state`): `placed` (listed to the target in its desired state, `device_orders`), `running` (the target
reported its VM ready), `ended` (the target reported the result) or `gone`:

- the target refused the VM before it existed (`refused`, ADR-1774 section 1.4): the hub places it on the next eligible
  device at once, in the same transaction, and `gone` with the reason `refused` only when none has room;
- the target of a `placed` check has been offline for `PLACED_LOST` (`poll`, counted from its `disconnected_at`, or its
  last heartbeat when that is stale, never from the placement's age): placed anew the same way, at most one per poll,
  else `gone` with `lost`; nothing ran there, so nothing runs twice;
- the target of a `running` check has been offline for `RUNNING_LOST` (the CI area's own bound of a silent VM, spec 16
  section 18.1 step 5, counted the same way): `gone` with `vm_lost` - a check that ran is never started again by
  itself (D-14).

Every change of `poll` is conditional on the state it read (`AND state = 'placed' AND target_id = <old>`, `AND state =
'running'`): a report of the target that came in between is never overwritten.

A `gone` check that never ran goes back to its controller's device, which runs it there as before (the area's fallback,
`agent_runner.ci.placed`); one that ran ends `error`. The controller cancels with `cancel`: a check that has not started
ends `ended` at once, a running one is cancelled by its target, which reports the end.

**No code at the hub** (E-67, ADR-631 addendum of 2026-12-12): the order is sealed under the workgroup key by the source
and opened by the target only (04-crypto.md section 4.11e); it names the head and a short-lived download link of the
head's archive at GitHub, from which the target fetches the code itself. The hub stores and serves ciphertext of at most
`ORDER_MAX` and `RESULT_MAX` characters and opens nothing.

**Time** (E-87, ADR-1191): every route is a handful of indexed statements; only a decision of a target takes the
placement lock (`occupancy.lock`, the audit lock), as every automatic placement does. `room` decides nothing and takes
no lock (`load.refreshed(locked=False)`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.scheduler import load, occupancy
from agent_hub.vm_size import CLASSES, memory_mib, offered_sql

Connection = psycopg.Connection[Any]

FEATURE = "ci.placed_check"
"""Announced by a runner whose CI area runs the checks the hub places on it (`agent_runner.ci.placed`)."""
ORDER_MAX = 16384
"""The longest sealed order (the migration's bound): the head, the command and a download link, never code."""
RESULT_MAX = 32768
"""The longest sealed result: the metadata of a CI result and the masked failure tail of at most 8 KiB (ADR-080)."""
MIB_PER_CORE = 2048
"""The VM memory budget one core of a placed check takes (the room of `agent_hub.centralbuilds.store.device_for`)."""
LOAD_UNKNOWN_SCORE = 100
"""The load score of a candidate without a stored measurement (the highest), as for the central builds."""
PLACED_LOST = timedelta(seconds=120)
"""A target offline this long holds a `placed` check no longer: it is placed anew (module docstring); counted from the
time the target went offline (`offline_since`), never from the placement's age."""
RUNNING_LOST = timedelta(seconds=900)
"""A target offline this long holds a `running` check no longer: it ends `gone` with `vm_lost` (module docstring);
counted from the time the target went offline (`offline_since`)."""
REPLACE_MAX = 1
"""The most placements one poll places anew (ADR-1191: each takes the placement lock and reads the candidates)."""
POLL_MAX = 50
"""The most placements one poll of a source names."""
OPEN = ("placed", "running")
FINAL = ("ended", "gone")
REFUSED, LOST, VM_LOST, NO_ROOM, CANCELLED = "refused", "lost", "vm_lost", "no_room", "cancelled"
COLUMNS = (
    "id::text, source_id::text, session_id::text, wg_id::text, epoch, cpus, target_id::text, refused::text[], state,"
    " reason, cancel, result_sealed, created_at, placed_at, started_at"
)


@dataclass(frozen=True)
class Placement:
    """One row of `hub.ci_placement` as the routes need it."""

    id: str
    source: str
    session: str
    wg: str
    epoch: int
    cpus: int
    target: str
    refused: tuple[str, ...]
    state: str
    reason: str | None
    cancel: str | None
    result_sealed: str | None
    created_at: datetime
    placed_at: datetime
    started_at: datetime | None

    def answer(self) -> dict[str, Any]:
        """What the source reads: the state, the reason of a `gone` check, the target and the sealed result."""
        return {
            "id": self.id,
            "state": self.state,
            "reason": self.reason,
            "target_id": self.target,
            "result_sealed": self.result_sealed if self.state == "ended" else None,
        }


def _placement(row: Sequence[Any]) -> Placement:
    return Placement(
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3]),
        int(row[4]),
        int(row[5]),
        str(row[6]),
        tuple(str(item) for item in row[7] or ()),
        str(row[8]),
        row[9],
        row[10],
        row[11],
        row[12],
        row[13],
        row[14],
    )


def _owned(db: Connection, source: UUID, session: str) -> tuple[str, str]:
    """The session's workgroup and task when `source` may ask for its check (module docstring, "Who may ask"); `403
    forbidden` otherwise."""
    row = db.execute(
        "SELECT s.wg_id::text, s.task_id::text FROM hub.session s WHERE s.id = %s"
        " AND EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.session_id = s.id AND l.task_id = s.task_id)"
        " AND EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.device_id = %s AND a.wg_id = s.wg_id"
        " AND a.unassigned_seq IS NULL)",
        (session, source),
    ).fetchone()
    if row is None:
        raise HubError("forbidden")
    return str(row[0]), str(row[1])


def eligible(
    db: Connection,
    wg: str,
    cpus: int,
    now: datetime,
    online_seconds: int,
    *,
    refused: Iterable[str] = (),
    locked: bool,
) -> list[tuple[str, str]]:
    """The eligible devices with room for a check of `cpus` cores in the order of the placement, each with its class
    (module docstring, "Eligible" and "Order"). `locked`: the caller holds the placement lock (a decision)."""
    left_out = set(refused)
    found = [
        item
        for item in load.candidates(db, wg, now, online_seconds)
        if item.online
        and not item.org_only
        and not item.below_minimum
        and not item.unpaid
        and not item.refused
        and item.device_id not in left_out
    ]
    if not found:
        return []
    classes = {
        str(device): str(vm_class)
        for device, vm_class in db.execute(
            "SELECT d.id::text, d.vm_class FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND %s = ANY(d.features)"
            f" AND {offered_sql('d', '%s::integer')}",
            ([item.device_id for item in found], FEATURE, cpus),
        ).fetchall()
    }
    found = [item for item in found if item.device_id in classes]
    if not found:
        return []
    waiting = {
        str(device): (int(count), int(cores))
        for device, count, cores in db.execute(
            "SELECT target_id::text, count(*), sum(cpus) FROM hub.ci_placement"
            " WHERE target_id = ANY(%s::uuid[]) AND state = 'placed' GROUP BY target_id",
            ([item.device_id for item in found],),
        ).fetchall()
    }

    def room(item: Any) -> bool:
        checks, cores = waiting.get(item.device_id, (0, 0))
        capacity = item.capacity
        free = capacity.vm_memory_budget_mib - capacity.vm_memory_used_mib - cores * MIB_PER_CORE
        return bool(capacity.vm_slots_free - checks >= 1 and free >= cpus * MIB_PER_CORE)

    ranked = [item for item in load.refreshed(db, found, locked=locked) if room(item)]
    weights = occupancy.weights({item.device_id: item.cores for item in ranked})
    round_ = occupancy.round_of((item.occupancy for item in ranked), (item.turn for item in ranked))
    turns = occupancy.turns(item.device_id for item in ranked)

    def key(item: Any) -> tuple[Any, ...]:
        return (
            occupancy.after(item.occupancy, weights[item.device_id]),
            LOAD_UNKNOWN_SCORE if item.load is None else item.load.score,
            occupancy.turn(turns, round_, item.device_id),
        )

    ranked.sort(key=key)
    return [(item.device_id, classes[item.device_id]) for item in ranked]


def room(
    db: Connection, source: UUID, session: str, cpus: int, *, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """Whether a device of the session's workgroup has room for a check of `cpus` cores now: `{room}`. Decides and
    writes nothing (module docstring, "Time")."""
    wg, _task = _owned(db, source, session)
    return {"room": bool(eligible(db, wg, cpus, now, online_seconds, locked=False))}


def _memory(vm_class: str, cpus: int) -> int:
    return memory_mib(cpus, vm_class if vm_class in CLASSES else next(iter(CLASSES)))


def place(
    db: Connection,
    source: UUID,
    body: Mapping[str, Any],
    now: datetime,
    online_seconds: int,
) -> tuple[dict[str, Any], str | None]:
    """Place the check `body` names (`session_id`, `ticket`, `cpus`, `epoch`, `order_sealed`) on the first eligible
    device: the answer and the target to tell, or `{state: no_room}` and None while none has room (nothing is written,
    the source keeps the check). A repeated request of the same ticket answers its row and writes nothing."""
    session, ticket, cpus = str(body["session_id"]), str(body["ticket"]), int(body["cpus"])
    wg, _task = _owned(db, source, session)
    kept = db.execute(
        f"SELECT {COLUMNS} FROM hub.ci_placement WHERE source_id = %s AND ticket = %s", (source, ticket)
    ).fetchone()
    if kept is not None:
        found = _placement(kept)
        if found.session != session:
            raise HubError("request_invalid")
        return found.answer(), None
    occupancy.lock(db)  # a decision: the placement lock, as every automatic placement (module docstring, "Time")
    targets = eligible(db, wg, cpus, now, online_seconds, locked=True)
    if not targets:
        return {"state": NO_ROOM}, None
    target, vm_class = targets[0]
    ident = str(uuid7())
    db.execute(
        "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,"
        " target_id, state, created_at, placed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'placed', %s, %s)",
        (
            ident,
            source,
            ticket,
            session,
            wg,
            int(body["epoch"]),
            cpus,
            _memory(vm_class, cpus),
            body["order_sealed"],
            target,
            now,
            now,
        ),
    )
    return {"id": ident, "state": "placed", "reason": None, "target_id": target, "result_sealed": None}, target


def _again(
    db: Connection, found: Placement, refused: tuple[str, ...], reason: str, *, now: datetime, online: int
) -> str | None:
    """Place a check whose target gave it back before it ran on the next eligible device, leaving out `refused`; the
    new target, or None when none has room - then the check is `gone` with `reason` and goes back to its source.
    Conditional on the row still being `placed` on `found.target`: a report of that target that came meanwhile (its
    `running`, `ended` or a cancel) is never overwritten, and then nothing changes and None is answered."""
    occupancy.lock(db)
    targets = eligible(db, found.wg, found.cpus, now, online, refused=refused, locked=True)
    if not targets:
        db.execute(
            "UPDATE hub.ci_placement SET state = 'gone', reason = %s, refused = %s::uuid[], ended_at = %s"
            " WHERE id = %s AND state = 'placed' AND target_id = %s",
            (reason, list(refused), now, found.id, found.target),
        )
        return None
    target, vm_class = targets[0]
    moved = db.execute(
        "UPDATE hub.ci_placement SET target_id = %s, memory_mib = %s, refused = %s::uuid[], placed_at = %s"
        " WHERE id = %s AND state = 'placed' AND target_id = %s RETURNING 1",
        (target, _memory(vm_class, found.cpus), list(refused), now, found.id, found.target),
    ).fetchone()
    return None if moved is None else target


def offline_since(
    db: Connection, devices: Iterable[str], now: datetime, online_seconds: int
) -> dict[str, datetime | None]:
    """Since when each device of `devices` is offline (one indexed read of `hub.device_presence`, the online rule of
    `agent_hub.stream.presence`): None while it is online, else its `disconnected_at`, or its `last_heartbeat_at` when
    the connection stayed open but its heartbeat is stale. A device without a presence row is left out (offline; the
    caller takes the placement's own time, the earliest it can know of)."""
    cut = now - timedelta(seconds=online_seconds)
    found: dict[str, datetime | None] = {}
    for device, disconnected_at, heartbeat_at in db.execute(
        "SELECT device_id::text, disconnected_at, last_heartbeat_at FROM hub.device_presence"
        " WHERE device_id = ANY(%s::uuid[])",
        (sorted(set(devices)),),
    ).fetchall():
        if disconnected_at is not None:
            found[str(device)] = disconnected_at
        elif heartbeat_at is None or heartbeat_at <= cut:
            found[str(device)] = heartbeat_at or cut
        else:
            found[str(device)] = None
    return found


def poll(
    db: Connection, source: UUID, ids: Sequence[str], now: datetime, online_seconds: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """The placements `ids` of the source with their states, and the devices to tell (module docstring, "Lifecycle").
    A placement whose target has been offline for `PLACED_LOST` (a `placed` one) or `RUNNING_LOST` (a `running` one),
    counted from the time the target went offline (`offline_since`), is placed anew or ends - at most one placed anew
    per request (`REPLACE_MAX`, ADR-1191: a placement takes the placement lock and reads the candidates; the next lost
    one is placed anew by the next poll, a few seconds later). Every change is conditional on the state read, so a
    report that came meanwhile is never overwritten. An ID that is not the source's is left out."""
    rows = [
        _placement(row)
        for row in db.execute(
            f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = ANY(%s::uuid[]) AND source_id = %s ORDER BY id",
            (list(ids), source),
        ).fetchall()
    ]
    open_ = [found for found in rows if found.state in OPEN]
    if not open_:
        return [found.answer() for found in rows], []
    since = offline_since(db, (found.target for found in open_), now, online_seconds)
    told: list[str] = []
    changed: list[str] = []
    lost_running: list[str] = []
    replaced = 0
    for found in open_:
        if found.target in since and since[found.target] is None:
            continue  # online
        gone_since = max(since.get(found.target) or found.placed_at, found.placed_at)
        if found.state == "placed" and now - gone_since >= PLACED_LOST and replaced < REPLACE_MAX:
            replaced += 1
            changed.append(found.id)
            # the row first, then the placement lock - the order of `report` and `cancel`, so they never deadlock; a
            # report or cancel that came since the read above wins (`_again` is conditional as well)
            row = db.execute(f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s FOR UPDATE", (found.id,)).fetchone()
            fresh = None if row is None else _placement(row)
            if fresh is not None and fresh.state == "placed" and fresh.target == found.target:
                target = _again(db, fresh, (*fresh.refused, fresh.target), LOST, now=now, online=online_seconds)
                told.extend([] if target is None else [target])
        elif found.state == "running" and now - max(gone_since, found.started_at or gone_since) >= RUNNING_LOST:
            lost_running.append(found.id)
    if lost_running:
        db.execute(
            "UPDATE hub.ci_placement SET state = 'gone', reason = %s, ended_at = %s"
            " WHERE id = ANY(%s::uuid[]) AND state = 'running'",
            (VM_LOST, now, lost_running),
        )
        changed.extend(lost_running)
    current = {found.id: found for found in rows}
    if changed:
        current.update(
            (found.id, found)
            for found in (
                _placement(row)
                for row in db.execute(
                    f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = ANY(%s::uuid[])", (changed,)
                ).fetchall()
            )
        )
    return [current[found.id].answer() for found in rows], told


def _reread(db: Connection, ident: str) -> Placement:
    row = db.execute(f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s", (ident,)).fetchone()
    assert row is not None  # the row was just read in this transaction, and the hub deletes none
    return _placement(row)


def cancel(db: Connection, source: UUID, ident: str, reason: str, now: datetime) -> tuple[dict[str, Any], str | None]:
    """The controller cancels its check: a `placed` one ends at once (nothing ran), a `running` one keeps running until
    its target reports the end, which it cancels at its next read of the order; the target to tell, if any. `404
    not_found` for a placement that is not the source's."""
    row = db.execute(
        f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s AND source_id = %s FOR UPDATE", (ident, source)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    found = _placement(row)
    if found.state in FINAL or found.cancel is not None:
        return found.answer(), None
    if found.state == "placed":
        db.execute(
            "UPDATE hub.ci_placement SET cancel = %s, state = 'ended', reason = %s, ended_at = %s WHERE id = %s",
            (reason, CANCELLED, now, ident),
        )
    else:
        db.execute("UPDATE hub.ci_placement SET cancel = %s WHERE id = %s", (reason, ident))
    return _reread(db, ident).answer(), found.target


def report(
    db: Connection, target: UUID, body: Mapping[str, Any], now: datetime, online_seconds: int
) -> tuple[dict[str, Any], list[str]]:
    """The target's report of a check placed on it: `running`, `ended` with the sealed result, or `refused` (its VM was
    refused before it existed: placed anew, module docstring). A report that does not fit the placement's state - a
    late or repeated one, or one of a device the check moved away from - changes nothing; the answer is the state and
    the cancel the target reads, and the devices to tell. `404 not_found` for a check never placed on the caller."""
    ident, state = str(body["id"]), str(body["state"])
    row = db.execute(f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s FOR UPDATE", (ident,)).fetchone()
    if row is None:
        raise HubError("not_found")
    found = _placement(row)
    caller = str(target)
    if found.target != caller and caller not in found.refused:
        raise HubError("not_found")
    told: list[str] = []
    if found.target == caller and found.state in OPEN:
        if state == "running" and found.state == "placed":
            db.execute("UPDATE hub.ci_placement SET state = 'running', started_at = %s WHERE id = %s", (now, ident))
        elif state == "ended":
            db.execute(
                "UPDATE hub.ci_placement SET state = 'ended', result_sealed = %s, ended_at = %s WHERE id = %s",
                (body["result_sealed"], now, ident),
            )
            told.append(found.source)
        elif state == REFUSED and found.state == "placed":
            again = _again(db, found, (*found.refused, caller), REFUSED, now=now, online=online_seconds)
            told.extend([found.source] if again is None else [again])
    current = _reread(db, ident)
    return {"state": current.state, "cancel": current.cancel if current.target == caller else None}, told


def device_orders(db: Connection, device: UUID) -> list[dict[str, Any]]:
    """The open checks placed on the device (`ci_placements` of its desired state): ID, workgroup, key epoch, the
    ticket the order is bound to, cores, state, the controller's cancel and the sealed order - metadata and ciphertext
    only."""
    rows = db.execute(
        "SELECT id::text, wg_id::text, epoch, ticket, cpus, state, cancel, order_sealed FROM hub.ci_placement"
        " WHERE target_id = %s AND state IN ('placed', 'running') ORDER BY placed_at, id",
        (device,),
    ).fetchall()
    return [
        {
            "id": ident,
            "wg_id": wg,
            "epoch": int(epoch),
            "ticket": ticket,
            "cpus": int(cpus),
            "state": state,
            "cancel": cancelled,
            "order_sealed": sealed,
        }
        for ident, wg, epoch, ticket, cpus, state, cancelled, sealed in rows
    ]


def waited_with_room(db: Connection, since: datetime, bound: timedelta = timedelta(seconds=60)) -> int:
    """The acceptance figure of ML-20 after the release: the placements requested since `since` whose current target
    was chosen more than `bound` after the request - a check that waited for a device although one had room (a refused
    or lost target placed anew counts with the time of its new placement). A request without room writes no row: the
    hub answers `no_room` only while no eligible device has room (`place`), so the check that waits then waits for room
    nowhere. Zero after the release is the acceptance."""
    row = db.execute(
        "SELECT count(*) FROM hub.ci_placement WHERE created_at >= %s AND placed_at - created_at > %s",
        (since, bound),
    ).fetchone()
    return 0 if row is None else int(row[0])
