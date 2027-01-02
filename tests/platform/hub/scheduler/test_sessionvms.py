"""U-HUB-scheduler (ADR-3028): a new session goes into a running session VM of its workgroup and its program first, is
charged nothing there, and gets a new VM only where no such VM has room."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.agents.combinations import CODEX as CODEX_PROGRAM
from agent_hub.device.features import AGENT_CODEX
from agent_hub.scheduler import core, diskroom, load, sessionvms
from agent_hub.scheduler.core import NoPlacement, Placement, Vm, best_vm
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.scheduler.test_capacity_refusal import refuse
from tests.platform.hub.tasks.support import CAPACITY, CODEX, Desk

MIB = 1024 * 1024
FOUR_GIB = {**CAPACITY, "pool_ready": 0, "memory_free_mib": 4096, "memory_measured_free_mib": 4096}
"""A device whose free RAM holds no new session VM of 8 GiB."""
ROOMY = {**CAPACITY, "pool_ready": 0, "memory_free_mib": 65536, "memory_measured_free_mib": 65536}


def report(desk: Desk, device: Actor, capacity: dict[str, int], **options: Any) -> None:
    """A heartbeat of a device whose runner runs both programs."""
    desk.online(device, capacity, **options)
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [AGENT_CODEX], device.id)


def sample(desk: Desk, device: Actor, kind: str, entity: str, **figures: float) -> None:
    """The newest sample of a VM or a session, taken now."""
    names = "".join(f", {name}" for name in figures)
    desk.execute(
        f"INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state{names})"
        f" VALUES (%s, %s, %s, %s, 'running'{', %s' * len(figures)}) ON CONFLICT (entity_kind, entity_id)"
        " DO UPDATE SET ts = EXCLUDED.ts" + "".join(f", {name} = EXCLUDED.{name}" for name in figures),
        kind,
        entity,
        desk.hub.clock(),
        device.id,
        *figures.values(),
    )


def vm_with(
    desk: Desk, device: Actor, *, free_mib: int = 6000, program: dict[str, Any] | None = None, state: str = "working"
) -> str:
    """A session VM that runs for an hour with one session of `program` in `state` and `free_mib` available by its
    newest sample."""
    offline = [other for other in (desk.scene.device, desk.scene.other_device) if other.id != device.id]
    for other in offline:
        desk.offline(other)
    report(desk, device, ROOMY)
    _task, session = desk.started(program=program)
    assert desk.session(session)["device_id"] == device.id
    vm = desk.full_vm(device)
    desk.execute(
        "UPDATE hub.session SET vm_id = %s, join_vm_id = NULL, state = %s, placed_at = %s WHERE id = %s",
        vm,
        state,
        desk.hub.clock() - timedelta(hours=1),
        session,
    )
    measure(desk, device, vm, free_mib)
    sample(desk, device, "session", session, mem_used_bytes=400 * MIB)
    return vm


def measure(desk: Desk, device: Actor, vm: str, free_mib: int) -> None:
    sample(desk, device, "vm", vm, guest_mem_available_bytes=free_mib * MIB, load1=0.3)


def decide(desk: Desk, program: str = CLAUDE_CODE) -> Placement | NoPlacement:
    """The decision for one more session of the workgroup that runs `program`."""
    runtime = AGENT_CODEX if program == CODEX_PROGRAM else None
    with desk.hub.pool.connection() as connection:
        now = desk.hub.clock()
        found = load.with_runtime(connection, load.candidates(connection, desk.wg, now, 30), runtime)
        return core.choose(found, now=now)


def named(desk: Desk, session: str) -> str | None:
    """`hub.session.join_vm_id`: the VM the hub named for the session."""
    [(found,)] = desk.rows("SELECT join_vm_id FROM hub.session WHERE id = %s", session)
    return None if found is None else str(found)


def joined(desk: Desk, device: Actor, program: str = CLAUDE_CODE, *, parent_vm: str | None = None) -> str | None:
    with desk.hub.pool.connection() as connection:
        return sessionvms.join(connection, desk.wg, device.id, program, desk.hub.clock(), parent_vm=parent_vm)


def reserved(desk: Desk, device: Actor) -> diskroom.Reserved:
    with desk.hub.pool.connection() as connection:
        return diskroom.reservations(connection, [device.id], desk.hub.clock()).get(device.id, diskroom.NONE)


# --- the rule ---


def test_a_device_with_4_gib_free_takes_one_more_session_into_its_running_vm(desk: Desk) -> None:
    """The finding: 4 GiB free hold no new VM, and none is needed. The session joins, and nothing of the device is
    reserved for it."""
    device = desk.scene.device
    vm = vm_with(desk, device)
    report(desk, device, FOUR_GIB)
    decision = decide(desk)
    assert decision == Placement(device.id, 2500)
    assert " new_vm=no " in decision.detail
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    assert named(desk, session) == vm
    assert reserved(desk, device).pending == ()


@pytest.mark.parametrize(("there", "asked"), [(None, CODEX_PROGRAM), (CODEX, CLAUDE_CODE)])
def test_the_programs_never_share_a_vm(desk: Desk, there: dict[str, Any] | None, asked: str) -> None:
    """A VM with a session of one program takes none of the other, in both directions: without room for a new VM the
    session waits, with room it gets a new one."""
    device = desk.scene.device
    vm = vm_with(desk, device, program=there)
    own = CLAUDE_CODE if there is None else CODEX_PROGRAM
    report(desk, device, FOUR_GIB)
    assert (joined(desk, device, own), joined(desk, device, asked)) == (vm, None)
    refused = decide(desk, asked)
    assert isinstance(refused, NoPlacement)
    assert "full(memory need_mib=8400 free_mib=4096)" in refused.detail
    report(desk, device, ROOMY)
    decision = decide(desk, asked)
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail


def test_a_suspended_session_keeps_its_vm_for_its_program(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device, program=CODEX, state="suspended")
    assert joined(desk, device, CLAUDE_CODE) is None
    assert joined(desk, device, CODEX_PROGRAM) == vm
    # its last session ended: the VM takes either program
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE vm_id = %s", desk.hub.clock(), vm)
    assert joined(desk, device, CLAUDE_CODE) == vm


def test_a_session_on_its_way_gives_the_vm_its_program_and_takes_its_room(desk: Desk) -> None:
    """The hub counts a session on the VM it named before the runner reports it there."""
    device = desk.scene.device
    vm = vm_with(desk, device, free_mib=2900)  # 2900 - 400 leave more than the 2048 MiB of the reserve once
    _task, session = desk.started()
    assert named(desk, session) == vm
    assert joined(desk, device) is None  # 2900 - 512 - 400 do not
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE vm_id = %s", desk.hub.clock(), vm)
    measure(desk, device, vm, 7000)
    assert joined(desk, device) == vm
    assert joined(desk, device, CODEX_PROGRAM) is None


def test_a_session_joins_no_vm_of_another_workgroup(desk: Desk) -> None:
    """The boundary of the workgroup: its data never shares a VM with another one's."""
    device = desk.scene.device
    vm = vm_with(desk, device)
    desk.execute("UPDATE hub.vm SET wg_id = %s WHERE id = %s", desk.scene.draft.default_wg, vm)
    assert joined(desk, device) is None
    report(desk, device, FOUR_GIB)
    assert isinstance(decide(desk), NoPlacement)


