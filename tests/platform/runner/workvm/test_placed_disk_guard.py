"""No disk of a placed work VM goes without a proof in its row (ML-18, `WorkVms._disk_goes`, 13-work-vm.md section
12.2d), over the kit's fake Lima with real PostgreSQL.

The last test walks through every order of a few events by machine. `Ledger` is the hub in it: it holds the state of the
placement as `agent_hub.workplace.store.report` does, and says of every deletion at the moment Lima gets it whether the
hub had given the disk up.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.sync.http import HubRefusal
from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.placed_target import OVER

from .kit import World
from .test_placed_stopped_target import (
    ENDED,
    FIRST,
    SECOND,
    at_the_hub,
    counted,
    kept,
    next_daemon,
    restarted,
    row,
    runs_again,
    stopped,
    told,
    until_then,
)
from .test_placed_vm import AWAY, Reports, carrier, nothing_left, order, over, started, until, world
from .test_remote_calls_stream import ORG, PLACEMENT

__all__ = ["world"]


def breaks_once(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The next use of the function of `records` fails, as with the store away."""
    real, failures = getattr(records, name), [RuntimeError("away")]

    async def broken(*args: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real(*args)

    monkeypatch.setattr(records, name, broken)


@pytest.mark.parametrize("state", ["stopped", "running"])
def test_whoever_deletes_a_disk_without_a_proof_leaves_it(world: World, state: str) -> None:
    """No caller needs to know the rule: neither the deletion nor its last step takes the disk, whatever the reason."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        if state == "stopped":
            target, vm = await stopped(vms, reports)
        else:
            vms.reconciled = True
            target = carrier(vms, reports)
            vm = await started(target, reports)
        for reason in ("placement_ended", "released", "restart", "failed", "session_ended", "idle"):
            assert not await vms.delete(vm, reason=reason)
            assert not await vms._remove(vm, reason=reason)
        assert ((await row(vms, vm)).state, len(world.instances)) == (state, 1)
        assert f"runner.workvm disk_held workvm_id={vm.id} reason=released" in world.logs
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("state", ["stopped", "running"])
def test_a_disk_whose_proof_goes_before_the_mark_stays(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The deletion read a proof, and before it marks the row a start of the placement takes that proof away: the real
    claim finds another row than the one it was judged by, so the VM is not marked and its disk stays."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        if state == "stopped":
            target, vm = await stopped(vms, reports)
        else:
            vms.reconciled = True
            target = carrier(vms, reports)
            # the hub's `running` takes the proof away as well: the first one is stored, and no renewal hears another
            target.report_seconds = 60.0
            vm = await started(target, reports)
            await until(lambda: any("runner.workvm placed_started " in line for line in world.logs))
        db, claim = vms.deps.db, records.claim_placed
        await records.prove(db, vm.id, records.UNSTARTED)
        reason = await records.delete_reason(db, vm.id)
        answers: list[bool] = []

        async def late(*args: Any) -> bool:
            assert await records.starts(db, vm.id, SECOND)
            answers.append(await claim(*args))
            return answers[-1]

        with monkeypatch.context() as patched:
            patched.setattr(records, "claim_placed", late)
            assert not await vms.delete(await row(vms, vm), reason="released")
        assert answers == [False]
        found = await row(vms, vm)
        assert (found.state, found.disk_proof, found.started_attempt) == (state, None, SECOND)
        assert await records.delete_reason(db, vm.id) == reason
        assert len(world.instances) == 1
        assert f"runner.workvm disk_held workvm_id={vm.id} reason=released" in world.logs
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_what_the_hub_says_of_a_disk_is_kept_with_its_attempt(world: World) -> None:
    """An order may be older than a start whose answer was lost: it brings no time back, also not for a later attempt,
    which a runner of before the column may have started (a rollback). A word on an attempt before the last start says
    nothing. The hub's stop of the attempt or a later one names the time. An end stays."""

    async def body(vms: WorkVms) -> None:
        _target, vm = await stopped(vms, Reports())
        db, (first, later) = vms.deps.db, (world.now + timedelta(hours=1), world.now + timedelta(hours=2))

        async def says(state: str, attempt: str, until_time: datetime | None) -> datetime | None:
            await records.named(db, PLACEMENT, state, attempt, until_time)
            return (await row(vms, vm)).kept_until

        assert await records.starts(db, vm.id, FIRST)
        for state, attempt in (("placed", FIRST), ("accepted", FIRST), ("stopped", ""), ("running", "")):
            assert await says(state, attempt, later) is None
        assert await says("stopped", FIRST, first) == first
        # only a `stopped` that counts and names its time says that the time in the row is the hub's
        for heard, state, attempt, time in (
            (True, "stopped", FIRST, first),
            (False, "stopped", "", first),
            (False, "stopped", FIRST, None),
            (False, "accepted", FIRST, first),
        ):
            assert await records.named(db, PLACEMENT, state, attempt, time) is heard
        assert await says("accepted", FIRST, later) == later  # a time that holds only moves on
        assert await says("stopped", FIRST, first) == later
        assert await says("running", FIRST, None) is None
        assert await says("accepted", SECOND, first) is None
        assert await says("stopped", SECOND, first) == first
        assert await says("stopped", SECOND, None) == first
        await records.prove(db, vm.id, records.GONE)
        await records.prove(db, vm.id, records.UNSTARTED)
        assert (await row(vms, vm)).disk_proof == records.GONE
        await records.ended(db, PLACEMENT)
        assert not await records.starts(db, vm.id, SECOND)
        await says("running", SECOND, None)
        assert ((await row(vms, vm)).disk_proof, (await row(vms, vm)).kept_until) == (records.ENDED, first)

    world.run(body)


@pytest.mark.parametrize("finder", ["slot-pass", "reconciliation", "resume"])
def test_an_instance_that_is_gone_is_found_and_its_row_goes(world: World, finder: str) -> None:
    """Lima lists the instance of a kept disk no more. Whoever looks first notes it in the row of that VM, the guard
    lets the row go, and the hub hears that the disk is gone."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        del world.instances[vm.lima_name]
        if finder == "slot-pass":
            assert await vms.slot_pass() == [vm.id]
        elif finder == "reconciliation":
            target = await next_daemon(world, target, reports)
        if finder != "resume":
            assert (await row(vms, vm)).state == "deleted"
        await told(target, kept("placed", FIRST))
        found = await row(vms, vm)
        assert (found.state, found.disk_proof) == ("deleted", records.GONE)
        assert reports.life()[-1] == ("ended", "disk_gone")
        assert [name for name, _ in world.calls].count("clone") == 1
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_pass_that_misses_an_old_vm_proves_nothing_of_the_next_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot pass found the instance of a former start missing and is still looking at the volume. Meanwhile the hub
    says that the placement did not start, the old VM goes, and a new one of the same placement serves. What the pass
    then notes is of the old VM only: the disk of the new one stays."""

    async def body(vms: WorkVms) -> None:
        former = carrier(vms, Reports(accepted=[AWAY] * 10_000))
        former.report_seconds = 60.0
        former.follow([order()])
        async with asyncio.timeout(10):
            while (old := await records.at_placement(vms.deps.db, PLACEMENT)) is None:
                await asyncio.sleep(0.005)
        reports = Reports(ending=["accepted"])
        target = await restarted(world, former, reports)
        target.report_seconds = 60.0
        daemon, looking, seen = target.workvms, asyncio.Event(), asyncio.Event()
        look = daemon.volume_left_since

        async def slow(began: float) -> str | None:
            looking.set()
            await seen.wait()
            return await look(began)

        del world.instances[old.lima_name]
        monkeypatch.setattr(daemon, "volume_left_since", slow)
        passing = asyncio.ensure_future(daemon.slot_pass())
        await asyncio.wait_for(looking.wait(), 10)
        target.follow([order("accepted")])
        await until(lambda: ("started", None) in reports.life())
        (new,) = await records.live(vms.deps.db)
        assert (new.id != old.id, new.placement) == (True, PLACEMENT)
        seen.set()
        await asyncio.wait_for(passing, 10)
        found = await row(daemon, new)
        assert (found.state, found.disk_proof) == ("running", None)
        assert not await daemon.delete(new, reason="failed")
        assert world.instances == {new.lima_name: "Running"}
        await told(target)
        await nothing_left(world, target, new)

    world.run(body)


@pytest.mark.parametrize("broken", ["at_placement", "named"], ids=["lookup", "answer"])
def test_a_first_start_that_cannot_look_or_write_once_leaves_the_disk(
    world: World, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """Review 2 of #3644: the list is from before `started`, the VM ran, and the hub stopped it. The lookup of what is
    left fails once, or the hub's answer `stopped` cannot be stored: the disk stays, and a resume starts it."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        again = at_the_hub(ending=["stopped"], refused=["stopped"])
        target = await restarted(world, former, again)
        target.report_seconds = 60.0
        breaks_once(monkeypatch, broken)
        await told(target, order("accepted"))
        asked = [] if broken == "at_placement" else ENDED[:1]
        assert again.life()[1:] == [*asked, ("refused", "failed")]
        found = await row(target.workvms, vm)
        assert (found.state, found.kept_until, target.kept, target.over) == (
            "stopped",
            again.kept_until,
            {PLACEMENT},
            {},
        )
        assert found.kept_until is not None
        await runs_again(target, again)
        assert [left.id for left in await records.live(vms.deps.db, "running")] == [vm.id]
        assert "delete" not in {name for name, _ in world.calls}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_first_start_that_cannot_look_and_has_no_disk_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        target = carrier(vms, reports)
        target.report_seconds = 60.0
        breaks_once(monkeypatch, "at_placement")
        await told(target, order())
        assert reports.life() == [("refused", "failed")]
        assert (target.over, world.instances) == ({PLACEMENT: None}, {})

    world.run(body)


@pytest.mark.parametrize("restart", [False, True], ids=["same-daemon", "after-a-restart"])
def test_a_late_list_brings_no_time_back_after_a_start_without_an_answer(world: World, restart: bool) -> None:
    """Review 2 of #3644: the hub counted the resume, and its answer was lost. A list from before it still names the
    time of the stop before the resume, the start fails, and the hub takes no refusal of a running VM. That time passes:
    neither the idle pass nor a lack of room takes the disk. The next list settles the start, and its time counts."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        target.report_seconds = 60.0
        end = until_then(vms, world.now)
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds - 60)
        resume = {**kept("placed", FIRST), "kept_until": end}
        reports.script["started"] = [AWAY, HubRefusal(401, "unauthorized")]
        reports.script["refused"] = [HubRefusal(400, "request_invalid")] * 2  # a running VM is never refused
        await told(target, resume)
        found = await row(vms, vm)
        assert (found.state, found.kept_until, found.started_attempt) == ("stopped", None, FIRST)
        reports.kept_until = None  # the hub counted the start
        if restart:
            target = await restarted(world, target, reports)
            target.report_seconds = 60.0
        world.exhausted.add(ORG)
        await told(target, {**resume, "state": "accepted"})
        assert reports.life()[-1] == ("refused", "credit_exhausted")
        assert (await row(vms, vm)).kept_until is None
        world.now = parse_time(end) + timedelta(minutes=1)
        assert await target.workvms.idle_pass() == []
        assert not await target.workvms._drop_one_stopped()
        assert list(world.instances.values()) == ["Stopped"]
        world.exhausted.clear()

        await told(target, {**order("running"), "resumed_at": FIRST})
        assert reports.life()[-1] == ("stopped", "restart")
        settled = (await row(vms, vm)).kept_until
        assert settled is not None
        assert settled == reports.kept_until
        assert await target.workvms.idle_pass() == []
        world.now = settled
        assert await target.workvms.idle_pass() == [vm.id]
        assert world.instances == {}

    world.run(body)


@pytest.mark.parametrize("state", ["running", "stopped"])
def test_an_old_time_counts_only_once_the_word_of_the_hub_is_stored(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """A runner of before the column ran between two of this one and left the time of an earlier stop, which is over.
    The first list says `running` or names the later time, and it cannot be stored: neither the idle pass nor a lack of
    room goes by the old time. The next list is stored, and its time counts."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former, vm = await stopped(vms, reports)
        stale = (await row(vms, vm)).kept_until
        assert stale is not None
        former.report_seconds = 60.0  # no renewal clears the time again: that runner knows no such column
        await runs_again(former, reports)
        await counted(vms, vm)
        world.now = stale + timedelta(minutes=1)
        assert await vms.idle_pass() == [vm.id]
        await records.update(vms.deps.db, vm.id, kept_until=stale)

        target = await restarted(world, former, at_the_hub())
        listed = {**order("running"), "resumed_at": FIRST}
        if state == "stopped":
            listed = {**kept(attempt=FIRST), "kept_until": until_then(vms, world.now)}
        breaks_once(monkeypatch, "named")
        await told(target, listed)
        assert f"runner.workvm placed_failed placement_id={PLACEMENT} error=RuntimeError" in world.logs
        assert (await row(vms, vm)).kept_until == stale
        assert await target.workvms.idle_pass() == []
        assert not await target.workvms._drop_one_stopped()
        assert list(world.instances.values()) == ["Stopped"]

        await told(target, listed)
        settled = (await row(vms, vm)).kept_until
        assert settled == parse_time(until_then(vms, world.now))
        assert await target.workvms.idle_pass() == []
        world.now = settled
        assert await target.workvms.idle_pass() == [vm.id]
        assert world.instances == {}

    world.run(body)


# -- every order of a few events ---------------------------------------------------------------------------------------

LENGTH = 3
"""How many events follow each beginning (`BEGINNINGS`), in every order and with repetitions."""
RESUME_WITHIN = timedelta(minutes=5)
"""As `agent_hub.workplace.store.RESUME_WITHIN`."""


class Ledger(Reports):
    """The hub's row of one placement. `fault` spoils the next answer: `lost` - it is counted and never arrives, and the
    try after it is refused -, or `late` - the session stops the VM while the answer is on its way. The renewals of the
    lease are spared, because they come at any time."""

    def __init__(self, world: World, keep: timedelta) -> None:
        super().__init__()
        self.world, self.keep = world, keep
        self.state, self.attempt, self.resumes = "placed", "", 0
        self.resumed = world.now
        self.fault: str | None = None
        self.fault_at: str | None = None
        self.serving: WorkVms | None = None
        """The daemon that heard `running` to its `started` last."""
        self.ran: set[str] = set()
        """The instances the hub counted as running once."""
        self.wrong: list[str] = []
        self.lists: list[dict[str, Any]] = []
        self.now_is("placed")

    def now_is(self, state: str) -> None:
        self.state = state
        if state != "running":
            self.serving = None
        entry = order(state)
        if self.kept_until is not None:
            entry["kept_until"] = format_time(self.kept_until)
        if self.attempt:
            entry["resumed_at"] = self.attempt
        self.lists.append(entry)

    def expired(self) -> bool:
        return self.kept_until is not None and self.world.now >= self.kept_until

    def tick(self) -> None:
        """What the hub's jobs do by the time."""
        if self.state in ("placed", "accepted") and self.kept_until and self.world.now - self.resumed > RESUME_WITHIN:
            self.now_is("stopped")
        if self.state == "stopped" and self.expired():
            self.state = "cancelled"

    def desired(self) -> list[dict[str, Any]]:
        self.tick()
        return [] if self.state in OVER else [self.lists[-1]]

    def earlier(self) -> list[dict[str, Any]]:
        """The newest list from before a start was counted."""
        return [entry for entry in self.lists if entry["state"] == "accepted"][-1:] or self.lists[:1]

    def session(self) -> None:
        """The session stops its VM, or needs it again."""
        self.tick()
        if self.state == "stopped":
            self.resumes += 1
            self.attempt, self.resumed = f"2026-12-27T12:00:00.{self.resumes:03d}Z", self.world.now
            self.now_is("placed")
        elif self.state == "running":
            self.kept_until = self.world.now + self.keep
            self.now_is("stopped")

    def deleted(self, _world: World, name: str) -> None:
        """Lima deletes the instance: right only when the hub had given its disk up, or it never ran for it."""
        if name in self.ran and self.state not in OVER and not self.expired():
            self.wrong.append(f"deleted while {self.state} {self.attempt}")

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.seen.append(dict(body))
        event = body["event"]
        fault: str | None = None
        if event != "alive" and self.fault_at in (None, event):
            fault, self.fault, self.fault_at = self.fault, None, None
        if fault == "refused":
            raise HubRefusal(401, "unauthorized")
        state = self.reported(event, body.get("resumed_at") or "")
        answer = {"state": state}
        if state == "stopped" and self.kept_until is not None:
            answer["kept_until"] = format_time(self.kept_until)
        if fault == "lost":
            self.fault, self.fault_at = "refused", event
            raise AWAY
        if event == "started" and state == "running":
            self.serving = self.vms
        if fault == "late" and self.state == "running":
            self.session()
        return answer

    def reported(self, event: str, attempt: str) -> str:
        """The state after the report, as the hub's `report` answers it."""
        self.tick()
        if self.state in OVER:
            return self.state
        if attempt != self.attempt:
            return "stopped"
        if event == "ended":
            if self.ran & self.world.instances.keys():
                self.wrong.append(f"reported gone while {self.state} {self.attempt}")
            self.state = "ended"
            return self.state
        if self.state == "stopped":
            return self.state
        live = self.state
        if event in ("stopped", "refused") and (live == "running") != (event == "stopped"):
            raise HubRefusal(400, "request_invalid")
        if event == "stopped":
            self.session()
        elif event == "refused" and self.kept_until is not None:
            self.now_is("stopped")
        elif event == "refused":
            self.state = "refused"
        elif event == "ending" and live == "running":
            self.state = "ended"
        elif event == "accepted" and live == "placed":
            self.now_is("accepted")
        elif event == "started" and live == "accepted":
            self.kept_until = None
            self.ran |= {name for name, status in self.world.instances.items() if status == "Running"}
            self.now_is("running")
        return self.state


class Device:
    """The device under test and what can happen to it (`EVENTS`)."""

    def __init__(self, world: World, vms: WorkVms, broken: dict[str, bool]) -> None:
        self.world, self.broken, self.db = world, broken, vms.deps.db
        self.keep = timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        self.hub = Ledger(world, self.keep)
        world.on_delete = self.hub.deleted
        vms.reconciled = True
        self.target = carrier(vms, self.hub)

    async def follow(self, orders: list[dict[str, Any]]) -> None:
        """The device takes the list, and what it began came to its end or serves the VM."""
        target, hub = self.target, self.hub
        target.follow(orders)

        def rests() -> bool:
            serves = hub.serving is target.workvms and hub.state == "running"
            return serves or all(task.done() for task in target.tasks.values())

        await until(rests)
        if target.clearing is not None:
            await target.clearing

    async def current_list(self) -> None:
        await self.follow(self.hub.desired())

    async def late_list(self) -> None:
        """A list from before the last start was counted arrives, and the device could not start the VM now."""
        self.world.exhausted.add(ORG)
        await self.follow(self.hub.earlier())
        self.world.exhausted.discard(ORG)

    async def lost_answer(self) -> None:
        self.hub.fault = "lost"

    async def late_answer(self) -> None:
        self.hub.fault = "late"

    async def read_fails(self) -> None:
        self.broken["read"] = True

    async def write_fails(self) -> None:
        self.broken["write"] = True

    async def restart(self) -> None:
        self.target = await next_daemon(self.world, self.target, self.hub)

    async def session(self) -> None:
        self.hub.session()

    async def time(self) -> None:
        self.world.now += self.keep + timedelta(minutes=1)

    async def happens(self, event: str) -> None:
        """One event, then what the device does by itself at any time: its idle pass and a start that lacks room."""
        await getattr(self, event)()
        await self.passes()

    async def passes(self) -> None:
        await self.target.workvms.idle_pass()
        await self.target.workvms._drop_one_stopped()

    async def comes_to_rest(self) -> None:
        """The hub is reachable, nothing fails, and nobody uses the VM: everything ends by the time alone."""
        self.hub.fault = self.hub.fault_at = None
        self.broken.clear()
        async with asyncio.timeout(20):
            while self.hub.state not in OVER or self.world.instances or await records.live(self.db):
                await self.current_list()
                await self.passes()
                await self.time()
                await asyncio.sleep(0.001)
        await self.current_list()
        await over(self.target)


EVENTS = (
    "current_list",
    "late_list",
    "lost_answer",
    "late_answer",
    "read_fails",
    "write_fails",
    "restart",
    "session",
    "time",
)


async def runs(device: Device) -> None:
    """The VM serves its session."""
    await device.current_list()
    assert device.hub.state == "running"


async def stopped_while_away(device: Device) -> None:
    """The hub stopped the VM while the runner restarted: a late list is one from before its first `started`."""
    await runs(device)
    device.hub.session()
    await device.restart()


async def resumes(device: Device) -> None:
    """The session needs its stopped VM again, one minute before the disk's time is over."""
    await runs(device)
    device.hub.session()
    await device.current_list()
    device.world.now += device.keep - timedelta(minutes=1)
    device.hub.session()


async def resumed_unheard(device: Device) -> None:
    """The hub counted that resume, and the device never heard it."""
    await resumes(device)
    device.hub.fault, device.hub.fault_at = "lost", "started"
    await device.current_list()
    assert (device.hub.state, device.hub.serving) == ("running", None)
    assert all(task.done() for task in device.target.tasks.values())


BEGINNINGS: tuple[Callable[[Device], Any], ...] = (runs, stopped_while_away, resumes, resumed_unheard)


@pytest.mark.parametrize("first", EVENTS)
@pytest.mark.parametrize("begins", BEGINNINGS, ids=lambda begins: begins.__name__)
def test_no_order_of_events_takes_a_disk_without_a_proof_and_none_stays_for_ever(
    world: World, monkeypatch: pytest.MonkeyPatch, begins: Callable[[Device], Any], first: str
) -> None:
    """After every event no disk went that the hub had not given up, and none was reported gone that is there. In the
    end, with the hub reachable, nothing is left."""
    broken: dict[str, bool] = {}

    def fails(name: str, kind: str) -> None:
        real = getattr(records, name)

        async def access(*args: Any) -> Any:
            if broken.pop(kind, False):
                raise RuntimeError("away")
            return await real(*args)

        monkeypatch.setattr(records, name, access)

    fails("at_placement", "read")
    for name in ("named", "prove", "ended", "starts", "claim_placed"):
        fails(name, "write")

    async def body(vms: WorkVms) -> None:
        for rest in itertools.product(EVENTS, repeat=LENGTH - 1):
            device = Device(world, WorkVms(world.deps(vms.deps.db)), broken)
            hub = device.hub
            await begins(device)
            for count, event in enumerate((first, *rest), 1):
                await device.happens(event)
                assert hub.wrong == [], (first, *rest)[:count]
            try:
                await device.comes_to_rest()
            except TimeoutError:
                left = await records.live(vms.deps.db)
                raise AssertionError(f"stays after {(first, *rest)}: hub {hub.state}, {left}") from None
            assert hub.wrong == [], (first, *rest)
            assert (world.instances, await records.live(vms.deps.db)) == ({}, []), (first, *rest)

    world.run(body)
