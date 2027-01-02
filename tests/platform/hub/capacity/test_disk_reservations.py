"""What the hub granted on a device since it measured its disk (#1855, `agent_hub.scheduler.diskroom.reservations`).

The review of #1855 at 89f8827: no caller passed what the hub had granted since the device's last heartbeat, so a
grant closed before the next heartbeat - its VM not in the measured free space yet - left its disk free on paper, and a
second start could be granted on the same disk. Now every work start granted and every session VM created since the
device's capacity last changed counts once - not after the measurement that holds it (never twice), not beyond
`WINDOW`, and never the ticket judged now (a ticket judged again loses its grant time). Since ADR-2928 each VM counts
with what it takes at its start (`start_mib`) and with its RAM, and a session without a VM for at most `PENDING`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.capacity import starts
from agent_hub.scheduler import diskroom, sessionroom
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start_disk import rollout
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

GIB = 1024
START = diskroom.START_MIB
HOST = diskroom.VM_HOST_MIB
SESSION_RAM = 8 * GIB + HOST
"""The RAM of the session VM of 4 cores of the workgroup on these devices with its host share (ADR-5880)."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


def grant(scene: Moves, session: str, ticket: int, *, gib: int, granted: object, closed: object = None) -> None:
    device = scene.short.id
    now = scene.now()
    scene.desk.execute(
        "INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,"
        " expires_at, retry_at, target, closed_at, granted_at) VALUES (%s, %s, %s, 'work', 1, 2048, %s, %s, %s, %s,"
        " %s, %s, %s)",
        session,
        f"{ticket:016x}",
        device,
        gib * GIB,
        now,
        now + timedelta(minutes=1),
        now,
        device if closed is None and granted is not None else None,
        closed,
        granted,
    )


def reserved(scene: Moves) -> diskroom.Reserved:
    with scene.desk.hub.pool.connection() as connection:
        found = diskroom.reservations(connection, [str(scene.short.id)], scene.now())
    return found[str(scene.short.id)]


def vm_ram(scene: Moves, vm: str) -> int:
    [(ram,)] = scene.desk.rows("SELECT coalesce(memory_mib, 0) FROM hub.vm WHERE id = %s", vm)
    return int(ram)


def test_grants_and_new_session_vms_count_once_until_the_device_measures_them(scene: Moves) -> None:
    now = scene.now()
    measured_at = now - timedelta(seconds=30)
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", measured_at, scene.short.id)
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - timedelta(seconds=10))  # open, granted after the measurement
    grant(scene, session, 2, gib=30, granted=now - timedelta(seconds=5), closed=now)  # closed since
    grant(scene, session, 3, gib=60, granted=measured_at - timedelta(seconds=1), closed=now)  # in the measurement
    grant(scene, session, 4, gib=120, granted=None)  # judged again: its grant is void, it never counts itself
    vm = scene.desk.vm(scene.short, "running")  # a session VM created now with its 20 GiB
    scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)  # the runner named it
    # the VM of 30 GiB and the session VM of 20 GiB are charged with their start, the one of 15 GiB whole
    found = reserved(scene)
    assert (found.work_mib, found.work_memory_mib) == (15 * GIB + START, 2 * (2048 + HOST))
    assert (found.session_mib, found.session_memory_mib) == (START, vm_ram(scene, vm) + HOST)
    assert (found.pending, found.restarts) == ((), ())

    # the next heartbeat measures them: its changed capacity moves `updated_at`, and nothing counts twice
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", now + timedelta(seconds=1), scene.short.id
    )
    assert reserved(scene) == diskroom.Reserved()
    assert vm


def test_a_reservation_ends_with_its_window(scene: Moves) -> None:
    """A device whose capacity did not change for a long time: a grant older than `WINDOW` (its VM never came, or is
    long measured) frees its disk."""
    now = scene.now()
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", now - timedelta(hours=1), scene.short.id)
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - diskroom.WINDOW - timedelta(seconds=1), closed=now)
    grant(scene, session, 2, gib=30, granted=now - diskroom.WINDOW + timedelta(seconds=10), closed=now)
    found = reserved(scene)
    assert (found.work_mib, found.session_mib) == (START, 0)


