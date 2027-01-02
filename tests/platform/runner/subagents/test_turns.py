"""U-RUN-subagents: full children of a current guest (ADR-088 section 1; 05-runner.md section 13, 03-api.md sections 8.1
and 9) - turns with a `subagent.finished` ping each, follow-up instructions one per turn in the order of creation,
the acting user of a child's turn, suspension of an idle child and resume by the next instruction, `subagent.stop`,
the end with the parent, and `get_subagent_result` about the newest instruction. Driven by guest journal records
through the real handlers, the real pipeline and the contract-checking hub of the RUN-07 kit."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_hub.models import device_state as hub_state
from agent_runner import taskkeys
from agent_runner.billing import pause
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import retry
from agent_runner.operations.extensions import OperationContext, OperationFailed, prechecks
from agent_runner.prompts.resume import REST_S, RESUMED, RETRY, TERMINAL_WAKE
from agent_runner.sessions.records import time_text
from agent_runner.subagents import instructions, results, rules, session_state, store, target_checks, texts, turns
from agent_runner.subagents.controller import GRACE_S, SETTLE_S, Subagents, ping_id
from agent_runner.subagents.instructions import Instruction
from agent_runner.terminal import attached
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.room import Room

from ..operations.kit import OpGuest
from ..reconcile.rig import Rig
from ..sessions.kit import OWNER, deciding
from ..settle import until
from .kit import TASK, SKit, knows_retry, run
from .kit import setup as kit_setup

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
OTHER = "0193000b-0000-7000-8000-00000000000b"
"""Another member who instructs the parent's turn."""


@dataclasses.dataclass
class TurnGuest(OpGuest):
    prompt_errors: list[BaseException] = dataclasses.field(default_factory=list)
    hold: asyncio.Event | None = None
    """When set, a registration waits for it (the guest typed and journaled before the runner sees its answer)."""
    entered: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)

    async def register_prompt(self, sid: str, prompt_id: str, text: str, speaker: str | None = None) -> dict[str, Any]:
        self._call("register_prompt", (sid, prompt_id, text, speaker))
        if self.hold is not None:
            self.entered.set()
            await self.hold.wait()
        if self.prompt_errors:
            raise self.prompt_errors.pop(0)
        return {"state": "registered"}

    def registered(self) -> list[tuple[str, str, str, str | None]]:
        return [value for name, value in self.calls if name == "register_prompt"]


async def setup(env: Any, **options: Any) -> SKit:
    return await kit_setup(env, guest=TurnGuest(), **options)


def guest(found: SKit) -> TurnGuest:
    assert isinstance(found.guest, TurnGuest)
    return found.guest


def controls(found: SKit) -> list[tuple[str, str]]:
    return [value for name, value in found.guest.calls if name == "control"]


async def full_child(found: SKit, parent: str | None = None) -> tuple[str, str, str]:
    """A child that accepted its first instruction (the request): `(parent, child, request operation ID)`."""
    parent = parent or await found.parent()
    child = uuid7()
    op = await found.subagent(parent, child=child)
    assert op.state == "succeeded"
    await found.state(child, "prompt_delivering")
    await found.state(child, "prompt_accepted", prompt_id=op.id)
    return parent, child, op.id


async def turn_ends(found: SKit, child: str, event: str = "Stop") -> None:
    await found.hook(child, event)
    await found.state(child, "idle")


async def settle_turn(found: SKit) -> None:
    """Grace, settle and ping of a turn's end: the controller's ticks with the clock moved in between."""
    await found.tick()
    found.env.clock.now += GRACE_S
    await found.tick()
    found.env.clock.now += SETTLE_S
    await found.tick()


async def result(found: SKit, parent: str, child: str, **arguments: Any) -> dict[str, Any]:
    answer = await found.read(parent, {"session_id": child, **arguments})
    assert answer["status"] == "ok", answer
    assert SCHEMAS.errors("mcp/tools/get_subagent_result.output.json", answer["result"]) == []
    return dict(answer["result"])


async def instruct(
    found: SKit, parent: str, child: str, prompt: str = "Check the tests too.", *, rejected: str | None = None
) -> Any:
    """Request and process a `subagent.instruct`; `rejected`: the runner refuses it locally (the hub then answers
    `rejected` with that code)."""
    if rejected is not None:
        found.ops.hub.decisions.append({"state": "rejected", "error_code": rejected})
    return await found.ops.run(parent, "subagent.instruct", {"session_id": child, "prompt": prompt})


async def stop(found: SKit, parent: str, child: str, *, rejected: str | None = None) -> Any:
    if rejected is not None:
        found.ops.hub.decisions.append({"state": "rejected", "error_code": rejected})
    return await found.ops.run(parent, "subagent.stop", {"session_id": child})


async def stamp(found: SKit, child: str) -> str | None:
    async with found.env.pool.connection() as conn:
        return await acting.stamp(conn, await found.stored(child))


async def instructed_by(found: SKit, parent: str, actor: str) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_actor = %s WHERE id = %s", (actor, parent))


async def rows(found: SKit, child: str) -> list[Instruction]:
    async with found.env.pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT operation_id::text FROM runner.subagent_instruction WHERE child_session_id = %s"
            " ORDER BY created_at, operation_id",
            (child,),
        )
        found_rows = []
        for (operation_id,) in await cursor.fetchall():
            row = await instructions.get(conn, operation_id)
            assert row is not None
            found_rows.append(row)
        return found_rows


def limited(found: SKit, running: int) -> None:
    found.env.context.session_service = found.service
    found.service.env.desired = deciding(
        {
            "limits": {
                "api": 1,
                "subagent_max_depth": 5,
                "subagent_max_running": running,
                "subagent_max_total": 0,
                "subagent_max_runtime_seconds": 0,
            }
        }
    )


def vm_full(found: SKit) -> None:
    """The child's own VM measured full (`vm.room`, through the daemon's VM manager): RAM and CPU used up
    (HOT-32)."""

    async def session_room(_row: Any) -> Room:
        return Room(False, 512, 2048, 1.1, 1.2)

    vars(found.env.context)[vm_tasks.MANAGER_KEY] = SimpleNamespace(
        env=SimpleNamespace(db=found.env.pool, session_room=session_room)
    )


# -- turns -------------------------------------------------------------------------------------------------------------


def test_a_turn_keeps_the_child_running_and_pings_its_parent_once_per_instruction(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        assert await result(found, parent, child) == {"session_id": child, "state": "working", "instruction_id": first}
        await found.output(child, "The change looks good.", "msg_a")
        await turn_ends(found, child)
        # within the settle time the turn's answer is not final yet
        await found.tick()
        found.env.clock.now += GRACE_S
        await found.tick()
        assert await result(found, parent, child) == {"session_id": child, "state": "working", "instruction_id": first}
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert controls(found) == []
        assert (await found.stored(child)).state == "idle"
        assert [(p.parent_session_id, p.child_session_id, p.ping_id) for p in found.pinged] == [
            (parent, child, turns.ping_id(child, first))
        ]
        assert turns.ping_id(child, first) != ping_id(child)
        answer = await result(found, parent, child)
        assert answer == {
            "session_id": child,
            "state": "idle",
            "final_text": "The change looks good.",
            "finished_at": answer["finished_at"],
            "instruction_id": first,
        }
        assert await result(found, parent, child) == answer  # the cached text
        # one ping per turn, also over further ticks
        await found.tick()
        assert len(found.pinged) == 1
        assert any(f"turn_ended child_session_id={child} instruction_id={first}" in line for line in found.lines)

    run(rig, body)


def test_a_follow_up_is_handed_over_with_the_childs_sender_line_and_answered_in_its_own_turn(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "First answer.", "msg_a")
        await turn_ends(found, child)
        await settle_turn(found)
        await instructed_by(found, parent, OTHER)
        op = await instruct(found, parent, child)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "instruction_id": op.id})
        assert op.actor_id == OTHER
        ((sid, prompt_id, text, line),) = guest(found).registered()
        assert (sid, prompt_id, text) == (child, op.id, "Check the tests too.")
        assert line is not None
        assert line.startswith(f"agent.dfx.swiss instruction from: your parent session (session {parent})")
        assert f"(member {OTHER})" in line
        # registered, not accepted: the newest instruction is working, the turn's actor is still the request's
        assert await result(found, parent, child) == {"session_id": child, "state": "working", "instruction_id": op.id}
        assert await stamp(found, child) == OWNER
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        assert await stamp(found, child) == OTHER
        await found.output(child, "Second answer.", "msg_b")
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first), turns.ping_id(child, op.id)]
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("idle", "Second answer.", op.id)
        # after the turn the child keeps that turn's actor
        assert await stamp(found, child) == OTHER
        # a replayed acceptance of the older instruction (the owner's request) brings back no rights
        await found.state(child, "prompt_accepted", prompt_id=first)
        assert await stamp(found, child) == OTHER
        # a repeated execution of a delivered instruction answers the same result
        ctx = OperationContext(env.context, op, await found.stored(parent), op.params, {}, 2, found.ops.kit.session_env)
        assert await found.controller.turns.instruct(ctx) == {"session_id": child, "instruction_id": op.id}
        assert len(guest(found).registered()) == 1

    run(rig, body)


