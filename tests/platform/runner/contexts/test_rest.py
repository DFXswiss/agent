"""U-RUN-contexts (sessions at rest, ADR-4681 section 8): the device tells the hub for each rest of a main session
whether git holds every file of it and whether a terminal is attached - once per rest, again when an answer changes, and
only a hub that knows the report."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_runner.contexts import rest, store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.subagents import guest_features
from agent_runner.terminal import attached

from ..prompts.kit import run
from ..reconcile.rig import Rig
from .kit import CKit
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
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
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        with attached.held(sid):
            assert await rest.round(ck.contexts) == 1  # also while the checkpoint is due
            assert await reports(ck) == [("unknown", True)]
            await says(ck, sid, "git")
            assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0  # it was attached since the round before
        assert await rest.round(ck.contexts) == 0  # gone: what the person changed is in no checkpoint yet
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        await says(ck, sid, "git_unsaved")
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", True), ("git", True), ("git_unsaved", False)]

    run(rig, body)


def test_a_terminal_that_a_restart_ended_is_noticed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        with attached.held(sid):
            assert await rest.round(ck.contexts) == 1
        attached.clear()  # the daemon started again
        assert await rest.round(ck.contexts) == 0
        assert [row.session_id for row in await due_rows(ck)] == [sid]

    run(rig, body)


def test_an_older_hub_gets_no_report_and_a_newer_one_the_present_rest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API - 1)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 0
        api(ck, rest.REST_API)  # the hub is updated while the session rests
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False)]

    run(rig, body)


def test_a_real_checkpoint_leads_to_the_report(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.REST_API)
        await observe(ck, sid, state="idle", at=AT)
        assert await Checkpointer(ck.contexts).round() == 1
        assert await rest.round(ck.contexts) == 1
        [(_, terminal)] = await reports(ck)
        assert terminal is False

    run(rig, body)