def test_a_heartbeat_measured_before_a_grant_never_ends_its_reservation(scene: Moves) -> None:
    """Review 2 of #1855: the hub receives a heartbeat after a grant whose disk it was measured without. A device that
    says when it measured (`disk_measured_s`) keeps every grant after that time less `SKEW`; one that does not keeps
    those after the receive time, as before."""
    now = scene.now()
    _task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=now - timedelta(seconds=10), closed=now)
    grant(scene, session, 2, gib=30, granted=now - timedelta(seconds=200), closed=now)  # long in the measurement
    scene.desk.execute("UPDATE hub.device SET updated_at = %s WHERE id = %s", now, scene.short.id)
    assert reserved(scene).work_mib == 0  # an older runner: its receive time ends both
    measured = int((now - timedelta(seconds=40)).timestamp())
    scene.desk.execute(
        "UPDATE hub.device SET capacity = capacity || jsonb_build_object('disk_measured_s', %s::bigint) WHERE id = %s",
        measured,
        scene.short.id,
    )
    assert reserved(scene).work_mib == 15 * GIB


def test_placed_sessions_reserve_their_session_vm_until_the_runner_names_it(scene: Moves) -> None:
    """Review 2 of #1855: a workgroup with sessions placed on the device whose VM the runner has not named yet reserves
    the start and the RAM of its one session VM, however many of its sessions wait and whatever VM of it runs there
    (ADR-2928: every placement counts it, also one of the same workgroup)."""
    scene.desk.vm(scene.short, "running")  # a live VM of the workgroup changes nothing
    scene.desk.execute(
        "UPDATE hub.vm SET created_at = %s WHERE device_id = %s", scene.now() - timedelta(hours=1), scene.short.id
    )
    _task, first = scene.task()
    _task, second = scene.task()
    found = reserved(scene)
    assert found.pending == ((str(scene.desk.wg), START, SESSION_RAM),)
    assert found.container_mib == START
    assert (found.memory_mib, found.unbooked_memory_mib) == (SESSION_RAM, SESSION_RAM)
    vm = scene.desk.vm(scene.short, "running")
    scene.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = ANY(%s)", vm, [first, second])
    assert reserved(scene).pending == ()


def test_a_chosen_first_program_shares_the_new_vm_with_no_choice(scene: Moves, owner: psycopg.Connection[Any]) -> None:
    """ADR-3028: a session whose task pins the first program runs the same program as one without a pin, so both wait
    for one new VM; a session of another program waits for one of its own."""
    chosen, none, other = (scene.task()[0] for _ in range(3))
    now = scene.now()
    with owner.transaction():
        owner.execute("DELETE FROM hub.task_combination WHERE task_id = ANY(%s)", ([chosen, none, other],))
    pin = (
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, %s, %s, 'subscription', %s)"
    )
    one = (str(scene.desk.wg), START, SESSION_RAM)
    scene.desk.execute(pin, chosen, "claude-code", "claude", now)
    assert reserved(scene).pending == (one,)
    scene.desk.execute(pin, other, "codex-app-server", "openai", now)
    assert reserved(scene).pending == (one, one)


def test_a_session_that_hangs_without_a_vm_frees_its_room_after_the_fixed_time(scene: Moves) -> None:
    """ADR-2928: a placed session whose VM never comes holds no room longer than `PENDING_SECONDS`, by its placement
    time (`placed_at`), else the time it was created."""
    now = scene.now()
    _task, session = scene.task()
    for column, other in (("placed_at", "created_at"), ("created_at", None)):
        if other is None:
            scene.desk.execute("UPDATE hub.session SET placed_at = NULL WHERE id = %s", session)
        else:
            scene.desk.execute(f"UPDATE hub.session SET {other} = %s WHERE id = %s", now - timedelta(hours=1), session)
        for age, held in ((diskroom.PENDING_SECONDS - 1, True), (diskroom.PENDING_SECONDS, False)):
            scene.desk.execute(
                f"UPDATE hub.session SET {column} = %s WHERE id = %s", now - timedelta(seconds=age), session
            )
            assert bool(reserved(scene).pending) is held, (column, age)


def test_a_restarted_vm_reserves_its_start_for_the_fixed_time(scene: Moves) -> None:
    """A stopped session VM that a session just placed or resumed names is in no measurement as running: its start and
    its RAM are reserved, for at most `PENDING_SECONDS` from the placement or the session's newest transition."""
    _task, session = scene.task(state="working")
    vm = scene.desk.vm(scene.short, "stopped")
    scene.desk.execute(
        "UPDATE hub.vm SET created_at = %s, disk_gib = 60, memory_mib = 8192 WHERE id = %s",
        scene.now() - timedelta(hours=1),
        vm,
    )
    scene.desk.execute("UPDATE hub.session SET vm_id = %s, placed_at = %s WHERE id = %s", vm, scene.now(), session)
    held = ((vm, START, SESSION_RAM),)
    found = reserved(scene)
    assert (found.restarts, found.container_mib, found.memory_mib) == (held, START, SESSION_RAM)
    scene.desk.hub.clock.advance(diskroom.PENDING_SECONDS + 1)
    assert reserved(scene).restarts == ()
    # resumed now: a transition of the session, whose placement is long ago
    scene.desk.transition(session, "idle")
    scene.desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = %s", session)
    assert reserved(scene).restarts == held


