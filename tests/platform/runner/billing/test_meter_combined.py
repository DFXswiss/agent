"""U-RUN-billing (ADR-062 section 3, combined items): the meter measures every tick and writes few `runtime` items. They
hold every tick as one item per tick gave it, so whatever the hub divides them by comes out the same; a crash between or
within ticks loses and doubles nothing, 60 sessions on one device send less than a tenth of the items, and a hub that
does not take the ticks gets an item per tick."""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.billing import ticks
from agent_hub.consumption import prices
from agent_hub.costs.record import hour_parts
from agent_runner import registry
from agent_runner.billing import meter
from agent_runner.sessions.records import time_text

from ..prompts.kit import run, setup
from ..reconcile.rig import Rig
from .test_meter import ACTIVE, T0, Recorder
from .test_meter_triggered import SCHEMAS

TICK = timedelta(seconds=meter.TICK_S)
CPUS = (4, 8192, 60)
FIELDS = meter._Fields(triggered=True, capacity=True, vm_class="M6", device_id="d", bookings=True)


class Device:
    """A device whose running VMs the test sets, metered as the daemon does and, beside it, with one item per holder
    and tick, as before the items were combined (`before`)."""

    def __init__(self, env: Any, monkeypatch: Any) -> None:
        self.env = env
        self.vms: list[meter.MeteredVm] = []
        self.sent = Recorder()
        self.before: list[dict[str, Any]] = []
        self.combined = True
        """The hub takes the ticks of an item (`billing.api` 5)."""
        self._through: dict[str, datetime] = {}

        async def source(_context: Any, _conn: Any) -> list[meter.MeteredVm]:
            return self.vms

        monkeypatch.setattr(registry, "discover", lambda module, attribute: [("x", source)])

    async def tick(self, now: datetime) -> int:
        through = {vm.vm_id: self._through.get(vm.vm_id, now) for vm in self.vms}
        for vm in self.vms:
            for begin, end in meter.pieces(through[vm.vm_id], now):
                self.before.extend(meter._items(vm, begin, end, FIELDS))
        self._through = {vm.vm_id: now for vm in self.vms}
        async with self.env.pool.connection() as conn, conn.transaction():
            return await meter.measure(
                self.env.context,
                conn,
                self.sent,
                now,
                triggered=True,
                capacity=True,
                vm_class="M6",
                device_id="d",
                bookings=True,
                combined=self.combined,
            )

    async def stop(self, now: datetime) -> None:
        """Every VM stops; the ticks after it write what is left."""
        self.vms = []
        while await self.tick(now):
            now += TICK
        assert await self.env.rows("SELECT id FROM runner.billing_item") == []


def vm(name: str, *holders: tuple[str, str | None]) -> meter.MeteredVm:
    sessions, persons = tuple(s for s, _ in holders), tuple(p for _, p in holders)
    return meter.MeteredVm(name, "session", None, sessions, persons, CPUS, "workgroup", "wg")


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def in_ticks(item: dict[str, Any]) -> list[ticks.Tick]:
    """The ticks of an item, as the hub reads them."""
    found = ticks.of(moment(item["from"]), moment(item["to"]), item["runtime_ms"], item.get("ticks"))
    assert found is not None, item
    assert sum(tick.runtime_ms for tick in found) == item["runtime_ms"]
    return found


