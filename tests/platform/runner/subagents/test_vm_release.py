"""U-RUN-subagents ADR-093 addendum PR-540: before a VM moves, its `suspended` children whose parent rests too are
ended the way their parent's end ends them (`Turns.rests`, `Turns.release`, the retire hook `subagents.release`);
every other child is left alone. The parent gets a notice of its own for the end and reads the child's last result
afterwards."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations.extensions import OperationFailed
from agent_runner.subagents import instructions, turns, vm_retire
from agent_runner.subagents.controller import SETTLE_S, install
from agent_runner.terminal import attached
from agent_runner.vm import lima
from agent_runner.vm.extensions import Retire, retire_hooks
from agent_runner.vm.lifecycle import VmManager
from agent_runner.workvm.jobs import WorkVmError

from ..reconcile.rig import Rig
from ..sessions.kit import OWNER
from ..vm.guests import PREFIX, GuestFarm, Harness, LimaWithGuests
from .kit import SKit, run
from .test_turns import controls, full_child, instruct, result, settle_turn, setup, turn_ends


async def resting(found: SKit, parent: str | None = None) -> tuple[str, str, str]:
    """A child whose turn ended, was handled and pinged and that was suspended, with its parent suspended:
    `(parent, child, request operation ID)`."""
    found.controller.idle_seconds = 60
    parent, child, first = await full_child(found, parent)
    await found.output(child, "Answer.", "msg_a")
    await turn_ends(found, child)
    await settle_turn(found)
    found.env.clock.now += 60
    await found.tick()
    assert (await found.stored(child)).state == "suspended"
    await set_state(found, parent, "suspended")
    return parent, child, first


async def set_state(found: SKit, sid: str, state: str) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))


def test_a_resting_child_of_a_resting_parent_is_ended_and_its_result_stays(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await resting(found)
        pinged = list(found.pinged)
        vm_id = (await found.stored(child)).vm_id
        assert vm_id is not None

        assert await found.controller.turns.release(vm_id, [child]) == {child: True}

        assert controls(found)[-1] == (child, "stop")
        assert (await found.stored(child)).state == "stopped"
        assert any(
            f"released child_session_id={child} parent_session_id={parent} vm_id={vm_id} stopped=1" in line
            for line in found.lines
        )
        # the parent learns the end: a ping of its own (its last turn's ping told it of that turn only); the settled end
        # repeats the last turn's ID, which the guest knows
        assert [ping.ping_id for ping in pinged] == [turns.ping_id(child, first)]
        assert [(p.parent_session_id, p.child_session_id, p.ping_id) for p in found.pinged[len(pinged) :]] == [
            (parent, child, turns.released_ping_id(child, first))
        ]
        # the end's ping never wakes the suspended parent; the ping of the turn did
        assert [p.wake for p in found.pinged] == [True] * len(pinged) + [False]
        await found.tick()
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert {ping.ping_id for ping in found.pinged} == {
            turns.ping_id(child, first),
            turns.released_ping_id(child, first),
        }
        # the parent resumes: the result of its child is there, a further instruction is refused `not_found`
        await set_state(found, parent, "working")
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("stopped", "Answer.", first)
        late = await instruct(found, parent, child, rejected="not_found")
        assert (late.state, late.error_code) == ("rejected", "not_found")

    run(rig, body)


def test_a_child_on_a_stopped_vm_is_ended_without_its_guest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = (await found.stored(child)).vm_id
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (vm_id,))
        calls = len(controls(found))
        assert await found.controller.turns.release(str(vm_id), [child]) == {child: True}
        assert controls(found)[calls:] == []  # the VM is not started for it
        assert (await found.stored(child)).state == "stopped"

    run(rig, body)


def test_every_other_child_is_left_alone(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        release = found.controller.turns.release
        # its parent works (also on another VM): the parent may instruct it any moment
        await set_state(found, parent, "working")
        assert await release(vm_id, [child]) == {child: False}
        await set_state(found, parent, "suspended")
        # another VM than the one that moves, an unknown session
        unknown = uuid7()
        assert await release("vm-00000000", [child, unknown]) == {child: False, unknown: False}
        # an instruction waits (delivered, its turn has not ended)
        waiting = uuid7()
        async with env.pool.connection() as conn:
            await instructions.add(
                conn,
                operation_id=waiting,
                child_id=child,
                parent_id=parent,
                actor_id=OWNER,
                created_at=datetime.now(UTC),
                delivered_at=datetime.now(UTC),
            )
        assert await release(vm_id, [child]) == {child: False}
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.subagent_instruction SET ended_at = now() WHERE operation_id = %s",
                               (waiting,))  # fmt: skip
        # a parent the store does not know
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
        assert await release(vm_id, [child]) == {child: False}
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (parent, child))
        # a child that is not suspended (idle: its own idle time suspends it first)
        await set_state(found, child, "idle")
        assert await release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "idle"
        # a main session is no child
        assert await release(vm_id, [parent]) == {parent: False}
        assert (await found.stored(parent)).state == "suspended"

    run(rig, body)


async def grandchild(found: SKit, child: str) -> str:
    """A `suspended` child of `child` on the same VM, one level deeper."""
    row = await found.stored(child)
    grand = uuid7()
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, parent_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, 'suspended', now())",
            (grand, row.task_id, row.org_id, row.wg_id, row.vm_id, child, row.depth + 1),
        )
    return grand


def test_nested_resting_children_end_together_in_either_order(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        grand = await grandchild(found, child)
        # the child first: its own child's parent is then ended, which ends that one as well
        assert await found.controller.turns.release(vm_id, [child, grand]) == {child: True, grand: True}
        _parent2, child2, _ = await resting(found, await found.parent(2))
        grand2 = await grandchild(found, child2)
        # the grandchild first: its parent is still suspended
        assert await found.controller.turns.release(vm_id, [grand2, child2]) == {grand2: True, child2: True}

    run(rig, body)


@pytest.mark.parametrize(
    ("case", "rests"),
    [
        ("grandparent_working", False),
        ("grandparent_prompted", False),
        ("grandparent_unknown", False),
        ("grandparent_suspended", True),
        ("grandparent_stopped", True),
        ("parent_stopped", True),
    ],
)
def test_every_ancestor_must_rest(rig: Rig, case: str, rests: bool) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        grandparent, child, _first = await resting(found)  # the main session and its suspended child
        vm_id = str((await found.stored(child)).vm_id)
        grand = await grandchild(found, child)  # judged here: its parent is the child, its grandparent the main session
        async with env.pool.connection() as conn:
            if case == "grandparent_working":
                await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (grandparent,))
            if case == "grandparent_prompted":
                await conn.execute(KEEPS["prompt"], (grandparent,))
            if case == "grandparent_unknown":
                await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
            if case == "grandparent_stopped":
                await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (grandparent,))
            if case == "parent_stopped":
                await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (child,))
        assert await found.controller.turns.rests(vm_id, [grand]) == {grand: rests}
        assert await found.controller.turns.release(vm_id, [grand]) == {grand: rests}

    run(rig, body)


PROMPT = {
    "operation_id": "01930031-0000-7000-8000-000000000031",
    "params_event_id": "01930032-0000-7000-8000-000000000032",
    "triggered_by": OWNER,
}


@pytest.mark.parametrize(
    ("case", "rests"),
    [
        ("no_state", False),  # no device state yet
        ("no_field", False),  # an older hub, or one that knows a reason to keep the child
        ("told", True),
        ("told_grandparent_gone", True),
        ("told_parent_works_here", False),  # what this device sees itself still counts
        ("instruction_listed", False),
        ("instruction_open", False),
        ("hand_over", False),
    ],
)
def test_a_child_of_a_parent_without_a_row_here_rests_by_the_hubs_word(rig: Rig, case: str, rests: bool) -> None:
    """ADR-093 addendum PR-4761: the parent runs on another device or its row is gone, so only the hub knows whether it
    rests (`parent_rests` in the device state). Without the word the child holds its VM as before."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        judged = child
        async with env.pool.connection() as conn:
            if case == "told_grandparent_gone":
                judged = await grandchild(found, child)
            if case != "told_parent_works_here":
                await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
            if case == "instruction_open":
                await instructions.add(
                    conn,
                    operation_id=uuid7(),
                    child_id=child,
                    parent_id=parent,
                    actor_id=OWNER,
                    created_at=datetime.now(UTC),
                    delivered_at=datetime.now(UTC),
                )
        if case == "told_parent_works_here":
            await set_state(found, parent, "working")
        entry: dict[str, Any] = {"session_id": judged, "parent_elsewhere": True}
        if case != "no_field":
            entry["parent_rests"] = True
        if case == "instruction_listed":
            entry["child_prompts"] = [PROMPT]
        found.ops.kit.session_env.desired = None if case == "no_state" else {"sessions": [entry]}
        under_way = None
        if case == "hand_over":
            under_way = asyncio.ensure_future(asyncio.sleep(3600))
            found.controller.remote.placing[judged] = under_way
        try:
            assert await found.controller.turns.release(vm_id, [judged]) == {judged: rests}
        finally:
            if under_way is not None:
                under_way.cancel()
        assert (await found.stored(judged)).state == ("stopped" if rests else "suspended")
        # a parent elsewhere is told by its own device (`remote.Remote.released`), one here by this one
        told = [ping.parent_session_id for ping in found.pinged if not ping.wake]
        assert told == ([child] if case == "told_grandparent_gone" else [])

    run(rig, body)


