"""A start this device cannot take now asks the hub for another device before it is refused (ML-18,
`WorkVms._elsewhere`, contracts/changes/ML-18-UNREADY-DEVICE.md): no work image, the volume of the slot homes away or
the network boundary not holding.

`HubSide` of `test_placed_source.py` stands for the hub, asked over the runner's own link (`Link`), so each answer
reaches the manager in the form the daemon gives it: `impossible` is raised, never returned. Only a runner whose
connection announced `work.placed` asks (`Deps.asks_elsewhere`); without it the refusal is the one from before: its
code, its message and its wait.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.admission import CI
from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, service
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import WorkVms

from .kit import CHILD, ORG, SESSION, TASK, World, session
from .test_lifetime import HUB as LIFETIME
from .test_lifetime import Host, bound, ctx
from .test_placed_orphans import Broken
from .test_placed_source import OTHER, HubSide, answer, live_session, rows, wire
from .test_remote_calls_stream import PLACEMENT
from .test_task_vm_release import open_browser

MESSAGES = {
    "image": manager_module.NOT_READY,
    "volume": manager_module.NO_VOLUME,
    "boundary": manager_module.NO_BOUNDARY,
}
REASONS = pytest.mark.parametrize("reason", sorted(MESSAGES))
SIBLING = "0193000a-0000-7000-8000-0000000000a7"
"""Another subagent's session of the task, beside `CHILD`."""
NO_DISK = {"state": "impossible", "reason": "disk", "message": "No device can ever hold the disk of this VM."}
WAITED = {"state": "impossible", "reason": "wait", "message": "The start waited too long for a device with room."}
"""The two final answers `impossible` of the hub (contracts/changes/WORK-DISK.md)."""


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.workspace = {"repos/o/r/test_calc.py": b"assert 1 + 1 == 2\n"}

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def lack(world: World, reason: str) -> None:
    """The device lacks what `reason` names."""
    if reason == "image":
        world.image = None
    elif reason == "volume":
        world.volume = False
    else:
        world.boundary = False


class Link(service.HubLink):
    """The runner's link to the hub, whose route is answered by `hub`."""

    def __init__(self, hub: HubSide) -> None:
        super().__init__(SimpleNamespace())
        self.hub = hub

    async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert target == "/v1/device/work-start"
        found = await self.hub.start(body)
        return {"state": found} if isinstance(found, str) else found


def asking(world: World, vms: WorkVms, hub: HubSide) -> None:
    """The runner knows the hub, takes placements up and announced `work.placed`."""
    wire(world, vms, hub)
    vms.deps.start_request = Link(hub).start_request
    vms.deps.asks_elsewhere = lambda: True


def named(hub: HubSide) -> list[str | None]:
    """What each request to the hub named as `unready`."""
    return [body.get("unready") for body in hub.asked]


async def refused(vms: WorkVms, params: dict[str, Any] | None = None) -> OperationFailed:
    with pytest.raises(OperationFailed) as caught:
        await vms.request(session(), params or {"cpus": 4})
    return caught.value


@REASONS
def test_the_hub_places_a_start_this_device_cannot_take(world: World, reason: str) -> None:
    lack(world, reason)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", answer("placed"), answer("running"))
        asking(world, vms, hub)
        assert (await vms.request(session(), {"cpus": 4}))["created"] is True
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll", "poll", "poll", "close"]
    assert named(hub) == [reason, reason, reason, None]
    assert rows(world) == [("running", None, PLACEMENT, True)]
    assert world.calls == []  # nothing of Lima ran here
    assert manager_module.VOLUME_POLL not in world.sleeps  # the hub is asked before any wait for the volume


def unready_after_a_look(monkeypatch: pytest.MonkeyPatch, world: World, vms: WorkVms, reason: str) -> None:
    """The device can take a start at the first look (`WorkVms._availability`) and lacks `reason` from then on."""
    look = vms._availability

    async def once() -> tuple[str | None, str | None]:
        found = await look()
        lack(world, reason)
        if reason == "image":
            async with vms.deps.db.connection() as conn:
                await conn.execute("DELETE FROM runner.workvm_image")
        return found

    monkeypatch.setattr(vms, "_availability", once)


