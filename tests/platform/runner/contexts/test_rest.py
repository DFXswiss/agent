"""U-RUN-contexts (sessions at rest, ADR-4681 section 8): the device tells the hub for each rest of a main session
whether git holds every file of it and whether a terminal is attached - once per rest, again when an answer changes, and
only a hub that knows the report. A report never gets into a later turn, and no terminal is forgotten."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from agent_runner.contexts import rest, store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.subagents import guest_features
from agent_runner.sync import outbox
from agent_runner.sync.outbox import open_item
from agent_runner.terminal import attached
from agent_runner.terminal import requests as terminal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from .kit import CKit, transport_error
from .test_checkpoint import AT, due_rows, guest_changes, idle_for, observe, prepared, turn_start


@pytest.fixture(autouse=True)
def nobody_attached() -> Iterator[None]:
    attached.clear()
    yield
    attached.clear()


def api(ck: CKit, version: int) -> None:
    """The hub's desired state names `contexts.api` `version`."""
    senv = ck.contexts.sessions
    found = dict(senv.desired or {})
    contexts: Any = found.get("contexts") or {}
    senv.desired = {**found, "contexts": {**contexts, "api": version}}


async def reports(ck: CKit) -> list[tuple[str, bool]]:
    return [(item["detail"]["workspace"], item["detail"]["terminal"]) for item in await ck.audits(rest.ACTION)]


async def attaches(ck: CKit) -> list[int | None]:
    """How many terminals each report covers, None for one that does not say it."""
    return [item["detail"].get("attaches") for item in await ck.audits(rest.ACTION)]


@contextlib.asynccontextmanager
async def granted(ck: CKit, sid: str) -> AsyncIterator[None]:
    """A person's terminal on the session, as `terminal.requests` counts it before it is granted."""
    with attached.held(sid):
        await terminal.hold(ck.contexts.sessions.context, sid)
        yield


async def says(ck: CKit, sid: str, state: str) -> None:
    """The newest checkpoint of the session ended with this workspace state."""
    answer = state if state in store.WORKSPACE_ANSWERS else None
    async with ck.pk.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.context_session SET checkpoint_state = %s, workspace_state = %s, due_at = NULL"
            " WHERE session_id = %s",
            (state, answer, sid),
        )


async def stored(ck: CKit, sid: str) -> tuple[Any, ...]:
    """How the newest request ended, and what is known of the workspace of this rest."""
    async with ck.pk.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT checkpoint_state, workspace_state FROM runner.context_session WHERE session_id = %s", (sid,)
        )
        [row] = await cur.fetchall()
    return tuple(row)


@pytest.mark.parametrize(("error", "outcome"), [("state_conflict", "nothing"), ("size_exceeded", "impossible")])
@pytest.mark.parametrize(
    ("cause", "word"), [("workspace_clean", "git"), ("workspace_unsaved", "git_unsaved"), (None, "unknown")]
)
def test_a_conversation_that_cannot_be_saved_still_answers_for_the_workspace(
    rig: Rig, *, error: str, outcome: str, cause: str | None, word: str
) -> None:
    """A finished turn whose conversation has no complete turn or is over its limit ends without a checkpoint. Its task
    may close all the same when git holds the workspace; only a guest that names nothing leaves it unknown."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        await observe(ck, sid, state="idle", at=AT)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 409, error, cause=cause)
        assert await Checkpointer(ck.contexts).round() == 1
        assert await stored(ck, sid) == (outcome, None if cause is None else word)
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [(word, False)]

    run(rig, body)


def test_a_later_request_without_an_answer_takes_none_away(rig: Rig) -> None:
    """The idle session is suspended and its VM deleted: no file changed since git was found to hold everything."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        await observe(ck, sid, state="suspended", at=AT)
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        assert await rest.round(ck.contexts) == 1  # the new state is reported at once: the answer is known
        vm = await ck.pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (vm.id,))
        assert await Checkpointer(ck.contexts).round() == 1
        assert await stored(ck, sid) == ("dropped", "git")
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("git", False)] * 2

    run(rig, body)


