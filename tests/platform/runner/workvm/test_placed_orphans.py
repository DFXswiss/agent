"""No placement of a work VM outlives this device's record of it (ML-18, `agent_runner.workvm.placed_source`): an end
without a VM row is kept until the hub took it, a start given up with its VM running ends a VM nobody else knows, and
the device lists the placements it holds - only once it announced `work.placed`.

The kit and `HubSide` are those of `test_placed_source.py`, on a real runner store.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync import runtime as sync_runtime
from agent_runner.sync.http import HubRefusal
from agent_runner.workvm import records, service
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import InUse, WorkVms
from agent_runner.workvm.placed_source import PlacedSource

from .kit import SESSION, TASK, World, session
from .test_placed_source import ID, OTHER, HubSide, answer, live_session, recorded, rows, wire, world
from .test_remote_calls_stream import PLACEMENT

__all__ = ["world"]

THIRD = "0193002d-0000-7000-8000-0000000000d3"


class Listing(HubSide):
    """`HubSide` that also takes the list of the held placements (`lists`), answers `forgotten` and `words` to it, and
    refuses it with `list_refusal` while that is set. `on_list` runs before the answer."""

    def __init__(self, *answers: Any, standing: Any = None) -> None:
        super().__init__(*answers, standing=standing)
        self.lists: list[list[str]] = []
        self.forgotten: list[str] = []
        self.list_refusal: Exception | None = None
        self.words: dict[str, tuple[str, str | None]] | None = None
        """How the named placements stand; None for a hub from before `standing`."""
        self.on_list: Callable[[], Coroutine[Any, Any, None]] | None = None

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if "held" not in body:
            return await super().post(path, body)
        assert (path, list(body)) == ("/v1/device/work-placements/cancel", ["held"])
        self.lists.append(list(body["held"]))
        if self.list_refusal is not None:
            raise self.list_refusal
        if self.on_list is not None:
            await self.on_list()
        if self.words is None:
            return {"ended": self.forgotten}
        named = {placement: word for placement, word in self.words.items() if placement in body["held"]}
        standing = [
            {"placement_id": placement, "placement_state": state, "reason": reason}
            for placement, (state, reason) in named.items()
        ]
        return {"ended": self.forgotten, "standing": standing}


async def _given_up_without_a_row(world: World, vms: WorkVms, hub: HubSide) -> None:
    """A start whose placement never got a row: another VM of the scope came first."""

    async def another() -> None:
        await recorded(vms, remote_placement=OTHER)

    hub.on_poll = {1: another}
    wire(world, vms, hub)
    with pytest.raises(OperationFailed):
        await vms.request(session(), {"cpus": 4})


@pytest.mark.parametrize("silence", [HubRefusal(503, "unavailable"), ConnectionError("no hub")])
def test_an_end_without_a_row_is_told_again_after_a_restart(world: World, silence: Exception) -> None:
    live_session(world)

    async def before(vms: WorkVms) -> None:
        hub = HubSide(answer("placed"))
        hub.refusal = silence
        await _given_up_without_a_row(world, vms, hub)
        assert await records.placement_ends(vms.deps.db) == [(PLACEMENT, "stopped")]

    async def after(vms: WorkVms) -> HubSide:
        hub = HubSide(standing=answer("running", OTHER))
        placed = wire(world, vms, hub)
        hub.refusal = silence
        assert await placed.settle(vms) == []
        assert await records.placement_ends(vms.deps.db) == [(PLACEMENT, "stopped")]
        hub.refusal = None
        assert await placed.settle(vms) == []
        assert await records.placement_ends(vms.deps.db) == []
        assert await placed.settle(vms) == []
        return hub

    world.run(before)
    assert world.run(after).cancelled == [(PLACEMENT, "stopped")]  # told once more, then never again
    assert rows(world) == [("running", None, OTHER, True)]


def test_an_end_the_hub_takes_at_once_leaves_no_record(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"))
        await _given_up_without_a_row(world, vms, hub)
        assert await records.placement_ends(vms.deps.db) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]


def test_the_first_reason_of_an_end_stays(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        for reason in ("stopped", "restart"):
            await records.placement_end_add(vms.deps.db, PLACEMENT, reason, vms.deps.now())
        assert await records.placement_ends(vms.deps.db) == [(PLACEMENT, "stopped")]

    world.run(body)


by_scope = pytest.mark.parametrize(
    ("scope", "cancelled", "left"),
    [
        ("run", [(PLACEMENT, "stopped")], ("deleted", "failed", PLACEMENT, False)),
        ("browser", [(PLACEMENT, "stopped")], ("deleted", "failed", PLACEMENT, False)),
        ("session", [], ("running", None, PLACEMENT, True)),
    ],
    ids=["run", "browser", "session"],
)
"""Only the start knew a run's or a browser's VM; a session's VM of an explicit request stays for its next call or the
idle end."""


@by_scope
def test_a_start_given_up_with_its_vm_running_ends_a_vm_only_it_knew(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str, cancelled: list[Any], left: tuple[Any, ...]
) -> None:
    """The start fails between the hub's word that the VM runs and its caller. A session's VM stays for its next call or
    the idle end, as one of this device does."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        wire(world, vms, hub)

        async def fails(*_args: Any) -> None:
            raise OperationFailed("timeout", retryable=True)

        monkeypatch.setattr(vms, "_decided", fails)
        with pytest.raises(OperationFailed):
            await vms.obtain(session(), scope=scope, cpus=4)
        return hub

    assert world.run(body).cancelled == cancelled
    assert rows(world) == [left]