def test_the_pending_session_vm_has_the_size_of_the_device_s_class() -> None:
    assert diskroom._pending(["wg:4:1:0"], "M6", 65536) == (("wg", START, SESSION_RAM),)
    assert diskroom._pending(["b:1:1:1", "a:4:2:0"], "M6", 65536) == (
        ("a", START, SESSION_RAM),
        ("b", 15 * GIB, 2 * GIB + HOST),
    )
    # more sessions of a workgroup and program than one new VM takes at once wait for a second one (ADR-3028)
    full = sessionroom.burst(4, 8 * GIB)
    assert diskroom._pending([f"wg:4:{full}:0"], "M6", 65536) == (("wg", START, SESSION_RAM),)
    assert diskroom._pending([f"wg:4:{full + 1}:0"], "M6", 65536) == (("wg", 2 * START, 2 * SESSION_RAM),)
    assert diskroom._pending(["wg:4:1:1"], None, 65536) == ()  # a device without a class takes no placement
    # only the children's part is booked as well
    assert diskroom._booked(["b:1:1:1", "a:4:2:0"], "M6", 65536) == 2 * GIB + HOST
    assert diskroom._booked(["wg:4:9:1"], "M6", 65536) == SESSION_RAM
    assert diskroom._booked(["wg:4:1:1"], None, 65536) == 0
    assert diskroom.new_vms_mib(1, 4, None, None) == diskroom.CHILD_VM_MIB + HOST  # no class: the size is not known
    assert diskroom._restarts(["vm-0a1b2c3d:20:4096"]) == (("vm-0a1b2c3d", START, 4096 + HOST),)
    assert diskroom._restarts(["vm-0a1b2c3d:15:4096"]) == (("vm-0a1b2c3d", 15 * GIB, 4096 + HOST),)


def test_every_promise_counts_in_both_sums() -> None:
    """The disk of all of them lies in the container; the RAM the bookings hold already is only the work's."""
    found = diskroom.Reserved(
        work_mib=1,
        session_mib=2,
        pending=(("a", 4, 100),),
        booked_memory_mib=60,
        restarts=(("vm", 8, 200),),
        work_memory_mib=400,
        session_memory_mib=800,
        image_memory_mib=1600,
    )
    assert found.container_mib == 15
    assert found.unbooked_memory_mib == 2640
    assert found.memory_mib == 3100


def test_a_placement_reads_the_reservations_again_after_the_placement_lock(scene: Moves) -> None:
    """The candidates of a placement are read before the placement lock; what another transaction promised meanwhile
    - here a work start granted on the device - counts in the decision, because `refreshed` reads the reservations
    again after the lock."""
    from agent_hub.scheduler import load  # noqa: PLC0415 - only this test

    now = scene.now()
    scene.desk.execute(
        "UPDATE hub.device SET updated_at = %s WHERE id = %s", now - timedelta(seconds=30), scene.short.id
    )
    _task, session = scene.task()
    online = scene.context.config.device_online_seconds
    with scene.desk.hub.pool.connection() as connection:
        wg = connection.execute("SELECT wg_id::text FROM hub.session WHERE id = %s", (session,)).fetchone()[0]
        before = {item.device_id: item for item in load.candidates(connection, wg, now, online)}
    device = str(scene.short.id)
    assert before[device].reserved.work_mib == 0
    grant(scene, session, 1, gib=45, granted=now, closed=now)  # committed by another transaction meanwhile
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        after = {item.device_id: item for item in load.refreshed(connection, list(before.values()))}
    assert after[device].reserved.work_mib == START
    assert len(after[device].reserved.pending) == 1  # its own workgroup's placed session counts like every other


HISTORY = 500
"""The deleted VMs of the asked device and the closed tickets, each with a placed run that lives on the other device, in
`test_the_reservations_and_the_rollout_are_read_by_their_indexes`: enough that an index of the rows a statement asks for
is cheaper than one that holds them all."""
_DELETED_VMS = """
INSERT INTO hub.vm (id, device_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), %(asked)s, 'deleted', 'golden-1', 4, 8192, 20, %(now)s, %(now)s
FROM generate_series(1, %(count)s) i
"""
_RUNS_ELSEWHERE = """
WITH w AS (INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at,
    expires_at, retry_at, closed_at)
  SELECT %(session)s, lpad(to_hex(i), 15, '0') || 'f', %(other)s, 'work', 1, 2048, 15360, %(now)s, %(now)s, %(now)s,
    %(now)s FROM generate_series(1, %(count)s) i
  RETURNING seq, session_id, caller)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, created_at, expires_at)
SELECT gen_random_uuid(), w.seq, gen_random_uuid(), w.session_id, %(task)s, w.caller, w.caller, 1, 2048, 15360,
  'placed', %(now)s, %(now)s FROM w
"""


