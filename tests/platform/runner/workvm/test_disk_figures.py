"""The work VMs' disk figures of the heartbeat and the hub's final answer `impossible`
(contracts/changes/DISK-MEASURED.md, WORK-DISK.md; #1855).

The runner only measures and reports (rule E-76): the free space per volume and what the disks there may still take,
the disk of the image's clone base and what the ready agent pool VMs would give back; the hub judges them. When the hub
answers a start `impossible`, the start ends at once with the hub's message and is not asked again by the runner.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable, Mapping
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
from agent_runner.workvm.records import Pooled

from .kit import START, TASK_B, World, session

GIB = 1024
GIB_BYTES = 1024**3


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


def figures(world: World, free: int | None, *, ready: int = 0, agent_pool: int = 0, **settings: Any) -> dict[str, int]:
    """The heartbeat's disk figures of a device with `free` GiB measured free, `ready` ready work VM pool entries and
    one entry that boots, and an agent pool of `agent_pool` GiB."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, **settings})
    world.disk_free_gib = free

    async def pool_gib() -> int:
        return agent_pool

    async def body(vms: WorkVms) -> dict[str, int]:
        vms.deps = dataclasses.replace(vms.deps, agent_pool_gib=pool_gib)
        for index in range(ready):
            await records.pool_add(vms.deps.db, Pooled(f"wp-t-{index}", index, "img", 8192, "ready", START))
        await records.pool_add(vms.deps.db, Pooled("wp-t-boot", 9, "img", 8192, "starting", START))
        return await vms.disk_figures()

    return world.run(body)


@pytest.mark.parametrize("vm_class", [vm_size.M6, vm_size.M5])
def test_every_class_reports_its_measured_figures(world: World, vm_class: str) -> None:
    """An M6 of 2026-12-19 with 110 GiB really free: the figures are the measured free space and what the two pool
    entries (the pool's 4 cores each, ready or booting) may still take - no volume total, no reserve, no quota, and the
    same on class M5, which reported nothing before and was granted blindly."""
    found = figures(world, 110, ready=1, agent_pool=60, vm_class=vm_class)
    pool_disk = vm_size.disk_gib(4, vm_class)
    measured_s = found.pop("disk_measured_s")
    assert found == {
        "disk_container_free_mib": 110 * GIB,
        "disk_container_growth_mib": 2 * pool_disk * GIB,
        # review 2 of #1855: what a start takes back by itself - the ready pool entry, which a start of its cores
        # takes and any other start drops when its disk is short
        "workvm_disk_reclaim_mib": pool_disk * GIB,
        "workvm_disk_base_mib": 0,
        "workvm_disk_pool_mib": 60 * GIB,
    }
    # when it was measured, on the runner's clock, before the measurement (`diskroom.RESERVED_SQL`)
    assert measured_s == int(START.timestamp())


def test_a_pool_entry_of_a_larger_base_counts_the_disk_its_clone_really_got(world: World) -> None:
    """Review 1 of #1855 at the merge of develop (dfa7a4b): #1858 records the disk a pool entry's clone really got, and
    one cloned from an older, larger base keeps it (`Pooled.disk_gib`). The measured growth and what a start takes back
    count that disk - 100 GiB here beside the pool's 60 -, never the pool's size: else the hub could promise bytes
    the entry may still write. An entry without a recorded disk counts the pool's size (`records.disk_in_use`)."""
    world.disk_free_gib = 200
    pool_disk = vm_size.disk_gib(4, world.settings.vm_class)

    async def body(vms: WorkVms) -> dict[str, int]:
        await records.pool_add(vms.deps.db, Pooled("wp-t-large", 0, "img", 8192, "ready", START, 100))
        await records.pool_add(vms.deps.db, Pooled("wp-t-boot", 9, "img", 8192, "starting", START))
        return await vms.disk_figures()

    found = world.run(body)
    assert found["disk_container_growth_mib"] == (100 + pool_disk) * GIB
    assert found["workvm_disk_reclaim_mib"] == 100 * GIB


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


