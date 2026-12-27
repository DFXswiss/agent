"""The work VMs of a task that moves off this device (ADR-631 sections 3 and 6, `WorkVms` part of the release
decision of `prompts.release`): what the decision reads, and the withdrawal of a waiting request for a cut - it ends
`device_short` and its place in the queue goes to the others at once."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager
from agent_runner.workvm.manager import WorkVms

from .kit import CHILD, ORG, SESSION, START, TASK, TASK_B, WG, Job, World, session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.settings = dataclasses.replace(created.settings, slots=1, queue_seconds=60)
    return created


def working(world: World, *sessions: tuple[str, str]) -> None:
    """Each `(session, task)` works on this device: its VM is not idle and gives no slot away."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        for session_id, task_id in sessions:
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, 'working', 0, %s)",
                (session_id, task_id, ORG, WG, START),
            )


OTHER = "0193000a-0000-7000-8000-0000000000b2"


async def held(vms: WorkVms) -> asyncio.Event:
    """Every later poll of the queue blocks until the queue is woken (`_wake`): a waiting request looks only then."""
    polled = asyncio.Event()

    async def hold(_seconds: float) -> None:
        polled.set()
        await asyncio.Event().wait()

    vms.deps.sleep = hold
    return polled


def test_a_withdrawn_request_ends_device_short_and_gives_its_place_to_the_next(world: World) -> None:
    """The only slot is held by a working session of another task; a `workvm.request` of the task waits for it. The
    withdrawal ends it at once with `device_short` (not after `WORKVM_QUEUE_SECONDS`), it leaves the queue and its
    mirror, `left` is set, and the log names it; nothing of another task is touched."""
    working(world, (OTHER, TASK_B), (SESSION, TASK))

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4})
        polled = await held(vms)
        waiting = asyncio.ensure_future(vms.request(session(SESSION, task_id=TASK), {"cpus": 4}))
        await asyncio.wait_for(polled.wait(), 5)
        found = [len(vms.waiting(TASK)), len(vms.waiting(TASK_B)), vms.booting(TASK)]
        withdrawn = await vms.withdraw(TASK, set())
        with pytest.raises(OperationFailed) as ended:
            await asyncio.wait_for(waiting, 5)
        await asyncio.wait_for(withdrawn[0].left.wait(), 5)
        return [
            *found,
            len(withdrawn),
            ended.value.code,
            ended.value.message,
            vms.queue,
            await vms.withdraw(TASK, set()),
        ]

    found = world.run(body)
    assert found == [1, 0, False, 1, "device_short", manager.WITHDRAWN, [], []]
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM runner.workvm_wait").fetchone()
    assert row is not None
    assert row[0] == 0
    assert [line for line in world.logs if "withdrawn" in line] == [
        f"runner.workvm withdrawn task_id={TASK} requests=1 starts=0"
    ]


