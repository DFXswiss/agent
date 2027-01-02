"""U-RUN-vm placement (rule E-110; 05-runner.md sections 1.1 and 3.3): a session gets the VM the hub named and no other
one. The device starts, restarts or makes exactly this VM, and what it cannot carry out it refuses with the reason: it
measures no room, prefers no VM, passes none over and repeats nothing. A change of the VM size applies to new VMs only,
the pool follows it, and a restart of the runner ends no VM and no session.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; every
`harness.run` builds a new `VmManager` over the same instances and store, as the daemon does after a restart.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.errors import RunnerError
from agent_runner.vm import lifecycle, records
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.named import NamedVm, NewVm, parse
from agent_runner.vm.pool import VmSettings

from .guests import NOW, ORG, SETTINGS, WG_A, WG_B, Harness, hub_start

LARGER = {"cpus": 8, "memory_mib": 16384}
"""A new size for the tests: it fits the harness budget next to one VM of the old size (8 GiB)."""
NAMED = "vm-0a0b0c0d"
"""The ID the hub gave the VM it orders."""
SIZE = NewVm(4, 8192, 60)


def settings(**changes: Any) -> VmSettings:
    return VmSettings(**{**SETTINGS.__dict__, **changes})


def new_session(harness: Harness) -> str:
    """A session in `vm_assigning` without a VM yet (the start's row before step 1)."""
    session_id = str(uuid.uuid4())
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'vm_assigning', %s)",
        (session_id, str(uuid.uuid4()), ORG, WG_A, NOW),
    )
    return session_id


def sessions(harness: Harness) -> dict[str, tuple[str | None, str]]:
    rows = harness.sql("SELECT id::text AS id, vm_id, state FROM runner.session")
    return {row["id"]: (row["vm_id"], row["state"]) for row in rows}


def set_state(harness: Harness, session_id: str, state: str) -> None:
    harness.sql("UPDATE runner.session SET state = %s WHERE id = %s", (state, session_id))


def placements(harness: Harness) -> list[dict[str, str | int]]:
    return [fields for name, fields in harness.logs if name == "vm.placement"]


def commands(harness: Harness) -> list[str]:
    """The `limactl` commands that change something, in their order."""
    return [argv[0] for argv, _ in harness.fake.calls if argv[0] in ("clone", "start", "stop", "delete")]


def order(
    harness: Harness,
    vm: NamedVm | None,
    *,
    wg: str = WG_A,
    session_id: str | None = None,
    task_id: str | None = None,
    dedicated: str | None = None,
    reconcile: bool = True,
) -> Any:
    """What `ensure_vm` answers to this order: the VM's row, or `(code, name)` of the refusal. The `limactl` calls of
    the setup are forgotten first."""
    session = new_session(harness) if session_id is None else session_id

    async def body(manager: VmManager) -> Any:
        manager._reconciled.set()
        harness.fake.calls.clear()
        try:
            return await manager.ensure_vm(ORG, wg, vm=vm, session_id=session, task_id=task_id, dedicated=dedicated)
        except RunnerError as exc:
            return exc.code, exc.name

    return harness.run(body, reconcile=reconcile)


