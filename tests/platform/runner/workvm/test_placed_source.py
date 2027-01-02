"""The work VMs of this device's sessions on other devices (ML-18, `agent_runner.workvm.placed_source`) on a real runner
store: the start the hub answers `placed`, the record and its call key, the end of the placement with the VM, the pass
that finds the VMs again after a restart and ends a lost one, and the calls over the device sockets.

`HubSide` stands for the hub's two routes (`work-start` and `work-placements/cancel`). The calls run through the hub's
own stream (`test_remote_calls_stream.Hub`) and the target's own server; the rest uses the manager with the kit's
fake guest, whose Lima calls (`world.calls`) show that nothing starts on this device.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner import sealfile
from agent_runner.crypto import storage
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import stream
from agent_runner.runplace.source import Keys
from agent_runner.sync.http import HubRefusal
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.vnc.screen import VmScreen
from agent_runner.vnc.screen import argv as screen_argv
from agent_runner.workvm import calls, jobs, placed_source, reconcile, records, remote, service
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.placed_source import Party, PlacedShell, PlacedSource
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.work_cap import Cap

from .kit import CHILD, ORG, SESSION, START, TASK, WG, World, session
from .test_remote_calls_stream import PLACEMENT, A, B
from .test_remote_calls_stream import Hub as Sockets
from .test_remote_processes import ECHO, Program
from .test_remote_shell import JOBS, PUSHED, SimVm, sealed_scratch, tar_of
from .test_remote_shell import placed as linked
from .test_task_vm_release import open_browser

OTHER = "0193002d-0000-7000-8000-0000000000d2"
KEY = b"k" * 32
ID = "wvm-0000000a"


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def answer(state: str | None, placement: Any = PLACEMENT, reason: str | None = None) -> dict[str, Any]:
    """The hub's answer `placed` as `HubLink.start_request` hands it on."""
    return {
        "state": "placed",
        "placement_id": placement,
        "device_id": B,
        "placement_state": state,
        "reason": reason,
    }


class HubSide:
    """The hub's routes for one source: `answers` to the polls in turn, then `standing`; the placements it was told to
    end (`cancelled`), refused with `refusal` while that is set. `on_poll` runs before the poll of that number. It keeps
    no disk of a stopped VM and refuses that body like a hub from before it (`test_placed_stopped_source.py` has one
    that does), so every stop ends the placement."""

    def __init__(self, *answers: Any, standing: Any = None) -> None:
        self.answers = list(answers)
        self.standing = standing if standing is not None else answer("running")
        self.asked: list[dict[str, Any]] = []
        self.cancelled: list[tuple[str, str]] = []
        self.refusal: Exception | None = None
        self.on_poll: dict[int, Callable[[], Coroutine[Any, Any, None]]] = {}

    @property
    def actions(self) -> list[str]:
        return [body["action"] for body in self.asked]

    async def start(self, body: Mapping[str, Any]) -> Any:
        self.asked.append(dict(body))
        if body["action"] == "close":
            return "closed"
        if len(self.asked) in self.on_poll:
            await self.on_poll[len(self.asked)]()
        found = self.answers.pop(0) if self.answers else self.standing
        if isinstance(found, Exception):
            raise found
        return found

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert path == "/v1/device/work-placements/cancel"
        if self.refusal is not None:
            raise self.refusal
        if "action" in body:
            raise HubRefusal(400, "request_invalid")
        self.cancelled.append((body["placement_id"], body["reason"]))
        return {"state": "cancelled", "target": B}


def wire(world: World, vms: WorkVms, hub: HubSide, party: Party | None = None) -> PlacedSource:
    placed = PlacedSource(vms.deps.db, lambda: KEY, hub.post, lambda: party, world.logs.append)
    vms.deps.start_request = hub.start
    vms.deps.placed = placed
    return placed


def party_knowing(own: bool | None) -> Party:
    """This device with the keys of the target `B` for the organization `ORG`: an own device of it, a platform device,
    or (None) a device its verified logs do not know."""

    def peer_keys(device: str, org: str) -> Keys | None:
        return None if own is None or (device, org) != (B, ORG) else Keys(b"k" * 32, b"s" * 32, own=own)

    return Party(device=A, client=None, peer_keys=peer_keys, signing=Ed25519PrivateKey.generate())


def placed_vm(**changes: Any) -> WorkVm:
    row = WorkVm(
        id=ID,
        lima_name=f"placed-{changes.get('id', ID)}",
        slot=records.NO_SLOT,
        scope="task",
        task_id=TASK,
        session_id=None,
        requested_by=SESSION,
        implicit=False,
        org_id=ORG,
        wg_id=WG,
        owner_id=None,
        size=None,
        cpus=4,
        memory_mib=8192,
        disk_gib=50,
        image="",
        state="running",
        created_at=START,
        last_used_at=START,
        stopped_at=None,
        remote_placement=PLACEMENT,
        remote_target=B,
        remote_ticket="a" * 16,
    )
    return dataclasses.replace(row, **changes)


async def recorded(vms: WorkVms, **changes: Any) -> WorkVm:
    """A placed VM of an earlier daemon in the store, with its sealed key."""
    row = placed_vm(**changes)
    context = storage.work_call_context(row.id, str(row.remote_placement))
    sealed = storage.seal_local(KEY, placed_source.PURPOSE, context, remote.new_key())
    return await records.insert(vms.deps.db, row, remote_key=sealed)


def live_session(world: World, state: str = "working") -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, %s) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
            (SESSION, TASK, ORG, WG, state, START),
        )


def rows(world: World) -> list[tuple[Any, ...]]:
    """State, reason, placement and whether the key is still there, of every VM."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return conn.execute(
            "SELECT state, delete_reason, remote_placement::text, remote_key IS NOT NULL FROM runner.workvm ORDER BY id"
        ).fetchall()


def move_browser_vm(world: World) -> None:
    """The one VM of the store, a browser session's, as if the hub had placed it on another device."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE runner.workvm SET slot = NULL, remote_placement = %s, remote_target = %s, remote_ticket = 'a'",
            (PLACEMENT, B),
        )


def events(world: World) -> list[tuple[str, str | None]]:
    """What happened to the VMs, from the log; no event of the runner names a work VM (ADR-3022)."""
    assert not [kind for _, kind, _ in world.events if kind.startswith("workvm.")]
    return world.vm_states()


def opened(sealed: bytes | None, workvm_id: str, placement: str) -> bytes:
    assert sealed is not None
    return storage.open_local(KEY, "work_call_key", storage.work_call_context(workvm_id, placement), sealed)


# -- the start -------------------------------------------------------------------------------------------------------