def test_an_instruction_from_a_typed_turn_hands_the_guessed_writer_to_no_child(rig: Rig) -> None:
    """ADR-636 point 5: the parent's turn was typed into its pane, its writer (`OTHER`) only a guess for the audit. The
    instruction's operation names the writer and is stamped typed, but the child's sender line names no person, and
    the child's turn that accepts it - and every operation of that turn - acts for nobody (`turns.passed_on`)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await found.output(child, "First answer.", "msg_a")
        await turn_ends(found, child)
        await settle_turn(found)
        await instructed_by(found, parent, OTHER)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_typed = true WHERE id = %s", (parent,))
        op = await instruct(found, parent, child)
        assert (op.state, op.actor_id, op.actor_typed) == ("succeeded", OTHER, True)
        ((_sid, _prompt_id, _text, line),) = guest(found).registered()
        assert line is not None
        assert line.startswith(f"agent.dfx.swiss instruction from: your parent session (session {parent})")
        assert OTHER not in line
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        assert await stamp(found, child) is None

    run(rig, body)


def test_instructions_are_handed_over_one_per_turn_and_a_queued_one_never_changes_the_running_turns_actor(
    rig: Rig,
) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        a = asyncio.ensure_future(instruct(found, parent, child, "A"))
        await until(lambda: _count(found, child, 2), "instruction A")
        await instructed_by(found, parent, OTHER)
        b = asyncio.ensure_future(instruct(found, parent, child, "B"))
        await until(lambda: _count(found, child, 3), "instruction B")
        _request, row_a, row_b = await rows(found, child)
        assert (row_a.actor_id, row_b.actor_id) == (OWNER, OTHER)
        # the child works on the request: nothing is handed over, the turn's actor stays
        await asyncio.sleep(0.05)
        assert guest(found).registered() == []
        assert await stamp(found, child) == OWNER
        await turn_ends(found, child)
        await until(a.done, "instruction A handed over")
        assert (await a).result == {"session_id": child, "instruction_id": row_a.operation_id}
        assert [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()] == [row_a.operation_id]
        # A is registered but not accepted: B waits
        await asyncio.sleep(0.05)
        assert not b.done()
        await found.state(child, "prompt_accepted", prompt_id=row_a.operation_id)
        assert await stamp(found, child) == OWNER
        await asyncio.sleep(0.05)
        assert not b.done()
        assert await result(found, parent, child) == {
            "session_id": child,
            "state": "working",
            "instruction_id": row_b.operation_id,
        }
        await turn_ends(found, child)
        await until(b.done, "instruction B handed over")
        assert (await b).state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=row_b.operation_id)
        assert await stamp(found, child) == OTHER
        assert first != row_a.operation_id

    run(rig, body)


async def _count(found: SKit, child: str, count: int) -> bool:
    return len(await rows(found, child)) >= count


def test_a_stop_failure_fails_the_child_and_pings_with_the_turns_id(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await turn_ends(found, child, "StopFailure")
        await settle_turn(found)
        assert ("failed", "agent_exited") in await found.ops.kit.transitions(child)
        assert controls(found) == [(child, "stop")]
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        answer = await result(found, parent, child)
        assert answer == {"session_id": child, "state": "failed", "finished_at": answer["finished_at"]}
        # a turn end the guest already failed changes nothing
        row = await found.stored(child)
        found.controller.turns.seen[child] = found.env.clock() - 100
        await found.controller.turns._turn_ended(row, None, child)
        assert controls(found) == [(child, "stop")]

    run(rig, body)


async def failed_at(found: SKit, child: str) -> Any:
    (row,) = await found.env.rows("SELECT failed_at FROM runner.turn_retry WHERE session_id = %s", child)
    return row[0]


def test_a_turn_a_rate_limit_ended_is_continued_and_its_answer_is_the_instructions_result(rig: Rig) -> None:
    """Reviewer subagents failed on the provider's `429` and had to be started again: a child's turn that ended with a
    retryable `StopFailure` stays its instruction's turn - no failure, no ping -, the platform's continuation does not
    bound it, and the continued turn's answer is the result; the parent is pinged once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Looking.", "msg_0", turn=1)
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="rate_limit")
        await settle_turn(found)
        assert ("failed", "agent_exited") not in await found.ops.kit.transitions(child)
        assert found.pinged == []
        # it waits for the next try and does not work, and its answer says so with the beginning of the wait (E-106); a
        # guest whose contracts do not know `cause` reads the state alone
        assert await result(found, parent, child) == {"session_id": child, "state": "idle", "instruction_id": first}
        await knows_retry(found)
        waits = await result(found, parent, child)
        assert "final_text" not in waits
        assert (waits["session_id"], waits["state"], waits["instruction_id"]) == (child, "idle", first)
        since = time_text((await failed_at(found, child)).timestamp())
        assert f"refused the subagent's last request (rate_limit), so it waits since {since};" in waits["cause"]
        continued = retry.prompt_id(child, await failed_at(found, child))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.turn_retry SET continued_at = now(), attempts = 1")
        await found.state(child, "prompt_accepted", prompt_id=continued)
        assert await result(found, parent, child) == {"session_id": child, "state": "working", "instruction_id": first}
        await found.output(child, "The review found no defect.", "msg_a", turn=2)
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == (
            "idle",
            "The review found no defect.",
            first,
        )
        assert await bounds(found, first) == (1, None, "msg_a")

    run(rig, body)


def test_a_refused_sign_in_loses_no_instruction_and_ends_no_child(rig: Rig) -> None:
    """The subagents 01a2cad4-f1f7 and 01a2cad2-db80 of 2026-12-31, 12:04 UTC: their sign-in was refused, each queued
    instruction was handed over at once, refused as well and lost, and the last refusal ended them with `agent_exited`.
    Now nothing is handed over while the refused turn waits; once it was continued and answered, the queue goes on."""

    async def body(env: Any) -> None:
        found = await setup(env)
        await knows_retry(found)
        schedule = {"waits": [{"after_s": 10, "spread_s": 60}], "attempts": {"authentication_failed": 515}}
        fallback = {"api": 6, "retry": {**schedule, "worked_s": 900, "pace": {"answer_s": 60, "refused_s": 300}}}
        session_env = found.ops.kit.session_env
        session_env.desired = {**(session_env.desired or {}), "model_fallback": fallback}
        parent, child, first = await full_child(found)
        a = asyncio.ensure_future(instruct(found, parent, child, "A"))
        await until(lambda: _count(found, child, 2), "instruction A")
        b = asyncio.ensure_future(instruct(found, parent, child, "B"))
        await until(lambda: _count(found, child, 3), "instruction B")
        _request, row_a, row_b = await rows(found, child)
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="authentication_failed")
        await settle_turn(found)
        await asyncio.sleep(0.05)
        assert guest(found).registered() == []
        assert (a.done(), b.done()) == (False, False)
        assert ("failed", "agent_exited") not in await found.ops.kit.transitions(child)
        assert found.pinged == []
        waits = await result(found, parent, child)
        assert waits["state"] == "idle"
        assert "until a person signs in again" in waits["cause"]
        continued = retry.prompt_id(child, await failed_at(found, child))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.turn_retry SET continued_at = now(), attempts = 1")
        await found.state(child, "prompt_accepted", prompt_id=continued)
        await found.output(child, "The first answer.", "msg_a", turn=2)
        await turn_ends(found, child)
        await until(a.done, "instruction A handed over")
        assert [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()] == [row_a.operation_id]
        await found.state(child, "prompt_accepted", prompt_id=row_a.operation_id)
        await turn_ends(found, child)
        await until(b.done, "instruction B handed over")
        assert guest(found).registered()[-1][1] == row_b.operation_id
        assert ((await a).state, (await b).state) == ("succeeded", "succeeded")
        assert first not in (row_a.operation_id, row_b.operation_id)

    run(rig, body)