class Closing(HubSide):
    """`HubSide` whose close of a ticket runs `on_close` first: by then the hub has said that the VM runs."""

    def __init__(self, on_close: Callable[[], Coroutine[Any, Any, None]]) -> None:
        super().__init__(answer("placed"), answer("running"))
        self.on_close = on_close

    async def start(self, body: Mapping[str, Any]) -> Any:
        if body["action"] == "close":
            await self.on_close()
        return await super().start(body)


async def _cancelled_at(vms: WorkVms, entered: asyncio.Event, scope: str) -> None:
    """The start is cancelled once `entered` is set, while its VM runs and its caller does not have it yet."""
    pending = asyncio.create_task(vms.obtain(session(), scope=scope, cpus=4))
    await entered.wait()
    assert [vm.state for vm in await records.placed(vms.deps.db)] == ["running"]
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending


@by_scope
def test_a_start_cancelled_while_its_ticket_closes_ends_a_vm_only_it_knew(
    world: World, scope: str, cancelled: list[Any], left: tuple[Any, ...]
) -> None:
    async def body(vms: WorkVms) -> HubSide:
        entered = asyncio.Event()

        async def hang() -> None:
            entered.set()
            await asyncio.Event().wait()

        hub = Closing(hang)
        wire(world, vms, hub)
        await _cancelled_at(vms, entered, scope)
        return hub

    assert world.run(body).cancelled == cancelled
    assert rows(world) == [left]


@by_scope
def test_a_start_withdrawn_once_its_vm_runs_ends_a_vm_only_it_knew(
    world: World, scope: str, cancelled: list[Any], left: tuple[Any, ...]
) -> None:
    """The session leaves this device while the ticket closes."""

    async def body(vms: WorkVms) -> HubSide:
        async def leaves() -> None:
            vms.deps.moves.leaving[SESSION] = TASK

        hub = Closing(leaves)
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope=scope, cpus=4)
        assert caught.value.code == "device_short"
        return hub

    assert world.run(body).cancelled == cancelled
    assert rows(world) == [left]


@by_scope
def test_a_start_cancelled_while_its_volume_opens_ends_a_vm_only_it_knew(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str, cancelled: list[Any], left: tuple[Any, ...]
) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        wire(world, vms, hub)
        entered = asyncio.Event()

        async def hang(*_args: Any) -> None:
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(vms, "open_volume", hang)
        await _cancelled_at(vms, entered, scope)
        return hub

    assert world.run(body).cancelled == cancelled
    assert rows(world) == [left]