def test_the_device_with_the_running_vm_comes_before_a_new_vm_on_an_idle_one(desk: Desk) -> None:
    """Two devices: the loaded one whose VM has room, before the idle one that would need a new VM."""
    device, idle = desk.scene.device, desk.scene.other_device
    vm = vm_with(desk, device)
    report(desk, device, FOUR_GIB, load=(97, 97))
    report(desk, idle, ROOMY, load=(1, 1))
    decision = decide(desk)
    assert decision == Placement(device.id, 2500)
    assert decision.detail.count(f"{idle.id}:{core.NEW_VM_ELSEWHERE}") == 1
    # the other program has no VM anywhere: a new one, on the device that holds it
    assert decide(desk, CODEX_PROGRAM) == Placement(idle.id, 8000)
    # and without room in the VM the first program needs a new one as well
    measure(desk, device, vm, 2100)
    assert decide(desk) == Placement(idle.id, 8000)


@pytest.mark.parametrize(
    ("lack", "short"),
    [
        ({"memory_measured_free_mib": 8399}, "memory need_mib=8400"),
        ({"disk_container_free_mib": 1024, "disk_container_size_mib": 926 * 1024}, "disk need_mib="),
    ],
)
def test_a_full_vm_leaves_a_new_one_only_where_ram_and_disk_hold_it(
    desk: Desk, lack: dict[str, int], short: str
) -> None:
    device = desk.scene.device
    vm_with(desk, device, free_mib=2100)
    report(desk, device, ROOMY)
    decision = decide(desk)
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail
    report(desk, device, {**ROOMY, **lack})
    refused = decide(desk)
    assert isinstance(refused, NoPlacement)
    assert f"full({short}" in refused.detail