@pytest.mark.parametrize("placed", [True, False], ids=["peer-has-room", "no-peer"])
@REASONS
def test_a_device_that_becomes_unready_between_its_two_looks_asks_the_hub_before_it_refuses(
    world: World, monkeypatch: pytest.MonkeyPatch, reason: str, placed: bool
) -> None:
    """Ready at the look before the hub is asked, unready at the check of the start: another device with room takes
    the VM; without one the device's own reason is the answer, and the hub was asked once."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(*([answer("placed"), answer("running")] if placed else ["closed"]))
        asking(world, vms, hub)
        unready_after_a_look(monkeypatch, world, vms, reason)
        if placed:
            assert (await vms.request(session(), {"cpus": 4}))["created"] is True
            assert manager_module.VOLUME_POLL not in world.sleeps  # no wait for the volume before the hub is asked
        else:
            failed = await refused(vms)
            assert (failed.code, failed.message) == ("workvm_unavailable", MESSAGES[reason])
        return hub

    hub = world.run(body)
    assert named(hub) == [reason, *([reason] if placed else []), None]
    assert rows(world) == ([("running", None, PLACEMENT, True)] if placed else [])
    assert world.calls == []


def test_a_device_ready_again_after_the_hub_placed_nothing_takes_the_start(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready, unready at the check, ready again when the hub has no other device: the start goes on here."""

    async def body(vms: WorkVms) -> HubSide:
        hub, look = HubSide("closed", standing="grant"), vms._availability

        async def back() -> None:
            monkeypatch.setattr(vms, "_availability", look)
            world.boundary = True

        hub.on_poll = {1: back}
        asking(world, vms, hub)
        unready_after_a_look(monkeypatch, world, vms, "boundary")
        await vms.request(session(), {"cpus": 4})
        return hub

    assert world.run(body).actions == ["poll", "close", "poll", "close"]
    assert rows(world) == [("running", None, None, False)]


@pytest.mark.parametrize("missing", ["feature", "hub", "placements"])
@REASONS
def test_without_the_feature_the_refusal_is_the_one_from_before(world: World, reason: str, missing: str) -> None:
    """Not announced (an older runner), no hub, or no placements taken up: the hub is never asked, and the code,
    the message and the wait for the volume are those of the device's own checks."""
    lack(world, reason)

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide()
        asking(world, vms, hub)
        if missing == "feature":
            vms.deps.asks_elsewhere = lambda: False
        elif missing == "hub":
            vms.deps.start_request = None
        else:
            vms.deps.placed = None
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert hub.asked == []
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert sum(world.sleeps) == (manager_module.VOLUME_WAIT if reason == "volume" else 0)
    assert (rows(world), world.calls) == ([], [])


def test_the_default_dependencies_ask_nobody(world: World) -> None:
    async def body(vms: WorkVms) -> bool:
        return vms.deps.asks_elsewhere()

    assert world.run(body) is False


@REASONS
@pytest.mark.parametrize("last", ["closed", NO_DISK, WAITED, "grant"], ids=["closed", "no-disk", "waited", "grant"])
def test_a_start_the_hub_places_nowhere_else_is_refused_with_the_devices_reason(
    world: World, reason: str, last: Any
) -> None:
    """`closed` (the switch off, no other device), `impossible` (also the hub's end of a wait for an eligible device
    that never had room) or a grant to this device, which still cannot start: the ticket closes and the device's own
    checks answer as before, the volume waited for as before."""
    lack(world, reason)

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(last)
        asking(world, vms, hub)
        failed = await refused(vms)
        assert not vms.hub_calls
        return failed, hub

    failed, hub = world.run(body)
    assert hub.actions == ["poll", "close"]
    assert named(hub) == [reason, None]
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert sum(world.sleeps) == (manager_module.VOLUME_WAIT if reason == "volume" else 0)
    assert (rows(world), world.calls) == ([], [])