@pytest.fixture
def device(harness: Harness) -> Harness:
    """A device with a ready golden and no warm VM."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    return harness


def running(harness: Harness, wg: str = WG_A) -> Any:
    return harness.run(lambda manager: hub_start(manager, wg, new=True))


# -- the named VM and no other ---------------------------------------------------------------------------------------


def test_a_session_gets_the_running_vm_the_hub_named_and_not_an_emptier_one(device: Harness) -> None:
    """The named VM is the one with four working sessions; the other one of the workgroup is empty and has the smaller
    ID. No VM is measured and nothing but the booking happens."""
    vms = sorted((running(device) for _ in range(2)), key=lambda row: str(row.id))
    for _ in range(4):
        device.session(vms[1].id, WG_A, "working")
    session = new_session(device)

    found = order(device, NamedVm(vms[1].id), session_id=session)

    assert (found.id, found.state) == (vms[1].id, "running")
    assert sessions(device)[session] == (vms[1].id, "vm_assigning")
    assert commands(device) == []
    assert placements(device)[-1] == {
        "wg_id": WG_A,
        "vm_id": vms[1].id,
        "reason": "running",
        "session_id": session,
        "cpus": 4,
        "memory_mib": 8192,
    }


def test_the_named_vm_runs_already_although_the_order_says_how_to_make_it(device: Harness) -> None:
    """The hub's order and the device's work cross: the second session of the order finds the VM made, whatever size
    the order names."""
    made = order(device, NamedVm(NAMED, SIZE))
    again = order(device, NamedVm(NAMED, NewVm(8, 16384, 120)))
    assert (made.id, again.id, again.cpus) == (NAMED, NAMED, 4)
    assert commands(device) == []


def test_a_named_stopped_vm_is_restarted_beside_a_running_one(device: Harness) -> None:
    """Also when its golden is older than the newest one: the switch moves it in a pass of its own."""
    old, other = running(device), running(device)
    device.run(lambda manager: manager.stop_vm(old.id))
    device.add_golden("g2", minute=5)

    found = order(device, NamedVm(old.id))

    assert (found.id, found.state, found.golden_version) == (old.id, "running", old.golden_version)
    assert commands(device) == ["start"]
    assert {row["id"]: row["state"] for row in device.live()} == {old.id: "running", other.id: "running"}
    assert placements(device)[-1]["reason"] == "restart"


def test_a_named_new_vm_is_made_beside_an_empty_running_and_a_warm_one(device: Harness) -> None:
    """ID, cores, RAM and disk are the order's; the workgroup's running VM and the warm VM stay as they are."""
    there = running(device)
    device.settings = settings(pool_size=1)
    device.run(lambda manager: manager.refill())
    warm = next(row["id"] for row in device.live() if row["state"] == "pool")

    found = order(device, NamedVm(NAMED, NewVm(2, 4096, 30)))

    assert (found.id, found.state, found.cpus, found.memory_mib) == (NAMED, "running", 2, 4096)
    [clone] = [argv for argv, _ in device.fake.calls if argv[0] == "clone"]
    assert {".cpus = 2", '.memory = "4GiB"', '.disk = "30GiB"'} <= set(clone)
    assert device.sql("SELECT disk_gib FROM runner.vm WHERE id = %s", (NAMED,)) == [{"disk_gib": 30}]
    assert {row["id"]: row["state"] for row in device.live()} == {
        there.id: "running",
        warm: "pool",
        NAMED: "running",
    }
    assert placements(device)[-1]["reason"] == "new_vm"


@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12])
def test_a_new_vm_has_the_cores_of_the_order(device: Harness, cpus: int) -> None:
    """Every size of the class sold (M6, the device's class without a device state): N cores and `2048 * N` MiB RAM,
    cloned with exactly these values."""
    row = order(device, NamedVm(NAMED, NewVm(cpus, 2048 * cpus, vm_size.disk_gib(cpus))))
    assert (row.cpus, row.memory_mib) == (cpus, 2048 * cpus)
    clones = [" ".join(argv) for argv, _ in device.fake.calls if argv[0] == "clone"]
    assert any(f".cpus = {cpus}" in argv and f'.memory = "{2 * cpus}GiB"' in argv for argv in clones)


# -- what the device refuses -----------------------------------------------------------------------------------------


def test_an_order_without_a_vm_is_refused_as_a_missing_decision(device: Harness) -> None:
    """ADR-820 section 4: the device puts no VM of its own in the place of the decision, although one runs empty."""
    running(device)
    session = new_session(device)
    assert order(device, None, session_id=session) == ("vm_start_failed", "sessions.vm")
    assert sessions(device)[session] == (None, "vm_assigning")
    assert commands(device) == []
    assert placements(device)[-1] == {
        "wg_id": WG_A,
        "vm_id": "none",
        "reason": "refused",
        "session_id": session,
        "code": "vm_start_failed",
        "detail": "sessions.vm",
    }


@pytest.mark.parametrize("state", ["unknown", "deleted", "gone"])
def test_a_named_vm_that_is_gone_is_a_fact_and_no_other_vm_takes_its_place(device: Harness, state: str) -> None:
    """Never on this device, deleted, or its instance removed behind the runner's back (HOT-38): `instance_missing`,
    while another VM of the workgroup runs empty."""
    other = running(device)
    named = NAMED
    if state != "unknown":
        row = running(device)
        device.run(lambda manager: manager.stop_vm(row.id))
        named = row.id
    if state == "deleted":
        device.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (named,))
    if state == "gone":
        device.fake.instances.pop(row.lima_name)

    assert order(device, NamedVm(named), reconcile=False) == ("vm_start_failed", "instance_missing")

    assert {row["id"] for row in device.live()} == {other.id}
    assert "clone" not in commands(device)
    assert device.sql("SELECT vm_id FROM runner.vm_broken") == []


def test_a_named_vm_that_does_not_start_is_reported_and_set_aside(device: Harness) -> None:
    """Both attempts of its restart fail: the session gets no other VM, and the next order for the same VM says why."""
    other, named = running(device), running(device)
    device.run(lambda manager: manager.stop_vm(named.id))

    def broken(argv: list[str]) -> None:
        if argv[0] == "start" and argv[-1] == named.lima_name:
            device.fake.fail["start"] = (1, "", "boom\n")

    device.fake.hook = broken
    assert order(device, NamedVm(named.id)) == ("vm_start_failed", None)
    assert commands(device).count("start") == 2
    assert order(device, NamedVm(named.id)) == ("vm_set_aside", "named")
    assert commands(device) == []
    assert {row["id"]: row["state"] for row in device.live()} == {other.id: "running", named.id: "stopped"}


def test_a_vm_of_another_workgroup_is_refused(device: Harness) -> None:
    """ADR-820 section 3: no order of the hub puts two workgroups into one VM. A warm VM belongs to none yet."""
    foreign = running(device, WG_B)
    device.settings = settings(pool_size=1)
    device.run(lambda manager: manager.refill())
    warm = next(row["id"] for row in device.live() if row["state"] == "pool")
    for vm_id in (foreign.id, warm):
        assert order(device, NamedVm(vm_id)) == ("vm_start_failed", lifecycle.FOREIGN)
        assert commands(device) == []


def test_a_vm_made_for_one_task_takes_no_other_task(device: Harness) -> None:
    """ADR-112: the task's own sessions, children included, and nobody else."""
    task, other = str(uuid.uuid4()), str(uuid.uuid4())
    own = order(device, NamedVm(NAMED, SIZE), dedicated=task)
    assert device.sql("SELECT dedicated_task_id::text AS t FROM runner.vm WHERE id = %s", (own.id,)) == [{"t": task}]
    assert order(device, NamedVm(NAMED), task_id=task).id == NAMED
    assert order(device, NamedVm(NAMED), dedicated=task).id == NAMED
    refused: list[dict[str, Any]] = [{"task_id": other}, {"dedicated": other}, {}]
    for asked in refused:
        assert order(device, NamedVm(NAMED), **asked) == ("vm_start_failed", lifecycle.FOREIGN)


@pytest.mark.parametrize("cpus", [13, 3000])
def test_an_order_of_cores_the_class_does_not_have_starts_nothing(device: Harness, cpus: int) -> None:
    assert order(device, NamedVm(NAMED, NewVm(cpus, 8192, 60))) == ("vm_start_failed", "vm_size_invalid")
    assert device.vms() == []
    assert placements(device)[-1]["detail"] == "vm_size_invalid"  # visible in the log, nothing started


def test_a_device_without_a_golden_refuses_a_new_vm_and_counts_it(harness: Harness) -> None:
    """KOR-67: the device still builds its first golden."""

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, vm=NamedVm(NAMED, SIZE), session_id=new_session(harness))
        return caught.value.code, caught.value.name, dict(manager.env.placements)

    assert harness.run(body) == ("capacity_exhausted", "golden", {"refused": 1})


