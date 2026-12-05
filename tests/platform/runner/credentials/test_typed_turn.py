"""U-RUN-credentials (KONZEPT E-58, ADR-680): whom a turn of text typed into a main session's pane acts for.

Through the real journal handlers and the acting-user observer, in the guest's order (`idle`, then `prompt_accepted`
under a fresh prompt ID that names no prompt, as the guest reports typed text): the one person who held a `write`
terminal on the pane in the turn's window, whose terminal was there at the acceptance and who still writes in the
workgroup becomes the acting user, exactly like the author of a signed prompt; two persons, nobody (an unknown attacher,
such as a test hook typing into the pane), a person whose terminal had ended, a person who no longer writes there, or no
verified log at hand: nobody. The window runs from ten minutes before the previous acceptance of a person's prompt or
typed text, by the guest's time of that record when it is earlier (a journal that lagged behind), and a prompt of the
platform does not move it; an open row of an earlier daemon run counts as ended when this run began. Every typed turn
writes the audit row `session.typed_turn` (checked against the hub's model by the suite's autouse fixture); a signed
prompt, a continuation and a prompt ID that is no UUID are no typed turns.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.credentials import session_state as acting_state
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import HANDLERS as SESSION_HANDLERS
from agent_runner.terminal import attached, writers

from ..operations.kit import OKit, setup
from ..reconcile.rig import Rig, pid, standard_world

ALICE = pid("alice")
"""The founder of org `a`: writes in its default workgroup."""
BOB = pid("bob")
"""A member of org `a`: writes in its default workgroup as well."""
MALLORY = pid("mallory")
"""No member of org `a`: may not write there."""


def stamp(ago: timedelta = timedelta()) -> str:
    """A contract time `ago` before now, as the guest writes `at`."""
    moment = datetime.now(UTC) - ago
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def scenario(dsn: str, body: Callable[[OKit], Awaitable[None]]) -> None:
    async def main() -> None:
        async with Rig(dsn).env(standard_world()) as env:
            await body(await setup(env))

    asyncio.run(main())


async def accept(kit: OKit, sid: str, *prompts: tuple[str, str], keyed: bool = True) -> None:
    """One journal page of the guest: the end of the last turn, then the acceptance of each `(prompt ID, at)`, marked
    `keyed` (a write client sent the keys, `agent_guest.attach.keyed`) unless `keyed` is False."""
    ts = stamp()
    idle = {"state": "idle", "at": ts}
    page = [JournalRecord(seq=kit.seq + 1, ts=ts, session_id=sid, kind="session.state", body=idle)]
    for n, (prompt_id, when) in enumerate(prompts, 2):
        body: dict[str, Any] = {"state": "prompt_accepted", "prompt_id": prompt_id, "at": when}
        if keyed:
            body["keyed"] = True
        page.append(JournalRecord(seq=kit.seq + n, ts=ts, session_id=sid, kind="session.state", body=body))
    kit.seq += len(page)
    reader = VmJournal(kit.kit.session_env, await kit.vm(), handlers=SESSION_HANDLERS, observers=acting_state.OBSERVERS)
    await reader.handle(page)


async def typed(kit: OKit, sid: str) -> None:
    """The guest accepts text typed into the pane, now."""
    await accept(kit, sid, (uuid7(), stamp()))


async def write(
    kit: OKit, sid: str, user: str, *, ended: str | None = None, since: str | None = None, boot: str | None = None
) -> str:
    """A `write` connection of `user` on the pane of `sid`: still open or ended `ended` ago, started `since` ago (SQL
    intervals; by default a minute before its end), of another daemon run with `boot`. An open one of this run is
    also relayed by this daemon now (`terminal.attached`, as `terminal.requests._join` holds it)."""
    request = uuid7()
    if ended is None and boot is None:
        attached.COUNTS[sid] += 1  # the suite's autouse fixture empties it after the test
    async with kit.env.pool.connection() as conn:
        await writers.attached(conn, request_id=request, session_id=sid, user_id=user)
        if ended is not None or since is not None:
            await conn.execute(
                "UPDATE runner.terminal_writer SET attached_at = now() - COALESCE(%s::interval,"
                " %s::interval + interval '1 minute'), detached_at = now() - %s::interval WHERE request_id = %s",
                (since, ended, ended, request),
            )
        if boot is not None:
            await conn.execute("UPDATE runner.terminal_writer SET boot = %s WHERE request_id = %s", (boot, request))
    return request


async def anchor(kit: OKit, sid: str, value: Any) -> None:
    """The previous acceptance of the session was at `value`."""
    async with kit.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET accepted_at = %s WHERE id = %s", (value, sid))


async def accepted_at(kit: OKit, sid: str) -> Any:
    async with kit.env.pool.connection() as conn:
        found = await (await conn.execute("SELECT accepted_at FROM runner.session WHERE id = %s", (sid,))).fetchone()
    assert found is not None
    return found[0]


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
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)
        assert await typed_rows(kit) == [{"triggered_by": ALICE, "writers": 1}]

    scenario(store_dsn, body)


def test_two_attached_writers_leave_the_typed_turn_to_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=ALICE)
        await write(kit, sid, ALICE)
        await write(kit, sid, BOB, ended="1 minute")  # left a minute ago: may have typed the text
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_text_typed_without_an_attached_writer_acts_for_nobody(store_dsn: str) -> None:
    """The way of E2E-35 and ATK-38: their test hook types into the pane with no terminal attached."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=ALICE)
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 0}]

    scenario(store_dsn, body)


