"""The occupancy of a device: the automatic work it runs or has been given (ADR-1452, KONZEPT E-71 as changed on
2026-12-16).

The owner's objective: all work running on Agent is distributed symmetrically across all eligible runners. The hub
therefore counts, for every candidate device at the moment of a placement, its **work units** across every
organization and workgroup (a device serves several of them, ADR-471), read from the database in the placing
transaction (`counts`):

- every session placed on the device in a state that takes a place (`OCCUPYING`: `requested` with a device - a
  session placed and not yet started, the *reserved* work - up to `stopping`; a child is a session like any other);
- each incoming open release on its target until settlement (idle balancing applies its own net adjustment);
- every central image build placed on the device that has not ended (`BUILD_STATES`, its newest row,
  `agent_hub.centralbuilds`);
- every run handed to the device that has not ended (`hub.ci_handover`, `booked` or `running`; none is handed since
  the ADR-631 addendum of 2026-12-12, so this counts only rows of before).

- every placed test run whose VM the device holds while its lease lives (`hub.run_placement` `accepted` or `running`,
  ADR-1776; an attempt nobody reports on any more counts no longer, like an open grant whose lease ran out): the hub
  places a run's VM by itself, so it counts on the device it runs on; until the target accepts it its ticket's open
  grant counts it there (the `hub.work_start` rows above), which the ticket gives back with `accepted`
  (`runplace.store.ACCEPTED`), so the device's one start at a time is free while the workspace streams.
- every CI check the hub placed on the device that has not ended (`hub.ci_placement`, `placed` or `running`, ML-20,
  `agent_hub.ciplace`).
- every work VM the hub placed on the device whose VM it holds while its lease lives (`hub.work_placement` `accepted`
  or `running`, ML-18, `agent_hub.workplace.store`), as a placed test run: until the target accepts it its ticket's
  open grant counts it there, which the ticket gives back with `accepted` (`workplace.store.ACCEPTED`). A stopped one
  counts nothing, and its resume counts from `placed` on (`kept_until` set): its ticket closed at the first start, so no
  grant counts it.
- every VM of a measuring run the hub placed on the device that has not ended (`hub.measuring_job`, `placed`, ADR-2852,
  `agent_hub.measuring.place`).
- only while the switch `central_images` is on (`bind`): every build of an image of the VMs the hub placed on the
  device that has not ended (`hub.vm_image_build`, `placed`, `started` or `built`, ADR-2020 D-2020-8, ML-05,
  `agent_hub.images.store`), read by a statement of its own (`IMAGE_BUILDS`) and added to the counts in Python; off,
  `counts` runs `COUNTS` alone, so no call of the hub runs one statement more.

Work VMs and the CI VMs a session starts itself on the session's device (ADR-059 decision 11) are part of their
session's unit and count through it. The exceptions are the starts the hub places on another device with room: a CI
check (ML-20, spec 16 section 18.1a) counts on its target through `hub.ci_placement`, and a work VM placed while the
switch `work_vm_anywhere` is on (ML-18) through its ticket's grant and then `hub.work_placement` (above), not through
its session.

**Reserved work and herding.** A placement and the write of its device happen in one transaction; `counts` takes the
placement lock first (`LOCK`, `pg_advisory_xact_lock`), so a second placement waits until the first one committed and
then counts it. Requests that arrive together between two heartbeats are therefore counted one after the other and
never all land on the same device (the burst of ADR-819 section 7 is gone).

**Lock order** (V23 of the hub call inventory, ADR-1191, ADR-2964). The placement lock is a lock of its own, so neither
a work start nor the placement of a waiting session waits for a writer of the audit chain, which holds the global audit
lock (`agent_hub.audit.chain.AUDIT_LOCK`) to its commit: in production that lock is held nearly all the time. Every
placement that chooses a device takes this one lock before it counts, so no two of them ever take the same room. Three
kinds of transaction take it:

1. A writer of the audit chain that places work as well - a new session's request, a registration
   (`agent_hub.operations.register`), a move, a central or an image build, a VM of a measuring run. It takes the audit
   lock before the placement lock (`lock`, `try_lock` and `tried` take both in that order) and the rows of the task and
   the session (`agent_hub.sessions.taskstate`) where its own area names, and the access lock
   (`agent_hub.models.access.ACCESS_LOCK`) last. It may wait for the placement lock while it holds the audit lock and
   rows. The creation of a task places nothing itself and takes no placement lock: the choice of its program takes the
   access lock right after the audit lock (`agent_hub.agents.choice`).
2. The judgement of a work start (`agent_hub.capacity.starts`), made by its worker after the answer to the request and
   never in a request, inside `agent_hub.audit.chain.without_audit_lock`: it changes no state the chain records, so it
   appends no audit row. Its order is: the placement lock alone (`lock_alone`), then the rows of the task, the session
   and the ticket, each only tried (`SKIP LOCKED`).
3. The placement of a waiting session (`agent_hub.scheduler.reschedule`), inside `without_audit_lock` as well. Its order
   is: the placement lock alone (`lock_alone`), the task row, the session row and the row of the child's
   `subagent.request`, each only tried (`NOWAIT`), then what the placement writes: the access lock, the session's rows,
   the task's attention row. The placement of a CI check (`agent_hub.ciplace.jobs`) is of this kind too: the placement
   lock alone, then its own row, only tried (`SKIP LOCKED`), then what it writes there.

No circle can close between them. The second and the third kind wait for the placement lock while they hold nothing.
While one holds that lock it only tries the rows a writer of the first kind may hold while it waits for the lock, and
every other wait of its transaction (a foreign key's check, the access lock, the attention row) ends after its
`lock_timeout`, far below the time after which PostgreSQL looks for a deadlock (`deadlock_timeout`, 1 s): it gives way,
is rolled back whole and tried again, and the writer goes on. So a transaction that holds the placement lock without the
audit lock never waits for the audit lock, neither itself nor through another transaction for longer than that bound. A
writer of the first kind waits for the placement lock while it holds the audit lock, so only one of them waits there at
a time, for the judgement or placement that runs and those queued before it.

A child bound to its parent's device chooses no room: it is booked there whatever the counts say, so its registration
takes no placement lock (`agent_hub.operations.children.create_child`) and never waits for a judgement. A judgement that
runs meanwhile counts without it, exactly as if it had committed right before the registration; every later one counts
it. A session that resumes on its own device chooses no room and takes no placement lock either.

**A device that is retired meanwhile** (ADR-5845). A retirement (`agent_hub.platform.retire`) locks the device row,
marks it `removed` and takes the audit lock right before its commit; it takes no placement lock. So:

- a placement under the audit lock reads after that lock whether its candidates are still active (`next_turn`,
  `agent_hub.scheduler.load.refreshed`): no retirement commits before it does, and a later one leaves its sweep a
  session it sees;
- a placement of the second or third kind holds no audit lock, so it holds the row of the chosen device in share mode
  as well: that of a waiting session or a CI check after the decision and before its first write (`hold_device`), the
  judgement of a work start as its last step (`agent_hub.capacity.starts._hold_target`). A retirement that came first is
  seen there, and the work is decided again; one that comes later waits for the commit and then counts the session. A
  CI check, a run or a work VM placed before the retirement leaves the device as it leaves one that stays offline.

The wait for that row is the last kind of wait named above: it ends after the transaction's `lock_timeout`, so a
retirement that holds the row and waits for the audit lock closes no circle with it.

**Completions and changing eligibility** need no bookkeeping of their own: a session that ended (`stopped`, `failed`,
`suspended`) leaves `OCCUPYING`, a build that ended leaves `BUILD_STATES`, and a device that is not eligible is no
candidate; every placement counts anew from the database.

**Weight** (`weights`): devices of different size take work in proportion to their CPU cores (`cpus` of the reported
capacity) - but only when every device of the decision reports them; otherwise every device weighs 1, so a device that
does not report its cores never weighs as much as 36 others. Equal devices weigh the same, so equal work differs by at
most one between them.

**Ties** (`turns`, `turn`): among devices with the same occupancy after the placement (and the same load score) the
hub takes them in turn: the devices of the decision are ranked by their ID, and the rank is moved back by the
decision's round, modulo their number. The round is a counter that only grows, by one per decision (`next_turn`, the
sequence `TURN_SEQUENCE`, read under the placement lock), so the first place among equal devices passes from one
device to the next, also when the fleet comes back to an equal state after its work ended - deterministic for the same
inputs, and no device ID is preferred for good, also not for the unit left over (`round_of`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from typing import Any, cast

import psycopg

from agent_hub.audit.chain import (
    AUDIT_LOCK,
    BRIEF_WAIT,
    AuditHeld,
    is_without_audit_lock,
)
from agent_hub.features import CENTRAL_IMAGES, Switches
from agent_hub.images.states import LIVE as IMAGE_LIVE

Connection = psycopg.Connection[Any]

LOCK = 742180113
"""The transaction lock of every automatic placement (`counts`), a lock of its own (module docstring, "Lock order")."""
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
"""Session states that take a place on their device (the runner's `ACTIVE_SESSION_STATES`; not `suspended`); the one
list, `agent_hub.scheduler.load.OCCUPYING` is this tuple, and the predicate of `session_device_occupying` names the
same states (`tests/platform/hub/scheduler/test_symmetric.py` keeps them equal)."""
BUILD_STATES = ("building", "upload")
"""The states of a central build that runs on its device (`agent_hub.centralbuilds.loop`)."""
HANDED_STATES = ("booked", "running")
"""The states of a handed run that has not ended (`hub.ci_handover`)."""
PLACED_STATES = ("placed", "running")
"""The states of a placed CI check that has not ended (`hub.ci_placement`, ML-20)."""


def _literals(states: Sequence[str]) -> str:
    """The states as an SQL list of literals (`'a', 'b'`): the predicate of a partial index, so a generic plan of the
    prepared statement uses the index as well (a parameter would not match the predicate)."""
    return ", ".join(repr(state) for state in states)


COUNTS = (
    "SELECT u.device_id::text, count(*) FROM ("
    " SELECT s.device_id FROM hub.session s WHERE s.device_id = ANY(%(devices)s::uuid[])"
    f" AND s.state IN ({_literals(OCCUPYING)})"
    " UNION ALL SELECT s.release_target FROM hub.session s WHERE %(incoming)s"
    " AND s.release_target = ANY(%(devices)s::uuid[]) AND s.release_requested_at IS NOT NULL"
    " AND s.release_closed_at IS NULL AND s.state NOT IN ('stopped', 'failed')"
    " UNION ALL SELECT w.target FROM hub.work_start w WHERE w.target = ANY(%(devices)s::uuid[])"
    " AND w.closed_at IS NULL AND w.expires_at > transaction_timestamp()"
    " UNION ALL SELECT p.target FROM hub.run_placement p WHERE p.target = ANY(%(devices)s::uuid[])"
    " AND p.state IN ('accepted', 'running') AND p.expires_at > transaction_timestamp()"
    " UNION ALL SELECT p.target FROM hub.work_placement p WHERE p.target = ANY(%(devices)s::uuid[])"
    " AND (p.state IN ('accepted', 'running') OR p.state = 'placed' AND p.kept_until IS NOT NULL)"
    " AND p.expires_at > transaction_timestamp()"
    " UNION ALL SELECT b.device_id FROM hub.central_build b WHERE b.device_id = ANY(%(devices)s::uuid[])"
    f" AND b.state IN ({_literals(BUILD_STATES)})"
    " AND NOT EXISTS (SELECT 1 FROM hub.central_build n WHERE n.id = b.id AND n.seq > b.seq)"
    " UNION ALL SELECT h.target_id FROM hub.ci_handover h WHERE h.target_id = ANY(%(devices)s::uuid[])"
    f" AND h.state IN ({_literals(HANDED_STATES)})"
    " UNION ALL SELECT p.target_id FROM hub.ci_placement p WHERE p.target_id = ANY(%(devices)s::uuid[])"
    f" AND p.state IN ({_literals(PLACED_STATES)})"
    " UNION ALL SELECT m.device_id FROM hub.measuring_job m WHERE m.device_id = ANY(%(devices)s::uuid[])"
    " AND m.state = 'placed'"
    ") u(device_id) GROUP BY u.device_id"
)
"""The work units of the devices that have any (module docstring), in one read of each table for all devices: the
sessions through `session_device_occupying`, the builds through `central_build_device` (both partial indexes of
migration `20261216220500_central_build_device`, only the rows that count) with the primary key for a newer row of a
build, the handed runs through `ci_handover_target`, the placed CI checks through `ci_placement_target`, the placed
work VMs through `work_placement_target` (the live placements of a target). The volume
test measured the earlier form of one subquery per device and table at 9.4 ms in a placement of 42 devices
(`docs/platform/hub-call-inventory.md`, V7)."""
IMAGE_BUILDS = (
    "SELECT i.device_id::text, count(*) FROM hub.vm_image_build i WHERE i.device_id = ANY(%(devices)s::uuid[])"
    f" AND i.state IN ({_literals(IMAGE_LIVE)}) GROUP BY i.device_id"
)
"""The live image builds of the devices that have any (module docstring), only while the switch `central_images` is
on: an index-only read of the partial index `vm_image_build_device` (migration `20261223114500_vm_images`), whose key
is the device and whose predicate names exactly these states."""
_bound: dict[str, bool] = {"central_images": False}


def bind(switches: Switches) -> None:
    """Keep whether this hub process serves the images of the VMs (the switch `central_images`, ML-05): only then does
    `counts` count their live builds (`IMAGE_BUILDS`). The app binds its switches when it is built
    (`agent_hub.app.create_app`); code that runs without an app counts as a hub with the switch off."""
    _bound["central_images"] = switches.enabled(CENTRAL_IMAGES)


def counting_images() -> bool:
    """Whether this hub process counts the live image builds (`bind`): the work units of `counts` and the disk the
    reservations of `agent_hub.scheduler.diskroom` promise to them."""
    return _bound["central_images"]


class PlacementHeld(Exception):
    """Another transaction held the placement lock for the whole bounded wait of `lock_alone`: the caller rolls the step
    back and tries it again."""


_LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
_BOTH_LOCKS = "SELECT pg_catalog.pg_advisory_xact_lock(%s), pg_catalog.pg_advisory_xact_lock(%s)"
"""Two transaction locks in one round trip, the first one first: a row's columns are computed from left to right."""
_TRY_LOCK = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"


def lock(connection: Connection) -> None:
    """Take the transaction lock of the placements after the global audit lock (module docstring, "Lock order"); a
    second call in the same transaction waits for nothing. Inside `audit.chain.without_audit_lock` the placement lock
    alone, which that transaction holds already (`lock_alone`)."""
    if is_without_audit_lock(connection):
        connection.execute(_LOCK, (LOCK,))
    else:
        connection.execute(_BOTH_LOCKS, (AUDIT_LOCK, LOCK))


def try_lock(connection: Connection) -> bool:
    """`lock` without waiting: the audit lock, then the placement lock, each only tried; False when another transaction
    holds either (one that was free stays with this transaction to its end). Inside `audit.chain.without_audit_lock` the
    placement lock alone."""
    keys = (LOCK,) if is_without_audit_lock(connection) else (AUDIT_LOCK, LOCK)
    return all(cast(tuple[bool], connection.execute(_TRY_LOCK, (key,)).fetchone())[0] for key in keys)


def tried(connection: Connection) -> None:
    """`try_lock` for a job's step, `AuditHeld` when another transaction holds either lock: the step is rolled back and
    tried again as for the audit lock (`agent_hub.capacity.steps`)."""
    if not try_lock(connection):
        raise AuditHeld


TRY_WAIT_MS = 50
"""The longest wait for a lock in a transaction that places without the audit lock - the placement lock itself in
`lock_alone`, any other lock after `try_alone`: the hub's usual bound of a lock wait
(`agent_hub.autofix.store.LOCK_WAIT_MS`), so a request keeps its own maximum (ADR-1191). A wait ends later than
its bound when the server wakes up late: with 80 ms (`audit.chain.BRIEF_WAIT_MS`) `lock_alone` took up to 91.4 ms."""
_TRY_ALONE = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s), pg_catalog.set_config('lock_timeout', %s, true)"