@pytest.mark.parametrize("short", ["memory", "disk"])
def test_want_of_room_is_refused_at_once_and_nothing_is_held_or_repeated(device: Harness, short: str) -> None:
    """The one refusal of a start for want of room: the device waits for nothing, keeps no place in its queue for the
    session, tries no other VM and never comes back to the session by itself."""
    there = running(device)
    device.session(there.id, WG_A, "working")
    slept: list[float] = []

    async def body(manager: VmManager) -> Any:
        async def sleep(seconds: float) -> None:
            slept.append(seconds)

        manager.env.sleep = sleep
        if short == "disk":
            manager.env.disk_free_mib = lambda: 0
        else:
            device.measured = device.physical_mib
        device.fake.calls.clear()
        session = new_session(device)
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, vm=NamedVm(NAMED, SIZE), session_id=session, task_id=str(uuid.uuid4()))
        admission = manager.env.admission
        return caught.value.code, caught.value.name, await admission.waiting(), admission.report()["entries"]

    assert device.run(body) == ("capacity_exhausted", short, {}, [])
    assert slept == []
    assert commands(device) == []
    assert [row["id"] for row in device.vms()] == [there.id]
    [line] = [line for line in placements(device) if line["reason"] == "refused"]
    assert (line["vm_id"], line["code"], line["detail"]) == (NAMED, "capacity_exhausted", short)