def test_a_rate_limited_turn_the_platform_gives_up_fails_the_child_as_before(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, attempts, due_at)"
                " VALUES (%s, 'rate_limit', now(), %s, now())",
                (child, retry.LIMIT_ATTEMPTS),
            )
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error="rate_limit")
        await settle_turn(found)
        assert ("failed", "agent_exited") in await found.ops.kit.transitions(child)
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        assert await found.env.rows("SELECT 1 FROM runner.turn_retry WHERE session_id = %s", child) == []
        answer = await result(found, parent, child)
        assert answer == {"session_id": child, "state": "failed", "finished_at": answer["finished_at"]}

    run(rig, body)


def test_a_child_whose_login_was_refused_keeps_its_turn_and_its_waiting_instructions(rig: Rig) -> None:
    """A renewal revokes the former access token at once: a child whose turn ended on the refused login neither fails
    nor hands the next instructions to the dead token. They wait until the continued turn has ended."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        waiting = asyncio.ensure_future(instruct(found, parent, child, "A"))
        await until(lambda: _count(found, child, 2), "instruction A")
        found.service.env.desired = deciding({"model_fallback": hub_state.fallback()})  # the hub orders it
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error=retry.LOGIN_REFUSED)
        await settle_turn(found)
        await asyncio.sleep(0.05)
        assert ("failed", "agent_exited") not in await found.ops.kit.transitions(child)
        assert found.pinged == []
        assert not waiting.done()
        assert guest(found).registered() == []
        # the continuation runs on an access that works: its answer is the first instruction's, then A follows
        continued = retry.prompt_id(child, await failed_at(found, child))
        await found.state(child, "prompt_accepted", prompt_id=continued)
        await found.output(child, "Done after all.", "msg_a", turn=2)
        await turn_ends(found, child)
        await until(waiting.done, "instruction A handed over")
        handed = await waiting
        assert handed.state == "succeeded"
        assert [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()] == [handed.id]
        assert (await rows(found, child))[0].operation_id == first

    run(rig, body)


def test_a_child_whose_login_was_refused_fails_as_before_without_the_hubs_schedule(rig: Rig) -> None:
    """An older hub orders no continuation after a refused login, so the runner makes none (KONZEPT E-76)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        _parent, child, first = await full_child(found)
        found.service.env.desired = deciding({"model_fallback": {"api": 5}})
        await found.hook(child, "StopFailure")
        await found.state(child, "idle", stop_error=retry.LOGIN_REFUSED)
        await settle_turn(found)
        assert ("failed", "agent_exited") in await found.ops.kit.transitions(child)
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]

    run(rig, body)


def test_a_wait_ends_with_the_turn(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Done.", "msg_a")
        controller = found.controller
        original = controller.sleep
        waited: list[float] = []

        async def sleep(seconds: float) -> None:
            waited.append(seconds)
            await original(seconds)
            if len(waited) == 1:
                await turn_ends(found, child)
                await settle_turn(found)

        controller.sleep = sleep
        answer = await result(found, parent, child, wait_seconds=30)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("idle", "Done.", first)

    run(rig, body)


# -- suspend and resume ------------------------------------------------------------------------------------------------


def test_an_idle_child_is_suspended_and_resumed_by_its_next_instruction(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, first = await full_child(found)
        await found.output(child, "Answer.", "msg_a")
        await turn_ends(found, child)
        await settle_turn(found)
        assert controls(found) == []
        found.env.clock.now += 60
        await found.tick()
        assert controls(found) == [(child, "suspend")]
        assert (await found.stored(child)).state == "suspended"
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("suspended", "Answer.", first)
        # resuming makes it run again: no number of running children (an older hub's `subagent_max_running` is read
        # past, ADR-075 addendum 2) and no refusal although the child's own VM is measured full (HOT-32: running work)
        _other_parent, _busy, _ = await full_child(found, await found.parent(2))
        limited(found, running=1)
        vm_full(found)
        creates_before = len([1 for name, _ in found.guest.calls if name == "create_session"])
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        resumes = [value for name, value in found.guest.calls if name == "create_session"][creates_before:]
        (request,) = resumes
        assert (request["session_id"], request["parent_session_id"], request["depth"]) == (child, parent, 1)
        assert request["harness"]["context_markdown"].endswith(
            "you keep running and receive further instructions until your main agent stops you; you may request"
            " further subagents only via `subagent.request`."
        )
        assert request["limits"]["runtime_max_sec"] == 8 * 3600
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
        assert [prompt_id for _s, prompt_id, _t, _l in guest(found).registered()] == [op.id]

    run(rig, body)


def test_a_suspension_waits_for_a_pending_instruction_and_a_refusing_or_unreachable_guest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        turns_of = found.controller.turns
        found.env.clock.now += 60
        # the guest refuses (a turn started meanwhile): counted again from now
        found.guest.fail["control"] = GuestRefused("control", 409, "state_conflict")
        await found.tick()
        assert found.controller.idle_since[child] == found.env.clock()
        assert any(f"suspend_refused child_session_id={child}" in line for line in found.lines)
        # unreachable: tried again later
        found.guest.fail["control"] = GuestUnreachable("x")
        found.env.clock.now += 60
        await found.tick()
        assert any(f"suspend_retry child_session_id={child}" in line for line in found.lines)
        del found.guest.fail["control"]
        # an instruction was handed over meanwhile: no suspension
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        row = await found.stored(child)
        await turns_of._suspend(row)
        assert (await found.stored(child)).state == "idle"
        assert not turns_of.due(row, (await rows(found, child))[-1], 10**6)
        # a child whose VM does not run is not suspended
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        await turn_ends(found, child)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.vm_id,))
        await turns_of._suspend(await found.stored(child))
        assert (await found.stored(child)).state == "idle"

    run(rig, body)