@pytest.mark.parametrize(("final", "retryable"), [(NO_DISK, False), (WAITED, True)], ids=["no-disk", "waited"])
def test_the_hubs_impossible_ends_a_start_this_device_can_take_with_the_hubs_sentence(
    world: World, final: dict[str, str], retryable: bool
) -> None:
    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(final)
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", retryable, final["message"])
    assert hub.actions == ["poll", "close"]
    assert named(hub) == [None, None]


def test_another_refusal_of_the_hub_is_not_taken_for_the_devices_reason(world: World) -> None:
    """Only `impossible` says that no other device takes the start; a refused request says nothing about it."""
    world.boundary = False

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(HubRefusal(404, "not_found", retry_after=None))
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable) == ("workvm_unavailable", True)
    assert failed.message == "Central VM admission unavailable."
    assert hub.actions == ["poll", "close"]


def test_a_device_that_can_start_again_names_nothing_and_takes_the_start(world: World) -> None:
    """The boundary holds again while the ticket waits: the next poll names no reason, and the hub's grant to this
    device starts the VM here, by a ticket of its own."""
    world.boundary = False

    def back(found: World) -> None:
        found.boundary = True

    world.on_sleep = back

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", standing="grant")
        asking(world, vms, hub)
        await vms.request(session(), {"cpus": 4})
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll", "poll", "close", "poll", "close"]
    assert named(hub) == ["boundary", None, None, None, None]
    first, second = hub.asked[0]["ticket"], hub.asked[3]["ticket"]
    assert [asked["ticket"] for asked in hub.asked] == [first] * 3 + [second] * 2
    assert first != second
    assert rows(world) == [("running", None, None, False)]
    assert "clone" in {name for name, _ in world.calls}


SILENT = pytest.mark.parametrize(
    "silence",
    [HubTransportError("hub_unreachable"), HubRefusal(429, "rate_limited"), HubRefusal(503, "unavailable")],
    ids=["unreachable", "429", "503"],
)


@SILENT
@REASONS
def test_a_silent_hub_holds_the_devices_own_refusal_back_only_shortly(
    world: World, reason: str, silence: Exception
) -> None:
    """Two polls without an answer, not the whole time of the queue; then the device's own checks answer."""
    lack(world, reason)

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(standing=silence)
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert hub.actions == ["poll", "poll", "close"]
    assert world.sleeps.count(manager_module.QUEUE_POLL) == 1  # a third poll would have no time left
    assert (rows(world), world.calls) == ([], [])


class Hanging(HubSide):
    """A hub that takes every connection and never answers a poll, or only never a `close` (`polls` False)."""

    def __init__(self, *answers: Any, polls: bool = True) -> None:
        super().__init__(*answers)
        self.polls, self.waits, self.back = polls, 0, asyncio.Event()

    async def start(self, body: Mapping[str, Any]) -> Any:
        found = await super().start(body)
        if self.polls or body["action"] == "close":
            self.waits += 1
            try:
                await self.back.wait()
            finally:
                self.waits -= 1
        return found


@pytest.mark.parametrize("polls", [True, False], ids=["every-request", "close-alone"])
@REASONS
def test_a_hub_that_never_answers_holds_the_devices_own_refusal_back_only_shortly(
    world: World, monkeypatch: pytest.MonkeyPatch, reason: str, polls: bool
) -> None:
    """The poll ends with the time of a silent hub, and the refusal does not wait for the close: that goes on by itself
    and ends once the hub answers."""
    lack(world, reason)
    monkeypatch.setattr(manager_module, "SILENT_HUB_S", 0.2)

    async def body(vms: WorkVms) -> OperationFailed:
        hub = Hanging("closed", polls=polls)
        asking(world, vms, hub)
        async with asyncio.timeout(10):
            failed = await refused(vms)
        assert hub.actions == ["poll", "close"]
        assert hub.waits == len(vms.closing) == 1  # the poll was given up, the close is on its way
        assert not vms.hub_calls
        closing = set(vms.closing)
        hub.back.set()
        await asyncio.wait(closing, timeout=10)
        assert (hub.waits, len(vms.closing)) == (0, 0)
        return failed

    failed = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert (rows(world), world.calls) == ([], [])


