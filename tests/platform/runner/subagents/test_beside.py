"""U-RUN-subagents (ADR-2928): a child that waited for a device and that the hub placed on its parent's own device
starts here like on every other device - by the hub's word, never only because this device asked for it itself."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.operations.extensions import OperationFailed
from agent_runner.prompts.resume import child_model
from agent_runner.sessions.desired import Desired
from agent_runner.subagents import instructions, remote, retries, store

from ..reconcile.rig import Rig
from ..sessions.kit import desired as main_desired
from ..settle import until
from .kit import PROMPT, PURPOSE, TASK, Book, SKit, run
from .test_remote import CHILD_ORDER, _ctx, _instruct, guest, listed, routed, setup, sql, state
from .test_retries import _attempt, _knows_retry, _refused_child


def beside(child: str, parent: str, request: str, *, retry_of: str | None = None) -> dict[str, Any]:
    """The entry of `sessions` of a child placed beside its parent; its request event never comes by the inbox."""
    prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
    item = {"session_id": child, "parent_session_id": parent, "child_prompts": prompts}
    return item if retry_of is None else {**item, "retry_of": retry_of}


def wanted(parent: str, child: str, child_state: str = "requested", **fields: Any) -> list[Desired]:
    return [
        main_desired(1, session_id=parent, state="working"),
        main_desired(1, session_id=child, parent_session_id=parent, depth=1, state=child_state, **fields),
    ]


async def place(found: SKit, parent: str, child: str, request: str, **fields: Any) -> None:
    """The hub's next device state lists the child beside its parent; the reconcile starts it."""
    retry_of = fields.pop("retry_of", None)
    state(found, sessions=[{"session_id": parent}, beside(child, parent, request, retry_of=retry_of)])
    await found.controller.reconcile(wanted(parent, child, **fields), Book())
    await asyncio.wait([found.controller.remote.placing[child]])
    await found.service.idle()


async def waiting_child(found: SKit, **params: Any) -> tuple[str, str, str, Any]:
    """A first child the hub accepted without a device: `(parent, child, request, the running operation)`."""
    parent, child = await found.parent(), uuid7()
    state(found, remote_children=[listed(child, parent, "requested")])
    found.ops.hub.decisions.append(
        {
            "state": "accepted",
            "child_session_id": child,
            "child_elsewhere": True,
            "child_access": CHILD_ORDER,
            "child_model": {"model_id": None, "required": False},
        }
    )
    request = await found.ops.request(parent, "subagent.request", {"purpose": PURPOSE, "prompt": PROMPT, **params})
    task = asyncio.ensure_future(found.ops.pipeline.process(request))

    async def recorded() -> bool:
        async with found.env.pool.connection() as conn:
            return await instructions.get(conn, request) is not None

    await until(recorded, "the recorded request")
    return parent, child, request, task


def starts(found: SKit) -> list[dict[str, Any]]:
    return [value for name, value in found.guest.calls if name == "create_session"]


def test_the_runner_announces_that_it_starts_a_child_beside_its_parent() -> None:
    from agent_hub.device.features import START_CONFIRMED, SUBAGENT_BESIDE  # noqa: PLC0415 - the hub's names
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    assert remote.BESIDE == SUBAGENT_BESIDE
    assert {SUBAGENT_BESIDE, START_CONFIRMED} <= set(FEATURES)