def test_the_views_of_a_task_name_its_vms_starts_calls_and_jobs(world: World) -> None:
    """`task_vms` lists every live VM of the task (task and session scope, not another task's), `in_flight` sees a
    request in the queue and an implicit start of the task scope or of a session's own scope, `booting` a granted
    request, `calls_in` a call in progress, `jobs_running` a running job, and `vm_lock` is the VM's own lock."""
    world.settings = dataclasses.replace(world.settings, slots=2)
    working(world, (SESSION, TASK), (OTHER, TASK_B))

    async def body(vms: WorkVms) -> list[Any]:
        task_vm = (await vms.request(session(SESSION, task_id=TASK), {"cpus": 4}))["workvm_id"]
        child = session(CHILD, task_id=TASK, parent_id=SESSION)
        own_vm = (await vms.request(child, {"cpus": 4, "scope": "session"}))["workvm_id"]
        found: list[Any] = [sorted(vm.id for vm in await vms.task_vms(TASK)) == sorted([task_vm, own_vm])]
        found.append([vm.id for vm in await vms.task_vms(TASK_B)])
        rows = await vms.task_vms(TASK)
        found += [vms.in_flight(TASK, {SESSION}), vms.calls_in(rows), await vms.jobs_running(rows)]
        starting = cast(dict[tuple[str, str], Any], vms.starting)
        starting[("task", TASK)] = object()
        found.append(vms.in_flight(TASK, set()))
        del starting[("task", TASK)]
        starting[("session", CHILD)] = object()
        found += [vms.in_flight(TASK, {CHILD}), vms.in_flight(TASK, {SESSION})]
        del starting[("session", CHILD)]
        waiter = manager.Waiter("t1", task_id=TASK, granted=True)
        vms.queue.append(waiter)
        found += [vms.in_flight(TASK, set()), vms.booting(TASK), vms.waiting(TASK), vms.booting(TASK_B)]
        vms.queue.remove(waiter)
        vms.calls[own_vm] += 1
        found.append(vms.calls_in(rows))
        vms.calls[own_vm] -= 1
        world.helper.jobs["j-000000000001"] = Job(command="sleep 600")
        found.append(await vms.jobs_running(rows))
        found.append(vms.vm_lock(task_vm) is vms.vm_lock(task_vm) and vms.vm_lock(task_vm) is not vms.vm_lock(own_vm))
        return found

    assert world.run(body) == [
        True,
        [],
        False,
        False,
        False,
        True,
        True,
        False,
        True,
        True,
        [],
        False,
        True,
        True,
        True,
    ]


def test_the_resume_of_the_main_sessions_stopped_vm_is_the_start_a_cut_takes_a_subagents_is_not(
    world: World,
) -> None:
    """Review of c657906c, finding 3: the start of a stopped VM that waits for its slot names its session
    (`request` -> `_resume`, and a call -> `_call_vm` -> `_resume`). For the main session's task VM it is a start of the
    main session (`waiting(TASK, SESSION)`, the start a cut takes); the resume of a subagent's own stopped VM is the
    subagent's, never the main session's. Each one ends `device_short` when it is withdrawn."""
    working(world, (OTHER, TASK_B), (SESSION, TASK))
    world.scripts["true"] = (b"", "exited", 0)
    main = session(SESSION, task_id=TASK)
    child = session(CHILD, task_id=TASK, parent_id=SESSION)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(main, {"cpus": 4})
        await vms.stop((await vms.task_vms(TASK))[0], reason="idle")
        await vms.request(child, {"cpus": 4})  # the subagent's own VM, beside the stopped one's disk
        own = next(vm for vm in await vms.task_vms(TASK) if vm.state != "stopped")
        await vms.stop(own, reason="idle")
        await vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4})  # the only slot: both stopped VMs wait for it
        polled = await held(vms)
        found: list[Any] = []
        starts: list[Callable[[], Awaitable[Any]]] = [
            lambda: vms.request(main, {"cpus": 4}),
            lambda: vms.call(None, main, "workvm_exec", {"cpus": 4, "command": "true", "wait_seconds": 0}),
            lambda: vms.request(child, {"cpus": 4}),
        ]
        for start in starts:
            polled.clear()
            pending = asyncio.ensure_future(start())
            await asyncio.wait_for(polled.wait(), 5)
            found.append([[w.session_id for w in vms.waiting(TASK, sid)] for sid in (SESSION, CHILD)])
            withdrawn = await vms.withdraw(TASK, set())
            await asyncio.wait_for(withdrawn[0].left.wait(), 5)
            ended = (await asyncio.gather(pending, return_exceptions=True))[0]
            found.append(getattr(ended, "code", None) or ended)
        return found

    found = world.run(body)
    assert found[0::2] == [[[SESSION], []], [[SESSION], []], [[], [CHILD]]]
    assert found[1] == found[5] == "device_short"
    assert isinstance(found[3], manager.CallFailed)  # the call says its stopped VM could not start
    assert (found[3].error, manager.WITHDRAWN in found[3].message) == ("unavailable", True)


