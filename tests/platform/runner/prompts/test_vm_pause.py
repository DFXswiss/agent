"""U-RUN-prompts HOT-38: the idle main sessions of a VM that moves to the newest golden are paused at once
(`Deliverer.pause`, the retire hook `prompts.pause`), with the exceptions of the idle suspend."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.prompts import deliver, vm_retire
from agent_runner.sessions import journal, records
from agent_runner.vm.extensions import retire_hooks

from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .kit import CLAUDE_ID, add_prompt, pull, run, setup


def test_idle_main_sessions_are_paused_at_once_and_nothing_else(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)  # far from the idle time
        idle = await pk.add_session(state="idle")
        busy = await pk.add_session(2, state="idle")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(busy, 1, event_id)  # an open prompt: never paused
        orchestrator = await pk.add_session(3, state="idle")
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
                " VALUES (%s, %s, 'handed_over', now(), now())",
                (orchestrator, session_id(9)),
            )
        paused = await pk.add_session(4, state="suspended")
        working = await pk.add_session(5, state="working")
        child = await pk.add_session(6, state="idle", depth=1)
        unknown = session_id(7)
        found = await pk.deliverer.pause([idle, busy, orchestrator, paused, working, child, unknown])
        assert found == {
            idle: True,
            busy: False,
            orchestrator: False,
            paused: True,
            working: False,
            child: False,
            unknown: False,
        }
        assert [call for call in pk.guest.calls if call[0] == "control"] == [("control", (idle, "suspend"))]
        assert (await pk.session(idle)).state == "suspended"
        assert (await pk.session(working)).state == "working"

    run(rig, body)


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize("by", ["golden", "idle"])
def test_a_new_conversation_before_the_pause_is_reported_after_it(rig: Rig, program: str, by: str) -> None:
    """A person begins a new conversation in the terminal of a woken session, and the pause commits `suspended` before
    the guest's record of it is read: the hub still learns of it, and the session stays paused with the new ID."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600 if by == "golden" else 0)
        sid = await pk.add_session(state="resuming")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([journal.RENEWALS.name],))
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))
            await records.update(conn, sid, resume_reason=records.TERMINAL_WAKE)
        at = "2026-11-21T12:00:05.000Z"
        await pk.journal(sid, state="prompt_delivering", at=at, claude_session_id=CLAUDE_ID)
        assert (await pk.session(sid)).state == "idle"
        if by == "golden":
            assert await pk.deliverer.pause([sid]) == {sid: True}
        else:
            await pk.deliverer.suspend_idle()
        assert (await pk.session(sid)).state == "suspended"
        assert await pk.kit.of_kind("audit") == []  # the pause itself proves nothing about the unread journal
        other = "11111111-2222-4333-8444-666666666666"
        marked = {"state": "prompt_delivering", "at": at, "claude_session_id": other, "conversation_renewed": True}
        await pk.journal(sid, **marked)
        await pk.journal(sid, state="suspended", at=at)
        facts = [item["detail"] for item in await pk.kit.of_kind("audit") if item["action"] == journal.CONTEXT_FACT]
        # the proof that the journal is read up to the pause follows, never comes before the new conversation
        assert [fact["fact"] for fact in facts] == ["conversation_renewed", "suspension_read"]
        found = await pk.session(sid)
        assert (found.state, found.claude_session_id) == ("suspended", other)

    run(rig, body)


STATE_ROW = (
    "INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id, saved_at)"
    " VALUES (%s, %s, %s, 1, '\\x00'::bytea, %s, now())"
)


def test_the_hosted_orchestrator_whose_state_is_kept_is_paused_so_its_vm_moves(rig: Rig) -> None:
    """Production 2026-12-10: after a runner release the hosted orchestrator's session stayed on its VM of the old
    golden for good (`vm.golden_paused sessions=0 idle=1` every minute): `pause` left every orchestrator session out,
    so the golden switch never moved that VM, and its old guest had no route `orchestrator/telegram`. An orchestrator
    session the hub marks `orchestrator_kept` (a suspend keeps a hosted orchestrator) whose state is kept here for the
    pairing it holds is paused - the golden switch moves it and the new guest takes the same orchestrator (ADR-320
    section 4). Still left out: one whose state is not kept (yet), one kept for another pairing, one the hub does not
    mark (unlisted, or a value other than true: a suspend would revoke its orchestrator) and one this device no longer
    has."""

    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)
        row = await pk.vm()
        hosted = await pk.add_session(1, state="idle")
        unsaved = await pk.add_session(2, state="idle")
        other_pairing = await pk.add_session(3, state="idle")
        unmarked = await pk.add_session(4, state="idle")
        unlisted = await pk.add_session(6, state="idle")
        gone = session_id(5)  # rows of a session this device no longer has
        everyone = (hosted, unsaved, other_pairing, unmarked, unlisted, gone)
        async with env.pool.connection() as conn:
            for number, sid in enumerate(everyone, start=11):
                await conn.execute(
                    "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
                    " VALUES (%s, %s, 'handed_over', now(), now())",
                    (sid, session_id(number)),
                )
            kept = ((hosted, 11), (other_pairing, 99), (unmarked, 14), (unlisted, 15), (gone, 16))
            for sid, pairing in kept:
                await conn.execute(STATE_ROW, (sid, session_id(pairing), session_id(50), row.id))
        marks: dict[str, object] = {hosted: True, unsaved: True, other_pairing: True, unmarked: "yes", gone: True}
        pk.deliverer.env.desired = {
            "sessions": [{"session_id": sid, "orchestrator_kept": mark} for sid, mark in marks.items()]
        }
        found = await pk.deliverer.pause(list(everyone))
        assert found == {
            hosted: True,
            unsaved: False,
            other_pairing: False,
            unmarked: False,
            unlisted: False,
            gone: False,
        }
        assert [call for call in pk.guest.calls if call[0] == "control"] == [("control", (hosted, "suspend"))]
        assert (await pk.session(hosted)).state == "suspended"

    run(rig, body)


def test_the_retire_hook_pauses_through_the_deliverer_of_the_daemon(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)
        idle = await pk.add_session(state="idle")
        row = await pk.vm()
        context = SimpleNamespace(identity=None)
        assert await vm_retire.pause(context, row, [idle]) == {}  # not enrolled: nothing is paused
        deliver.install(context, pk.deliverer)
        assert await vm_retire.pause(context, row, [idle]) == {idle: True}
        await vm_retire.flush(context, row)  # nothing to take before a stop
        assert await vm_retire.pending(context, row) is False

    run(rig, body)


def test_the_prompts_area_registers_its_pause() -> None:
    (hook,) = [item for item in retire_hooks() if item.name == "prompts.pause"]
    assert hook.pause is vm_retire.pause
