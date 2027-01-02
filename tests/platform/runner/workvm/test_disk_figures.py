"""The work VMs' disk figures of the heartbeat and the hub's final answer `impossible`
(contracts/changes/DISK-MEASURED.md, WORK-DISK.md; #1855).

The runner only measures and reports (rule E-76): the free space per volume and what the disks there may still take,
the disk of the image's clone base and what the stopped work VMs would give back; the hub judges them. When the hub
answers a start `impossible`, the start ends at once with the hub's message and is not asked again by the runner.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry, vm_size
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vm import diskfit, tasks
from agent_runner.workvm import capacity as workvm_capacity
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records, service
from agent_runner.workvm.manager import WorkVms

from .kit import START, TASK_B, World, session

GIB = 1024
GIB_BYTES = 1024**3


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


def figures(world: World, free: int | None, **settings: Any) -> dict[str, int]:
    """The heartbeat's disk figures of a device with `free` GiB measured free and one work VM of 4 cores."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, **settings})
    world.disk_free_gib = free

    async def body(vms: WorkVms) -> dict[str, int]:
        await vms.request(session(), {"cpus": 4})
        return await vms.disk_figures()

    return world.run(body)


@pytest.mark.parametrize("vm_class", [vm_size.M6, vm_size.M5])
def test_every_class_reports_its_measured_figures(world: World, vm_class: str) -> None:
    """An M6 of 2026-12-19 with 110 GiB really free: the figures are the measured free space and what the one work VM
    of 4 cores may still take - no volume total, no reserve, no quota, and the same on class M5, which reported nothing
    before and was granted blindly. No figure names a reserve of VMs."""
    found = figures(world, 110, vm_class=vm_class)
    measured_s = found.pop("disk_measured_s")
    assert found == {
        "disk_container_free_mib": 110 * GIB,
        "disk_container_growth_mib": vm_size.disk_gib(4, vm_class) * GIB,
        "workvm_disk_reclaim_mib": 0,  # only a stopped work VM is taken back by a start, and there is none
        "workvm_disk_base_mib": 0,
    }
    # when it was measured, on the runner's clock, before the measurement (`diskroom.RESERVED_SQL`)
    assert measured_s == int(START.timestamp())