def test_a_placed_start_waits_for_its_target_and_starts_nothing_here(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], WorkVm, bytes | None, list[Any]]:
        hub = HubSide("waiting", answer("placed"), answer("accepted"), answer("running"))
        states: list[str] = []

        async def look() -> None:
            states.append((await records.placed(vms.deps.db))[0].state)
            assert await records.disk_starting(vms.deps.db, 0) == 0  # its disk starts on the other device

        hub.on_poll = {3: look, 4: look}
        placed = wire(world, vms, hub)
        made = await vms.request(session(), {"cpus": 4})
        assert states == ["starting", "starting"]  # recorded before its target has it, running only on the hub's word
        vm = await records.for_session(vms.deps.db, task_id=TASK, session_id=SESSION)
        assert vm is not None
        assert placed.known == {vm.id}
        assert hub.actions == ["poll"] * 4 + ["close"]
        assert {body["ticket"] for body in hub.asked} == {vm.remote_ticket}
        assert hub.cancelled == []
        assert not vms.hub_calls
        here = [
            await records.live(vms.deps.db),
            await records.used_slots(vms.deps.db),
            await records.vm_slots(vms.deps.db),
            await records.memory_in_use(vms.deps.db),
            await records.disk_in_use(vms.deps.db, 0),
            await records.disks(vms.deps.db),
        ]
        return made, vm, await records.remote_key(vms.deps.db, vm.id), here

    made, vm, sealed, here = world.run(body)
    assert (made["created"], made["workvm_id"]) == (True, vm.id)
    assert (vm.state, vm.slot, vm.image, vm.cpus) == ("running", records.NO_SLOT, "", 4)
    assert (vm.remote_placement, vm.remote_target) == (PLACEMENT, B)
    assert len(opened(sealed, vm.id, PLACEMENT)) == 32
    assert here == [[], set(), set(), 0, 0, []]
    assert world.calls == []  # no clone, start or deletion of Lima on this device
    assert [state for state, _ in events(world)].count("created") == 1
    [phases] = [line for line in world.logs if line.startswith("runner.workvm start_phases")]
    assert " pooled=0 " in phases


def test_another_placement_of_the_hub_replaces_the_first_under_a_fresh_key(world: World) -> None:
    """The first target refused the VM before it started: the hub placed it again, and the one record follows."""

    async def body(vms: WorkVms) -> tuple[list[bytes], HubSide]:
        hub = HubSide(answer("placed"), answer("placed", OTHER), answer("running", OTHER))
        keys: list[bytes] = []

        async def keep() -> None:
            [row] = await records.placed(vms.deps.db)
            keys.append(opened(await records.remote_key(vms.deps.db, row.id), row.id, str(row.remote_placement)))

        hub.on_poll = {2: keep, 3: keep}
        wire(world, vms, hub)
        await vms.request(session(), {"cpus": 4})
        return keys, hub

    keys, hub = world.run(body)
    assert len(set(keys)) == 2
    assert hub.cancelled == []  # the hub gave the first one up itself
    assert rows(world) == [("running", None, OTHER, True)]


