"""U-RUN-subagents (ADR-631 section 7, implementation step 4): children on another device than their parent.

The parent's device side runs the real pipeline against the contract-checking hub of the RUN-07 kit, whose decision
names `child_elsewhere`; the hub's device state is set on the session environment (`desired`) as the hub of this step
lists it. The child's device side gets the parent's `operation.params` and the child's events sealed by this rig's
device and handed to the real inbox consumer (`remote.keep`), as the inbox hands over every verified event.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner import taskkeys, taskseal
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.inbox.dispatch import VerifiedEvent
from agent_runner.inbox.pull import inbox_for
from agent_runner.model import access, orders, retry
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.operations import records as operation_records
from agent_runner.operations import register
from agent_runner.operations.extensions import OperationFailed
from agent_runner.prompts import retention as prompt_retention
from agent_runner.prompts.resume import child_model, desired_of
from agent_runner.sessions.desired import FIRST_PROGRAM, Desired, Program
from agent_runner.subagents import consumers, guest_features, instructions, remote, retries, store, turns
from agent_runner.subagents.controller import SETTLE_MAX_S, SETTLE_S
from agent_runner.subscription_kinds import BY_KIND
from agent_runner.sync import outbox
from agent_runner.sync.outbox import event_draft
from tests.platform.kind_cases import each_kind

from ..operations.kit import pull
from ..reconcile.rig import Rig
from ..sessions.kit import OWNER
from ..sessions.kit import desired as main_desired
from ..settle import until
from .kit import ORG, PROMPT, PURPOSE, TASK, WG, Book, SKit, run
from .kit import setup as kit_setup
from .test_turns import TurnGuest, controls, failed_at, settle_turn, turn_ends

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
TS = "2026-11-21T12:00:02.000Z"
ELSEWHERE_PARENT = "0193003a-0000-7000-8000-00000000003a"
"""A parent session that runs on another device (the child's device knows it only from the hub)."""


async def setup(env: Any) -> SKit:
    return await kit_setup(env, guest=TurnGuest())


async def sql(env: Any, query: str, *params: object) -> None:
    async with env.pool.connection() as conn:
        await conn.execute(query, params)


def guest(found: SKit) -> TurnGuest:
    assert isinstance(found.guest, TurnGuest)
    return found.guest


MOVING = {"capacity_move": {"api": 1}}
"""The section of a hub that accepts everything of ADR-631 (`remote.moving`); `state` sends it unless told not to."""
DECIDES = {"subscriptions": {"api": 6, "shared": [], "duplicates": []}}
"""The section of a hub that decides the model access of every session (ADR-818 section 5): the child placed here
starts on the access order of its entry (`placed_desired`, the kit's order)."""
CHILD_ORDER = {"seq": 1, "kind": "platform", "wait": None, "cause": {"trigger": "child", "reason": None}}
"""The access order the hub answers for a child with the registration of its `subagent.request`."""


def state(found: SKit, *, moving: bool = True, **fields: Any) -> None:
    """The hub's device state of this step (only what the area reads)."""
    found.ops.kit.session_env.desired = {
        "sessions": [],
        "remote_children": [],
        **DECIDES,
        **(MOVING if moving else {}),
        **fields,
    }


def listed(child: str, parent: str, child_state: str = "working", accepted: list[str] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"session_id": child, "parent_session_id": parent, "state": child_state}
    if accepted:
        item["accepted"] = accepted
    return item


async def _marks(found: SKit, child: str, reason: str) -> list[dict[str, Any]]:
    """The `details` of the marks of `reason` the device wrote for the child, in outbox order."""
    found_marks = []
    for kind, draft in await found.ops.outbox():
        if kind != "event" or draft["header"]["kind"] != remote.MARK or draft["header"]["session"] != child:
            continue
        assert SCHEMAS.errors("events/session.status.json", draft["body"]) == []
        if draft["body"]["reason"] == reason:
            found_marks.append(dict(draft["body"]["details"]))
    return found_marks


async def marks(found: SKit, child: str) -> list[str]:
    """The instructions the device marked for the child as begun (`remote.mark_accepted`), in outbox order."""
    return [str(details["instruction_id"]) for details in await _marks(found, child, remote.MARK_REASON)]


async def ends(found: SKit, child: str) -> list[tuple[str, int | None]]:
    """`(instruction_id, turn_ceiling)` of the end marks the device wrote for the child (`remote.mark_ended`)."""
    return [
        (str(details["instruction_id"]), details.get("turn_ceiling"))
        for details in await _marks(found, child, remote.END_REASON)
    ]


def test_the_runner_announces_that_it_asks_for_its_own_pull() -> None:
    """ADR-1191: `_settled` and `_late` ask for their own pull, and the runner says so in `Agent-Features`, so the hub
    leaves out the `events` hint of a kind no device consumes only for this runner and keeps it for older ones (the
    hub's name of the feature is the same)."""
    from agent_hub.device.features import SELF_PULL  # noqa: PLC0415 - the hub's side of the announcement
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    assert remote.FEATURE in FEATURES
    assert remote.FEATURE == SELF_PULL


def test_a_child_of_a_local_parent_and_a_prompt_that_is_no_instruction_get_no_mark(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        assert await marks(found, child) == []
        # a placed child accepting a prompt that is none of its instructions
        _events, placed_child, _request = await placed_here(found)
        await found.state(placed_child, "prompt_delivering")
        await found.state(placed_child, "prompt_accepted", prompt_id=uuid7())
        assert await marks(found, placed_child) == []

    run(rig, body)


async def settle_remote(found: SKit) -> None:
    """The ends of remote turns settle (`remote.Remote._settled`): the tick's first sight, `settle_s` later the inbox's
    pull count, then a pull that drains the workgroup's scope."""
    remote_ = found.controller.remote
    await remote_.tick()
    found.env.clock.now += remote_.settle_s
    await remote_.tick()
    await pull(found.env)
    await remote_.tick()


async def routed(found: SKit) -> list[dict[str, Any]]:
    return [body for kind, body in await found.ops.outbox() if kind == remote.ITEM]


async def placed_elsewhere(found: SKit) -> tuple[str, str, str]:
    """A parent of this device and its child the hub placed on another device: `(parent, child, request)`."""
    parent = await found.parent()
    child = uuid7()
    state(found, remote_children=[listed(child, parent, "agent_starting")])  # its device started it
    # the answer of a hub that decides the access names the child's order and model for every child (ADR-818)
    decision = {
        "state": "accepted",
        "child_session_id": child,
        "child_elsewhere": True,
        "child_access": CHILD_ORDER,
        "child_model": {"model_id": None, "required": False},
    }
    op = await found.subagent(parent, child=child, decision=decision)
    assert (op.state, op.result) == ("succeeded", {"session_id": child})
    # the child's own device carries its order out: this device keeps neither
    assert (orders.remembered(found.env.context, child), orders.remembered_model(found.env.context, child)) == (
        None,
        None,
    )
    return parent, child, op.id


@dataclasses.dataclass
class Events:
    found: SKit
    seq: int = 0

    async def seal(self, kind: str, *, session: str, ref: str, body: dict[str, Any], task: str = TASK) -> VerifiedEvent:
        draft = event_draft(
            id=uuid7(), org=ORG, scope="wg", scope_id=WG, wg=WG, task=task, session=session, kind=kind, ts=TS,
            body=body, ref=ref,
        )  # fmt: skip
        async with self.found.env.pool.connection() as conn:
            sealed = await self.found.env.sync.pusher.sealer.seal(conn, draft)
        assert sealed is not None
        header = sealed["header"]
        assert isinstance(header, dict)
        self.seq += 1
        return VerifiedEvent(ORG, "wg", WG, self.seq, TS, header, body, sealed)

    async def keep(self, event: VerifiedEvent) -> None:
        async with self.found.env.pool.connection() as conn, conn.transaction():
            await remote.keep(self.found.env.context, conn, event)

    async def params(self, op_id: str, op_type: str, params: dict[str, Any], *, parent: str) -> str:
        """The parent's `operation.params` of an operation, kept by the inbox; its event ID."""
        body = {"operation_id": op_id, "type": op_type, "params": params}
        event = await self.seal("operation.params", session=parent, ref=op_id, body=body)
        await self.keep(event)
        return event.event_id

    async def output(self, child: str, text: str, message_id: str, *, turn: int = 1, seq: int | None = None) -> None:
        body = {"message_id": message_id, "role": "assistant", "text": text, "turn": turn}
        sealed = await self.seal("session.output", session=child, ref="", body=body)
        await self.keep(sealed if seq is None else dataclasses.replace(sealed, scope_seq=seq))

    async def hook(self, child: str, event: str = "Stop", *, seq: int | None = None) -> None:
        """A hook of the child (`Stop`, `StopFailure`, ...): it ends no turn on the parent's device (`turn_end_of`)."""
        sealed = await self.seal("session.hook", session=child, ref="", body={"event": event, "decision": "none"})
        await self.keep(sealed if seq is None else dataclasses.replace(sealed, scope_seq=seq))

    async def end(self, child: str, instruction: str, *, seq: int | None = None, ceiling: int | None = None) -> None:
        """The child's device ended the turn of the instruction (`remote.mark_ended`)."""
        details: dict[str, Any] = {"instruction_id": instruction}
        if ceiling is not None:
            details["turn_ceiling"] = ceiling
        body = {"state": "idle", "reason": remote.END_REASON, "details": details}
        assert SCHEMAS.errors("events/session.status.json", body) == []
        sealed = await self.seal(remote.MARK, session=child, ref="", body=body)
        await self.keep(sealed if seq is None else dataclasses.replace(sealed, scope_seq=seq))

    async def mark(self, child: str, instruction: str, *, seq: int | None = None) -> None:
        """The child's device names the instruction its turn began with (`remote.mark_accepted`)."""
        body = {"state": "working", "reason": remote.MARK_REASON, "details": {"instruction_id": instruction}}
        assert SCHEMAS.errors("events/session.status.json", body) == []
        sealed = await self.seal(remote.MARK, session=child, ref="", body=body)
        await self.keep(sealed if seq is None else dataclasses.replace(sealed, scope_seq=seq))


# --- the parent's device -----------------------------------------------------------------------------------------


def test_a_child_placed_elsewhere_is_recorded_and_not_started_here(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request = await placed_elsewhere(found)
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        assert [name for name, _value in found.guest.calls if name == "create_session"] == []
        async with env.pool.connection() as conn:
            row = await remote.get(conn, child)
            first = await instructions.get(conn, request)
        assert row is not None
        assert (row.parent_id, row.task_id, row.operation_id, row.state) == (parent, TASK, request, "requested")
        assert first is not None
        assert first.delivered_at is not None
        assert any(f"remote placed child_session_id={child}" in line for line in found.lines)
        # a repeated execution answers the same and records nothing twice
        op = await found.ops.op(request)
        assert (await found.controller.start_child(_ctx(found, op, await found.stored(parent)))) == {
            "session_id": child
        }
        assert await env.rows("SELECT count(*) FROM runner.remote_child") == [(1,)]

    run(rig, body)


def _ctx(found: SKit, op: Any, session: Any) -> Any:
    from agent_runner.operations.extensions import OperationContext  # noqa: PLC0415

    return OperationContext(found.env.context, op, session, op.params, {}, 2, found.ops.kit.session_env)


def test_reconcile_and_tick_leave_a_remote_child_alone_and_follow_its_listed_state(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        wanted = [main_desired(1, session_id=parent, state="working")]
        state(found, remote_children=[listed(child, parent, "working")])
        await found.controller.reconcile(wanted, Book())
        await found.tick()
        found.env.clock.now += 3600
        await found.tick()
        assert controls(found) == []  # never stopped or suspended here
        async with env.pool.connection() as conn:
            assert (await remote.get(conn, child)).state == "working"  # type: ignore[union-attr]
        state(found, remote_children=[listed(child, parent, "suspended")])
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            assert (await remote.get(conn, child)).state == "suspended"  # type: ignore[union-attr]
        # a child no longer listed has ended, once it is older than a stale desired state could be
        state(found)
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            assert (await remote.get(conn, child)).state == "suspended"  # type: ignore[union-attr]
        await sql(env, "UPDATE runner.remote_child SET created_at = created_at - interval '2 days'")
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            gone = await remote.get(conn, child)
        assert gone is not None
        assert (gone.state, gone.ended_at is not None) == ("stopped", True)
        # an ended child stays ended
        state(found, remote_children=[listed(child, parent, "working")])
        await found.controller.reconcile(wanted, Book())
        async with env.pool.connection() as conn:
            assert (await remote.get(conn, child)).state == "stopped"  # type: ignore[union-attr]

    run(rig, body)


async def _instruct(found: SKit, parent: str, child: str, op_type: str = "subagent.instruct") -> tuple[str, Any]:
    params = (
        {"session_id": child, "prompt": "Check the tests too."}
        if op_type.endswith("instruct")
        else {"session_id": child}
    )
    op_id = await found.ops.request(parent, op_type, params)
    return op_id, asyncio.ensure_future(found.ops.pipeline.process(op_id))


def test_an_instruction_to_a_remote_child_goes_through_the_hub_and_completes_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        op_id, task = await _instruct(found, parent, child)

        async def routed_once() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(routed_once, "the routed instruction")
        (item,) = [item for item in await routed(found) if item["operation_id"] == op_id]
        assert (item["session_id"], item["step"]) == (child, "routed")
        assert SCHEMAS.errors("outbox/child_prompt.json", item) == []
        assert not task.done()  # it waits for the child's device
        state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "instruction_id": op_id})
        async with env.pool.connection() as conn:
            mine = await instructions.get(conn, op_id)
        assert mine is not None
        assert mine.delivered_at is not None
        # no guest of this device was asked
        assert guest(found).registered() == []
        assert len([item for item in await routed(found) if item["operation_id"] == op_id]) == 1
        assert request != op_id

    run(rig, body)


def test_a_typed_instruction_to_a_remote_child_carries_no_person(rig: Rig) -> None:
    """ADR-636 point 5, ADR-631 section 7: the parent's turn was typed into its pane, so its person is the attached
    writer, a guess - the instruction to a child on another device records nobody here, and its registration names
    nobody at the hub, from whose `triggered_by` the child's device takes the person (`register.CHILD_TYPES`)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        writer = "01930005-0000-7000-8000-0000000000b0"
        op_id = await found.ops.request(parent, "subagent.instruct", {"session_id": child, "prompt": "Check it."})
        await sql(env, "UPDATE runner.operation SET actor_id = %s, actor_typed = true WHERE id = %s", writer, op_id)
        task = asyncio.ensure_future(found.ops.pipeline.process(op_id))

        async def routed_once() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(routed_once, "the routed instruction")
        state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        async with env.pool.connection() as conn:
            mine = await instructions.get(conn, op_id)
        assert mine is not None
        assert mine.actor_id is None
        (registered,) = [item for item in found.ops.hub.requests if item.get("operation_id") == op_id]
        assert "triggered_by" not in registered

    run(rig, body)


def test_an_instruction_to_an_ended_or_foreign_remote_child_fails_not_found(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        await sql(env, "UPDATE runner.remote_child SET state = 'stopping'")
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.error_code) == ("failed", "not_found")
        # another session of the task is no parent of it, and an ended child takes no instruction
        other = await found.ops.session(2)
        op = await found.ops.run(other, "subagent.instruct", {"session_id": child, "prompt": "x"})
        assert (op.state, op.error_code) == ("failed", "not_found")
        op = await found.ops.run(parent, "subagent.instruct", {"session_id": child, "prompt": "x"})
        assert (op.state, op.error_code) == ("failed", "not_found")
        # the executor itself refuses an ended child (it may end between the pre-check and the execution)
        ctx = _ctx(found, await found.ops.op(op_id), await found.stored(parent))
        with pytest.raises(OperationFailed):
            await found.controller.remote.instruct(ctx, await _row(found, child), "x")

    run(rig, body)


def test_a_remote_child_that_fails_with_a_waiting_instruction_ends_it_on_the_parents_device(rig: Rig) -> None:
    """The parent's device while its child runs a typed turn elsewhere: it answers the ended instruction's result; a
    further instruction waits for the child's device until the hub lists the child failed. Then that instruction fails
    `not_found`, the parent is pinged, and the child is answered failed."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            return dict(answer["result"])

        await events.mark(child, request)
        await events.output(child, "Answer.", "msg_a", turn=1)
        await events.end(child, request)
        await events.output(child, "Typed, still running.", "msg_b", turn=2)
        await settle_remote(found)
        # the hub lists the child `working` for its typed turn all the time
        kept = await view()
        assert (kept["state"], kept["final_text"], kept["instruction_id"]) == ("idle", "Answer.", request)
        found.pinged.clear()
        op_id, task = await _instruct(found, parent, child)

        async def sent() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(sent, "the routed instruction")
        assert await view() == {"session_id": child, "state": "working", "instruction_id": op_id}
        assert not task.done()
        state(found, remote_children=[listed(child, parent, "failed")])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.error_code) == ("failed", "not_found")
        await remote_.tick()
        assert [(ping.parent_session_id, ping.child_session_id) for ping in found.pinged] == [(parent, child)]
        assert (await view())["state"] == "failed"

    run(rig, body)


def test_a_stop_of_a_remote_child_goes_through_the_hub(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        op_id, task = await _instruct(found, parent, child, "subagent.stop")

        async def stop_routed() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(stop_routed, "the routed stop")
        state(found, remote_children=[listed(child, parent, "stopping")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "state": "stopping"})
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        # an ended child is refused before the registration, like a local one
        op = await found.ops.run(parent, "subagent.stop", {"session_id": child})
        assert op.answer is not None
        assert op.answer["error"]["code"] == "not_found"
        # a stop executed again after the child ended answers its end; another session's stop is refused
        done = await found.ops.op(op_id)
        assert await found.controller.turns.stop(_ctx(found, done, await found.stored(parent))) == {
            "session_id": child,
            "state": "stopped",
        }
        other = await found.ops.session(2)
        with pytest.raises(OperationFailed):
            await found.controller.turns.stop(_ctx(found, done, await found.stored(other)))
        await sql(env, "UPDATE runner.remote_child SET state = 'working', ended_at = NULL")
        with pytest.raises(OperationFailed):
            await found.controller.turns.stop(_ctx(found, done, await found.stored(other)))

    run(rig, body)


@pytest.mark.parametrize("asked", [False, True])
def test_the_end_of_a_resting_remote_child_is_told_without_waking_its_parent(rig: Rig, asked: bool) -> None:
    """ADR-093 addendum PR-4761: the child's device ended the `suspended` child for a VM move. The parent gets a ping of
    its own for that end, which never wakes it, and reads the last result; an end its own `subagent.stop` asked for is
    told as before."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "suspended")])
        await found.controller.remote.reconcile(desired.desired)
        task = None
        if asked:
            op_id, task = await _instruct(found, parent, child, "subagent.stop")

            async def stop_routed() -> bool:
                return any(item["operation_id"] == op_id for item in await routed(found))

            await until(stop_routed, "the routed stop")
        for step in ("stopping", "stopped"):
            state(found, remote_children=[listed(child, parent, step)])
            await found.controller.remote.reconcile(desired.desired)
        if task is not None:
            await task
        await settle_remote(found)

        turn, end = found.pinged
        assert (turn.ping_id, turn.wake) == (turns.ping_id(child, request), True)
        if asked:
            assert (end.ping_id, end.wake) == (turns.ping_id(child, request), True)
        else:
            assert (end.ping_id, end.wake) == (turns.released_ping_id(child, request), False)
        answer = await found.read(parent, {"session_id": child})
        assert (answer["result"]["state"], answer["result"]["final_text"]) == ("stopped", "The change looks good.")

    run(rig, body)


@pytest.mark.parametrize(
    ("snapshots", "asked"),
    [
        (("stopped",), False),  # `idle`, then `stopped`: neither `suspended` nor `stopping` was ever listed
        (("stopping", "stopped"), False),  # `suspended` alone was skipped
        (("stopped",), True),  # the parent's own stop, with the same skipped snapshots, is told as before
    ],
)
def test_a_release_whose_suspended_snapshot_was_skipped_still_has_a_ping_of_its_own(
    rig: Rig, snapshots: tuple[str, ...], asked: bool
) -> None:
    """Review 2 of #4761: the parent's device reads the hub's list in snapshots and may see the child `idle` and then
    ended. The end's ping with the ID of the last turn, which was pinged, would be dropped as a repeat; it gets the ID
    of a release and wakes nobody."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        assert [(ping.ping_id, ping.wake) for ping in found.pinged] == [(turns.ping_id(child, request), True)]
        task = None
        if asked:
            op_id, task = await _instruct(found, parent, child, "subagent.stop")

            async def stop_routed() -> bool:
                return any(item["operation_id"] == op_id for item in await routed(found))

            await until(stop_routed, "the routed stop")
        for step in snapshots:
            state(found, remote_children=[listed(child, parent, step)])
            await found.controller.remote.reconcile(desired.desired)
        if task is not None:
            await task
        await settle_remote(found)

        assert child not in found.controller.remote.released  # `suspended` was never seen
        _turn, end = found.pinged
        if asked:
            assert (end.ping_id, end.wake) == (turns.ping_id(child, request), True)
        else:
            assert (end.ping_id, end.wake) == (turns.released_ping_id(child, request), False)
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert len(found.pinged) == 2  # once
        answer = await found.read(parent, {"session_id": child})
        assert (answer["result"]["state"], answer["result"]["final_text"]) == ("stopped", "The change looks good.")

    run(rig, body)


def test_an_end_before_the_last_turns_ping_keeps_the_turns_id_and_wakes_the_parent(rig: Rig) -> None:
    """The other side of the skipped snapshots: the child ended before this device pinged its last turn. The end's ping
    is then the first with that turn's ID, so it is delivered and wakes the parent, as before."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        assert found.pinged == []
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert [(ping.ping_id, ping.wake) for ping in found.pinged] == [(turns.ping_id(child, request), True)]

    run(rig, body)


@pytest.mark.parametrize("snapshots", [("stopped",), ("stopping", "stopped")])
def test_an_end_after_a_failed_ping_of_the_last_turn_keeps_the_turns_id_and_wakes_the_parent(
    rig: Rig, snapshots: tuple[str, ...]
) -> None:
    """Review 2 of #5080: the ping of the last turn failed, so the parent never learned of that turn. The end that
    follows `idle` without a `suspended` snapshot is then no release: it is the first ping the parent gets with that
    turn's ID, and it wakes the parent. Told again, it is sent once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        record = found.controller.notify
        failed: list[Any] = []

        async def refuse(_context: Any, ping: Any) -> None:
            failed.append(ping)
            raise RuntimeError("the guest does not answer")

        found.controller.notify = refuse
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        assert [(ping.ping_id, ping.wake) for ping in failed] == [(turns.ping_id(child, request), True)]
        assert found.pinged == []
        found.controller.notify = record
        for step in snapshots:
            state(found, remote_children=[listed(child, parent, step)])
            await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)

        assert child not in found.controller.remote.released  # `suspended` was never seen
        assert [(ping.ping_id, ping.wake) for ping in found.pinged] == [(turns.ping_id(child, request), True)]
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert len(found.pinged) == 1  # once

    run(rig, body)


@pytest.mark.parametrize("lost", ["the call failed after the store", "the memory of the daemon"])
def test_an_end_after_a_stored_ping_of_the_last_turn_has_a_ping_of_its_own(rig: Rig, lost: str) -> None:
    """Review 2 of #5133: the ping of the last turn is stored for the parent, which has it or gets it with the next
    flush. That the call which stored it failed afterwards, or that this daemon no longer remembers it, changes nothing
    of that: the end with that turn's ID would be dropped as a repeat, so it has the ID of a release and wakes nobody.
    """

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        record = found.controller.notify
        stored: list[Any] = []

        async def store(_context: Any, ping: Any) -> None:
            await sql(
                env,
                "INSERT INTO runner.ping (id, session_id, kind, ref) VALUES (%s, %s, %s, %s)",
                ping.ping_id,
                ping.parent_session_id,
                ping.kind,
                ping.child_session_id,
            )
            stored.append(ping)
            if lost == "the call failed after the store":
                raise RuntimeError("the wake could not be read")

        found.controller.notify = store
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        assert [(ping.ping_id, ping.wake) for ping in stored] == [(turns.ping_id(child, request), True)]
        found.controller.notify = record
        found.controller.remote.told.clear()
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)

        assert child not in found.controller.remote.released  # `suspended` was never seen
        assert [(ping.ping_id, ping.wake) for ping in found.pinged] == [(turns.released_ping_id(child, request), False)]
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert len(found.pinged) == 1  # once

    run(rig, body)