def test_a_writer_whose_terminal_ended_cannot_have_pressed_enter(store_dsn: str) -> None:
    """Review 1 of #680, defect 1: alice attached after the previous acceptance and left an hour ago; nobody is on the
    pane, so nobody pressed Enter for this acceptance - it is a forged one or not typed by a person. Within the time
    an acceptance takes through the journal, alice's terminal still counts as there."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await anchor(kit, sid, datetime.now(UTC) - timedelta(hours=3))
        await write(kit, sid, ALICE, ended="1 hour")
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        await write(kit, sid, ALICE, ended="1 minute")  # pressed Enter and left at once
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)
        assert await typed_rows(kit) == [
            {"triggered_by": None, "writers": 1},
            {"triggered_by": ALICE, "writers": 1},
        ]

    scenario(store_dsn, body)


def test_a_terminal_that_attached_after_the_acceptance_is_never_its_typist(store_dsn: str) -> None:
    """Review 1 of #680, pass 3: the guest accepted text 90 seconds ago with nobody on the pane (a test hook, a forged
    acceptance); bob attached 30 seconds ago, before the runner read the journal. Bob counts in the window but was not
    there at the acceptance: nobody's."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await anchor(kit, sid, datetime.now(UTC) - timedelta(hours=1))
        await write(kit, sid, BOB, since="30 seconds")
        await accept(kit, sid, (uuid7(), stamp(timedelta(seconds=90))))
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}]

    scenario(store_dsn, body)


def test_a_writer_who_no_longer_writes_in_the_workgroup_acts_for_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, MALLORY)
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}]

    scenario(store_dsn, body)