def test_a_turn_makes_the_answer_of_the_rest_before_void(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        await turn_start(ck, sid)
        assert (await stored(ck, sid))[1] is None
        await says(ck, sid, "git")  # a periodic checkpoint during the turn
        await observe(ck, sid, state="idle", at=AT)
        assert (await stored(ck, sid))[1] is None
        assert await rest.round(ck.contexts) == 0

    run(rig, body)


def test_a_dropped_request_without_an_answer_is_made_again(rig: Rig) -> None:
    """A fault that outlasted every attempt must not leave the task open for ever: the resting session is asked again
    an hour later, and never one whose answer is known or whose VM is gone."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 403, "forbidden")
        assert await Checkpointer(ck.contexts).round() == 1
        assert await stored(ck, sid) == ("dropped", None)
        assert await rest.round(ck.contexts) == 1
        assert await due_rows(ck) == []  # not before the hour is over
        await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
        await rest.round(ck.contexts)
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        ck.guest.fail["export_context"] = GuestRefused("context_export", 409, "state_conflict", cause="workspace_clean")
        assert await Checkpointer(ck.contexts).round() == 1
        assert await rest.round(ck.contexts) == 1
        await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
        assert await rest.round(ck.contexts) == 0
        assert await due_rows(ck) == []
        assert await reports(ck) == [("unknown", False), ("git", False)]

    run(rig, body)


@pytest.mark.parametrize(
    ("state", "word"),
    [("git", "git"), ("git_unsaved", "git_unsaved"), ("dropped", "unknown"), ("nothing", "unknown")],
)
def test_a_rest_is_reported_once_after_its_checkpoint(rig: Rig, state: str, word: str) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        assert await rest.round(ck.contexts) == 0  # the session works
        await observe(ck, sid, state="idle", at=AT)
        assert await rest.round(ck.contexts) == 0  # its checkpoint is due: there is no answer yet
        await says(ck, sid, state)
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [(word, False)]

    run(rig, body)


def test_the_next_rest_is_reported_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        for _ in range(2):
            await observe(ck, sid, state="idle", at=AT)
            await says(ck, sid, "git")
            assert await rest.round(ck.contexts) == 1
            await turn_start(ck, sid)
            assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("git", False)] * 2

    run(rig, body)


def test_an_attached_terminal_is_reported_at_once_and_its_end_needs_a_new_checkpoint(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        async with granted(ck, sid):
            assert await rest.round(ck.contexts) == 1  # also while the checkpoint is due
            assert await rest.round(ck.contexts) == 0  # once
            assert await reports(ck) == [("unknown", True)]
            await says(ck, sid, "git")
            assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0  # gone: what the person changed is in no checkpoint yet
        assert await rest.round(ck.contexts) == 0
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        await says(ck, sid, "git_unsaved")
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", True), ("git", True), ("git_unsaved", False)]
        assert await attaches(ck) == [1, 1, 1]

    run(rig, body)


@pytest.mark.parametrize("reported", [True, False])
def test_a_terminal_that_a_restart_ended_is_noticed(rig: Rig, *, reported: bool) -> None:
    """Red before for one that no round had reported: only the memory of the daemon knew it, and the clean answer of
    the time before it stayed."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        async with granted(ck, sid):
            if reported:
                assert await rest.round(ck.contexts) == 1
        attached.clear()  # the daemon started again
        assert await rest.round(ck.contexts) == 0
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        assert (await stored(ck, sid))[1] is None
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        assert (await attaches(ck))[-1] == 1

    run(rig, body)


def test_a_short_terminal_on_a_session_beyond_the_page_is_not_forgotten(rig: Rig) -> None:
    """Red before: the round emptied the list of attached sessions, read a full page without this one, and the next
    round reported the clean answer of the time before the terminal."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        for number in range(2, rest.LIMIT + 3):
            other = await ck.pk.add_session(number, task=uuid7())
            async with env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, last_at, turn_ended,"
                    " workspace_state) SELECT id, task_id, org_id, wg_id, now() + interval '1 hour', true, 'git'"
                    " FROM runner.session WHERE id = %s",
                    (other,),
                )
        async with granted(ck, sid):
            pass
        assert await rest.round(ck.contexts) == rest.LIMIT  # the others fill the page
        assert await rest.round(ck.contexts) == 1  # the last of them, and the terminal is seen to be gone
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        assert sid not in {item["session_id"] for item in await ck.audits(rest.ACTION)}

    run(rig, body)


def test_a_turn_that_begins_during_the_report_comes_after_it(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the turn and its end were stored while the round held the row it had read, so the report of the rest
    before got the later number and the hub took it for a proof of the new rest."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        outbox = type(ck.contexts.sessions.outbox)
        original = outbox.enqueue
        turns: list[asyncio.Task[None]] = []

        async def turn() -> None:
            await turn_start(ck, sid)
            await observe(ck, sid, state="idle", at=AT)

        async def enqueue(self: Any, conn: Any, kind: str, item: Any) -> int:
            if kind == "audit" and item["action"] == rest.ACTION and not turns:  # only during the first report
                turns.append(asyncio.ensure_future(turn()))
                await asyncio.sleep(0.5)
                assert not turns[0].done()  # it waits for the report
            return int(await original(self, conn, kind, item))

        monkeypatch.setattr(outbox, "enqueue", enqueue)
        assert await rest.round(ck.contexts) == 1
        await asyncio.wait_for(turns[0], 10)
        rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
        items = [(kind, open_item(env.sync.storage_key, seq, kind, bytes(blob))) for seq, kind, blob in rows]
        [at] = [n for n, (kind, item) in enumerate(items) if kind == "audit" and item["action"] == rest.ACTION]
        later = [item["state"] for kind, item in items[at:] if kind == "session_transition"]
        assert later == ["working", "idle"]
        assert await rest.round(ck.contexts) == 0  # nothing of the earlier report is kept for the new rest
        await says(ck, sid, "git_unsaved")
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False), ("git_unsaved", False)]

    run(rig, body)


def test_a_report_read_before_a_turn_began_is_not_sent(rig: Rig) -> None:
    """The turn's transaction came first: the round waits for it, reads the row again and has nothing to say."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        async with ck.contexts.sessions.transaction() as conn:
            await store.working_since(conn, sid, ck.contexts.now())
            waiting = asyncio.ensure_future(rest.round(ck.contexts))
            await asyncio.sleep(0.5)
            assert not waiting.done()
        assert await asyncio.wait_for(waiting, 10) == 0
        assert await reports(ck) == []

    run(rig, body)


def test_only_a_main_session_counts_its_terminals(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        child = await ck.pk.add_session(2, depth=1)
        for session, numbers in ((sid, [1, 2]), (child, [None, None])):
            assert [await terminal.hold(env.context, session) for _ in range(2)] == numbers
        rows = await env.rows("SELECT session_id::text, terminal_attaches, terminal_open FROM runner.context_session")
        assert rows == [(sid, 2, True)]

    run(rig, body)


def test_an_older_hub_gets_no_report_and_a_newer_one_the_present_rest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API - 1)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 0
        api(ck, rest.BOUND_API)  # the hub is updated while the session rests
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False)]

    run(rig, body)


