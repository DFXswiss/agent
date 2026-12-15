"""U-RUN-subagents (the owner's order of 2026-12-15): the parent's device follows the hub's next attempt of a subagent
a device refused for lack of capacity (`agent_runner.subagents.retries`), and the parent learns why it waits or failed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationContext
from agent_runner.sessions import events
from agent_runner.subagents import remote, retries

from ..reconcile.rig import Rig
from ..sessions.kit import desired as main_desired
from ..settle import until
from .kit import Book, SKit, run
from .test_remote import CHILD_ORDER, _instruct, listed, routed, setup, state


async def _knows_retry(found: SKit) -> None:
    """The workgroup VM's guest has the contract change `SUBAGENT-RETRY`."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = array_append(guest_changes, 'SUBAGENT-RETRY')")


async def _refused_child(found: SKit) -> tuple[str, str, str]:
    """A parent of this device whose child this device refused for capacity at its start: `(parent, child, request)`."""
    parent = await found.parent()
    child = uuid7()
    vms = found.ops.kit.vms  # the session service's fake VMs (`FakeVms`, also `session_env.vms`)
    vms.error = RunnerError("capacity_exhausted", "disk")
    op = await found.subagent(parent, child=child)
    vms.error = None
    stored = await found.stored(child)
    assert (stored.state, stored.failure_reason, stored.ready_at) == ("failed", "capacity_exhausted", None)
    async with found.env.pool.connection() as conn:  # its end on the controller's wall clock
        await conn.execute("UPDATE runner.session SET ended_at = to_timestamp(%s) WHERE id = %s", (found.now[0], child))
    return parent, child, op.id


def _attempt(child: str, first: str, parent: str, request: str, attempt_state: str = "requested") -> dict[str, Any]:
    item = listed(child, parent, attempt_state)
    return {**item, "retry_of": first, "operation_id": request, "reason": "capacity_exhausted"}


def test_the_runner_announces_that_it_follows_the_attempts() -> None:
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    assert retries.FEATURE in FEATURES


def test_a_refused_child_waits_for_the_hubs_decision_and_fails_when_no_attempt_follows(rig: Rig) -> None:
    """No clock of the device: the refused child waits while the hub has not listed its decision; listed without an
    attempt (no other device can take it) its end counts, pinged once, answered with the reason."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found, refused_children=[])  # a hub that decides, which has not received the refusal yet
        found.advance(3600)
        await found.tick()
        assert found.pinged == []  # no end ping while the hub's decision is not here
        waiting = await found.read(parent, {"session_id": child})
        assert (waiting["state"], waiting["reason"]) == ("requested", {"code": "capacity_exhausted"})
        # undecided: the cause promises no retry (Review 2 of #1310)
        assert waiting["cause"] == retries.CAUSE_UNDECIDED.format(what="room", code="capacity_exhausted")
        assert "tries it again" not in waiting["cause"]
        state(found, refused_children=[{"session_id": child}])  # no attempt follows
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await found.read(parent, {"session_id": child})
        assert (failed["state"], failed["reason"]) == ("failed", {"code": "capacity_exhausted"})
        assert failed["cause"].startswith("The subagent could not start")
        assert failed["cause"].endswith(retries.CAUSE_ALONE)

    run(rig, body)


def test_the_hubs_decision_is_kept_after_it_is_no_longer_listed_and_a_restart(rig: Rig) -> None:
    """The hub lists a decision while the parent lives: kept with the session once first seen, so after the entry
    disappeared and after a restart of the daemon (its memory of pings gone) the child stays failed with its reason -
    never `requested` again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found, refused_children=[{"session_id": child}])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert (await found.stored(child)).retry_decided == retries.NONE
        state(found, refused_children=[])  # the hub lists it no more
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await found.read(parent, {"session_id": child})
        assert failed["state"] == "failed"
        assert failed["cause"].endswith(retries.CAUSE_ALONE)
        found.controller.notified.clear()  # a restart: the daemon's memory is gone, the store keeps the decision
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child, child]  # the same stable ping, once more
        assert (await found.read(parent, {"session_id": child}))["state"] == "failed"

    run(rig, body)


def test_an_older_hub_decides_nothing_so_the_end_counts_at_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found)  # no `refused_children`
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await found.read(parent, {"session_id": child})
        assert failed["state"] == "failed"
        assert not failed["cause"].endswith(retries.CAUSE_ALONE)

    run(rig, body)