def yield_world(
    world: World,
    answers: list[str | Callable[[], str]],
    *,
    freed: int = 200,
    pool_vms: int = 1,
    prepare: Callable[[WorkVms], Awaitable[None]] | None = None,
    failing_finish: bool = False,
) -> tuple[list[str], list[str], Callable[[], Any], list[str]]:
    """A work start against a hub that answers `answers` in turn (then `closed`), on a device whose measured free
    disk is 0 and becomes `freed` GiB once `pool_vms` ready agent pool VMs are all claimed; `prepare` runs first in the
    work VMs."""
    world.settings = manager_module.Settings(**{**world.settings.__dict__, "vm_class": vm_size.M6})
    claimed: list[str] = []
    finished: list[str] = []
    sent: list[str] = []

    async def disk_measured(_pool_gib: int) -> diskfit.Figures | None:
        free = freed if len(claimed) == pool_vms else 0
        return diskfit.figures(free * GIB_BYTES, None, [])

    async def claim() -> Any:
        if len(claimed) == pool_vms:
            return None
        name = f"vm-pool-{len(claimed)}"
        claimed.append(name)

        async def finish() -> None:
            if failing_finish:
                raise RuntimeError("limactl delete failed")
            finished.append(name)

        return finish

    async def start(body: Mapping[str, Any]) -> str:
        sent.append(str(body["action"]))
        answer = answers.pop(0) if answers else "closed"
        return answer() if callable(answer) else answer

    async def body(vms: WorkVms) -> Any:
        vms.deps = dataclasses.replace(
            vms.deps, start_request=start, disk_measured=disk_measured, claim_agent_pool=claim
        )
        if prepare is not None:
            await prepare(vms)
        return await vms.request(session(), {"cpus": 1})

    return claimed, finished, lambda: world.run(body), sent


def test_a_claim_is_deleted_also_when_the_hold_fails(world: World) -> None:
    """Review 1 of 9a22120: the claimed pool VM's row is deleted at the claim; when the work VM's insert fails in the
    hold, the instance still goes (no running VM without a row)."""

    async def failing_insert(vms: WorkVms) -> None:
        async def insert(_row: Any) -> Any:
            raise OperationFailed("timeout", retryable=True, message="The work VM slot was taken; try again.")

        setattr(vms, "_insert", insert)  # noqa: B010 - the instance's own method, replaced for this scene

    claimed, finished, run, _sent = yield_world(world, [manager_module.GRANT_YIELD], prepare=failing_insert)
    with pytest.raises(OperationFailed):
        run()
    assert claimed == finished == ["vm-pool-0"]


def test_a_failed_deletion_is_logged_and_the_start_goes_on(world: World) -> None:
    claimed, finished, run, _sent = yield_world(world, [manager_module.GRANT_YIELD], failing_finish=True)
    assert run()["created"] is True
    assert (claimed, finished) == (["vm-pool-0"], [])
    assert any("pool_yield_delete_failed" in line for line in world.logs)


def test_every_pool_vm_claimed_and_still_short_gives_the_grant_back(world: World) -> None:
    """The order claims until the disk fits or no pool VM is left; still short, the start refuses its grant."""
    claimed, finished, run, sent = yield_world(world, [manager_module.GRANT_YIELD], freed=0, pool_vms=2)
    with pytest.raises(OperationFailed):
        run()
    assert claimed == finished == ["vm-pool-0", "vm-pool-1"]
    assert sent[:2] == ["poll", "refuse"]


def test_the_starts_own_reclaimable_disk_goes_before_the_agent_pool(world: World) -> None:
    """Review 1 of 9a22120: a ready work VM pool entry (or a stopped work VM) is the start's own disk to drop first; no
    agent pool VM goes while one is there."""

    async def own_pool(vms: WorkVms) -> None:
        await records.pool_add(vms.deps.db, Pooled("wp-t-own", 0, "img", 8192, "ready", START))

    seen: list[list[str]] = []

    async def drop_first(vms: WorkVms) -> None:
        await own_pool(vms)
        claim = vms.deps.claim_agent_pool

        async def counted() -> Any:
            # the work VM pool entry is gone before the first agent pool VM is claimed
            seen.append([entry.lima_name for entry in await records.pool(vms.deps.db)])
            return await claim()

        vms.deps = dataclasses.replace(vms.deps, claim_agent_pool=counted)

    claimed, _finished, run, _sent = yield_world(world, [manager_module.GRANT_YIELD], prepare=drop_first)
    assert run()["created"] is True
    assert claimed == ["vm-pool-0"]
    assert seen[0] == []