@pytest.mark.parametrize("start", ["ready", "placed"])
def test_a_slow_answer_ends_no_start_that_may_get_its_vm(
    world: World, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    """The limit holds for no start this device can take, and for none with a placement: its VM may run there."""
    world.boundary = start == "ready"
    monkeypatch.setattr(manager_module, "SILENT_HUB_S", 0.05)

    async def slow() -> None:
        await asyncio.sleep(0.3)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("grant") if start == "ready" else HubSide(answer("placed"), answer("running"))
        hub.on_poll = {1 if start == "ready" else 2: slow}
        asking(world, vms, hub)
        assert (await vms.request(session(), {"cpus": 4}))["created"] is True
        return hub

    assert world.run(body).actions == (["poll", "close"] if start == "ready" else ["poll", "poll", "close"])
    assert rows(world) == [("running", None, None, False) if start == "ready" else ("running", None, PLACEMENT, True)]


@SILENT
@pytest.mark.parametrize("before", ["placed", "waiting"])
def test_a_start_the_hub_answered_goes_on_through_a_silence(world: World, before: str, silence: Exception) -> None:
    """Once a placement exists its VM may run there, however long the hub is silent; and an answer between two
    silences begins the time anew."""
    world.boundary = False
    placed = [answer("placed"), silence, silence, silence, answer("running")]
    waiting = [silence, "waiting", silence, answer("running")]

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(*(placed if before == "placed" else waiting))
        asking(world, vms, hub)
        assert (await vms.request(session(), {"cpus": 4}))["created"] is True
        return hub

    assert world.run(body).actions == ["poll"] * (5 if before == "placed" else 4) + ["close"]
    assert rows(world) == [("running", None, PLACEMENT, True)]


@REASONS
@pytest.mark.parametrize("standing", ["waiting", answer("accepted")], ids=["no-room", "never-started"])
def test_a_start_no_other_device_takes_in_time_is_refused_with_the_devices_reason(
    world: World, reason: str, standing: Any
) -> None:
    """The queue's time ends while the hub finds no room, or while the other device never starts the VM."""
    lack(world, reason)

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(standing=standing)
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert len({asked["ticket"] for asked in hub.asked}) == 1
    assert hub.actions[-1] == "close"
    waited = manager_module.VOLUME_WAIT / manager_module.VOLUME_POLL if reason == "volume" else 0
    assert world.sleeps.count(manager_module.VOLUME_POLL) == waited
    placed = standing != "waiting"
    assert hub.cancelled == ([(PLACEMENT, "stopped")] if placed else [])
    assert rows(world) == ([("deleted", "failed", PLACEMENT, False)] if placed else [])
    assert world.calls == []


@REASONS
@pytest.mark.parametrize("last", ["closed", NO_DISK, WAITED], ids=["closed", "no-disk", "waited"])
def test_a_start_that_ends_after_its_placement_is_refused_with_the_devices_reason(
    world: World, reason: str, last: Any
) -> None:
    """The hub placed the start and then ended its ticket: the placement ends first, then the device's checks answer."""
    lack(world, reason)

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(answer("placed"), last)
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", False, MESSAGES[reason])
    assert hub.actions == ["poll", "poll", "close"]
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


def test_a_device_that_recovered_starts_the_vm_here_only_by_a_grant_of_its_own(world: World) -> None:
    """The boundary holds again when the hub ends the placed start of a tool call: the device's checks pass, a new
    ticket gets the grant, and the VM starts here under the ID the call was told."""
    world.boundary = False

    async def body(vms: WorkVms) -> tuple[HubSide, list[str]]:
        hub = HubSide(answer("placed"), "closed", "waiting", standing="grant")
        told: list[str] = []

        async def back() -> None:
            told.extend(vm.id for vm in await records.placed(vms.deps.db))
            world.boundary = True

        hub.on_poll = {2: back}
        asking(world, vms, hub)
        arguments = {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        while vms.starting:
            await asyncio.sleep(0.01)
        [vm] = await records.live(vms.deps.db)
        assert (vm.implicit, vm.state, vm.remote_placement) == (True, "running", None)
        return hub, [*told, vm.id]

    hub, ids = world.run(body)
    assert len(ids) == 2
    assert len(set(ids)) == 1
    assert hub.actions == ["poll", "poll", "close", "poll", "poll", "close"]
    first, second = hub.asked[0]["ticket"], hub.asked[3]["ticket"]
    assert first != second
    assert [asked["ticket"] for asked in hub.asked] == [first] * 3 + [second] * 3
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("running", None, None, False)]


@pytest.mark.parametrize("recovered", [True, False], ids=["recovered", "still-unready"])
@pytest.mark.parametrize(
    ("scope", "workvm_id"),
    [("task", None), ("session", None), ("run", "wvm-0000000c")],
    ids=["task", "session", "id"],
)
def test_a_placement_the_hub_has_not_ended_is_named_until_it_has(
    world: World, scope: str, workvm_id: str | None, recovered: bool
) -> None:
    """The hub does not take the end of the placement, so its VM still holds the place of the task or of the
    subagent's session, or the ID the start keeps. A device that recovered says so, retryable, and starts the VM once
    the pass has ended the other one; one that did not names its own reason."""
    world.boundary = False
    local = session(CHILD, parent_id=SESSION) if scope == "session" else session()

    async def body(vms: WorkVms) -> tuple[OperationFailed, list[str]]:
        hub = HubSide(answer("placed"), "closed", standing="grant")
        hub.refusal = HubRefusal(503, "internal", retry_after=None)

        async def back() -> None:
            world.boundary = recovered

        hub.on_poll = {2: back}
        asking(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(local, scope=scope, cpus=4, workvm_id=workvm_id)
        assert rows(world) == [("deleting", "failed", PLACEMENT, True)]
        actions = list(hub.actions)
        hub.refusal, world.boundary = None, True
        assert vms.deps.placed is not None
        [ended] = await vms.deps.placed.settle(vms)
        vm = await vms.obtain(local, scope=scope, cpus=4, workvm_id=workvm_id)
        assert (vm.state, vm.remote_placement) == ("running", None)
        assert (vm.id == ended) == (workvm_id is not None)
        return caught.value, actions

    failed, actions = world.run(body)
    assert actions == ["poll", "poll", "close"]
    message = manager_module.STILL_ENDING if recovered else MESSAGES["boundary"]
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", recovered, message)


OWNED = pytest.mark.parametrize("scope", ["run", "browser"])
"""The scopes whose VM only its start knows (`placed_source.OWNED_SCOPES`)."""


@OWNED
def test_the_pass_keeps_a_vm_placed_again_under_the_id_of_one_given_up(world: World, scope: str) -> None:
    """The placement of the first ticket ends before its VM starts, and the device recovers. The second ticket is placed
    as well, under the same ID and before any pass ran: the pass takes its VM for no given up one."""
    world.boundary = False
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), "closed", answer("placed", OTHER), standing=answer("running", OTHER))

        async def back() -> None:
            world.boundary = True

        hub.on_poll = {2: back}
        asking(world, vms, hub)
        vm = await vms.obtain(session(), scope=scope, cpus=4, workvm_id="wvm-0000000c")
        assert (vm.id, vm.state, vm.remote_placement) == ("wvm-0000000c", "running", OTHER)
        assert vms.deps.placed is not None
        assert await vms.deps.placed.settle(vms) == []
        assert await vms.deps.placed.settle(vms) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("running", None, OTHER, True)]


