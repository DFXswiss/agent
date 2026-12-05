"""U-RUN-credentials (KONZEPT E-58, ADR-680): whom a turn of text typed into a main session's pane acts for.

Through the real journal handlers and the acting-user observer, in the guest's order (`idle`, then `prompt_accepted`
under a fresh prompt ID that names no prompt, as the guest reports typed text): the one person who held a `write`
terminal on the pane in the turn's window and still writes in the workgroup becomes the acting user, exactly like the
author of a signed prompt; two persons, nobody (an unknown attacher, such as a test hook typing into the pane), a person
who no longer writes there, or no verified log at hand: nobody. The window runs from ten minutes before the previous
acceptance; an open row of an earlier daemon run counts as ended when this run began. Every typed turn writes the audit
row `session.typed_turn` (checked against the hub's model by the suite's autouse fixture); a signed prompt, a
continuation and a prompt ID that is no UUID are no typed turns.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from agent_runner.credentials import acting
from agent_runner.credentials import session_state as acting_state
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import HANDLERS as SESSION_HANDLERS
from agent_runner.terminal import writers

from ..operations.kit import OKit, setup
from ..reconcile.rig import Rig, pid, standard_world

ALICE = pid("alice")
"""The founder of org `a`: writes in its default workgroup."""
BOB = pid("bob")
"""A member of org `a`."""
MALLORY = pid("mallory")
"""No member of org `a`: may not write there."""
AT = "2026-11-21T12:00:01.000Z"


def scenario(dsn: str, body: Callable[[OKit], Awaitable[None]]) -> None:
    async def main() -> None:
        async with Rig(dsn).env(standard_world()) as env:
            await body(await setup(env))

    asyncio.run(main())


async def accept(kit: OKit, sid: str, prompt_id: str) -> None:
    """The guest reports the end of the last turn and the acceptance of `prompt_id`."""
    kit.seq += 2
    page = [
        JournalRecord(seq=kit.seq - 1, ts=AT, session_id=sid, kind="session.state", body={"state": "idle", "at": AT}),
        JournalRecord(
            seq=kit.seq,
            ts=AT,
            session_id=sid,
            kind="session.state",
            body={"state": "prompt_accepted", "prompt_id": prompt_id, "at": AT},
        ),
    ]
    reader = VmJournal(kit.kit.session_env, await kit.vm(), handlers=SESSION_HANDLERS, observers=acting_state.OBSERVERS)
    await reader.handle(page)


async def write(kit: OKit, sid: str, user: str, *, ended: str | None = None, boot: str | None = None) -> str:
    """A `write` connection of `user` on the pane of `sid`, still open or ended `ended` ago (an SQL interval)."""
    request = uuid7()
    async with kit.env.pool.connection() as conn:
        await writers.attached(conn, request_id=request, session_id=sid, user_id=user)
        if ended is not None:
            await conn.execute(
                "UPDATE runner.terminal_writer SET attached_at = now() - %s::interval - interval '1 minute',"
                " detached_at = now() - %s::interval WHERE request_id = %s",
                (ended, ended, request),
            )
        if boot is not None:
            await conn.execute("UPDATE runner.terminal_writer SET boot = %s WHERE request_id = %s", (boot, request))
    return request


async def actor(kit: OKit, sid: str) -> tuple[Any, ...]:
    async with kit.env.pool.connection() as conn:
        cursor = await conn.execute("SELECT turn_actor::text, turn_open FROM runner.session WHERE id = %s", (sid,))
        found = await cursor.fetchone()
    assert found is not None
    return tuple(found)


async def typed_rows(kit: OKit) -> list[dict[str, Any]]:
    items = await kit.outbox()
    return [item["detail"] for kind, item in items if kind == "audit" and item["action"] == acting.TYPED_TURN]


def test_the_one_attached_writer_acts_in_the_typed_turn(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        await write(kit, sid, ALICE)  # a second window of the same person is still one person
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (ALICE, True)
        assert await typed_rows(kit) == [{"triggered_by": ALICE, "writers": 1}]

    scenario(store_dsn, body)


def test_two_attached_writers_leave_the_typed_turn_to_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=ALICE)
        await write(kit, sid, ALICE)
        await write(kit, sid, BOB, ended="1 minute")  # left a minute ago: may have typed the text
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_text_typed_without_an_attached_writer_acts_for_nobody(store_dsn: str) -> None:
    """The way of E2E-35 and ATK-38: their test hook types into the pane with no terminal attached."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=ALICE)
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 0}]

    scenario(store_dsn, body)


