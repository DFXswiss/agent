"""U-RUN-billing (meter): VM runtime to the millisecond - a shared workgroup VM split between the sessions that hold it,
nothing for a VM nobody holds, pieces of at most one hour, a new VM starting at now, a stopped VM's gap free, the
extension point for further VMs, and the daemon task (KOR-31, ADR-062 section 3)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from agent_runner import registry
from agent_runner.billing import meter, state, tasks

from ..prompts.kit import run, setup
from ..reconcile.rig import Rig
from ..sessions.kit import ORG

ACTIVE = {"billing": {"api": 5, "active": True, "orgs": {ORG: {"exhausted": False}}}}
T0 = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


class Recorder:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> int:
        assert kind == "runtime"
        self.items.append(body)
        return len(self.items)


async def written(conn: Any, outbox: Any) -> int:
    """Write what the meter measured and still keeps, as when metering is switched off (`meter.tick`)."""
    return await meter._combine(conn, outbox, [], {})


def test_split_and_pieces() -> None:
    assert meter.split(10, 3) == [4, 3, 3]
    assert meter.split(2, 3) == [1, 1, 0]
    assert meter.pieces(T0, T0) == []
    hour = timedelta(hours=1)
    assert meter.pieces(T0, T0 + hour + timedelta(seconds=1)) == [
        (T0, T0 + hour),
        (T0 + hour, T0 + hour + timedelta(seconds=1)),
    ]
    assert meter.whole_ms(1_700_000_000.1239) == datetime(2023, 11, 14, 22, 13, 20, 123000, tzinfo=UTC)


def test_a_shared_vm_is_split_and_nothing_is_charged_twice(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        first = await pk.add_session(1, state="working")
        second = await pk.add_session(2, state="idle")
        await pk.add_session(3, state="suspended")
        vm = (await pk.vm()).id
        recorder = Recorder()
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0) == 0  # first sight: from now on
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(milliseconds=30_001)) == 0
            assert await written(conn, recorder) == 2
        assert [(i["session_id"], i["runtime_ms"]) for i in recorder.items] == [(first, 15_001), (second, 15_000)]
        ((cpus, memory),) = await env.rows("SELECT cpus, memory_mib FROM runner.vm WHERE id = %s", vm)
        # a workgroup VM is sized in cores: its item names no size, only its capacity (its `cpus` are its packages,
        # 15 GiB disk per core)
        assert recorder.items[0] == {
            "session_id": first,
            "vm_id": vm,
            "vm_kind": "session",
            "from": "2026-11-21T12:00:00.000Z",
            "to": "2026-11-21T12:00:30.001Z",
            "runtime_ms": 15_001,
            "cpus": cpus,
            "memory_mib": memory,
            "disk_gib": 15 * cpus,
        }
        # a clock that went back: nothing, and measuring does not move back
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(seconds=10)) == 0
        rows = await env.rows("SELECT measured_through FROM runner.billing_meter")
        assert rows[0][0] == T0 + timedelta(milliseconds=30_001)
        # the same time again: nothing; a long gap in pieces of one hour, the last of which goes on
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(milliseconds=30_001)) == 0
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(hours=1, seconds=40)) == 2
        # nobody holds it: measured, not charged; what its sessions had is written
        await pk.set_state(first, "suspended")
        await pk.set_state(second, "stopped")
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(hours=2)) == 2
        assert sum(item["runtime_ms"] for item in recorder.items) == 3_640_000
        async with env.pool.connection() as conn, conn.transaction():
            assert await meter.measure(env.context, conn, recorder, T0 + timedelta(hours=2, seconds=5)) == 0
        # a stopped VM loses its row: the gap until it runs again is free
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (vm,))
        async with env.pool.connection() as conn, conn.transaction():
            await meter.measure(env.context, conn, recorder, T0 + timedelta(hours=3))
        assert await env.rows("SELECT vm_id FROM runner.billing_meter") == []

    run(rig, body)


def test_further_vms_come_from_the_extension_point(rig: Rig, monkeypatch: Any) -> None:
    sid = "01930000-0000-7000-8000-000000000001"

    async def work_vms(_context: Any, _conn: Any) -> list[meter.MeteredVm]:
        return [
            meter.MeteredVm("wvm-1", "work", "large", (sid,)),  # a row from before the sizes in cores
            meter.MeteredVm("wvm-2", "work", None, (sid,), capacity=(6, 12288, 100)),  # sized in cores
        ]

    monkeypatch.setattr(registry, "discover", lambda module, attribute: [("workvm", work_vms), ("x", None)])

    async def body(env: Any) -> None:
        recorder = Recorder()
        async with env.pool.connection() as conn, conn.transaction():
            await meter.measure(env.context, conn, recorder, T0)
            await meter.measure(env.context, conn, recorder, T0 + timedelta(seconds=1))
            await written(conn, recorder)
        assert [(i["vm_id"], i["vm_kind"], i.get("size"), i["runtime_ms"]) for i in recorder.items] == [
            ("wvm-1", "work", "large", 1000),
            ("wvm-2", "work", None, 1000),
        ]
        # without the capacity flag a VM sized in cores still names its capacity; a named size does not
        assert "cpus" not in recorder.items[0]
        assert (recorder.items[1]["cpus"], recorder.items[1]["memory_mib"], recorder.items[1]["disk_gib"]) == (
            6,
            12288,
            100,
        )

    run(rig, body)


def test_the_task_meters_only_on_a_platform_device_of_a_billing_hub(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        await pk.add_session(1, state="working")
        session_env = pk.kit.session_env
        service = SimpleNamespace(env=session_env)
        times = iter([1_700_000_000.0, 1_700_000_010.0, 1_700_000_020.0])
        session_env.wall = lambda: next(times)
        assert await meter.tick(env.context, service) == 0  # no billing section
        session_env.desired = ACTIVE
        assert await meter.tick(env.context, service) == 0  # first sight
        assert await meter.tick(env.context, service) == 0  # measured and kept
        assert [kind for kind, _ in await pk.kit.outbox()].count("runtime") == 0
        # billing switched off: what was measured is written, the rows go, switched on again it starts from then
        session_env.desired = {"billing": {"api": 1, "active": False}}
        assert await meter.tick(env.context, service) == 1
        assert [body["runtime_ms"] for kind, body in await pk.kit.outbox() if kind == "runtime"] == [10_000]
        assert await env.rows("SELECT vm_id FROM runner.billing_meter") == []
        session_env.device_kind = "org"
        assert await meter.tick(env.context, service) == 0

    run(rig, body)


def test_towards_a_hub_of_reservations_every_device_meters_with_the_capacity(rig: Rig) -> None:
    """ADR-477 section 7: `billing.api >= 2` - an org device meters too, also without a price list, and every item
    names the VM's capacity (the workgroup VM's row and the device's VM disk)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        first = await pk.add_session(1, state="working")
        vm = (await pk.vm()).id
        ((cpus, memory),) = await env.rows("SELECT cpus, memory_mib FROM runner.vm WHERE id = %s", vm)
        session_env = pk.kit.session_env
        service = SimpleNamespace(env=session_env)
        times = iter([1_700_000_000.0, 1_700_000_004.0])
        session_env.wall = lambda: next(times)
        session_env.device_kind = "org"
        session_env.desired = {"billing": {"api": 2, "active": False, "orgs": {}}}
        context = SimpleNamespace(config=SimpleNamespace(vm_disk_gib=100))
        assert await meter.tick(context, service) == 0  # first sight
        assert await meter.tick(context, service) == 1  # at once: a hub before `billing.api` 5 takes no combined item
        assert await env.rows("SELECT id FROM runner.billing_item") == []
        item = [body for kind, body in await pk.kit.outbox() if kind == "runtime"][-1]
        assert (item["session_id"], item["vm_id"], item["runtime_ms"]) == (first, vm, 4000)
        assert (item["cpus"], item["memory_mib"], item["disk_gib"]) == (cpus, memory, 15 * cpus)  # ADR-1085 D3

    run(rig, body)


