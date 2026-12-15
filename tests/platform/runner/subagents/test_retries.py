"""U-RUN-subagents (the owner's order of 2026-12-15): the parent's device follows the hub's next attempt of a subagent
a device refused for lack of capacity (`agent_runner.subagents.retries`), and the parent learns why it waits or failed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.sessions import events
from agent_runner.subagents import remote, retries

from ..reconcile.rig import Rig
from ..sessions.kit import desired as main_desired
from ..settle import until
from .kit import Book, SKit, run
from .test_remote import _instruct, listed, routed, setup, state


async def _knows_retry(found: SKit) -> None:
    """The workgroup VM's guest has the contract change `SUBAGENT-RETRY`."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = array_append(guest_changes, 'SUBAGENT-RETRY')")


async def _refused_child(found: SKit) -> tuple[str, str, str]:
    """A parent of this device whose child this device refused for capacity at its start: `(parent, child, request)`."""
    parent = await found.parent()
    child = uuid7()
    vms = found.ops.kit.session_env.vms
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


def test_a_refused_child_waits_for_the_hubs_attempt_and_then_fails_with_its_reason(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        await _knows_retry(found)
        parent, child, _request = await _refused_child(found)
        state(found)
        await found.tick()
        assert found.pinged == []  # no end ping while the hub may try it again
        waiting = await found.read(parent, {"session_id": child})
        assert (waiting["state"], waiting["reason"]) == ("requested", {"code": "capacity_exhausted"})
        assert "tries it again on another device" in waiting["cause"]
        # no attempt within the wait: the end counts, pinged once, answered with the reason
        found.advance(retries.WAIT_S + 1)
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == [child]
        failed = await found.read(parent, {"session_id": child})
        assert (failed["state"], failed["reason"]) == ("failed", {"code": "capacity_exhausted"})
        assert failed["cause"].startswith("The subagent could not start")

    run(rig, body)


def test_an_older_guest_gets_its_answer_without_the_new_fields(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await _refused_child(found)
        state(found)
        found.advance(retries.WAIT_S + 1)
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
        state(found, remote_children=[_attempt(attempt, child, parent, request)])
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            row = await remote.get(conn, attempt)
            assert await retries.current(conn, child) == attempt
        assert row is not None
        assert (row.parent_id, row.operation_id) == (parent, request)
        # the attempt waits for a device: the parent learns why, under the ID it holds
        waiting = await found.read(parent, {"session_id": child})
        assert (waiting["session_id"], waiting["state"]) == (child, "requested")
        assert waiting["reason"] == {"code": "capacity_exhausted"}
        # the refused child's end is never pinged once an attempt is listed
        found.advance(retries.WAIT_S + 1)
        await found.tick()
        assert [ping.child_session_id for ping in found.pinged] == []
        # an instruction with the first child's ID goes to the attempt through the hub
        state(found, remote_children=[_attempt(attempt, child, parent, request, "working")])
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

    run(rig, body)