def try_alone(connection: Connection) -> bool:
    """The first statement of a work start's judgement (`agent_hub.capacity.starts.judge_start`; module docstring,
    "Lock order", point 2): take the placement lock without the audit lock and without waiting - its worker holds it
    already (`lock_alone`) -, False when another transaction holds it, and bound every later lock wait of the
    transaction to `TRY_WAIT_MS`. Inside a savepoint whose rollback takes both back."""
    return cast(tuple[bool, str], connection.execute(_TRY_ALONE, (LOCK, f"{TRY_WAIT_MS}ms")).fetchone())[0]


def lock_alone(connection: Connection) -> None:
    """The first statements of a transaction that places without the audit lock (module docstring, "Lock order", point
    2): bound every lock wait of the transaction to `TRY_WAIT_MS`, then take the placement lock, waiting in its queue;
    `PlacementHeld` when another transaction holds it for that long."""
    connection.execute(BRIEF_WAIT, (f"{TRY_WAIT_MS}ms",))
    try:
        connection.execute(_LOCK, (LOCK,))
    except psycopg.errors.LockNotAvailable as held:
        raise PlacementHeld from held


def counts(
    connection: Connection, device_ids: Sequence[str], *, locked: bool = True, incoming: bool = True
) -> dict[str, int]:
    """The work units of each device (module docstring), after the placement lock unless `locked` is false (a read
    that places nothing); the live image builds only while the switch `central_images` is on (`bind`)."""
    if not device_ids:
        return {}
    if locked:
        lock(connection)
    params = {"devices": list(device_ids), "incoming": incoming}
    # both go out before the first answer is read: in a pipeline (`agent_hub.operations.register`) one wait for the two
    counted = connection.execute(COUNTS, params)
    builds = connection.execute(IMAGE_BUILDS, {"devices": params["devices"]}) if _bound["central_images"] else None
    found = {str(row[0]): int(row[1]) for row in counted.fetchall()}
    if builds is not None:
        for row in builds.fetchall():
            found[str(row[0])] = found.get(str(row[0]), 0) + int(row[1])
    return {str(device): found.get(str(device), 0) for device in device_ids}