def test_an_older_guest_gets_its_answer_without_the_new_fields(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await _refused_child(found)
        state(found)
        answer = await found.read(parent, {"session_id": child})
        assert answer["state"] == "failed"
        assert "reason" not in answer
        assert "cause" not in answer

    run(rig, body)


def test_the_parent_follows_the_attempt_with_the_first_childs_id(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, request = await _refused_child(found)
        attempt = uuid7()
        wanted = [main_desired(1, session_id=parent, state="working")]
        decided = [{"session_id": child, "attempt_id": attempt}]
        # listed, not recorded yet: the refused child waits and is not pinged
        state(found, remote_children=[_attempt(attempt, child, parent, request)], refused_children=decided)
        await found.tick()
        assert found.pinged == []
        assert (await found.read(parent, {"session_id": child}))["state"] == "requested"
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            row = await remote.get(conn, attempt)
            assert await retries.current(conn, child) == attempt
        assert row is not None
        assert (await found.stored(child)).retry_decided == retries.ATTEMPT  # kept once first seen
        assert (row.parent_id, row.operation_id) == (parent, request)
        # the attempt waits for a device: the parent learns why, under the ID it holds
        waiting = await found.read(parent, {"session_id": child})
        assert (waiting["session_id"], waiting["state"]) == (child, "requested")
        assert waiting["reason"] == {"code": "capacity_exhausted"}
        # the refused child's end is never pinged once an attempt is listed
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == []
        # an instruction with the first child's ID goes to the attempt through the hub
        state(found, remote_children=[_attempt(attempt, child, parent, request, "working")], refused_children=decided)
        await found.controller.reconcile(wanted, Book())
        op_id, task = await _instruct(found, parent, child)

        async def routed_once() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(routed_once, "the routed instruction")
        (item,) = [item for item in await routed(found) if item["operation_id"] == op_id]
        assert item["session_id"] == attempt
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    run(rig, body)


def test_a_stop_with_the_first_childs_id_goes_to_the_attempt(rig: Rig) -> None:
    """`Turns.stop` and its pre-check (`target_checks`): a stop that names the refused child acts on the hub's newest
    attempt, routed through the hub, and is not refused because the refused child itself has ended."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, request = await _refused_child(found)
        attempt = uuid7()
        wanted = [main_desired(1, session_id=parent, state="working")]
        decided = [{"session_id": child, "attempt_id": attempt}]
        state(found, remote_children=[_attempt(attempt, child, parent, request, "working")], refused_children=decided)
        await found.controller.reconcile(wanted, Book())
        op_id, task = await _instruct(found, parent, child, "subagent.stop")

        async def stop_routed() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(stop_routed, "the routed stop")
        (item,) = [item for item in await routed(found) if item["operation_id"] == op_id]
        assert item["session_id"] == attempt
        state(found, remote_children=[_attempt(attempt, child, parent, request, "stopping")], refused_children=decided)
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await task
        op = await found.ops.op(op_id)
        assert op.state == "succeeded"
        assert op.result is not None
        assert op.result["state"] == "stopping"
        assert (await found.stored(child)).state == "failed"  # the refused child itself is not touched

    run(rig, body)


def test_a_request_placed_elsewhere_follows_the_attempt_of_its_refused_child(rig: Rig) -> None:
    """`Remote.start`: the hub placed the child on another device, which refused it; the hub lists the refused child
    `failed` and its attempt. While the attempt is listed but not recorded the request waits; once recorded it follows
    the attempt and answers the first child's ID when the attempt started."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child, attempt = uuid7(), uuid7()
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 1:
                # the next reconcile records the attempt, whose device started it meanwhile
                started = _attempt(attempt, child, parent, op_ids[0], "agent_starting")
                state(found, remote_children=[listed(child, parent, "failed"), started])
                await found.controller.remote.reconcile(found.ops.kit.session_env.desired)

        op_ids: list[str] = []
        original = found.controller.remote.start

        async def start(ctx: OperationContext, placed: remote.RemoteChild) -> dict[str, Any]:  # as `Remote.start`
            op_ids.append(ctx.operation.id)
            # its device refused it: the hub lists it failed and its attempt, not recorded here yet
            waiting = _attempt(attempt, child, parent, ctx.operation.id)
            state(found, remote_children=[listed(child, parent, "failed"), waiting])
            return await original(ctx, placed)

        found.controller.remote.start = start  # type: ignore[method-assign]
        found.controller.sleep = sleep
        decision = {
            "state": "accepted",
            "child_session_id": child,
            "child_elsewhere": True,
            "child_access": CHILD_ORDER,
            "child_model": {"model_id": None, "required": False},
        }
        state(found, remote_children=[listed(child, parent, "requested")])
        op = await found.subagent(parent, child=child, decision=decision)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        assert len(sleeps) == 1  # waited once: listed, not recorded yet
        assert any(f"start_retried child_session_id={child} attempt={attempt}" in line for line in found.lines)

    run(rig, body)


def test_the_attempts_device_takes_an_instruction_that_names_the_first_child() -> None:
    desired = {
        "sessions": [{"session_id": "a", "parent_elsewhere": True, "retry_of": "first"}, {"session_id": "b"}],
    }
    assert remote.chains(desired) == {"a": "first"}
    assert remote.chains(None) == {}


def test_the_failure_reason_and_detail_are_kept_with_the_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        session_env = found.ops.kit.session_env
        async with session_env.transaction() as conn:
            await events.fail(
                conn,
                session_env.outbox,
                parent,
                "capacity_exhausted",
                at=session_env.at(),
                details={"step": "vm", "capacity": "disk", "cause": "The device had no disk space for its VM."},
            )
        stored = await found.stored(parent)
        assert (stored.failure_reason, stored.failure_detail) == ("capacity_exhausted", "disk")
        assert retries.cause_of("capacity_exhausted", "disk", waiting=True).startswith(
            "The device had no disk space for this subagent (capacity_exhausted, disk)"
        )
        assert retries.cause_of("agent_exited", None, waiting=False) == "The subagent failed (agent_exited)."
        assert retries.cause_of("capacity_exhausted", "disk", waiting=True, undecided=True) == (
            "The device had no disk space for this subagent (capacity_exhausted, disk); the hub has not decided yet"
            " whether another device takes it."
        )

    run(rig, body)
