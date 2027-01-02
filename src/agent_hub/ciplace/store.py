"""The placement of a CI check on any eligible device with room (ML-20 of docs/platform/runner-host-inventory.md,
ADR-2020 D-2020-14, ADR-1774 V6; the table `hub.ci_placement`, migration `20261222190103_ci_placement`).

The owner's decision of 2026-12-22 (E-78 point 6): it must not matter on which device a VM runs. A CI check whose
controller's device has no room for its VM is therefore not bound to that device any more: the device's CI area asks
the hub, and the hub hands the check to an eligible device of the pull request's workgroup that has room now.

**The hub's own checks** (`agent_hub.cicontrol`, ADR-1316 P11b): the hub's CI controller puts the runs of its own queue
into the same table (`check_id`, no source device and nothing sealed). They are placed by the rules below on a device
that announced `HUB_FEATURE`, whatever the switch says, by `priority` and then by age. One without room stays
`requested`, also after every device refused it or its target was lost before the claim, and holds back the later ones
of the queue for `HOLDS_FOR`, so a smaller check never takes the room it waits for. Its target reports a plain `result`:
the state, the reason, times and counts, never a line of the output.

**Why one of them waits** (`waits`, migration `20261231140000_ci_placement_waits`): the job keeps it with the row, and
its check run says it without the devices, since it is public (`agent_hub.cicontrol.texts`); the CI tab of its task
shows them to the readers of the workgroup (`agent_hub.cicontrol.waits`). `room`: every device was judged and none may
take it, with the first point each one fails on (`Judged.short`). `queue`: it stands behind an earlier check and was not
judged. `busy`: no step of the job got its locks (the placement lock, or a row another
transaction holds), so no judgement of the devices was kept either. Null: no round kept a reason yet. Only `room` says
anything about the devices. A placement keeps a `room` judgement with its time and drops the others: a device that
refuses the check again and again would otherwise change the words of its check run with every turn.

**Who may ask** (`_owned`): the controller's device for a session of a workgroup it is assigned to whose pull request a
session registered (`hub.pr_link`) - the same condition under which the hub admits the CI VM of that session on a
device (`agent_hub.capacity.starts._owner`, kind `ci`), so the target the hub chooses is admitted there as well.

**Eligible** (`eligible`): the devices of the session's workgroup (`agent_hub.scheduler.load.candidates`) that are
online, assigned to the workgroup itself (not only through the organization), meet the minimum runner version, are not
closed for the workgroup after a refusal, the organization's credit is not used up, announced `FEATURE`, whose class
offers the check's cores, did not refuse this check's VM before (`refused`), and that have room for it. The room is the
room the central builds are judged by as well (`agent_hub.capacity.single.short`, ADR-2928): the CPU, the RAM and the
disk of the check's own VM, by what the device measured less what the hub promised since, after the checks placed there
whose VM the device's capacity sample cannot show yet - every `placed` one, and every `running` one claimed after the
sample (`SAMPLED_SQL`): the target claims a check before its VM exists (below, "The claim"), so the sample shows that
VM only from the device's next report after the claim, and until then the claim keeps its room (Review 1 pass 4,
defect 1). The caller's own device is one candidate like every other: no device is preferred. On a device whose room the
hub keeps for the guaranteed share of the measuring runs (`agent_hub.measuring.share`) the check also has to leave that
room free, until it has waited for `share.WAITED`.

**Since when a check waits**: one of the hub's own queue since its request. One of a device's controller waits there,
and the controller asks `room` again and again and hands the check over only after a yes, so its request is always new.
The hub therefore keeps since when `room` has had none (`hub.ci_wait_since`, migration
`20270102124500_ci_wait_since`), one time per controller's device, workgroup and size: it begins with the first no and
stands while the question before is younger than `WAIT_LEASE`. `room` and `decide` both go by it (`_waited_since`). A
placement ends it (`_waited`), unless a further check of the same controller, workgroup and size is handed over already;
a request that ends without a device leaves it. The question names no check, so of several that wait alike at one
controller one passes after that time, and the wait of the next one begins anew.

**Order** (ADR-1452): the smallest occupancy once it takes the check (the placed checks count, `occupancy.counts`),
then the lowest load score - or, while every device with room has a stored free figure, the highest figure (ADR-2020
D-2020-15, ML-22, owner decision E-71: one free figure, the disk included, that placement goes by; `core.free_ordered`,
`core.free_key`, as `agent_hub.operations.placement` and `agent_hub.centralbuilds.store.device_for` order) -, then the
turn of the round - the order of every automatic placement of the hub. `load.candidates` gives the figure only while
the switch `placement_free_figure` is on; off, or while one device with room has no figure, the order is the score's,
as before ML-22. The order is made in memory over the candidates already read: no statement of its own.

**Lifecycle** (`state`): `requested` (stored by `place`, not placed yet), `placed` (listed to the target in its desired
state, `device_orders`), `running` (the target claimed it), `ended` (the target reported the result) or `gone`.

**The claim** (Review 1 pass 3, defect 1): the target reports `running` before it obtains the VM, and obtains the VM and
starts the command only once the hub acknowledged the claim (`report` answers `claimed`: the row is `running` on the
caller). A claim of a row that is no longer placed on the caller is refused (`claimed` false), and the target starts
nothing; so is one of a check of the hub's own queue that has the link of its head without that of its merge base, as
only a hub from before the merge base left it (`cicontrol.store.replace_former`). So a `placed` row never ran
anywhere - which is what lets the job place it anew and the source run it itself after `lost` - and a `running` row may
have run: the job never places it anew or ends it `lost`, only `vm_lost` after `RUNNING_LOST`, and a
restarted target ends a listed `running` row it does not know without a VM.

Every decision is the job's (`decide`, the job `ciplace.place`, `agent_hub.ciplace.jobs`), never a request's. Three
ends of a check of the hub's own queue come from its controller instead: the head is over (`cicontrol.store.end_head`),
GitHub gave no download link in time (`cicontrol.store.give_up_link`, `gone` with `transfer_failed`), or the merge base
of the head is read again before the device claimed the check (`cicontrol.store._renew_base`). The job's are:

- a `requested` check is placed on the first eligible device (`placed`), or `gone` with `no_room` when none has room
  (with `refused` when devices refused it before);
- the target refused the VM before it existed (`report` `refused`, ADR-1774 section 1.4, also after its claim): the row
  is `requested` again with the target among `refused`, and the job places it on the next eligible device - unless the
  controller cancelled it meanwhile: then it ends `ended` with `cancelled` at once and its source is told, and a
  `requested` row that carries a cancel is never placed, the job ends it so (Review 1 pass 4, defect 2);
- the target of a `placed` check has been offline for `PLACED_LOST` (counted from its `disconnected_at`, or its last
  heartbeat when that is stale, never from the placement's age): the job places it anew the same way, else `gone` with
  `lost`; it was never claimed, so nothing ran there and nothing runs twice;
- the target of a `running` check has been offline for `RUNNING_LOST` (the CI area's own bound of a silent VM, spec 16
  section 18.1 step 5, counted the same way and never before the claim): `gone` with `vm_lost` - a check that may have
  run is never started again by itself (D-14).

- a `requested` check the job could not place within `UNPLACED_AFTER` (counted from the request, or from its last
  placement for one a target refused) because another transaction held the placement lock for every try of its steps
  ends `gone` with `unplaced` (E-76, Review 2 defect 1: the bound is the hub's, the device keeps no deadline of its
  own); ending it takes no placement lock, so a held lock never keeps a request waiting longer.

**The switch** (`ci_check_anywhere`, Review 2 defect 3): only a new placement needs it - the routes `room` and `place`
and the job's placing. While it is off the job still runs over the open rows (`decide` with `place` false): every
`requested` row ends `gone` with `unplaced` at once, so its source runs the check itself; a `placed` row whose target
is lost ends `gone` `lost` instead of being placed anew; a `running` one ends `vm_lost` as before. `poll`, `cancel`,
`report` and the targets' `ci_placements` stay served whatever the switch, so a placed or running check finishes and
is reported and its occupancy ends with it.

The job selects only the rows past their bound (`due`), so rows within their bound never hold back one past it.

The job locks each row it decides (`FOR UPDATE SKIP LOCKED`) and reads it again under that lock, and every report and
cancel locks the row too: a report of the target that came in between is never overwritten, and a row a request holds
is left to the next round.

A `gone` check that never ran (`no_room`, `refused`, `lost`, `unplaced`) goes back to its controller's device, which
runs it there as before, only on that answer of the hub (`agent_runner.ci.placed`); one that ran ends `error`. The
controller cancels with `cancel`: a check that has not started (`requested` or `placed`) ends `ended` at once, a running
one is cancelled by its target, which reports the end. A source that lost the answer to its request settles the ticket
with `withdraw`, whatever the switch says: a check no device claimed ends, a claimed one goes on and is followed.

**No code at the hub** (E-67, ADR-631 addendum of 2026-12-12): the order is sealed under the workgroup key by the source
and opened by the target only (04-crypto.md section 4.11e); it names the head and a short-lived download link of the
head's archive at GitHub, from which the target fetches the code itself. The hub stores and serves ciphertext of at most
`ORDER_MAX` and `RESULT_MAX` characters and opens nothing.

**Time** (E-87, ADR-1191, the owner's rule that every request and statement answers within its maximum): no route takes
the placement lock (`occupancy.lock`, after the global audit lock) or waits for either. Every route is a handful of
indexed statements on its own row; `room` decides nothing (`load.refreshed(locked=False)`) and writes only that a check
found no room and since when (`WAIT_LEASE`), two rows no other device writes, and the routes' write log rows do not wait
for the audit lock either (`agent_hub.audit.readwait.CI_PLACEMENT_ROUTES`). The decisions run in the job,
one row per transaction, without the global audit lock (`audit.chain.without_audit_lock`; a decision appends no audit
row): the placement lock first, waiting in its queue for at most `occupancy.TRY_WAIT_MS` (`occupancy.lock_alone`), then
the row, only tried. So the writers of the audit chain never hold up a placement, however many of them wait for their
lock; a mere try of that lock fails as long as one of them waits. While another placement holds the lock longer, the
step is rolled back and tried again within the round's bound, else left to the next round.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.capacity import single
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.errors import HubError
from agent_hub.measuring import share
from agent_hub.scheduler import core, diskroom, load, occupancy
from agent_hub.vm_size import CLASSES, memory_mib, offered_sql

Connection = psycopg.Connection[Any]

FEATURE = "ci.placed_check"
"""Announced by a runner that runs the checks the hub places on it, or refuses one (`agent_runner.ci.placed`)."""
HUB_FEATURE = "ci.hub_check"
"""Announced by a runner that runs the checks of the hub's own queue (`agent_hub.cicontrol`), or refuses one."""
ORDER_MAX = 16384
"""The longest sealed order (the migration's bound): the head, the command and a download link, never code."""
RESULT_MAX = 32768
"""The longest sealed result: the metadata of a CI result and the masked failure tail of at most 8 KiB (ADR-080)."""
LOAD_UNKNOWN_SCORE = 100
"""The load score of a candidate without a stored measurement (the highest), as for the central builds."""
PLACED_LOST = timedelta(seconds=120)
"""A target offline this long holds a `placed` check no longer: it is placed anew (module docstring); counted from the
time the target went offline (`offline_since`), never from the placement's age."""
RUNNING_LOST = timedelta(seconds=900)
"""A target offline this long holds a `running` check no longer: it ends `gone` with `vm_lost` (module docstring);
counted from the time the target went offline (`offline_since`)."""
POLL_MAX = 50
"""The most placements one poll of a source names."""
DUE_MAX = 20
"""The most rows one round of the job decides (`due`): each takes the placement lock and reads the candidates."""
OPEN = ("placed", "running")
"""The states of a placement on a target (its desired state, its occupancy)."""
FINAL = ("ended", "gone")
REQUESTED = "requested"
REFUSED, LOST, VM_LOST, NO_ROOM, CANCELLED = "refused", "lost", "vm_lost", "no_room", "cancelled"
UNPLACED = "unplaced"
"""The reason of a request the job did not place: not within `UNPLACED_AFTER`, or the switch is off (`decide`)."""
UNSEALED = "unsealed"
"""The reason of a placement its target reported `gone` (`report`): the target could not seal its result (it holds the
workgroup key of the order's epoch no longer); the source ends the check `error` with it (Review 2 pass 2, defect 1)."""
WITHDRAWN = "-"
"""The sealed order of a row `withdraw` stores for a ticket no request came for: it opens nowhere, and no device reads
it."""
UNPLACED_AFTER = timedelta(seconds=30)
"""How long a request may stay `requested` while the job cannot take the placement lock before it ends `gone`
`unplaced` and its source runs it (module docstring, "Lifecycle"): fifteen rounds of the job."""
WAIT_LEASE = timedelta(seconds=60)
"""How long a check counts as waiting after `room` found no device for it (`hub.ci_wait`, one row per source, workgroup
and size). Its controller keeps it queued and asks again every few seconds, so a check that no longer waits stops
holding devices by itself. The measuring runs read it: beyond their guaranteed share they get no VM on a device such a
check could take (`agent_hub.measuring.precedence`, ADR-2852)."""
SAMPLED_SQL = diskroom.SAMPLED_SQL
"""The time of the capacity sample of a device `d` (module docstring, "Eligible"), by which the disk reservations end as
well. A check claimed after it is not in the sample yet."""
COLUMNS = (
    "id::text, source_id::text, session_id::text, wg_id::text, epoch, cpus, target_id::text, refused::text[], state,"
    " reason, cancel, result_sealed, created_at, placed_at, started_at, check_id::text, waits"
)
HOLDS_FOR = timedelta(minutes=15)
"""How long a check of the hub's own queue that finds no room holds back the later ones (module docstring, "The hub's
own checks"); a check no device can take must not stop the others for good."""
ROOM, QUEUE, BUSY = "room", "queue", "busy"
"""Why a check of the hub's own queue waits (module docstring, "Why one of them waits")."""
OFFLINE, PAUSED, OUTSIDE, ORGANIZATION, VERSION, CREDIT, DECLINED, NO_FEATURE = (
    "offline",
    "paused",
    "outside",
    "organization",
    "version",
    "credit",
    "refused",
    "feature",
)
"""Why a device may not take a check now (`Judged.short`, `_named`), beside what its room lacks (`single.short`):
`size`, `cpu`, `memory` or `disk`."""
JUDGED_EVERY = timedelta(minutes=1)
"""How often at most the time of the newest judgement is written into `waits` while nothing else in it changed."""
TOLD_EVERY = timedelta(minutes=10)
"""How often at most the devices of `waits` and their time change while the check still waits for room: the check run
names that time, so each change is a write to GitHub, and those of the whole hub share one budget
(`agent_hub.prflow.live`, "Pace")."""
KNOWN_FOR = timedelta(minutes=2)
"""How long the judgement of a check stands while the job gets no lock for it (`BUSY`)."""