def _planned(connection: psycopg.Connection[Any], statement: str, params: Any) -> dict[str, Any]:
    """The plan of `statement` as PostgreSQL explains it (`EXPLAIN (FORMAT JSON)`): `Plan`, and `JIT` where it would
    compile it."""
    ((explained,),) = connection.execute("EXPLAIN (FORMAT JSON) " + statement, params).fetchall()
    return dict(explained[0])


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """The node `plan` and every node below it."""
    return [plan, *(node for below in plan.get("Plans", ()) for node in _nodes(below))]


def _conditions(nodes: list[dict[str, Any]], index: str) -> list[str]:
    """What each scan of `index` looks up in it (`Index Cond`); empty for a scan that walks it from end to end."""
    return [str(node.get("Index Cond", "")) for node in nodes if node.get("Index Name") == index]


def test_the_reservations_and_the_rollout_are_read_by_their_indexes(scene: Moves) -> None:
    """ADR-1191: every work start reads `diskroom.RESERVED_SQL`, and a waiting one in a rollout `starts.ROLLOUT_SQL`.
    Neither reads a whole table - the VMs by the partial indexes of the live and of the stopped ones, the sessions
    without a VM, the granted starts and the live placed runs and work VMs by theirs, the ticket by its primary key. The
    rows and the look share one transaction that is rolled back, so no statistics of them exist and the planner judges
    the same scene in every run; `enable_seqscan` is off, as it takes that scan for a test's few devices, sessions and
    placements. Without its index a table is then walked by another one, so each index is asked for by its name and by
    the column it looks up: a scan of the whole index has no such condition. What the plan of a whole fleet costs, the
    next test judges."""
    now = scene.now()
    task, session = scene.task()
    grant(scene, session, 1, gib=15, granted=None)
    [(seq,)] = scene.desk.rows("SELECT seq FROM hub.work_start WHERE session_id = %s", session)
    rollout(scene, scene.short)
    values = {"asked": scene.short.id, "other": scene.room.id, "session": session, "task": task}
    params = {
        "ids": [scene.short.id],
        "floor": now - diskroom.WINDOW,
        "pending": now - diskroom.PENDING,
        "skew": diskroom.SKEW.total_seconds(),
    }
    with seeding(scene.desk.hub.pool) as connection, connection.transaction(force_rollback=True):
        for history in (_DELETED_VMS, _RUNS_ELSEWHERE):
            connection.execute(history, {**values, "now": now, "count": HISTORY})
        connection.execute("SET LOCAL enable_seqscan = off")
        reserving = _nodes(_planned(connection, diskroom.RESERVED_SQL, params)["Plan"])
        marking = _nodes(_planned(connection, starts.ROLLOUT_SQL, (now - starts.ROLLOUT_MAX, seq))["Plan"])
        assert starts._rollout(connection, seq, now, now) == ({"rollout": True}, now)
    whole = {node["Relation Name"] for node in (*reserving, *marking) if node["Node Type"] == "Seq Scan"}
    assert not whole & {"vm", "work_start", "run_placement", "work_placement", "session"}, reserving
    for index, column in (
        ("vm_device_counted", "device_id"),
        ("vm_device_stopped", "device_id"),
        ("session_vm_awaited", "device_id"),
        ("run_placement_target", "target"),
        ("work_start_granted_at", "caller"),
        ("work_placement_target", "target"),
    ):
        found = _conditions(reserving, index)
        assert found, (index, reserving)
        assert all(f"({column} = " in condition for condition in found), (index, found)
    keyed = _conditions(marking, "work_start_pkey")
    assert keyed, marking
    assert all("(seq = " in condition for condition in keyed), keyed