@pytest.mark.parametrize("later", ["parent_works", "instruction_listed", "no_state"])
def test_a_word_of_the_hub_that_changed_before_the_end_keeps_the_child(rig: Rig, later: str) -> None:
    """The switch judged the child (`rests`) by the hub's word, then stopped the VM; meanwhile the parent resumed or
    instructed the child. The end reads the newest device state again under the child's lock."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
        entry: dict[str, Any] = {"session_id": child, "parent_elsewhere": True}
        told = found.ops.kit.session_env
        told.desired = {"sessions": [{**entry, "parent_rests": True}]}
        assert await found.controller.turns.rests(vm_id, [child]) == {child: True}
        told.desired = {
            "parent_works": {"sessions": [entry]},
            "instruction_listed": {"sessions": [{**entry, "child_prompts": [PROMPT]}]},
            "no_state": None,
        }[later]
        assert await found.controller.turns.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_one_pass_retires_the_vm_of_a_child_whose_parent_is_not_here_and_its_golden_goes(
    rig: Rig, tmp_path: Path, repo_root: Path, fake_clock: Any
) -> None:
    """ADR-093 addendum PR-4761, the acceptance: the golden switch with this area's own retire hook. A stopped VM on a
    retired golden, held by the `suspended` child of a parent this device does not know alone, stayed until the task's
    close; with the hub's word one pass retires it, and the clean-up then removes its golden."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        await set_state(found, parent, "stopped")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (vm_id,))
            await conn.execute("UPDATE runner.golden SET state = 'retired'")
        lima_dir = tmp_path / "lima"
        lima_dir.mkdir()
        fake = LimaWithGuests(lima_dir=lima_dir, farm=GuestFarm(contracts=repo_root / "contracts"))
        harness = Harness(fake=fake, dsn=rig.dsn, tokens_dir=tmp_path / "rh" / "vm", clock=fake_clock)
        [(golden, vm)] = [(f"{PREFIX}golden-{row['golden_version']}", row["lima_name"]) for row in harness.vms()]
        fake.add(golden)
        fake.add(vm)
        harness.add_golden("g2", minute=5)
        hooks = [item for item in retire_hooks() if item.name == "subagents.release"]
        manager = VmManager(harness.env(env.pool), retire=Retire(env.context, hooks))
        switch = manager.golden_switch.run_pass
        entry: dict[str, Any] = {"session_id": child, "parent_elsewhere": True}
        told = found.ops.kit.session_env

        async def held() -> None:
            assert await switch() == []
            assert (await found.stored(child)).state == "suspended"
            assert [row["state"] for row in harness.live()] == ["stopped"]

        try:
            told.desired = {"sessions": [entry]}  # the parent works, or an older hub: as before
            await held()
            entry["parent_rests"] = True
            async with env.pool.connection() as conn:
                await conn.execute(KEEPS["retry"], (child,))
            await held()  # the child's own turn is continued later
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.turn_retry")

            assert await switch() == [vm_id]
            assert (await found.stored(child)).state == "stopped"
            assert harness.live() == []
            assert vm not in fake.instances
            assert "start" not in fake.ops()  # the VM never ran again for it
            assert await manager.golden_cleanup.run_pass(now=True) == []  # only seen, as for every golden
            assert await manager.golden_cleanup.run_pass(now=True) == ["g1"]
            assert golden not in fake.instances
        finally:
            await lima.drain()

    run(rig, body)