@dataclass(frozen=True)
class Placement:
    """One row of `hub.ci_placement` as the routes need it."""

    id: str
    source: str | None
    """The controller's device that asked; None for a check of the hub's own queue."""
    session: str
    wg: str
    epoch: int | None
    cpus: int
    target: str | None
    refused: tuple[str, ...]
    state: str
    reason: str | None
    cancel: str | None
    result_sealed: str | None
    created_at: datetime
    placed_at: datetime | None
    started_at: datetime | None
    check: str | None = None
    """The run of the hub's own queue (`hub.ci_check`); None for a check a device's controller handed over."""
    waits: Mapping[str, Any] | None = None
    """Why it waits (module docstring, "Why one of them waits")."""

    @property
    def told(self) -> list[str]:
        """The device to tell of the end: the source, if there is one (the hub's own job reads the row itself)."""
        return [] if self.source is None else [self.source]

    def answer(self) -> dict[str, Any]:
        """What the source reads: the state, the reason of a `gone` check, the target (null while `requested`) and the
        sealed result."""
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
        None if row[1] is None else str(row[1]),
        str(row[2]),
        str(row[3]),
        None if row[4] is None else int(row[4]),
        int(row[5]),
        None if row[6] is None else str(row[6]),
        tuple(str(item) for item in row[7] or ()),
        str(row[8]),
        row[9],
        row[10],
        row[11],
        row[12],
        row[13],
        row[14],
        row[15],
        row[16],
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