def test_a_start_cancelled_again_while_its_vm_ends_waits_for_that_end(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        closing, ending, go = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def hang() -> None:
            closing.set()
            await asyncio.Event().wait()

        class Slow(Closing):
            async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
                ending.set()
                await go.wait()
                return await super().post(path, body)

        hub = Slow(hang)
        wire(world, vms, hub)
        pending = asyncio.create_task(vms.obtain(session(), scope="run", cpus=4))
        await closing.wait()
        pending.cancel()
        await asyncio.wait_for(ending.wait(), timeout=10)
        pending.cancel()
        await asyncio.wait({pending}, timeout=0.1)
        assert not pending.done()
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert rows(world) == [("deleted", "failed", PLACEMENT, False)]  # by then, not some time later
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]


def test_an_implicit_start_given_up_once_its_vm_runs_ends_the_vm_of_a_task(world: World) -> None:
    """No request holds the VM of a first tool call, so it does not stay as after `workvm.request`."""

    async def body(vms: WorkVms) -> HubSide:
        async def leaves() -> None:
            vms.deps.moves.leaving[SESSION] = TASK

        hub = Closing(leaves)
        wire(world, vms, hub)
        start = vms._begin(session(), 4)
        with pytest.raises(OperationFailed) as caught:
            await start.task
        assert (caught.value.code, start.vm.scope) == ("device_short", "task")
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