def test_a_refused_vm_is_made_by_the_next_order_for_it(device: Harness) -> None:
    """The refusal leaves no trace of the ID: the hub may order the same VM again."""
    device.measured = device.physical_mib
    assert order(device, NamedVm(NAMED, SIZE)) == ("capacity_exhausted", "memory")
    device.measured = None
    assert order(device, NamedVm(NAMED, SIZE)).id == NAMED


# -- a resume on its way ---------------------------------------------------------------------------------------------


def test_a_resume_is_on_its_way_until_it_arrived_and_its_row_keeps_its_vm(device: Harness) -> None:
    """`book` False: the session row names the VM it had until the guest of the named one took it; meanwhile the golden
    switch sees the session on its way (`VmEnv.arriving`)."""
    before, named = running(device), running(device)
    session = device.session(before.id, WG_A, "resuming")
    other = device.session(before.id, WG_A, "resuming")

    async def body(manager: VmManager) -> Any:
        arriving = manager.env.arriving
        for asked in (session, other):
            await manager.ensure_vm(ORG, WG_A, vm=NamedVm(named.id), session_id=asked, book=False)
        both = {vm_id: set(found) for vm_id, found in arriving.items()}
        manager.arrived(session)
        one = {vm_id: set(found) for vm_id, found in arriving.items()}
        manager.arrived(other)
        manager.arrived(other)  # the attempt's end is reported once more: nothing to take away
        return both, one, dict(arriving)

    assert device.run(body) == ({named.id: {session, other}}, {named.id: {other}}, {})
    assert sessions(device)[session] == (before.id, "resuming")


# -- size, pool, restart of the runner -------------------------------------------------------------------------------