def test_a_full_vm_leaves_a_new_one_only_where_the_cpu_holds_it(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device, free_mib=2100)
    report(desk, device, {**ROOMY, "cpus": 8}, load=(90, 20))
    refused = decide(desk)
    assert isinstance(refused, NoPlacement)
    assert "full(cpu need=4 free=0.80)" in refused.detail
    measure(desk, device, vm, 6000)
    assert decide(desk) == Placement(device.id, 2500)  # the join asks the device for no core


@pytest.mark.parametrize("mode", ["force_generic_plan", "force_custom_plan"])
def test_every_plan_reads_the_fresh_samples_by_their_index(
    desk: Desk, owner: psycopg.Connection[Any], mode: str
) -> None:
    """A registration plans the read once for all values (`agent_hub.operations.rehearsal.KEEP_PLANS`), a placement for
    its own: in both the fresh samples come by `metric_latest_recent`, never with the whole table, which keeps the last
    sample of every ended session. And both build the samples once and join them to nothing, so no estimate can make a
    plan compare every session with every sample."""
    device = desk.scene.device
    vm = vm_with(desk, device)
    now = desk.hub.clock()
    owner.execute(
        "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state, mem_used_bytes)"
        " SELECT 'session', md5('ended-' || n)::uuid::text, %s - make_interval(mins => 5 + n * 7919 %% 20011),"
        " %s, 'stopped', 1 FROM generate_series(1, 20000) n",
        (now, device.id),
    )
    owner.execute("VACUUM ANALYZE hub.metric_latest")
    values = {
        "wg": UUID(desk.wg),
        "device": None,
        "fresh": now - sessionvms.FRESH,
        "refused": now - sessionvms.REFUSED_FOR,
        "await": now - sessionvms.AWAIT,
    }
    text = sessionvms.STATEMENT
    for number, name in enumerate(values, start=1):
        text = text.replace(f"%({name})s", f"${number}")
    with desk.hub.pool.connection() as connection:
        connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Identifier(mode)))
        connection.execute(f"PREPARE probe (uuid, uuid, timestamptz, timestamptz, timestamptz) AS {text}")
        run = sql.SQL("EXECUTE probe ({})").format(sql.SQL(", ").join(map(sql.Literal, values.values())))
        plan = "\n".join(row[0] for row in connection.execute(sql.SQL("EXPLAIN (ANALYZE) ") + run))
        found = [row[1] for row in connection.execute(run) if row[1] is not None]
        connection.execute("DEALLOCATE probe")
    assert found == [vm]
    assert "metric_latest_recent" in plan, plan
    assert "Seq Scan on metric_latest" not in plan, plan
    lines = [line.strip() for line in plan.splitlines()]
    above = [lines[number - 1] for number, line in enumerate(lines) if "CTE Scan on sampled" in line]
    assert above, plan
    assert all(line.startswith("InitPlan") for line in above), plan  # read once, before the rows


