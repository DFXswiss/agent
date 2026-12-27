"""U-RUN-subagents: a restart of the daemon while a subagent starts or an instruction is handed over (PR 3021). The
next daemon finds the operation `executing` and takes it up again (`operations.drain.RESUMABLE`); it never ends it
`timeout`. Each test puts the store in the state a stopped daemon left and lets a pipeline process the operation."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.sessions import records
from agent_runner.subagents import instructions
from agent_runner.subagents.controller import CUT_OFF
from agent_runner.sync.confirm import Confirmations

from ..operations.kit import MODEL
from ..reconcile.rig import Rig
from ..sessions.kit import deciding, wire
from ..settle import until
from .kit import ORG, PROMPT, PURPOSE, TASK, WG, Book, SKit, run
from .kit import setup as kit_setup
from .test_reconcile import child_desired, parents
from .test_remote import listed, placed_elsewhere, routed, sql
from .test_remote import state as device_state
from .test_retries import _attempt
from .test_start import creates
from .test_turns import full_child, guest, rows, setup, turn_ends


async def cut_off(found: SKit, op_id: str, child: str | None = None) -> None:
    """The daemon stopped while it executed the operation."""
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.operation SET state = 'executing', attempt = 1, child_session_id = %s WHERE id = %s",
            (child, op_id),
        )


async def requested(found: SKit, parent: str, child: str) -> str:
    op_id: str = await found.ops.request(parent, "subagent.request", {"purpose": PURPOSE, "prompt": PROMPT})
    await cut_off(found, op_id, child)
    return op_id


def list_child(found: SKit, parent: str, child: str) -> None:
    """The hub's device state names the child, with its access order."""
    entry = wire(child_desired(found, parent, child, "requested", model_id_pref=MODEL))
    found.service.env.desired = deciding({"sessions": [entry]})


async def half_started(found: SKit, parent: str, child: str, state: str) -> str:
    """The child as a start that was cut off in `state` left it; returns its VM."""
    row = await found.stored(parent)
    assert row.vm_id is not None
    async with found.env.pool.connection() as conn, conn.transaction():
        await records.insert(
            conn,
            session_id=child,
            task_id=TASK,
            org_id=ORG,
            wg_id=WG,
            parent_id=parent,
            depth=1,
            owner_id=row.owner_id or "",
            created_at=row.created_at,
        )
        await records.update(conn, child, state=state, vm_id=None if state == "requested" else row.vm_id)
    return row.vm_id