def test_a_hub_that_holds_no_task_for_a_terminal_never_hears_that_git_holds_the_files(rig: Rig) -> None:
    """It would close the task while a person types: it gets `unknown`, in the form it knows, until it is updated."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        api(ck, rest.BOUND_API)
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False), ("git", False)]
        assert await attaches(ck) == [None, 0]

    run(rig, body)


def listed(ck: CKit, sid: str, **changes: Any) -> None:
    """The hub's next device state lists the session, as `changes` say."""
    session = {"session_id": sid, "state": "idle", **changes}
    ck.hub.answers[rest.STATE_TARGET] = [{"state": "active", "sessions": [session]}]


async def pushed(ck: CKit) -> None:
    """The hub acknowledged everything the device queued."""
    async with ck.pk.env.pool.connection() as conn:
        await outbox.acknowledge(conn, await outbox.last_origin_seq(conn))


def test_an_older_hubs_clean_report_is_replaced_before_a_terminal_is_granted(rig: Rig) -> None:
    """Red before: nothing waited for the hub, which had `git` from before the runner was updated and closed the task
    until the report of the terminal reached it."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        async with env.pool.connection() as conn:  # what the runner before the update reported
            await conn.execute("UPDATE runner.context_session SET rest_reported = 'git' WHERE session_id = %s", (sid,))
        async with granted(ck, sid):
            listed(ck, sid)
            waiting = asyncio.ensure_future(rest.confirmed(ck.contexts, sid, seconds=30))
            await asyncio.sleep(3 * rest.PAUSE_S)
            assert not waiting.done()
            assert await reports(ck) == [("unknown", True)]
            assert ("GET", rest.STATE_TARGET) not in ck.hub.targets  # only after the report arrived
            await pushed(ck)
            assert await asyncio.wait_for(waiting, 30) is True
            assert await reports(ck) == [("unknown", True)]

    run(rig, body)


def test_a_terminal_is_proven_only_by_a_hub_that_still_runs_the_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        async with granted(ck, sid):
            assert await rest.confirmed(ck.contexts, sid, seconds=1) is False  # the hub acknowledged nothing in time
            await pushed(ck)
            for changes in ({"session_id": uuid7()}, {"state": "stopping"}, {"task_closed": True}):
                listed(ck, sid, **changes)  # the close came before the report
                assert await rest.confirmed(ck.contexts, sid, seconds=30) is False
            ck.hub.answers[rest.STATE_TARGET] = [{"state": "revoked"}]
            assert await rest.confirmed(ck.contexts, sid, seconds=30) is False
            ck.hub.target_errors[rest.STATE_TARGET] = [transport_error()]
            assert await rest.confirmed(ck.contexts, sid, seconds=30) is False
            listed(ck, sid, task_closed=False)
            assert await rest.confirmed(ck.contexts, sid, seconds=30) is True

    run(rig, body)


def test_a_hub_that_closes_nothing_on_a_report_has_nothing_to_prove(rig: Rig) -> None:
    """It must not lock everybody out of the terminal; a hub that did not say yet what it takes proves nothing."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await observe(ck, sid, state="idle", at=AT)
        async with granted(ck, sid):
            api(ck, rest.REST_API - 1)
            assert await rest.confirmed(ck.contexts, sid, seconds=30) is True
            assert await reports(ck) == []
            ck.contexts.sessions.desired = None
            assert await rest.confirmed(ck.contexts, sid, seconds=1) is False

    run(rig, body)


def test_a_real_checkpoint_leads_to_the_report(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        assert await Checkpointer(ck.contexts).round() == 1
        assert await rest.round(ck.contexts) == 1
        [(_, terminal)] = await reports(ck)
        assert terminal is False

    run(rig, body)