@pytest.mark.parametrize("parent_state", ["stopping", "stopped", "failed"])
def test_a_child_whose_parent_ended_is_ended(rig: Rig, parent_state: str) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        await set_state(found, parent, parent_state)
        assert await found.controller.turns.release(str((await found.stored(child)).vm_id), [child]) == {child: True}

    run(rig, body)


KEEPS = {
    # a prompt waits to resume the parent (the exception of the idle suspend)
    "prompt": "INSERT INTO runner.prompt_delivery (event_id, session_id, state)"
    " VALUES (gen_random_uuid(), %s, 'pending')",
    # the platform paused the parent within a turn and continues it by itself (credit, model quota)
    "credit": "INSERT INTO runner.credit_pause (session_id, org_id, interrupted, paused_at)"
    " SELECT id, org_id, true, now() FROM runner.session WHERE id = %s",
    "model": "INSERT INTO runner.model_pause (session_id, kind, interrupted, paused_at, from_access)"
    " VALUES (%s, 'wait', true, now(), 'subscription')",
    # its turn ended on a model rate limit: the platform continues it when the backoff is over (`model.retry`)
    "retry": "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
    " VALUES (%s, 'rate_limit', now(), now() + interval '60 seconds')",
}


@pytest.mark.parametrize("whose", ["parent", "child", "child_of_unknown"])
@pytest.mark.parametrize("cause", sorted(KEEPS))
def test_a_child_that_or_whose_parent_waits_for_a_prompt_or_a_continuation_is_kept(
    rig: Rig, cause: str, whose: str
) -> None:
    """Also the child's own continuation, however long it waits: a parent this device does not know and that rests by
    the hub's word (addendum PR-4761) never releases it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        if whose == "child_of_unknown":
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET parent_id = %s WHERE id = %s", (uuid7(), child))
            found.ops.kit.session_env.desired = {"sessions": [{"session_id": child, "parent_rests": True}]}
        assert await turns_of.rests(vm_id, [child]) == {child: True}
        async with env.pool.connection() as conn:
            await conn.execute(KEEPS[cause], (parent if whose == "parent" else child,))
        assert await turns_of.rests(vm_id, [child]) == {child: False}
        assert await turns_of.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_a_platform_pause_of_an_idle_parent_and_closed_continuations_keep_nothing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        async with env.pool.connection() as conn:
            # paused while idle: it stays suspended until its next prompt, nobody continues it
            await conn.execute(
                "INSERT INTO runner.credit_pause (session_id, org_id, interrupted, paused_at) SELECT id, org_id, false,"
                " now() FROM runner.session WHERE id = %s",
                (parent,),
            )
            # a model pause that ended already
            await conn.execute(
                "INSERT INTO runner.model_pause (session_id, kind, interrupted, paused_at, from_access, resumed_at)"
                " VALUES (%s, 'wait', true, now(), 'subscription', now())",
                (parent,),
            )
            # a continuation after a rate limit that was handed over already
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at, attempts, continued_at)"
                " VALUES (%s, 'rate_limit', now(), now(), 1, now())",
                (parent,),
            )
        assert await found.controller.turns.rests(vm_id, [child]) == {child: True}
        assert await found.controller.turns.release(vm_id, [child]) == {child: True}

    run(rig, body)


def test_a_child_whose_lock_is_held_is_kept_and_never_waited_for(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        # an instruction is being handed over (it may wait for the workgroup's lock the switch holds)
        async with turns_of.lock(child):
            assert await turns_of.rests(vm_id, [child]) == {child: False}
            assert await asyncio.wait_for(turns_of.release(vm_id, [child]), 5) == {child: False}
        assert (await found.stored(child)).state == "suspended"
        assert await turns_of.rests(vm_id, ["0193000b-0000-7000-8000-0000000000ff", child]) == {
            "0193000b-0000-7000-8000-0000000000ff": False,
            child: True,
        }
        assert await turns_of.release(vm_id, [child]) == {child: True}

    run(rig, body)


def test_a_child_a_persons_terminal_connects_to_is_kept(rig: Rig) -> None:
    """KONZEPT E-56, change of 2026-12-04: a person opening a window on a resting child is waking it; the VM move does
    not end it under the person's eyes."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        with attached.held(child):
            assert await turns_of.rests(vm_id, [child]) == {child: False}
            assert await turns_of.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"
        assert await turns_of.rests(vm_id, [child]) == {child: True}

    run(rig, body)