def test_a_request_withdrawn_while_it_looks_gives_back_what_it_took(world: World) -> None:
    """Review of d7cb9950, finding 4: the cut withdraws the task's request while its look (`attempt`) takes a slot -
    `_queued` checks again before it is `granted`: a new row that was not cloned yet is gone (`session_ended`), a
    stopped VM it was about to start stays stopped with its disk; each request ends `device_short` and nothing boots."""
    working(world, (SESSION, TASK))
    main = session(SESSION, task_id=TASK)

    async def body(vms: WorkVms) -> list[Any]:
        fits = vms._fits

        async def withdrawn_meanwhile(*args: Any, **named: Any) -> Any:
            await vms.withdraw(TASK, set())  # the cut, while the request looks
            return await fits(*args, **named)

        found: list[Any] = []
        vms._fits = withdrawn_meanwhile  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as new:
            await vms.request(main, {"cpus": 4})
        found += [new.value.code, [(vm.state, vm.delete_reason) for vm in await all_rows(vms)], vms.queue]
        vms._fits = fits  # type: ignore[method-assign]
        await vms.request(main, {"cpus": 4})
        await vms.stop((await vms.task_vms(TASK))[0], reason="idle")
        vms._fits = withdrawn_meanwhile  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as resumed:
            await vms.request(main, {"cpus": 4})
        found += [resumed.value.code, [vm.state for vm in await vms.task_vms(TASK)], vms.queue]
        vms._fits = fits  # type: ignore[method-assign]
        await vms.request(main, {"cpus": 4})
        running = (await vms.task_vms(TASK))[0]
        await vms._give_back(manager.Waiter("t-pool"), running)  # a ready pool entry it was given: it stays
        found.append([vm.state for vm in await vms.task_vms(TASK)])
        return found

    found = world.run(body)
    assert found == ["device_short", [("deleted", "session_ended")], [], "device_short", ["stopped"], [], ["running"]]
    assert any("withdrawn_after_look" in line for line in world.logs)


def test_a_request_withdrawn_after_it_got_its_slot_fails_once_its_start_ended(world: World) -> None:
    """Review of d7cb9950, finding 4: `withdraw` also ends a request that already got its slot and boots (new VM) or
    starts its stopped VM: it is returned to wait for, and once its start ended the request fails `device_short` -
    the turn is not given the VM, which stays the task's (ended with the task's sessions)."""
    working(world, (SESSION, TASK))
    main = session(SESSION, task_id=TASK)

    async def body(vms: WorkVms) -> list[Any]:
        boot, start_stopped = vms._boot, vms._start_stopped
        withdrawn: list[Any] = []

        async def booting(*args: Any) -> Any:
            withdrawn.extend(await vms.withdraw(TASK, set()))  # the cut, while the granted request boots
            return await boot(*args)

        async def starting(*args: Any, **named: Any) -> Any:
            withdrawn.extend(await vms.withdraw(TASK, set()))
            return await start_stopped(*args, **named)

        vms._boot = booting  # type: ignore[method-assign,assignment]
        with pytest.raises(OperationFailed) as new:
            await vms.request(main, {"cpus": 4})
        found: list[Any] = [new.value.code, [vm.state for vm in await vms.task_vms(TASK)]]
        await vms.stop((await vms.task_vms(TASK))[0], reason="idle")
        vms._start_stopped = starting  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as resumed:
            await vms.request(main, {"cpus": 4})
        found += [resumed.value.code, [vm.state for vm in await vms.task_vms(TASK)]]
        found += [[(waiter.granted, waiter.withdrawn, waiter.left.is_set()) for waiter in withdrawn], vms.queue]
        return found

    assert world.run(body) == [
        "device_short",
        ["running"],
        "device_short",
        ["running"],
        [(True, True, True), (True, True, True)],
        [],
    ]