def test_a_child_with_an_attached_terminal_is_not_suspended_and_its_turn_still_ends(rig: Rig) -> None:
    """KONZEPT E-56, change of 2026-12-04: while a person's terminal is on a child's pane, the idle suspension leaves it
    alone and its idle time counts from when the last terminal left - as for a main session; the end of its turn is
    still handled and pinged to the parent at once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        _parent, child, first = await full_child(found)
        with attached.held(child):
            await turn_ends(found, child)
            await settle_turn(found)
            assert any(f"turn_ended child_session_id={child} instruction_id={first}" in line for line in found.lines)
            found.env.clock.now += 3600
            await found.tick()
            assert controls(found) == []
            # a suspension the tick decided before the person came is not carried out either
            await found.controller.turns._suspend(await found.stored(child))
            assert controls(found) == []
        await found.tick()  # the person just left: the rest counts from now
        assert (await found.stored(child)).state == "idle"
        found.env.clock.now += 59
        await found.tick()
        assert (await found.stored(child)).state == "idle"
        found.env.clock.now += 1
        await found.tick()
        assert controls(found) == [(child, "suspend")]
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_a_child_whose_end_is_held_is_neither_suspended_nor_resumed(rig: Rig) -> None:
    """ADR-088 amendment PR-5819: the hub holds a child whose job is done `stopping` while a job keeps its end, and
    refuses its `suspended` and `resuming`. The idle suspension leaves it alone, by the hub's listing and by what this
    daemon found itself; the end of its turn is still handled, and a wake does nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        _parent, child, first = await full_child(found)
        turns_of = found.controller.turns
        kept_end = {"session_id": child, "state": "stopping", "end_keeps_jobs": True}
        found.service.env.desired = deciding({"sessions": [kept_end]})
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        found.env.clock.now += 3600
        await found.tick()
        await turns_of._suspend(await found.stored(child))  # one the tick decided before the order came
        found.service.env.desired = deciding()
        turns_of.end_waits = {child}
        await found.tick()
        await turns_of.rest_waiting(await found.stored(child))
        assert controls(found) == []
        assert (await found.stored(child)).state == "idle"
        # no end is ordered any more: suspended as every idle child
        turns_of.end_waits = set()
        await found.tick()
        assert controls(found) == [(child, "suspend")]
        assert (await found.stored(child)).state == "suspended"
        turns_of.end_waits = {child}
        calls = len(found.guest.calls)
        assert await turns_of.wake_child(child) is None
        assert len(found.guest.calls) == calls
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_a_suspended_child_is_woken_for_a_terminal(rig: Rig) -> None:
    """A window opened on a suspended child resumes it without an instruction (`Turns.wake_child`), with the child's
    limits and harness line as its next instruction would; nothing else is woken."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        turns_of = found.controller.turns
        assert await turns_of.wake_child(child) is None  # working: nothing to wake
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        creates_before = len([1 for name, _ in found.guest.calls if name == "create_session"])
        assert await turns_of.wake_child(child) == RESUMED
        (request,) = [value for name, value in found.guest.calls if name == "create_session"][creates_before:]
        assert (request["session_id"], request["parent_session_id"], request["depth"]) == (child, parent, 1)
        assert request["limits"]["runtime_max_sec"] == 8 * 3600
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
        assert any(f"woken child_session_id={child} outcome={RESUMED}" in line for line in found.lines)
        assert guest(found).registered() == []  # no instruction was typed
        assert await turns_of.wake_child(parent) is None  # a main session: the prompt delivery wakes it
        assert await turns_of.wake_child(str(uuid7())) is None
        # its resume tells the hub why: a child waiting at a person's terminal is no stalled delivery
        assert ("resuming", TERMINAL_WAKE) in await found.ops.kit.transitions(child)

    run(rig, body)


def test_a_woken_child_nobody_types_into_is_suspended_again_after_the_idle_time(rig: Rig) -> None:
    """A child woken for a window is `idle` once its agent is ready (`sessions.journal`: a person's terminal is
    connecting): while the person is on its pane it stays, and once nobody is, the controller suspends it after the
    idle time again; its last turn was handled before, so nothing is pinged again."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        pinged = list(found.pinged)
        with attached.held(child):
            assert await found.controller.turns.wake_child(child) == RESUMED
            assert (await found.stored(child)).resume_reason == TERMINAL_WAKE
            await found.state(child, "agent_starting")
            await found.state(child, "prompt_delivering")
            assert (await found.stored(child)).state == "idle"
            found.env.clock.now += 3600
            await found.tick()
            assert (await found.stored(child)).state == "idle"
        await found.tick()  # the person just left: the rest counts from now
        found.env.clock.now += 60
        await found.tick()
        assert controls(found)[-1] == (child, "suspend")
        assert (await found.stored(child)).state == "suspended"
        assert found.pinged == pinged
        # its next resume is for an instruction: no wake for a terminal any more
        assert (await instruct(found, parent, child)).state == "succeeded"
        assert (await found.stored(child)).resume_reason is None

    run(rig, body)


def test_a_child_whose_instruction_the_guest_refuses_leaves_resuming(rig: Rig) -> None:
    """The child is resumed for an instruction the guest then refuses: `idle` once its agent is ready, and suspended
    again after the idle time. Red before: it stayed `resuming` until the hub's watchdog ended it. A child whose
    instruction is not accepted yet stays `resuming`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        guest(found).prompt_errors = [GuestRefused("register_prompt", 422, "prompt_invalid")]
        assert (await instruct(found, parent, child)).state == "failed"
        await found.state(child, "prompt_delivering")
        await found.tick()
        assert (await found.stored(child)).state == "resuming"
        found.env.clock.now += REST_S
        await found.tick()
        assert (await found.stored(child)).state == "idle"
        await found.tick()
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        # the next instruction is taken, and its acceptance is awaited
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        await found.state(child, "prompt_delivering")
        await found.tick()
        found.env.clock.now += REST_S
        await found.tick()
        assert (await found.stored(child)).state == "resuming"
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        assert (await found.stored(child)).state == "working"

    run(rig, body)


def test_an_instruction_the_agent_did_not_take_ends_without_a_turn(rig: Rig) -> None:
    """The guest registers the instruction and reports later that it could not type it (`delivery_failed`): the child
    rests, its parent is pinged and reads that the instruction has no answer - not the answer of the turn before -, and
    the next instruction is handed over. Red before: the child stayed `resuming` and the next instruction waited."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await found.output(child, "The earlier answer.", "msg_a")
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        await found.state(child, "prompt_delivering")
        # text nobody registered, and an unknown prompt, end nothing
        await found.state(child, "prompt_refused", reason="unregistered", prompt_id=op.id)
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=uuid7())
        assert (await rows(found, child))[-1].ended_at is None
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=op.id)
        refused = (await rows(found, child))[-1]
        assert refused.not_taken
        # the answer to the registration was lost and arrives as a failure only now: nothing is registered again
        async with env.pool.connection() as conn:
            await instructions.undelivered(conn, op.id)
        assert (await rows(found, child))[-1] == refused
        # an operation taken up again after a restart does not register it a second time
        kit = found.ops.kit.session_env
        again = OperationContext(env.context, op, await found.stored(parent), op.params, {}, 2, kit, resumed=True)
        assert await found.controller.turns.instruct(again) == {"session_id": child, "instruction_id": op.id}
        assert len(guest(found).registered()) == 1
        await found.tick()
        found.env.clock.now += REST_S
        await found.tick()
        assert (await found.stored(child)).state == "idle"
        await settle_turn(found)
        assert found.pinged[-1].ping_id == turns.ping_id(child, op.id)
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"]) == ("idle", f"{texts.NOT_TAKEN} {texts.AGAIN}")
        # a child that ended takes no instruction any more
        ended = dataclasses.replace(await found.stored(child), state="stopped")
        assert await found.controller.turns._text("-", ended, refused) == texts.NOT_TAKEN
        assert answer["instruction_id"] == op.id
        # the next instruction gets its turn and its own answer
        later = await instruct(found, parent, child)
        assert later.state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=later.id)
        assert (await found.stored(child)).state == "working"

    run(rig, body)