FLEET = 300
"""The devices one placement asks for in one statement: at this many the compilation of the plan without the floor took
93 of 99 ms (`diskroom.RESERVED_SQL`)."""
OLD_GRANTS = 400
"""The closed grants of each device from before its measurement and the window: enough that the planner's guess for the
statement without the floor passes the cost at which PostgreSQL compiles a plan."""
_FLEET = """
WITH made AS (INSERT INTO hub.principal (id, kind, created_at)
  SELECT gen_random_uuid(), 'device', %(now)s FROM generate_series(1, %(devices)s) RETURNING id)
INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity, updated_at)
SELECT id, 'platform', sha256(('k' || id::text)::bytea), sha256(('s' || id::text)::bytea), 'active', %(now)s, '0.1.0',
  'macos', 'arm64', '{}'::jsonb, %(now)s - interval '5 minutes' FROM made
RETURNING id::text
"""
_FLEET_GRANTS = """
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
  retry_at, closed_at, granted_at)
SELECT %(session)s, lpad(to_hex(row_number() OVER ()), 16, '0'), f.id, 'work', 1, 2048, 15360, g.at, g.at, g.at, g.at,
  g.at
FROM unnest(%(fleet)s::uuid[]) WITH ORDINALITY f (id, place) CROSS JOIN LATERAL (
  SELECT %(now)s - i * interval '1 hour' AS at FROM generate_series(1, %(old)s) i
  UNION ALL SELECT %(now)s - i * interval '1 minute' FROM generate_series(1, 1 + mod(f.place, 3)) i) g
"""
_FLEET_RUNS = """
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, created_at, expires_at)
SELECT gen_random_uuid(), w.seq, gen_random_uuid(), w.session_id, %(task)s, w.caller, w.caller, 1, 1024, 10240,
  'placed', w.granted_at, %(now)s
FROM hub.work_start w WHERE w.granted_at = %(now)s - interval '1 minute' AND w.caller = ANY(%(fleet)s::uuid[])
"""
_FLEET_VMS = """
INSERT INTO hub.vm (id, device_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(row_number() OVER ()), 8, '0'), f.id, CASE WHEN i = 1 THEN 'running' ELSE 'deleted' END,
  'golden-1', 4, 8192, 12, %(now)s - interval '1 minute', %(now)s
FROM unnest(%(fleet)s::uuid[]) f (id), generate_series(1, 3) i
"""
"""Per device of the fleet, measured five minutes ago: `OLD_GRANTS` grants before that, and since then one, two or three
grants of 15 GiB by its place in the fleet, a live placed run of 10 GiB and a new session VM of 12 GiB beside two
deleted ones."""


def test_a_whole_fleet_is_reserved_per_device_by_a_plan_postgresql_never_compiles(
    scene: Moves, owner: psycopg.Connection[Any]
) -> None:
    """The one statement over every device of a fleet gives each device the sums of its own grants, runs and session
    VMs, and its plan stays below the cost at which PostgreSQL compiles it, also on a server built without the
    compilation. The control: the same statement without the floor of the grants passes that cost on the same rows, so
    the scene is large enough to show the regression. The rows and their statistics are the owner's, in a transaction
    that is rolled back: PostgreSQL skips the `ANALYZE` of the hub's own role, which owns no table, with a warning."""
    now = scene.now()
    task, session = scene.task()
    values = {"now": now, "devices": FLEET, "old": OLD_GRANTS, "session": session, "task": task}
    floor = " AND x.granted_at > %(floor)s"
    assert diskroom.RESERVED_SQL.count(floor) == 1
    with owner.transaction(force_rollback=True):
        fleet = [str(row[0]) for row in owner.execute(_FLEET, values).fetchall()]
        for rows in (_FLEET_GRANTS, _FLEET_RUNS, _FLEET_VMS):
            owner.execute(rows, {**values, "fleet": fleet})
        owner.execute("ANALYZE hub.device, hub.work_start, hub.run_placement, hub.vm")
        found = diskroom.reservations(owner, fleet, now)
        params = {
            "ids": fleet,
            "floor": now - diskroom.WINDOW,
            "pending": now - diskroom.PENDING,
            "skew": diskroom.SKEW.total_seconds(),
        }
        reserving = _planned(owner, diskroom.RESERVED_SQL, params)
        unbounded = _planned(owner, diskroom.RESERVED_SQL.replace(floor, ""), params)
        ((jit_above,),) = owner.execute("SELECT current_setting('jit_above_cost')::float8").fetchall()
    assert found == {
        device: diskroom.Reserved(
            work_mib=(1 + place % 3) * 15 * GIB + 10 * GIB,
            session_mib=12 * GIB,
            work_memory_mib=(1 + place % 3) * (2048 + HOST) + 1024 + HOST,
            session_memory_mib=SESSION_RAM,
        )
        for place, device in enumerate(fleet, start=1)
    }
    assert "JIT" not in reserving, reserving
    assert reserving["Plan"]["Total Cost"] < jit_above < unbounded["Plan"]["Total Cost"], (reserving, unbounded)