def test_the_read_of_every_device_finds_the_samples_as_the_read_of_one_does(desk: Desk) -> None:
    """The two statements read the samples in two ways: a session with a sample, one whose sample names no memory, one
    whose sample is old and one without any answer alike."""
    device = desk.scene.device
    vm = vm_with(desk, device)
    sessions = [desk.started()[1] for _ in range(3)]
    for session in sessions:
        desk.execute("UPDATE hub.session SET vm_id = %s, state = 'working' WHERE id = %s", vm, session)
    unnamed, old, _without = sessions
    desk.hub.clock.advance(-sessionvms.FRESH.total_seconds())
    sample(desk, device, "session", old, mem_used_bytes=MIB)
    desk.hub.clock.advance(sessionvms.FRESH.total_seconds())
    sample(desk, device, "session", unnamed)
    now = desk.hub.clock()
    values = {
        "wg": desk.wg,
        "fresh": now - sessionvms.FRESH,
        "refused": now - sessionvms.REFUSED_FOR,
        "await": now - sessionvms.AWAIT,
    }
    found = []
    with desk.hub.pool.connection() as connection:
        for text, one in ((sessionvms.STATEMENT, None), (sessionvms.DEVICE_STATEMENT, device.id)):
            rows = connection.execute(text, {**values, "device": one}).fetchall()
            [body] = [row[2] for row in rows if row[1] == vm]
            found.append(sorted((row[3] or 0, row[4]) for row in body["sessions"]))
    assert found[0] == found[1] == [(0, False), (0, False), (0, True), (400 * MIB, True)]


# --- which VM takes one ---