@dataclass(frozen=True)
class Judged:
    """The devices of a workgroup for one check: those that may take it now, and what the others fail on."""

    devices: list[tuple[str, str]]
    """The eligible devices with room in the order of the placement, each with its class."""
    short: dict[str, str]
    """Every other candidate, by ID, with the first point it fails on (`OFFLINE` and the others beside it, else what
    its room lacks); `_named` adds the devices that are no candidate."""


def _barred(item: Any, left_out: Collection[str]) -> str:
    """The first point the candidate fails on before its room is asked, empty when it passes all of them."""
    points = (
        (not item.online, OFFLINE),
        (item.org_only, ORGANIZATION),
        (item.below_minimum, VERSION),
        (item.unpaid, CREDIT),
        (item.refused or item.device_id in left_out, DECLINED),
    )
    return next((name for fails, name in points if fails), "")


def eligible(
    db: Connection,
    wg: str,
    cpus: int,
    now: datetime,
    online_seconds: int,
    *,
    refused: Iterable[str] = (),
    locked: bool,
    feature: str = FEATURE,
    since: datetime | None = None,
) -> list[tuple[str, str]]:
    """The devices of `judge` that may take the check."""
    return judge(
        db, wg, cpus, now, online_seconds, refused=refused, locked=locked, feature=feature, since=since
    ).devices