def test_a_renewed_grant_keeps_the_order_of_its_ticket(world: World) -> None:
    """Review 1 of 9a22120: a `grant_yield` the runner could not act on (the task's gate was closed for a cut
    decision) comes back as a plain `grant` from an older hub's renewal; the order still holds for that grant."""
    gated: list[set[str]] = []

    async def gate(vms: WorkVms) -> None:
        found = vms.deps.moves.gated
        found.add(str(session().task_id))
        gated.append(found)

    def opened() -> str:
        gated[0].clear()  # the cut decision ended: the gate is open again
        return "grant"

    claimed, finished, run, sent = yield_world(world, [manager_module.GRANT_YIELD, opened], prepare=gate)
    assert run()["created"] is True
    assert claimed == finished == ["vm-pool-0"]
    assert sent[:2] == ["poll", "poll"]


def test_a_yield_grant_claims_the_agent_pool_in_the_hold_and_starts(world: World) -> None:
    claimed, finished, run, _sent = yield_world(world, [manager_module.GRANT_YIELD])
    result = run()
    assert result["created"] is True
    assert claimed == finished == ["vm-pool-0"]  # the pool VM goes after the work VM's row booked it


def test_a_plain_grant_never_touches_the_agent_pool(world: World) -> None:
    """Without the hub's order the device evicts nothing: its disk refuses the grant, and the start ends when the hub
    answers what this runner does not know."""
    claimed, finished, run, sent = yield_world(world, ["grant"])
    with pytest.raises(OperationFailed):
        run()
    assert (claimed, finished) == ([], [])
    assert sent[:2] == ["poll", "refuse"]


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