def test_a_grant_to_this_device_after_a_placement_starts_the_vm_here(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[WorkVm, PlacedSource, HubSide]:
        hub = HubSide(answer("placed"), "waiting", "grant")
        placed = wire(world, vms, hub)
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        return vm, placed, hub

    vm, placed, hub = world.run(body)
    assert (vm.state, vm.remote_placement, vm.remote_ticket) == ("running", None, None)
    assert vm.slot >= 0
    assert "clone" in {name for name, _ in world.calls}
    assert (placed.known, hub.cancelled) == (set(), [])
    assert rows(world) == [("running", None, None, False)]


def test_a_grant_to_this_device_forgets_the_placed_vm(world: World) -> None:
    """The VM that starts here has an ID of its own: the allocation of the one that never started does not stay."""

    async def body(vms: WorkVms) -> None:
        wire(world, vms, HubSide(answer("placed"), "waiting", "grant"))
        vm = await vms.obtain(session(), scope="run", cpus=4)
        assert vm.remote_placement is None
        assert set(vms.allocated) == {vm.id}

    world.run(body)


def test_an_implicit_start_granted_to_this_device_keeps_its_id(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """An implicit start keeps its VM's ID wherever the VM starts."""

    async def body(vms: WorkVms) -> None:
        placed = wire(world, vms, HubSide(answer("placed"), "waiting", "grant"))
        real_moved, given_up = placed.moved_here, []

        async def moved(manager: WorkVms, waiter: Any) -> None:
            given_up.append(waiter.workvm_id)
            await real_moved(manager, waiter)

        monkeypatch.setattr(placed, "moved_here", moved)
        arguments = {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        while vms.starting:
            await asyncio.sleep(0.01)
        [vm] = await records.live(vms.deps.db)
        assert (vm.implicit, vm.state) == (True, "running")
        assert given_up == [vm.id]

    world.run(body)


@pytest.mark.parametrize("known", [True, False], ids=["switch-off", "standalone"])
def test_without_an_answer_placed_a_start_goes_as_before(world: World, known: bool) -> None:
    """A hub whose switch is off, or an older one, never answers `placed`: the grant starts the VM here, no route of
    the placements is asked and no record names one - as in a runner that knows no placements at all."""

    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide("waiting", "grant")
        wire(world, vms, hub)
        if not known:
            vms.deps.placed = None
        made = await vms.request(session(), {"cpus": 4})
        assert (await vms.release(session(), {}))["workvm_id"] == made["workvm_id"]
        return hub.actions, hub

    actions, hub = world.run(body)
    assert actions == ["poll", "poll", "close"]
    assert hub.cancelled == []
    assert rows(world) == [("deleted", "released", None, False)]
    assert {"clone", "start", "delete"} <= {name for name, _ in world.calls}


def test_a_runner_without_placements_ends_a_start_answered_placed(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        wire(world, vms, HubSide(answer("placed")))
        vms.deps.placed = None
        await vms.request(session(), {"cpus": 4})

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert (caught.value.code, caught.value.retryable) == ("workvm_unavailable", True)
    assert (rows(world), world.calls) == ([], [])


ONE_CORE = Cap(1, frozenset({"task", "session", "browser"}))
"""The hub's one-core rule of the session scopes (`work_cap_scopes`), as it comes while a ticket waits."""


def capped(vms: WorkVms) -> Callable[[], Coroutine[Any, Any, None]]:
    """A hook of `HubSide.on_poll`: the hub's cap comes while the poll is on its way."""

    async def comes() -> None:
        vms.deps.work_max_cpus = lambda: ONE_CORE

    return comes


def test_a_cap_that_comes_while_the_ticket_waits_ends_the_start_before_its_next_poll(world: World) -> None:
    """The defect of #4329: a start the hub held waiting kept its size when the cap came and was placed with it. The
    cap is judged again before each poll: the start ends with `vm_size_invalid` and its ticket closes."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", answer("placed"), answer("running"))
        hub.on_poll = {1: capped(vms)}
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert caught.value.code == "vm_size_invalid"
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll", "close"]
    assert (hub.cancelled, rows(world), world.calls) == ([], [], [])


@pytest.mark.parametrize("state", ["placed", "accepted"])
def test_a_cap_that_comes_with_the_first_placement_ends_exactly_that_placement(world: World, state: str) -> None:
    """Review 2 of #4367: the answer that named the first placement came with the cap, which refused the start before
    the placement was recorded, so nothing here could end it, and a VM whose `started` won against the `close` ran on
    its target until the orphan pass. The placement is recorded first, and the refusal ends exactly it (`cancel`, which
    also ends a VM that started meanwhile); nothing starts here."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", answer(state), answer("running"))
        hub.on_poll = {2: capped(vms)}
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert caught.value.code == "vm_size_invalid"
        return hub

    hub = world.run(body)
    assert hub.actions == ["poll", "poll", "close"]
    assert [placement for placement, _ in hub.cancelled] == [PLACEMENT]
    assert [(state, placement) for state, _, placement, _ in rows(world)] == [("deleted", PLACEMENT)]
    assert world.calls == []


def test_a_cap_that_comes_after_the_placement_was_taken_ends_it_before_it_runs(world: World) -> None:
    """The placement was taken and its VM does not run yet when the cap comes: the start ends, and so does the
    placement on its target."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("accepted"), answer("running"))
        hub.on_poll = {2: capped(vms)}
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert caught.value.code == "vm_size_invalid"
        return hub

    hub = world.run(body)
    assert [placement for placement, _ in hub.cancelled] == [PLACEMENT]
    assert hub.actions[-1] == "close"
    assert [state for state, *_ in rows(world)] == ["deleted"]


def test_a_placed_vm_that_runs_when_the_cap_comes_is_kept_as_one_of_this_device(world: World) -> None:
    """A VM that runs already on its target is held as a VM of this device that booted before the cap: the start takes
    it, nothing ends it."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        hub.on_poll = {2: capped(vms)}
        wire(world, vms, hub)
        await vms.request(session(), {"cpus": 4})
        return hub

    hub = world.run(body)
    assert hub.cancelled == []
    assert rows(world) == [("running", None, PLACEMENT, True)]


@pytest.mark.parametrize("named", [True, False])
def test_each_poll_names_the_scope_only_while_the_hub_takes_it(world: World, named: bool) -> None:
    """The source says what the VM is for (`scope`) in every poll, and only to a hub that names `work_start_scope`, so
    an older hub never gets a field it refuses."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", answer("placed"), answer("running"))
        wire(world, vms, hub)
        vms.deps.names_scope = lambda: named
        await vms.request(session(), {"cpus": 4})
        return hub

    hub = world.run(body)
    polls = [body for body in hub.asked if body["action"] == "poll"]
    assert len(polls) == 3
    assert [body.get("scope") for body in polls] == (["task"] * 3 if named else [None] * 3)


def older_hub(
    hub: HubSide, *, refuses_all: bool = False, rolled_back: Callable[[], bool] = lambda: True
) -> Callable[[Mapping[str, Any]], Coroutine[Any, Any, Any]]:
    """The work start route of a hub from before `work_start_scope` (a rollback) through the runner's own
    `service.HubLink`: while `rolled_back` says so its validation refuses a body with the unknown field `scope`
    `400 request_invalid`, every other one goes to `hub`; `refuses_all`: it refuses the one without as well."""

    class Link(service.HubLink):
        async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            assert target == "/v1/device/work-start"
            if ("scope" in body and rolled_back()) or refuses_all:
                hub.asked.append(dict(body))
                raise HubRefusal(400, "request_invalid")
            found = await hub.start(body)
            return found if isinstance(found, Mapping) else {"state": found}

    return Link(SimpleNamespace()).start_request


def scopes(hub: HubSide) -> list[tuple[str, str | None]]:
    """The action and the scope of every request the hub got, refused ones included."""
    return [(body["action"], body.get("scope")) for body in hub.asked]


def test_a_hub_that_refuses_the_scope_is_asked_once_more_without_it(world: World) -> None:
    """Review 2 of #4367: a runner that still holds the device state of a newer hub names the scope to a hub rolled back
    to before it, which refuses the field, and the start failed. Each request of the ticket is sent once more without
    the scope, and the next one names it again (Review 2 of 1b3c5a18: a ticket that dropped it once named it never
    again); the start goes on as one of an older runner."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", "grant")
        wire(world, vms, hub)
        vms.deps.names_scope = lambda: True
        vms.deps.start_request = older_hub(hub)
        made = await vms.request(session(), {"cpus": 4})
        assert made["created"] is True
        return hub

    hub = world.run(body)
    assert scopes(hub) == [("poll", "task"), ("poll", None), ("poll", "task"), ("poll", None), ("close", None)]
    assert len({body["ticket"] for body in hub.asked}) == 1


def test_a_hub_rolled_back_and_upgraded_again_within_a_ticket_gets_the_scope_back(world: World) -> None:
    """Review 2 of 1b3c5a18: the hub goes back to a version before `work_start_scope` while a ticket waits, and up
    again. The refused request is sent once without the scope; every request after the upgrade names it again, so the
    hub can place the start (it places only a start that names its scope)."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("waiting", "waiting", "grant")
        rolled = [True]

        async def upgraded() -> None:
            rolled[0] = False

        hub.on_poll = {2: upgraded}  # the second request reaches the hub: from then on it takes the field again
        wire(world, vms, hub)
        vms.deps.names_scope = lambda: True
        vms.deps.start_request = older_hub(hub, rolled_back=lambda: rolled[0])
        made = await vms.request(session(), {"cpus": 4})
        assert made["created"] is True
        return hub

    hub = world.run(body)
    assert scopes(hub) == [("poll", "task"), ("poll", None), ("poll", "task"), ("poll", "task"), ("close", None)]


def test_the_pass_hears_how_a_placement_stands_through_a_rollback_and_an_upgrade(world: World) -> None:
    """Review 2 of 1b3c5a18: the polls of a placed VM's ticket (`_standing`) bypassed the fallback, so a hub rolled back
    refused them and its word on the placement counted as none: a placement that ended went on here. Through the one
    fallback of `service.HubLink.start_request` the pass hears the hub's word, and names the scope again once the hub
    takes it."""
    live_session(world)

    async def body(vms: WorkVms) -> tuple[list[str], list[str], HubSide]:
        hub = HubSide(standing=answer("running"))
        rolled = [True]
        placed = wire(world, vms, hub)
        placed.names_scope = lambda: True
        vms.deps.start_request = older_hub(hub, rolled_back=lambda: rolled[0])
        await recorded(vms)
        first = await placed.settle(vms)
        rolled[0] = False
        hub.standing = answer("lost", reason="lease")
        return first, await placed.settle(vms), hub

    first, then, hub = world.run(body)
    assert (first, then) == ([], [ID])
    assert scopes(hub) == [("poll", "task"), ("poll", None), ("poll", "task")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


def test_a_refusal_of_the_request_without_the_scope_ends_the_start(world: World) -> None:
    """The second ask is the only one: a hub that refuses it as well ends the start retryably, with no loop and no
    refusal swallowed."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide("grant")
        wire(world, vms, hub)
        vms.deps.names_scope = lambda: True
        vms.deps.start_request = older_hub(hub, refuses_all=True)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.code, caught.value.retryable) == ("workvm_unavailable", True)
        return hub

    hub = world.run(body)
    polls = [body.get("scope") for body in hub.asked if body["action"] == "poll"]
    assert polls == ["task", None]
    assert world.calls == []


def test_a_refusal_without_the_scope_is_never_asked_again() -> None:
    """A request that named no scope and is refused `400 request_invalid` is no refusal of the scope: it ends the start
    as every other refusal. One that named it is sent once more without it, and that refusal counts; no sender sees
    `ScopeRefused` (`service.HubLink.start_request`)."""

    async def refused(body: Mapping[str, Any]) -> tuple[type[Exception], list[tuple[str, str | None]]]:
        hub = HubSide()
        with pytest.raises(OperationFailed) as caught:
            await older_hub(hub, refuses_all=True)(body)
        return type(caught.value), scopes(hub)

    assert asyncio.run(refused({"action": "poll"})) == (OperationFailed, [("poll", None)])
    assert asyncio.run(refused({"action": "poll", "scope": "task"})) == (
        OperationFailed,
        [("poll", "task"), ("poll", None)],
    )


@pytest.mark.parametrize(
    "bad",
    [answer("lost"), answer("cancelled", None), answer(None), answer("placed", "no-uuid"), answer("placed", None)],
    ids=["lost", "cancelled", "no-state", "no-uuid", "no-placement"],
)
def test_an_ended_or_malformed_placement_ends_the_start(world: World, bad: dict[str, Any]) -> None:
    async def body(vms: WorkVms, first: tuple[Any, ...]) -> HubSide:
        hub = HubSide(*first, bad)
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.code, caught.value.retryable) == ("workvm_unavailable", True)
        assert caught.value.retry_after == manager_module.ASK_AGAIN_S
        return hub

    hub = world.run(lambda vms: body(vms, ()))  # before any record: nothing to end
    assert (hub.cancelled, rows(world)) == ([], [])
    hub = world.run(lambda vms: body(vms, (answer("placed"),)))  # its record ends with its placement
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]
    assert "created" not in {state for state, _ in events(world)}