def test_an_instruction_taken_after_a_refusal_has_its_own_answer(rig: Rig) -> None:
    """The runner restarted and registered an instruction again before it read that the guest had refused it: the child
    then accepts it, and the turn is the instruction's. Red before: the parent read that it was not taken while the
    child worked on it, and never got the answer."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        op = await instruct(found, parent, child)
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=op.id)
        await settle_turn(found)  # the parent may have been told already
        assert (await result(found, parent, child))["final_text"].startswith(texts.NOT_TAKEN)
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        row = (await rows(found, child))[-1]
        assert (row.not_taken, row.ended_at) == (False, None)
        assert (await result(found, parent, child))["state"] == "working"
        await found.output(child, "Done after all.", "msg_b", turn=2)
        await turn_ends(found, child)
        await settle_turn(found)
        assert (await result(found, parent, child))["final_text"] == "Done after all."
        assert (await rows(found, child))[-1].result_message == "msg_b"
        # a refusal of a turn that began changes nothing
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=op.id)
        assert not (await rows(found, child))[-1].not_taken

    run(rig, body)


def test_the_parent_is_told_of_an_instruction_not_taken_when_the_vm_stops_before_the_child_rests(rig: Rig) -> None:
    """The child goes from `resuming` to `suspended` without being `idle`: its parent is pinged once all the same."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        op = await instruct(found, parent, child)
        await found.state(child, "prompt_delivering")
        await found.state(child, "prompt_refused", reason="delivery_failed", prompt_id=op.id)
        await found.tick()
        async with env.pool.connection() as conn:
            vm_id = (await found.stored(child)).vm_id
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (vm_id,))
        found.env.clock.now += REST_S
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        for _ in range(3):
            await settle_turn(found)
        assert [ping.ping_id for ping in found.pinged].count(turns.ping_id(child, op.id)) == 1
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_a_child_held_by_a_credit_or_model_pause_is_not_woken(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Like a main session (`Deliverer.wake_session`): while the organization's credit is used up or a model pause
    holds the child, a window wakes nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        _parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        monkeypatch.setattr(pause, "deferred", lambda _env, _session: True)
        assert await found.controller.turns.wake_child(child) is None
        assert (await found.stored(child)).state == "suspended"

    run(rig, body)


def test_a_wake_that_must_be_tried_again_leaves_the_child_suspended(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wake that must be tried again (`RETRY`) before its request went to the guest (`Resumer.unsent`) puts the child
    back to `suspended`: only a window drives a wake, so a child left `resuming` after the window closed would wait for
    the hub's watchdog to end it. A `RETRY` after the request went out keeps `resuming` - the guest may have taken it
    and started the agent with only its answer lost, and its ready report makes the child `idle`; so does an unsent
    `RETRY` of a child that was `resuming` already. The next window wakes it as any suspended child; a `RETRY` that
    left the row in another state changes nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        _parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        turns_of = found.controller.turns
        # nothing reached the guest: back to `suspended`
        found.guest.fail["health"] = GuestUnreachable("x")
        assert await turns_of.wake_child(child) == RETRY
        assert child in turns_of.resumer.unsent
        stored = await found.stored(child)
        assert (stored.state, stored.resume_reason) == ("suspended", None)
        moves = [state for state, _reason in await found.ops.kit.transitions(child)]
        assert moves[-2:] == ["resuming", "suspended"]
        del found.guest.fail["health"]
        # the create went out and only its answer is missing: the child stays `resuming` for the guest's ready report
        found.guest.fail["create_session"] = GuestUnreachable("x")
        assert await turns_of.wake_child(child) == RETRY
        assert child not in turns_of.resumer.unsent
        stored = await found.stored(child)
        assert (stored.state, stored.resume_reason) == ("resuming", TERMINAL_WAKE)
        # the next window's wake reaches no guest at all: the row was `resuming` before it, so the earlier request
        # may still start the agent - the child is not put back to `suspended` under a running agent
        found.guest.fail["health"] = GuestUnreachable("x")
        transitions = await found.ops.kit.transitions(child)
        assert await turns_of.wake_child(child) == RETRY
        assert child in turns_of.resumer.unsent
        stored = await found.stored(child)
        assert (stored.state, stored.resume_reason) == ("resuming", TERMINAL_WAKE)
        assert await found.ops.kit.transitions(child) == transitions
        del found.guest.fail["health"]
        del found.guest.fail["create_session"]
        await found.state(child, "agent_starting")
        await found.state(child, "prompt_delivering")
        assert (await found.stored(child)).state == "idle"
        # a retry noted as unsent that did not move the row (it is not `resuming`) leaves it as it is
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (child,))

        async def retry(session: Any, _amend: Any = None, _reason: Any = None, *, waits_for_room: bool = False) -> str:
            assert not waits_for_room
            turns_of.resumer.unsent.add(session.id)
            return RETRY

        monkeypatch.setattr(turns_of.resumer, "resume", retry)
        before = await found.ops.kit.transitions(child)
        assert await turns_of.wake_child(child) == RETRY
        assert (await found.stored(child)).state == "suspended"
        assert await found.ops.kit.transitions(child) == before

    run(rig, body)


def test_a_turn_typed_at_once_after_the_instruction_neither_replaces_nor_holds_back_its_result(rig: Rig) -> None:
    """A person types into the child's pane at once after its instruction's turn ended, before the end was handled
    (inside `GRACE_S` and the settle time), even before the guest wrote the instruction's last message: the result is
    still the instruction's answer - the last message of its own transcript turn -, and the parent is pinged for it
    while the typed turn still runs, not after it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Looking.", "msg_0", turn=1)
        await turn_ends(found, child)
        # typed at once: its acceptance is journaled before the guest wrote the instruction's last message
        await found.state(child, "prompt_accepted", prompt_id=str(uuid7()))
        await found.output(child, "Answer.", "msg_a", turn=1)
        await found.output(child, "Typed answer, still running.", "msg_b", turn=2)
        assert (await found.stored(child)).state == "working"
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Answer.", first)
        found.controller.turns.texts.clear()
        assert (await result(found, parent, child))["final_text"] == "Answer."
        await settle_turn(found)  # handled once: no second ping while the typed turn runs on
        assert len(found.pinged) == 1
        # the end handled with the tick's older row of the instruction: the row is read again, the result stays
        turns_of = found.controller.turns
        (newest,) = await rows(found, child)
        key = turns_of.key(child, newest)
        turns_of.turned.discard(key)
        turns_of.texts.clear()
        stale = dataclasses.replace(newest, turn_floor=None, turn_ceiling=None, result_message=None)
        await turns_of._turn_ended(await found.stored(child), stale, key)
        assert turns_of.texts[key] == "Answer."

    run(rig, body)


def test_an_instruction_accepted_before_the_turn_before_wrote_its_message_keeps_its_own_answer(rig: Rig) -> None:
    """The parent instructs again while the child is still working: the guest hands the next instruction over about
    half a second after `idle`, before it wrote the previous turn's only message. The turn count goes by the prompts as
    well as the messages, so the next instruction's floor is the next turn and its result its own answer."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        await found.output(child, "Answer A.", "msg_a", turn=1)  # the turn before, written late
        await found.output(child, "Answer B.", "msg_b", turn=2)
        await turn_ends(found, child)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Answer B.", op.id)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT turn_floor, result_message FROM runner.subagent_instruction WHERE operation_id = %s", (op.id,)
            )
            assert await cur.fetchone() == (2, "msg_b")
        assert (await found.stored(child)).prompt_turn == 2

    run(rig, body)


async def bounds(found: SKit, operation_id: str) -> tuple[Any, ...]:
    (row,) = await found.env.rows(
        "SELECT turn_floor, turn_ceiling, result_message FROM runner.subagent_instruction WHERE operation_id = %s",
        operation_id,
    )
    return row


def test_a_turn_number_that_rises_inside_the_instructions_turn_keeps_its_last_message(rig: Rig) -> None:
    """The guest counts every user entry with text, also one inside a turn such as the summary of a compaction, so the
    turn number may rise while one instruction runs: its result is still its last message, the newest one below the
    turn of the next prompt the child accepted - also when a person types at once after it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        # a repeated acceptance of the instruction's own prompt does not bound it
        await found.state(child, "prompt_accepted", prompt_id=first)
        await found.output(child, "Working.", "msg_0", turn=1)
        await found.output(child, "Final answer.", "msg_a", turn=2)
        await turn_ends(found, child)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Final answer.", first)
        assert await bounds(found, first) == (1, None, "msg_a")
        # the next instruction rises inside its turn too, and a person types at once after it
        op = await instruct(found, parent, child)
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        await found.output(child, "Working again.", "msg_1", turn=3)
        await found.output(child, "Second answer.", "msg_b", turn=4)
        await turn_ends(found, child)
        await found.state(child, "prompt_accepted", prompt_id=str(uuid7()))  # typed at once
        await found.output(child, "Typed answer.", "msg_c", turn=5)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Second answer.", op.id)
        # the repeated acceptance counted a turn as well (2): the next instruction's turns are 3 and up, below the typed
        # prompt's 5, and its acceptance bounded the first instruction, whose kept message stays
        assert await bounds(found, op.id) == (3, 5, "msg_b")
        assert await bounds(found, first) == (1, 3, "msg_a")

    run(rig, body)


def test_a_turn_count_that_began_again_keeps_the_instructions_answer(rig: Rig) -> None:
    """The guest counts the turns of one agent start only, in the transcript file it reads: after a resume that
    followed a `/clear` in the pane it counts from 1 again, below the instruction's floor. A person types at once after
    the instruction's turn: its result is still its answer - the child's newest message when the typed prompt was
    accepted -, not the typed turn's answer and not an empty text."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "First answer.", "msg_a", turn=5)
        await turn_ends(found, child)
        await settle_turn(found)
        op = await instruct(found, parent, child)
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        await found.output(child, "Second answer.", "msg_b", turn=1)  # the count began again
        await turn_ends(found, child)
        await found.state(child, "prompt_accepted", prompt_id=str(uuid7()))  # typed at once
        await found.output(child, "Typed answer.", "msg_c", turn=2)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Second answer.", op.id)
        assert await bounds(found, op.id) == (6, 7, "msg_b")
        assert await bounds(found, first) == (1, 6, "msg_a")

    run(rig, body)


def test_a_turn_end_whose_result_could_not_be_kept_is_handled_on_the_next_tick(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading and keeping the result fails once (a busy store): the end stays unhandled, so the next tick keeps the
    result and pings the parent - the end is not marked handled before its result is kept."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Answer.", "msg_a")
        await turn_ends(found, child)
        real = results.final
        calls: list[int] = []

        async def failing_once(*args: Any, **kwargs: Any) -> tuple[str, str | None]:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("store busy")
            found_result: tuple[str, str | None] = await real(*args, **kwargs)
            return found_result

        monkeypatch.setattr(results, "final", failing_once)
        await settle_turn(found)
        assert any(f"end_failed child_session_id={child} error=RuntimeError" in line for line in found.lines)
        assert found.pinged == []
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        assert await bounds(found, first) == (1, None, "msg_a")
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Answer.", first)

    run(rig, body)


