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

REFUSED = {"code": "capacity_exhausted", "detail": "disk"}
"""The reason of a child this device refused for lack of disk space (`_refused_child`)."""


async def _knows_retry(found: SKit) -> None:
    """The workgroup VM's guest has the contract change `SUBAGENT-RETRY`."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = array_append(guest_changes, 'SUBAGENT-RETRY')")


async def _refused_child(found: SKit) -> tuple[str, str, str]:
    """A parent of this device whose child this device refused for capacity at its start: `(parent, child, request)`."""
    parent = await found.parent()
    child = uuid7()
    vms = found.ops.kit.vms  # the session service's fake VMs (`FakeVms`, also `session_env.vms`)

    def refuse_the_child() -> None:
        # only the child's own placement is refused: the journal of the parent's request finds the parent's VM through
        # the same fake (`ops.vm`, a placement without a session), which must still answer
        refused = vms.calls[-1]["session_id"] == child
        vms.error = RunnerError("capacity_exhausted", "disk") if refused else None

    vms.on_ensure = refuse_the_child
    op = await found.subagent(parent, child=child)
    vms.on_ensure = None
    vms.error = None
    assert any(call["session_id"] == child for call in vms.calls)  # the child's placement was asked for, and refused
    stored = await found.stored(child)
    assert (stored.state, stored.failure_reason, stored.ready_at) == ("failed", "capacity_exhausted", None)
    # its end within `store.RECENT_S` on the store's clock: `store.children`, the children the controller's tick
    # watches, compares `ended_at` with the database's `now()`, not with the controller's wall clock
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET ended_at = now() WHERE id = %s", (child,))
    return parent, child, op.id


async def _answer(found: SKit, parent: str, child: str) -> dict[str, Any]:
    """The result of the parent's `get_subagent_result` of `child`: `found.read` returns the whole answer the guest
    received (`{"status": "ok", "result": ...}`), as the other subagent tests read it."""
    answer = await found.read(parent, {"session_id": child})
    assert answer["status"] == "ok", answer
    result: dict[str, Any] = answer["result"]
    return result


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
        waiting = await _answer(found, parent, child)
        # the refusal's detail (`disk`, `runner.session.failure_detail`) is part of the reason (`retries.reason_of`)
        assert (waiting["state"], waiting["reason"]) == ("requested", REFUSED)
        # undecided: the cause promises no retry (Review 2 of #1310)
        assert waiting["cause"] == retries.CAUSE_UNDECIDED.format(what="disk space", code="capacity_exhausted, disk")
        assert "tries it again" not in waiting["cause"]
        state(found, refused_children=[{"session_id": child}])  # no attempt follows
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert (failed["state"], failed["reason"]) == ("failed", REFUSED)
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
        failed = await _answer(found, parent, child)
        assert failed["state"] == "failed"
        assert failed["cause"].endswith(retries.CAUSE_ALONE)
        found.controller.notified.clear()  # a restart: the daemon's memory is gone, the store keeps the decision
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child, child]  # the same stable ping, once more
        assert (await _answer(found, parent, child))["state"] == "failed"

    run(rig, body)


def test_an_older_hub_decides_nothing_so_the_end_counts_at_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found)  # no `refused_children`
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await _answer(found, parent, child)
        assert failed["state"] == "failed"
        assert not failed["cause"].endswith(retries.CAUSE_ALONE)

    run(rig, body)


def test_an_older_guest_gets_its_answer_without_the_new_fields(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await _refused_child(found)
        state(found)
        answer = await _answer(found, parent, child)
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
        assert (await _answer(found, parent, child))["state"] == "requested"
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            row = await remote.get(conn, attempt)
            assert await retries.current(conn, child) == attempt
        assert row is not None
        assert (await found.stored(child)).retry_decided == retries.ATTEMPT  # kept once first seen
        assert (row.parent_id, row.operation_id) == (parent, request)
        # the attempt waits for a device: the parent learns why, under the ID it holds
        waiting = await _answer(found, parent, child)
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
        first, attempt = uuid7(), uuid7()
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) == 1:
                # the next reconcile records the attempt, whose device started it meanwhile
                started = _attempt(attempt, first, parent, op_ids[0], "agent_starting")
                state(found, remote_children=[listed(first, parent, "failed"), started])
                await found.controller.remote.reconcile(found.ops.kit.session_env.desired)

        op_ids: list[str] = []
        original = found.controller.remote.start

        async def start(ctx: OperationContext, child: remote.RemoteChild) -> dict[str, Any]:  # as `Remote.start`
            op_ids.append(ctx.operation.id)
            # its device refused it: the hub lists it failed and its attempt, not recorded here yet
            waiting = _attempt(attempt, first, parent, ctx.operation.id)
            state(found, remote_children=[listed(first, parent, "failed"), waiting])
            return await original(ctx, child)

        found.controller.remote.start = start  # type: ignore[method-assign]
        found.controller.sleep = sleep
        decision = {
            "state": "accepted",
            "child_session_id": first,
            "child_elsewhere": True,
            "child_access": CHILD_ORDER,
            "child_model": {"model_id": None, "required": False},
        }
        state(found, remote_children=[listed(first, parent, "requested")])
        op = await found.subagent(parent, child=first, decision=decision)
        assert (op.state, op.result) == ("succeeded", {"session_id": first})
        assert len(sleeps) == 1  # waited once: listed, not recorded yet
        assert any(f"start_retried child_session_id={first} attempt={attempt}" in line for line in found.lines)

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
        # a first child that waits since its registration for another reason (rule E-92): that reason, no device room
        assert retries.cause_of("device_offline", None, waiting=True) == (
            "No eligible device can take this subagent now (device_offline); the platform starts it on another device"
            " as soon as one has room."
        )
        # a child that has its device: it waits for the hub's access decision, for no device
        assert retries.cause_of(retries.UNDECIDED, None, waiting=True) == (
            "The subagent has its device; the hub has not decided its model access yet (access_pending). It starts by"
            " itself once that is decided."
        )
        assert retries.cause_of("capacity_exhausted", "disk", waiting=True, undecided=True) == (
            "The device had no disk space for this subagent (capacity_exhausted, disk); the hub has not decided yet"
            " whether another device takes it."
        )

    run(rig, body)


def test_the_reason_of_a_waiting_child_is_passed_on_as_the_hub_named_it() -> None:
    """The device keeps no list of the hub's reasons (`retries.listed_reason`): a known text code and an unknown one
    are passed on unchanged without a log line, and the cause sentence follows only the code; an absent field is no
    decision and logs nothing; a field that is present but no text - an integer, and an explicit `null` - is logged as
    a missing decision and passed on as none."""
    lines: list[str] = []
    assert retries.listed_reason({"reason": "capacity_exhausted"}, "child", lines.append) == "capacity_exhausted"
    assert retries.cause_of("capacity_exhausted", None, waiting=True) == retries.CAUSE_WAITING.format(
        what="room", code="capacity_exhausted"
    )
    assert retries.listed_reason({"reason": "never_heard_of"}, "child", lines.append) == "never_heard_of"
    assert retries.cause_of("never_heard_of", None, waiting=True) == retries.CAUSE_WAITING_DEVICE.format(
        code="never_heard_of"
    )
    assert lines == []
    assert retries.listed_reason({}, "child", lines.append) is None
    assert lines == []
    assert retries.listed_reason({"reason": 42}, "child", lines.append) is None
    assert lines == ["decision_missing field=reason child_session_id=child cause=not_text"]
    assert retries.listed_reason({"reason": None}, "other", lines.append) is None
    assert lines[1:] == ["decision_missing field=reason child_session_id=other cause=not_text"]