def test_the_agent_pool_hooks_reach_the_vm_areas_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Deps.agent_pool_gib` and `Deps.claim_agent_pool` of the daemon ask the VM area's pool; the defaults of a
    process without one report nothing and claim nothing."""
    from agent_runner.vm import tasks as vm_tasks  # noqa: PLC0415 - the module the hooks import at their call

    async def finish() -> None:
        return None

    class Pool:
        async def ready_disk_gib(self) -> int:
            return 60

        async def claim_ready(self) -> Any:
            return finish

    context = SimpleNamespace()
    manager = SimpleNamespace(pool=Pool())
    monkeypatch.setattr(vm_tasks, "manager_for", lambda found: manager if found is context else None)
    assert asyncio.run(service.agent_pool_gib(context)) == 60
    assert asyncio.run(service.claim_agent_pool(context)) is finish

    async def defaults() -> tuple[int, Any]:
        return await manager_module._no_agent_pool_gib(), await manager_module._no_agent_pool_claim()

    assert asyncio.run(defaults()) == (0, None)


def test_the_area_reports_its_figures_through_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """`workvm.capacity.FIGURES` is found by the registry and merged by the VM area into the heartbeat."""
    assert workvm_capacity.FIGURES in registry.capacity_figures()
    context = SimpleNamespace()
    assert asyncio.run(workvm_capacity.figures(context)) == {}  # no work VMs in this process yet

    class Vms:
        async def disk_figures(self) -> dict[str, int]:
            return {"workvm_disk_room_mib": 1}

        async def stopped_figures(self) -> dict[str, int]:
            return {"work_vms_stopped": 2}

    monkeypatch.setattr(workvm_capacity, "existing", lambda _context: Vms())
    assert asyncio.run(workvm_capacity.figures(context)) == {"workvm_disk_room_mib": 1, "work_vms_stopped": 2}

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
    assert asyncio.run(link({"state": "grant_yield"}).start_request({})) == manager_module.GRANT_YIELD


def test_the_last_check_of_a_clone_holds_a_legacy_work_volume_as_well(world: World) -> None:
    """Review 1 of #1855: while the work volume still has a limit of its own, the runner's last check of a clone needs
    room there as well as in the container (`WorkVms._disk_fits`)."""

    async def body(vms: WorkVms) -> list[bool]:
        async def measured(_pool_gib: int) -> diskfit.Figures:
            return diskfit.Figures(100 * GIB, 10 * GIB, 30 * GIB, 20 * GIB)  # 10 GiB beside the reserve of 20

        vms.deps = dataclasses.replace(vms.deps, disk_measured=measured)
        return [await vms._disk_fits(10, 1, pool_gib=15), await vms._disk_fits(11, 1, pool_gib=15)]

    assert world.run(body) == [True, False]


def short_world(world: World, free: int) -> tuple[list[str], Callable[[], Any], Callable[[int], Any]]:
    """A device of 200 GiB (a reserve of 20) with `free` GiB free and one ready agent pool VM; every VM that goes gives
    10 GiB back."""
    state = {"free": free}
    given: list[str] = []

    async def finish() -> None:
        given.append("agent_pool")
        state["free"] += 10

    async def claim() -> Any:
        return None if "agent_pool" in given else finish

    async def disk_measured(_pool_gib: int) -> diskfit.Figures | None:
        return diskfit.figures(state["free"] * GIB_BYTES, None, [], 200 * GIB_BYTES)

    return given, claim, disk_measured


def test_a_short_disk_gives_unused_vms_back_one_per_pass(world: World) -> None:
    """ADR-2928: below the reserve and one further start (20 + 16 GiB) one unused VM goes per pass - the ready pool
    entry first, then the ready agent pool VM, then the oldest stopped work VM; a running one never does. With room
    nothing goes, and each change is logged once."""
    given, claim, disk_measured = short_world(world, 100)
    lines: list[str] = []

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 1})
        [stopped] = await records.live(vms.deps.db)
        await vms.stop(stopped, reason="idle")
        other = session("0193000a-0000-7000-8000-0000000000b2", task_id=TASK_B)  # another task: a VM of its own
        await vms.request(other, {"cpus": 1})
        await records.pool_add(vms.deps.db, Pooled("wp-t-ready", 7, "img", 8192, "ready", START, 60))
        vms.deps = dataclasses.replace(vms.deps, claim_agent_pool=claim, disk_measured=disk_measured, log=lines.append)
        assert await vms.space_pass() == 0  # 80 GiB beside the reserve
        given_low, claim_low, measured_low = short_world(world, 10)
        vms.deps = dataclasses.replace(vms.deps, claim_agent_pool=claim_low, disk_measured=measured_low)
        assert await vms.space_pass() == 1
        assert (await records.pool(vms.deps.db), given_low) == ([], [])
        assert await vms.space_pass() == 1
        assert given_low == ["agent_pool"]
        world.boundary = False  # no session can fetch its files now: the stopped one stays (Review 1 of #3330)
        assert await vms.space_pass() == 0
        world.boundary = True
        assert await vms.space_pass() == 1
        assert await records.live(vms.deps.db, "stopped") == []
        assert await vms.space_pass() == 0  # nothing unused is left: the running work VM stays
        assert len(await records.live(vms.deps.db, "running")) == 1
        vms.deps = dataclasses.replace(vms.deps, disk_measured=disk_measured)
        assert await vms.space_pass() == 0

    world.run(body)
    assert given == []
    assert [line for line in lines if "space_short" in line or "space_ok" in line] == [
        f"runner.workvm space_short room_mib={-10 * GIB}",
        f"runner.workvm space_ok room_mib={80 * GIB}",
    ]
    assert [line.split()[2] for line in lines if "space_given_back" in line] == [
        "from=pool",
        "from=agent_pool",
        "from=stopped",
    ]


def test_a_new_work_vm_is_refused_at_the_reserve_to_the_mib(world: World) -> None:
    """ADR-2928: a start is charged 16 GiB beside the reserve (a tenth of the container, here 92.6 GiB); one MiB less
    refuses it, and a VM being started counts before its blocks show in the free space. The warm pool also leaves
    room for a further start."""
    reserve = diskfit.reserve_mib(926 * GIB)
    free = {"mib": reserve + 16 * GIB, "starting": 0}

    async def measured(_pool_gib: int) -> diskfit.Figures:
        return diskfit.Figures(free["mib"], 900 * GIB, None, 0, 926 * GIB, container_starting_mib=free["starting"])

    async def body(vms: WorkVms) -> None:
        vms.deps = dataclasses.replace(vms.deps, disk_measured=measured)
        assert await vms._disk_fits(120, 8, pool_gib=60)
        free["mib"] -= 1
        assert not await vms._disk_fits(120, 8, pool_gib=60)
        free["mib"] += 1
        free["starting"] = 1
        assert not await vms._disk_fits(120, 8, pool_gib=60)
        free.update(mib=reserve + 48 * GIB, starting=0)
        assert await vms._disk_fits(120, 4, count=2, pool_gib=60, spare=1)
        free["mib"] -= 1
        assert not await vms._disk_fits(120, 4, count=2, pool_gib=60, spare=1)

    world.run(body)