def test_a_start_whose_target_never_reports_ends_with_the_time_of_the_queue(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(standing=answer("accepted"))
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.code, caught.value.retryable) == ("timeout", True)
        return hub

    hub = world.run(body)
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert hub.actions[-1] == "close"
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


def test_a_cancelled_start_ends_its_placement(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"))
        entered = asyncio.Event()

        async def hang() -> None:
            entered.set()
            await asyncio.Event().wait()

        hub.on_poll = {2: hang}
        wire(world, vms, hub)
        pending = asyncio.create_task(vms.request(session(), {"cpus": 4}))
        await entered.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


@pytest.mark.parametrize(
    ("second", "ended"),
    [
        (answer("accepted"), [(PLACEMENT, "session_ended")]),
        (answer("running"), [(PLACEMENT, "session_ended")]),
        (answer("placed", OTHER), [(PLACEMENT, "session_ended"), (OTHER, "stopped")]),
    ],
    ids=["accepted", "running", "placed-again"],
)
def test_a_vm_given_up_while_it_starts_never_runs(
    world: World, second: dict[str, Any], ended: list[tuple[str, str]]
) -> None:
    """The session ends between two polls: its record is gone, so no answer brings the VM back, and a placement the
    hub made meanwhile ends as well."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), second)

        async def give_up() -> None:
            [row] = await records.placed(vms.deps.db)
            assert await vms.delete(row, reason="session_ended")

        hub.on_poll = {2: give_up}
        wire(world, vms, hub)
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})
        return hub

    assert world.run(body).cancelled == ended
    assert rows(world) == [("deleted", "session_ended", PLACEMENT, False)]


def test_a_second_vm_of_the_scope_ends_the_placement(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"))

        async def another() -> None:
            await recorded(vms, remote_placement=OTHER)

        hub.on_poll = {1: another}
        wire(world, vms, hub)
        with pytest.raises(OperationFailed) as caught:
            await vms.request(session(), {"cpus": 4})
        assert (caught.value.code, caught.value.retryable) == ("timeout", True)
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("running", None, OTHER, True)]


def test_an_abandoned_start_that_fails_is_ended_by_the_pass(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide(answer("placed"), "closed")
        placed = wire(world, vms, hub)

        async def broken(_vms: WorkVms, _waiter: Any) -> None:
            raise RunnerError("store_unavailable")

        monkeypatch.setattr(placed, "abandon", broken)
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})
        assert [vm.state for vm in await records.placed(vms.deps.db)] == ["starting"]
        return await placed.settle(vms), hub

    ended, hub = world.run(body)
    assert len(ended) == 1
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert any(line.startswith("runner.workvm placed_abandon_failed") for line in world.logs)
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


# -- the end ---------------------------------------------------------------------------------------------------------


def test_a_release_ends_the_placement_and_its_job(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        made = await vms.request(session(), {"cpus": 4})
        arguments = {"cpus": 4, "command": "sleep 600", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        assert len(vms.runs) == 1
        assert await vms.release(session(), {}) == {"released": True, "workvm_id": made["workvm_id"]}
        assert (vms.runs, placed.known) == ({}, set())
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "released")]
    assert rows(world) == [("deleted", "released", PLACEMENT, False)]
    assert events(world)[-1] == ("deleted", "released")
    assert any(" job_lost " in line and " reason=released" in line for line in world.logs)
    assert world.calls == []


@pytest.mark.parametrize(
    ("end", "told"),
    [
        (lambda vms: vms.close_task(TASK), "task_closed"),
        (lambda vms: vms.session_ended(session()), "session_ended"),
        (lambda vms: vms.pause(session(), reason="session_paused"), "stopped"),
    ],
    ids=["task", "session", "pause"],
)
def test_every_end_of_the_vm_ends_its_placement(
    world: World, end: Callable[[WorkVms], Coroutine[Any, Any, Any]], told: str
) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        wire(world, vms, hub)
        await recorded(vms)
        await end(vms)
        assert await vms.task_vms(TASK) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, told)]
    assert rows(world)[0][0] == "deleted"


def test_an_organization_without_credit_loses_its_placed_vm(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide()
        wire(world, vms, hub)
        await recorded(vms)
        assert await reconcile.credit_pass(vms) == []
        world.exhausted.add(ORG)
        return await reconcile.credit_pass(vms), hub

    ended, hub = world.run(body)
    assert (ended, hub.cancelled) == ([ID], [(PLACEMENT, "stopped")])
    assert rows(world) == [("deleted", "credit_exhausted", PLACEMENT, False)]


def test_without_credit_only_a_placed_vm_ends_while_the_volume_of_this_device_is_away(world: World) -> None:
    """The volume holds the disks of this device's VMs alone: theirs wait for it, a placed one ends at once."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], str]:
        local = await vms.request(session(), {"cpus": 4})
        hub = HubSide()
        wire(world, vms, hub)
        await recorded(vms, scope="session", session_id=SESSION)
        world.exhausted.add(ORG)
        world.volume = False
        away = await reconcile.credit_pass(vms)
        assert hub.cancelled == [(PLACEMENT, "stopped")]
        assert [(vm.id, vm.state) for vm in await records.live(vms.deps.db)] == [(local["workvm_id"], "running")]
        world.volume = True
        return away, await reconcile.credit_pass(vms), local["workvm_id"]

    away, back, local = world.run(body)
    assert (away, back) == ([ID], [local])


def test_without_credit_a_browser_on_another_device_closes_while_the_volume_is_away(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        browsers = await open_browser(vms)
        hub = HubSide()
        wire(world, vms, hub)
        world.exhausted.add(ORG)
        world.volume = False
        local = await browsers.credit_pass()
        move_browser_vm(world)
        placed = await browsers.credit_pass()
        assert hub.cancelled == [(PLACEMENT, "stopped")]
        return local, placed

    local, placed = world.run(body)
    assert (local, len(placed)) == ([], 1)
    assert rows(world) == [("deleted", "credit_exhausted", PLACEMENT, False)]


def test_an_idle_browser_on_another_device_closes_while_the_volume_is_away(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        browsers = await open_browser(vms)
        hub = HubSide()
        wire(world, vms, hub)
        world.now += timedelta(seconds=61)
        world.volume = False
        local = await browsers.idle_pass()
        move_browser_vm(world)
        placed = await browsers.idle_pass()
        assert hub.cancelled == [(PLACEMENT, "stopped")]
        return local, placed

    local, placed = world.run(body)
    assert (local, len(placed)) == ([], 1)
    assert rows(world) == [("deleted", "browser_idle", PLACEMENT, False)]


def test_an_orphaned_browser_vm_on_another_device_goes_while_the_volume_is_away(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], list[str], str]:
        browsers = await open_browser(vms)
        hub = HubSide()
        wire(world, vms, hub)
        with psycopg.connect(world.dsn, autocommit=True) as conn:  # its VM is an orphan now
            conn.execute(
                "UPDATE runner.browser_session SET state = 'closed', closed_at = %s, close_reason = 'browser_idle'",
                (world.now,),
            )
        [vm] = await records.live(vms.deps.db)
        world.volume = False
        local = await browsers.sweep()
        move_browser_vm(world)
        placed = await browsers.sweep()
        assert hub.cancelled == [(PLACEMENT, "stopped")]
        return local, placed, vm.id

    local, placed, workvm_id = world.run(body)
    assert (local, placed) == ([], [workvm_id])
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


@pytest.mark.parametrize("refusal", [HubRefusal(503, "unavailable"), ConnectionError("no hub")])
def test_an_end_the_hub_did_not_take_is_told_again(world: World, refusal: Exception) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        hub.refusal = refusal
        assert not await vms.delete(vm, reason="released")
        assert rows(world) == [("deleting", "released", PLACEMENT, True)]
        assert await placed.settle(vms) == []
        hub.refusal = None
        assert await placed.settle(vms) == [ID]
        assert await placed.settle(vms) == []
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "released")]
    assert rows(world) == [("deleted", "released", PLACEMENT, False)]
    assert events(world) == [("deleted", "released")]
    assert len([line for line in world.logs if " placed_end_failed " in line]) == 2


