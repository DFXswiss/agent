"""U-RUN-operations: the acting user of a turn (HOT-14, ADR-070; `credentials/acting.py`,
`credentials/session_state.py`), through the real journal handlers in the guest's order: `session.state
prompt_accepted` names the verified author of the prompt, `operation.request` is stamped with the turn's acting user,
`idle` closes the turn; prompts of two people in one turn, an unknown prompt and a prompt of another session leave
the turn without an acting user; a child session inherits the acting user of its `subagent.request`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.types.json import Jsonb

from agent_runner.credentials import acting
from agent_runner.credentials import session_state as acting_state
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations import results
from agent_runner.operations.journal import HANDLERS as OPERATION_HANDLERS
from agent_runner.operations.journal import parse
from agent_runner.prompts import queue
from agent_runner.registry import ROOT_PACKAGE
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.extensions import state_observers
from agent_runner.sessions.journal import HANDLERS as SESSION_HANDLERS
from agent_runner.sessions.journal import JournalRecordInvalid
from agent_runner.subagents import turns as subagent_turns
from agent_runner.terminal import attached

from ..credentials.kit import ALICE, BOB
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import REQUESTED_AT, OKit, run, setup


def test_the_observer_is_registered_before_the_delivery() -> None:
    names = [observer.name for observer in state_observers(ROOT_PACKAGE)]
    # the acting user is read while the prompt's delivery row is still open; the delivery's observer closes it
    assert names.index("credentials.acting") < names.index("prompts.delivery")
    assert acting_state.OBSERVERS[0].handle is acting_state.observe


class Turns:
    """A main session of the operations kit whose guest journal runs through the session and operation handlers and
    the acting-user observer."""

    def __init__(self, kit: OKit, sid: str) -> None:
        self.kit = kit
        self.sid = sid
        self.scope_seq = 100

    async def prompt(self, author: str, *, session: str | None = None) -> str:
        """A verified prompt of `author` stored and delivered to `session` (default: this one); its event ID."""
        event_id = uuid7()
        self.scope_seq += 1
        header = {"id": event_id, "org": ORG, "scope_id": WG, "task": TASK}
        async with self.kit.env.pool.connection() as conn:
            assert await queue.keep(
                conn, header=header, scope_seq=self.scope_seq, author_sig="sig", sealed={"x": 1}, author_id=author
            )
            await conn.execute(
                "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
                " VALUES (%s, %s, %s, %s, 'typed')",
                (event_id, session or self.sid, TASK, self.scope_seq),
            )
            cur = await conn.execute("SELECT author_id::text FROM runner.prompt_event WHERE event_id = %s", (event_id,))
            assert await cur.fetchone() == (author,)
        return event_id

    async def journal(self, kind: str, body: dict[str, Any], sid: str | None = None) -> None:
        kit = self.kit
        kit.seq += 1
        row = await kit.vm()
        reader = VmJournal(
            kit.kit.session_env,
            row,
            handlers={**SESSION_HANDLERS, **OPERATION_HANDLERS},
            observers=acting_state.OBSERVERS,
        )
        record = JournalRecord(seq=kit.seq, ts=REQUESTED_AT, session_id=sid or self.sid, kind=kind, body=body)
        await reader.handle([record])

    async def accepted(self, prompt_id: str) -> None:
        await self.journal("session.state", {"state": "prompt_accepted", "prompt_id": prompt_id, "at": REQUESTED_AT})

    async def idle(self) -> None:
        await self.journal("session.state", {"state": "idle", "at": REQUESTED_AT})

    async def request(
        self, op_type: str = "github.comment", sid: str | None = None, origin: str | None = None
    ) -> str | None:
        """Journal one operation request (`origin`: of a monitor's door, ADR-940); the acting user it was stamped
        with."""
        op_id = uuid7()
        body = {
            "pending_id": uuid7(),
            "operation_id": op_id,
            "type": op_type,
            "params": {"repo": "octo-org/hello", "number": 1, "body": "x"},
            "requested_at": REQUESTED_AT,
            "local_check": "passed",
        }
        if origin is not None:
            body["origin"] = origin
        await self.journal("operation.request", body, sid)
        return (await self.kit.op(op_id)).actor_id

    async def turn(self) -> tuple[str | None, bool]:
        async with self.kit.env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT turn_actor::text, turn_open FROM runner.session WHERE id = %s", (self.sid,)
            )
            row = await cur.fetchone()
        assert row is not None
        return row[0], row[1]


def test_each_turn_acts_for_the_author_of_its_prompt(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (turns.sid,))
        assert await turns.request() is None  # no prompt accepted yet: nobody
        await turns.accepted(await turns.prompt(ALICE))
        assert await turns.turn() == (ALICE, True)
        assert await turns.request() == ALICE
        await turns.idle()
        assert await turns.turn() == (ALICE, False)
        assert await turns.request() == ALICE  # still journaled for the turn that ended
        # bob writes in alice's task: the next turn acts for bob
        await turns.accepted(await turns.prompt(BOB))
        assert await turns.request() == BOB
        # the same author once more in the open turn keeps it
        await turns.accepted(await turns.prompt(BOB))
        assert await turns.turn() == (BOB, True)
        # alice's prompt joins bob's open turn: nobody acts any more until the next turn
        await turns.accepted(await turns.prompt(ALICE))
        assert await turns.turn() == (None, True)
        assert await turns.request() is None
        await turns.accepted(await turns.prompt(BOB))
        assert await turns.turn() == (None, True)
        await turns.idle()
        await turns.accepted(await turns.prompt(ALICE))
        assert await turns.request() == ALICE

    run(rig, body)


def test_a_prompt_without_known_author_leaves_the_turn_without_acting_user(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        other = await kit.session(2, actor=None)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")
        # a prompt delivered to another session
        await turns.accepted(await turns.prompt(ALICE, session=other))
        assert await turns.turn() == (None, True)
        await turns.idle()
        # an ID that names no stored prompt, and one that is no UUID
        await turns.accepted(uuid7())
        assert await turns.turn() == (None, True)
        await turns.idle()
        await turns.accepted("not-a-uuid")
        assert await turns.turn() == (None, True)
        await turns.idle()
        # a replayed (or forged) acceptance of a prompt that was accepted before never brings back its author
        replayed = await turns.prompt(ALICE)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.prompt_delivery SET state = 'accepted' WHERE event_id = %s", (replayed,))
        await turns.accepted(replayed)
        assert await turns.turn() == (None, True)
        assert await turns.request() is None
        # other states change nothing
        await turns.journal("session.state", {"state": "working", "at": REQUESTED_AT})
        assert await turns.turn() == (None, True)

    run(rig, body)


def test_a_platform_continuation_keeps_the_person_of_the_interrupted_turn(rig: Rig) -> None:
    """FIX-02: the continuation after a model rate limit (cause `retry`, no pause row) takes the session's
    `turn_actor` and is attributed to the person whose turn it continues - once, only in its own session, and never
    over another person's open turn."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        other = await kit.session(2, actor=None)

        async def retry(session: str, prompt_id: str) -> str | None:
            async with env.pool.connection() as conn:
                actor = await acting.turn_actor(conn, session)
                await acting.continuation(conn, session_id=session, prompt_id=prompt_id, actor_id=actor, cause="retry")
            return actor

        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")
        await turns.accepted(await turns.prompt(ALICE))
        await turns.idle()  # the turn ended early (a rate limit): alice stays the last acting user
        continued = uuid7()
        assert await retry(turns.sid, continued) == ALICE
        assert await retry(turns.sid, continued) == ALICE  # a repeated hand-over keeps the first row
        await turns.accepted(continued)
        assert await turns.turn() == (ALICE, True)
        assert await turns.request() == ALICE
        rows = await env.rows("SELECT cause, accepted_at IS NOT NULL FROM runner.platform_prompt")
        assert rows == [("retry", True)]  # used once
        await turns.idle()
        await turns.accepted(continued)  # a replayed acceptance is no continuation any more
        assert await turns.turn() == (None, True)
        await turns.idle()
        # a continuation recorded for this session does not act in another one
        elsewhere = uuid7()
        assert await retry(turns.sid, elsewhere) is None  # the last turn had nobody
        assert await retry(other, uuid7()) is None
        async with env.pool.connection() as conn:
            assert await acting.turn_actor(conn, uuid7()) is None  # an unknown session
        await turns.journal(
            "session.state", {"state": "prompt_accepted", "prompt_id": elsewhere, "at": REQUESTED_AT}, other
        )
        await turns.accepted(elsewhere)
        assert await turns.turn() == (None, True)
        await turns.idle()
        # bob's turn is open: a continuation of alice's earlier turn joining it leaves nobody acting
        await turns.accepted(await turns.prompt(ALICE))
        await turns.idle()
        late = uuid7()
        assert await retry(turns.sid, late) == ALICE
        await turns.accepted(await turns.prompt(BOB))
        await turns.accepted(late)
        assert await turns.turn() == (None, True)
        assert await turns.request() is None

    run(rig, body)


def test_a_typed_turn_names_the_one_writer_attached_to_its_pane(rig: Rig) -> None:
    """KONZEPT E-72, ADR-636: a turn of text typed into the pane (a `prompt_accepted` whose ID names neither a
    delivery nor a continuation of the session) gets as its acting user - for the audit only - the one person attached
    to write (`terminal.attached.writer`); nobody when no writer, only a reader or several writers are attached. A
    delivered prompt keeps its verified author, whoever is attached."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")

        async def typed() -> tuple[str | None, bool]:
            await turns.accepted(uuid7())
            found = await turns.turn()
            async with env.pool.connection() as conn:
                assert await acting.typed_turn(conn, turns.sid)  # no verified instruction text in this turn
            await turns.idle()
            return found

        assert await typed() == (None, True)  # nobody attached
        with attached.held(turns.sid):  # a reader's connection: held, never a writer
            assert await typed() == (None, True)
        with attached.writing(turns.sid, BOB):
            assert await typed() == (BOB, True)
            await turns.accepted(uuid7())
            assert await turns.request() == BOB  # the operations of the typed turn name bob
            await turns.idle()
            # a delivered prompt of alice keeps alice while bob is attached, and is no typed turn
            await turns.accepted(await turns.prompt(ALICE))
            assert await turns.turn() == (ALICE, True)
            async with env.pool.connection() as conn:
                assert not await acting.typed_turn(conn, turns.sid)
            # text typed into the same open turn marks it typed until the next turn (nobody named: two authors)
            await turns.accepted(uuid7())
            async with env.pool.connection() as conn:
                assert await acting.typed_turn(conn, turns.sid)
                assert not await acting.typed_turn(conn, uuid7())  # an unknown session
            await turns.idle()
            await turns.accepted(await turns.prompt(ALICE))
            async with env.pool.connection() as conn:
                assert not await acting.typed_turn(conn, turns.sid)
            await turns.idle()
            with attached.writing(turns.sid, ALICE):  # two writers: nobody can be named
                assert await typed() == (None, True)
        assert await typed() == (None, True)  # both left a moment ago: still two who may have typed
        clock = attached.CLOCK
        try:
            attached.CLOCK = lambda: clock() + attached.GRACE_SECONDS + 1
            assert await typed() == (None, True)  # long gone: nobody
            with attached.writing(turns.sid, BOB):
                pass
            assert await typed() == (BOB, True)  # bob left a moment ago: still the one who typed (GRACE_SECONDS)
        finally:
            attached.CLOCK = clock

    run(rig, body)


def test_the_continuation_of_a_typed_turn_keeps_its_writer_for_the_audit_and_stays_typed(rig: Rig) -> None:
    """ADR-636 point 5 with REVIEW.md (a continuation keeps its acting user): the writer of a typed turn is a guess for
    the audit. A continuation of that turn (`acting.TURN_ACTOR`, `TURN_TYPED`, `continue_turn`) keeps the writer and is
    a typed turn again, so its operations name the writer and are stamped typed (never a co-author); a child's
    instruction (`subagents.turns.passed_on`) and a child's stamp from a typed `subagent.request` carry nobody."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")
        with attached.writing(turns.sid, BOB):
            await turns.accepted(uuid7())
            assert await turns.request() == BOB  # the turn's own operations name bob
        async with env.pool.connection() as conn:
            assert await acting.turn_actor(conn, turns.sid) == BOB
            assert await acting.typed_turn(conn, turns.sid) is True
        await turns.idle()  # the platform interrupted the typed turn
        prompt_id = uuid7()
        async with env.pool.connection() as conn:
            kept = await acting.continue_turn(
                env.context, conn, session_id=turns.sid, prompt_id=prompt_id, cause="retry"
            )
        assert kept == BOB
        rows = await env.rows("SELECT actor_id::text, actor_typed FROM runner.platform_prompt")
        assert rows == [(BOB, True)]
        await turns.accepted(prompt_id)
        assert await turns.turn() == (BOB, True)
        async with env.pool.connection() as conn:
            assert await acting.typed_turn(conn, turns.sid) is True  # the continuation is a typed turn again
        await turns.request()
        typed = await env.rows("SELECT actor_id::text, actor_typed FROM runner.operation ORDER BY created_at, id")
        assert typed[-1] == (BOB, True)
        # a delivered prompt's turn is no typed turn: its author is passed on
        await turns.idle()
        await turns.accepted(await turns.prompt(ALICE))
        async with env.pool.connection() as conn:
            assert await acting.turn_actor(conn, turns.sid) == ALICE
            assert await acting.typed_turn(conn, turns.sid) is False
        assert subagent_turns.passed_on(SimpleNamespace(actor_id=BOB, actor_typed=True)) is None
        assert subagent_turns.passed_on(SimpleNamespace(actor_id=BOB, actor_typed=False)) == BOB

    run(rig, body)


def test_a_child_never_takes_the_writer_of_a_typed_subagent_request(rig: Rig) -> None:
    """ADR-636 point 5: before its first accepted instruction a child's operations take the person of its
    `subagent.request` - never the guessed writer of a typed turn (`acting.stamp`)."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        parent = await kit.session(actor=BOB)
        child = await kit.session(3, depth=1, actor=None)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (child,))
        turns = Turns(kit, parent)
        assert await turns.request("subagent.request") == BOB
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET child_session_id = %s, actor_typed = true WHERE type = 'subagent.request'",
                (child,),
            )
        assert await turns.request(sid=child) is None

    run(rig, body)


def test_a_child_session_acts_for_the_person_who_instructed_its_parent(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit = await setup(env)
        parent = await kit.session(actor=BOB)
        child = await kit.session(3, depth=1, actor=None)
        async with env.pool.connection() as conn:
            # a child's turn opens with its first accepted prompt (ADR-088 section 1)
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (child,))
        turns = Turns(kit, parent)
        assert await turns.request(sid=child) is None  # no subagent request names it yet
        async with env.pool.connection() as conn:
            requested = await turns.request("subagent.request")
            assert requested == BOB
            await conn.execute(
                "UPDATE runner.operation SET child_session_id = %s WHERE type = 'subagent.request'", (child,)
            )
        assert await turns.request(sid=child) == BOB
        # a prompt that names no instruction of the child (ADR-088 section 1, `subagents/test_turns.py`): nobody's
        await turns.journal(
            "session.state", {"state": "prompt_accepted", "prompt_id": uuid7(), "at": REQUESTED_AT}, child
        )
        assert await turns.request(sid=child) is None

    run(rig, body)


def test_a_continuation_of_the_platform_is_attributed_to_the_person_of_the_turn_it_continues(rig: Rig) -> None:
    """HOT-28: a continuation prompt the platform stored for a session is attributed to the person it was stored with
    (for the audit, KONZEPT E-72) - once, only in that session, and like any prompt it cannot make a running turn of
    another person that person's."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        other = await kit.session(2, actor=None)

        async def continuation(actor: str | None, session: str | None = None) -> str:
            prompt_id = uuid7()
            async with env.pool.connection() as conn:
                await acting.continuation(
                    conn, session_id=session or turns.sid, prompt_id=prompt_id, actor_id=actor, cause="credit"
                )
            return prompt_id

        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")
        await turns.accepted(await turns.prompt(BOB))
        await turns.idle()  # the platform interrupted bob's turn
        continued = await continuation(BOB)
        # a repeated hand-over keeps the first row, with the person checked for it (here alice) before acceptance
        async with env.pool.connection() as conn:
            await acting.continuation(conn, session_id=turns.sid, prompt_id=continued, actor_id=ALICE, cause="model")
        await turns.accepted(continued)
        assert await turns.turn() == (ALICE, True)
        assert await turns.request() == ALICE
        rows = await env.rows("SELECT cause, accepted_at IS NOT NULL FROM runner.platform_prompt")
        assert rows == [("credit", True)]
        # a replayed acceptance of it acts for nobody
        await turns.idle()
        await turns.accepted(await turns.prompt(ALICE))
        await turns.idle()
        await turns.accepted(continued)
        assert await turns.turn() == (None, True)
        await turns.idle()
        # a continuation of another session is nobody's here
        await turns.accepted(await continuation(BOB, other))
        assert await turns.turn() == (None, True)
        await turns.idle()
        # a continuation without a person stays without one
        await turns.accepted(await continuation(None))
        assert await turns.request() is None
        # alice's running turn: bob's continuation joins it, nobody acts until the next turn
        await turns.idle()
        await turns.accepted(await turns.prompt(ALICE))
        await turns.accepted(await continuation(BOB))
        assert await turns.turn() == (None, True)

    run(rig, body)


def test_a_repeated_hand_over_for_nobody_clears_the_person_of_a_continuation_not_yet_accepted(rig: Rig) -> None:
    """A continuation stored for a person and handed over again after the person was dropped (`still_acting`) acts
    for nobody, and for that person again once a later hand-over checked them again; a row not yet accepted always
    names the person of its latest check, an accepted row and a row of another session stay as they are."""

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        other = await kit.session(2, actor=None)

        async def hand_over(prompt_id: str, actor: str | None, session: str | None = None) -> None:
            async with env.pool.connection() as conn:
                await acting.continuation(
                    conn, session_id=session or turns.sid, prompt_id=prompt_id, actor_id=actor, cause="credit"
                )

        async def stored(prompt_id: str) -> list[tuple[Any, ...]]:
            rows: list[tuple[Any, ...]] = await env.rows(
                "SELECT session_id::text, actor_id::text FROM runner.platform_prompt WHERE prompt_id = %s", prompt_id
            )
            return rows

        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false")
        first = uuid7()
        await hand_over(first, ALICE)
        await hand_over(first, BOB)
        assert await stored(first) == [(turns.sid, BOB)]  # the person of the latest check, never an unchecked one
        await hand_over(first, None, other)
        assert await stored(first) == [(turns.sid, BOB)]  # a hand-over for another session changes nothing
        await hand_over(first, None)
        assert await stored(first) == [(turns.sid, None)]  # bob was dropped meanwhile: nobody
        await hand_over(first, BOB)
        assert await stored(first) == [(turns.sid, BOB)]  # bob writes again: the row names him again
        await hand_over(first, None)
        await hand_over(first, ALICE, other)
        assert await stored(first) == [(turns.sid, None)]  # a hand-over for another session fills nothing
        await turns.accepted(first)
        assert await turns.turn() == (None, True)
        await turns.idle()
        accepted = uuid7()
        await hand_over(accepted, BOB)
        await turns.accepted(accepted)
        await hand_over(accepted, None)
        assert await stored(accepted) == [(turns.sid, BOB)]  # accepted already: the row is history

    run(rig, body)


def test_a_continuation_names_a_known_cause_and_its_audit_the_person() -> None:
    async def scenario() -> None:
        with pytest.raises(ValueError, match="cause"):
            await acting.continuation(
                cast(Any, None), session_id=session_id(1), prompt_id=uuid7(), actor_id=None, cause="restart"
            )

    asyncio.run(scenario())
    row = acting.continued(task_id=TASK, session_id=session_id(1), prompt_id="p", actor_id=BOB, cause="model")
    assert row == {
        "action": "session.continued",
        "result": "ok",
        "task_id": TASK,
        "session_id": session_id(1),
        "target_kind": "session",
        "target_id": session_id(1),
        "detail": {"cause": "model", "continuation_id": "p", "triggered_by": BOB},
    }


def test_the_stamp_of_an_unknown_session_is_nobody(rig: Rig) -> None:
    async def body(env: Any) -> None:
        async with env.pool.connection() as conn:
            assert await acting.stamp(conn, SimpleNamespace(id=session_id(42), depth=0)) is None

    run(rig, body)


def test_the_migration_takes_the_verified_author_of_prompts_stored_before(rig: Rig) -> None:
    import agent_runner.store  # noqa: PLC0415

    migration = Path(agent_runner.store.__file__).parent / "migrations" / "0016_acting_user.sql"
    backfill = next(part for part in migration.read_text().split(";") if "UPDATE runner.prompt_event" in part)

    async def body(env: Any) -> None:
        rows = [(uuid7(), {"header": {"author": BOB}}), (uuid7(), {"header": {"author": "bob"}}), (uuid7(), {})]
        async with env.pool.connection() as conn:
            for n, (event_id, sealed) in enumerate(rows):
                await conn.execute(
                    "INSERT INTO runner.prompt_event (event_id, org_id, wg_id, task_id, scope_seq, author_sig, sealed)"
                    " VALUES (%s, %s, %s, %s, %s, 'sig', %s)",
                    (event_id, ORG, WG, TASK, 900 + n, Jsonb(sealed)),
                )
            await conn.execute(backfill)
            cur = await conn.execute(
                "SELECT author_id::text FROM runner.prompt_event WHERE event_id = ANY(%s) ORDER BY scope_seq",
                ([event_id for event_id, _sealed in rows],),
            )
            assert [row[0] for row in await cur.fetchall()] == [BOB, None, None]

    run(rig, body)


def test_a_result_event_names_whose_connection_it_used_only_as_a_user_id() -> None:
    base = {"operation_id": uuid7(), "status": "succeeded", "result": {"x": 1}}
    assert results.outcome_of(base) == results.Outcome("succeeded", result={"x": 1})
    assert results.outcome_of({**base, "connection_of": BOB}) == results.Outcome("succeeded", result={"x": 1})
    failed = {"operation_id": uuid7(), "status": "rejected", "connection_of": BOB, "error": {"code": "not_found"}}
    assert results.outcome_of(failed) == results.Outcome("rejected", error={"code": "not_found"})
    for bad in ("bob", 7, None):
        assert results.outcome_of({**base, "connection_of": bad}) is None


def test_a_request_of_a_monitor_s_door_acts_for_the_mode_s_chooser(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-940 section 3: a request of a monitor's check through its door (`origin: "monitor"`) acts, for the audit
    only, for the person who chose the mode while that person still writes in the workgroup - not for the user of the
    session's turn; an unknown origin is no request."""
    kept = {ALICE}

    async def still(_context: Any, _conn: Any, _session: str, person: str | None) -> str | None:
        return person if person in kept else None

    monkeypatch.setattr(acting, "still_acting", still)

    async def body(env: Any) -> None:
        kit = await setup(env)
        turns = Turns(kit, await kit.session(actor=None))
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (turns.sid,))
        await turns.accepted(await turns.prompt(BOB))
        assert await turns.request() == BOB
        assert await turns.request(origin="monitor") is None  # the mode is not stored on this device
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.task_mode (task_id, mode, version, chosen_by, way, changed_at)"
                " VALUES (%s, 'monitor', 1, %s, 'web', '2026-12-11T10:00:00.000Z')",
                (TASK, ALICE),
            )
        assert await turns.request(origin="monitor") == ALICE
        assert await turns.request() == BOB  # the session's own requests keep the turn's user
        kept.clear()
        assert await turns.request(origin="monitor") is None  # the chooser no longer writes: nobody

    run(rig, body)
    record = {
        "pending_id": uuid7(),
        "operation_id": uuid7(),
        "type": "dfx.debug",
        "params": {},
        "requested_at": REQUESTED_AT,
        "origin": "person",
    }
    with pytest.raises(JournalRecordInvalid):
        parse(record)