def test_the_window_runs_from_ten_minutes_before_the_previous_acceptance(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await anchor(kit, sid, datetime.now(UTC))
        await write(kit, sid, MALLORY, ended="2 hours")  # left before the window of this one
        await write(kit, sid, ALICE)
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)
        before = datetime.now(UTC) - timedelta(minutes=30)
        await anchor(kit, sid, before)  # the previous acceptance a while ago
        await write(kit, sid, BOB, ended="25 minutes")  # left within the ten minutes before it
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        assert await accepted_at(kit, sid) == before  # nobody's with writers: bob's queued text may still follow
        assert await typed_rows(kit) == [{"triggered_by": ALICE, "writers": 1}, {"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_a_journal_that_lagged_behind_never_names_the_wrong_person(store_dsn: str) -> None:
    """Review 1 of #680, defect 2: alice typed two texts 35 and 34 minutes ago and left; the journal reached the runner
    only now, while bob is attached. The window of the second text starts at the guest's time of the first, so alice
    still counts: nobody's, never bob's."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE, since="40 minutes", ended="34 minutes")
        await write(kit, sid, BOB, since="5 minutes")
        await accept(kit, sid, (uuid7(), stamp(timedelta(minutes=35))), (uuid7(), stamp(timedelta(minutes=34))))
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 2}, {"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_a_long_turn_keeps_the_row_of_who_may_have_queued_text(store_dsn: str) -> None:
    """Review 1 of #680, pass 2: alice queued text in a turn that ran for two days and left; bob's attach prunes old
    rows but keeps alice's, which still counts for the queued text: nobody's, never bob's. Rows a window no longer
    reaches, and rows of an ended session, go."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        ended = await kit.session(2, actor=None)
        await anchor(kit, sid, datetime.now(UTC) - timedelta(days=2))
        queued = await write(kit, sid, ALICE, ended="36 hours")
        gone = await write(kit, sid, ALICE, since="3 days", ended="50 hours")  # ended before the window began
        over = await write(kit, ended, ALICE, ended="36 hours")
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET ended_at = now() WHERE id = %s", (ended,))
        await write(kit, sid, BOB)  # bob attaches: old rows are pruned
        async with kit.env.pool.connection() as conn:
            cursor = await conn.execute("SELECT request_id::text FROM runner.terminal_writer")
            kept = {row[0] for row in await cursor.fetchall()}
        assert queued in kept
        assert gone not in kept
        assert over not in kept
        await typed(kit, sid)  # claude code submits alice's queued text
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_an_acceptance_that_names_a_prompt_of_another_session_acts_for_nobody(store_dsn: str) -> None:
    """Review 1 of #680, pass 2: the journal reports such a turn as `typed_prompt`, so it is audited as a typed turn,
    but a forged or misrouted acceptance never names a person."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        before = datetime.now(UTC) - timedelta(hours=1)
        await anchor(kit, sid, before)
        foreign = uuid7()
        async with kit.env.pool.connection() as conn:
            await acting.continuation(conn, session_id=uuid7(), prompt_id=foreign, actor_id=ALICE, cause="model")
        await accept(kit, sid, (foreign, stamp()), ("typed", stamp()))  # and a prompt ID that is no UUID
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}, {"triggered_by": None, "writers": 1}]
        assert await accepted_at(kit, sid) == before  # neither moves the window of the next typed turn

    scenario(store_dsn, body)


@pytest.mark.parametrize("unsettled", ["typed", "failed", "platform"])
def test_text_of_a_prompt_the_guest_typed_is_never_the_writers(store_dsn: str, unsettled: str) -> None:
    """Review 1 of #680, pass 4: the guest typed a prompt into the pane (a person's delivery, or a prompt the platform
    wrote) that was not accepted; Claude Code may submit its text later, after the guest stopped refusing it as typed
    text, under a fresh prompt ID. Such a typed turn is nobody's, even with alice alone on the pane; once the prompt is
    settled, alice's typed turns are hers again."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        prompt = uuid7()
        async with kit.env.pool.connection() as conn:
            if unsettled == "platform":
                await acting.continuation(conn, session_id=sid, prompt_id=prompt, actor_id=BOB, cause="model")
            else:
                await conn.execute(
                    "INSERT INTO runner.prompt_delivery (event_id, session_id, state) VALUES (%s, %s, %s)",
                    (prompt, sid, unsettled),
                )
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        async with kit.env.pool.connection() as conn:  # settled: accepted, or the failure lies before the window
            await conn.execute("UPDATE runner.prompt_delivery SET state = 'accepted' WHERE event_id = %s", (prompt,))
            await conn.execute("UPDATE runner.platform_prompt SET accepted_at = now() WHERE prompt_id = %s", (prompt,))
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}, {"triggered_by": ALICE, "writers": 1}]

    scenario(store_dsn, body)