@pytest.mark.parametrize("scope", ["run", "browser", "session"])
def test_a_refused_volume_ends_the_vm_of_every_scope_and_tells_the_hub_once(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    """The hub does not take the end: the pass tells it again, not the same start a second time."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        placed = wire(world, vms, hub)
        hub.refusal = HubRefusal(503, "unavailable")

        async def refused(*_args: Any) -> None:
            raise WorkVmError("workvm_volume_failed")

        monkeypatch.setattr(vms, "open_volume", refused)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope=scope, cpus=4)
        assert caught.value.code == "workvm_unavailable"
        assert len([line for line in world.logs if " placed_end_failed " in line]) == 1
        assert rows(world) == [("deleting", "failed", PLACEMENT, True)]
        hub.refusal = None
        assert len(await placed.settle(vms)) == 1
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


class Broken:
    """A function of the store (`records`) whose next call fails once `armed`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        self.armed = False
        self.real = getattr(records, name)
        monkeypatch.setattr(records, name, self)

    async def __call__(self, *args: Any, **options: Any) -> Any:
        if self.armed:
            self.armed = False
            raise RunnerError("store_unavailable")
        return await self.real(*args, **options)


async def _ended_by_the_pass(vms: WorkVms, hub: HubSide) -> None:
    """The VM still runs and the hub heard of no end; the next pass ends it, though its session lives and the hub says
    that its placement runs, and forgets it."""
    placed = vms.deps.placed
    assert placed is not None
    [vm] = await records.placed(vms.deps.db)
    assert (vm.state, hub.cancelled) == ("running", [])
    assert await placed.settle(vms) == [vm.id]
    assert await placed.settle(vms) == []
    assert placed.given_up == set()


@by_scope
def test_the_pass_ends_a_given_up_start_whose_row_could_not_be_read(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str, cancelled: list[Any], left: tuple[Any, ...]
) -> None:
    """The start is withdrawn once its VM runs, and the first look of `abandon` at the store fails."""
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        placed = wire(world, vms, hub)
        read = Broken(monkeypatch, "get")

        async def withdrawn(*_args: Any) -> None:
            read.armed = True
            raise OperationFailed("device_short", retryable=True)

        monkeypatch.setattr(vms, "_decided", withdrawn)
        with pytest.raises(OperationFailed):
            await vms.obtain(session(), scope=scope, cpus=4)
        assert not read.armed
        if scope == "session":
            assert await placed.settle(vms) == []
        else:
            await _ended_by_the_pass(vms, hub)
        return hub

    assert world.run(body).cancelled == cancelled
    assert any(line.startswith("runner.workvm placed_abandon_failed") for line in world.logs)
    assert rows(world) == [left]


@pytest.mark.parametrize("broken", ["get", "update"])
def test_the_pass_ends_a_vm_only_its_start_knew_when_that_start_could_not(
    world: World, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """The store fails at the end of the start withdrawn while its ticket closed: at the look at the row (`get`) or at
    its mark (`update`)."""
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        store = Broken(monkeypatch, broken)

        async def leaves() -> None:
            vms.deps.moves.leaving[SESSION] = TASK
            store.armed = True

        hub = Closing(leaves)
        wire(world, vms, hub)
        with pytest.raises(OperationFailed):
            await vms.obtain(session(), scope="run", cpus=4)
        assert not store.armed
        await _ended_by_the_pass(vms, hub)
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert any(line.startswith("runner.workvm placed_abandon_failed") for line in world.logs)
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


@pytest.mark.parametrize("broken", ["get", "update"])
def test_the_pass_ends_a_vm_its_owner_could_not_delete(
    world: World, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """The run is over and its VM goes, but the store fails before the row says so. A deletion that leaves a VM in use
    gives nothing up."""
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        placed = wire(world, vms, hub)
        vm = await vms.obtain(session(), scope="run", cpus=4)
        vms.calls[vm.id] += 1
        with pytest.raises(InUse):
            await vms.delete(vm, reason="run_ended", unless_busy=True)
        vms.calls[vm.id] -= 1
        assert await placed.settle(vms) == []
        store = Broken(monkeypatch, broken)
        store.armed = True
        with pytest.raises(RunnerError):
            await vms.delete(vm, reason="run_ended")
        await _ended_by_the_pass(vms, hub)
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


def test_an_end_the_store_does_not_keep_is_told_to_the_hub(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"))
        Broken(monkeypatch, "placement_end_add").armed = True
        await _given_up_without_a_row(world, vms, hub)
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert any(line.startswith("runner.workvm placed_abandon_failed") for line in world.logs)


def test_the_device_lists_every_placement_it_holds_once_a_round(world: World) -> None:
    """One list for all of them: a running VM, one whose end the hub has not taken and one left over from a start. A
    deleted VM is not held."""
    live_session(world)

    async def body(vms: WorkVms) -> Listing:
        hub = Listing()
        placed = wire(world, vms, hub)
        placed.announced = lambda: True
        await recorded(vms)
        await recorded(vms, id="wvm-0000000b", scope="session", session_id=SESSION, remote_placement=OTHER)
        run = {"scope": "run", "session_id": SESSION}
        await recorded(vms, id="wvm-0000000c", remote_placement=THIRD, state="starting", **run)
        await recorded(vms, id="wvm-0000000d", state="deleted", **run)
        await records.update(vms.deps.db, "wvm-0000000b", state="deleting", delete_reason="released")
        hub.refusal = HubRefusal(503, "unavailable")
        await placed.settle(vms)
        hub.refusal = None
        await placed.settle(vms)
        await placed.settle(vms)
        return hub

    first, second, third = world.run(body).lists
    assert sorted(first) == sorted(second) == sorted([PLACEMENT, OTHER, THIRD])  # the round lists before it ends them
    assert third == [PLACEMENT]


def _listing(world: World, vms: WorkVms, **words: Any) -> tuple[Listing, PlacedSource]:
    hub = Listing(**words)
    placed = wire(world, vms, hub)
    placed.announced = lambda: True
    return hub, placed


@pytest.mark.parametrize(
    ("word", "left"),
    [
        (("running", None), ("running", None, PLACEMENT, True)),
        (("lost", "device_lost"), ("deleted", "failed", PLACEMENT, False)),
    ],
    ids=["runs", "lost"],
)
def test_the_answer_to_the_list_spares_the_polls(
    world: World, word: tuple[str, str | None], left: tuple[Any, ...]
) -> None:
    """The hub's word on every listed placement comes with the one answer: nothing is polled, and a placement that
    ended ends its VM."""
    live_session(world)

    async def body(vms: WorkVms) -> Listing:
        hub, placed = _listing(world, vms)
        hub.words = {PLACEMENT: word}
        await recorded(vms)
        assert await placed.settle(vms) == ([] if word[0] == "running" else [ID])
        return hub

    hub = world.run(body)
    assert (hub.lists, hub.asked) == ([[PLACEMENT]], [])
    assert rows(world) == [left]


def test_only_a_placement_the_answer_left_out_is_polled(world: World) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> Listing:
        hub, placed = _listing(world, vms, standing=answer("lost", OTHER))
        hub.words = {PLACEMENT: ("running", None)}
        await recorded(vms)
        await recorded(vms, id="wvm-0000000b", scope="session", session_id=SESSION, remote_placement=OTHER)
        assert await placed.settle(vms) == ["wvm-0000000b"]
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll"]
    assert sorted(hub.lists[0]) == sorted([PLACEMENT, OTHER])


def test_a_vm_resumed_while_the_hub_answered_is_polled(world: World) -> None:
    """The hub's word was given before the resume, so it says nothing about the VM that runs now."""
    live_session(world)

    async def body(vms: WorkVms) -> Listing:
        hub, placed = _listing(world, vms)
        hub.words = {PLACEMENT: ("stopped", None)}

        async def resumed() -> None:
            await records.update(vms.deps.db, ID, remote_resumed_at="2026-12-09T12:00:00.000Z")

        hub.on_list = resumed
        await recorded(vms)
        assert await placed.settle(vms) == []
        return hub

    assert world.run(body).actions == ["poll"]
    assert rows(world) == [("running", None, PLACEMENT, True)]


def test_a_device_without_a_record_lists_none_and_logs_what_the_hub_ended(world: World) -> None:
    async def body(vms: WorkVms) -> Listing:
        hub = Listing()
        placed = wire(world, vms, hub)
        placed.announced = lambda: True
        hub.forgotten = [PLACEMENT]
        assert await placed.settle(vms) == []
        return hub

    hub = world.run(body)
    assert (hub.lists, hub.cancelled) == ([[]], [])
    assert f"runner.workvm placed_orphan_ended placement={PLACEMENT}" in world.logs


@pytest.mark.parametrize(
    ("failure", "line"),
    [
        (HubRefusal(400, "request_invalid"), "error=HubRefusal status=400"),
        (ConnectionError("no hub"), "error=ConnectionError"),
    ],
    ids=["older-hub", "no-hub"],
)
def test_a_list_the_hub_does_not_take_changes_nothing(world: World, failure: Exception, line: str) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> None:
        hub = Listing()
        placed = wire(world, vms, hub)
        placed.announced = lambda: True
        hub.list_refusal = failure
        await recorded(vms)
        assert await placed.settle(vms) == []
        assert await placed.settle(vms) == []
        assert hub.lists == [[PLACEMENT]] * 2

    world.run(body)
    assert rows(world) == [("running", None, PLACEMENT, True)]
    assert world.logs.count(f"runner.workvm placed_report_failed {line}") == 2


def test_a_device_that_did_not_announce_the_feature_asks_the_hub_nothing(world: World) -> None:
    """Every runner of today: a work VM of this device starts, the pass runs and the VM ends without one call to the
    placements' route, and no end is kept."""

    async def body(vms: WorkVms) -> Listing:
        hub = Listing("grant")
        placed = wire(world, vms, hub)
        made = await vms.request(session(), {"cpus": 4})
        assert await placed.settle(vms) == []
        assert [vm.id for vm in await records.live(vms.deps.db)] == [made["workvm_id"]]
        assert (await vms.release(session(), {}))["released"] is True
        assert await placed.settle(vms) == []
        assert await records.placement_ends(vms.deps.db) == []
        return hub

    hub = world.run(body)
    assert (hub.lists, hub.cancelled, hub.actions) == ([], [], ["poll", "close"])
    assert rows(world) == [("deleted", "released", None, False)]


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (None, False),
        (SimpleNamespace(ws=SimpleNamespace(announced=("capacity.move",))), False),
        (SimpleNamespace(ws=SimpleNamespace(announced=("capacity.move", "work.placed"))), True),
    ],
    ids=["not-enrolled", "today", "announced"],
)
def test_the_connection_says_whether_the_device_takes_part(
    monkeypatch: pytest.MonkeyPatch, found: Any, expected: bool
) -> None:
    monkeypatch.setattr(sync_runtime, "runtime", lambda _context: found)
    assert service._work_placed_announced("ctx") is expected