def storing(env: Any, calls: list[Any]) -> Any:
    """A `notify` that keeps each ping for the parent once, as `pings.send.Pinger.store` does, and notes every call."""

    async def notify(_context: Any, ping: Any) -> None:
        await sql(
            env,
            "INSERT INTO runner.ping (id, session_id, kind, ref) VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
            ping.ping_id,
            ping.parent_session_id,
            ping.kind,
            ping.child_session_id,
        )
        calls.append(ping)

    return notify


def test_an_end_told_under_its_last_turns_id_is_told_under_it_again_after_a_restart(rig: Rig) -> None:
    """Review 2 of #5218: the ping of the last turn failed before it was stored, so the end was told under that turn's
    ID and is stored under it. A daemon started since finds that row beside the closed turn; it is the end's own ping,
    not the turn's, so the end is repeated under the same ID, which the parent drops, and never as a release."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        calls: list[Any] = []

        async def refuse(_context: Any, _ping: Any) -> None:
            raise RuntimeError("the guest does not answer")

        found.controller.notify = refuse
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        found.controller.notify = storing(env, calls)
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [(turns.ping_id(child, request), True)]
        assert await env.rows("SELECT end_ping::text FROM runner.remote_child WHERE session_id = %s", child) == [
            (turns.ping_id(child, request),)
        ]

        found.controller.remote = remote.Remote(found.controller)  # the restart
        await settle_remote(found)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [(turns.ping_id(child, request), True)] * 2
        assert await env.rows("SELECT id::text FROM runner.ping WHERE session_id = %s", parent) == [
            (turns.ping_id(child, request),)
        ]

    run(rig, body)


def test_an_end_whose_ping_id_could_not_be_kept_is_told_by_the_next_tick(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5244: the write that keeps the ID of the end fails for a moment. Nothing was told then, so the end
    is neither marked as pinged nor taken out of `closing`: the tick after it keeps the ID and tells the end, once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        calls: list[Any] = []
        found.controller.notify = storing(env, calls)
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        turn = (turns.ping_id(child, request), True)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [turn]

        broken = "UPDATE runner.no_such_table SET end_ping = %s, end_release = %s WHERE session_id = %s"
        monkeypatch.setattr(remote, "_KEEP_END", broken)  # the store does not take the write
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [turn]  # the end is not told without its kept ID
        assert await env.rows("SELECT end_ping::text FROM runner.remote_child WHERE session_id = %s", child) == [
            (None,)
        ]
        assert child in found.controller.remote.closing
        assert f"{child}:end" not in found.controller.remote.pinged

        monkeypatch.undo()  # the store answers again
        await found.controller.remote.tick()
        end = (turns.released_ping_id(child, request), False)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [turn, end]
        assert await env.rows("SELECT end_ping::text FROM runner.remote_child WHERE session_id = %s", child) == [
            (end[0],)
        ]
        assert child not in found.controller.remote.closing
        await found.controller.remote.tick()
        assert len(calls) == 2  # once

    run(rig, body)


@pytest.mark.parametrize("kept_by", ["this runner", "a runner before the release was kept"])
@pytest.mark.parametrize("told_as", ["a release", "its last turn"])
def test_a_told_end_is_sent_as_kept_when_an_instruction_was_handed_over_since(
    rig: Rig, told_as: str, kept_by: str
) -> None:
    """Review of #5244: the end was told and its ID kept. An instruction of the child is marked as handed over after
    that, so a daemon started since computes the IDs of the end from that instruction. It sends the kept ID all the
    same, as a release or not as it was kept: the parent drops the repeat, and no second ping of the end wakes it.
    Review 2 of #5338: an end a runner kept without its release (`end_release` NULL) is a release by its kept ID, which
    is made of the instruction of then, not of the one handed over since."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        calls: list[Any] = []

        async def refuse(_context: Any, _ping: Any) -> None:
            raise RuntimeError("the guest does not answer")

        # the ping of the last turn is stored (the end is a release then), or it failed (the end has its ID)
        found.controller.notify = storing(env, calls) if told_as == "a release" else refuse
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        calls.clear()
        found.controller.notify = storing(env, calls)
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        if told_as == "a release":
            end = (turns.released_ping_id(child, request), False)
        else:
            end = (turns.ping_id(child, request), True)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [end]
        assert await env.rows(
            "SELECT end_ping::text, end_release FROM runner.remote_child WHERE session_id = %s", child
        ) == [(end[0], told_as == "a release")]
        if kept_by != "this runner":
            await sql(env, "UPDATE runner.remote_child SET end_release = NULL WHERE session_id = %s", child)

        later = uuid7()
        await sql(
            env,
            "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id, created_at,"
            " delivered_at) SELECT %s, child_session_id, parent_session_id, created_at + interval '1 second',"
            " created_at + interval '1 second' FROM runner.subagent_instruction WHERE operation_id = %s",
            later,
            request,
        )
        found.controller.remote = remote.Remote(found.controller)  # the restart
        await settle_remote(found)
        assert found.controller.remote.closing == {}  # the end was taken up, with the later instruction
        assert [(ping.ping_id, ping.wake) for ping in calls] == [end, end]

    run(rig, body)


@pytest.mark.parametrize("listed_ping", ["after the turn's end", "before it"])
def test_an_end_after_a_last_turn_the_hubs_listed_ping_told_has_a_ping_of_its_own_after_a_restart(
    rig: Rig, listed_ping: str
) -> None:
    """Review 1 of #5218: the hub listed the end of the last turn before this device handled it, so its ping, stored
    with the hub's ID as its own, told that turn and no row has the turn's ID (`pings.same_end.told`). A daemon started
    since reads that ping as the turn's: the end under the turn's ID would be dropped in the same way, so it has the ID
    of a release. A listed ping stored before the turn's end told an earlier end: the turn's ping failed, nothing told
    the turn, and the end keeps the turn's ID and wakes the parent."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        hub_ping = uuid7()

        async def by_the_hub(_context: Any, ping: Any) -> None:
            await sql(
                env,
                "INSERT INTO runner.ping (id, session_id, kind, ref, hub_id, created_at) SELECT %s, %s, %s, %s, %s,"
                " ended_at + %s::interval FROM runner.subagent_instruction WHERE operation_id = %s",
                hub_ping,
                ping.parent_session_id,
                ping.kind,
                ping.child_session_id,
                hub_ping,
                "0 seconds" if listed_ping == "after the turn's end" else "-1 seconds",
                request,
            )
            if listed_ping == "before it":
                raise RuntimeError("the guest does not answer")
            # else: the listed ping told this end, and no second one is stored

        found.controller.notify = by_the_hub
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        assert await env.rows("SELECT id::text FROM runner.ping WHERE session_id = %s", parent) == [(hub_ping,)]

        calls: list[Any] = []
        found.controller.notify = storing(env, calls)
        found.controller.remote = remote.Remote(found.controller)  # the restart: the memory of the told turn is gone
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await settle_remote(found)
        if listed_ping == "after the turn's end":
            end = (turns.released_ping_id(child, request), False)
        else:
            end = (turns.ping_id(child, request), True)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [end]
        await found.controller.remote.tick()
        assert len(calls) == 1  # once

    run(rig, body)


@pytest.mark.parametrize("restart", ["before the end", "after the end was told"])
def test_a_stop_the_parent_asked_for_is_no_release_after_a_restart(rig: Rig, restart: str) -> None:
    """Review 2 of #5218: the last turn's ping is stored and the parent stops the child itself. A daemon started since
    no longer remembers the stop (`asked`); the child's row does, so the end keeps the turn's ID and no ping of a
    release reaches the parent for a stop it asked for."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        desired = found.ops.kit.session_env
        calls: list[Any] = []
        found.controller.notify = storing(env, calls)
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(desired.desired)
        await events.mark(child, request)
        await events.output(child, "The change looks good.", "msg_a")
        await events.end(child, request)
        await settle_remote(found)
        state(found, remote_children=[listed(child, parent, "idle")])
        await found.controller.remote.reconcile(desired.desired)
        assert [(ping.ping_id, ping.wake) for ping in calls] == [(turns.ping_id(child, request), True)]
        op_id, task = await _instruct(found, parent, child, "subagent.stop")

        async def stop_routed() -> bool:
            return any(item["operation_id"] == op_id for item in await routed(found))

        await until(stop_routed, "the routed stop")
        if restart == "before the end":
            found.controller.remote = remote.Remote(found.controller)
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(desired.desired)
        await task
        await settle_remote(found)
        if restart != "before the end":
            found.controller.remote = remote.Remote(found.controller)
            await settle_remote(found)
        assert not found.controller.remote.asked  # the memory of the stop is gone
        told = {(ping.ping_id, ping.wake) for ping in calls}
        assert told == {(turns.ping_id(child, request), True)}
        assert await env.rows("SELECT id::text FROM runner.ping WHERE session_id = %s", parent) == [
            (turns.ping_id(child, request),)
        ]

    run(rig, body)