def judge(
    db: Connection,
    wg: str,
    cpus: int,
    now: datetime,
    online_seconds: int,
    *,
    refused: Iterable[str] = (),
    locked: bool,
    feature: str = FEATURE,
    since: datetime | None = None,
) -> Judged:
    """The eligible devices with room for a check of `cpus` cores in the order of the placement (module docstring,
    "Eligible" and "Order"), and why every other one is not among them. `locked`: the caller holds the placement lock
    (a decision). `feature`: what the device must have announced, `HUB_FEATURE` for a check of the hub's own queue.
    `since`: since when the check waits; only until `share.WAITED` after it the check leaves free what the hub keeps
    for the measuring runs (module docstring, "Eligible"), None for one whose wait begins now."""
    left_out = set(refused)
    short: dict[str, str] = {}

    def passed(items: Iterable[Any], fails: Callable[[Any], str]) -> list[Any]:
        """The items without a point they fail on; the point of every other one goes into `short`."""
        kept_ones = []
        for item in items:
            if point := fails(item):
                short[item.device_id] = point
            else:
                kept_ones.append(item)
        return kept_ones

    # the disk reservations are read once, by `load.refreshed` below, which would replace those read here
    every = load.candidates(db, wg, now, online_seconds, reserved_now=False)
    found = passed(every, lambda item: _barred(item, left_out))
    if not found:
        return Judged([], short)
    announced: set[str] = set()
    classes: dict[str, str] = {}
    for device, vm_class, runs, offered in db.execute(
        f"SELECT d.id::text, d.vm_class, %s = ANY(d.features), {offered_sql('d', '%s::integer')} FROM hub.device d"
        " WHERE d.id = ANY(%s::uuid[])",
        (feature, cpus, [item.device_id for item in found]),
    ).fetchall():
        if runs:
            announced.add(str(device))
        if offered:
            classes[str(device)] = str(vm_class)
    found = passed(
        found,
        lambda item: NO_FEATURE if item.device_id not in announced else "" if item.device_id in classes else "size",
    )
    if not found:
        return Judged([], short)
    waiting = {
        str(device): [int(cores) for cores in held]
        for device, held in db.execute(
            # the predicate of `ci_placement_target` named as it stands, so the planner uses that index
            "SELECT p.target_id::text, array_agg(p.cpus) FROM hub.ci_placement p"
            " JOIN hub.device d ON d.id = p.target_id"
            " WHERE p.target_id = ANY(%(ids)s::uuid[]) AND p.state IN ('placed', 'running')"
            f" AND (p.state = 'placed' OR p.started_at > {SAMPLED_SQL}) GROUP BY p.target_id",
            {"ids": [item.device_id for item in found], "skew": diskroom.SKEW.total_seconds()},
        ).fetchall()
    }

    spare = share.kept(db, now, online_seconds, since=since)

    def lacks(item: Any) -> str:
        """What the room of the device lacks, without the figures: `size`, `cpu`, `memory` or `disk`."""
        vm_class, held = classes[item.device_id], waiting.get(item.device_id, ())
        if point := single.short(item, vm_class, cpus, held).partition(" ")[0]:
            return point
        need = sum(memory_mib(cores, vm_class) for cores in (cpus, *held))
        return share.lacks(spare, item, cpus, need, held=held)

    ranked = passed(load.refreshed(db, found, locked=locked), lacks)
    # ML-22 (module docstring, "Order"): the free figure instead of the score while every device with room has one
    by_free = core.free_ordered(ranked)
    weights = occupancy.weights({item.device_id: item.cores for item in ranked})
    round_ = occupancy.round_of((item.occupancy for item in ranked), (item.turn for item in ranked))
    turns = occupancy.turns(item.device_id for item in ranked)

    def key(item: Any) -> tuple[Any, ...]:
        return (
            occupancy.after(item.occupancy, weights[item.device_id]),
            core.free_key(item, LOAD_UNKNOWN_SCORE if item.load is None else item.load.score, by_free=by_free),
            occupancy.turn(turns, round_, item.device_id),
        )

    ranked.sort(key=key)
    return Judged([(item.device_id, classes[item.device_id]) for item in ranked], short)


def _waited_since(db: Connection, source: UUID | str, wg: str, cpus: int, at: datetime) -> datetime | None:
    """Since when a check of `cpus` cores has waited at the controller of `source` for room in the workgroup, asked `at`
    (module docstring, "Since when a check waits"); None while none does. One read of the primary key."""
    row = db.execute(
        "SELECT since FROM hub.ci_wait_since WHERE source_id = %s AND wg_id = %s AND cpus = %s AND asked_at > %s",
        (source, wg, cpus, at - WAIT_LEASE),
    ).fetchone()
    return None if row is None else row[0]


def _began(db: Connection, found: Placement) -> datetime:
    """When the check `found` began to wait: with its request, or before it at the controller that handed it over. The
    hub's own check has no controller."""
    if found.source is None:
        return found.created_at
    since = _waited_since(db, found.source, found.wg, found.cpus, found.created_at)
    return found.created_at if since is None else min(found.created_at, since)


def _waited(db: Connection, found: Placement) -> None:
    """The check `found` of a controller has its device, so the wait of its kind is over, unless a further check of the
    same controller, workgroup and size is handed over already: that one waited as long. The newest question may hold
    the row for a moment: the caller's lock timeout bounds the wait for it (`occupancy.lock_alone`). Nothing for the
    hub's own check, which has no controller."""
    if found.source is None:
        return
    db.execute(
        "UPDATE hub.ci_wait_since w SET since = NULL WHERE w.source_id = %(source)s AND w.wg_id = %(wg)s"
        " AND w.cpus = %(cpus)s AND w.since IS NOT NULL"
        # the predicate of `ci_placement_open` named as it stands, so the planner uses that index
        " AND NOT EXISTS (SELECT 1 FROM hub.ci_placement p WHERE p.state IN ('requested', 'placed', 'running')"
        " AND p.state = 'requested' AND p.source_id = w.source_id AND p.wg_id = w.wg_id AND p.cpus = w.cpus)",
        {"source": found.source, "wg": found.wg, "cpus": found.cpus},
    )