def test_a_request_of_a_gated_task_takes_nothing_and_holds_no_one_back(world: World) -> None:
    """Review 1 of #671 at 3bdc3e4a, B1: while a cut decision of its task runs (the gate, `Moves.gated`) a request
    takes nothing - not even a free slot, and it does not go past the queue - and a request of another task behind
    it is not held back (`_turn`). Once the gate opens and the queue is woken (`wake`) it gets its VM. Its wait is
    logged as held, not as a wait for its turn."""
    world.settings = dataclasses.replace(world.settings, slots=2)
    working(world, (SESSION, TASK), (OTHER, TASK_B))

    async def body(vms: WorkVms) -> list[Any]:
        polled = await held(vms)
        vms.deps.moves.gated.add(TASK)
        waiting = asyncio.ensure_future(vms.request(session(SESSION, task_id=TASK), {"cpus": 4}))
        await asyncio.wait_for(polled.wait(), 5)  # it pauses without a look
        found: list[Any] = [len(vms.waiting(TASK, SESSION)), await vms.task_vms(TASK)]
        other = await asyncio.wait_for(vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4}), 5)  # goes past it
        found.append(other["workvm_id"] in [vm.id for vm in await vms.task_vms(TASK_B)])
        vms.deps.moves.gated.discard(TASK)
        vms.wake()
        mine = await asyncio.wait_for(waiting, 5)
        found += [[vm.id for vm in await vms.task_vms(TASK)] == [mine["workvm_id"]], vms.queue]
        return found

    assert world.run(body) == [1, [], True, True, []]
    assert next(line.split(" reason=")[1] for line in world.logs if "admission_wait" in line) == "held"


def test_a_request_of_a_leaving_session_ends_device_short(world: World) -> None:
    """A request of a session that leaves this device (the leaving mark of a release or a cut, without a cut decision
    running) does not take the fast path past the queue and ends `device_short` at once: nothing is started."""
    working(world, (SESSION, TASK))

    async def body(vms: WorkVms) -> list[Any]:
        vms.deps.moves.leaving[SESSION] = TASK
        with pytest.raises(OperationFailed) as ended:
            await vms.request(session(SESSION, task_id=TASK), {"cpus": 4})
        return [ended.value.code, ended.value.message, await all_rows(vms), vms.queue]

    assert world.run(body) == ["device_short", manager.WITHDRAWN, [], []]


@pytest.mark.parametrize("ending", ["cancelled", "leaving"])
def test_what_a_look_took_while_the_gate_closed_waits_and_goes_back_unless_granted(world: World, ending: str) -> None:
    """Review 1 of #671 at 3bdc3e4a, B1: the gate of the task closes while the request looks (`attempt` takes a new
    row): the row waits for the decision (`_decided`), the request is not granted. Cancelled meanwhile, or its session
    marked leaving when the gate opens, it gives the row back (`session_ended`, nothing cloned or booted); the leaving
    one ends `device_short`."""
    working(world, (SESSION, TASK))

    async def body(vms: WorkVms) -> list[Any]:
        polled = await held(vms)
        fits = vms._fits

        async def gate_closes(*args: Any, **named: Any) -> Any:
            vms.deps.moves.gated.add(TASK)  # the cut decision begins while the request looks
            return await fits(*args, **named)

        vms._fits = gate_closes  # type: ignore[method-assign]
        pending = asyncio.ensure_future(vms.request(session(SESSION, task_id=TASK), {"cpus": 4}))
        await asyncio.wait_for(polled.wait(), 5)  # what it took waits for the decision
        found: list[Any] = [[(w.granted, w.workvm_id is not None) for w in vms.queue]]
        if ending == "cancelled":
            pending.cancel()
        else:
            vms.deps.moves.leaving[SESSION] = TASK
            vms.deps.moves.gated.discard(TASK)
            vms.wake()
        outcome = (await asyncio.gather(pending, return_exceptions=True))[0]
        found += [
            type(outcome).__name__,
            getattr(outcome, "code", None),
            [(vm.state, vm.delete_reason) for vm in await all_rows(vms)],
            vms.queue,
        ]
        return found

    found = world.run(body)
    assert found[0] == [(False, True)]
    assert found[1:] == (
        ["CancelledError", None, [("deleted", "session_ended")], []]
        if ending == "cancelled"
        else ["OperationFailed", "device_short", [("deleted", "session_ended")], []]
    )
    assert any("withdrawn_after_look" in line for line in world.logs)


