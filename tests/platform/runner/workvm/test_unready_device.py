"""A start this device cannot take now asks the hub for another device before it is refused (ML-18,
`WorkVms._elsewhere`, contracts/changes/ML-18-UNREADY-DEVICE.md): no work image, the volume of the slot homes away or
the network boundary not holding.

`HubSide` of `test_placed_source.py` stands for the hub. Only a runner whose connection announced `work.placed` asks
(`Deps.asks_elsewhere`); without it the refusal is the one from before: its code, its message and its wait.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

import pytest

from agent_runner.admission import CI
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms

from .kit import CHILD, ORG, World, session
from .test_lifetime import HUB as LIFETIME
from .test_lifetime import Host, bound, ctx
from .test_placed_source import HubSide, answer, rows, wire
from .test_remote_calls_stream import PLACEMENT
from .test_task_vm_release import open_browser

MESSAGES = {
    "image": manager_module.NOT_READY,
    "volume": manager_module.NO_VOLUME,
    "boundary": manager_module.NO_BOUNDARY,
}
REASONS = pytest.mark.parametrize("reason", sorted(MESSAGES))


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


def asking(world: World, vms: WorkVms, hub: HubSide) -> None:
    """The runner knows the hub, takes placements up and announced `work.placed`."""
    wire(world, vms, hub)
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


@pytest.mark.parametrize("missing", ["feature", "hub", "placements"])
@REASONS
def test_without_the_feature_the_refusal_is_the_one_from_before(world: World, reason: str, missing: str) -> None:
    """Not announced (every runner today), no hub, or no placements taken up: the hub is never asked, and the code,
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
@pytest.mark.parametrize("last", ["closed", "grant"])
def test_a_start_the_hub_places_nowhere_else_is_refused_with_the_devices_reason(
    world: World, reason: str, last: str
) -> None:
    """`closed` (the switch off, no other device) or a grant to this device, which still cannot start: the ticket
    closes and the device's own checks answer as before, the volume waited for as before."""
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


def test_a_start_that_ends_after_its_placement_ends_retryable(world: World) -> None:
    """The hub placed the start and then ended the ticket: another request may be placed, so the end is retryable, not
    the device's refusal; the placement ends with it."""
    world.boundary = False

    async def body(vms: WorkVms) -> tuple[OperationFailed, HubSide]:
        hub = HubSide(answer("placed"), "closed")
        asking(world, vms, hub)
        return await refused(vms), hub

    failed, hub = world.run(body)
    assert (failed.code, failed.retryable) == ("workvm_unavailable", True)
    assert failed.message != MESSAGES["boundary"]
    assert len({asked["ticket"] for asked in hub.asked}) == 1
    assert [placement for placement, _ in hub.cancelled] == [PLACEMENT]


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