def test_a_child_whose_last_instruction_has_no_live_row_is_ended(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.subagent_instruction WHERE child_session_id = %s", (child,))
        assert await found.controller.turns.release(vm_id, [child]) == {child: True}

    run(rig, body)


def test_a_stop_the_guest_does_not_confirm_answers_false(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        found.guest.fail["control"] = GuestUnreachable("x")
        assert await found.controller.turns.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "stopping"  # holds the VM until the stop is confirmed
        assert any(f"released child_session_id={child}" in line and "stopped=0" in line for line in found.lines)

    run(rig, body)


class _Vms:
    """The work VMs of the daemon as `Turns._ends_with` asks them: a `WorkVms` without VMs. `ending_with`, `under_way`
    and `jobs_running` are the real ones; the rows of the VMs (`records.for_scope`) and the answer of each VM (`_jobs`)
    are set by the test, and `on_read` runs with every read of such a row."""

    def __init__(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.manager import WorkVms  # noqa: PLC0415

        self.session: dict[str, Any] = {}  # session ID -> its session VM
        self.task: Any = None  # the task VM
        # VM ID -> its jobs, a coroutine function that answers them, an error to raise, or None: it never answers
        self.answers: dict[str, Any] = {}
        self.asked: list[str] = []
        self.logs: list[str] = []
        self.on_read: Callable[[], None] = lambda: None
        vms = object.__new__(WorkVms)
        vms.runs, vms.starting, vms.queue, vms.hub_calls = {}, {}, [], {}
        vms.job_calls, vms.calls, vms.ending, vms.unsure = Counter(), Counter(), {}, {}
        vms.marking = asyncio.Lock()
        vms.deps = SimpleNamespace(db=env.pool, log=self.logs.append)  # type: ignore[assignment]

        async def for_scope(_db: Any, *, task_id: str, session_id: str | None) -> Any:
            self.on_read()
            return self.task if session_id is None else self.session.get(session_id)

        async def jobs(vm: Any) -> list[dict[str, Any]]:
            self.asked.append(vm.id)
            answer = self.answers[vm.id]
            if answer is None:
                await asyncio.sleep(3600)
            if isinstance(answer, Exception):
                raise answer
            return list(await answer() if callable(answer) else answer)

        monkeypatch.setattr(workvm_records, "for_scope", for_scope)
        vms._jobs = jobs  # type: ignore[method-assign]
        workvm_service.install(env.context, vms)
        self.vms = vms

    def vm(self, vm_id: str, answer: Any, state: str = "running", task_id: str | None = None) -> Any:
        self.answers[vm_id] = answer
        return SimpleNamespace(id=vm_id, state=state, task_id=task_id)


def job_of(session_id: str, workvm_id: str = "wvm-elsewhere") -> Any:
    """A job of this daemon as `WorkVms.runs` holds it."""
    return SimpleNamespace(identity=SimpleNamespace(session_id=session_id), workvm_id=workvm_id)


RUNNING = [{"state": "running"}]
ENDED = [{"state": "exited"}]


def test_a_child_with_a_job_running_in_its_work_vm_is_kept_until_the_job_ended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4761: the end of a session deletes its work VM, and a job running there with it. The resting child
    holds its workgroup VM while such a job runs; nothing is stopped, and the parent is told nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        work = _Vms(env, monkeypatch)
        work.session[child] = work.vm("wvm-own", RUNNING)
        calls, pinged = len(controls(found)), len(found.pinged)

        assert await turns_of.rests(vm_id, [child]) == {child: False}
        assert await turns_of.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"
        assert controls(found)[calls:] == []
        assert len(found.pinged) == pinged
        assert any(f"release_kept child_session_id={child} vm_id={vm_id} reason=job" in line for line in found.lines)
        assert set(work.asked) == {"wvm-own"}

        work.answers["wvm-own"] = ENDED
        assert await turns_of.rests(vm_id, [child]) == {child: True}
        assert await turns_of.release(vm_id, [child]) == {child: True}
        assert (await found.stored(child)).state == "stopped"

    run(rig, body)


def test_an_end_the_hub_orders_with_its_jobs_kept_waits_for_a_running_job(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-088 amendment PR-5819 (step 3 of #5806): the end of a child whose job is done ends no running job. While a
    job runs in a work VM the end would delete, the child stays as it is - said once, nothing reported, no further
    instruction handed over -, and it is stopped by the first look that finds no job."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        turns_of = found.controller.turns
        work = _Vms(env, monkeypatch)
        work.session[child] = work.vm("wvm-own", RUNNING)
        calls, pinged = len(controls(found)), len(found.pinged)

        await turns_of.end_ordered(child)
        await turns_of.end_ordered(child)  # the next reconcile asks again
        assert (await found.stored(child)).state == "suspended"
        assert controls(found)[calls:] == []
        assert len(found.pinged) == pinged
        assert sum(f"end_kept child_session_id={child} reason=job" in line for line in found.lines) == 1
        assert turns_of.end_waits == {child}
        found.ops.kit.session_env.desired = None
        with pytest.raises(OperationFailed) as refused:  # it ends: it takes no more work
            await turns_of._hand_over(SimpleNamespace(id=uuid7()), parent, child, "One more thing.")
        assert (refused.value.code, refused.value.message) == ("not_found", turns.ENDED)
        assert work.vms.ending == {}  # the end did not begin: its sessions may start jobs
        # after a restart of the daemon the hub's listing alone refuses it, before the first look at the jobs
        turns_of.end_waits = set()
        kept_end = {"session_id": child, "state": "stopping", "end_keeps_jobs": True}
        found.ops.kit.session_env.desired = {"sessions": [kept_end]}
        with pytest.raises(OperationFailed) as listed:
            await turns_of._hand_over(SimpleNamespace(id=uuid7()), parent, child, "One more thing.")
        assert (listed.value.code, listed.value.message) == ("not_found", turns.ENDED)
        await turns_of.end_ordered(child)
        assert turns_of.end_waits == {child}

        work.answers["wvm-own"] = ENDED
        await turns_of.end_ordered(child)
        assert (await found.stored(child)).state == "stopped"
        assert controls(found)[calls:] == [(child, "stop")]
        assert turns_of.end_waits == set()
        assert any(f"end_ordered child_session_id={child} stopped=1" in line for line in found.lines)
        # a child that ended, and one the store does not know, are left alone
        unknown = uuid7()
        turns_of.end_waits = {child, unknown}
        await turns_of.end_ordered(child)
        await turns_of.end_ordered(unknown)
        assert turns_of.end_waits == set()
        assert controls(found)[calls:] == [(child, "stop")]
        turns_of.end_waits = {child, unknown}
        turns_of.prune({child})
        assert turns_of.end_waits == {child}

    run(rig, body)


@pytest.mark.parametrize("work_vms", [True, False])
def test_an_end_the_hub_orders_with_its_jobs_kept_waits_for_a_test_run_of_a_session_that_goes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, work_vms: bool
) -> None:
    """The end of a session cancels its test runs (`workvm.session_state`), which run in a VM of their own that
    `_ends_with` does not ask: a run of the child or of a session below it that has not ended keeps the child, the run
    of another session does not. A device without work VMs has no test runs."""
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        grand = await grandchild(found, child)
        turns_of = found.controller.turns
        if work_vms:
            _Vms(env, monkeypatch)
            runs = SimpleNamespace(active={"run-1": SimpleNamespace(session_id=grand)})
            setattr(env.context, workvm_service.RUNS_ATTRIBUTE, runs)
            await turns_of.end_ordered(child)
            assert (await found.stored(child)).state == "suspended"
            assert turns_of.end_waits == {child}
            runs.active = {"run-2": SimpleNamespace(session_id=str(uuid7()))}  # the run of another session
        await turns_of.end_ordered(child)
        assert (await found.stored(child)).state == "stopped"
        assert turns_of.end_waits == set()

    run(rig, body)


async def kept_end(found: SKit, child: str) -> None:
    """The end of `child` as a reconcile hands it over; a job keeps it, and the controller follows that job."""
    controller = found.controller
    controller._spawn_end(child, controller.turns.end_ordered(child))
    await asyncio.wait({controller.ending[child]})


async def followed(found: SKit, child: str) -> None:
    """Until the follower of `child` is through; nothing else of the daemon runs meanwhile, no tick and no reconcile."""
    follower = found.controller.following.get(child)
    if follower is not None:
        await asyncio.wait_for(asyncio.wait({follower}), 10)
        await asyncio.sleep(0)
    assert found.controller.following == {}


@pytest.mark.parametrize("what", ["job", "test_run"])
def test_a_kept_end_is_carried_out_as_soon_as_its_job_ended_without_a_reconcile(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """ADR-088 amendment PR-5819: the end of the job itself releases the end it held, not the periodic reconcile."""
    from agent_runner.workvm import service as workvm_service  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        work = _Vms(env, monkeypatch)
        over = asyncio.Event()
        waited: list[dict[str, Any]] = []
        result_of_run: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        runs = SimpleNamespace(active={})

        async def wait(_vm: Any, arguments: dict[str, Any], _command: str | None = None) -> Any:
            waited.append(arguments)
            await over.wait()
            return SimpleNamespace(state="exited")

        work.vms._wait = wait  # type: ignore[method-assign]
        if what == "job":
            work.session[child] = work.vm("wvm-own", [{"job_id": "job-1", "state": "running"}])
        else:
            runs.active = {"run-1": SimpleNamespace(session_id=child, result=result_of_run)}
            setattr(env.context, workvm_service.RUNS_ATTRIBUTE, runs)
        await kept_end(found, child)
        slept = len(found.env.clock.sleeps)
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert len(found.env.clock.sleeps) == slept  # it waits for the end itself, it does not ask again and again
        assert (await found.stored(child)).state == "suspended"
        assert child in found.controller.following
        assert found.controller.ending == {}  # every other stop of the child has its place

        if what == "job":
            work.answers["wvm-own"] = ENDED
            over.set()
        else:
            runs.active = {}
            result_of_run.set_result(None)
        await followed(found, child)
        assert (await found.stored(child)).state == "stopped"
        assert found.controller.turns.end_waits == set()
        assert [one["job_id"] for one in waited] == (["job-1"] if what == "job" else [])

    run(rig, body)


def test_a_stop_goes_on_while_a_kept_end_is_followed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop that ends running jobs takes the child at once; the follower finds it ended once the job is over."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        work = _Vms(env, monkeypatch)
        over = asyncio.Event()

        async def wait(*_args: Any) -> Any:
            await over.wait()
            return SimpleNamespace(state="exited")

        work.vms._wait = wait  # type: ignore[method-assign]
        work.session[child] = work.vm("wvm-own", [{"job_id": "job-1", "state": "running"}])
        await kept_end(found, child)
        assert found.controller.turns.end_waits == {child}
        calls = len(controls(found))
        await found.controller.turns.parent_ended(await found.stored(child))
        assert (await found.stored(child)).state == "stopped"
        over.set()
        await followed(found, child)
        assert controls(found)[calls:] == [(child, "stop")]
        assert found.controller.turns.end_waits == set()

    run(rig, body)


def test_a_kept_end_looks_again_after_a_work_vm_that_does_not_answer_and_leaves_the_hubs_word_to_the_hub(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work VM that does not say whether the job ended is asked again after a pause. A job the hub names on another
    device ends with the hub's next word, so nothing here asks for it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        controller, told = found.controller, found.ops.kit.session_env
        work = _Vms(env, monkeypatch)
        told.desired = {"sessions": [{"session_id": child, "jobs_below": True}]}
        slept = len(found.env.clock.sleeps)
        await kept_end(found, child)
        await followed(found, child)
        assert await controller.turns.job_ended(child) is False
        assert controller.turns.end_waits == {child}
        assert len(found.env.clock.sleeps) == slept

        told.desired = None
        work.session[child] = work.vm("wvm-own", WorkVmError("workvm_unreachable"))
        assert await controller.turns.job_ended(child) is True
        assert found.env.clock.sleeps[slept:] == [turns.JOBS_S]
        work.answers["wvm-own"] = ENDED
        assert await controller.turns.job_ended(child) is True
        assert found.env.clock.sleeps[slept:] == [turns.JOBS_S]

    run(rig, body)


def test_a_follower_that_fails_is_logged_and_the_reconcile_stays(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        work = _Vms(env, monkeypatch)
        work.session[child] = work.vm("wvm-own", RUNNING)

        async def broken(_child_id: str) -> bool:
            raise RuntimeError("store")

        monkeypatch.setattr(found.controller.turns, "job_ended", broken)
        await kept_end(found, child)
        await followed(found, child)
        assert any(f"follow_failed child_session_id={child} error=RuntimeError" in line for line in found.lines)
        work.answers["wvm-own"] = ENDED
        await found.controller.turns.end_ordered(child)  # as the next reconcile does
        assert (await found.stored(child)).state == "stopped"

    run(rig, body)


def test_a_job_seen_only_at_the_end_keeps_the_child(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch judged the child (`rests`) while no job ran, or by the hub's word alone; the end asks the work VM
    again, directly before it stops the session."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        work = _Vms(env, monkeypatch)
        work.session[child] = work.vm("wvm-own", ENDED)
        assert await turns_of.rests(vm_id, [child]) == {child: True}
        work.answers["wvm-own"] = RUNNING
        calls = len(controls(found))
        assert await turns_of.release(vm_id, [child]) == {child: False}
        assert controls(found)[calls:] == []
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


@pytest.mark.parametrize(
    ("case", "kept"),
    [
        ("daemon_job", True),  # a job of this daemon the child started, wherever it runs: what the hub is told
        ("unreadable", True),  # the VM does not answer readably: nothing is ended on a guess
        ("no_answer", True),  # nor when it does not answer in time
        ("task_vm_last_session", True),  # the task VM goes with the last session of the task
        ("task_vm_shared", False),  # the suspended parent keeps the task VM: the job there goes on
        ("other_session", False),  # a job in the session VM of another session
        ("stopped_vm", False),  # a stopped VM runs nothing and is not asked
        ("no_job", False),
        ("no_vm", False),
    ],
)
def test_only_a_job_the_end_of_the_child_would_end_keeps_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, case: str, kept: bool
) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of = found.controller.turns
        work = _Vms(env, monkeypatch)
        monkeypatch.setattr(turns, "JOBS_S", 0.2)
        if case == "daemon_job":
            work.vms.runs = {"job-1": job_of(child)}
        elif case == "unreadable":
            work.session[child] = work.vm("wvm-own", WorkVmError("workvm_unreachable"))
        elif case == "no_answer":
            work.session[child] = work.vm("wvm-own", None)
        elif case == "task_vm_last_session":
            work.task = work.vm("wvm-task", RUNNING)
            await set_state(found, parent, "stopped")
        elif case == "task_vm_shared":
            work.task = work.vm("wvm-task", RUNNING)
        elif case == "other_session":
            work.session[parent] = work.vm("wvm-parent", RUNNING)
        elif case == "stopped_vm":
            work.session[child] = work.vm("wvm-own", RUNNING, state="stopped")
        elif case == "no_job":
            work.session[child] = work.vm("wvm-own", ENDED)

        assert await turns_of.rests(vm_id, [child]) == {child: not kept}
        assert await turns_of.release(vm_id, [child]) == {child: not kept}
        assert (await found.stored(child)).state == ("suspended" if kept else "stopped")
        if case in ("task_vm_shared", "other_session", "stopped_vm", "no_vm", "daemon_job"):
            assert work.asked == []

    run(rig, body)


async def teardown(found: SKit, work: _Vms, sid: str) -> list[str]:
    """The real teardown of an ended session (`WorkVms.session_ended`): the IDs of the VMs it deletes. A deletion that
    spares a running job (`unless_busy`) is refused as the real one refuses it."""
    from agent_runner.workvm.manager import InUse  # noqa: PLC0415

    deleted: list[str] = []
    vms: Any = work.vms

    async def delete(vm: Any, *, reason: str, unless_busy: bool = False) -> bool:
        if unless_busy and work.answers[vm.id] == RUNNING:
            raise InUse
        deleted.append(vm.id)
        return True

    async def leave(_session: Any) -> None:
        return None

    vms.starting, vms.start_failed = {}, {}
    vms._leave_own_scope, vms.forget_places, vms.delete = leave, lambda *_ids: None, delete
    await vms.session_ended(await found.stored(sid))
    return deleted


@pytest.mark.parametrize("when", ["before_the_question", "while_the_work_vm_answers"])
def test_a_child_that_becomes_the_last_session_of_the_task_keeps_a_job_in_the_task_vm(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """The other session of the task is `stopping` when the child is judged, or ends while the child's own work VM
    answers. The task VM then goes with the child's end, so it is asked for its job as well, and no teardown deletes
    it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        other, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        work = _Vms(env, monkeypatch)
        work.task = work.vm("wvm-task", RUNNING)

        async def other_ends() -> list[dict[str, Any]]:
            await set_state(found, other, "stopped")
            return ENDED

        if when == "before_the_question":
            await set_state(found, other, "stopping")
        else:
            work.session[child] = work.vm("wvm-own", other_ends)
        released = await found.controller.turns.release(vm_id, [child])
        await set_state(found, other, "stopped")
        deleted = await teardown(found, work, other)
        if (await found.stored(child)).state == "stopped":  # the teardown follows the end of a session
            deleted += await teardown(found, work, child)
        assert deleted == []  # the task VM stays with its job
        assert released == {child: False}
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


@pytest.mark.parametrize("where", ["own_vm", "task_vm", "daemon_job"])
def test_a_job_below_a_child_seen_only_at_the_end_keeps_the_child_and_its_own(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The job of the grandchild appears after the switch judged both (`rests`), and the release takes the child first.
    Ending the child would end the grandchild at the next tick (`parent_ended`), whatever the release answers for it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        grand = await grandchild(found, child)
        turns_of = found.controller.turns
        work = _Vms(env, monkeypatch)
        if where == "own_vm":
            work.session[grand] = work.vm("wvm-job", ENDED)
        elif where == "task_vm":
            work.task = work.vm("wvm-job", ENDED)
            await set_state(found, parent, "stopped")
        assert await turns_of.rests(vm_id, [child, grand]) == {child: True, grand: True}

        if where == "daemon_job":
            work.vms.runs = {"job-1": job_of(grand)}
        else:
            work.answers["wvm-job"] = RUNNING
        released = await turns_of.release(vm_id, [child, grand])
        if where == "task_vm":  # the child that stays keeps the task VM, so the grandchild may go
            assert released == {child: False, grand: True}
            assert (await found.stored(child)).state == "suspended"
        else:
            await found.tick()
            states = [(await found.stored(sid)).state for sid in (child, grand)]
            assert states == ["suspended", "suspended"]
            assert released == {child: False, grand: False}
            assert not any("parent_ended" in line for line in found.lines)

        work.vms.runs, work.answers["wvm-job"] = {}, ENDED
        assert (await turns_of.release(vm_id, [child]))[child] is True

    run(rig, body)


@pytest.mark.parametrize("where", ["own_vm", "task_vm", "daemon_job"])
def test_a_job_two_levels_below_a_child_keeps_it(rig: Rig, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """The sessions below the child are followed down to any depth (`store.below`), not only to its own children."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        great = await grandchild(found, await grandchild(found, child))
        assert (await found.stored(great)).depth == 3
        work = _Vms(env, monkeypatch)
        if where == "own_vm":
            work.session[great] = work.vm("wvm-job", RUNNING)
        elif where == "task_vm":
            work.task = work.vm("wvm-job", RUNNING)
            await set_state(found, parent, "stopped")
        else:
            work.vms.runs = {"job-1": job_of(great)}
        turns_of = found.controller.turns
        assert await turns_of.rests(vm_id, [child]) == {child: False}
        assert await turns_of.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"

        work.vms.runs, work.answers["wvm-job"] = {}, ENDED
        assert await turns_of.release(vm_id, [child]) == {child: True}

    run(rig, body)


@pytest.mark.parametrize(
    ("work_vms", "seen"),
    [(True, "before"), (True, "at_the_last_look"), (False, "before")],  # without work VMs there is one look only
)
def test_a_job_below_a_child_on_another_device_keeps_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, work_vms: bool, seen: str
) -> None:
    """ADR-093 addendum PR-5503: this device has no row of a session below the child elsewhere; the hub names the child
    with `jobs_below` while a job runs there, also when the word arrives while the child is judged."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        turns_of, told = found.controller.turns, found.ops.kit.session_env
        word = {"sessions": [{"session_id": child, "jobs_below": True}]}
        if work_vms:
            work = _Vms(env, monkeypatch)
            if seen == "at_the_last_look":
                work.on_read = lambda: setattr(told, "desired", word)
        if seen == "before":
            told.desired = word
            assert await turns_of.rests(vm_id, [child]) == {child: False}
        assert await turns_of.release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"

        if work_vms:
            work.on_read = lambda: None
        told.desired = {"sessions": [{"session_id": child}]}
        assert await turns_of.rests(vm_id, [child]) == {child: True}
        assert await turns_of.release(vm_id, [child]) == {child: True}

    run(rig, body)


@pytest.mark.parametrize("what", ["call", "job", "start", "request"])
def test_a_job_that_starts_after_the_work_vm_answered_keeps_the_child(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The work VM of the grandchild answered that no job runs and is not asked again. What begins while the device
    reads for the last time which VMs go - a call, its job, a start or a request in flight - still counts."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        grand = await grandchild(found, child)
        work = _Vms(env, monkeypatch)
        work.session[grand] = work.vm("wvm-job", ENDED)
        vms: Any = work.vms

        def begins() -> None:
            if not work.asked:
                return
            if what == "call":
                vms.job_calls[grand] = 1
            elif what == "job":
                vms.runs = {"job-1": job_of(grand, "wvm-job")}
            elif what == "start":
                vms.starting = {("session", grand): object()}
            else:
                vms.queue = [SimpleNamespace(session_id=grand)]

        work.on_read = begins
        calls = len(controls(found))
        assert await found.controller.turns.release(vm_id, [child]) == {child: False}
        assert work.asked == ["wvm-job"]
        assert controls(found)[calls:] == []
        assert (await found.stored(child)).state == "suspended"
        assert vms.ending == {}

    run(rig, body)


def test_no_job_starts_for_a_session_that_goes_and_a_job_of_a_session_that_left_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other session of the task rests when the child is judged, so the task VM seems to stay, and ends while the
    child is being stopped: its own teardown sees the child, and the child's teardown is then the last one. The task VM
    nobody asked stays with its job. Meanwhile no call of a session that goes starts one."""
    from agent_runner.sessions import stop  # noqa: PLC0415
    from agent_runner.workvm.manager import SESSION_ENDING, CallFailed  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        other, child, _first = await resting(found)
        row = await found.stored(child)
        grand = await grandchild(found, child)
        work = _Vms(env, monkeypatch)
        work.task = work.vm("wvm-task", RUNNING, task_id=row.task_id)
        control_stop = stop._control_stop
        deleted: list[str] = []
        refused: list[tuple[str, str]] = []

        async def while_it_stops(stop_env: Any, session_id: str, vm_id: str | None = None) -> tuple[str, str | None]:
            for sid in (child, grand):
                with pytest.raises(CallFailed) as failed:
                    await work.vms.call(None, await found.stored(sid), "workvm_exec", {"command": "true"})
                refused.append((failed.value.error, failed.value.message))
            await set_state(found, other, "stopped")
            deleted.extend(await teardown(found, work, other))
            return await control_stop(stop_env, session_id, vm_id)

        monkeypatch.setattr(stop, "_control_stop", while_it_stops)
        assert await found.controller.turns.release(str(row.vm_id), [child]) == {child: True}
        assert work.asked == []  # at the only look the other session kept the task VM
        assert refused == [("unavailable", SESSION_ENDING)] * 2
        monkeypatch.setattr(stop, "_control_stop", control_stop)
        await found.tick()  # the end of the child ends the grandchild
        assert (await found.stored(grand)).state == "stopped"
        for sid in (child, grand):
            deleted += await teardown(found, work, sid)
        assert deleted == []
        assert work.vms.ending == {}
        assert f"runner.workvm kept_for_job workvm_id=wvm-task task_id={row.task_id}" in work.logs

    run(rig, body)


@pytest.mark.parametrize("outcome", ["refused", "raises", "unconfirmed"])
def test_the_sessions_of_an_end_that_did_not_begin_may_start_jobs_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        row = await found.stored(child)
        work = _Vms(env, monkeypatch)
        release = found.controller.turns.release

        async def no_stop(_env: Any, _session_id: str) -> bool:
            assert work.vms.ending == {child: row.task_id}
            if outcome == "raises":
                raise RuntimeError("store")
            return False

        if outcome == "unconfirmed":
            found.guest.fail["control"] = GuestUnreachable("x")
        else:
            monkeypatch.setattr(turns, "stop_session", no_stop)
        if outcome == "raises":
            with pytest.raises(RuntimeError, match="store"):
                await release(str(row.vm_id), [child])
        else:
            assert await release(str(row.vm_id), [child]) == {child: False}
        # one that is `stopping` ends all the same
        assert work.vms.ending == ({child: row.task_id} if outcome == "unconfirmed" else {})

    run(rig, body)


@pytest.mark.parametrize("written", [True, False])
def test_the_work_vms_keep_the_hold_before_anything_is_stopped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    """ADR-093 addendum PR-5764: a daemon that restarts after the stop finds the hold on the rows of the work VMs. When
    the store does not take it, nothing is stopped and the sessions may start jobs again."""
    from agent_runner.workvm import records  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        row = await found.stored(child)
        grand = await grandchild(found, child)
        work = _Vms(env, monkeypatch)
        marked: list[tuple[str, set[str], str]] = []

        async def mark(_db: Any, task_id: str, session_ids: Any) -> None:
            marked.append((task_id, set(session_ids), (await found.stored(child)).state))
            if not written:
                raise RuntimeError("store")

        monkeypatch.setattr(records, "mark", mark)
        release = found.controller.turns.release
        if written:
            assert await release(str(row.vm_id), [child]) == {child: True}
        else:
            with pytest.raises(RuntimeError, match="store"):
                await release(str(row.vm_id), [child])
            assert work.vms.ending == {}
        assert marked == [(row.task_id, {child, grand}, "suspended")]
        assert (await found.stored(child)).state == ("stopped" if written else "suspended")

    run(rig, body)


def test_a_job_below_a_child_reported_while_the_hold_is_written_keeps_the_child(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-093 addendum PR-5764: the hub's word on a job below the child on another device arrives while the rows of the
    work VMs take the hold. Nothing is stopped, the parent is told nothing and the sessions may start jobs again."""
    from agent_runner.workvm import records  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        told, release = found.ops.kit.session_env, found.controller.turns.release
        work = _Vms(env, monkeypatch)
        mark = records.mark

        async def told_meanwhile(db: Any, task_id: str, session_ids: Any) -> None:
            await mark(db, task_id, session_ids)
            told.desired = {"sessions": [{"session_id": child, "jobs_below": True}]}

        monkeypatch.setattr(records, "mark", told_meanwhile)
        calls, pinged = len(controls(found)), len(found.pinged)
        assert await release(vm_id, [child]) == {child: False}
        assert (await found.stored(child)).state == "suspended"
        assert controls(found)[calls:] == []
        assert len(found.pinged) == pinged
        assert work.vms.ending == {}
        assert any(f"release_kept child_session_id={child} vm_id={vm_id} reason=job" in line for line in found.lines)
        assert not any(f"released child_session_id={child}" in line for line in found.lines)

        told.desired = {"sessions": [{"session_id": child}]}  # the same for an end the hub ordered (PR-5819)
        await found.controller.turns.end_ordered(child)
        assert (await found.stored(child)).state == "suspended"
        assert controls(found)[calls:] == []
        assert found.controller.turns.end_waits == {child}
        assert work.vms.ending == {}
        assert sum(f"end_kept child_session_id={child} reason=job" in line for line in found.lines) == 1
        assert not any(f"end_ordered child_session_id={child}" in line for line in found.lines)

        monkeypatch.setattr(records, "mark", mark)
        told.desired = {"sessions": [{"session_id": child}]}
        assert await release(vm_id, [child]) == {child: True}

    run(rig, body)


@pytest.mark.parametrize("stays", [False, True])
@pytest.mark.parametrize("reread", ["fails", "is_cancelled"])
def test_an_end_nobody_could_read_starts_no_job_until_the_row_of_the_child_says_that_it_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, reread: str, stays: bool
) -> None:
    """The stop committed `stopping`, or never began, and the read of the row after it gives no answer: the sessions
    below the child start no job meanwhile, and the slot pass of the work VMs reads the row (`_settle_unsure`)."""
    from agent_runner.workvm import records  # noqa: PLC0415
    from agent_runner.workvm.manager import SESSION_ENDING, CallFailed  # noqa: PLC0415

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        row = await found.stored(child)
        grand = await grandchild(found, child)
        below = await found.stored(grand)
        work = _Vms(env, monkeypatch)
        staying, asked = records.staying, asyncio.Event()

        @asynccontextmanager
        async def unread(*_args: Any, **_kwargs: Any) -> AsyncIterator[Any]:
            asked.set()
            if reread == "fails":
                raise RuntimeError("store")
            await asyncio.sleep(3600)
            yield None

        async def stop(_env: Any, session_id: str) -> bool:
            if not stays:
                await set_state(found, session_id, "stopping")
            monkeypatch.setattr(records, "staying", unread)
            return False

        monkeypatch.setattr(turns, "stop_session", stop)
        release = asyncio.ensure_future(found.controller.turns.release(str(row.vm_id), [child]))
        await asked.wait()
        if reread == "is_cancelled":
            release.cancel()
        with pytest.raises(RuntimeError if reread == "fails" else asyncio.CancelledError):
            await release
        monkeypatch.setattr(records, "staying", staying)

        both = {child: row.task_id, grand: row.task_id}
        assert work.vms.ending == both
        with pytest.raises(CallFailed) as failed:
            await work.vms.call(None, below, "workvm_exec", {"command": "true"})
        assert (failed.value.error, failed.value.message) == ("unavailable", SESSION_ENDING)
        await work.vms._settle_unsure()
        assert work.vms.ending == ({} if stays else both)
        assert work.vms.unsure == {}

    run(rig, body)


def test_an_end_under_way_is_waited_for_before_jobs_may_start_again(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop answers while the child's change to `stopping` is not committed yet: the release waits for it, and the
    sessions that end with the child start no job."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        row = await found.stored(child)
        grand = await grandchild(found, child)
        work = _Vms(env, monkeypatch)
        stopped, commit = asyncio.Event(), asyncio.Event()

        async def ends() -> None:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET state = 'stopping' WHERE id = %s", (child,))
                stopped.set()
                await commit.wait()

        ending = asyncio.ensure_future(ends())

        async def stop(_env: Any, _session_id: str) -> bool:
            await stopped.wait()
            return False

        monkeypatch.setattr(turns, "stop_session", stop)
        going = {child, grand}
        end = asyncio.ensure_future(found.controller.turns._end(row, going))
        await stopped.wait()
        await asyncio.sleep(0.3)
        waited = not end.done()
        commit.set()
        await ending
        assert await asyncio.wait_for(end, 5) is False
        assert waited
        assert work.vms.ending == dict.fromkeys(going, row.task_id)
        assert work.vms.unsure == {}

    run(rig, body)


def test_all_work_vms_share_one_bound(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A work VM that comes in after the first answer is asked within what is left of `JOBS_S`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        other, child, _first = await resting(found)
        vm_id = str((await found.stored(child)).vm_id)
        monkeypatch.setattr(turns, "JOBS_S", 1.0)
        work = _Vms(env, monkeypatch)

        async def slow() -> list[dict[str, Any]]:
            await asyncio.sleep(0.6)
            await set_state(found, other, "stopped")
            return ENDED

        work.session[child], work.task = work.vm("wvm-own", slow), work.vm("wvm-task", slow)
        assert await found.controller.turns.release(vm_id, [child]) == {child: False}
        assert work.asked == ["wvm-own", "wvm-task"]

    run(rig, body)


def test_the_retire_hook_releases_through_the_controller_of_the_daemon(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, _first = await resting(found)
        row = await found.ops.vm()
        context = SimpleNamespace(identity=None)
        assert await vm_retire.rests(context, row, [child]) == {}  # not enrolled: nothing rests
        assert await vm_retire.release(context, row, [child]) == {}  # and nothing is ended
        install(context, found.controller)
        assert await vm_retire.rests(context, row, [child]) == {child: True}
        assert await vm_retire.release(context, row, [child]) == {child: True}
        await vm_retire.flush(context, row)  # nothing to take before a stop
        assert await vm_retire.pending(context, row) is False

    run(rig, body)


def test_the_subagents_area_registers_its_release() -> None:
    (hook,) = [item for item in retire_hooks() if item.name == "subagents.release"]
    assert hook.release is vm_retire.release
    assert hook.rests is vm_retire.rests
    assert hook.pause is None