def test_an_instruction_whose_turn_wrote_no_text_has_no_answer_once_a_typed_turn_followed(rig: Rig) -> None:
    """An instruction's turn that wrote no text at all, then a turn typed into the pane: the typed answer is not its
    result; its result is empty and no message is kept for it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await turn_ends(found, child)
        await found.state(child, "prompt_accepted", prompt_id=str(uuid7()))
        await found.output(child, "Typed answer.", "msg_b", turn=2)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("", first)
        assert await bounds(found, first) == (1, 2, None)

    run(rig, body)


def test_a_last_message_that_comes_after_the_turns_end_is_its_result(rig: Rig) -> None:
    """The guest writes a turn's last assistant message only after the transcript was quiet, so it may come after the
    `idle` record: the result is fixed once the turn's records settled, from that last message - not from the one
    before it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Looking.", "msg_0")
        await turn_ends(found, child)
        await found.output(child, "The answer.", "msg_a")
        async with env.pool.connection() as conn:  # the floor of the first instruction: its messages from turn 1 on
            cur = await conn.execute(
                "SELECT turn_floor FROM runner.subagent_instruction WHERE operation_id = %s", (first,)
            )
            assert await cur.fetchone() == (1,)
        await settle_turn(found)
        found.controller.turns.texts.clear()
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("The answer.", first)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT result_message FROM runner.subagent_instruction WHERE operation_id = %s", (first,)
            )
            assert await cur.fetchone() == ("msg_a",)

    run(rig, body)


def test_a_turn_typed_into_the_pane_is_never_the_result_of_the_instruction(rig: Rig) -> None:
    """KONZEPT E-56, change of 2026-12-04: a person types into the child's pane after its instruction's turn ended
    and before the parent read the result: the parent still gets its instruction's answer - read at the turn's end,
    and after a restart of the daemon only from the records up to that end."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "Answer.", "msg_a")
        await turn_ends(found, child)
        await settle_turn(found)
        await found.state(child, "prompt_accepted", prompt_id=str(uuid7()))  # text typed into the pane
        await found.output(child, "Typed answer.", "msg_b", turn=2)
        await turn_ends(found, child)
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Answer.", first)
        async with env.pool.connection() as conn:  # the message's ID is kept in the clear, its text only sealed
            cur = await conn.execute(
                "SELECT result_message FROM runner.subagent_instruction WHERE operation_id = %s", (first,)
            )
            assert await cur.fetchone() == ("msg_a",)
        found.controller.turns.texts.clear()  # a restarted daemon has nothing cached
        answer = await result(found, parent, child)
        assert (answer["final_text"], answer["instruction_id"]) == ("Answer.", first)
        # the child ends: its result is still its newest instruction's answer
        assert (await stop(found, parent, child)).state == "succeeded"
        await found.tick()
        found.env.clock.now += SETTLE_S
        await found.tick()
        found.controller.turns.texts.clear()
        ended = await result(found, parent, child)
        assert (ended["state"], ended["final_text"]) == ("stopped", "Answer.")

    run(rig, body)


async def kept_text(found: SKit, operation_id: str) -> str | None:
    """The sealed result text the store keeps with an instruction."""
    [(sealed,)] = await found.env.rows(
        "SELECT final_text FROM runner.subagent_instruction WHERE operation_id = %s", operation_id
    )
    return None if sealed is None else str(sealed)


async def drafts_pruned(found: SKit) -> None:
    """No draft of the child is read any more, as after the retention pruned them an hour after their acknowledgement
    (`sync.outbox.prune`): the drafts are moved before the child's creation, below which none is read
    (`results.drafts`), so the numbering of the outbox stays."""
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.outbox_held SET created_at = created_at - interval '10 years'")
        await conn.execute("UPDATE runner.outbox SET created_at = created_at - interval '10 years'")


def test_the_result_of_a_handled_turn_outlasts_the_outbox_the_daemon_and_the_child(rig: Rig) -> None:
    """ADR-088 amendment PR-5819 (step 3 of #5806): the answer was read from the outbox drafts, which the retention
    prunes an hour after their acknowledgement, so a result read later was empty. The text is kept with the instruction
    when the end of its turn is handled, sealed with the task's key: it is answered after the drafts are gone, by a
    daemon that handles the end again after a restart, and after the child ended; once the task's key is destroyed (the
    wipe of a closed task, ADR-776) nothing opens it."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "A secret answer.", "msg_a")
        await turn_ends(found, child)
        assert await kept_text(found, first) is None  # the end is not handled yet
        await settle_turn(found)
        sealed = await kept_text(found, first)
        assert sealed is not None
        assert "secret" not in sealed
        await drafts_pruned(found)
        turns_of = found.controller.turns
        turns_of.texts.clear()  # a restarted daemon has nothing cached
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("idle", "A secret answer.", first)
        # the restarted daemon handles the end again: the kept text, not the empty one of the pruned drafts
        (newest,) = await rows(found, child)
        key = turns_of.key(child, newest)
        turns_of.turned.discard(key)
        turns_of.texts.clear()
        await turns_of._turn_ended(await found.stored(child), newest, key)
        assert turns_of.texts[key] == "A secret answer."
        assert await kept_text(found, first) == sealed  # the first kept text stays
        # the child ends: its result is still there
        assert (await stop(found, parent, child)).state == "succeeded"
        await found.tick()
        found.env.clock.now += SETTLE_S
        await found.tick()
        turns_of.texts.clear()
        ended = await result(found, parent, child)
        assert (ended["state"], ended["final_text"], ended["instruction_id"]) == ("stopped", "A secret answer.", first)
        # the task's key is gone: the kept text opens no more, and no draft is left
        stored = await found.stored(child)
        assert taskkeys.current().destroy(stored.task_id)
        async with env.pool.connection() as conn:
            assert await results.kept(conn, stored.task_id, first) is None
        turns_of.texts.clear()
        assert await turns_of._text(key, stored, newest) == ""

    run(rig, body)