def by_tick(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Every tick the items hold, with all they say about it."""
    return sorted((*tick, *meter._bearing(item, 0)) for item in items for tick in in_ticks(item))


def by_hour(items: list[dict[str, Any]]) -> Counter[tuple[Any, ...]]:
    """The milliseconds per VM, bearer, person and hour, split as the hub's cost figures split them."""
    sums: Counter[tuple[Any, ...]] = Counter()
    for item in items:
        for hour, part in hour_parts(item["runtime_ms"], moment(item["from"]), moment(item["to"])):
            sums[item["vm_id"], item.get("session_id"), item.get("triggered_by"), hour] += part
    return sums


def by_booking_hour(items: list[dict[str, Any]]) -> Counter[tuple[Any, ...]]:
    """The milliseconds per VM, bearer, person and hour of the end, which decides the price and the day of a charge."""
    sums: Counter[tuple[Any, ...]] = Counter()
    for item in items:
        sums[item["vm_id"], item.get("session_id"), item.get("triggered_by"), item["to"][:13]] += item["runtime_ms"]
    return sums


def test_the_sums_per_session_person_and_hour_equal_those_of_an_item_per_tick(rig: Rig, monkeypatch: Any) -> None:
    """Sessions that start, stop, idle, share a VM and change the person, over two full hours and midnight."""

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        chance = random.Random(20261231)  # the same course in every run
        held: dict[str, dict[str, str | None]] = {name: {} for name in ("vm-1", "vm-2", "vm-3")}
        running = {"vm-1", "vm-2"}
        now = datetime(2026, 11, 21, 22, 55, 1, 7000, tzinfo=UTC)
        end = now + timedelta(minutes=70)
        while now < end:
            if chance.random() < 0.05:  # a session starts on a VM, or lets go of it
                name, session = chance.choice(sorted(held)), f"s-{chance.randrange(6)}"
                if held[name].pop(session, "absent") == "absent":
                    held[name][session] = chance.choice(["alice", "bob", None])
            if chance.random() < 0.05:  # another person instructs a session
                holders = held[chance.choice(sorted(held))]
                for session in sorted(holders)[:1]:
                    holders[session] = chance.choice(["alice", "bob"])
            if chance.random() < 0.01:  # a VM stops or runs again
                running ^= {chance.choice(sorted(held))}
            device.vms = [vm(name, *sorted(held[name].items())) for name in sorted(running)]
            await device.tick(now)
            now += TICK + timedelta(milliseconds=chance.randrange(0, 90))
        await device.stop(now)
        assert len({key[3] for key in by_hour(device.before)}) == 3
        assert by_hour(device.sent.items) == by_hour(device.before)
        assert by_booking_hour(device.sent.items) == by_booking_hour(device.before)
        assert by_tick(device.sent.items) == by_tick(device.before)
        assert len(device.sent.items) < len(device.before) / 2  # also with a change every few ticks
        for item in device.sent.items:
            length = (moment(item["to"]) - moment(item["from"])) / timedelta(milliseconds=1)
            assert 0 < item["runtime_ms"] <= length <= meter.MAX_ITEM_MS

    run(rig, body)


@pytest.mark.parametrize("start", [T0, T0 - timedelta(minutes=5)])
def test_sixty_sessions_send_less_than_a_tenth_of_the_items(rig: Rig, monkeypatch: Any, start: datetime) -> None:
    """60 sessions on one device for ten minutes, within an hour and over a full hour: 7,200 items before."""

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [vm(f"vm-{n}", *((f"s-{n}-{part}", "alice") for part in range(3))) for n in range(20)]
        most = 0
        for step in range(121):
            most = max(most, await device.tick(start + step * TICK))
        during = len(device.sent.items)
        await device.stop(start + 121 * TICK)
        size = [len(json.dumps(items)) for items in (device.before, device.sent.items)]
        print(f"items: {len(device.before)} before, {during} after, {len(device.sent.items)} with the end")
        print(f"bytes of their bodies: {size[0]} before, {size[1]} after")
        assert len(device.before) == 7200
        assert len(device.sent.items) <= 720
        assert size[1] < size[0] / 5
        assert most <= meter.MAX_ITEMS
        assert by_tick(device.sent.items) == by_tick(device.before)

    run(rig, body)


def test_a_crash_between_or_within_ticks_loses_and_doubles_nothing(rig: Rig, monkeypatch: Any) -> None:
    """The daemon's tick with the real outbox: a tick that fails after its last statement leaves nothing behind, and
    the next one measures from where the last complete one ended."""
    combine = meter._combine

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(1, state="working")
        session_env = pk.kit.session_env
        session_env.desired = ACTIVE
        clock = {"now": T0.timestamp()}
        session_env.wall = lambda: clock["now"]
        service = SimpleNamespace(env=session_env)
        crash = {"on": False, "wrote": 0}

        async def failing(*args: Any, **options: Any) -> int:
            written = await combine(*args, **options)
            if crash["on"]:
                crash["wrote"] += written
                raise RuntimeError("the daemon died")
            return written

        monkeypatch.setattr(meter, "_combine", failing)
        # ticks 24 and 25 would write the first item: both die, as do two that only measure
        for step in range(60):
            crash["on"] = step in {3, 24, 25, 40}
            clock["now"] = (T0 + step * TICK).timestamp()
            if crash["on"]:
                with pytest.raises(RuntimeError):
                    await meter.tick(env.context, service)
            else:
                await meter.tick(env.context, service)
        assert crash["wrote"] == 2  # an item was in the outbox of the transaction that died, twice
        crash["on"] = False
        # an older hub that switched billing off: the nine ticks measured since are written, one by one
        session_env.desired = {"billing": {"api": 1, "active": False}}
        assert await meter.tick(env.context, service) == 9
        items = [found for kind, found in await pk.kit.outbox() if kind == "runtime"]
        # the tick after a crash holds the time of those that died, so the two items have 23 ticks: 130 s and 120 s
        assert [len(item.get("ticks", [])) for item in items] == [23, 23, *[0] * 9]
        assert [item["runtime_ms"] for item in items[:2]] == [130_000, 120_000]
        assert all(SCHEMAS.errors("outbox/objects.json#/$defs/body_runtime", item) == [] for item in items)
        assert {item["session_id"] for item in items} == {sid}
        assert [items[0]["from"], *(item["to"] for item in items)] == [
            *(item["from"] for item in items),
            time_text((T0 + 59 * TICK).timestamp()),
        ]
        assert sum(item["runtime_ms"] for item in items) == 59 * 5000
        assert await env.rows("SELECT id FROM runner.billing_item") == []

    run(rig, body)


def test_an_item_ends_with_what_it_measures_and_how_many_share_it(rig: Rig, monkeypatch: Any) -> None:
    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [vm("vm-1", ("a", "alice"))]
        assert [await device.tick(T0 + step * TICK) for step in range(3)] == [0, 0, 0]
        device.vms = [vm("vm-1", ("a", "alice"), ("b", "bob"))]  # another session joins: a has half of the time now
        assert [await device.tick(T0 + step * TICK) for step in (3, 4)] == [1, 0]
        device.vms = [vm("vm-1", ("a", "bob"), ("b", "bob"))]  # another person: a's item is written, b's goes on
        assert await device.tick(T0 + 5 * TICK) == 1
        device.vms = [vm("vm-1", ("b", "bob"))]  # a lets go of the VM
        assert await device.tick(T0 + 6 * TICK) == 2
        device.vms = []  # the VM stops
        assert await device.tick(T0 + 7 * TICK) == 1
        found = [(i["session_id"], i["triggered_by"], i["runtime_ms"]) for i in device.sent.items]
        assert found[:2] == [("a", "alice", 10_000), ("a", "alice", 5000)]
        assert sorted(found[2:4]) == [("a", "bob", 2500), ("b", "bob", 7500)]
        assert found[4:] == [("b", "bob", 5000)]

    run(rig, body)


def mac(name: str, *sessions: str) -> meter.MeteredVm:
    return meter.MeteredVm(name, "mac", "mac", sessions, ("alice",) * len(sessions), (10, 32768, 1024))


def test_a_price_or_a_minimum_divides_the_items_as_it_divides_an_item_per_tick(rig: Rig, monkeypatch: Any) -> None:
    """The hub divides an item where a price begins or a Mac's minimum period ends. Wherever such a moment lies, on a
    tick or within one, each session has to the millisecond what an item per tick gives it, also when the ticks are not
    of one length: 12 of 5,001 ms and 12 of 5,000 ms, by two holders, are no 24 of 5,000.5 ms."""

    def after(items: list[dict[str, Any]], border: datetime) -> Counter[tuple[str, str]]:
        """The milliseconds per VM and session after `border`, divided as the hub does."""
        sums: Counter[tuple[str, str]] = Counter()
        for item in items:
            begin, end = moment(item["from"]), moment(item["to"])
            periods = [(0, begin, border), (1, border, end)] if begin < border < end else [(0, begin, end)]
            parts = prices.spread(in_ticks(item), periods)
            if end > border:
                sums[item["vm_id"], item["session_id"]] += sum(tick.runtime_ms for tick in parts[-1])
        return sums

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        holders = [("a",), ("a", "b"), ("a", "b", "c"), ("a", "b"), ("a",)]
        now, moments = T0, []
        for step in range(50):
            device.vms = [mac("mac-1", *holders[step // 5 % 5]), vm("vm-1", ("a", "alice"), ("b", "alice"))]
            await device.tick(now)
            moments.append(now)
            now += timedelta(milliseconds=5001 if step % 24 < 12 else 5000)
        await device.stop(now)
        assert len(device.sent.items) < len(device.before) / 4
        for tick in moments:
            for border in (tick, tick + timedelta(milliseconds=1300)):
                assert after(device.sent.items, border) == after(device.before, border), border

    run(rig, body)


def test_a_hub_that_does_not_take_the_ticks_gets_an_item_per_tick(rig: Rig, monkeypatch: Any) -> None:
    """An older hub refuses the field `ticks` and could only guess how a combined item is made up. So it gets what it
    got before the items were combined, without the limit of a tick, and so does a hub that went back to an older
    release while items were kept."""

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.combined = False
        device.vms = [vm(f"vm-{n:02}", ("a", "alice"), ("b", "bob"), ("c", None)) for n in range(5)]
        assert [await device.tick(T0 + step * TICK) for step in range(3)] == [0, 15, 15]
        assert device.sent.items == device.before
        device.combined = True
        assert [await device.tick(T0 + step * TICK) for step in range(3, 6)] == [0, 0, 0]
        device.combined = False
        assert await device.tick(T0 + 6 * TICK) == 60  # the three ticks kept and this one
        assert await env.rows("SELECT id FROM runner.billing_item") == []

        def in_order(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return sorted(items, key=lambda item: (item["from"], item["vm_id"], item["session_id"]))

        assert in_order(device.sent.items) == in_order(device.before)

    run(rig, body)


def test_the_first_interval_of_a_mac_never_waits_behind_other_items(rig: Rig, monkeypatch: Any) -> None:
    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [vm(f"vm-{n}", ("s", "alice")) for n in range(12)]
        for step in range(3):
            await device.tick(T0 + step * TICK)
        device.vms = [mac(f"mac-{n:02}", f"s-{n:02}") for n in range(12)]  # twelve VMs stop, twelve Macs begin
        assert await device.tick(T0 + 3 * TICK) == meter.MAX_ITEMS  # a Mac is seen for the first time, measured next
        device.sent.items.clear()
        assert await device.tick(T0 + 4 * TICK) == 12
        assert sorted(item["vm_id"] for item in device.sent.items) == [f"mac-{n:02}" for n in range(12)]
        device.sent.items.clear()
        assert await device.tick(T0 + 5 * TICK) == 2  # the two VMs that waited
        assert {item["vm_kind"] for item in device.sent.items} == {"session"}

    run(rig, body)


def test_a_mac_metered_before_the_update_is_written_at_once_and_only_once(rig: Rig, monkeypatch: Any) -> None:
    """Its meter row has no `began`, so the runner cannot know whether its booking has begun."""

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [mac("mac-1", "a")]
        await device.tick(T0)
        async with env.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE runner.billing_meter SET began = NULL")
        assert [await device.tick(T0 + step * TICK) for step in range(1, 5)] == [1, 0, 0, 0]

    run(rig, body)


@pytest.mark.parametrize("older", ["sharers = DEFAULT", "body = body - 'ticks'"])
def test_an_item_kept_since_before_the_sharers_or_the_ticks_is_written_as_it_is(
    rig: Rig, monkeypatch: Any, older: str
) -> None:
    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [vm("vm-1", ("a", "alice"))]
        for step in range(3):
            await device.tick(T0 + step * TICK)
        async with env.pool.connection() as conn, conn.transaction():
            await conn.execute(f"UPDATE runner.billing_item SET {older}")
        assert [await device.tick(T0 + step * TICK) for step in (3, 4)] == [1, 0]
        await device.stop(T0 + 5 * TICK)
        assert [item["runtime_ms"] for item in device.sent.items] == [10_000, 10_000]
        whole = [[5000, 5000], [5000, 5000]]
        assert [item.get("ticks") for item in device.sent.items] == [None if "ticks" in older else whole, whole]

    run(rig, body)


def test_the_first_interval_of_a_mac_is_written_at_once(rig: Rig, monkeypatch: Any) -> None:
    """It starts a member's booking, which can be cancelled until then (`agent_hub.macbooking.outbox`)."""

    async def body(env: Any) -> None:
        device = Device(env, monkeypatch)
        device.vms = [meter.MeteredVm("mac-1", "mac", "mac", ("a",), ("alice",), (10, 32768, 1024), booking_id="b-1")]
        written = [await device.tick(T0 + step * TICK) for step in range(26)]
        assert [step for step, count in enumerate(written) if count] == [1, 25]
        assert [(i["booking_id"], i["runtime_ms"]) for i in device.sent.items] == [("b-1", 5000), ("b-1", 120_000)]

    run(rig, body)