def test_a_child_whose_start_had_not_begun_starts_after_the_restart(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent, child = await found.parent(), uuid7()
        op_id = await requested(found, parent, child)
        list_child(found, parent, child)
        await found.ops.pipeline.process(op_id)
        await found.service.idle()
        op = await found.ops.op(op_id)
        assert (op.state, op.error_code, op.result) == ("succeeded", None, {"session_id": child})
        assert (await found.stored(child)).state == "agent_starting"
        (request,) = creates(found)
        assert (request["session_id"], request["initial_prompt"]["prompt_id"]) == (child, op_id)
        assert found.ops.hub.requests == []  # the hub decided it before the restart: it is not asked again

    run(rig, body)


def test_a_child_waits_for_the_device_state_that_names_its_access(rig: Rig) -> None:
    """The access order came with the registration answer and went with the daemon's memory: nothing starts without
    it, and the attempts of the pipeline wait for the first device state after the restart."""

    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent, child = await found.parent(), uuid7()
        op_id = await requested(found, parent, child)
        waited: list[float] = []

        async def sleep(seconds: float) -> None:
            waited.append(seconds)
            assert creates(found) == []
            if len(waited) == 2:
                list_child(found, parent, child)

        found.ops.pipeline.sleep = sleep
        await found.ops.pipeline.process(op_id)
        await found.service.idle()
        assert len(waited) == 2
        assert (await found.ops.op(op_id)).state == "succeeded"
        assert (await found.stored(child)).state == "agent_starting"

    run(rig, body)


def test_a_child_the_hub_never_lists_ends_with_the_true_reason(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent = await found.parent()
        op_id = await requested(found, parent, uuid7())
        await found.ops.pipeline.process(op_id)
        op = await found.ops.op(op_id)
        assert (op.state, op.error_code, op.retryable) == ("failed", "upstream_error", True)
        assert op.answer is not None
        assert op.answer["error"]["message"] == CUT_OFF
        assert creates(found) == []

    run(rig, body)


def test_a_half_made_start_goes_on_and_the_reconcile_leaves_it_alone(rig: Rig) -> None:
    """Before `vm_ready` the steps run as at a first start; from then on the guest may hold a half-made session, so
    the child is set up on another VM. The reconcile that runs first does not fail a child whose request is taken up."""

    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent = await found.parent()
        for state, moved in (("requested", False), ("sandbox_ready", True)):
            child = uuid7()
            op_id = await requested(found, parent, child)
            old = await half_started(found, parent, child, state)
            list_child(found, parent, child)
            wanted = [*await parents(found, parent), child_desired(found, parent, child, "requested")]
            await found.controller.reconcile(wanted, Book())
            assert (await found.stored(child)).state == state
            await found.ops.pipeline.process(op_id)
            await found.service.idle()
            op = await found.ops.op(op_id)
            assert (op.state, op.result) == ("succeeded", {"session_id": child})
            stored = await found.stored(child)
            assert (stored.state, stored.vm_id != old) == ("agent_starting", moved)
            request = creates(found)[-1]
            assert (request["session_id"], request["initial_prompt"]["prompt_id"]) == (child, op_id)

    run(rig, body)


def test_a_child_that_had_started_is_answered_and_not_started_twice(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent, child = await found.parent(), uuid7()
        op_id = await requested(found, parent, child)
        await half_started(found, parent, child, "working")
        await found.ops.pipeline.process(op_id)
        op = await found.ops.op(op_id)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        assert creates(found) == []

    run(rig, body)


@pytest.mark.parametrize(("hub_state", "ended"), [("vm_ready", "agent_starting"), (None, "stopped")])
def test_a_start_that_had_its_vm_goes_on_only_when_the_hub_took_it(rig: Rig, hub_state: str | None, ended: str) -> None:
    """ADR-2928: the daemon stopped after it wrote `vm_ready` and before the hub's answer. The hub may have placed the
    child on another device meanwhile, so the start asks it before it goes to another VM."""

    async def body(env: Any) -> None:
        found = await kit_setup(env)
        parent, child = await found.parent(), uuid7()
        op_id = await requested(found, parent, child)
        await half_started(found, parent, child, "vm_ready")
        list_child(found, parent, child)  # the device state this daemon read last still names it

        async def asked() -> Mapping[str, object]:
            assert creates(found) == []
            sessions = [] if hub_state is None else [{"session_id": child, "state": hub_state}]
            return {"state": "active", "sessions": sessions}

        found.service.env.confirm = Confirmations(asked, ask_s=60)
        await found.ops.pipeline.process(op_id)
        await found.service.idle()
        assert (await found.stored(child)).state == ended
        assert len(creates(found)) == (0 if hub_state is None else 1)
        assert (await found.ops.op(op_id)).state == "succeeded"

    run(rig, body)


def test_a_child_the_hub_tried_again_while_the_daemon_was_down_does_not_fail_its_request(rig: Rig) -> None:
    """ADR-2928: the start had not begun and the hub withdrew it: its attempt runs elsewhere under the child's ID, so
    the request succeeds instead of waiting for a child the hub no longer lists."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, attempt = await found.parent(), uuid7(), uuid7()
        op_id = await requested(found, parent, child)
        device_state(found, remote_children=[_attempt(attempt, child, parent, op_id)])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await found.ops.pipeline.process(op_id)
        op = await found.ops.op(op_id)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        assert creates(found) == []

    run(rig, body)


async def instructed(found: SKit, parent: str, child: str, *, delivered: bool) -> str:
    """A `subagent.instruct` the daemon stopped in: recorded, and marked handed over (written ahead) or not."""
    op_id: str = await found.ops.request(parent, "subagent.instruct", {"session_id": child, "prompt": "Go on."})
    await cut_off(found, op_id)
    op = await found.ops.op(op_id)
    async with found.env.pool.connection() as conn:
        await instructions.add(
            conn, operation_id=op_id, child_id=child, parent_id=parent, actor_id=op.actor_id, created_at=op.created_at
        )
        if delivered:
            await instructions.delivered(conn, op_id, op.created_at)
    return op_id


def test_an_instruction_is_handed_over_after_the_restart(rig: Rig) -> None:
    """Handed over once whether the daemon stopped before the registration, after it (the guest answers
    `state_conflict`) or after the child accepted it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        for delivered, known in ((False, False), (True, False), (True, True)):
            op_id = await instructed(found, parent, child, delivered=delivered)
            if known:
                guest(found).prompt_errors.append(GuestRefused("register_prompt", 409, "state_conflict"))
            await found.ops.pipeline.process(op_id)
            op = await found.ops.op(op_id)
            assert (op.state, op.result) == ("succeeded", {"session_id": child, "instruction_id": op_id})
            assert guest(found).registered()[-1][1] == op_id
            await found.state(child, "prompt_accepted", prompt_id=op_id)
            await turn_ends(found, child)
        count = len(guest(found).registered())
        op_id = await instructed(found, parent, child, delivered=True)
        await found.state(child, "prompt_accepted", prompt_id=op_id)  # its turn runs
        await found.ops.pipeline.process(op_id)
        assert (await found.ops.op(op_id)).state == "succeeded"
        assert len(guest(found).registered()) == count

    run(rig, body)


def test_an_instruction_whose_guest_is_away_stays_handed_over_until_the_guest_answers(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        op_id = await instructed(found, parent, child, delivered=True)
        guest(found).prompt_errors.append(GuestUnreachable("register_prompt"))
        await found.ops.pipeline.process(op_id)
        assert (await found.ops.op(op_id)).state == "succeeded"
        assert [entry[1] for entry in guest(found).registered()] == [op_id, op_id]
        assert (await rows(found, child))[-1].delivered_at is not None

    run(rig, body)


def test_an_instruction_to_a_child_elsewhere_waits_for_the_first_device_state(rig: Rig) -> None:
    """The new daemon takes it up before the hub's first device state arrived: it cannot tell yet whether the hub takes
    the instruction, so it waits and never fails it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        op_id = await instructed(found, parent, child, delivered=False)
        found.ops.kit.session_env.desired = None
        slept = len(found.env.clock.sleeps)
        task = asyncio.ensure_future(found.ops.pipeline.process(op_id))
        await until(lambda: len(found.env.clock.sleeps) > slept, "the wait for the device state")
        assert not task.done()
        assert [item for item in await routed(found) if item["operation_id"] == op_id] == []
        device_state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "instruction_id": op_id})
        assert (await rows(found, child))[-1].delivered_at is not None

    run(rig, body)


def test_an_instruction_a_child_elsewhere_accepted_is_answered_also_after_its_end(rig: Rig) -> None:
    """Accepted before the restart, by the hub's listing or by this device's own row: done, although the child ended
    since. One the child never accepted fails, as its child took nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        accepted = await instructed(found, parent, child, delivered=False)
        noted = await instructed(found, parent, child, delivered=True)
        lost = await instructed(found, parent, child, delivered=False)
        await sql(env, "UPDATE runner.remote_child SET state = 'stopped', ended_at = now()")
        device_state(found, remote_children=[listed(child, parent, "stopped", accepted=[accepted])])
        for op_id in (accepted, noted):
            await found.ops.pipeline.process(op_id)
            op = await found.ops.op(op_id)
            assert (op.state, op.result) == ("succeeded", {"session_id": child, "instruction_id": op_id})
        await found.ops.pipeline.process(lost)
        op = await found.ops.op(lost)
        assert (op.state, op.error_code) == ("failed", "not_found")

    run(rig, body)