def test_a_child_stopped_within_its_turn_keeps_its_text(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A child stopped before the end of its turn was handled: its text is kept once its end settled, so the answer
    outlasts the outbox drafts. A store that fails then holds back neither the ping nor the next try."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "So far.", "msg_a")
        assert (await stop(found, parent, child)).state == "succeeded"
        assert (await found.stored(child)).state == "stopped"
        real = results.final
        calls: list[int] = []

        async def failing(*args: Any, **kwargs: Any) -> tuple[str, str | None]:
            calls.append(1)
            if len(calls) <= 3:
                raise RuntimeError("store busy")
            found_result: tuple[str, str | None] = await real(*args, **kwargs)
            return found_result

        monkeypatch.setattr(results, "final", failing)
        await found.tick()
        assert await kept_text(found, first) is None  # its last records may still come
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        for _ in range(2):  # the store still fails: tried by every tick, written once
            await found.tick()
        said = f"result_not_kept child_session_id={child} error=RuntimeError"
        assert sum(said in line for line in found.lines) == 1
        assert len(calls) == 3
        assert found.controller.turns.unkept == {child}
        assert await kept_text(found, first) is None
        for _ in range(2):  # kept by the next tick, once
            await found.tick()
        assert found.controller.turns.unkept == set()
        assert len(calls) == 4
        assert len(found.pinged) == 1
        sealed = await kept_text(found, first)
        assert sealed is not None
        assert "So far" not in sealed
        await drafts_pruned(found)
        found.controller.turns.texts.clear()
        ended = await result(found, parent, child)
        assert (ended["state"], ended["final_text"], ended["instruction_id"]) == ("stopped", "So far.", first)

    run(rig, body)


def test_a_child_stopped_before_it_accepted_its_instruction_keeps_no_text(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child)
        assert (await stop(found, parent, child)).state == "succeeded"
        await found.tick()
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert len(found.pinged) == 1
        assert await kept_text(found, op.id) is None
        assert found.controller.turns.unkept == set()

    run(rig, body)


def test_a_turn_that_ended_without_a_message_keeps_no_text_and_a_long_one_is_cut(rig: Rig) -> None:
    """A turn without a message has no result to keep, so its answer is read as before (and a message the guest
    writes late is still found); a kept text is cut to the 64 KiB of the answer before it is sealed."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        assert await kept_text(found, first) is None
        assert (await result(found, parent, child))["final_text"] == ""
        stored = await found.stored(child)
        async with env.pool.connection() as conn:
            assert await results.kept(conn, stored.task_id, first) is None
            await results.keep(conn, stored.task_id, first, "ä" * rules.FINAL_TEXT_MAX_BYTES)
            kept = await results.kept(conn, stored.task_id, first)
            assert kept is not None
            assert len(kept.encode()) == rules.FINAL_TEXT_MAX_BYTES
            await results.keep(conn, stored.task_id, first, "Another text.")  # the first kept text stays
            assert await results.kept(conn, stored.task_id, first) == kept
            assert await instructions.kept_text(conn, str(uuid7())) is None  # no such instruction

    run(rig, body)


# -- end -------------------------------------------------------------------------------------------------------------


def test_the_parent_stops_its_child_and_a_stop_of_another_session_is_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        other = await found.parent(2)
        # only the parent: another session, an unknown session and the parent itself are not its children
        for session, target in ((other, child), (parent, uuid7()), (child, parent)):
            refused = await stop(found, session, target, rejected="not_found")
            assert (refused.state, refused.error_code) == ("rejected", "not_found")
            assert refused.answer is not None
            assert refused.answer["error"] == {"code": "not_found", "message": turns.NOT_CHILD}
            refused = await instruct(found, session, target, rejected="not_found")
            assert (refused.state, refused.error_code) == ("rejected", "not_found")
        # the executor checks the target again (it may have changed since the pre-check)
        ctx = OperationContext(
            env.context, await found.ops.op(first), await found.stored(other), {"session_id": child}, {}, 1, None
        )
        with pytest.raises(OperationFailed) as caught:
            await found.controller.turns.stop(ctx)
        assert (caught.value.code, caught.value.message) == ("not_found", turns.NOT_CHILD)
        op = await stop(found, parent, child)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "state": "stopped"})
        assert controls(found) == [(child, "stop")]
        assert await result(found, parent, child) == {"session_id": child, "state": "stopping"}  # not settled yet
        ended = OperationContext(
            env.context, op, await found.stored(parent), {"session_id": child, "prompt": "p"}, {}, 1, None
        )
        with pytest.raises(OperationFailed) as caught:
            await found.controller.turns.instruct(ended)
        assert caught.value.code == "not_found"
        # an ended child: refused before the registration, a repeated execution answers its state
        again = await stop(found, parent, child, rejected="not_found")
        assert (again.state, again.error_code) == ("rejected", "not_found")
        late = await instruct(found, parent, child, rejected="not_found")
        assert (late.state, late.error_code) == ("rejected", "not_found")
        ctx = OperationContext(env.context, op, await found.stored(parent), op.params, {}, 2, found.ops.kit.session_env)
        assert await found.controller.turns.stop(ctx) == {"session_id": child, "state": "stopped"}
        # the end pings the parent with the newest instruction's ID
        await found.tick()
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert found.pinged[-1].ping_id == turns.ping_id(child, first)
        answer = await result(found, parent, child)
        assert (answer["state"], answer["instruction_id"]) == ("stopped", first)

    run(rig, body)


def test_a_stop_while_the_guest_cannot_be_reached_answers_stopping(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        found.guest.fail["control"] = GuestUnreachable("x")
        op = await stop(found, parent, child)
        assert (op.state, op.result) == ("succeeded", {"session_id": child, "state": "stopping"})
        assert await result(found, parent, child) == {"session_id": child, "state": "stopping"}

    run(rig, body)


def test_children_end_with_their_parent(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        _other_parent, other, _ = await full_child(found, await found.parent(2))
        await found.tick()
        assert controls(found) == []
        await found.state(parent, "failed", reason="oom")
        await found.tick()
        assert controls(found) == [(child, "stop")]
        assert (await found.stored(child)).state == "stopped"
        assert (await found.stored(other)).state == "working"
        assert any(f"parent_ended child_session_id={child} stopped=1" in line for line in found.lines)
        # the parent ended: no ping
        found.env.clock.now += SETTLE_S
        await found.tick()
        assert found.pinged == []

    run(rig, body)


# -- the executor's failures -----------------------------------------------------------------------------------------


def test_an_instruction_for_a_child_that_ended_while_it_waited_fails_not_found(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        waiting = asyncio.ensure_future(instruct(found, parent, child))
        await until(lambda: _count(found, child, 2), "the instruction")
        await found.state(child, "failed", reason="oom")
        op = await waiting
        assert (op.state, op.error_code) == ("failed", "not_found")
        assert op.answer is not None
        assert op.answer["error"]["message"] == turns.ENDED
        # a failed instruction is no instruction: the newest is still the request
        assert (await result(found, parent, child))["state"] == "failed"
        async with env.pool.connection() as conn:
            assert (await instructions.newest(conn, [child]))[child].operation_id == first

    run(rig, body)


@pytest.mark.parametrize("ends", [False, True])
def test_an_instruction_waits_for_the_first_device_state(rig: Rig, ends: bool) -> None:
    """A restarted daemon has no device state yet, so it cannot tell whether the hub ends the child (E-76): the
    instruction waits and never fails for it. The first device state decides: handed over, or refused for a child whose
    end is held."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        found.service.env.desired = None
        slept = len(found.env.clock.sleeps)
        waiting = asyncio.ensure_future(instruct(found, parent, child))
        await until(lambda: len(found.env.clock.sleeps) > slept + 3, "the wait for the device state")
        assert not waiting.done()
        assert guest(found).registered() == []
        kept_end = {"session_id": child, "state": "stopping", "end_keeps_jobs": True}
        found.service.env.desired = deciding({"sessions": [kept_end]} if ends else {})
        op = await waiting
        if ends:
            assert (op.state, op.error_code) == ("failed", "not_found")
            assert guest(found).registered() == []
        else:
            assert op.state == "succeeded"
            assert [prompt_id for _s, prompt_id, _t, _l in guest(found).registered()] == [op.id]

    run(rig, body)


def test_the_guest_refusing_or_missing_an_instruction(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        # registered before (a repeated delivery): success
        guest(found).prompt_errors.append(GuestRefused("prompts", 409, "state_conflict"))
        assert (await instruct(found, parent, child)).state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=guest(found).registered()[-1][1])
        await turn_ends(found, child)
        # any other refusal fails the instruction
        guest(found).prompt_errors.extend([GuestRefused("prompts", 400, "request_invalid")] * 2)
        refused = await instruct(found, parent, child)
        assert (refused.state, refused.error_code) == ("failed", "upstream_error")
        assert refused.answer is not None
        assert refused.answer["error"]["message"] == turns.REFUSED
        # unreachable: retried by the pipeline, then failed retryable
        guest(found).prompt_errors.extend([GuestUnreachable("x")] * 4)
        unreachable = await instruct(found, parent, child)
        assert (unreachable.state, unreachable.error_code, unreachable.retryable) == ("failed", "upstream_error", True)
        # neither counts as handed over (the write-ahead mark is taken back), so the next one is not blocked
        marks = {row.operation_id: row.delivered_at for row in await rows(found, child)}
        assert (marks[refused.id], marks[unreachable.id]) == (None, None)
        nxt = await instruct(found, parent, child)
        assert nxt.state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=nxt.id)
        await turn_ends(found, child)
        # a VM that does not run (the store no longer knows the child's VM)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-gone' WHERE id = %s", (child,))
        stopped = await instruct(found, parent, child)
        assert (stopped.state, stopped.error_code) == ("failed", "upstream_error")

    run(rig, body)


def test_a_resume_that_must_be_retried_or_that_ended_the_child(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (child,))
        turns_of = found.controller.turns
        outcomes = [RETRY, "vm_start_failed"]

        async def resume(_session: Any, _amend: Any = None) -> str:
            return outcomes.pop(0)

        turns_of.resumer.resume = resume  # type: ignore[method-assign,assignment]
        outcomes[:] = [RETRY] * 4
        retried = await instruct(found, parent, child)
        assert (retried.state, retried.error_code, retried.retryable) == ("failed", "upstream_error", True)
        assert retried.answer is not None
        assert retried.answer["error"]["message"] == turns.UNREACHABLE
        # its VM has no room for the resume (ADR-364 addendum 1): the message names that cause
        turns_of.resumer.waiting.add(child)
        outcomes[:] = [RETRY] * 4
        waiting = await instruct(found, parent, child)
        assert waiting.answer is not None
        assert (waiting.retryable, waiting.answer["error"]["message"]) == (True, turns.NO_ROOM)
        turns_of.resumer.waiting.discard(child)
        outcomes[:] = ["vm_start_failed"]
        ended = await instruct(found, parent, child)
        assert (ended.state, ended.error_code) == ("failed", "not_found")

    run(rig, body)