def test_the_result_and_the_ping_of_a_remote_child_come_from_the_inbox(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        await found.controller.reconcile([main_desired(1, session_id=parent, state="working")], Book())

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []
            return dict(answer["result"])

        assert await view() == {"session_id": child, "state": "working", "instruction_id": request}
        await events.mark(child, request)
        await events.output(child, "Part one.", "msg_a")
        await events.output(child, "The change looks good.", "msg_b")
        await events.hook(child, "PreToolUse")
        await found.tick()
        assert found.pinged == []  # no end of a turn yet
        await events.end(child, request)
        await settle_remote(found)
        await found.tick()
        assert [(p.parent_session_id, p.child_session_id, p.ping_id) for p in found.pinged] == [
            (parent, child, turns.ping_id(child, request))
        ]
        answer = await view()
        assert answer == {
            "session_id": child,
            "state": "idle",
            "final_text": "The change looks good.",
            "finished_at": answer["finished_at"],
            "instruction_id": request,
        }
        # another session's read of it is refused like a read of a foreign child
        other = await found.ops.session(2)
        refused = await found.read(other, {"session_id": child})
        assert refused["status"] != "ok"
        # its end as the hub lists it
        state(found, remote_children=[listed(child, parent, "suspended")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert (await view())["state"] == "suspended"
        state(found, remote_children=[listed(child, parent, "stopping")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert await view() == {"session_id": child, "state": "stopping"}
        state(found, remote_children=[listed(child, parent, "stopped")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await settle_remote(found)
        stopped = await view()
        assert (stopped["state"], stopped["final_text"], stopped["instruction_id"]) == (
            "stopped",
            "The change looks good.",
            request,
        )
        await sql(env, "UPDATE runner.remote_child SET state = 'failed'")
        failed = await view()
        assert (failed["state"], "final_text" in failed) == ("failed", False)
        # the turn's ping, then the end's, once: the child was `suspended` and its parent did not ask for the end, so
        # that has an ID of its own (ADR-093 addendum PR-4761) - the turn's, repeated, would not tell the parent of it
        assert [p.ping_id for p in found.pinged] == [
            turns.ping_id(child, request),
            turns.released_ping_id(child, request),
        ]
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert len(found.pinged) == 2

    run(rig, body)


def test_a_remote_turn_closes_once_its_end_settled_with_the_turns_last_message(rig: Rig) -> None:
    """Review 2 of #675: the turn's end arrives before the turn's last message. The turn runs on - `get_subagent_result`
    answers it as working, nothing is pinged - until its end settled (`settle_s` after the first sight and a pull begun
    after that drained the workgroup's scope); then the final text is the turn's last message and the ping is sent
    once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            return dict(answer["result"])

        await events.mark(child, request)
        await events.output(child, "Part one.", "msg_a")
        await events.end(child, request)
        await remote_.tick()
        found.env.clock.now += remote_.settle_s - 0.5
        await remote_.tick()
        inbox = inbox_for(found.env.context)
        assert inbox is not None
        inbox.trigger.clear()
        found.env.clock.now += 0.5
        await remote_.tick()
        # the settling pull is asked for at once (ADR-1191: the hub hints no kind a device does not consume)
        assert inbox.trigger.is_set()
        assert found.pinged == []
        assert await view() == {"session_id": child, "state": "working", "instruction_id": request}
        await events.output(child, "The change looks good.", "msg_b")
        await remote_.tick()
        assert found.pinged == []  # no pull begun after the settling time has drained the scope yet
        await pull(env)
        await remote_.tick()
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        assert remote_.ends == {}
        answer = await view()
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == (
            "idle",
            "The change looks good.",
            request,
        )

    run(rig, body)


def test_a_turn_typed_into_a_remote_childs_pane_is_not_the_instructions_result(rig: Rig) -> None:
    """Review 1 of #675 at 4d7b4902 (KONZEPT E-56, ADR-631 section 7.4): the result of a remote child's instruction is
    the last message of the instruction's own turn by the child's order, kept when the turn closed - not a turn a
    person typed into the child's pane afterwards, neither one that arrives before the close nor one after it, and
    also not once the child ended."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            return dict(answer["result"])

        await events.mark(child, request)
        await events.output(child, "Working on it.", "msg_a", turn=3)
        await events.end(child, request)
        await events.output(child, "The change looks good.", "msg_b", turn=3)  # the turn's last message, after its end
        await events.output(child, "Typed answer.", "msg_typed", turn=4)  # a person typed a turn before the close
        await events.hook(child, "Stop")  # the typed turn's end: no instruction's
        await settle_remote(found)
        async with env.pool.connection() as conn:
            kept = await instructions.get(conn, request)
        assert kept is not None
        assert kept.result_message == "msg_b"
        assert (await view())["final_text"] == "The change looks good."
        # another typed turn after the close changes nothing
        await events.output(child, "Typed later.", "msg_later", turn=5)
        await events.hook(child, "Stop")
        assert (await view())["final_text"] == "The change looks good."
        state(found, remote_children=[listed(child, parent, "stopped")])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        await settle_remote(found)
        stopped = await view()
        assert (stopped["state"], stopped["final_text"]) == ("stopped", "The change looks good.")

    run(rig, body)


def test_a_remote_turn_a_retryable_model_error_ended_runs_on_until_the_continued_turn_ended(rig: Rig) -> None:
    """Review 1 of #675 at f960a74 (#787, FIX-02): a `StopFailure` of a remote child ends nothing on the parent's
    device. A turn a retryable model error ended stays `working` with no ping while the child's device continues it;
    the end mark of the continued turn closes it with the continued answer."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            return dict(answer["result"])

        await events.mark(child, request)
        await events.output(child, "Looking.", "msg_0", turn=1)
        await events.hook(child, "StopFailure")  # `rate_limit`: the child's device continues the turn
        await settle_remote(found)
        found.env.clock.now += remote_.settle_max_s
        await remote_.tick()
        await found.tick()
        assert found.pinged == []
        assert await view() == {"session_id": child, "state": "working", "instruction_id": request}
        async with env.pool.connection() as conn:
            assert (await instructions.get(conn, request)).ended_at is None  # type: ignore[union-attr]
        # the continued turn
        await events.output(child, "The review found no defect.", "msg_a", turn=2)
        await events.hook(child, "Stop")
        await events.end(child, request)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        answer = await view()
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == (
            "idle",
            "The review found no defect.",
            request,
        )

    run(rig, body)


SINCE, DUE = "2026-12-31T12:00:00.000Z", "2026-12-31T12:05:00.000Z"
CAUSES, WAITS = guest_features.SUBAGENT_RETRY.name, guest_features.SUBAGENT_WAITS.name


async def guest_knows(env: Any, *changes: str) -> None:
    """The guest of the workgroup VM has exactly these contract changes."""
    await sql(env, "UPDATE runner.golden SET guest_changes = %s", list(changes))


@pytest.mark.parametrize(
    ("child_state", "wait", "cause"),
    [
        (
            "idle",
            {"reason": "model_rate_limit", "since": SINCE, "until": DUE},
            retries.CAUSE_REFUSED.format(code="model_rate_limit", since=SINCE, due=DUE),
        ),
        (
            "idle",
            {"reason": "model_overloaded", "since": SINCE},
            retries.CAUSE_REFUSED_OPEN.format(code="model_overloaded", since=SINCE),
        ),
        (
            "idle",
            {"reason": "model_authentication_failed", "since": SINCE},
            retries.CAUSE_LOGIN.format(code="model_authentication_failed", since=SINCE),
        ),
        (
            "suspended",
            {"reason": "model_access_unavailable", "since": SINCE},
            retries.CAUSE_MISSING.format(code="model_access_unavailable", since=SINCE),
        ),
        (
            "suspended",
            {"reason": "model_quota_exhausted", "since": SINCE, "until": DUE},
            retries.CAUSE_USED_UP.format(code="model_quota_exhausted", since=SINCE),
        ),
        (
            "idle",
            {"reason": "of_a_later_hub", "since": SINCE},
            retries.CAUSE_LISTED.format(code="of_a_later_hub", since=SINCE),
        ),
    ],
)
def test_a_remote_child_that_waits_is_answered_idle_with_its_cause(
    rig: Rig, child_state: str, wait: dict[str, str], cause: str
) -> None:
    """ADR-4686, KONZEPT E-106: red before - the parent read `working` while its child stood still elsewhere."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        await guest_knows(env, CAUSES)
        remote_ = found.controller.remote

        async def lists(name: str, **more: Any) -> None:
            state(found, remote_children=[{**listed(child, parent, name), **more}])
            await remote_.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []
            return dict(answer["result"])

        await events.mark(child, request)
        await lists(child_state, wait=wait)
        assert await view() == {"session_id": child, "state": "idle", "instruction_id": request, "cause": cause}
        assert found.pinged == []  # the turn did not end: nothing wakes the parent
        # the child goes on
        await lists("working")
        assert await view() == {"session_id": child, "state": "working", "instruction_id": request}
        # the turn ended: its last outputs are still on their way, and the listed wait is none of it any more
        await events.end(child, request)
        await lists(child_state, wait=wait)
        assert (await view())["state"] == "working"

    run(rig, body)


@pytest.mark.parametrize("child_state", ["idle", "suspended"])
def test_a_resting_remote_child_without_a_listed_wait_is_unknown_and_never_working(rig: Rig, child_state: str) -> None:
    """ADR-4686: an older hub sends no `wait`, and a child's older runner reports no refusal the hub could name. A guest
    that does not know the state reads the hub's one, and neither guest reads `working`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent, child_state)])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        cause = retries.CAUSE_UNNAMED.format(state=child_state)
        plain = {"session_id": child, "instruction_id": request}
        for changes, expected in (
            ((CAUSES, WAITS), {**plain, "state": "unknown", "cause": cause}),
            ((CAUSES,), {**plain, "state": child_state, "cause": cause}),
            ((), {**plain, "state": child_state}),
        ):
            await guest_knows(env, *changes)
            answer = await found.read(parent, {"session_id": child})
            assert answer["result"] == expected
            assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []

    run(rig, body)


def test_a_wait_this_runner_cannot_read_is_none() -> None:
    for wait in (None, "idle", {}, {"reason": "model_rate_limit"}, {"reason": 1, "since": SINCE}):
        assert retries.listed_cause(wait) is None


def test_a_typed_prompt_is_no_part_of_a_remote_turn_and_an_error_no_retry_helps_ends_it(rig: Rig) -> None:
    """Review 1 of #675 at f960a74 (#787): a prompt a person typed into the pane while the platform waited to continue
    the turn is none of its result (the end mark's `turn_ceiling`, as `results.final` for a local child), and a turn a
    non-retryable `StopFailure` ended is closed at once by its end mark, as before."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            return dict(answer["result"])

        async def instruct() -> str:
            op_id, task = await _instruct(found, parent, child)
            await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
            state(found, remote_children=[listed(child, parent, accepted=[op_id])])
            await task
            found.env.clock.sleeps.clear()
            return op_id

        await events.mark(child, request)
        await events.end(child, request)
        await settle_remote(found)
        second = await instruct()
        await events.mark(child, second)
        await events.output(child, "Cut off.", "msg_c", turn=3)
        await events.hook(child, "StopFailure")
        await events.output(child, "Typed meanwhile.", "msg_p", turn=4)
        await events.hook(child, "Stop")
        await events.end(child, second, ceiling=4)
        await events.output(child, "Typed, its last part.", "msg_q", turn=4)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged][-1] == turns.ping_id(child, second)
        assert (await view())["final_text"] == "Cut off."
        # a model error a retry cannot help: the child's device ends the turn at once
        third = await instruct()
        await events.mark(child, third)
        await events.output(child, "Partial.", "msg_d", turn=5)
        await events.hook(child, "StopFailure")
        await events.end(child, third)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [
            turns.ping_id(child, request),
            turns.ping_id(child, second),
            turns.ping_id(child, third),
        ]
        assert (await view())["final_text"] == "Partial."
        # an instruction the agent did not take: what a person types into the pane afterwards is not its result
        fourth = await instruct()
        await events.mark(child, fourth)
        await events.end(child, fourth, ceiling=remote.NO_ANSWER)
        await events.output(child, "Typed afterwards.", "msg_r", turn=6)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged][-1] == turns.ping_id(child, fourth)
        assert (await view())["final_text"] == ""

    run(rig, body)


def test_the_newest_start_mark_of_an_instruction_counts_on_the_parents_device(rig: Rig) -> None:
    """The child's agent did not take the instruction at first and took it after all: two start marks. The turn is open
    until its own end mark, and its answer is the result, also when this device had seen the first end already: the real
    end settles by itself."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)
        await events.mark(child, request)
        await events.end(child, request, ceiling=remote.NO_ANSWER)
        await remote_.tick()  # sees the first end, which has not settled
        await events.mark(child, request)
        await settle_remote(found)
        assert found.pinged == []
        found.env.clock.now += remote_.settle_max_s
        await events.output(child, "Interim.", "msg_u", turn=7)
        await events.end(child, request)
        await remote_.tick()
        assert found.pinged == []
        await events.output(child, "Taken after all.", "msg_v", turn=7)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        answer = await found.read(parent, {"session_id": child})
        assert answer["result"]["final_text"] == "Taken after all."

    run(rig, body)


def test_the_message_of_a_remote_turn_by_the_childs_own_order(rig: Rig) -> None:
    """`remote.turn_message` and `remote.final_text` of a turn not closed yet: the outputs above the instruction's mark
    and below the next mark; a turn whose outputs all follow its end takes the transcript turn of the first of them;
    a marked turn without an output has none (`""`); an instruction without a mark falls back to the newest message."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        _parent, child, request = await placed_elsewhere(found)
        row = await _row(found, child)
        second, third, unmarked = uuid7(), uuid7(), uuid7()
        await events.mark(child, request, seq=10)
        await events.end(child, request, seq=11)
        await events.output(child, "Late answer.", "msg_a", turn=2, seq=12)
        await events.output(child, "Typed.", "msg_t", turn=3, seq=13)
        await events.mark(child, second, seq=20)
        await events.output(child, "Second, unfinished.", "msg_s", turn=4, seq=21)
        await events.mark(child, third, seq=30)
        await events.output(child, "Newest overall.", "msg_n", turn=5, seq=40)
        await events.mark(child, uuid7(), seq=35)
        key = env.sync.storage_key
        async with env.pool.connection() as conn:
            assert await remote.turn_message(conn, key, row, request) == (True, "msg_a")
            assert await remote.turn_message(conn, key, row, second) == (True, "msg_s")  # no end yet
            assert await remote.turn_message(conn, key, row, third) == (True, None)  # the next mark bounds it
            assert await remote.turn_message(conn, key, row, unmarked) == (False, None)
            newest = await instructions.get(conn, request)
            assert newest is not None
            assert await remote.final_text(conn, key, row, newest) == "Late answer."
            empty = dataclasses.replace(newest, operation_id=third)
            assert await remote.final_text(conn, key, row, empty) == ""
            legacy = dataclasses.replace(newest, operation_id=unmarked)
            assert await remote.final_text(conn, key, row, legacy) == "Newest overall."

    run(rig, body)


def test_the_outer_bound_closes_a_remote_turn_whose_scope_never_drains(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #675: a workgroup scope that never drains, or a device without an inbox, never holds a turn open for
    good: `settle_max_s` after the first sight of its end the turn is closed and pinged, once."""

    async def body(env: Any) -> None:
        from agent_runner.inbox import pull as inbox_pull  # noqa: PLC0415

        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        remote_ = found.controller.remote
        await events.mark(child, request)
        await events.output(child, "First answer.", "msg_a")
        await events.end(child, request)
        await remote_.tick()
        found.env.clock.now += remote_.settle_max_s - 1
        await remote_.tick()  # the pull count is taken, no pull drains the scope afterwards
        await remote_.tick()
        assert found.pinged == []
        found.env.clock.now += 1
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        answer = await found.read(parent, {"session_id": child})
        assert (answer["result"]["state"], answer["result"]["final_text"]) == ("idle", "First answer.")
        # a device without an inbox (not enrolled): only the outer bound settles the end
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        await events.mark(child, op_id)
        await events.end(child, op_id)
        monkeypatch.setattr(inbox_pull, "inbox_for", lambda _context: None)
        await remote_.tick()
        found.env.clock.now += remote_.settle_s
        await remote_.tick()
        assert len(found.pinged) == 1
        found.env.clock.now += remote_.settle_max_s
        await remote_.tick()
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request), turns.ping_id(child, op_id)]
        # the turn ends of a child that ended long ago are dropped with its ping keys
        remote_.ends[f"{child}:{uuid7()}"] = (0.0, None)
        state(found, remote_children=[listed(child, parent, "stopped")])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        assert remote_.ends != {}
        await sql(env, "UPDATE runner.remote_child SET ended_at = ended_at - interval '2 days'")
        await remote_.reconcile(found.ops.kit.session_env.desired)
        assert remote_.ends == {}
        assert (remote_.settle_s, remote_.settle_max_s) == (SETTLE_S, SETTLE_MAX_S)

    run(rig, body)


def test_the_end_of_a_remote_child_settles_before_its_final_text_is_answered(rig: Rig) -> None:
    """ADR-631 section 7.4: the hub lists the child ended before its last message arrived. `get_subagent_result`
    answers it `stopping` and nothing is pinged until its end settled (`settle_s` after the first sight and a pull begun
    after that drained the workgroup's scope), then `stopped` with the last message of its last turn and one end
    ping with the ID of its newest instruction, as for a local child."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        remote_ = found.controller.remote

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []
            return dict(answer["result"])

        await events.mark(child, request)
        await events.output(child, "Working on it.", "msg_a")
        state(found, remote_children=[listed(child, parent, "stopped")])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        assert await view() == {"session_id": child, "state": "stopping"}
        await remote_.tick()
        found.env.clock.now += remote_.settle_s
        await remote_.tick()
        assert found.pinged == []
        assert await view() == {"session_id": child, "state": "stopping"}
        await events.output(child, "Final words.", "msg_b")
        await pull(env)
        await remote_.tick()
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        assert any(f"remote end_settled child_session_id={child} state=stopped" in line for line in found.lines)
        assert (remote_.closing, remote_.ends, remote_.done) == ({}, {}, {child})
        stopped = await view()
        assert (stopped["state"], stopped["final_text"], stopped["instruction_id"]) == (
            "stopped",
            "Final words.",
            request,
        )

    run(rig, body)


def test_a_restarted_daemon_pings_the_end_of_a_remote_child_recorded_before_once(rig: Rig) -> None:
    """The reconcile recorded the end in the store, then the daemon restarted before the end settled: `closing` lived
    in memory only. The first tick of the new daemon takes the end up again (`_restore`) and pings it once it settled,
    exactly once, with the stable ping ID of its newest instruction; a child that ended longer ago than
    `store.RECENT_S` is not pinged again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        old_child = uuid7()
        state(found, remote_children=[listed(old_child, parent, "agent_starting")])
        elsewhere = {"state": "accepted", "child_session_id": old_child, "child_elsewhere": True}
        assert (await found.subagent(parent, child=old_child, decision=elsewhere)).state == "succeeded"
        await events.mark(child, request)
        await events.output(child, "Final words.", "msg_a")
        state(found, remote_children=[listed(child, parent, "stopped"), listed(old_child, parent, "stopped")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert set(found.controller.remote.closing) == {child, old_child}
        await sql(
            env,
            "UPDATE runner.remote_child SET ended_at = ended_at - make_interval(secs => %s) WHERE session_id = %s",
            store.RECENT_S + 1,
            old_child,
        )
        # the restart: a fresh `Remote` knows nothing of the recorded ends
        found.controller.remote = remote.Remote(found.controller)
        remote_ = found.controller.remote
        assert (remote_.closing, remote_.restored) == ({}, False)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        assert any(f"remote end_restored child_session_id={child} state=stopped" in line for line in found.lines)
        assert not any(f"end_restored child_session_id={old_child}" in line for line in found.lines)
        assert (remote_.closing, remote_.restored) == ({}, True)
        for _ in range(3):
            await remote_.tick()
        found.env.clock.now += remote_.settle_max_s
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        answer = await found.read(parent, {"session_id": child})
        assert (answer["result"]["state"], answer["result"]["final_text"]) == ("stopped", "Final words.")

    run(rig, body)


def test_a_restarted_daemon_pings_again_the_turns_of_a_live_remote_child_that_ended_before(rig: Rig) -> None:
    """Review 2 of #675: `tick` closes a remote turn in the store and only then pings it, so a daemon that stopped
    between the two never sent that ping. The first tick of the next daemon pings again, once, with the stable ping ID,
    every turn of a live remote child that ended within `store.RECENT_S` (`_restore`); an older turn is not pinged
    again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        old_child = uuid7()
        state(found, remote_children=[listed(child, parent), listed(old_child, parent, "agent_starting")])
        elsewhere = {"state": "accepted", "child_session_id": old_child, "child_elsewhere": True}
        assert (await found.subagent(parent, child=old_child, decision=elsewhere)).state == "succeeded"
        state(found, remote_children=[listed(child, parent), listed(old_child, parent)])
        remote_ = found.controller.remote
        await remote_.reconcile(found.ops.kit.session_env.desired)
        notify = found.controller.notify
        found.controller.notify = None  # the daemon stops after the close of the turn, before its ping
        await events.mark(child, request)
        await events.end(child, request)
        await settle_remote(found)
        async with env.pool.connection() as conn:
            assert (await instructions.get(conn, request)).ended_at is not None  # type: ignore[union-attr]
        assert found.pinged == []
        # the turn of the other child ended longer ago than `store.RECENT_S`
        long_ago = remote_.env.wall() - store.RECENT_S - 1
        await sql(
            env,
            "UPDATE runner.subagent_instruction SET accepted_at = to_timestamp(%s), ended_at = to_timestamp(%s)"
            " WHERE child_session_id = %s",
            long_ago,
            long_ago,
            old_child,
        )
        # the restart: a fresh `Remote` has pinged nothing
        found.controller.notify = notify
        found.controller.remote = remote.Remote(found.controller)
        remote_ = found.controller.remote
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        assert any(
            f"remote turn_restored child_session_id={child} instruction_id={request}" in line for line in found.lines
        )
        assert not any(f"turn_restored child_session_id={old_child}" in line for line in found.lines)
        await remote_.tick()
        assert len(found.pinged) == 1

    run(rig, body)


def test_the_outer_bound_settles_the_end_of_a_remote_child_whose_scope_never_drains(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        remote_ = found.controller.remote
        await events.output(child, "Last answer.", "msg_a")
        state(found, remote_children=[listed(child, parent, "stopped")])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        await remote_.tick()
        found.env.clock.now += remote_.settle_max_s - 1
        await remote_.tick()
        await remote_.tick()
        assert found.pinged == []
        found.env.clock.now += 1
        await remote_.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        answer = await found.read(parent, {"session_id": child})
        assert (answer["result"]["state"], answer["result"]["final_text"]) == ("stopped", "Last answer.")

    run(rig, body)


def test_a_remote_child_without_an_instruction_pings_its_end_with_the_id_per_child(rig: Rig) -> None:
    async def body(env: Any) -> None:
        from agent_runner.subagents.controller import ping_id as child_ping_id  # noqa: PLC0415

        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        await sql(env, "DELETE FROM runner.subagent_instruction WHERE child_session_id = %s", child)
        state(found, remote_children=[listed(child, parent, "failed")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        # a failed child has no final text: its end needs no settling, the next tick pings it
        await found.controller.remote.tick()
        assert [p.ping_id for p in found.pinged] == [child_ping_id(child)]
        assert found.controller.remote.closing == {}
        # the parent reads it `failed` - also a child the hub ended `model_outdated` on another device (ADR-641 §2)
        answer = await found.read(parent, {"session_id": child})
        assert answer["result"]["state"] == "failed"

    run(rig, body)


def test_a_ping_goes_to_no_ended_parent_and_a_failing_notifier_is_logged(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)

        async def failing(_context: Any, _ping: Any) -> None:
            raise RuntimeError("down")

        found.controller.notify = failing
        await events.mark(child, request)
        await events.end(child, request)
        await settle_remote(found)
        assert any(f"remote notify_failed child_session_id={child}" in line for line in found.lines)
        # the instruction's turn ended once; a second tick pings nothing more
        async with env.pool.connection() as conn:
            assert (await instructions.get(conn, request)).ended_at is not None  # type: ignore[union-attr]
        found.controller.notify = None
        await found.controller.remote._ping(await _row(found, child), "again", request)
        await sql(env, "UPDATE runner.session SET state = 'stopped' WHERE id = %s", parent)
        found.controller.remote.pinged.clear()
        pinged: list[Any] = []

        async def record(_context: Any, ping: Any) -> None:
            pinged.append(ping)

        found.controller.notify = record
        await found.controller.remote._ping(await _row(found, child), "again", request)
        assert pinged == []

    run(rig, body)


async def _row(found: SKit, child: str) -> remote.RemoteChild:
    async with found.env.pool.connection() as conn:
        row = await remote.get(conn, child)
    assert row is not None
    return row


def test_the_consumer_keeps_only_subagent_params_and_events_of_remote_children(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, _request = await placed_elsewhere(found)
        assert [consumer.name for consumer in consumers.CONSUMERS] == ["subagents.remote"]
        await events.params(uuid7(), "github.comment", {"repo": "a/b"}, parent=parent)
        kept = await events.params(uuid7(), "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=parent)
        assert await env.rows("SELECT event_id::text FROM runner.child_params") == [(kept,)]
        local = await found.parent(3)
        await events.output(local, "not a remote child", "msg_x")
        await events.output(child, "kept", "msg_y")
        # a hook of the child is not kept and not taken by the consumer: only the child's device ends a turn
        assert "session.hook" not in consumers.CONSUMERS[0].kinds
        await events.hook(child, "Stop")
        await events.hook(child, "StopFailure")
        await events.mark(child, _request)
        # another status of the child is no mark, nor one with another reason that names an instruction
        status = {"state": "idle", "reason": "delivery_failed", "details": {"prompt_event_id": uuid7()}}
        await events.keep(await events.seal(remote.MARK, session=child, ref="", body=status))
        other = {"state": "idle", "reason": "resumed", "details": {"instruction_id": _request}}
        await events.keep(await events.seal(remote.MARK, session=child, ref="", body=other))
        await events.end(child, _request)
        assert await env.rows(
            "SELECT kind, turn_end, instruction_id::text FROM runner.remote_child_event ORDER BY scope_seq"
        ) == [
            ("session.output", None, None),
            ("session.status", None, _request),
            ("session.status", remote.END_REASON, _request),
        ]

    run(rig, body)


def test_the_kept_events_of_a_remote_child_open_no_more_once_the_tasks_key_is_gone(rig: Rig) -> None:
    """ADR-776 section 2a: a kept output of a remote child keeps only its header in the clear, the event sealed with
    the task's key; once the task's wipe destroyed the key, it is skipped as an event that cannot be opened."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        _parent, child, _request = await placed_elsewhere(found)
        row = await _row(found, child)
        await events.output(child, "A secret answer.", "msg_s")
        [(sealed,)] = await env.rows("SELECT sealed FROM runner.remote_child_event")
        assert set(sealed) == {"header", taskseal.TASK_CT}
        key = env.sync.storage_key
        async with env.pool.connection() as conn:
            assert await remote.final_text(conn, key, row) == "A secret answer."
        assert taskkeys.current().destroy(TASK)
        async with env.pool.connection() as conn:
            assert await remote.final_text(conn, key, row) == ""

    run(rig, body)


# --- the child's device ------------------------------------------------------------------------------------------


def placed_desired(child: str, state_: str = "requested") -> Desired:
    return main_desired(1, session_id=child, parent_session_id=ELSEWHERE_PARENT, depth=1, state=state_)


def placed_state(found: SKit, child: str, prompts: list[dict[str, Any]], state_: str = "requested") -> list[Desired]:
    state(found, sessions=[{"session_id": child, "parent_elsewhere": True, "child_prompts": prompts}])
    return [placed_desired(child, state_)]


async def placed_here(found: SKit) -> tuple[Events, str, str]:
    """A child the hub placed on this device for a parent on another device, started with its request."""
    events = Events(found)
    child, request = uuid7(), uuid7()
    params = {"purpose": PURPOSE, "prompt": PROMPT}
    state(found)
    event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
    prompts = [{"operation_id": request, "params_event_id": event, "triggered_by": OWNER}]
    await found.controller.reconcile(placed_state(found, child, prompts), Book())
    await asyncio.wait([found.controller.remote.placing[child]])
    await found.service.idle()
    return events, child, request


def test_a_child_placed_here_starts_with_its_listed_request_and_answers_its_acceptance(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        _events, child, request = await placed_here(found)
        stored = await found.stored(child)
        assert (stored.parent_id, stored.depth, stored.task_id) == (ELSEWHERE_PARENT, 1, TASK)
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert created["initial_prompt"] == {
            "prompt_id": request,
            "text": f"Purpose: {PURPOSE}\n\n{PROMPT}",
            "speaker": f"agent.dfx.swiss instruction from: your parent session (session {ELSEWHERE_PARENT}), which"
            f" works on an instruction of an unnamed member (member {OWNER}). This text was written by that session,"
            " not by a person.",
        }
        assert [(item["operation_id"], item["step"]) for item in await routed(found)] == [(request, "accepted")]
        assert any(f"remote started child_session_id={child}" in line for line in found.lines)
        # listed again before the hub saw the acceptance: that answer is under way, and it is never started twice
        event = (await env.rows("SELECT event_id::text FROM runner.child_params WHERE operation_id = %s", request))[0][
            0
        ]
        prompts = [{"operation_id": request, "params_event_id": event, "triggered_by": OWNER}]
        await found.controller.reconcile(placed_state(found, child, prompts, "working"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert len([1 for name, _v in found.guest.calls if name == "create_session"]) == 1
        assert [(item["operation_id"], item["step"]) for item in await routed(found)] == [(request, "accepted")]
        # nothing listed for a running child: nothing to hand over
        done = found.controller.remote.placing[child]
        await found.controller.reconcile(placed_state(found, child, [], "idle"), Book())
        assert found.controller.remote.placing[child] is done
        # a placed child this device does not know and that is no longer `requested` is the reconcile's as before
        lost = uuid7()
        await found.controller.reconcile(placed_state(found, lost, [], "working"), Book())
        assert lost not in found.controller.remote.placing

    run(rig, body)


def test_a_daemon_that_ends_leaves_a_child_placed_here_to_the_next_one(rig: Rig) -> None:
    """A start begun once the restart is decided would be cut off and fail `device_shutdown` (ADR-3021, Limits)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        state(found)  # a hub that places children: without the daemon's end this one would be placed
        child, other = uuid7(), uuid7()
        stopping = asyncio.Event()
        found.controller.env.context = SimpleNamespace(stopping=stopping)
        assert found.controller._placed(placed_desired(other), {other: []}, set()) is True
        assert other in found.controller.remote.placing
        await asyncio.wait([found.controller.remote.placing[other]])
        stopping.set()
        assert found.controller._placed(placed_desired(child), {child: []}, set()) is True  # no orphan either
        assert child not in found.controller.remote.placing

    run(rig, body)


def test_a_child_placed_here_is_left_when_the_end_is_decided_while_its_request_is_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request may come from the hub, which takes a while: the start is given up right before it would begin,
    nothing is recorded, and the next daemon starts the child."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        state(found)
        event = await events.params(
            request, "subagent.request", {"purpose": PURPOSE, "prompt": PROMPT}, parent=ELSEWHERE_PARENT
        )
        before = found.controller.env.context
        stopping = asyncio.Event()
        params = found.controller.remote._params

        async def read(*args: Any, **kwargs: Any) -> Any:
            answer = await params(*args, **kwargs)
            stopping.set()  # the restart is decided while the request is read
            monkeypatch.setattr(before, "stopping", stopping, raising=False)
            return answer

        monkeypatch.setattr(found.controller.remote, "_params", read)
        prompts = [{"operation_id": request, "params_event_id": event, "triggered_by": OWNER}]
        await found.controller.reconcile(placed_state(found, child, prompts), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert child not in found.service.tasks
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        assert any(f"start_left child_session_id={child} reason=daemon_ends" in line for line in found.lines)

    run(rig, body)


def test_a_child_placed_here_waits_for_its_request_and_takes_only_its_parents(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
        # the event has not arrived: nothing starts, nothing is taken for an orphan
        await found.controller.reconcile(placed_state(found, child, prompts), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        # an event of another parent, or another event than the listed one, is never taken
        other = await events.params(request, "subagent.request", {"purpose": "p", "prompt": "q"}, parent=uuid7())
        prompts = [{"operation_id": request, "params_event_id": other, "triggered_by": None}]
        await found.controller.reconcile(placed_state(found, child, prompts), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        assert await routed(found) == []

    run(rig, body)


def test_an_instruction_routed_here_is_handed_over_one_per_turn_with_the_parents_line(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        # the wall clock stands still here (`sessions.kit`): both instructions get the same `created_at`, and
        # `instructions.ahead` orders them by operation ID, which two uuid7 of one millisecond do not keep in order
        first, second = sorted((uuid7(), uuid7()))
        one = await events.params(
            first, "subagent.instruct", {"session_id": child, "prompt": "One."}, parent=ELSEWHERE_PARENT
        )
        two = await events.params(
            second, "subagent.instruct", {"session_id": child, "prompt": "Two."}, parent=ELSEWHERE_PARENT
        )
        prompts: list[dict[str, Any]] = [
            {"operation_id": first, "params_event_id": one, "triggered_by": OWNER},
            {"operation_id": second, "params_event_id": two, "triggered_by": None},
        ]
        wanted = placed_state(found, child, prompts, "working")
        await found.controller.reconcile(wanted, Book())
        placing = found.controller.remote.placing[child]
        # the child works on its request: nothing is handed over before that turn ended
        await asyncio.sleep(0)
        assert guest(found).registered() == []
        await turn_ends(found, child)
        await settle_turn(found)
        await until(lambda: len(guest(found).registered()) == 1, "the first instruction")
        ((sid, prompt_id, text, line),) = guest(found).registered()
        assert (sid, prompt_id, text) == (child, first, "One.")
        assert line is not None
        assert line.startswith(f"agent.dfx.swiss instruction from: your parent session (session {ELSEWHERE_PARENT})")
        assert not placing.done()  # the second waits for the first one's turn
        await found.state(child, "prompt_accepted", prompt_id=first)
        await turn_ends(found, child)
        await settle_turn(found)
        await asyncio.wait([placing])
        assert [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()] == [first, second]
        assert [(item["operation_id"], item["step"]) for item in await routed(found)] == [
            (request, "accepted"),
            (first, "accepted"),
            (second, "accepted"),
        ]
        # the parent is elsewhere: no ping is sent from here
        assert found.pinged == []
        # each accepted instruction is marked in the child's own event order, for the parent's device
        assert await marks(found, child) == [request, first]
        # and each turn's end, where this device ended it
        assert await ends(found, child) == [(request, None), (first, None)]

    run(rig, body)


def test_the_childs_device_marks_a_turns_end_where_it_ends_it_never_at_a_continued_stop_failure(rig: Rig) -> None:
    """Review 1 of #675 at f960a74 (#787, FIX-02): a turn a retryable model error ended (`StopFailure`, `stop_error`
    `rate_limit`) is continued on the child's device and stays the instruction's turn, so the device writes no end mark
    for it and none for the continuation; the continued turn's end is marked. A non-retryable `StopFailure` ends the
    turn at once, with the turn ceiling of a prompt a person typed during it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="rate_limit")
        assert await ends(found, child) == []
        continued = retry.prompt_id(child, await failed_at(found, child))
        await found.state(child, "prompt_accepted", prompt_id=continued)
        assert await marks(found, child) == [request]  # the continuation is no instruction
        assert await ends(found, child) == []
        await turn_ends(found, child)
        assert await ends(found, child) == [(request, None)]
        # an idle that ends no instruction's turn marks nothing
        await found.state(child, "idle")
        assert await ends(found, child) == [(request, None)]
        # the next instruction: a person types during its turn, then a model error a retry cannot help ends it
        first = uuid7()
        one = await events.params(
            first, "subagent.instruct", {"session_id": child, "prompt": "One."}, parent=ELSEWHERE_PARENT
        )
        prompts = [{"operation_id": first, "params_event_id": one, "triggered_by": OWNER}]
        await found.controller.reconcile(placed_state(found, child, prompts, "working"), Book())
        await settle_turn(found)
        await asyncio.wait([found.controller.remote.placing[child]])
        assert [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()] == [first]
        await found.state(child, "prompt_accepted", prompt_id=first)
        await found.state(child, "prompt_accepted", prompt_id=uuid7())  # typed by a person
        async with env.pool.connection() as conn:
            kept = await instructions.get(conn, first)
        assert kept is not None
        assert kept.turn_ceiling is not None
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="invalid_request")
        assert await ends(found, child) == [(request, None), (first, kept.turn_ceiling)]
        assert found.pinged == []  # the parent is elsewhere

    run(rig, body)


def test_the_childs_device_marks_an_instruction_the_agent_did_not_take(rig: Rig) -> None:
    """The guest took the routed instruction and could not type it (`delivery_failed`): a start and an end mark close it
    on the parent's device, where it would stay open otherwise."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        # a child still in its start is no case of this
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=request)
        assert await marks(found, child) == []
        await found.state(child, "prompt_accepted", prompt_id=request)
        await turn_ends(found, child)
        first = uuid7()
        one = await events.params(
            first, "subagent.instruct", {"session_id": child, "prompt": "One."}, parent=ELSEWHERE_PARENT
        )
        prompts = [{"operation_id": first, "params_event_id": one, "triggered_by": OWNER}]
        await found.controller.reconcile(placed_state(found, child, prompts, "working"), Book())
        await settle_turn(found)
        await asyncio.wait([found.controller.remote.placing[child]])
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=first)
        assert await marks(found, child) == [request, first]
        assert await ends(found, child) == [(request, None), (first, remote.NO_ANSWER)]
        # the child accepts it after all: a turn of its own, with its own marks
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=first)
        await found.state(child, "prompt_accepted", prompt_id=first)
        assert await marks(found, child) == [request, first, first]
        await turn_ends(found, child)
        assert await ends(found, child) == [(request, None), (first, remote.NO_ANSWER), (first, None)]

    run(rig, body)


def test_the_childs_device_marks_the_end_of_a_turn_whose_continuation_was_given_up(rig: Rig) -> None:
    """#787: when the platform gives a continued turn up (`model.retry`), it ends the turn - with its end mark for the
    parent's device, which closes the turn there, while the child fails here as before. A child of a local parent gets
    no end mark."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await sql(
            env,
            "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, attempts, due_at)"
            " VALUES (%s, 'overloaded', now(), %s, now())",
            child,
            retry.MAX_ATTEMPTS,
        )
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="overloaded")
        assert await ends(found, child) == [(request, None)]
        assert await env.rows("SELECT 1 FROM runner.turn_retry WHERE session_id = %s", child) == []
        # a child of a local parent
        parent = await found.parent()
        local = uuid7()
        op = await found.subagent(parent, child=local)
        await found.state(local, "prompt_delivering")
        await found.state(local, "prompt_accepted", prompt_id=op.id)
        await turn_ends(found, local)
        assert await ends(found, local) == []

    run(rig, body)


def test_an_instruction_routed_here_for_another_child_is_not_taken(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, _request = await placed_here(found)
        op = uuid7()
        event = await events.params(
            op, "subagent.instruct", {"session_id": uuid7(), "prompt": "x"}, parent=ELSEWHERE_PARENT
        )
        prompts = [{"operation_id": op, "params_event_id": event, "triggered_by": None}]
        await found.controller.reconcile(placed_state(found, child, prompts, "idle"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert guest(found).registered() == []
        assert [item["operation_id"] for item in await routed(found)] == [_request]

    run(rig, body)


def test_a_hand_over_is_retried_only_when_it_may_succeed_and_refused_for_good_otherwise(rig: Rig) -> None:
    """Review of #675: a retryable failure (the guest cannot be reached) is tried again at the next reconcile; a
    failure that can never succeed (the child ended) answers step `refused` with its code, so the parent's operation
    fails and the hub's `busy` lets go; the later instructions are still handed over."""

    async def body(env: Any) -> None:
        from agent_runner.guestlink.errors import GuestUnreachable  # noqa: PLC0415

        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await turn_ends(found, child)
        await settle_turn(found)
        op, later = uuid7(), uuid7()
        event = await events.params(
            op, "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=ELSEWHERE_PARENT
        )
        prompts = [{"operation_id": op, "params_event_id": event, "triggered_by": None}]
        guest(found).prompt_errors.append(GuestUnreachable("x"))
        await found.controller.reconcile(placed_state(found, child, prompts, "idle"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        retried = f"remote hand_over_failed child_session_id={child} code=upstream_error retryable=1"
        assert any(retried in line for line in found.lines)
        assert [item["step"] for item in await routed(found)] == ["accepted"]  # only the request's
        # the child ends before the next try: refused for good, with the code; a later instruction is answered too
        two = await events.params(
            later, "subagent.instruct", {"session_id": child, "prompt": "y"}, parent=ELSEWHERE_PARENT
        )
        prompts.append({"operation_id": later, "params_event_id": two, "triggered_by": None})
        await sql(env, "UPDATE runner.session SET state = 'stopping' WHERE id = %s", child)
        await found.controller.reconcile(placed_state(found, child, prompts, "working"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        answered = [(item["operation_id"], item["step"], item.get("code")) for item in await routed(found)]
        assert answered[1:] == [(op, "refused", "not_found"), (later, "refused", "not_found")]
        for item in await routed(found):
            assert SCHEMAS.errors("outbox/child_prompt.json", item) == []

    run(rig, body)


async def typed_turn(found: SKit) -> tuple[Events, str, str]:
    """A child placed here whose request was answered and into whose pane a person typed another turn, still running."""
    events, child, request = await placed_here(found)
    await found.state(child, "prompt_delivering")
    await found.state(child, "prompt_accepted", prompt_id=request)
    await found.output(child, "Answer.", "msg_a", turn=1)
    await turn_ends(found, child)
    await settle_turn(found)
    await found.state(child, "prompt_accepted", prompt_id=uuid7())
    assert (await found.stored(child)).state == "working"
    return events, child, request


async def follow_up(events: Events, child: str) -> tuple[str, list[dict[str, Any]]]:
    """A further instruction of the parent elsewhere: its ID and the hub's list that names it."""
    op = uuid7()
    params = {"session_id": child, "prompt": "Check the tests too."}
    event = await events.params(op, "subagent.instruct", params, parent=ELSEWHERE_PARENT)
    return op, [{"operation_id": op, "params_event_id": event, "triggered_by": OWNER}]


@pytest.mark.parametrize("taken", [True, False], ids=["its hand-over waits", "only listed yet"])
def test_an_instruction_routed_here_that_waits_for_a_typed_turn_ends_with_the_stopped_vm(rig: Rig, taken: bool) -> None:
    """The VM stops under a typed turn while an instruction of the parent elsewhere waits for that turn's end: it could
    never be handed over, so the child fails, and the hub gets the failure and the refusal of the instruction, which
    the parent's device reads
    (`test_a_remote_child_that_fails_with_a_waiting_instruction_ends_it_on_the_parents_device`)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await typed_turn(found)
        op, prompts = await follow_up(events, child)
        wanted = placed_state(found, child, prompts, "working")
        placing = found.controller.remote.placing

        async def recorded() -> bool:
            return bool(await env.rows("SELECT 1 FROM runner.subagent_instruction WHERE operation_id = %s", op))

        if taken:
            await found.controller.reconcile(wanted, Book())
            await until(recorded, "the waiting instruction")
            assert not placing[child].done()
        await sql(env, "UPDATE runner.vm SET state = 'stopped'")
        assert await found.service.vms_stopped() == 1
        ended = await found.stored(child)
        assert (ended.state, ended.failure_reason) == ("failed", "guest_unreachable")
        assert (await found.ops.kit.transitions(child))[-1] == ("failed", "guest_unreachable")
        if not taken:
            await found.controller.reconcile(wanted, Book())  # the hub's list does not know of the failure yet
        await until(placing[child].done, "the end of the hand-over")
        answered = [(item["operation_id"], item["step"], item.get("code")) for item in await routed(found)]
        assert answered == [(request, "accepted", None), (op, "refused", "not_found")]
        assert guest(found).registered() == []

    run(rig, body)


@pytest.mark.parametrize("later", ["none", "refused for good", "no longer listed"])
def test_a_typed_turn_of_a_child_placed_here_leaves_it_when_no_instruction_waits(rig: Rig, later: str) -> None:
    """The VM stops under a typed turn and nothing waits for its end: the child stays, so the parent elsewhere keeps the
    answer of its ended instruction. The row of an instruction this device refused, or whose operation ended, stays
    undelivered here and counts for nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await typed_turn(found)
        op, prompts = await follow_up(events, child)
        if later != "none":
            async with env.pool.connection() as conn:
                await instructions.add(
                    conn,
                    operation_id=op,
                    child_id=child,
                    parent_id=ELSEWHERE_PARENT,
                    actor_id=OWNER,
                    created_at=datetime.now(UTC),
                )
        placed_state(found, child, prompts if later == "refused for good" else [], "working")
        if later == "refused for good":
            await found.controller.remote._answer(op, child, remote.REFUSED_STEP, code="upstream_error")
        await sql(env, "UPDATE runner.vm SET state = 'stopped'")
        assert await found.service.vms_stopped() == 0
        assert (await found.stored(child)).state == "working"
        # the end of the answered turn is what the parent's device closes it by
        assert await ends(found, child) == [(request, None)]

    run(rig, body)


def test_an_answer_is_written_once_while_the_hub_does_not_have_it(rig: Rig) -> None:
    """The hub lists an instruction until the answer arrived. Red before: every device state until then wrote the answer
    again, so the outbox of a device with a backlog grew by the answers themselves."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await turn_ends(found, child)
        await settle_turn(found)
        remote_ = found.controller.remote
        taken, missing = uuid7(), uuid7()
        [(first,)] = await env.rows("SELECT event_id::text FROM runner.child_params WHERE operation_id = %s", request)
        event = await events.params(
            taken, "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=ELSEWHERE_PARENT
        )
        prompts: list[dict[str, Any]] = [
            {"operation_id": request, "params_event_id": first, "triggered_by": OWNER},
            {"operation_id": missing, "params_event_id": uuid7(), "triggered_by": None},
            {"operation_id": taken, "params_event_id": event, "triggered_by": None},
        ]
        wanted = placed_state(found, child, prompts, "idle")

        async def reconciled() -> list[tuple[str, str]]:
            await found.controller.reconcile(wanted, Book())
            await asyncio.wait([remote_.placing[child]])
            return [(item["operation_id"], item["step"]) for item in await routed(found)]

        async def acknowledged() -> None:
            async with env.pool.connection() as conn, conn.transaction():
                await outbox.set_state(conn, outbox.PUSHED, str(await outbox.head(conn)))

        # the start answered the request: nothing is written again while that answer is under way
        assert await reconciled() == [(request, "accepted")]
        await pull(env)
        await reconciled()
        found.env.clock.now += remote.PARAMS_WAIT_S
        answers = [(request, "accepted"), (missing, "refused"), (taken, "accepted")]
        assert await reconciled() == answers
        for _state in range(3):
            assert await reconciled() == answers
        assert [entry[1] for entry in guest(found).registered()] == [taken]
        # the hub has the answers and lists the request all the same: it is answered again, once
        await acknowledged()
        prompts[:] = prompts[:1]
        wanted = placed_state(found, child, prompts, "idle")
        assert await reconciled() == [*answers, (request, "accepted")]
        assert await reconciled() == [*answers, (request, "accepted")]
        # what the hub no longer lists is forgotten
        assert set(remote_.answered) == {request}
        # a hub that takes no such item gets none, and nothing counts as answered
        state(found, moving=False)
        await remote_._answer(taken, child, remote.ACCEPTED)
        assert taken not in remote_.answered

    run(rig, body)


@pytest.mark.parametrize("known", [False, True])
def test_an_instruction_routed_here_is_handed_over_after_a_restart(rig: Rig, known: bool) -> None:
    """The daemon stopped between the mark of the hand-over (written ahead) and the guest's answer: the instruction is
    registered again, and a guest that has it already (`known`) says so. Red before: it was answered `accepted` although
    the child never got it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await turn_ends(found, child)
        await settle_turn(found)
        op, now = uuid7(), datetime.now(UTC)
        event = await events.params(
            op, "subagent.instruct", {"session_id": child, "prompt": "Go on."}, parent=ELSEWHERE_PARENT
        )
        async with env.pool.connection() as conn:
            await instructions.add(
                conn, operation_id=op, child_id=child, parent_id=ELSEWHERE_PARENT, actor_id=OWNER, created_at=now
            )
            await instructions.delivered(conn, op, now)
        if known:
            guest(found).prompt_errors.append(GuestRefused("register_prompt", 409, "state_conflict"))
        prompts = [{"operation_id": op, "params_event_id": event, "triggered_by": OWNER}]
        await found.controller.reconcile(placed_state(found, child, prompts, "idle"), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert [entry[1] for entry in guest(found).registered()] == [op]
        assert guest(found).prompt_errors == []
        steps = [(item["operation_id"], item["step"]) for item in await routed(found)]
        assert steps == [(request, "accepted"), (op, "accepted")]

    run(rig, body)


def test_an_instruction_the_childs_device_refused_fails_with_its_code(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        refused = {**listed(child, parent), "refused": [{"operation_id": op_id, "code": "not_found"}]}
        state(found, remote_children=[refused])
        await task
        op = await found.ops.op(op_id)
        assert (op.state, op.error_code) == ("failed", "not_found")
        assert op.answer is not None
        assert op.answer["error"]["message"] == turns.REFUSED  # the text of a local child's refusal (texts)

    run(rig, body)


def test_a_child_placed_here_takes_its_requested_model_and_starts_once_at_a_time(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        model = "deepseek/deepseek-v4.1-flash-1017"
        params = {"purpose": PURPOSE, "prompt": PROMPT, "model_id": model}
        state(found)
        event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
        prompts = [remote.ChildPrompt(request, event, None)]
        item = main_desired(
            1,
            session_id=child,
            parent_session_id=ELSEWHERE_PARENT,
            depth=1,
            model_access_pref="platform",
            model_id_pref=model,
            model_required=True,
        )
        found.controller.remote.place(item, prompts, known=False)
        first = found.controller.remote.placing[child]
        found.controller.remote.place(item, prompts, known=False)  # a start under way is not started again
        assert found.controller.remote.placing[child] is first
        await asyncio.wait([first])
        await found.service.idle()
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert created["model"]["model_id"] == model

    run(rig, body)


FLASH = "deepseek/deepseek-v4.1-flash-1017"
PRO = "deepseek/deepseek-v4-pro"


@pytest.mark.parametrize(
    ("requested", "required", "expected"),
    [
        (None, False, PRO),  # neither a requested nor a task model: the parent's model the hub lists
        (None, True, PRO),  # the task's model the hub lists, required, over the parent's
        # a requested model: the listed one is the hub's decision for the request (`remote.decided_model`) - not
        # required for the replacement of a model its provider retired, else required (the request's own, or the one
        # the hub put in its place, ADR-1882 amendment of 2026-12-23)
        (FLASH, False, PRO),
        (FLASH, True, PRO),
    ],
)
def test_a_child_placed_here_runs_on_the_model_the_hub_lists(
    rig: Rig, requested: str | None, required: bool, expected: str
) -> None:
    """ADR-631 section 7 item 2: the hub lists a child placed here with the model it decided for its request, the
    task's model (required) or else its parent's (`agent_hub.sessions.device_state`), and the child runs that one,
    whatever its request named (rule E-76)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        params: dict[str, Any] = {"purpose": PURPOSE, "prompt": PROMPT}
        if requested is not None:
            params["model_id"] = requested
        state(found)
        event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
        item = main_desired(
            1,
            session_id=child,
            parent_session_id=ELSEWHERE_PARENT,
            depth=1,
            model_access_pref="platform",
            model_id_pref=PRO,
            model_required=required,
        )
        found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        await found.service.idle()
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert created["model"]["model_id"] == expected

    run(rig, body)


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (None, PRO),  # no model of its own: the parent's binding the hub lists, over the listed preference
        # a requested model: the model of the listed binding is the one the hub decided for it (a hub that decides
        # lists a parent's binding only for a child without a model of its own); the binding itself is dropped
        (FLASH, PRO),
        (PRO, PRO),  # a requested model the listed binding names: dropped as well, the hub binds the child to it
    ],
)
def test_a_child_placed_here_starts_bound_to_its_parents_binding_unless_it_requested_a_model(
    rig: Rig, requested: str | None, expected: str
) -> None:
    """ADR-791 section 2 for a child whose parent runs on another device, as the hub binds a local child (ADR-818
    section 11): the hub lists the parent's binding as the child's `binding`
    (`agent_hub.sessions.device_state`); the child starts on that family and model and is bound to them. A `model_id`
    of its request is one a person chose: the child runs on the model the hub decided for it, which its entry lists as
    a required model (`remote.decided_model`), and the hub binds it to it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        params: dict[str, Any] = {"purpose": PURPOSE, "prompt": PROMPT}
        if requested is not None:
            params["model_id"] = requested
        state(found)
        event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
        item = main_desired(
            1,
            session_id=child,
            parent_session_id=ELSEWHERE_PARENT,
            depth=1,
            model_access_pref="platform",
            # the entry names FLASH; its binding makes PRO the required model (`sessions.desired.parse`, ADR-818)
            model_id_pref=PRO,
            model_required=True,
            bound_family="openrouter",
            bound_model_id=PRO,
        )
        found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        await found.service.idle()
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert created["model"]["model_id"] == expected
        async with env.pool.connection() as conn:
            row = await (
                await conn.execute("SELECT bound_family, bound_model_id FROM runner.session WHERE id = %s", (child,))
            ).fetchone()
        # the listed binding is kept; a child with a model of its own drops it and binds nothing itself: the hub binds
        # it with its order for that model (ADR-818 section 11)
        assert row == ((None, None) if requested else ("openrouter", expected))
        # a resume keeps it so (`resume.child_model`): the requested model, the parent's binding otherwise
        senv = found.ops.kit.session_env
        listed = desired_of(senv, await found.stored(child))
        resumed = await child_model(senv, dataclasses.replace(listed, bound_family="openrouter", bound_model_id=PRO))
        assert (resumed.model_id_pref if requested else resumed.bound_model_id, resumed.bound_family) == (
            expected,
            None if requested else "openrouter",
        )

    run(rig, body)


def test_a_child_placed_here_runs_the_model_the_hub_put_in_place_of_the_requested_one(rig: Rig) -> None:
    """The Review 2 fallback for a child placed here (ADR-1882 amendment of 2026-12-23): its request names the preferred
    model, the hub decided its access for another and lists that one as the child's required model. The child starts
    on the listed model and keeps it at a resume; before the fix the request's model won and the ordered access,
    which does not serve it, was refused `model_not_served`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        state(found)
        params = {"purpose": PURPOSE, "prompt": PROMPT, "model_id": "gpt-6.3-astra"}
        event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
        item = main_desired(
            1,
            session_id=child,
            parent_session_id=ELSEWHERE_PARENT,
            depth=1,
            model_access_pref="platform",
            model_id_pref=PRO,
            model_required=True,
        )
        found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        await found.service.idle()
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert created["model"]["model_id"] == PRO
        assert "order_refused" not in "\n".join(found.lines)
        senv = found.ops.kit.session_env
        async with env.pool.connection() as conn:
            assert await instructions.requested_model(conn, child) == PRO
        kept = await child_model(senv, desired_of(senv, await found.stored(child)))
        assert (kept.model_id_pref, kept.model_required) == (PRO, True)

    run(rig, body)


def test_the_model_of_a_child_placed_here_whose_request_named_one() -> None:
    """`remote.decided_model`: what the hub that decides the model access lists - required, not required or none -,
    else the request's own as a required model; the entry as it is for a request that named none."""
    binding = {"bound_family": "openrouter", "bound_model_id": PRO}
    listed_required = main_desired(1, depth=1, model_id_pref=PRO, model_required=True, **binding)
    listed_free = main_desired(1, depth=1, model_id_pref=PRO, model_required=False)
    listed_none = main_desired(1, depth=1, model_id_pref=None, model_required=False)
    older = {"subscriptions": {"api": 5, "shared": [], "duplicates": []}}

    def model(found: Desired) -> tuple[str | None, bool, str | None]:
        return found.model_id_pref, found.model_required, found.bound_family

    assert model(remote.decided_model(DECIDES, listed_required, FLASH)) == (PRO, True, None)
    for entry in (listed_free, listed_none):
        assert remote.decided_model(DECIDES, entry, FLASH) == entry
    for entry in (listed_required, listed_free, listed_none):
        assert model(remote.decided_model(older, entry, FLASH)) == (FLASH, True, None)
        assert model(remote.decided_model(None, entry, FLASH)) == (FLASH, True, None)
        for unnamed in (None, "", 7):
            assert remote.decided_model(DECIDES, entry, unnamed) == entry


RETIRED = "a-model-its-provider-retired"


@each_kind()
@pytest.mark.parametrize("replaced", [True, False], ids=["another model", "the default"])
@pytest.mark.parametrize("beside", [False, True], ids=["parent elsewhere", "beside its parent"])
def test_a_child_placed_after_its_models_end_day_starts_on_what_the_hub_lists(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, *, replaced: bool, beside: bool
) -> None:
    """A child that waited for a device while its provider retired the model its request named (rule E-76): the hub
    lists another model for it, not required, or none - the program's default -, and the child starts on that and never
    on the retired one, whichever subscription it runs on; also a later start of it that no device state lists."""
    program = BY_KIND[subscription_kind].program
    further = program != FIRST_PROGRAM
    other = "gpt-5.2-codex" if further else PRO
    model = other if replaced else None

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)
    fields: dict[str, Any] = {"model_access_pref": "platform" if replaced and not further else "api_key"}
    if further:
        fields |= {"agent_program": program, "program": Program(model, ((other, 400_000),), (), ())}

    async def body(env: Any) -> None:
        found = await setup(env)
        child, request = uuid7(), uuid7()
        params = {"purpose": PURPOSE, "prompt": PROMPT, "model_id": RETIRED}
        parent = ELSEWHERE_PARENT
        state(found)
        if beside:
            parent = await found.parent()
            async with env.pool.connection() as conn:
                await operation_records.insert(
                    conn,
                    operation_id=request,
                    session_id=parent,
                    task_id=TASK,
                    wg_id=WG,
                    org_id=ORG,
                    vm_id=str((await found.stored(parent)).vm_id),
                    pending_id=uuid7(),
                    op_type="subagent.request",
                    params=params,
                    requested_at=TS,
                    idempotency_key=None,
                    local_error=None,
                    actor_id=None,
                )
            event = uuid7()
        else:
            event = await Events(found).params(request, "subagent.request", params, parent=parent)
        item = main_desired(1, session_id=child, parent_session_id=parent, depth=1, model_id_pref=model, **fields)
        found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        await found.service.idle()
        (created,) = [value for name, value in found.guest.calls if name == "create_session"]
        assert (created["model"]["model_id"], created.get("agent_program")) == (model, program if further else None)
        assert (await found.stored(child)).model_id == model
        senv = found.ops.kit.session_env
        assert (await child_model(senv, item)).model_id_pref == model

    run(rig, body)


def test_a_resumed_child_placed_here_keeps_its_requested_model(rig: Rig) -> None:
    """HOT-31, ADR-641 section 6 for a child whose parent runs on another device: this device has no operation row of
    the request, so the start keeps its `model_id` with the first instruction (`instructions.requested_model`); a
    resume keeps it as a required model, as for a local child (`test_start`)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        flash, plain = uuid7(), uuid7()
        state(found)
        for child, params in (
            (flash, {"purpose": PURPOSE, "prompt": PROMPT, "model_id": FLASH}),
            (plain, {"purpose": PURPOSE, "prompt": PROMPT}),
        ):
            request = uuid7()
            event = await events.params(request, "subagent.request", params, parent=ELSEWHERE_PARENT)
            item = main_desired(
                1,
                session_id=child,
                parent_session_id=ELSEWHERE_PARENT,
                depth=1,
                model_access_pref="platform",
                model_id_pref=params.get("model_id", PRO),
                model_required="model_id" in params,
            )
            found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
            await asyncio.wait([found.controller.remote.placing[child]])
            await found.service.idle()
        senv = found.ops.kit.session_env
        async with env.pool.connection() as conn:
            assert await instructions.requested_model(conn, flash) == FLASH
            assert await instructions.requested_model(conn, plain) is None
        kept = await child_model(senv, desired_of(senv, await found.stored(flash)))
        assert (kept.model_id_pref, kept.model_required) == (FLASH, True)
        unchanged = desired_of(senv, await found.stored(plain))
        assert await child_model(senv, unchanged) == unchanged
        # the week window of the requested model's family is the hub's decision now (ADR-818 section 1)
        assert (await found.stored(flash)).model_id == FLASH
        assert (await found.stored(plain)).model_id is not None

    run(rig, body)


def test_a_start_that_records_nothing_is_not_accepted_and_a_child_without_prompts_waits(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        child, request = uuid7(), uuid7()
        state(found)
        event = await events.params(
            request, "subagent.request", {"purpose": "p", "prompt": "q"}, parent=ELSEWHERE_PARENT
        )
        item = placed_desired(child)
        # nothing listed: the hub saw the acceptance before; nothing to start from
        found.controller.remote.place(item, [], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        # a start that records no session (it never ran): not accepted, so the hub lists it again
        found.service.schedule_start = lambda desired: False  # type: ignore[method-assign]
        found.controller.remote.place(item, [remote.ChildPrompt(request, event, None)], known=False)
        await asyncio.wait([found.controller.remote.placing[child]])
        assert await routed(found) == []
        assert child not in found.controller.specs
        # a hand-over or start under way ends with the controller
        found.controller.remote.placing[child] = asyncio.ensure_future(asyncio.sleep(3600))
        await found.controller.remote.close()
        assert found.controller.remote.placing[child].cancelled()

    run(rig, body)


def test_unreadable_kept_events_are_skipped(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        # one message: its parts are read to the end
        await events.output(child, "Only answer.", "msg_a")
        row = await _row(found, child)
        async with env.pool.connection() as conn:
            assert await remote.final_text(conn, env.sync.storage_key, row) == "Only answer."
        # a kept output that no longer opens is skipped
        await events.output(child, "Newer answer.", "msg_b")
        await sql(
            env,
            "UPDATE runner.remote_child_event SET author_sig = 'AAAA' WHERE scope_seq = (SELECT max(scope_seq)"
            " FROM runner.remote_child_event)",
        )
        async with env.pool.connection() as conn:
            assert await remote.final_text(conn, env.sync.storage_key, row) == "Only answer."
        # an end mark that no longer opens names no turn ceiling
        await events.mark(child, request)
        await events.output(child, "Cut off.", "msg_c", turn=1)
        await events.output(child, "Typed.", "msg_t", turn=2)
        await events.end(child, request, ceiling=2)
        async with env.pool.connection() as conn:
            assert await remote.turn_message(conn, env.sync.storage_key, row, request) == (True, "msg_c")
        await sql(
            env,
            "UPDATE runner.remote_child_event SET author_sig = 'AAAA' WHERE turn_end IS NOT NULL",
        )
        async with env.pool.connection() as conn:
            assert await remote.turn_message(conn, env.sync.storage_key, row, request) == (True, "msg_t")
        # kept params that no longer open are no instruction
        op = uuid7()
        event = await events.params(op, "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=parent)
        await sql(env, "UPDATE runner.child_params SET author_sig = 'AAAA' WHERE operation_id = %s", op)
        async with env.pool.connection() as conn:
            prompt = remote.ChildPrompt(op, event, None)
            assert await remote.params(conn, env.sync.storage_key, prompt, child_id=child, parent_id=parent) is None
        assert request != op

    run(rig, body)


def test_a_turn_end_belongs_to_its_instruction_by_the_childs_own_order(rig: Rig) -> None:
    """Review of #675: only the end mark naming the instruction above its start mark in the child's order ends the
    instruction's turn - not an end of the previous turn that arrives late, not a `Stop` of the child, not an end
    naming it below its start mark."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        # the request's turn: its end above its mark
        await events.mark(child, request, seq=10)
        await events.end(child, request, seq=11)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        # an instruction accepted here (the hub's listing) before anything of its turn arrived
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        # a `Stop` arriving now, before the instruction's mark: no end of any turn here
        await events.hook(child, "Stop", seq=12)
        await found.controller.remote.tick()
        # the mark arrives; then a late end of the previous turn above it, and one naming the instruction below it
        await events.mark(child, op_id, seq=14)
        await events.end(child, request, seq=16)
        await events.end(child, op_id, seq=13)
        await settle_remote(found)
        assert len(found.pinged) == 1
        async with env.pool.connection() as conn:
            assert (await instructions.get(conn, op_id)).ended_at is None  # type: ignore[union-attr]
        # the instruction's own end
        await events.end(child, op_id, seq=15)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request), turns.ping_id(child, op_id)]

    run(rig, body)


def test_the_tick_closes_every_open_turn_oldest_first_when_the_channels_arrive_out_of_order(rig: Rig) -> None:
    """Review of #675: the hub's listing (the acceptance of a later instruction) and the inbox (the child's marks and
    ends) are two channels. When the later instruction is accepted before a tick saw the end of the earlier turn, and
    the events arrive out of their order, each delivered instruction with its end above its own mark is still closed
    and pinged, oldest first (as `turns.Turns.ping_earlier` for a local child)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        state(found, remote_children=[listed(child, parent)])
        # the hub lists the next instruction accepted before any tick ran: the request's turn is still open here
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        state(found, remote_children=[listed(child, parent, accepted=[op_id])])
        await task
        # the inbox brings the second turn first - its end before its mark - and the end of the first turn last
        await events.end(child, op_id, seq=13)
        await events.mark(child, op_id, seq=12)
        await events.mark(child, request, seq=10)
        await events.end(child, request, seq=11)
        await settle_remote(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request), turns.ping_id(child, op_id)]
        async with env.pool.connection() as conn:
            first, second = await instructions.get(conn, request), await instructions.get(conn, op_id)
        assert first is not None
        assert second is not None
        assert first.ended_at is not None
        assert second.ended_at is not None
        # nothing is pinged twice
        await found.controller.remote.tick()
        assert len(found.pinged) == 2

    run(rig, body)


def test_the_tick_waits_for_a_handed_over_instruction_and_an_older_hub_lists_no_state(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        # an instruction still waiting for its acceptance: its turn has not begun, nothing ends it
        op_id, task = await _instruct(found, parent, child)
        await until(lambda: bool(found.env.clock.sleeps), "the wait for the acceptance")
        await events.mark(child, request)
        await events.end(child, request)
        await settle_remote(found)  # the request's turn ends
        await found.controller.remote.tick()  # the instruction waits
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, request)]
        # an older hub lists the child without its state: it keeps the one it had
        state(found, remote_children=[{"session_id": child, "parent_session_id": parent, "accepted": [op_id]}])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await task
        assert (await _row(found, child)).state == "requested"
        # a remote child without any instruction is left alone by the tick
        await sql(env, "DELETE FROM runner.subagent_instruction WHERE child_session_id = %s", child)
        await found.controller.remote.tick()
        assert len(found.pinged) == 1

    run(rig, body)


def test_a_request_waits_for_the_start_and_fails_with_the_reason_of_a_child_that_never_started(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child, failed = uuid7(), uuid7()
        elsewhere = {"state": "accepted", "child_session_id": child, "child_elsewhere": True}
        # still `requested` at the hub: the request waits; the hub lists it started: it succeeds
        state(found, remote_children=[listed(child, parent, "requested")])
        found.env.clock.on_sleep = lambda _s: state(found, remote_children=[listed(child, parent, "agent_starting")])
        op = await found.subagent(parent, child=child, decision=elsewhere)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        # the child's device failed it (`agent_start_failed` after `PARAMS_WAIT_S`): the request fails with the reason
        found.env.clock.on_sleep = None
        state(found, remote_children=[listed(failed, parent, "failed")])
        op = await found.subagent(
            parent, child=failed, decision={"state": "accepted", "child_session_id": failed, "child_elsewhere": True}
        )
        assert (op.state, op.error_code) == ("failed", "upstream_error")
        assert op.answer is not None
        assert op.answer["error"]["message"] == remote.START_FAILED
        assert any(f"remote start_failed child_session_id={failed} state=failed" in line for line in found.lines)
        # an end the reconcile recorded (the hub no longer lists it) fails it as well
        gone = uuid7()
        state(found)
        found.env.clock.on_sleep = lambda _s: asyncio.ensure_future(
            sql(env, "UPDATE runner.remote_child SET state = 'stopped', ended_at = now() WHERE session_id = %s", gone)
        )
        op = await found.subagent(
            parent, child=gone, decision={"state": "accepted", "child_session_id": gone, "child_elsewhere": True}
        )
        found.env.clock.on_sleep = None
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


def test_a_waiting_start_says_why_in_the_pending_answer(rig: Rig) -> None:
    """SUBAGENT-START-WAITING: red before - the pending answer of a request whose child did not run yet named no
    reason. It names the hub's reason for the child, else that the other device starts it, and nothing once the start
    is over; an older guest gets the answer without `waiting`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        pipeline = found.ops.pipeline
        pipeline_module.install(found.env.context, pipeline)
        answers: list[Any] = []
        waits = iter(
            [
                [{**listed(child, parent, "requested"), "reason": retries.UNDECIDED}],
                [listed(child, parent, "requested")],
                [listed(child, parent, "agent_starting")],
            ]
        )

        async def looked(_seconds: float) -> None:
            [(operation,)] = await env.rows("SELECT id::text FROM runner.operation WHERE child_session_id = %s", child)
            answers.append(await pipeline.answer(operation))
            state(found, remote_children=next(waits))

        found.controller.sleep = looked
        state(found, remote_children=next(waits))
        decision = {"state": "accepted", "child_session_id": child, "child_elsewhere": True}
        op = await found.subagent(parent, child=child, decision=decision)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        undecided, starting = answers
        assert undecided["status"] == "pending"
        assert undecided["waiting"]["reason"] == "subagent_start"
        assert undecided["waiting"]["message"].startswith(
            retries.CAUSE_WAITING_ACCESS.format(code="access_pending") + " The platform looks again by itself."
        )
        assert starting["waiting"]["message"].startswith(retries.CAUSE_STARTING)
        for answer in answers:
            assert SCHEMAS.errors("mcp/objects.json#/$defs/operation_waiting", answer["waiting"]) == []
        assert pipeline._start_waits == {}
        older = guest_features.without_subagent_start(undecided)
        assert older == {"operation_id": op.id, "status": "pending"}
        assert guest_features.without_subagent_start(older) == older

    run(rig, body)


def test_a_remote_start_in_flight_counts_its_child_once(rig: Rig) -> None:
    """Review 2 of #675: while `Remote.start` waits, the request is `executing` and its child has a
    `runner.remote_child` row but never a `runner.session` row; `store.counts` counts it once (`in_flight` leaves it
    out), so the limit check of a further request (`op_prechecks.limits`) does not see it twice."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        state(found, remote_children=[listed(child, parent, "requested")])
        elsewhere = {"state": "accepted", "child_session_id": child, "child_elsewhere": True}
        started = asyncio.ensure_future(found.subagent(parent, child=child, decision=elsewhere))

        async def waiting() -> bool:
            rows = await env.rows("SELECT count(*) FROM runner.remote_child WHERE session_id = %s", child)
            return rows == [(1,)] and bool(found.env.clock.sleeps)

        await until(waiting, "the remote start waiting")
        request = await env.rows("SELECT state FROM runner.operation WHERE child_session_id = %s", child)
        assert request == [("executing",)]
        async with env.pool.connection() as conn:
            assert await store.in_flight(conn, TASK) == 0
            assert await store.counts(conn, TASK) == (1, 1)
        state(found, remote_children=[listed(child, parent, "agent_starting")])
        op = await started
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        async with env.pool.connection() as conn:
            assert await store.counts(conn, TASK) == (1, 1)

    run(rig, body)


def test_a_placed_child_whose_request_never_arrives_fails_after_the_bound(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        child, request = uuid7(), uuid7()
        prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
        wanted = placed_state(found, child, prompts)
        inbox = inbox_for(found.env.context)
        assert inbox is not None
        inbox.trigger.clear()
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        # the pull whose drain starts the clock is asked for at first sight (ADR-1191: no other kind's hint starts it)
        assert inbox.trigger.is_set()
        # the inbox has not pulled since the child was listed: the event may still come, the clock does not run
        found.env.clock.now += remote.PARAMS_WAIT_S + 1
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert child not in found.controller.remote.waiting
        # a pull that leaves the workgroup's scope drained (the hub has nothing of it left): now the clock starts
        await pull(env)
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert child in found.controller.remote.waiting
        found.env.clock.now += remote.PARAMS_WAIT_S - 1
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []
        found.env.clock.now += 1
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        # failed like a child this device never started: the hub releases the booking and fails the parent's request
        assert ("failed", "agent_start_failed") in await found.ops.kit.transitions(child)
        assert any(f"remote request_missing child_session_id={child}" in line for line in found.lines)
        assert child not in found.controller.remote.waiting
        assert await routed(found) == []

    run(rig, body)


def test_a_placed_child_fails_after_the_ceiling_when_its_scope_never_drains(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        child, request = uuid7(), uuid7()
        prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
        wanted = placed_state(found, child, prompts)
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert child in found.controller.remote.sighted
        # no pull ever drains the workgroup's scope: the 600 s wait never starts, the ceiling still runs
        found.env.clock.now += remote.PARAMS_CEILING_S - 1
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert child not in found.controller.remote.waiting
        assert ("failed", "agent_start_failed") not in await found.ops.kit.transitions(child)
        found.env.clock.now += 1
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert ("failed", "agent_start_failed") in await found.ops.kit.transitions(child)
        line = f"remote request_missing child_session_id={child} waited_s={remote.PARAMS_CEILING_S:g}"
        assert any(line in entry for entry in found.lines)
        assert child not in found.controller.remote.sighted

    run(rig, body)


def test_kept_params_the_hub_lists_are_never_dropped_and_missing_ones_are_refused(rig: Rig) -> None:
    """Review 2 of #675: an instruction that waits longer than `KEEP_PARAMS` keeps its params while the hub lists it;
    only an unlisted old event is dropped, and only against a device state the hub sent. An instruction whose params
    this device does not hold within the bounds of a missing request is refused (`MISSING_CODE`), and the next one is
    still handed over."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events, child, request = await placed_here(found)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_accepted", prompt_id=request)
        await turn_ends(found, child)
        await settle_turn(found)
        waiting, old, missing, later = uuid7(), uuid7(), uuid7(), uuid7()
        kept = await events.params(
            waiting, "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=ELSEWHERE_PARENT
        )
        unlisted = await events.params(
            old, "subagent.instruct", {"session_id": child, "prompt": "y"}, parent=ELSEWHERE_PARENT
        )
        await sql(env, "UPDATE runner.child_params SET kept_at = kept_at - interval '2 days'")
        remote_ = found.controller.remote
        # no device state yet (a restart): nothing is dropped
        await remote_.reconcile(None)
        assert len(await env.rows("SELECT event_id FROM runner.child_params WHERE kept_at < now()")) == 3
        # the hub lists the waiting instruction: its event stays, the old unlisted one goes
        prompts = [{"operation_id": waiting, "params_event_id": kept, "triggered_by": None}]
        state(found, sessions=[{"session_id": child, "parent_elsewhere": True, "child_prompts": prompts}])
        await remote_.reconcile(found.ops.kit.session_env.desired)
        left = {row[0] for row in await env.rows("SELECT event_id::text FROM runner.child_params")}
        assert kept in left
        assert unlisted not in left
        # a listed instruction whose params never arrive: refused after the bound, the next one is handed over
        two = await events.params(
            later, "subagent.instruct", {"session_id": child, "prompt": "z"}, parent=ELSEWHERE_PARENT
        )
        prompts = [
            {"operation_id": missing, "params_event_id": uuid7(), "triggered_by": None},
            {"operation_id": later, "params_event_id": two, "triggered_by": None},
        ]
        wanted = placed_state(found, child, prompts, "idle")
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([remote_.placing[child]])
        await pull(env)
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([remote_.placing[child]])
        assert missing in remote_.waiting
        assert [item["operation_id"] for item in await routed(found)] == [request]
        found.env.clock.now += remote.PARAMS_WAIT_S
        await found.controller.reconcile(wanted, Book())
        await asyncio.wait([remote_.placing[child]])
        answered = [(item["operation_id"], item["step"], item.get("code")) for item in await routed(found)]
        assert answered[1:] == [(missing, "refused", remote.MISSING_CODE), (later, "accepted", None)]
        for item in await routed(found):
            assert SCHEMAS.errors("outbox/child_prompt.json", item) == []
        assert any(f"remote params_missing child_session_id={child} operation_id={missing}" in x for x in found.lines)
        assert missing not in remote_.waiting
        # the clocks of an instruction the hub no longer lists are dropped with the next device state
        remote_.sighted[old] = 0.0
        await remote_.reconcile(found.ops.kit.session_env.desired)
        assert old not in remote_.sighted

    run(rig, body)


def test_a_remote_child_that_ended_an_hour_ago_keeps_its_row_and_drops_its_events(rig: Rig) -> None:
    """Review 2 of #675: `runner.remote_child_event` never grows without bound on the parent's device; the kept events
    of a child that ended longer ago than `MAX_ENDED_AGE` are dropped, a younger end's and a running child's stay. The
    child's own row stays (ADR-631 section 7.4): `get_subagent_result` answers its final state for good, with an empty
    `final_text` once the events are gone, never `requested`, and `store.counts` keeps counting it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        events = Events(found)
        parent, child, request = await placed_elsewhere(found)
        running = uuid7()
        state(found, remote_children=[listed(running, parent, "agent_starting")])
        elsewhere = {"state": "accepted", "child_session_id": running, "child_elsewhere": True}
        assert (await found.subagent(parent, child=running, decision=elsewhere)).state == "succeeded"
        await events.mark(child, request)
        await events.output(child, "Done.", "msg_a")
        await events.output(running, "Working.", "msg_b")
        state(found, remote_children=[listed(child, parent, "stopped"), listed(running, parent, "working")])
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        await settle_remote(found)
        assert f"{child}:end" in found.controller.remote.pinged

        async def view() -> dict[str, Any]:
            answer = await found.read(parent, {"session_id": child})
            assert answer["status"] == "ok", answer
            assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []
            return dict(answer["result"])

        async def counted() -> tuple[int, int]:
            async with env.pool.connection() as conn:
                return await store.counts(conn, (await _row(found, child)).task_id)

        before = await counted()
        await sql(env, "UPDATE runner.remote_child SET ended_at = ended_at - interval '55 minutes'")
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert (await view())["final_text"] == "Done."
        assert f"{child}:end" in found.controller.remote.pinged
        await sql(env, "UPDATE runner.remote_child SET ended_at = ended_at - interval '10 minutes'")
        await found.controller.remote.reconcile(found.ops.kit.session_env.desired)
        assert sorted(await env.rows("SELECT session_id::text FROM runner.remote_child")) == sorted(
            [(child,), (running,)]
        )
        assert await env.rows("SELECT session_id::text FROM runner.remote_child_event") == [(running,)]
        assert not any(key.startswith(child) for key in found.controller.remote.pinged)
        # its settled end is forgotten with them: an end older than `settle_max_s` counts as settled (also after a
        # restart of the daemon)
        assert child not in found.controller.remote.done
        stopped = await view()
        assert (stopped["state"], stopped["final_text"], stopped["instruction_id"]) == ("stopped", "", request)
        assert await counted() == before
        await sql(env, "UPDATE runner.remote_child SET state = 'failed' WHERE session_id = %s", child)
        failed = await view()
        assert (failed["state"], "final_text" in failed) == ("failed", False)
        assert await counted() == before
        # the windows of the existing elements with the same job: a local child's final text, a received prompt event
        assert remote.MAX_ENDED_AGE.total_seconds() == outbox.RETAIN_S == 3600
        assert remote.KEEP_PARAMS.total_seconds() == prompt_retention.RETAIN_S == 86400

    run(rig, body)


def test_the_device_of_a_placed_child_reports_whether_a_job_runs_for_it(rig: Rig) -> None:
    """ADR-631 section 5: `jobs` of the child's `session_transition`, with every change (`report_jobs`)."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.manager import WorkVms  # noqa: PLC0415

        found = await setup(env)
        _events, child, _request = await placed_here(found)
        remote_ = found.controller.remote

        def hub_lists(jobs: bool, session: str = child) -> None:
            entry: dict[str, Any] = {"session_id": session, "parent_elsewhere": True}
            if jobs:
                entry["jobs"] = True
            state(found, sessions=[entry])

        async def reported() -> list[bool]:
            items = [b for kind, b in await found.ops.outbox() if kind == "session_transition" and "jobs" in b]
            for item in items:
                assert SCHEMAS.errors("outbox/session_transition.json", item) == []
            return [bool(item["jobs"]) for item in items]

        # no work VM area on this daemon: no job, and the hub lists none: nothing to report
        hub_lists(False)
        await remote_.report_jobs()
        assert await reported() == []
        # a job of the child starts (the runs of the work VM manager, a stand-in without VMs): reported once while the
        # hub's listing may still predate it
        vms = object.__new__(WorkVms)
        vms.older = {}
        vms.runs = {"job-1": SimpleNamespace(identity=SimpleNamespace(session_id=child))}  # type: ignore[dict-item]
        workvm_service.install(env.context, vms)
        await remote_.tick()
        await remote_.tick()
        assert await reported() == [True]
        assert any(f"remote jobs child_session_id={child} running=1" in line for line in found.lines)
        hub_lists(True)
        await remote_.tick()
        # the job ends; the report is refused or lost (the hub keeps listing the job): sent again after `fresh_s`
        vms.runs = {}
        await remote_.report_jobs()
        await remote_.report_jobs()
        assert await reported() == [True, False]
        found.env.clock.now += remote_.fresh_s
        await remote_.report_jobs()
        assert await reported() == [True, False, False]
        hub_lists(False)
        await remote_.report_jobs()
        # an ending child reports nothing more, and neither does a listed child this device has not started
        vms.runs = {"job-2": SimpleNamespace(identity=SimpleNamespace(session_id=child))}  # type: ignore[dict-item]
        await sql(env, "UPDATE runner.session SET state = 'stopping' WHERE id = %s", child)
        await remote_.report_jobs()
        hub_lists(True, uuid7())
        await remote_.report_jobs()
        assert await reported() == [True, False, False]

    run(rig, body)


def test_the_device_of_a_placed_child_reports_the_jobs_of_the_sessions_below_it(rig: Rig) -> None:
    """ADR-093 addendum PR-5503: a child of the placed child runs beside it, so the hub gets no report of its own; its
    job is reported with the placed child. A job of a session that is not below it is not."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.manager import WorkVms  # noqa: PLC0415

        found = await setup(env)
        _events, child, _request = await placed_here(found)
        grand, great, apart = uuid7(), uuid7(), uuid7()
        for sid, parent, depth in ((grand, child, 2), (great, grand, 3), (apart, uuid7(), 2)):
            await sql(
                env,
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, parent_id, depth, state, created_at)"
                " SELECT %s, task_id, org_id, wg_id, vm_id, %s, %s, 'suspended', now() FROM runner.session"
                " WHERE id = %s",
                sid,
                parent,
                depth,
                child,
            )
        vms = object.__new__(WorkVms)
        vms.older = {}
        workvm_service.install(env.context, vms)

        async def reported(job_of: str | None, *, listed: bool) -> list[bool]:
            """What the device reports in all, after `job_of` runs a job and the hub lists the child."""
            identity = SimpleNamespace(session_id=job_of)
            vms.runs = {} if job_of is None else {"job-1": SimpleNamespace(identity=identity)}  # type: ignore[dict-item]
            entry = {"session_id": child, "parent_elsewhere": True, **({"jobs": True} if listed else {})}
            state(found, sessions=[entry])
            await found.controller.remote.report_jobs()
            return [bool(b["jobs"]) for kind, b in await found.ops.outbox() if "jobs" in b]

        assert await reported(apart, listed=False) == []
        assert await reported(great, listed=False) == [True]
        assert await reported(grand, listed=True) == [True]
        assert await reported(None, listed=True) == [True, False]

    run(rig, body)


@pytest.mark.parametrize("where", ["own_vm", "vm_below", "task_vm"])
def test_a_job_from_before_a_restart_of_the_daemon_is_reported_until_its_work_vm_says_it_ended(  # noqa: PLR0915
    rig: Rig, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """ADR-093 addendum PR-5608: the daemon that started the job is gone, so its work VM is asked. Until it answered,
    what the hub lists stays, and an unreadable answer is no end."""

    async def body(env: Any) -> None:  # noqa: PLR0915 - one daemon, asked again and again
        from agent_runner.workvm import manager  # noqa: PLC0415
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.jobs import WorkVmError  # noqa: PLC0415

        found = await setup(env)
        _events, child, _request = await placed_here(found)
        grand = uuid7()
        await sql(
            env,
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, parent_id, depth, state, created_at)"
            " SELECT %s, task_id, org_id, wg_id, vm_id, id, 2, 'suspended', now() FROM runner.session WHERE id = %s",
            grand,
            child,
        )
        task = (await found.stored(child)).task_id
        owner = {"own_vm": child, "vm_below": grand, "task_vm": None}[where]
        old = SimpleNamespace(
            id="wvm-old", scope="task" if owner is None else "session", state="running", task_id=task, session_id=owner
        )
        apart = SimpleNamespace(id="wvm-apart", scope="session", state="running", task_id=task, session_id=uuid7())
        listed_vms = {vm.id: vm for vm in (old, apart)}
        answer: Any = asyncio.get_running_loop().create_future()
        asked: list[str] = []

        async def every(_db: Any, *_states: str) -> list[Any]:
            return list(listed_vms.values())

        async def get(_db: Any, workvm_id: str) -> Any:
            return listed_vms[workvm_id]

        async def jobs(vm: Any) -> list[dict[str, Any]]:
            asked.append(vm.id)
            found_ = await answer if isinstance(answer, asyncio.Future) else answer
            if isinstance(found_, Exception):
                raise found_
            return [{"job_id": "job-old", "state": found_}]

        monkeypatch.setattr(workvm_records, "every", every)
        monkeypatch.setattr(workvm_records, "get", get)
        vms: Any = object.__new__(manager.WorkVms)
        vms.runs, vms.older, vms._jobs = {}, None, jobs
        vms.deps = SimpleNamespace(db=env.pool, log=found.lines.append)
        workvm_service.install(env.context, vms)

        async def reported(*, listed: bool) -> list[bool]:
            """What the device reports in all once the question this look asked is answered."""
            entry = {"session_id": child, "parent_elsewhere": True, **({"jobs": True} if listed else {})}
            state(found, sessions=[entry])
            await found.controller.remote.report_jobs()
            if not isinstance(answer, asyncio.Future) or answer.done():
                while any(one.question is not None for one in vms.older.values()):
                    await asyncio.sleep(0)
            return [bool(b["jobs"]) for _kind, b in await found.ops.outbox() if "jobs" in b]

        assert await reported(listed=True) == []  # asked, no answer yet
        assert await reported(listed=False) == []
        assert vms.older["wvm-old"].question is not None
        answer.set_result(WorkVmError("workvm_unreachable"))
        assert await reported(listed=True) == []
        monkeypatch.setattr(manager, "OLDER_AGAIN_SECONDS", 0.0)
        answer = WorkVmError("workvm_unreachable")
        assert await reported(listed=True) == []
        assert asked == ["wvm-old", "wvm-old"]  # unreadable a second time: one line all the same (below)
        answer = "running"
        assert await reported(listed=True) == []
        assert await reported(listed=False) == [True]
        answer = "exited"
        assert await reported(listed=True) == [True]  # the look that asks still has the last answer
        assert await reported(listed=True) == [True, False]
        count = len(asked)
        assert await reported(listed=False) == [True, False]
        assert set(asked) == {"wvm-old"}
        assert len(asked) == count  # it runs only jobs of this daemon from now on
        assert sum("older_jobs_unknown workvm_id=wvm-old" in line for line in found.lines) == 1

    run(rig, body)


@pytest.mark.parametrize("now", [None, "stopped"])
def test_a_work_vm_from_before_the_daemon_that_runs_no_more_has_no_job_and_is_not_asked(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, now: str | None
) -> None:
    """Its jobs ended with it: once its row is gone (None) or says that it no longer runs, an unreadable answer before
    counts no longer, and the VM is asked neither then nor later."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import manager  # noqa: PLC0415
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415
        from agent_runner.workvm.jobs import WorkVmError  # noqa: PLC0415

        old: Any = SimpleNamespace(id="wvm-old", scope="task", state="running", task_id="task", session_id=None)
        row: Any = old
        asked: list[str] = []
        lines: list[str] = []

        async def get(_db: Any, _workvm_id: str) -> Any:
            return row

        async def jobs(vm: Any) -> list[dict[str, Any]]:
            asked.append(vm.id)
            raise WorkVmError("workvm_unreachable")

        monkeypatch.setattr(workvm_records, "get", get)
        monkeypatch.setattr(manager, "OLDER_AGAIN_SECONDS", 0.0)
        vms: Any = object.__new__(manager.WorkVms)
        vms.runs, vms.older, vms._jobs = {}, {old.id: manager.Older(old)}, jobs
        vms.deps = SimpleNamespace(db=env.pool, log=lines.append)

        assert vms.older_job("task", set()) is None
        await vms.older[old.id].question
        assert vms.older[old.id].runs is True
        row = None if now is None else SimpleNamespace(**{**vars(old), "state": now})
        assert vms.older_job("task", set()) is True  # the look that asks still has the last answer
        await vms.older[old.id].question
        assert vms.older == {}
        assert vms.older_job("task", set()) is False
        assert asked == ["wvm-old"]
        assert sum("older_jobs_unknown" in line for line in lines) == 1

    run(rig, body)


@pytest.mark.parametrize("case", ["no_child_left", "each_child_has_a_job"])
def test_the_tick_forgets_a_work_vm_from_before_the_daemon_that_no_child_asks_for(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """ADR-093 addendum PR-5764: the last placed child left, or each one has a job of this daemon, so nobody asks for
    the VMs of the daemon before. One that is gone leaves the memory with the next look of the tick, 5 s apart."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import manager  # noqa: PLC0415
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415

        found = await setup(env)
        _events, child, _request = await placed_here(found)
        # the VM of a task no child here belongs to: it is never asked for its jobs
        running: list[Any] = [
            SimpleNamespace(id="wvm-old", scope="task", state="running", task_id=uuid7(), session_id=None)
        ]
        looks: list[int] = []

        async def every(_db: Any, *_states: str) -> list[Any]:
            looks.append(len(running))
            return list(running)

        monkeypatch.setattr(workvm_records, "every", every)
        vms: Any = object.__new__(manager.WorkVms)
        vms.runs, vms.older = {}, None
        vms.deps = SimpleNamespace(db=env.pool, log=found.lines.append)
        workvm_service.install(env.context, vms)
        entry: dict[str, Any] = {"session_id": child, "parent_elsewhere": True}
        state(found, sessions=[entry])
        remote_ = found.controller.remote
        await remote_.tick()
        assert set(vms.older) == {"wvm-old"}

        if case == "no_child_left":
            state(found, sessions=[])
        else:
            vms.runs = {"job-1": SimpleNamespace(identity=SimpleNamespace(session_id=child))}
        running.clear()
        await remote_.tick()
        assert set(vms.older) == {"wvm-old"}  # the last look is less than 5 s ago
        monkeypatch.setattr(manager, "OLDER_AGAIN_SECONDS", 0.0)
        await remote_.tick()
        assert vms.older == {}
        await remote_.tick()
        assert looks == [1, 0]  # nothing is left to look for

    run(rig, body)


@pytest.mark.parametrize("begun", [True, False])
def test_a_question_for_a_job_from_before_the_daemon_ends_with_the_loop(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, begun: bool
) -> None:
    """A VM that does not answer keeps no task after the daemon's loop that asked, begun or not."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import manager  # noqa: PLC0415
        from agent_runner.workvm import records as workvm_records  # noqa: PLC0415
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415

        found = await setup(env)
        old: Any = SimpleNamespace(id="wvm-old", scope="task", state="running", task_id="task", session_id=None)
        asked = asyncio.Event()

        async def get(_db: Any, _workvm_id: str) -> Any:
            return old

        async def jobs(_vm: Any) -> list[dict[str, Any]]:
            asked.set()
            await asyncio.Event().wait()
            return []

        monkeypatch.setattr(workvm_records, "get", get)
        vms: Any = object.__new__(manager.WorkVms)
        vms.runs, vms.older, vms._jobs = {}, {old.id: manager.Older(old)}, jobs
        vms.deps = SimpleNamespace(db=env.pool, log=found.lines.append)
        workvm_service.install(env.context, vms)
        assert vms.older_job("task", set()) is None
        question = vms.older[old.id].question
        if begun:
            await asyncio.wait_for(asked.wait(), 5)
        stopping = asyncio.Event()
        stopping.set()
        await found.controller.loop(stopping)
        assert question.cancelled()
        assert vms.older[old.id].question is None

    run(rig, body)


def test_a_jobs_report_never_restates_a_state_older_than_a_transition_before_it(rig: Rig) -> None:
    """Review of #675: the state is read and the report enqueued under the child's row lock, the lock of every
    transition of the session service: a transition under way is waited for and comes first."""

    async def body(env: Any) -> None:
        from agent_runner.sessions import records  # noqa: PLC0415
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.manager import WorkVms  # noqa: PLC0415

        found = await setup(env)
        _events, child, _request = await placed_here(found)
        state(found, sessions=[{"session_id": child, "parent_elsewhere": True}])
        vms = object.__new__(WorkVms)
        vms.older = {}
        vms.runs = {"job-1": SimpleNamespace(identity=SimpleNamespace(session_id=child))}  # type: ignore[dict-item]
        workvm_service.install(env.context, vms)
        session_env = found.ops.kit.session_env
        before = (await found.stored(child)).state
        entered, hold = asyncio.Event(), asyncio.Event()

        async def transition() -> None:
            async with session_env.transaction() as conn:
                moved = await records.advance(conn, session_env.outbox, child, "prompt_delivering", at=session_env.at())
                assert moved is not None
                entered.set()
                await hold.wait()

        moving = asyncio.ensure_future(transition())
        await entered.wait()
        report = asyncio.ensure_future(found.controller.remote.report_jobs())
        await asyncio.sleep(0.3)
        assert not report.done()  # it waits for the transition's row lock
        hold.set()
        await moving
        await report
        items = [b for kind, b in await found.ops.outbox() if kind == "session_transition" and b["session_id"] == child]
        assert [(b["state"], b.get("jobs")) for b in items[-2:]] == [
            ("prompt_delivering", None),
            ("prompt_delivering", True),
        ]
        assert before != "prompt_delivering"

    run(rig, body)


def test_a_hub_without_capacity_move_gets_nothing_of_adr_631(rig: Rig) -> None:
    """Review 2 of #675 (contracts/changes/ADR-631.md, "Compatibility"): to a hub that does not send `capacity_move`
    the runner sends no item `child_prompt` and no `jobs`, starts no child for a parent elsewhere and keeps no
    `operation.params` of other devices."""

    async def body(env: Any) -> None:
        from agent_runner.workvm import service as workvm_service  # noqa: PLC0415
        from agent_runner.workvm.manager import WorkVms  # noqa: PLC0415

        found = await setup(env)
        events = Events(found)
        parent, child, _request = await placed_elsewhere(found)
        state(found, moving=False, remote_children=[listed(child, parent)])
        # an instruction or a stop of a remote child fails before anything is routed
        for op_type in ("subagent.instruct", "subagent.stop"):
            op_id, task = await _instruct(found, parent, child, op_type)
            await task
            op = await found.ops.op(op_id)
            assert (op.state, op.error_code) == ("failed", "upstream_error")
        assert await routed(found) == []
        # no params of another device are kept, nor by a daemon without the controller
        await events.params(uuid7(), "subagent.instruct", {"session_id": child, "prompt": "x"}, parent=parent)
        body_ = {"operation_id": uuid7(), "type": "subagent.instruct", "params": {"session_id": child, "prompt": "x"}}
        sealed = await events.seal("operation.params", session=parent, ref=str(body_["operation_id"]), body=body_)
        async with env.pool.connection() as conn:
            await remote.keep(SimpleNamespace(), conn, sealed)
        assert await env.rows("SELECT count(*) FROM runner.child_params") == [(0,)]
        # a child listed for a parent elsewhere is not started here
        placed = uuid7()
        state(found, moving=False, sessions=[{"session_id": placed, "parent_elsewhere": True, "child_prompts": []}])
        found.controller.remote.place(placed_desired(placed), [], known=False)
        assert placed not in found.controller.remote.placing
        # a start or a hand-over under way when the hub stopped sending it routes nothing
        await found.controller.remote._route(uuid7(), placed, remote.ACCEPTED)
        assert await routed(found) == []
        assert any(f"remote not_routed child_session_id={placed}" in line for line in found.lines)
        # no jobs are reported
        vms = object.__new__(WorkVms)
        vms.runs = {"job-1": SimpleNamespace(identity=SimpleNamespace(session_id=placed))}  # type: ignore[dict-item]
        workvm_service.install(env.context, vms)
        await found.controller.remote.report_jobs()
        assert [b for kind, b in await found.ops.outbox() if kind == "session_transition" and "jobs" in b] == []

    run(rig, body)


# --- the hub's answer ----------------------------------------------------------------------------------------------


def test_the_registration_answer_names_a_child_elsewhere_only_with_true_and_a_child() -> None:
    child = uuid7()
    decision = register.parse_decision({"state": "accepted", "child_session_id": child, "child_elsewhere": True})
    assert (decision.child_session_id, decision.child_elsewhere) == (child, True)
    assert register.parse_decision({"state": "accepted", "child_session_id": child}).child_elsewhere is False
    for wrong in (
        {"state": "accepted", "child_session_id": child, "child_elsewhere": False},
        {"state": "accepted", "child_elsewhere": True},
    ):
        with pytest.raises(ValueError, match="decision"):
            register.parse_decision(wrong)


def test_the_listings_of_the_device_state() -> None:
    assert remote.moving(None) is False
    assert remote.moving({"capacity_move": "junk"}) is False
    assert remote.moving(MOVING) is True
    assert remote.listing(None) == {}
    assert remote.listing({"remote_children": "junk"}) == {}
    assert remote.placed({"sessions": "junk"}) == {}
    assert remote.placed(
        {"sessions": [{"session_id": "a"}, {"session_id": "b", "parent_elsewhere": True}, "junk"]}
    ) == {"b": []}


def test_params_whose_fetch_fails_are_said_and_not_taken(rig: Rig) -> None:
    """ADR-538 section 6a: this device began the workgroup's scope at a position above the listed instruction, does
    not hold its `operation.params` and the hub does not answer the fetch by its operation: it is said
    (`params_fetch_failed`), nothing starts, and the wait of `_late` bounds it as before."""

    async def body(env: Any) -> None:
        found = await setup(env)
        child, request = uuid7(), uuid7()
        prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
        async with env.pool.connection() as conn:
            await conn.execute("INSERT INTO runner.inbox_start (scope_id, start_seq) VALUES (%s, 1000)", (WG,))
        original = env.hub.route

        def down(method: str, target: str, body: Any) -> Any:
            if target.startswith("/v1/device/pull") and f"ref={request}" in target:
                return 503, {"error": "unavailable"}
            return original(method, target, body)

        env.hub.route = down
        await found.controller.reconcile(placed_state(found, child, prompts), Book())
        await asyncio.wait([found.controller.remote.placing[child]])
        assert [t for t in env.hub.targets("/v1/device/pull") if f"ref={request}" in t]
        assert any(
            f"remote params_fetch_failed child_session_id={child} operation_id={request} error=" in line
            for line in found.lines
        )
        assert await env.rows("SELECT id FROM runner.session WHERE id = %s", child) == []

    run(rig, body)


def test_a_request_the_pull_has_not_reached_is_asked_for_by_its_operation(rig: Rig) -> None:
    """2026-12-26: children placed on a device stood `requested` for 20 minutes, since their requests lay behind the
    events of other sessions. The request is fetched by its operation above the scope's cursor and while a pull runs."""

    async def body(env: Any) -> None:
        from agent_runner.inbox.pull import inbox_for  # noqa: PLC0415 - as `remote` does

        found = await setup(env)
        child, request = uuid7(), uuid7()
        prompts = [{"operation_id": request, "params_event_id": uuid7(), "triggered_by": None}]
        inbox = inbox_for(env.context)
        assert inbox is not None
        async with env.pool.connection() as conn:  # the workgroup's scope has begun
            await conn.execute(
                "INSERT INTO runner.inbox_cursor (scope_id, scope_seq) VALUES (%s, 1)"
                " ON CONFLICT (scope_id) DO NOTHING",
                (WG,),
            )
        async with inbox.lock:  # a pull that runs
            await found.controller.reconcile(placed_state(found, child, prompts), Book())
            await asyncio.wait([found.controller.remote.placing[child]], timeout=30)
        asked = [t for t in env.hub.targets("/v1/device/pull") if f"ref={request}" in t]
        assert [("kinds=operation.params" in t, "heads=true" in t) for t in asked] == [(True, False)]
        assert not any("params_fetch_failed" in line for line in found.lines)

    run(rig, body)