def test_towards_a_hub_of_bearers_every_consumed_capacity_is_recorded_with_its_bearer_and_class(rig: Rig) -> None:
    """Owner rule of 2026-12-14: whenever capacity is consumed it is recorded - towards a hub of `billing.api >= 3`
    every item names its bearer and exactly its ID and the device's class (`body_runtime`): a workgroup VM no session
    holds is borne by its workgroup (`wg_id`). An older hub gets neither."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        first = await pk.add_session(1, state="working")
        vm = (await pk.vm()).id
        ((wg_id,),) = await env.rows("SELECT wg_id::text FROM runner.vm WHERE id = %s", vm)
        session_env = pk.kit.session_env
        service = SimpleNamespace(env=session_env)
        times = iter([1_700_000_000.0, 1_700_000_004.0, 1_700_000_010.0, 1_700_000_012.0])
        session_env.wall = lambda: next(times)
        session_env.device_kind = "org"
        session_env.desired = {"billing": {"api": 5, "active": False, "orgs": {}}}
        context = SimpleNamespace(config=SimpleNamespace(vm_class="M5"))
        assert await meter.tick(context, service) == 0  # first sight
        assert await meter.tick(context, service) == 0
        await pk.set_state(first, "suspended")  # nobody holds the VM now: its workgroup bears it
        assert await meter.tick(context, service) == 1  # what the session had
        session_env.desired = {"billing": {"api": 2, "active": False, "orgs": {}}}
        # an older hub: a VM no session holds is not recorded; what the workgroup had is written
        assert await meter.tick(context, service) == 1
        held, idle = [body for kind, body in await pk.kit.outbox() if kind == "runtime"][-2:]
        assert (held["session_id"], held["bearer_kind"], held["vm_class"]) == (first, "session", "M5")
        assert not {"wg_id", "device_id", "mac_id"} & set(held)
        assert (idle["bearer_kind"], idle["wg_id"], idle["vm_class"]) == ("workgroup", wg_id, "M5")
        assert not {"session_id", "device_id", "mac_id", "org_id", "triggered_by"} & set(idle)  # exactly its ID
        assert (idle["vm_id"], idle["runtime_ms"]) == (vm, 6000)
        # a reserve VM an earlier daemon left, held by no workgroup: this device bears it until it is deleted
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'pool', wg_id = NULL, org_id = NULL WHERE id = %s", (vm,))
        session_env.desired = {"billing": {"api": 5, "active": False, "orgs": {}}}
        session_env.device_id = DEVICE
        times = iter([1_700_000_020.0, 1_700_000_023.0])
        session_env.wall = lambda: next(times)
        assert await meter.tick(context, service) == 0  # from where the older hub's pass left the row (8 s)
        assert await meter.tick(context, service) == 0  # 3 s more
        async with session_env.transaction() as conn:
            assert await written(conn, session_env.outbox) == 1
        left = [body for kind, body in await pk.kit.outbox() if kind == "runtime"][-1]
        assert (left["bearer_kind"], left["device_id"], left["vm_id"]) == ("device", DEVICE, vm)
        assert (left["vm_kind"], left["runtime_ms"]) == ("session", 11_000)

    run(rig, body)


DEVICE = "0193000d-0000-7000-8000-00000000000d"


def test_the_items_of_a_vm_no_session_bears() -> None:
    """A VM no workgroup holds (a login VM) is borne by this device (`device_id`), a dedicated Mac no
    session holds by itself (`mac_id`, its `vm_id`); `triggered_by` only with a session; a Mac names no class."""
    fields = meter._Fields(triggered=True, capacity=True, vm_class="M6", device_id=DEVICE)
    login = meter.MeteredVm("wvm-1", "work", None, (), capacity=(4, 8192, 60), bearer_kind="device")
    [item] = meter._items(login, T0, T0 + timedelta(seconds=2), fields)
    assert (item["bearer_kind"], item["device_id"], item["vm_class"], item["runtime_ms"], item["cpus"]) == (
        "device",
        DEVICE,
        "M6",
        2000,
        4,
    )
    assert not {"session_id", "wg_id", "mac_id", "triggered_by"} & set(item)
    assert meter._items(login, T0, T0 + timedelta(seconds=2), meter._Fields(False, True, None)) == []  # older hub
    unknown = meter._Fields(triggered=False, capacity=True, vm_class="M6")  # no device ID: no device item
    assert meter._items(login, T0, T0 + timedelta(seconds=2), unknown) == []
    mac = meter.MeteredVm("mac-1", "mac", "mac", ("s",), ("u",), capacity=(10, 32768, 1024))
    [item] = meter._items(mac, T0, T0 + timedelta(seconds=1), fields)
    assert "vm_class" not in item  # a Mac is no VM of the device
    assert (item["bearer_kind"], item["session_id"], item["triggered_by"], item["size"], item["cpus"]) == (
        "session",
        "s",
        "u",
        "mac",
        10,
    )
    alone = meter.MeteredVm("mac-2", "mac", "mac", (), bearer_kind="mac")
    [item] = meter._items(alone, T0, T0 + timedelta(seconds=1), fields)
    assert (item["bearer_kind"], item["mac_id"], item["vm_id"]) == ("mac", "mac-2", "mac-2")


def test_a_booked_mac_names_its_booking_only_towards_a_hub_that_takes_it() -> None:
    """ADR-1106, contracts/changes/MAC-BOOKING-RUNTIME.md (Review 2 of #1106, finding 15; Review 2 of #2761): every Mac
    item metered towards a hub of `billing.api >= 4` is marked (`names_booking`), so the hub decides per item."""
    booked = meter.MeteredVm("mac-1", "mac", "mac", ("s",), ("u",), booking_id="b-1")
    task_mac = meter.MeteredVm("mac-2", "mac", "mac", ("s",), ("u",))
    session_vm = meter.MeteredVm("vm-1", "session", "session", ("s",), ("u",))
    taking = meter._Fields(triggered=True, capacity=True, vm_class="M6", device_id=DEVICE, bookings=True)
    [item] = meter._items(booked, T0, T0 + timedelta(seconds=1), taking)
    assert (item["names_booking"], item["booking_id"]) == (True, "b-1")
    [other] = meter._items(task_mac, T0, T0 + timedelta(seconds=1), taking)
    assert other["names_booking"] is True
    assert "booking_id" not in other
    [vm] = meter._items(session_vm, T0, T0 + timedelta(seconds=1), taking)
    assert "names_booking" not in vm  # only a Mac
    assert "booking_id" not in vm
    older = meter._Fields(triggered=True, capacity=True, vm_class="M6", device_id=DEVICE)
    [item] = meter._items(booked, T0, T0 + timedelta(seconds=1), older)
    assert "booking_id" not in item  # an older hub refuses the fields
    assert "names_booking" not in item
    assert (state.bookings({"billing": {"api": 4}}), state.bookings({"billing": {"api": 3}})) == (True, False)
    assert state.BOOKING_API == 4
    assert [state.ticks({"billing": {"api": api}}) for api in (4, 5, 6)] == [False, True, True]
    assert not state.ticks({})


def test_a_vm_without_capacity_names_none() -> None:
    assert meter._capacity(meter.MeteredVm("mac-1", "mac", "mac", ("s",))) == {}
    with_disk = meter.MeteredVm("wvm-1", "work", "large", ("s",), capacity=(8, 16384, 100))
    assert meter._capacity(with_disk) == {"cpus": 8, "memory_mib": 16384, "disk_gib": 100}
    without_disk = meter.MeteredVm("vm-1", "session", None, ("s",), capacity=(2, 4096, None))
    assert meter._capacity(without_disk) == {"cpus": 2, "memory_mib": 4096}


def test_the_daemon_loop() -> None:
    calls: list[str] = []
    stopping = asyncio.Event()

    async def sleep(_seconds: float) -> None:
        if len(calls) >= 2:
            stopping.set()

    class Broken:
        @property
        def env(self) -> Any:
            calls.append("env")
            raise RuntimeError("boom")

    lines: list[str] = []
    log = SimpleNamespace(write=lines.append, flush=lambda: None)
    context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
    found = iter([None, Broken(), Broken()])

    asyncio.run(meter.run(context, lambda _c: next(found)))
    assert lines == ["runner.billing meter_failed error=RuntimeError\n"] * 2
    assert [spec.name for spec in tasks.TASKS] == ["billing_meter"]


def test_a_share_of_zero_milliseconds_is_not_sent(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        for n in (1, 2, 3):
            await pk.add_session(n, state="working")
        recorder = Recorder()
        async with env.pool.connection() as conn, conn.transaction():
            await meter.measure(env.context, conn, recorder, T0)
            await meter.measure(env.context, conn, recorder, T0 + timedelta(milliseconds=2))
            assert await written(conn, recorder) == 2
        assert [item["runtime_ms"] for item in recorder.items] == [1, 1]

    run(rig, body)