def room(
    db: Connection, source: UUID, session: str, cpus: int, *, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """Whether a device of the session's workgroup has room for a check of `cpus` cores now: `{room}`. Decides nothing
    (module docstring, "Time"); a check without room anywhere is kept as waiting (`WAIT_LEASE`), with the time its wait
    began (module docstring, "Since when a check waits")."""
    wg, _task = _owned(db, source, session)
    since = _waited_since(db, source, wg, cpus, now)
    found = bool(eligible(db, wg, cpus, now, online_seconds, locked=False, since=since))
    if not found:
        db.execute(
            "INSERT INTO hub.ci_wait (source_id, wg_id, cpus, asked_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (source_id, wg_id, cpus) DO UPDATE SET asked_at = EXCLUDED.asked_at",
            (source, wg, cpus, now),
        )
        db.execute(
            "INSERT INTO hub.ci_wait_since AS w (source_id, wg_id, cpus, since, asked_at)"
            " VALUES (%(source)s, %(wg)s, %(cpus)s, %(now)s, %(now)s) ON CONFLICT (source_id, wg_id, cpus) DO UPDATE"
            " SET since = CASE WHEN w.asked_at > %(lease)s THEN coalesce(w.since, EXCLUDED.since)"
            " ELSE EXCLUDED.since END, asked_at = EXCLUDED.asked_at",
            {"source": source, "wg": wg, "cpus": cpus, "now": now, "lease": now - WAIT_LEASE},
        )
    elif since is not None:  # the wait goes on until the check has its device
        db.execute(
            "UPDATE hub.ci_wait_since SET asked_at = %s WHERE source_id = %s AND wg_id = %s AND cpus = %s",
            (now, source, wg, cpus),
        )
    return {"room": found}


def _memory(vm_class: str, cpus: int) -> int:
    return memory_mib(cpus, vm_class if vm_class in CLASSES else next(iter(CLASSES)))


def place(db: Connection, source: UUID, body: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Store the request of the check `body` names (`session_id`, `ticket`, `cpus`, `epoch`, `order_sealed`) as a row
    `requested` and answer it; the job places it (`decide`), outside the request (module docstring, "Time"). A repeated
    request of the same ticket answers its row as it stands and writes nothing (one row per source and ticket, also for
    two requests at the same moment: `ON CONFLICT DO NOTHING`)."""
    session, ticket = str(body["session_id"]), str(body["ticket"])
    wg, _task = _owned(db, source, session)
    stored = db.execute(
        "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, order_sealed, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'requested', %s)"
        f" ON CONFLICT (source_id, ticket) DO NOTHING RETURNING {COLUMNS}",
        (str(uuid7()), source, ticket, session, wg, int(body["epoch"]), int(body["cpus"]), body["order_sealed"], now),
    ).fetchone()
    if stored is not None:
        return _placement(stored).answer()
    kept = db.execute(
        f"SELECT {COLUMNS} FROM hub.ci_placement WHERE source_id = %s AND ticket = %s", (source, ticket)
    ).fetchone()
    assert kept is not None  # the insert met the row of this source and ticket, and the hub deletes none
    found = _placement(kept)
    if found.session != session:
        raise HubError("request_invalid")
    return found.answer()


@dataclass(frozen=True)
class Due:
    """One row the job decides this round (`due`): a request, or a placement whose target is offline."""

    id: str
    state: str
    hub: bool = False
    """A check of the hub's own queue, placed whatever the switch says."""
    holds: bool = False
    """Without room it holds back the later checks of the hub's queue (`HOLDS_FOR`)."""


def _requested(db: Connection, now: datetime, places: int) -> list[Due]:
    """The `requested` rows of the next round in the order of the queue, at most `places`. When more wait, half of the
    places are kept for those that waited less than `HOLDS_FOR`, so checks no device can take never fill every round."""

    def read(limit: int, after: datetime | None) -> list[Due]:
        rows = db.execute(
            # the predicate of `ci_placement_open` named as it stands, so a generic plan uses that index as well
            "SELECT id::text, check_id IS NOT NULL, created_at FROM hub.ci_placement"
            " WHERE state IN ('requested', 'placed', 'running') AND state = 'requested'"
            + ("" if after is None else " AND created_at > %(after)s")
            + " ORDER BY priority, created_at, id LIMIT %(limit)s",
            {"limit": limit, "after": after},
        ).fetchall()
        return [
            Due(str(ident), REQUESTED, hub, hub and created_at > now - HOLDS_FOR) for ident, hub, created_at in rows
        ]

    found = read(places, None)
    if len(found) < places:
        return found
    fresh = read(places // 2, now - HOLDS_FOR)
    rest = [item for item in found if item not in fresh][: places - len(fresh)]
    # `found` is the front of the queue, so what only `fresh` holds stands behind all of it
    return [
        *(item for item in found if item in fresh or item in rest),
        *(item for item in fresh if item not in found),
    ]


def due(db: Connection, now: datetime, online_seconds: int) -> list[Due]:
    """The rows the next round of the job decides, at most `DUE_MAX`: the `requested` rows (`_requested`), then the
    `placed` and `running` ones whose target is offline and whose bound has passed. These have their places first, since
    a check of the hub's own queue may stay `requested` for long. The bound is `PLACED_LOST` for a placed one and
    `RUNNING_LOST` for a running one, counted as `_lost` counts: from `offline_since`, never before the placement or
    the claim. A row still within its bound is never selected, so it never holds the place of a row past its bound
    (Review 1 pass 3, defect 2); `_lost` checks the bound again under the row's lock (`decide`). Indexed reads
    (`ci_placement_open`, `ci_placement_target` and the primary key of `hub.device_presence`), never the ended rows."""
    cut = now - timedelta(seconds=online_seconds)
    # since when the target is offline, as `offline_since` and `_lost` count it: its disconnect, else its stale last
    # heartbeat (`cut` without one), the placement's own time without a presence row; never before the placement
    since = (
        "GREATEST(p.placed_at, CASE WHEN d.device_id IS NULL THEN p.placed_at"
        " ELSE COALESCE(d.disconnected_at, d.last_heartbeat_at, %(cut)s) END)"
    )
    offline = db.execute(
        "SELECT p.id::text, p.state, p.check_id IS NOT NULL FROM hub.ci_placement p"
        " LEFT JOIN hub.device_presence d ON d.device_id = p.target_id"
        " WHERE p.state IN ('placed', 'running')"
        " AND (d.device_id IS NULL OR d.disconnected_at IS NOT NULL OR d.last_heartbeat_at IS NULL"
        " OR d.last_heartbeat_at <= %(cut)s)"
        f" AND ((p.state = 'placed' AND {since} <= %(placed)s)"
        f" OR (p.state = 'running' AND GREATEST({since}, p.started_at) <= %(running)s))"
        " ORDER BY p.placed_at, p.id LIMIT %(left)s",
        {"cut": cut, "placed": now - PLACED_LOST, "running": now - RUNNING_LOST, "left": DUE_MAX},
    ).fetchall()
    lost = [Due(str(ident), str(state), hub) for ident, state, hub in offline]
    return [*_requested(db, now, DUE_MAX - len(lost)), *lost]


def _lost(db: Connection, found: Placement, now: datetime, online_seconds: int) -> tuple[tuple[str, ...], str] | None:
    """For a placement (`placed` or `running`, its row locked): a `running` one whose target has been offline for
    `RUNNING_LOST` is ended `gone` `vm_lost` here; a `placed` one whose target has been offline for `PLACED_LOST` is to
    be placed anew, leaving out that target - its `refused` and reason `lost` are answered. None when nothing is to be
    placed (the target online, the bound not passed, or the running check ended). The time counts from the target's
    going offline (`offline_since`), never from the placement's age."""
    target, placed_at = found.target, found.placed_at
    assert target is not None  # the table's check of a placement
    assert placed_at is not None
    since = offline_since(db, [target], now, online_seconds)
    if target in since and since[target] is None:
        return None  # online again
    gone_since = max(since.get(target) or placed_at, placed_at)
    if found.state == "running":
        if now - max(gone_since, found.started_at or gone_since) >= RUNNING_LOST:
            db.execute(
                "UPDATE hub.ci_placement SET state = 'gone', reason = %s, ended_at = %s WHERE id = %s",
                (VM_LOST, now, found.id),
            )
        return None
    if now - gone_since < PLACED_LOST:
        return None
    return (*found.refused, target), LOST


@dataclass(frozen=True)
class NoRoom:
    """The answer of `decide` for a check of the hub's own queue no device may take now: it stays `requested`."""

    told: bool
    """Its `waits` changed, so its check run has something new to say."""


def _named(db: Connection, wg: str, short: Mapping[str, str]) -> dict[str, str]:
    """`short` for every device assigned to the workgroup: `PAUSED` for one closed for new work, which the candidates
    count as offline, and `OUTSIDE` for one they leave out, whatever its room is (`load.structural_sql`)."""
    found = dict(short)
    for device, paused in db.execute(
        "SELECT d.id::text, d.placement_paused_at IS NOT NULL"
        + load.ASSIGNED
        + " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL",
        (wg,),
    ).fetchall():
        point = found.setdefault(str(device), OUTSIDE)
        if paused and point == OFFLINE:
            found[str(device)] = PAUSED
    return found


def _no_room(before: Mapping[str, Any] | None, short: Mapping[str, str], now: datetime) -> tuple[dict[str, Any], bool]:
    """The `waits` of a check no device may take, and whether it says something new. The devices change at most every
    `TOLD_EVERY` while the check keeps waiting for room, the time of the judgement at most every `JUDGED_EVERY`."""
    fresh = {"why": ROOM, "devices": dict(short), "since": now.isoformat(), "judged": now.isoformat()}
    if before is None or before.get("why") != ROOM:
        return fresh, True
    if before["devices"] != fresh["devices"] and now - datetime.fromisoformat(before["since"]) >= TOLD_EVERY:
        return fresh, True
    if now - datetime.fromisoformat(before["judged"]) < JUDGED_EVERY:
        return dict(before), False
    return {**before, "judged": now.isoformat()}, False


def unjudged(db: Connection, idents: Sequence[str], why: str, now: datetime) -> list[str]:
    """Keep that the `requested` checks `idents` of the hub's own queue were not judged in this round: `QUEUE` behind an
    earlier one, or `BUSY`. A judgement without room stands before `BUSY` while it was renewed within `KNOWN_FOR`, and
    before `QUEUE` for `TOLD_EVERY`: its words name their time, and a check behind one that a device refuses again and
    again would else change them with every turn. The rows that say something new. A row another transaction holds is
    left to the next round."""
    if not idents:
        return []
    mark, stands = ("judged", KNOWN_FOR) if why == BUSY else ("since", TOLD_EVERY)
    changed = db.execute(
        "UPDATE hub.ci_placement SET waits = %(waits)s WHERE id IN (SELECT p.id FROM hub.ci_placement p"
        " WHERE p.id = ANY(%(ids)s::uuid[]) AND p.state = 'requested' AND p.check_id IS NOT NULL"
        " AND p.waits->>'why' IS DISTINCT FROM %(why)s AND NOT COALESCE(p.waits->>'why' = 'room'"
        " AND (p.waits->>%(mark)s::text)::timestamptz > %(after)s, false) FOR UPDATE SKIP LOCKED) RETURNING id::text",
        {
            "waits": Jsonb({"why": why, "since": now.isoformat()}),
            "ids": list(idents),
            "why": why,
            "mark": mark,
            "after": now - stands,
        },
    ).fetchall()
    return [str(ident) for (ident,) in changed]


def decide(  # noqa: PLR0911 - one answer per state of the row
    db: Connection,
    ident: str,
    now: datetime,
    online_seconds: int,
    *,
    place: bool = True,
    unplaced_after: timedelta = timedelta(0),
) -> list[str] | NoRoom:
    """One step of the job (module docstring, "Lifecycle" and "Time") in the caller's transaction: the row `ident`
    locked without waiting (`FOR UPDATE SKIP LOCKED`: a row a request or another hub process holds is left to the next
    round) and read again under that lock; a `requested` one that carries a cancel `ended` with `cancelled` (its source
    told), any other `requested` one placed or `gone`, a `placed` one whose target has been
    offline for `PLACED_LOST` placed anew or `gone` `lost`, a `running` one whose target has been offline for
    `RUNNING_LOST` `gone` `vm_lost`. With `place` the caller holds the placement lock, taken before the row's
    (`jobs.step`). The devices to tell (`reconcile`).

    `place` false (the switch is off, or the job could not take the placement lock for this row) places nothing and
    needs no placement lock: a `requested` row that waited `unplaced_after` ends `gone` `unplaced` (one that waited
    less stays), a lost `placed` one ends `gone` `lost` (module docstring, "The switch"). `NoRoom` for a check of the
    hub's own queue no device may take: it stays `requested` and keeps why (`waits`)."""
    row = db.execute(
        f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s"
        " AND state IN ('requested', 'placed', 'running') FOR UPDATE SKIP LOCKED",
        (ident,),
    ).fetchone()
    if row is None:
        return []
    found = _placement(row)
    if found.state == REQUESTED and found.cancel is not None:
        # a cancelled request is never placed (Review 1 pass 4, defect 2): it ends at once, as `cancel` ends one
        db.execute(
            "UPDATE hub.ci_placement SET state = 'ended', reason = %s, ended_at = %s WHERE id = %s",
            (CANCELLED, now, ident),
        )
        return found.told
    refused, reason = found.refused, REFUSED if found.refused else NO_ROOM
    if found.state != REQUESTED:
        lost = _lost(db, found, now, online_seconds)
        if lost is None:
            return []
        refused, reason = lost
    elif not place:
        # requested again after a refusal: counted from its last placement, the latest time the row names
        if now - max(found.created_at, found.placed_at or found.created_at) < unplaced_after:
            return []
        reason = UNPLACED
    if not place:
        judged = Judged([], {})  # nothing is placed: no placement lock (module docstring, "The switch")
    else:
        feature = FEATURE if found.check is None else HUB_FEATURE
        judged = judge(
            db,
            found.wg,
            found.cpus,
            now,
            online_seconds,
            refused=refused,
            locked=True,
            feature=feature,
            since=_began(db, found),
        )
    targets = judged.devices
    if not targets and found.check is not None:
        # the hub's own check waits in the queue and says why; the devices that refused it are asked again
        waits, told = _no_room(found.waits, _named(db, found.wg, judged.short), now)
        if found.state != REQUESTED or refused:
            db.execute(
                "UPDATE hub.ci_placement SET state = 'requested', target_id = NULL, refused = '{}', waits = %s"
                " WHERE id = %s",
                (Jsonb(waits), ident),
            )
        elif waits != found.waits:
            db.execute("UPDATE hub.ci_placement SET waits = %s WHERE id = %s", (Jsonb(waits), ident))
        return NoRoom(told)
    if not targets:
        db.execute(
            "UPDATE hub.ci_placement SET state = 'gone', reason = %s, refused = %s::uuid[], ended_at = %s"
            " WHERE id = %s",
            (reason, list(refused), now, ident),
        )
        # an unplaced request: its source is told, it runs the check (module docstring, "Lifecycle")
        return found.told if reason == UNPLACED else [] if found.target is None else [found.target]
    target, vm_class = targets[0]
    db.execute(
        "UPDATE hub.ci_placement SET state = 'placed', target_id = %s, memory_mib = %s, refused = %s::uuid[],"
        " placed_at = %s, waits = CASE WHEN waits->>'why' = 'room' THEN waits END WHERE id = %s",
        (target, _memory(vm_class, found.cpus), list(refused), now, ident),
    )
    _waited(db, found)
    return [target] if found.target is None else [target, found.target]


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


def poll(db: Connection, source: UUID, ids: Sequence[str]) -> list[dict[str, Any]]:
    """The placements `ids` of the source with their states (module docstring, "Lifecycle"): one read by the primary
    key, nothing decided or written - a lost target's check is placed anew or ends by the job (`decide`). An ID that is
    not the source's is left out."""
    return [
        _placement(row).answer()
        for row in db.execute(
            f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = ANY(%s::uuid[]) AND source_id = %s ORDER BY id",
            (list(ids), source),
        ).fetchall()
    ]


def _reread(db: Connection, ident: str) -> Placement:
    row = db.execute(f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s", (ident,)).fetchone()
    assert row is not None  # the row was just read in this transaction, and the hub deletes none
    return _placement(row)


def cancel(db: Connection, source: UUID, ident: str, reason: str, now: datetime) -> tuple[dict[str, Any], str | None]:
    """The controller cancels its check: a `requested` or `placed` one ends at once (nothing ran), a `running` one keeps
    running until its target reports the end, which it cancels at its next read of the order; the target to tell, if
    any. Locks only its own row. `404 not_found` for a placement that is not the source's."""
    row = db.execute(
        f"SELECT {COLUMNS} FROM hub.ci_placement WHERE id = %s AND source_id = %s FOR UPDATE", (ident, source)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    found = _placement(row)
    if found.state in FINAL or found.cancel is not None:
        return found.answer(), None
    if found.state in (REQUESTED, "placed"):
        return _never_ran(db, found, reason, now), found.target
    db.execute("UPDATE hub.ci_placement SET cancel = %s WHERE id = %s", (reason, ident))
    return _reread(db, ident).answer(), found.target


def _never_ran(db: Connection, found: Placement, reason: str, now: datetime) -> dict[str, Any]:
    """End a `requested` or `placed` check, its row locked: no device claimed it, so nothing ran."""
    db.execute(
        "UPDATE hub.ci_placement SET cancel = %s, state = 'ended', reason = %s, ended_at = %s WHERE id = %s",
        (reason, CANCELLED, now, found.id),
    )
    return _reread(db, found.id).answer()


def withdraw(db: Connection, source: UUID, body: Mapping[str, Any], now: datetime) -> tuple[dict[str, Any], str | None]:
    """The source settles the check of a ticket (`session_id`, `ticket`, `cpus`, `reason`) whose placement it does not
    know, since the answer to its request was lost: the row as it stands afterwards, and the target to tell, if any.

    One no device claimed (`requested`, `placed`) ends at once as with `cancel`. One that was claimed, or that ended,
    is left untouched, also without a cancel: it may have run, and its source follows it. For a ticket without a row a
    row is stored that ended already, so a request of it still on its way is answered with that end (`place`) and
    never placed. So an answer `ended` without a result proves that nothing ran and nothing will.

    Locks only the row of the ticket (`UNIQUE (source_id, ticket)`)."""
    session, ticket = str(body["session_id"]), str(body["ticket"])
    read = f"SELECT {COLUMNS} FROM hub.ci_placement WHERE source_id = %s AND ticket = %s FOR UPDATE"
    row = db.execute(read, (source, ticket)).fetchone()
    if row is None:
        wg, _task = _owned(db, source, session)
        named = (str(uuid7()), source, ticket, session, wg, int(body["cpus"]))
        stored = db.execute(
            "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, order_sealed, state,"
            " reason, cancel, created_at, ended_at) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, 'ended', %s, %s, %s, %s)"
            f" ON CONFLICT (source_id, ticket) DO NOTHING RETURNING {COLUMNS}",
            (*named, WITHDRAWN, CANCELLED, body["reason"], now, now),
        ).fetchone()
        if stored is not None:
            return _placement(stored).answer(), None
        row = db.execute(read, (source, ticket)).fetchone()  # the request came in between
    assert row is not None  # the insert met the row of this source and ticket, and the hub deletes none
    found = _placement(row)
    if found.session != session:
        raise HubError("request_invalid")
    if found.state in (REQUESTED, "placed"):
        return _never_ran(db, found, str(body["reason"]), now), found.target
    return found.answer(), None


def report(db: Connection, target: UUID, body: Mapping[str, Any], now: datetime) -> tuple[dict[str, Any], list[str]]:
    """The target's report of a check placed on it: `running` (the claim, module docstring "Lifecycle": made before
    the target obtains the VM), `ended` with the sealed result, `gone` (its result could not be sealed: the row ends
    `gone` with `UNSEALED` and its source is told, which ends the check `error`), or `refused` (its VM was refused
    before it existed, or it holds no key of the order's epoch,
    also after the claim: the row is `requested` again with the caller among `refused`, and the job places it on the
    next device, module docstring; a `refused` check the controller cancelled ends `ended` with `cancelled` instead
    and its source is told). A report that does not fit the placement's state - a late or repeated one, or one of
    a device the check moved away from - changes nothing; the answer is the state, the cancel the target reads and
    `claimed` (the row is `running` on the caller: the target may obtain the VM and start the command, else it starts
    nothing), and the devices to tell. Locks only its own row. `404 not_found` for a check never placed on the
    caller."""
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
            # never by an order from before the merge base, which `cicontrol.store.replace_former` replaces
            db.execute(
                "UPDATE hub.ci_placement p SET state = 'running', started_at = %s WHERE p.id = %s AND NOT EXISTS ("
                "SELECT 1 FROM hub.ci_check c WHERE c.id = p.check_id AND c.url IS NOT NULL AND c.base_url IS NULL)",
                (now, ident),
            )
        elif state == "ended":
            sealed, result = body.get("result_sealed"), body.get("result")
            if (sealed is None) != (found.check is not None):
                raise HubError("request_invalid")  # the plain result is for a check of the hub's own queue alone
            db.execute(
                "UPDATE hub.ci_placement SET state = 'ended', result_sealed = %s, result = %s, ended_at = %s"
                " WHERE id = %s",
                (sealed, None if result is None else Jsonb(result), now, ident),
            )
            told.extend(found.told)
        elif state == "gone":
            # no result can be sealed (Review 2 pass 2, defect 1): the check may have run, so it is never placed anew;
            # it ends here and its source ends it `error` `unsealed` (`agent_runner.ci.area.Area._followed`)
            db.execute(
                "UPDATE hub.ci_placement SET state = 'gone', reason = %s, ended_at = %s WHERE id = %s",
                (UNSEALED, now, ident),
            )
            told.extend(found.told)
        elif state == REFUSED and found.cancel is not None:
            # cancelled after the claim and its VM refused: nothing ran and nothing is to run, so it ends as a cancel of
            # a check that has not started does (`cancel`), and its source is told (Review 1 pass 4, defect 2)
            db.execute(
                "UPDATE hub.ci_placement SET state = 'ended', reason = %s, started_at = NULL, ended_at = %s"
                " WHERE id = %s",
                (CANCELLED, now, ident),
            )
            told.extend(found.told)
        elif state == REFUSED:
            # the VM never existed (ADR-1774 section 1.4), also after the claim: nothing ran, the next device takes it
            db.execute(
                "UPDATE hub.ci_placement SET state = 'requested', target_id = NULL, started_at = NULL,"
                " refused = %s::uuid[] WHERE id = %s",
                ([*found.refused, caller], ident),
            )
    current = _reread(db, ident)
    mine = current.target == caller
    return {
        "state": current.state,
        "cancel": current.cancel if mine else None,
        "claimed": mine and current.state == "running",
    }, told


def orders_read(device: UUID) -> kept.Read:
    """The read of `device_orders`."""
    return kept.Read(
        "SELECT id::text, wg_id::text, epoch, ticket, cpus, state, cancel, order_sealed FROM hub.ci_placement"
        " WHERE target_id = %s AND state IN ('placed', 'running') AND check_id IS NULL ORDER BY placed_at, id",
        (device,),
    )


def device_orders(db: Connection, device: UUID) -> list[dict[str, Any]]:
    """The open checks placed on the device (`ci_placements` of its desired state): ID, workgroup, key epoch, the
    ticket the order is bound to, cores, state, the controller's cancel and the sealed order - metadata and ciphertext
    only."""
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
        for ident, wg, epoch, ticket, cpus, state, cancelled, sealed in kept.rows(db, orders_read(device))
    ]


def waited_with_room(
    db: Connection, since: datetime, bound: timedelta = timedelta(seconds=60), *, now: datetime | None = None
) -> int:
    """The acceptance figure of ML-20 after the release: the placements requested since `since` whose current target
    was chosen more than `bound` after the request - a check that waited for a device although one had room (a refused
    or lost target placed anew counts with the time of its new placement) - and, with `now`, the requests still not
    placed `bound` after they came. A request the job found no room for ends `gone` with `no_room` (`decide`): it waited
    for room nowhere and does not count. Zero after the release is the acceptance."""
    row = db.execute(
        "SELECT count(*) FROM hub.ci_placement WHERE created_at >= %s AND check_id IS NULL"
        " AND (placed_at - created_at > %s"
        " OR (state = 'requested' AND created_at < %s))",
        (since, bound, (now or since) - bound),
    ).fetchone()
    return 0 if row is None else int(row[0])