def test_a_prompt_of_the_platform_handed_over_again_is_unsettled_again(store_dsn: str) -> None:
    """Review 1 of #680, pass 5: a continuation first handed over before the window began is handed over again and
    typed into the pane; until the guest accepts it, a typed turn is nobody's (its latest hand-over counts)."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        prompt = uuid7()
        async with kit.env.pool.connection() as conn:
            await acting.continuation(conn, session_id=sid, prompt_id=prompt, actor_id=BOB, cause="model")
            await conn.execute(
                "UPDATE runner.platform_prompt SET created_at = now() - interval '1 hour',"
                " handed_at = now() - interval '1 hour' WHERE prompt_id = %s",
                (prompt,),
            )
        await anchor(kit, sid, datetime.now(UTC) - timedelta(minutes=5))  # a person's prompt after it
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)  # handed over before the window: not in the way
        async with kit.env.pool.connection() as conn:  # the platform hands it over again
            await acting.continuation(conn, session_id=sid, prompt_id=prompt, actor_id=BOB, cause="model")
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)

    scenario(store_dsn, body)


def test_a_prompt_of_the_platform_does_not_move_the_window(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        before = datetime.now(UTC) - timedelta(hours=1)
        await anchor(kit, sid, before)
        continuation = uuid7()
        async with kit.env.pool.connection() as conn:
            await acting.continuation(conn, session_id=sid, prompt_id=continuation, actor_id=ALICE, cause="model")
        await accept(kit, sid, (continuation, stamp()))
        assert await accepted_at(kit, sid) == before  # text queued before it still counts its typist
        await accept(kit, sid, (uuid7(), "not a time"))  # no guest time: the device's
        assert abs(await accepted_at(kit, sid) - datetime.now(UTC)) < timedelta(minutes=1)
        later = datetime.now(UTC) + timedelta(hours=1)
        await accept(kit, sid, (uuid7(), later.strftime("%Y-%m-%dT%H:%M:%S.000Z")))  # a guest clock ahead: now
        assert await accepted_at(kit, sid) < later - timedelta(minutes=30)

    scenario(store_dsn, body)


def test_an_open_row_of_an_earlier_daemon_run_ended_with_that_run(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = datetime.now(UTC) - timedelta(hours=1)
    monkeypatch.setattr(writers, "BOOT_AT", began)  # this daemon run began an hour ago

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, BOB, since="2 hours", boot=str(uuid7()))  # never ended: its daemon went
        await write(kit, sid, ALICE)
        await anchor(kit, sid, began - timedelta(minutes=5))  # the previous acceptance just before this run began
        await accept(kit, sid, (uuid7(), stamp(timedelta(minutes=50))))
        assert await actor(kit, sid) == (None, True)  # bob's connection may have lasted into the window
        await anchor(kit, sid, began + timedelta(minutes=11))  # the previous acceptance well after this run began
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)  # bob's ended when this run began, before the window

    scenario(store_dsn, body)


def test_typed_text_in_an_open_turn_of_another_person_leaves_it_to_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=BOB)  # bob's signed prompt runs
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            found = await acting.prompt_accepted(conn, sid, uuid7(), context=kit.env.context, at=stamp(), keyed=True)
        assert found == acting.Typed(actor=None, writers=1)  # a second author in the open turn (ADR-070)
        assert await actor(kit, sid) == (None, True)

    scenario(store_dsn, body)


def test_without_the_verified_log_the_typed_turn_acts_for_nobody(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            found = await acting.prompt_accepted(conn, sid, uuid7(), at=stamp(), keyed=True)
        assert found == acting.Typed(actor=None, writers=1)

    scenario(store_dsn, body)


def test_typed_text_the_guest_did_not_see_keyed_acts_for_nobody(store_dsn: str) -> None:
    """Review 1 of #680, pass 6: a process of the session calls the guest's UserPromptSubmit hook itself (with the
    session's token); no write client sent keys, so the guest does not mark the acceptance `keyed` - nobody's, even with
    alice alone on the pane. A record without the guest's time is nobody's as well."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        await accept(kit, sid, (uuid7(), stamp()), keyed=False)
        assert await actor(kit, sid) == (None, True)
        async with kit.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (sid,))
            found = await acting.prompt_accepted(conn, sid, uuid7(), context=kit.env.context, keyed=True)
        assert found == acting.Typed(actor=None, writers=1)  # no `at`: when alice attached cannot be compared
        await typed(kit, sid)
        assert await actor(kit, sid) == (ALICE, True)

    scenario(store_dsn, body)