def cores(capacity: object) -> int:
    """The CPU cores a device reports (`cpus` of its stored capacity); 0 when it reports none or the capacity is
    malformed."""
    if not isinstance(capacity, Mapping):
        return 0
    value = capacity.get("cpus")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 0
    return value


def weights(reported: Mapping[str, int]) -> dict[str, int]:
    """The weight of every device of one decision (module docstring): its cores when every device reports them, else
    1 for each."""
    if reported and all(value > 0 for value in reported.values()):
        return dict(reported)
    return dict.fromkeys(reported, 1)


def after(occupancy: int, weight: int) -> Fraction:
    """The share of the device once it takes the work: its work units plus the new one, per weight. The smallest
    share takes the work, so equal devices stay within one unit of each other."""
    return Fraction(occupancy + 1, max(weight, 1))


def turns(device_ids: Iterable[str]) -> dict[str, int]:
    """The rank of every device of one decision among the decision's device IDs, from 0 (module docstring); `turn`
    moves it by the round into the tie key."""
    ordered = sorted(set(device_ids))
    return {device: index for index, device in enumerate(ordered)}


TURN_SEQUENCE = "hub.placement_turn"
"""The counter of the decisions (migration `20261217120940_placement_turn`): it only grows, by one per decision
that reads it (`next_turn`), so an equal state that comes back - all work ended - gets the next turn, not the same."""