def test_a_writer_who_no_longer_writes_in_the_workgroup_acts_for_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, MALLORY)
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}]

    scenario(store_dsn, body)


def test_the_window_runs_from_ten_minutes_before_the_previous_acceptance(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, MALLORY, ended="2 hours")  # long gone before anything was accepted ...
        await accept(kit, sid, uuid7())  # ... but the first acceptance counts every row: mallory's, not to be taken
        assert await actor(kit, sid) == (None, True)
        await write(kit, sid, ALICE)
        await accept(kit, sid, uuid7())  # mallory left before the window of this one
        assert await actor(kit, sid) == (ALICE, True)
        async with kit.env.pool.connection() as conn:  # the previous acceptance a while ago
            await conn.execute("UPDATE runner.session SET accepted_at = now() - interval '30 minutes' WHERE id = %s",
                               (sid,))  # fmt: skip
        await write(kit, sid, BOB, ended="25 minutes")  # left within the ten minutes before it
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [
            {"triggered_by": None, "writers": 1},
            {"triggered_by": ALICE, "writers": 1},
            {"triggered_by": None, "writers": 2},
        ]

    scenario(store_dsn, body)


def test_an_open_row_of_an_earlier_daemon_run_ended_with_that_run(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, BOB, boot=str(uuid7()))  # never ended: the daemon that relayed it went
        await write(kit, sid, ALICE)
        before = writers.BOOT_AT - timedelta(minutes=5)  # the previous acceptance just before this run began
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET accepted_at = %s WHERE id = %s", (before, sid))
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (None, True)  # bob's connection may have lasted into the window
        later = writers.BOOT_AT + timedelta(minutes=11)  # the previous acceptance well after this run began
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET accepted_at = %s WHERE id = %s", (later, sid))
        await accept(kit, sid, uuid7())
        assert await actor(kit, sid) == (ALICE, True)  # bob's ended when this run began, before the window

    scenario(store_dsn, body)


def test_typed_text_in_an_open_turn_of_another_person_leaves_it_to_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=BOB)  # bob's signed prompt runs
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            typed = await acting.prompt_accepted(conn, sid, uuid7(), context=kit.env.context)
        assert typed == acting.Typed(actor=None, writers=1)  # a second author in the open turn (ADR-070)
        assert await actor(kit, sid) == (None, True)

    scenario(store_dsn, body)


def test_without_the_verified_log_the_typed_turn_acts_for_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            assert await acting.prompt_accepted(conn, sid, uuid7()) == acting.Typed(actor=None, writers=1)

    scenario(store_dsn, body)


def test_a_continuation_or_a_prompt_id_that_is_no_uuid_is_no_typed_turn(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, BOB)
        continuation = uuid7()
        async with kit.env.pool.connection() as conn:
            await acting.continuation(conn, session_id=sid, prompt_id=continuation, actor_id=ALICE, cause="model")
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (sid,))
            assert await acting.prompt_accepted(conn, sid, continuation, context=kit.env.context) is None
        assert await actor(kit, sid) == (ALICE, True)  # the continuation's person, the writer does not count
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (sid,))
            assert await acting.prompt_accepted(conn, sid, "typed", context=kit.env.context) is None
            assert await acting.typed_writers(conn, sid, None) is None
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == []

    scenario(store_dsn, body)


def test_a_child_session_has_no_typed_turn(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None, depth=1)
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            assert await acting.typed_writers(conn, sid, uuid7()) is None  # a subagent's pane is never attached

    scenario(store_dsn, body)


def test_the_audit_row_names_at_most_its_bound_of_writers() -> None:
    row = acting.typed_turn(task_id="t", session_id="s", typed=acting.Typed(actor=None, writers=5000))
    assert row["detail"] == {"triggered_by": None, "writers": acting.MAX_WRITERS}
    assert (row["action"], row["target_kind"], row["target_id"]) == ("session.typed_turn", "session", "s")
