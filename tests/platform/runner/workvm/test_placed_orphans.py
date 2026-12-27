"""No placement of a work VM outlives this device's record of it (ML-18, `agent_runner.workvm.placed_source`): an end
without a VM row is kept until the hub took it, a start given up with its VM running ends a VM nobody else knows, and
the device lists the placements it holds - only once it announced `work.placed`.

The kit and `HubSide` are those of `test_placed_source.py`, on a real runner store.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync import runtime as sync_runtime
from agent_runner.sync.http import HubRefusal
from agent_runner.workvm import records, service
from agent_runner.workvm.manager import WorkVms

from .kit import SESSION, World, session
from .test_placed_source import OTHER, HubSide, answer, live_session, recorded, rows, wire, world
from .test_remote_calls_stream import PLACEMENT

__all__ = ["world"]

THIRD = "0193002d-0000-7000-8000-0000000000d3"


class Listing(HubSide):
    """`HubSide` that also takes the list of the held placements (`lists`), answers `forgotten` to it, and refuses it
    with `list_refusal` while that is set."""

    def __init__(self, *answers: Any, standing: Any = None) -> None:
        super().__init__(*answers, standing=standing)
        self.lists: list[list[str]] = []
        self.forgotten: list[str] = []
        self.list_refusal: Exception | None = None

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if "held" not in body:
            return await super().post(path, body)
        assert (path, list(body)) == ("/v1/device/work-placements/cancel", ["held"])
        self.lists.append(list(body["held"]))
        if self.list_refusal is not None:
            raise self.list_refusal
        return {"ended": self.forgotten}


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


@pytest.mark.parametrize(
    ("scope", "cancelled", "left"),
    [
        ("run", [(PLACEMENT, "stopped")], ("deleted", "failed", PLACEMENT, False)),
        ("browser", [(PLACEMENT, "stopped")], ("deleted", "failed", PLACEMENT, False)),
        ("session", [], ("running", None, PLACEMENT, True)),
    ],
)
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
        return hub

    first, second = world.run(body).lists
    assert sorted(first) == sorted([PLACEMENT, OTHER, THIRD])
    assert second == [PLACEMENT]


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