_TURN = (
    f"SELECT nextval('{TURN_SEQUENCE}'),"
    " ARRAY(SELECT d.id::text FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND d.state <> 'active')"
)


def next_turn(connection: Connection, device_ids: Sequence[str]) -> tuple[int, frozenset[str]]:
    """The decision's round (module docstring, "Ties"): the next value of `TURN_SEQUENCE`, and the devices of the
    decision that are no longer active ("A device that is retired meanwhile"). Read once per decision, under the
    placement lock (`agent_hub.scheduler.load.refreshed`)."""
    row = connection.execute(_TURN, (list(device_ids),)).fetchone()
    return (-1, frozenset()) if row is None else (int(row[0]), frozenset(row[1]))


class DeviceGone(Exception):
    """The chosen device is no longer active (`hold_device`): the caller rolls the step back and decides again."""


_HOLD_DEVICE = "SELECT 1 FROM hub.device WHERE id = %s AND state = 'active' FOR SHARE"


def hold_device(connection: Connection, device_id: str) -> None:
    """Hold the chosen device as active to the commit of the placement (module docstring, "A device that is retired
    meanwhile"); `DeviceGone` when it is not. Waits at most the `lock_timeout` of the transaction
    (`psycopg.errors.LockNotAvailable`), so only in one that set it (`lock_alone`, `audit.chain.brief_audit_lock`)."""
    if connection.execute(_HOLD_DEVICE, (device_id,)).fetchone() is None:
        raise DeviceGone


def round_of(units: Iterable[int], turns: Iterable[int]) -> int:
    """The round of one decision as `turn` takes it: the counter its candidates carry (`Candidate.turn`, the same for
    all of them, from 0), or - for candidates of no database decision, which carry -1 - the sum of their units moved
    by its cycle (the sum divided by the number of devices), so the unit left over in a burst falls on another device
    each cycle. The counter needs no cycle: it grows by one per decision, whatever the units do."""
    found = max(turns, default=-1)
    if found >= 0:
        return found
    listed = list(units)
    total = sum(listed)
    return total + (total // len(listed) if listed else 0)


def turn(ranks: Mapping[str, int], round_: int, device_id: str) -> int:
    """The tie key of `device_id` (`turns`): `(rank - round) mod n` with the round of `round_of`, so equal devices come
    one after another and no device ID is preferred for good."""
    return (ranks[device_id] - round_) % len(ranks)


def text(rows: Iterable[tuple[str, int, int]]) -> str:
    """`occupied=<device>:<units>/<weight>,...` of the placement log, in the order of the decision (`-` for none)."""
    return f"occupied={','.join(f'{device}:{units}/{weight}' for device, units, weight in rows) or '-'}"