@OWNED
def test_a_start_placed_for_an_unready_device_and_cancelled_while_its_volume_opens_ends_once(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    world.boundary = False

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        asking(world, vms, hub)
        entered = asyncio.Event()

        async def hang(*_args: Any) -> None:
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(vms, "open_volume", hang)
        pending = asyncio.create_task(vms.obtain(session(), scope=scope, cpus=4))
        async with asyncio.timeout(10):
            await entered.wait()
        assert named(hub)[:2] == ["boundary", "boundary"]  # the VM came through `_elsewhere`
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert rows(world) == [("deleted", "failed", PLACEMENT, False)]  # by then, not by a later pass
        assert vms.deps.placed is not None
        assert await vms.deps.placed.settle(vms) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]


@pytest.mark.parametrize("stored", [True, False], ids=["stored", "store-fails"])
@OWNED
def test_a_start_placed_for_an_unready_device_whose_volume_is_refused_ends_once(
    world: World, monkeypatch: pytest.MonkeyPatch, scope: str, stored: bool
) -> None:
    """Also when the store fails at the mark of the deletion: the hand-over ends the VM then, before the start fails."""
    world.boundary = False

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        asking(world, vms, hub)
        update = Broken(monkeypatch, "update")

        async def refuses(*_args: Any) -> None:
            update.armed = not stored
            raise WorkVmError("workvm_volume_failed")

        monkeypatch.setattr(vms, "open_volume", refuses)
        with pytest.raises(OperationFailed if stored else RunnerError):
            await vms.obtain(session(), scope=scope, cpus=4)
        assert not update.armed
        assert named(hub)[:2] == ["boundary", "boundary"]
        assert rows(world) == [("deleted", "failed", PLACEMENT, False)]
        assert vms.deps.placed is not None
        assert await vms.deps.placed.settle(vms) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]