def test_a_stopped_work_vm_counts_with_its_whole_disk_and_the_base_bounds_the_need(world: World) -> None:
    """A stopped work VM may grow again once it runs: its whole disk counts (its blocks' sharing is not known); the base
    of the image the device asked last is reported (no clone gets less)."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "vm_class": vm_size.M6})
    assert world.image is not None
    world.bases[world.image] = 50
    world.known_bases[world.image] = 50
    world.disk_free_gib = 200

    async def body(vms: WorkVms) -> dict[str, int]:
        await vms.request(session(), {"cpus": 1})
        [row] = await records.live(vms.deps.db)
        await vms.stop(row, reason="idle")
        return await vms.disk_figures()

    found = world.run(body)
    assert (found["disk_container_growth_mib"], found["workvm_disk_base_mib"]) == (50 * GIB, 50 * GIB)
    # the stopped work VM is what a start takes back by itself when its disk is short (`_drop_one_stopped`)
    assert found["workvm_disk_reclaim_mib"] == 50 * GIB


def test_an_unknown_free_space_reports_nothing(world: World) -> None:
    assert figures(world, None, vm_class=vm_size.M6) == {}


def test_a_grant_the_disk_does_not_hold_is_given_back(world: World) -> None:
    """The device's own measurement refuses the hub's grant, and the start ends when the hub answers what this runner
    does not know."""
    answers = ["grant"]
    sent: list[str] = []

    async def disk_measured() -> diskfit.Figures | None:
        return diskfit.figures(0, None, [])

    async def start(body: Mapping[str, Any]) -> str:
        sent.append(str(body["action"]))
        return answers.pop(0) if answers else "closed"

    async def body(vms: WorkVms) -> Any:
        vms.deps = dataclasses.replace(vms.deps, start_request=start, disk_measured=disk_measured)
        return await vms.request(session(), {"cpus": 1})

    with pytest.raises(OperationFailed):
        world.run(body)
    assert sent[:2] == ["poll", "refuse"]
    assert not any(operation == "clone" for operation, _ in world.calls)


def failing_link(error: Exception) -> service.HubLink:
    class Link(service.HubLink):
        async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            del target, body
            raise error

    return Link(SimpleNamespace())


@pytest.mark.parametrize(
    "error",
    [HubTransportError("unreachable"), HubRefusal(429, "rate_limited"), HubRefusal(503, "unavailable")],
)
def test_a_hub_that_does_not_answer_now_is_asked_again(error: Exception) -> None:
    """Review 2 of 99e1c6a: a transport failure, a 429 or a 5xx is no answer: the same ticket polls again."""
    assert asyncio.run(failing_link(error).start_request({})) == manager_module.NO_ANSWER


@pytest.mark.parametrize(("retry_after", "expected"), [(None, 60), (5, 5)])
def test_another_refusal_ends_the_start_retryably(retry_after: int | None, expected: int) -> None:
    """An older hub without the route (404) or any other refusal ends the start, retryable after the hub's
    `Retry-After` or 60 s."""
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(failing_link(HubRefusal(404, "not_found", retry_after=retry_after)).start_request({}))
    assert (caught.value.code, caught.value.retryable, caught.value.retry_after) == (
        "workvm_unavailable",
        True,
        expected,
    )


def test_the_area_reports_its_figures_through_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """`workvm.capacity.FIGURES` is found by the registry and merged by the VM area into the heartbeat."""
    assert workvm_capacity.FIGURES in registry.capacity_figures()
    context = SimpleNamespace()
    assert asyncio.run(workvm_capacity.figures(context)) == {}  # no work VMs in this process yet

    class Vms:
        async def disk_figures(self) -> dict[str, int]:
            return {"workvm_disk_room_mib": 1}

    monkeypatch.setattr(workvm_capacity, "existing", lambda _context: Vms())
    assert asyncio.run(workvm_capacity.figures(context)) == {"workvm_disk_room_mib": 1}

    async def first(_context: Any) -> dict[str, int]:
        return {"a": 1, "b": 1}

    async def second(_context: Any) -> dict[str, int]:
        return {"b": 2}

    assert asyncio.run(tasks.figures_of(context, [first, second])()) == {"a": 1, "b": 2}


def test_a_registry_figure_that_is_not_callable_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workvm_capacity, "FIGURES", 1)
    with pytest.raises(Exception, match="registry_invalid"):
        registry.capacity_figures()


def link(answer: dict[str, Any]) -> service.HubLink:
    class Link(service.HubLink):
        async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            del target, body
            return answer

    return Link(SimpleNamespace())


def test_the_hubs_impossible_ends_the_start_with_its_message() -> None:
    message = "A VM of 8 cores needs 120 GiB of disk, which no device this session may use can ever hold."
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(link({"state": "impossible", "reason": "disk", "message": message}).start_request({}))
    assert (caught.value.code, caught.value.retryable, caught.value.message) == ("workvm_unavailable", False, message)
    with pytest.raises(OperationFailed) as bare:
        asyncio.run(link({"state": "impossible"}).start_request({}))
    assert bare.value.message == service.IMPOSSIBLE_TEXT
    # the backstop ended this ticket's wait: a later request may find the disk free, so it is retryable
    with pytest.raises(OperationFailed) as waited:
        asyncio.run(link({"state": "impossible", "reason": "wait", "message": "waited"}).start_request({}))
    assert (waited.value.retryable, waited.value.retry_after) == (True, manager_module.ASK_AGAIN_S)
    assert asyncio.run(link({"state": "waiting"}).start_request({})) == "waiting"


def test_the_last_check_of_a_clone_holds_a_legacy_work_volume_as_well(world: World) -> None:
    """Review 1 of #1855: while the work volume still has a limit of its own, the runner's last check of a clone needs
    room there as well as in the container (`WorkVms._disk_fits`)."""

    async def body(vms: WorkVms) -> list[bool]:
        async def measured() -> diskfit.Figures:
            return diskfit.Figures(100 * GIB, 10 * GIB, 30 * GIB, 20 * GIB)  # 10 GiB beside the reserve of 20

        vms.deps = dataclasses.replace(vms.deps, disk_measured=measured)
        return [await vms._disk_fits(10), await vms._disk_fits(11)]

    assert world.run(body) == [True, False]


def free_disk(free: int) -> Callable[[], Any]:
    """`Deps.disk_measured` of a device of 200 GiB (a reserve of 20) with `free` GiB free."""

    async def disk_measured() -> diskfit.Figures | None:
        return diskfit.figures(free * GIB_BYTES, None, [], 200 * GIB_BYTES)

    return disk_measured


def test_a_short_disk_gives_unused_vms_back_one_per_pass(world: World) -> None:
    """ADR-2928: below the reserve and one further start (20 + 16 GiB) one unused VM goes per pass - the oldest stopped
    work VM; a running one never does. With room nothing goes, and each change is logged once."""
    lines: list[str] = []

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 1})
        [stopped] = await records.live(vms.deps.db)
        await vms.stop(stopped, reason="idle")
        other = session("0193000a-0000-7000-8000-0000000000b2", task_id=TASK_B)  # another task: a VM of its own
        await vms.request(other, {"cpus": 1})
        vms.deps = dataclasses.replace(vms.deps, disk_measured=free_disk(100), log=lines.append)
        assert await vms.space_pass() == 0  # 80 GiB beside the reserve
        vms.deps = dataclasses.replace(vms.deps, disk_measured=free_disk(10))
        world.boundary = False  # no session can fetch its files now: the stopped one stays (Review 1 of #3330)
        assert await vms.space_pass() == 0
        world.boundary = True
        assert await vms.space_pass() == 1
        assert await records.live(vms.deps.db, "stopped") == []
        assert await vms.space_pass() == 0  # nothing unused is left: the running work VM stays
        assert len(await records.live(vms.deps.db, "running")) == 1
        vms.deps = dataclasses.replace(vms.deps, disk_measured=free_disk(100))
        assert await vms.space_pass() == 0

    world.run(body)
    assert [line for line in lines if "space_short" in line or "space_ok" in line] == [
        f"runner.workvm space_short room_mib={-10 * GIB}",
        f"runner.workvm space_ok room_mib={80 * GIB}",
    ]
    assert [line.split()[2] for line in lines if "space_given_back" in line] == ["from=stopped"]


def test_a_new_work_vm_is_refused_at_the_reserve_to_the_mib(world: World) -> None:
    """ADR-2928: a start is charged 16 GiB beside the reserve (a tenth of the container, here 92.6 GiB); one MiB less
    refuses it, and a VM being started counts before its blocks show in the free space."""
    reserve = diskfit.reserve_mib(926 * GIB)
    free = {"mib": reserve + 16 * GIB, "starting": 0}

    async def measured() -> diskfit.Figures:
        return diskfit.Figures(free["mib"], 900 * GIB, None, 0, 926 * GIB, container_starting_mib=free["starting"])

    async def body(vms: WorkVms) -> None:
        vms.deps = dataclasses.replace(vms.deps, disk_measured=measured)
        assert await vms._disk_fits(120)
        free["mib"] -= 1
        assert not await vms._disk_fits(120)
        free["mib"] += 1
        free["starting"] = 1
        assert not await vms._disk_fits(120)

    world.run(body)