def test_a_vm_without_a_fresh_sample_takes_nothing_unless_it_is_young(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    assert joined(desk, device) == vm
    desk.hub.clock.advance(sessionvms.FRESH.total_seconds() + 1)
    assert joined(desk, device) is None  # what it has free is not known
    desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", desk.hub.clock(), vm)
    assert joined(desk, device) == vm  # it has no sample yet: judged by its size


def test_a_vm_of_another_size_takes_no_new_session(desk: Desk) -> None:
    device = desk.scene.device
    vm_with(desk, device)
    desk.execute("UPDATE hub.wg SET session_vm_cpus = 2 WHERE id = %s", desk.wg)
    assert joined(desk, device) is None


def test_a_vm_that_refused_a_session_takes_none_for_a_while(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    _task, session = desk.started()
    assert named(desk, session) == vm
    refuse(desk, session)
    assert joined(desk, device) is None
    desk.hub.clock.advance(sessionvms.REFUSED_FOR.total_seconds() + 1)
    measure(desk, device, vm, 6000)
    assert joined(desk, device) == vm


def test_a_vm_that_drains_takes_a_session_only_where_no_new_vm_fits(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    desk.execute("UPDATE hub.vm SET upgrade = '{}'::jsonb WHERE id = %s", vm)
    decision = decide(desk)
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail
    report(desk, device, FOUR_GIB)
    last = decide(desk)
    assert last == Placement(device.id, 2500)
    assert joined(desk, device) is None  # the hub names no draining VM; the runner takes it last
    # a device that can make a new one comes before it
    report(desk, desk.scene.other_device, ROOMY, load=(99, 99))
    decision = decide(desk)
    assert decision == Placement(desk.scene.other_device.id, 8000)
    assert f"{device.id}:{core.NEW_VM_ELSEWHERE}" in decision.detail


def test_a_test_workgroup_shares_no_vm_between_tasks(desk: Desk) -> None:
    """ADR-112: every task has a VM of its own, which only the children of its session join."""
    device = desk.scene.device
    vm = vm_with(desk, device)
    desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, %s)",
        desk.wg,
        desk.scene.writer.id,
        desk.hub.clock(),
    )
    assert joined(desk, device) is None
    assert joined(desk, device, parent_vm=vm) == vm
    assert joined(desk, device, parent_vm="vm-00000000") is None
    _task, session = desk.started()
    assert named(desk, session) is None
    decision = decide(desk)  # and nobody waits for the VM of the session just placed
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail


def test_the_parents_vm_comes_first_then_the_fullest_below_the_target() -> None:
    def running(name: str, place: tuple[int, int], **fields: Any) -> Vm:
        return Vm(name, core.RUNNING, room=True, place=place, **fields)

    vms = [running("vm-a", (0, -2)), running("vm-b", (0, -5)), running("vm-c", (1, 13)), Vm("vm-d", core.RUNNING)]
    assert best_vm(vms, CLAUDE_CODE) == vms[1]
    assert best_vm(vms, CLAUDE_CODE, first="vm-c") == vms[2]
    assert best_vm(vms, CLAUDE_CODE, first="vm-d") == vms[1]  # no room in the parent's VM
    codex = running("vm-e", (0, -9), programs=frozenset({CODEX_PROGRAM}))
    mixed = running("vm-f", (0, -9), programs=frozenset({CODEX_PROGRAM, CLAUDE_CODE}))
    assert best_vm([*vms, codex, mixed], CLAUDE_CODE) == vms[1]
    assert best_vm([codex, mixed], CODEX_PROGRAM) == codex
    assert best_vm([mixed], CODEX_PROGRAM) is None
    assert best_vm([], CLAUDE_CODE) is None


# --- a VM on its way ---


def test_sessions_placed_together_wait_for_one_new_vm_per_program(desk: Desk) -> None:
    """The first session's new VM is reserved once; the next ones of its program join it, as many as a new VM holds
    before it is measured, and the other program waits for one of its own."""
    device = desk.scene.device
    desk.offline(desk.scene.other_device)
    report(desk, device, ROOMY)
    for _ in range(7):
        desk.started()
    assert [ram for _wg, _disk, ram in reserved(desk, device).pending] == [8400]
    decision = decide(desk, CODEX_PROGRAM)
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail
    # the eighth finds the first VM full and asks for a second one
    decision = decide(desk)
    assert isinstance(decision, Placement)
    assert " new_vm=yes " in decision.detail
    desk.started()
    assert [ram for _wg, _disk, ram in reserved(desk, device).pending] == [2 * 8400]
    desk.started(program=CODEX)
    assert sorted(ram for _wg, _disk, ram in reserved(desk, device).pending) == [8400, 2 * 8400]


def test_a_vm_is_awaited_only_until_the_runner_stops_waiting_for_it(desk: Desk) -> None:
    device = desk.scene.device
    desk.offline(desk.scene.other_device)
    report(desk, device, {**ROOMY, "memory_free_mib": 8400, "memory_measured_free_mib": 8400})
    _task, session = desk.started()
    assert isinstance(decide(desk), Placement)
    desk.hub.clock.advance(sessionvms.AWAIT.total_seconds())
    report(desk, device, {**ROOMY, "memory_free_mib": 8400, "memory_measured_free_mib": 8400})
    assert isinstance(decide(desk), NoPlacement)  # its VM stays reserved, and no second one fits beside it
    assert reserved(desk, device).pending != ()
    assert named(desk, session) is None


def test_a_session_that_joins_a_vm_on_its_way_does_not_keep_it_awaited(desk: Desk) -> None:
    """2026-12-30: each new session renewed the wait for a VM that never came, so sessions gathered on a full device
    while another one was free. The wait counts from the oldest one; then the free device gets the next session."""
    device, other = desk.scene.device, desk.scene.other_device
    one = {**ROOMY, "memory_free_mib": 8400, "memory_measured_free_mib": 8400}
    desk.offline(other)
    report(desk, device, one)
    desk.started()
    desk.hub.clock.advance(sessionvms.AWAIT.total_seconds() - 1)
    report(desk, device, one)
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == device.id
    desk.hub.clock.advance(1)
    report(desk, device, one)
    assert isinstance(decide(desk), NoPlacement)  # the second one waits for a second only, and for the same VM
    report(desk, other, ROOMY)
    assert decide(desk) == Placement(other.id, 8000)


def test_the_program_of_a_session_is_its_own_then_its_tasks(desk: Desk) -> None:
    desk.online(desk.scene.device)
    task, session = desk.started()
    other, _second = desk.started(program=CODEX)
    with desk.hub.pool.connection() as connection:
        assert sessionvms.program_of(connection, task, session) == CLAUDE_CODE
        assert sessionvms.program_of(connection, other) == CODEX_PROGRAM
        assert sessionvms.program_of(connection, new_id()) == CLAUDE_CODE
        connection.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) VALUES (%s, 'codex-app-server', 'openai', 'api_key', 'model-1', now())",
            (session,),
        )
        assert sessionvms.program_of(connection, task, session) == CODEX_PROGRAM
        connection.rollback()