def test_a_restart_of_the_runner_ends_no_session(harness: Harness) -> None:
    """05-runner.md section 1.1: VMs and sessions go on over a restart of the runner, also when the size changed."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    working, idle = new_session(harness), new_session(harness)

    async def start(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A, session_id=working)
        await hub_start(manager, WG_A, session_id=idle)
        return row

    vm = harness.run(start)
    set_state(harness, working, "working")
    set_state(harness, idle, "idle")
    before = sessions(harness)
    harness.settings = settings(pool_size=1, **LARGER)
    harness.logs.clear()

    async def restart(manager: VmManager) -> Any:
        counts = await manager.reconcile()  # what the daemon does first after its start
        await manager.refill()
        await manager.golden_switch.run_pass()
        await manager.health_pass()
        return counts, await manager.idle_pass()

    counts, stopped = harness.run(restart, reconcile=False)
    assert counts == {"deleted": 0, "missing": 0, "state": 0, "unknown": 0, "tokens": 0}
    assert stopped == []
    assert sessions(harness) == before
    states = {row["id"]: row["state"] for row in harness.live()}
    assert states[vm.id] == "running"
    assert harness.fake.instances[vm.lima_name]["status"] == "Running"
    stops = [argv for argv, _ in harness.fake.calls if argv[0] in ("stop", "delete") and vm.lima_name in argv]
    assert stops == []
    assert not [name for name, _fields in harness.logs if name in ("vm.idle_stopped", "vm.resized_stopped")]


def test_the_pool_follows_the_current_size(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=1)
    assert harness.run(lambda manager: manager.refill()) == 1
    old = harness.live()[0]["id"]
    harness.settings = settings(pool_size=1, **LARGER)
    assert harness.run(lambda manager: manager.refill()) == 1
    pool = [row for row in harness.sql("SELECT id, state, cpus, memory_mib FROM runner.vm") if row["state"] == "pool"]
    assert [(row["cpus"], row["memory_mib"]) for row in pool] == [(8, 16384)]
    assert ("vm.pool_resized", {"vm_id": old, "cpus": 4, "memory_mib": 8192}) in harness.logs


def test_a_placement_that_took_long_says_how_long(device: Harness) -> None:
    """2026-12-04: a start's step `vm` took 11 minutes (`path=clone`). The placement line names the time of the VM,
    the wait for somebody else's work on it included, from `WAIT_NOTED_S` on; a short one is left out (above)."""

    async def body(manager: VmManager) -> Any:
        real, later = manager.env.clock, [0.0]
        manager.env.clock = lambda: real() + later[0]
        async with manager.claims.alone(WG_A, NAMED, "stop"):  # somebody works on the VM
            placing = asyncio.ensure_future(
                manager.ensure_vm(ORG, WG_A, vm=NamedVm(NAMED, SIZE), session_id=new_session(device))
            )
            while not [name for name, _ in device.logs if name == "vm.start_waits"]:
                await asyncio.sleep(0.01)
            later[0] = 2.5
        return await placing

    row = device.run(body)
    [waits] = [fields for name, fields in device.logs if name == "vm.start_waits"]
    assert (waits["wg_id"], waits["vm_id"], waits["for"]) == (WG_A, NAMED, "stop")
    took = placements(device)[-1]["vm_ms"]
    assert isinstance(took, int)
    assert took >= 2500
    assert row.id == NAMED


# -- the order's form ------------------------------------------------------------------------------------------------

CREATE = {"cpus": 4, "memory_mib": 8192, "disk_gib": 60, "image": "session"}


def test_the_orders_form_is_read_as_the_hub_sends_it() -> None:
    assert parse(None) is None
    assert parse({"id": NAMED, "create": None}) == NamedVm(NAMED)
    assert parse({"id": NAMED, "create": CREATE}) == NamedVm(NAMED, SIZE)


@pytest.mark.parametrize(
    ("value", "field"),
    [
        (NAMED, "vm"),
        ({}, "vm"),
        ({"id": NAMED}, "vm"),
        ({"id": NAMED, "create": None, "prefer": []}, "vm"),
        ({"id": "vm-0A0B0C0D", "create": None}, "vm.id"),
        ({"id": "vm-0a0b0c0d\n", "create": None}, "vm.id"),
        ({"id": 7, "create": None}, "vm.id"),
        ({"id": NAMED, "create": True}, "vm.create"),
        ({"id": NAMED, "create": {}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "more": 1}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "image": "ci"}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "cpus": 0}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "cpus": True}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "memory_mib": "8192"}}, "vm.create"),
        ({"id": NAMED, "create": {**CREATE, "disk_gib": 1.5}}, "vm.create"),
    ],
)
def test_any_other_form_is_refused_with_its_field(value: object, field: str) -> None:
    with pytest.raises(ValueError, match=f"^{field}$"):
        parse(value)


def test_the_row_of_the_named_vm_stays_readable_by_its_id(device: Harness) -> None:
    """The VM's state item and the store name the ID the hub gave it from the first moment (`assigning`)."""
    order(device, NamedVm(NAMED, SIZE))
    assert [(event["vm_id"], event["state"]) for event in device.events] == [
        (NAMED, "assigning"),
        (NAMED, "running"),
    ]
    found = device.run(lambda manager: records.get(manager.env.db, NAMED))
    assert found is not None
    assert found.wg_id == WG_A