def test_a_subagents_vm_the_hub_has_not_ended_holds_back_no_other_subagent(world: World) -> None:
    """Each subagent's session has a place of its own: another one of the task starts its VM on the recovered device."""
    world.boundary = False

    async def body(vms: WorkVms) -> None:
        hub = HubSide(answer("placed"), "closed", standing="grant")
        hub.refusal = HubRefusal(503, "internal", retry_after=None)
        asking(world, vms, hub)
        with pytest.raises(OperationFailed):
            await vms.obtain(session(CHILD, parent_id=SESSION), scope="session", cpus=4)
        assert rows(world) == [("deleting", "failed", PLACEMENT, True)]
        world.boundary = True
        vm = await vms.obtain(session(SIBLING, parent_id=SESSION), scope="session", cpus=4)
        assert (vm.state, vm.session_id, vm.remote_placement) == ("running", SIBLING, None)

    world.run(body)


def test_a_vm_that_started_elsewhere_and_was_lost_ends_the_start_retryable(world: World) -> None:
    """The reason lies on the other device, so this one does not name its own; the next request may be placed again."""
    world.boundary = False

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(answer("placed"), answer("lost"))
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable) == ("workvm_unavailable", True)
    assert failed.message != MESSAGES["boundary"]
    assert hub.actions == ["poll", "poll", "close"]


@pytest.mark.parametrize("end", ["cancelled", "withdrawn", "given-up"])
def test_a_start_nobody_wants_any_more_stays_ended_on_a_device_that_recovered(
    world: World, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """The caller cancels it, a cut withdraws it while its placement ends, or its VM is released before it started: no
    second ticket, no check and no VM here, though the device could start one again."""
    world.boundary = False

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), "closed", standing="grant")
        entered = asyncio.Event()
        asking(world, vms, hub)

        async def second_poll() -> None:
            world.boundary = True
            entered.set()
            if end == "cancelled":
                await asyncio.Event().wait()
            if end == "given-up":
                [row] = await records.placed(vms.deps.db)
                assert await vms.delete(row, reason="released")

        hub.on_poll = {2: second_poll}
        source = vms.deps.placed
        assert source is not None
        abandon = source.abandon

        async def cut(manager: WorkVms, waiter: Any) -> None:
            await abandon(manager, waiter)
            if end == "withdrawn":
                assert await manager.withdraw(TASK, set()) == [waiter]

        monkeypatch.setattr(source, "abandon", cut)
        pending = asyncio.create_task(vms.request(session(), {"cpus": 4}))
        async with asyncio.timeout(10):
            await entered.wait()
        if end == "cancelled":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            return hub
        with pytest.raises(OperationFailed) as caught:
            await pending
        expected = ("device_short", False) if end == "withdrawn" else ("workvm_unavailable", True)
        assert (caught.value.code, caught.value.retryable) == expected
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll", "poll", "close"]
    assert len({asked["ticket"] for asked in hub.asked}) == 1
    assert [state for state, *_ in rows(world)] == ["deleted"]
    assert world.calls == []