def test_a_placement_the_hub_does_not_know_has_no_vm_to_end(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        hub = HubSide()
        wire(world, vms, hub)
        hub.refusal = HubRefusal(404, "not_found")
        assert await vms.delete(await recorded(vms), reason="released")

    world.run(body)
    assert rows(world) == [("deleted", "released", PLACEMENT, False)]


def test_a_runner_without_placements_keeps_the_record_of_a_placed_vm(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        assert not await vms.delete(await recorded(vms), reason="released")

    world.run(body)
    assert rows(world) == [("deleting", "released", PLACEMENT, True)]


def test_an_idle_end_leaves_a_vm_in_use_and_a_stop_ends_only_a_running_one(world: World) -> None:
    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        wire(world, vms, hub)
        vm = await recorded(vms)
        vms.calls[vm.id] = 1
        assert not await vms.retire(vm, reason="idle")
        vms.calls[vm.id] = 0
        assert (await vms.ensure_running(vm)).state == "running"
        assert hub.cancelled == []
        assert await vms.stop(vm, reason="credit_exhausted")
        assert not await vms.stop(vm, reason="credit_exhausted")
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]


def test_a_stop_that_ends_the_vm_leaves_one_in_use(world: World) -> None:
    """Without the source's side of the placement a stop deletes the VM (`_stop_placed`): a call keeps it."""

    async def body(vms: WorkVms) -> None:
        vm = await recorded(vms)
        vms.calls[vm.id] = 1
        assert await vms.stop(vm, reason="idle") is False
        assert (await vms.ensure_running(vm)).state == "running"

    world.run(body)


# -- the pass of the daemon ------------------------------------------------------------------------------------------


def test_a_restarted_runner_finds_its_vm_again_and_ends_it_when_its_target_is_lost(world: World) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> tuple[HubSide, str | None]:
        hub = HubSide(standing=answer("running"))
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        assert await placed.settle(vms) == []
        assert await placed.settle(vms) == []
        assert placed.known == {ID}
        arguments = {"cpus": 4, "command": "sleep 600", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)  # the session works in it as before
        asked = len([kind for _, kind in world.shell_calls if kind == "wait"])
        hub.standing = answer("lost", reason="lease")
        assert await placed.settle(vms) == [ID]
        assert len([kind for _, kind in world.shell_calls if kind == "wait"]) == asked  # nobody answers there
        assert vms.alerted == set()
        assert vms.runs == {}
        return hub, vm.remote_ticket

    hub, ticket = world.run(body)
    assert {(body["action"], body["ticket"], body["session_id"]) for body in hub.asked} == {("poll", ticket, SESSION)}
    assert hub.cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]
    assert events(world)[-1] == ("deleted", "failed")
    assert len([line for line in world.logs if " placed_adopted " in line]) == 1
    assert f"runner.workvm placed_lost workvm_id={ID} placement={PLACEMENT} state=lost reason=lease" in world.logs
    assert any(" job_lost " in line and " reason=failed" in line for line in world.logs)