def test_queued_texts_of_a_person_who_left_never_become_another_persons(store_dsn: str) -> None:
    """Review 1 of #680, pass 6: alice queued two texts in a long turn and left half an hour before it ended; Claude
    Code submits them as two turns. The first is nobody's (alice is not on the pane) and moves no window, so bob, who
    attached meanwhile, is not alone in the window of the second: nobody's too, never bob's."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await anchor(kit, sid, datetime.now(UTC) - timedelta(hours=2))
        await write(kit, sid, ALICE, since="100 minutes", ended="30 minutes")
        await typed(kit, sid)  # the first queued text
        assert await actor(kit, sid) == (None, True)
        await write(kit, sid, BOB, since="10 seconds")
        await typed(kit, sid)  # the second queued text, alice's as well
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}, {"triggered_by": None, "writers": 2}]

    scenario(store_dsn, body)


def test_an_open_row_without_a_relayed_terminal_is_never_there(store_dsn: str) -> None:
    """Review 1 of #680, pass 6: alice's end could not be stored (`writer_unclosed`), so her row stays open; this daemon
    relays no terminal of the session any more, so she counts in the window but is never named."""

    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, ALICE)
        attached.COUNTS.pop(sid)  # her connection ended; its end was not stored
        await typed(kit, sid)
        assert await actor(kit, sid) == (None, True)
        assert await typed_rows(kit) == [{"triggered_by": None, "writers": 1}]

    scenario(store_dsn, body)


def test_a_continuation_of_this_session_is_no_typed_turn(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None)
        await write(kit, sid, BOB)
        continuation = uuid7()
        async with kit.env.pool.connection() as conn:
            await acting.continuation(conn, session_id=sid, prompt_id=continuation, actor_id=ALICE, cause="model")
            await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (sid,))
            assert await acting.prompt_accepted(conn, sid, continuation, context=kit.env.context) is None
            assert await acting.typed_writers(conn, sid, continuation) is None
        assert await actor(kit, sid) == (ALICE, True)  # the continuation's person, the writer does not count
        assert await typed_rows(kit) == []

    scenario(store_dsn, body)


def test_a_child_session_has_no_typed_turn(store_dsn: str) -> None:
    async def body(kit: OKit) -> None:
        sid = await kit.session(actor=None, depth=1)
        await write(kit, sid, ALICE)
        async with kit.env.pool.connection() as conn:
            assert await acting.typed_writers(conn, sid, uuid7()) is None  # a subagent's pane is never attached

    scenario(store_dsn, body)


def test_the_guest_time_is_a_contract_time_only() -> None:
    assert acting.guest_time("2026-12-05T10:15:30.250Z") == datetime(2026, 12, 5, 10, 15, 30, 250000, tzinfo=UTC)
    for value in (None, 5, "2026-12-05 10:15:30", "2026-13-05T10:15:30.250Z"):
        assert acting.guest_time(value) is None


def test_the_audit_row_names_at_most_its_bound_of_writers() -> None:
    row = acting.typed_turn(task_id="t", session_id="s", typed=acting.Typed(actor=None, writers=5000))
    assert row["detail"] == {"triggered_by": None, "writers": acting.MAX_WRITERS}
    assert (row["action"], row["target_kind"], row["target_id"]) == ("session.typed_turn", "session", "s")