def test_the_checks_of_the_request_come_before_the_hub(world: World) -> None:
    """What no device may give - no credit, more cores than a work VM gets - is refused without asking the hub."""
    world.boundary = False

    async def body(vms: WorkVms) -> tuple[HubSide, list[str]]:
        hub = HubSide()
        asking(world, vms, hub)
        with pytest.raises(OperationFailed) as large:
            await vms.obtain(session(), scope="task", cpus=12)
        world.exhausted.add(ORG)
        with pytest.raises(OperationFailed) as unpaid:
            await vms.obtain(session(), scope="task", cpus=4)
        return hub, [large.value.code, unpaid.value.code]

    hub, codes = world.run(body)
    assert codes == ["limit_exceeded", "credit_exhausted"]
    assert hub.asked == []


def test_a_start_bound_to_this_device_never_asks(world: World) -> None:
    """A VM the hub placed here, a CI VM and a login VM: the device's own refusal is the answer. So is it on a device
    without work VMs (`slots` 0)."""
    world.boundary = False

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        asking(world, vms, hub)
        bound_here: list[dict[str, Any]] = [{"hub_placed": True}, {"kind": CI}]
        for options in bound_here:
            with pytest.raises(OperationFailed) as caught:
                await vms.obtain(session(), scope="run", cpus=4, **options)
            assert caught.value.message == manager_module.NO_BOUNDARY
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain_login(CHILD)
        assert caught.value.message == manager_module.NO_BOUNDARY
        vms.deps.settings = dataclasses.replace(vms.deps.settings, slots=0)
        with pytest.raises(OperationFailed) as caught:
            await vms.obtain(session(), scope="run", cpus=4)
        assert caught.value.message == manager_module.NOT_READY
        return hub

    assert world.run(body).asked == []


def test_an_implicit_start_asks_the_hub_first(world: World) -> None:
    """A tool call without a VM: its start is placed elsewhere under the ID the call was told."""
    world.image = None

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("running"))
        asking(world, vms, hub)
        arguments = {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        while vms.starting:
            await asyncio.sleep(0.01)
        [vm] = await records.placed(vms.deps.db)
        assert (vm.implicit, vm.state) == (True, "running")
        return hub

    hub = world.run(body)
    assert named(hub)[0] == "image"
    assert world.calls == []


def test_a_browser_and_a_test_run_ask_the_hub_first(world: World) -> None:
    """Both check their start before they prepare it: that check no longer refuses what another device could take."""
    world.boundary = False

    async def body(vms: WorkVms) -> list[HubSide]:
        hubs = [HubSide("closed"), HubSide("closed")]
        asking(world, vms, hubs[0])
        with pytest.raises(OperationFailed) as caught:
            await open_browser(vms)
        assert caught.value.message == manager_module.NO_BOUNDARY
        asking(world, vms, hubs[1])
        with pytest.raises(OperationFailed) as caught:
            await bound(vms, Host(world), LIFETIME).execute(ctx({"kind": "unit", "command": "pytest -q"}))
        assert caught.value.message == manager_module.NO_BOUNDARY
        return hubs

    for hub in world.run(body):
        assert named(hub) == ["boundary", None]


def test_a_smaller_vm_is_never_given_up_for_a_chance_elsewhere(world: World) -> None:
    """A request for more cores replaces the VM of the scope only when this device can start the larger one: else the
    VM and its files stay, and the hub is not asked."""

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(standing="grant")
        asking(world, vms, hub)
        await vms.request(session(), {"cpus": 2})
        hub.asked.clear()
        world.boundary = False
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.message) == ("workvm_unavailable", manager_module.NO_BOUNDARY)
    assert hub.asked == []
    assert rows(world) == [("running", None, None, False)]