def test_a_withdrawal_forgets_the_places_its_task_kept(world: World) -> None:
    """Merge of develop (#740) into #671: a place a time-out of the task or of one of the cut's sessions kept
    (`Place.kept_until`) ends with the withdrawal - the turn moves to another device, so a later request here starts at
    the back - while the kept place of another task and of a session the cut does not name stay."""
    working(world, (SESSION, TASK))

    async def body(vms: WorkVms) -> list[Any]:
        kept = vms.deps.now() + timedelta(seconds=600)
        for key in [("task", TASK), ("session", CHILD), ("session", SESSION), ("task", TASK_B)]:
            vms.places[key] = manager.Place(0.0, vms.deps.now(), kept_until=kept)
        returned = await vms.withdraw(TASK, {CHILD})
        return [returned, sorted(vms.places)]

    assert world.run(body) == [[], [("session", SESSION), ("task", TASK_B)]]


def test_a_request_withdrawn_while_its_time_out_reads_the_device_name_keeps_no_place(world: World) -> None:
    """Review 1 of #671 after the merge of #740: the time-out of a waiting request reads the device's name
    (`_device`, an `await`) before it keeps its place. A cut that withdraws the request during that read
    (`withdraw`, `forget_places`) ends it `device_short` - not a retryable `timeout` - and no kept place of the task
    comes back."""
    world.settings = dataclasses.replace(world.settings, queue_seconds=0)
    working(world, (OTHER, TASK_B), (SESSION, TASK))
    reading, named = asyncio.Event(), asyncio.Event()

    async def device_name(_org_id: str) -> str | None:
        reading.set()
        await named.wait()
        return "Box"

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4})  # holds the one slot
        vms.deps.device_name = device_name
        waiting = asyncio.ensure_future(vms.request(session(SESSION, task_id=TASK), {"cpus": 4}))
        await asyncio.wait_for(reading.wait(), 5)
        before = sorted(key for key in vms.places if TASK in key or SESSION in key)
        withdrawn = await vms.withdraw(TASK, {SESSION})
        named.set()
        with pytest.raises(OperationFailed) as ended:
            await asyncio.wait_for(waiting, 5)
        await asyncio.wait_for(withdrawn[0].left.wait(), 5)
        return [
            before,
            len(withdrawn),
            ended.value.code,
            ended.value.message,
            sorted(key for key in vms.places if TASK in key or SESSION in key),
            vms.queue,
        ]

    assert world.run(body) == [[("task", TASK)], 1, "device_short", manager.WITHDRAWN, [], []]


async def all_rows(vms: WorkVms) -> list[Any]:
    """Every row of `runner.workvm`, also deleted ones."""
    async with vms.deps.db.connection() as conn:
        cur = await conn.execute("SELECT state, delete_reason FROM runner.workvm ORDER BY id")
        return [SimpleNamespace(state=row[0], delete_reason=row[1]) for row in await cur.fetchall()]


def test_a_withdrawn_implicit_start_is_cancelled_and_frees_its_place(world: World) -> None:
    """A `workvm_exec` without a VM began the implicit start of the task VM, which waits for the only slot; the call
    itself was answered without running anything. The withdrawal cancels that start (`_cancel_starts`): it leaves the
    queue, its marker goes, what it left is torn down with `session_ended`, and nothing is returned to wait for."""
    world.scripts["true"] = (b"", "exited", 0)
    working(world, (OTHER, TASK_B), (SESSION, TASK))

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4})
        polled = await held(vms)
        call = asyncio.ensure_future(
            vms.call(
                None, session(SESSION, task_id=TASK), "workvm_exec", {"cpus": 4, "command": "true", "wait_seconds": 0}
            )
        )
        await asyncio.wait_for(polled.wait(), 5)
        await asyncio.gather(call, return_exceptions=True)
        before = [len(vms.waiting(TASK)), list(vms.starting)]
        returned = await vms.withdraw(TASK, set())
        return [*before, returned, vms.queue, vms.starting]

    found = world.run(body)
    assert found == [1, [("task", TASK)], [], [], {}]
    assert [line for line in world.logs if "withdrawn" in line] == [
        f"runner.workvm withdrawn task_id={TASK} requests=0 starts=1"
    ]
    assert any(
        kind == "workvm.state" and body["state"] == "deleted" and body["reason"] == "session_ended"
        for _identity, kind, body in world.events
    )