def test_a_child_is_never_moved_to_another_vm_on_resume(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        row = await found.stored(child)
        moved = dataclasses.replace(row, vm_id="vm-elsewhere", state="suspended")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (child,))
        outcome = await found.controller.turns.resumer.resume(moved, found.controller.resume_request)
        assert outcome == "vm_start_failed"
        assert (await found.stored(child)).state == "failed"
        assert parent != child

    run(rig, body)


def test_the_executors_need_a_controller(rig: Rig) -> None:
    async def body(env: Any) -> None:
        from agent_runner.subagents import executors  # noqa: PLC0415

        found = await setup(env)
        parent, child, first = await full_child(found)
        op = await found.ops.op(first)
        bare = SimpleNamespace(identity=None)  # a device that is not enrolled
        ctx = OperationContext(bare, op, await found.stored(parent), {"session_id": child}, {}, 1, None)
        assert executors.EXECUTORS["subagent.instruct"] is executors.instruct_subagent
        assert executors.EXECUTORS["subagent.stop"] is executors.stop_subagent
        assert prechecks()["subagent.instruct"] is target_checks.instruct_check
        assert prechecks()["subagent.stop"] is target_checks.stop_check
        for executor in (executors.instruct_subagent, executors.stop_subagent):
            with pytest.raises(OperationFailed) as caught:
                await executor(ctx)
            assert (caught.value.code, caught.value.message) == ("upstream_error", executors.UNAVAILABLE)

    run(rig, body)


def test_an_acceptance_journaled_before_the_guests_answer_arrives_counts(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        await instructed_by(found, parent, OTHER)
        hold = guest(found).hold = asyncio.Event()
        pending = asyncio.ensure_future(instruct(found, parent, child, "Go on."))
        await guest(found).entered.wait()
        # the guest typed the prompt and journaled its acceptance; the runner has not seen the answer yet
        op_id = guest(found).registered()[-1][1]
        await found.state(child, "prompt_accepted", prompt_id=op_id)
        assert await stamp(found, child) == OTHER
        hold.set()
        op = await pending
        assert (op.state, op.id) == ("succeeded", op_id)
        (row,) = [row for row in await rows(found, child) if row.operation_id == op_id]
        assert row.delivered_at is not None
        assert row.accepted_at is not None
        await found.output(child, "Went on.", "msg_b")
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first), turns.ping_id(child, op_id)]
        answer = await result(found, parent, child)
        assert (answer["state"], answer["final_text"], answer["instruction_id"]) == ("idle", "Went on.", op_id)

    run(rig, body)


def test_a_child_suspended_while_its_instruction_waited_is_resumed_also_on_a_full_vm(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await full_child(found, await found.parent(2))  # another running child of the task

        async def suspended_meanwhile() -> Any:
            # the instruction passes the pre-check (the child works) and waits; then the turn ends and the child is
            # suspended in one step, so the executor finds it suspended at the hand-over
            waiting = asyncio.ensure_future(instruct(found, parent, child))
            await until(lambda: _count(found, child, len(await_rows) + 1), "the instruction")
            async with env.pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE runner.subagent_instruction SET ended_at = now() WHERE operation_id = %s", (first,)
                )
                await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (child,))
            found.controller.wake()
            return await waiting

        # no number of running children (ADR-075 addendum 2) and no refusal on a full VM (HOT-32: running work)
        limited(found, running=1)
        vm_full(found)
        creates_before = len([1 for name, _ in found.guest.calls if name == "create_session"])
        await_rows = await rows(found, child)
        resumed = await suspended_meanwhile()
        assert resumed.state == "succeeded"
        resumes = [value for name, value in found.guest.calls if name == "create_session"][creates_before:]
        assert [request["session_id"] for request in resumes] == [child]

    run(rig, body)


def test_a_turn_followed_at_once_by_the_next_instruction_is_still_pinged_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        await found.output(child, "First answer.", "msg_a")
        await turn_ends(found, child)
        # the parent instructs again within the settle time; the child already works on it
        op = await instruct(found, parent, child)
        assert op.state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=op.id)
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first)]
        assert any(f"turn_ended child_session_id={child} instruction_id={first}" in line for line in found.lines)
        # once per daemon
        await found.tick()
        assert len(found.pinged) == 1
        # the newest turn is pinged as usual when it ends
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [turns.ping_id(child, first), turns.ping_id(child, op.id)]
        # without live children nothing is asked
        turns_of = found.controller.turns
        await turns_of.ping_earlier([])
        # a turn that ended longer ago than the watch window is not pinged again (a restarted daemon)
        turns_of.turned.clear()
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.subagent_instruction SET ended_at = ended_at - make_interval(secs => %s)"
                " WHERE operation_id = %s",
                (store.RECENT_S + 60, first),
            )
        await turns_of.ping_earlier([await found.stored(child)])
        assert len(found.pinged) == 2

    run(rig, body)


# -- older guests and children without instructions ------------------------------------------------------------------


def test_a_current_child_without_instructions_answers_and_pings_as_before(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, _first = await full_child(found)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.subagent_instruction WHERE child_session_id = %s", (child,))
        # a child older than the instructions: its acting user is the request's
        assert await stamp(found, child) == OWNER
        assert await result(found, parent, child) == {"session_id": child, "state": "working"}
        await turn_ends(found, child)
        await settle_turn(found)
        assert [p.ping_id for p in found.pinged] == [ping_id(child)]
        assert (await found.stored(child)).state == "idle"
        await found.state(child, "failed", reason="oom")
        await found.tick()
        assert [p.ping_id for p in found.pinged] == [ping_id(child)] * 2
        assert any(f"turn_ended child_session_id={child} instruction_id=-" in line for line in found.lines)

    run(rig, body)


def test_the_acting_user_of_a_child_turn(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent, child, first = await full_child(found)
        assert await stamp(found, child) == OWNER
        # a prompt ID that names no instruction of this child: unknown, never anybody's
        await found.state(child, "prompt_accepted", prompt_id=uuid7())
        assert await stamp(found, child) is None
        await found.state(child, "prompt_accepted", prompt_id=first)
        assert await stamp(found, child) == OWNER
        # a prompt ID that is no UUID (the guest sends UUIDs) changes no instruction and names nobody
        journal = SimpleNamespace(
            env=SimpleNamespace(wall=lambda: 0.0, context=SimpleNamespace(), storage_key=found.env.sync.storage_key)
        )
        turn = (await found.stored(child)).prompt_turn
        async with found.env.pool.connection() as conn:
            body = {"state": "prompt_accepted", "prompt_id": "not-a-uuid"}
            await session_state.observe(journal, conn, await found.stored(child), body)
            await acting.instruction_accepted(conn, child, "not-a-uuid")
        assert await stamp(found, child) is None
        assert (await found.stored(child)).prompt_turn == (turn or 0) + 1  # it still began a transcript turn
        await found.state(child, "prompt_accepted", prompt_id=first)
        assert await stamp(found, child) == OWNER
        await turn_ends(found, child)
        assert await stamp(found, child) == OWNER
        # the instruction table rows of the child
        (request,) = await rows(found, child)
        assert (request.parent_session_id, request.actor_id) == (parent, OWNER)
        assert None not in (request.delivered_at, request.accepted_at, request.ended_at)
        assert parent != TASK

    run(rig, body)


def test_the_controller_forgets_children_it_no_longer_watches(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        turns_of = found.controller.turns
        turns_of.current_of["gone"] = True
        turns_of.lock("gone")
        turns_of.turned.update({"gone:x", "kept:x"})
        turns_of.seen["gone:x"] = 0.0
        turns_of.texts["kept:x"] = "t"
        turns_of.prune({"kept"})
        assert (turns_of.current_of, turns_of.locks, turns_of.turned) == ({}, {}, {"kept:x"})
        assert (turns_of.seen, turns_of.texts) == ({}, {"kept:x": "t"})
        # a new controller takes the device's idle time
        assert Subagents(found.ops.kit.session_env, found.service, idle_seconds=5).idle_seconds == 5

    run(rig, body)