@pytest.mark.parametrize(
    "word",
    ["closed", answer("ended", OTHER), answer("running"), OperationFailed("workvm_unavailable"), None],
    ids=["no-placement", "another-placement", "running", "refused", "no-hub"],
)
def test_without_the_hubs_word_a_placed_vm_goes_on(world: World, word: Any) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide(standing=word)
        placed = wire(world, vms, hub)
        if word is None:
            vms.deps.start_request = None
        await recorded(vms)
        return await placed.settle(vms), hub

    ended, hub = world.run(body)
    assert (ended, hub.cancelled) == ([], [])
    assert rows(world) == [("running", None, PLACEMENT, True)]


@pytest.mark.parametrize("named", [True, False])
def test_the_poll_of_a_placed_ticket_names_its_scope_only_while_the_hub_takes_it(world: World, named: bool) -> None:
    """Review 1 of #4367: the pass asks the hub for the state of a placed VM's ticket (`_standing`) and names the VM's
    scope in that poll as in every poll of the start, and only to a hub that names `work_start_scope`."""
    live_session(world)

    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide(standing=answer("running"))
        placed = wire(world, vms, hub)
        placed.names_scope = lambda: named
        await recorded(vms)
        return await placed.settle(vms), hub

    ended, hub = world.run(body)
    assert ended == []
    assert hub.asked
    assert {(body["action"], body.get("scope")) for body in hub.asked} == {("poll", "task" if named else None)}


def test_a_vm_whose_session_ended_ends_with_it(world: World) -> None:
    live_session(world, "stopped")

    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide()
        placed = wire(world, vms, hub)
        await recorded(vms)
        return await placed.settle(vms), hub

    ended, hub = world.run(body)
    assert (ended, hub.asked, hub.cancelled) == ([ID], [], [(PLACEMENT, "session_ended")])


def test_a_hold_for_a_job_keeps_no_placed_vm_whose_session_ended(world: World) -> None:
    """ADR-093 addendum PR-5764: a child of the task ends for a move and a job runs in the task VM elsewhere. The hub
    ends the placement with the session that requested it, so the pass ends the VM all the same, and the hold ends with
    the next slot pass."""
    live_session(world)

    async def body(vms: WorkVms) -> tuple[list[str], HubSide]:
        hub = HubSide()
        placed = wire(world, vms, hub)
        await recorded(vms)
        arguments = {"cpus": 4, "command": "sleep 600", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        vms.end_begins(TASK, {CHILD})
        await vms.end_marks(TASK, {CHILD})
        live_session(world, "stopped")
        ended = await placed.settle(vms)
        assert vms.ending == {CHILD: TASK}
        await vms.slot_pass()
        assert vms.ending == {}
        return ended, hub

    ended, hub = world.run(body)
    assert (ended, hub.cancelled) == ([ID], [(PLACEMENT, "session_ended")])
    assert rows(world) == [("deleted", "session_ended", PLACEMENT, False)]


def test_after_a_restart_a_start_and_a_run_vm_of_the_old_daemon_end(world: World) -> None:
    """The start was never finished; a run's VM ends once the old daemon's runs were closed (their log goes first)."""
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        await recorded(vms, state="starting")
        await recorded(vms, id="wvm-0000000b", scope="run", session_id=SESSION, remote_placement=OTHER)
        assert await placed.settle(vms) == [ID]
        vms.runs_reconciled = True
        assert await placed.settle(vms) == ["wvm-0000000b"]
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "restart"), (OTHER, "restart")]
    assert [(state, reason) for state, reason, _, _ in rows(world)] == [("deleted", "restart")] * 2


def test_the_pass_leaves_a_start_in_flight_and_a_vm_worked_on_alone(world: World) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), answer("running"))
        placed = wire(world, vms, hub)
        found: list[list[str]] = []

        async def look() -> None:
            found.append(await placed.settle(vms))

        hub.on_poll = {2: look}
        await vms.request(session(), {"cpus": 4})
        assert found == [[]]
        hub.standing = answer("lost")
        [vm] = await records.placed(vms.deps.db)
        async with vms.vm_lock(vm.id):
            assert await placed.settle(vms) == []
        assert hub.cancelled == []
        return hub

    world.run(body)
    assert rows(world) == [("running", None, PLACEMENT, True)]


def test_an_idle_placed_vm_ends_and_one_with_a_job_does_not(world: World) -> None:
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        made = await vms.request(session(), {"cpus": 4})
        arguments = {"cpus": 4, "command": "make", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        assert await placed.settle(vms) == []  # used just now
        world.now += timedelta(seconds=vms.deps.settings.idle_seconds + 1)
        assert await placed.settle(vms) == []  # its job runs
        [job] = world.helper.jobs.values()
        job.state, job.exit_code = "exited", 0
        vms.calls[made["workvm_id"]] = 1
        assert await placed.settle(vms) == []  # a call is open
        vms.calls[made["workvm_id"]] = 0
        assert await placed.settle(vms) == [made["workvm_id"]]
        assert vms.runs == {}
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "idle", PLACEMENT, False)]
    assert not [line for line in world.logs if " job_lost " in line]  # recorded before its VM went