def test_a_child_that_waited_starts_beside_its_parent_and_is_a_local_child_from_then_on(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request, task = await waiting_child(found)
        # the hub no longer lists it as a child elsewhere, and this device has not started it yet: it has not ended
        await sql(env, "UPDATE runner.remote_child SET created_at = created_at - interval '1 hour'")
        state(found, sessions=[beside(child, parent, request)])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        async with env.pool.connection() as conn:
            row = await remote.get(conn, child)
        assert row is not None
        assert row.ended_at is None
        await place(found, parent, child, request)
        await task
        op = await found.ops.op(request)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        stored = await found.stored(child)
        assert (stored.parent_id, stored.depth, stored.task_id) == (parent, 1, TASK)
        (created,) = starts(found)
        assert created["initial_prompt"]["text"] == f"Purpose: {PURPOSE}\n\n{PROMPT}"
        assert [(item["operation_id"], item["step"]) for item in await routed(found)] == [(request, "accepted")]
        # counted once, and no child elsewhere any more; its device reports no `jobs` for it (they are its own)
        async with env.pool.connection() as conn:
            assert await store.counts(conn, TASK) == (1, 1)
            assert await remote.get(conn, child) is None
            assert await remote.live(conn) == []
        await found.controller.remote.report_jobs()
        assert not any("remote jobs" in line for line in found.lines)
        # its turn ends and pings like a local child's: an instruction and a stop never leave the device
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await found.state(child, "idle")
        op = await found.ops.run(parent, "subagent.instruct", {"session_id": child, "prompt": "Check the tests too."})
        assert op.state == "succeeded"
        assert [item["step"] for item in await routed(found)] == ["accepted"]
        op = await found.ops.run(parent, "subagent.stop", {"session_id": child})
        assert op.result == {"session_id": child, "state": "stopped"}
        assert await found.controller.start_child(_ctx(found, await found.ops.op(request), await found.stored(parent)))

    run(rig, body)


def test_an_instruction_and_a_stop_of_a_child_that_was_placed_beside_meanwhile_are_done_here(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request, task = await waiting_child(found)
        op_id, instructed = await _instruct(found, parent, child)

        async def on_its_way() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(on_its_way, "the routed instruction")
        await place(found, parent, child, request)
        await task
        # the hub still lists the instruction for the child: its executor hands it over, nobody else
        prompts = [{"operation_id": op_id, "params_event_id": uuid7(), "triggered_by": None}]
        state(found, sessions=[{**beside(child, parent, request), "child_prompts": prompts}])
        await found.controller.reconcile(wanted(parent, child, "agent_starting"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert guest(found).registered() == []
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await found.state(child, "idle")
        await instructed
        assert (await found.ops.op(op_id)).result == {"session_id": child, "instruction_id": op_id}
        assert len(guest(found).registered()) == 1

    run(rig, body)


def test_a_stop_routed_while_the_child_waited_ends_the_child_that_started_here(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request, task = await waiting_child(found)
        op_id, stopping = await _instruct(found, parent, child, "subagent.stop")

        async def on_its_way() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(on_its_way, "the routed stop")
        await place(found, parent, child, request)
        await task
        await stopping
        assert (await found.ops.op(op_id)).result == {"session_id": child, "state": "stopped"}
        assert (await found.stored(child)).state == "stopped"

    run(rig, body)


@pytest.mark.parametrize("listed_first", [True, False])
def test_the_next_attempt_of_a_refused_child_may_start_beside_its_parent(rig: Rig, listed_first: bool) -> None:
    """The parent keeps the first child's ID: its result, instruction and stop act on the attempt."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, first, request = await _refused_child(found)
        attempt = uuid7()
        if listed_first:  # it waited for a device before
            state(found, remote_children=[_attempt(attempt, first, parent, request)])
            await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await place(found, parent, attempt, request, retry_of=first)
        async with env.pool.connection() as conn:
            assert await retries.current(conn, first) == attempt
            mine = await instructions.get(conn, request)
        assert mine is not None
        assert mine.child_session_id == attempt
        await found.tick()
        assert found.pinged == []  # the refused child's own end is no end for the parent
        answer = await found.read(parent, {"session_id": first})
        assert answer["result"]["session_id"] == first
        assert answer["result"]["state"] == "agent_starting"
        stranger = await found.ops.session(2)
        assert (await found.read(stranger, {"session_id": first}))["status"] != "ok"
        await found.state(attempt, "prompt_delivering")
        await found.state(attempt, "prompt_accepted", prompt_id=request)
        await found.state(attempt, "idle")
        op = await found.ops.run(parent, "subagent.instruct", {"session_id": first, "prompt": "Check the tests too."})
        assert op.result == {"session_id": attempt, "instruction_id": op.id}
        op = await found.ops.run(parent, "subagent.stop", {"session_id": first})
        assert op.result == {"session_id": attempt, "state": "stopped"}

    run(rig, body)


def test_a_child_beside_its_parent_keeps_the_model_the_hub_decided(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request, task = await waiting_child(found, model_id="deepseek/deepseek-v4.1-flash-1017")
        model = "deepseek/deepseek-v4.1-flash-1017"
        await place(found, parent, child, request, model_id_pref=model, model_required=True)
        await task
        async with env.pool.connection() as conn:
            assert await instructions.requested_model(conn, child) == model
        kept = await child_model(found.ops.kit.session_env, main_desired(1, session_id=child, depth=1))
        assert (kept.model_id_pref, kept.model_required) == (model, True)

    run(rig, body)


def test_only_the_parents_own_request_starts_a_child_beside_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request, task = await waiting_child(found)
        other = await found.ops.session(2)
        prompt = remote.ChildPrompt(request, uuid7(), None)
        async with env.pool.connection() as conn:
            own = await remote.own_params(conn, prompt, parent_id=parent)
            assert own is not None
            assert (own["type"], own["prompt"]) == ("subagent.request", PROMPT)
            assert await remote.own_params(conn, prompt, parent_id=other) is None
            strange = remote.ChildPrompt(uuid7(), uuid7(), None)
            assert await remote.own_params(conn, strange, parent_id=parent) is None
            assert not await retries.adopt(
                conn, uuid7(), first=child, operation=request, parent_id=other, wall=env.clock.now
            )
        await place(found, parent, child, uuid7())  # a request this device does not hold: nothing starts
        assert starts(found) == []
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(rig, body)


@pytest.mark.parametrize("known", [True, False])
def test_a_withdrawn_child_waits_for_its_attempt_like_a_refused_one(rig: Rig, known: bool) -> None:
    """The hub ended a start that got no VM in time (`stalled`): the parent sees a child that waits, not a failure."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, request = await _refused_child(found)
        await sql(
            env, "UPDATE runner.session SET failure_reason = 'stalled', failure_detail = NULL WHERE id = %s", child
        )
        state(found, refused_children=[])
        await found.tick()
        answer = (await found.read(parent, {"session_id": child}))["result"]
        assert (answer["state"], answer["reason"]) == ("requested", {"code": "stalled"})
        assert answer["cause"] == retries.CAUSE_UNDECIDED_STALLED.format(code="stalled")
        attempt = uuid7()
        state(
            found,
            refused_children=[{"session_id": child, "attempt_id": attempt}],
            remote_children=[_attempt(attempt, child, parent, request)] if known else [],
        )
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await found.tick()
        assert found.pinged == []
        answer = (await found.read(parent, {"session_id": child}))["result"]
        assert answer["state"] == "requested"
        if not known:
            assert answer["cause"] == retries.CAUSE_WAITING_STALLED.format(code="stalled")

    run(rig, body)


def test_the_end_of_a_child_the_hub_tries_again_is_never_pinged_whatever_it_was(rig: Rig) -> None:
    """A start the hub withdrew after its VM was ready ends here as a stop."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request = await _refused_child(found)
        await sql(env, "UPDATE runner.session SET state = 'stopped', failure_reason = NULL WHERE id = %s", child)
        state(found, remote_children=[_attempt(uuid7(), child, parent, request)])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await found.tick()
        env.clock.now += 60
        await found.tick()
        assert found.pinged == []
        assert any(f"retried child_session_id={child}" in line for line in found.lines)

    run(rig, body)


def test_the_target_check_takes_the_attempt_beside_its_parent(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, first, request = await _refused_child(found)
        attempt = uuid7()
        await place(found, parent, attempt, request, retry_of=first)
        op = await found.ops.run(parent, "subagent.stop", {"session_id": first})
        assert op.state == "succeeded"
        op = await found.ops.run(parent, "subagent.stop", {"session_id": first})  # ended: refused like a local one
        assert op.answer is not None
        assert op.answer["error"]["code"] == "not_found"
        done = await found.ops.op(request)
        with pytest.raises(OperationFailed):
            await found.controller.turns.stop_here(_ctx(found, done, await found.stored(parent)), uuid7())

    run(rig, body)