def test_a_placed_vm_used_since_the_pass_looked_does_not_end_idle(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that began and ended between the look of the pass and the lock of the VM leaves no trace in the open
    calls or the jobs, only the time of the last use."""
    live_session(world)

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        vm = await recorded(vms)
        idle = timedelta(seconds=vms.deps.settings.idle_seconds + 1)
        real_busy, used = vms._busy, [True]

        async def busy(current: WorkVm, *, listed: bool = False) -> bool:
            if used and used.pop():
                vms.last_call[current.id] = world.now  # a whole call while the jobs are looked at
            return await real_busy(current, listed=listed)

        monkeypatch.setattr(vms, "_busy", busy)
        world.now += idle
        assert await placed.settle(vms) == []
        assert used == []
        assert hub.cancelled == []
        assert rows(world) == [("running", None, PLACEMENT, True)]
        world.now += idle
        assert await placed.settle(vms) == [vm.id]
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert rows(world) == [("deleted", "idle", PLACEMENT, False)]


def test_a_vm_gone_between_the_list_and_its_turn_is_skipped(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        placed = wire(world, vms, HubSide())
        ended: list[str] = []
        await placed._settle_one(vms, placed_vm(), ended)
        await recorded(vms, state="deleted")
        await placed._settle_one(vms, placed_vm(), ended)
        assert not await placed._again(vms, ID)
        assert ended == []

    world.run(body)


@pytest.mark.parametrize("state", ["starting", "running"])
def test_a_start_granted_to_this_device_between_the_list_and_its_turn_keeps_its_vm(
    world: World, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """An implicit start keeps its ID wherever it starts: the VM of this device under the listed ID is no placed one,
    whether it still boots or runs already."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide()
        placed = wire(world, vms, hub)
        await recorded(vms, state="starting")
        real_placed = records.placed

        async def granted_after(db: Any, *states: str) -> list[WorkVm]:
            found = await real_placed(db, *states)
            await records.forget_placed(db, ID)
            here = {"remote_placement": None, "remote_target": None, "remote_ticket": None}
            await records.insert(db, placed_vm(state=state, slot=0, lima_name="wp-here", **here))
            return found

        monkeypatch.setattr(records, "placed", granted_after)
        assert await placed.settle(vms) == []
        assert placed.known == set()
        return hub

    hub = world.run(body)
    assert (hub.asked, hub.cancelled) == ([], [])
    assert rows(world) == [(state, None, None, False)]
    assert not [line for line in world.logs if " step_failed " in line]


def test_the_pass_leaves_an_implicit_start_alone_that_moves_here_while_it_reads_the_row(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass read the placed row just before the start forgot it: its waiter names no placed VM any more, but the
    start in flight still owns the ID, under which the VM of this device boots."""

    async def body(vms: WorkVms) -> HubSide:
        hub = HubSide(answer("placed"), "waiting", "grant")
        placed = wire(world, vms, hub)
        real_get, real_moved = records.get, placed.moved_here
        ended: list[str] = []

        async def moved(manager: WorkVms, waiter: Any) -> None:
            [listed] = await records.placed(vms.deps.db)

            async def stale(_db: Any, _workvm_id: str) -> WorkVm:
                monkeypatch.setattr(records, "get", real_get)
                await real_moved(manager, waiter)  # it goes while the pass waits for its read
                return listed

            monkeypatch.setattr(records, "get", stale)
            await placed._settle_one(vms, listed, ended)
            assert waiter.workvm_id is None

        monkeypatch.setattr(placed, "moved_here", moved)
        monkeypatch.setattr(vms, "delete", None)  # the pass gives up no VM here
        arguments = {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 0}
        await vms.call(None, session(), "workvm_exec", arguments)
        while vms.starting:
            await asyncio.sleep(0.01)
        assert ended == []
        return hub

    assert world.run(body).cancelled == []
    assert rows(world) == [("running", None, None, False)]


# -- the calls -------------------------------------------------------------------------------------------------------


def test_the_calls_reach_the_vm_over_the_device_sockets_with_sealed_scratch_files(world: World, tmp_path: Path) -> None:
    """A restarted runner opens the recorded key and reaches the VM: the input and the output of a sync are sealed on
    this device's disk (ADR-776) and plain in the VM, and the end of the VM closes the stream."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    there = SimVm(tmp_path / "there")

    async def body(vms: WorkVms) -> None:
        sockets = Sockets()

        def source_keys(device: str, org: str) -> Keys | None:
            return sockets.source.keys if (device, org) == (A, ORG) else None

        def target_keys(device: str, org: str) -> Keys | None:
            return sockets.target.keys if (device, org) == (B, ORG) else None

        serving = calls.Calls(sockets.target.channel, kem=sockets.target.kem, peer_keys=source_keys)
        fields = calls.call_fields(placement_id=PLACEMENT, session_id=SESSION, source=A, target=B)
        serving.add(fields, org=ORG, shell=there, scratch=sealed_scratch(tmp_path / "kept"))
        sockets.target.calls = serving
        hub = HubSide()
        party = Party(A, sockets.source.channel, target_keys, sockets.source.signing)
        placed = wire(world, vms, hub, party)
        vm = await recorded(vms)
        shell = placed.shell(vm)
        assert placed.shell(vm) is shell
        pushed, packed, opened_file = scratch / "in.tar", scratch / "out.tar", io.BytesIO()
        sealfile.write_bytes(pushed, tar_of(PUSHED))
        helper = ["sudo", "-n", jobs.HELPER]
        applied = await shell([*helper, "apply", "."], stdin=pushed, timeout=60.0, limit=4096)
        assert applied.returncode == 0
        found = await shell([*helper, "pack", "."], stdin=None, timeout=60.0, limit=1 << 20, out=packed)
        assert (found.returncode, found.truncated) == (0, False)
        await shell([*helper, "pack", "."], stdin=None, timeout=60.0, limit=1 << 20, out=opened_file)
        assert sealfile.read_bytes(packed) == opened_file.getvalue() == tar_of(PUSHED)
        assert packed.read_bytes().startswith(sealfile.MAGIC)
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        assert sockets.hints == 1  # one stream for all of them
        assert await vms.delete(vm, reason="released")
        await asyncio.sleep(0.05)
        assert (placed.shells, sockets.channels.transfers) == ({}, {})

    sealfile.bind(scratch, sealfile.Seal(TASK, b"s" * 32))
    try:
        world.run(body)
    finally:
        sealfile.unbind(scratch)
    assert [call[3] for call in there.calls] == ["apply", "pack", "pack", "version"]


def test_an_output_repeated_after_a_broken_stream_is_written_once(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    vm = SimVm(tmp_path / "vm")
    (vm.root / "big.bin").write_bytes(bytes(range(256)) * 1024)
    remote_shell, hub = linked(vm, tmp_path, break_at=3)  # two pieces of the output arrived before

    async def connect() -> remote.RemoteShell:
        return remote_shell

    async def body() -> None:
        shell = PlacedShell(connect, lambda _line: None)
        argv = ["sudo", "-n", jobs.HELPER, "pack", "."]
        found = await shell(argv, stdin=None, timeout=60.0, limit=1 << 20, out=scratch / "out.tar")
        assert found.returncode == 0
        await shell.close()

    sealfile.bind(scratch, sealfile.Seal(TASK, b"s" * 32))
    try:
        asyncio.run(body())
        assert sealfile.read_bytes(scratch / "out.tar") == vm._pack(vm.root)
    finally:
        sealfile.unbind(scratch)
    assert hub.streams == 2
    assert len(vm.calls) == 1


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("not-enrolled", "WorkVmError"),
        ("target-unknown", "WorkVmError"),
        ("key-gone", "WorkVmError"),
        ("key-of-another-vm", "CryptoError"),
        ("no-socket", "LinkBroken"),
    ],
)
def test_a_call_that_reaches_no_vm_answers_like_a_silent_one(world: World, case: str, error: str) -> None:
    def keys(_device: str, _org: str) -> Keys | None:
        return None if case == "target-unknown" else Sockets().target.keys

    async def body(vms: WorkVms) -> None:
        party = Party(A, stream.Channel(), keys, Ed25519PrivateKey.generate())
        placed = wire(world, vms, HubSide(), None if case == "not-enrolled" else party)
        vm = await recorded(vms)
        if case == "key-gone":
            await records.update(vms.deps.db, vm.id, remote_key=None)
        if case == "key-of-another-vm":
            foreign = storage.seal_local(KEY, "work_call_key", storage.work_call_context("wvm-1", OTHER), KEY)
            await records.update(vms.deps.db, vm.id, remote_key=foreign)
        found = await placed.shell(vm)(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)
        assert (found.returncode, found.stdout, found.truncated) == (EXIT_TIMEOUT, b"", False)

    world.run(body)
    assert f"runner.workvm placed_call_failed workvm_id={ID} error={error}" in world.logs


def test_a_person_reaches_the_screen_of_a_placed_browser(tmp_path: Path) -> None:
    """`VmScreen` over the shell of a placed VM, as `agent_runner.vnc.requests` builds it: the server starts with its
    one-time password, the connection talks both ways through `spawn_process`, and the server stops."""
    seen: list[tuple[str, bytes | None]] = []

    async def vm(argv: Sequence[str], *, stdin: bytes | Path | None, **_options: Any) -> jobs.ShellResult:
        seen.append((argv[3], sealfile.read_bytes(stdin) if isinstance(stdin, Path) else stdin))
        return jobs.ShellResult(0, b'{"ok":true}\n', False)

    async def body() -> None:
        remote_shell, hub = linked(cast(SimVm, vm), tmp_path)
        program = Program(ECHO)
        hub.server.spawn = program

        async def connect() -> remote.RemoteShell:
            return remote_shell

        shell = PlacedShell(connect, lambda _line: None)
        found = VmScreen(shell, lambda argv: spawn_process(shell, argv))  # the first use is a process, not a call
        local = await found.connect()
        local.writer.write(b"RFB 003.008\n")
        await local.writer.drain()
        assert await asyncio.wait_for(local.reader.readuntil(b"\n"), 10.0) == b"RFB 003.008\n"
        await local.close()
        await found.start("Abcd1234")
        await found.stop()
        assert program.argvs == [tuple(screen_argv("connect"))]
        assert b"Abcd1234" not in b"".join(hub.seen)
        await shell.close()

    asyncio.run(body())
    assert seen == [("start", b"Abcd1234\n"), ("stop", None)]


def test_a_process_that_reaches_no_vm_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every reason answers the error of a process that did not start (`OSError`), which its callers handle, also when
    the connection takes too long; a later start connects anew."""
    monkeypatch.setattr(remote, "START_SECONDS", 0.05)
    logs: list[str] = []
    store = psycopg.OperationalError("secret")
    reasons: list[Exception] = [WorkVmError("workvm_unavailable"), CryptoError("decrypt_failed"), store]

    async def connect() -> remote.RemoteShell:
        if reasons:
            raise reasons.pop(0)
        await asyncio.sleep(10)
        raise AssertionError

    async def body() -> None:
        shell = PlacedShell(connect, logs.append)
        for _ in range(4):
            with pytest.raises(OSError, match=r"^workvm_unavailable$"):
                await spawn_process(shell, jobs.agent_argv(JOBS[0]))
        await shell.close()

    asyncio.run(body())
    assert logs == ["error=WorkVmError", "error=CryptoError", "error=OperationalError", "error=TimeoutError"]


def test_the_connection_and_the_start_of_a_process_share_one_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connected in time, but the start hangs: `START_SECONDS` counts from the call, not anew from the connection."""
    monkeypatch.setattr(remote, "START_SECONDS", 0.05)
    logs: list[str] = []

    class Hanging:
        async def spawn(self, _argv: Sequence[str]) -> None:
            await asyncio.Event().wait()

        async def close(self) -> None:
            """Nothing is open."""

    async def connect() -> remote.RemoteShell:
        return cast(remote.RemoteShell, Hanging())

    async def body() -> None:
        shell = PlacedShell(connect, logs.append)
        with pytest.raises(remote.SpawnFailed, match=r"^workvm_unavailable$"):
            await asyncio.wait_for(shell.spawn(jobs.agent_argv(JOBS[0])), 5.0)
        await shell.close()

    asyncio.run(body())
    assert logs == ["error=TimeoutError"]


def test_a_store_that_fails_answers_a_call_like_a_silent_vm() -> None:
    """The record of the VM cannot be read: the call answers as one that reaches no VM, and the log names the type."""
    logs: list[str] = []

    async def connect() -> remote.RemoteShell:
        raise psycopg.OperationalError("secret")

    found = asyncio.run(PlacedShell(connect, logs.append)(jobs.version_argv(), stdin=None, timeout=5.0, limit=64))
    assert (found.returncode, found.stdout, found.truncated) == (EXIT_TIMEOUT, b"", False)
    assert logs == ["error=OperationalError"]


def test_a_call_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote, "MARGIN", 0.0)
    logs: list[str] = []

    async def connect() -> remote.RemoteShell:
        await asyncio.sleep(10)
        raise AssertionError

    async def body() -> int:
        shell = PlacedShell(connect, logs.append)
        found = await shell(jobs.version_argv(), stdin=None, timeout=0.01, limit=64)
        await shell.close()  # it never connected
        return found.returncode

    assert asyncio.run(body()) == EXIT_TIMEOUT
    assert logs == ["error=TimeoutError"]
