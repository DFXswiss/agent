"""U-RUN-contexts (sessions at rest, ADR-4681 section 8): the device tells the hub for each rest of a main session
whether git holds every file of it and whether a terminal is attached - once per rest, again when an answer changes, and
only a hub that knows the report. A report never gets into a later turn, and no terminal is forgotten."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from agent_runner.contexts import gittree, rest, store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.sessions.journal import HANDLERS
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.stop import stop_session
from agent_runner.store.migrate import MIGRATIONS_DIR
from agent_runner.subagents import guest_features
from agent_runner.sync import outbox
from agent_runner.sync.outbox import open_item
from agent_runner.terminal import attached
from agent_runner.terminal import requests as terminal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG
from ..terminal.test_requests import BODY, Flow, Wire, joined, options
from .kit import CONVERSATION, TURN, CKit, context_json, tar_bytes
from .test_checkpoint import AT, due_rows, guest_changes, idle_for, objects_due, observe, prepared, turn_start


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


@pytest.mark.parametrize("state", ["stopped", "failed"])
def test_a_dropped_request_of_an_ended_session_is_not_made_again(rig: Rig, state: str) -> None:
    """The end of the session was its last request: the device adds none by a time of its own (ADR-820), also while the
    VM runs."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state=state, at=AT)
        vm = await ck.pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
        ck.guest.fail["export_context"] = GuestRefused("context_export", 403, "forbidden")
        assert await Checkpointer(ck.contexts).round() == 1  # the request of the end is carried out
        assert await stored(ck, sid) == ("dropped", None)
        assert await rest.round(ck.contexts) == 1
        for _ in range(2):
            await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
            assert await rest.round(ck.contexts) == 0
            assert await objects_due(ck, vm.id) == []
        assert await reports(ck) == [("unknown", False)]

    run(rig, body)


async def updated(conn: Any, *, private: bool = True, own: bool = False, marks: bool = False) -> None:
    """The store of the runner before, whose verified log calls the organization `private` or not, meets the migrations
    of this update. `own`: on a device of the organization itself, which its enrolment gave the keys. `marks`: that
    runner kept the lasting mark of an orchestrator already, since before the session ended; else the mark comes with
    the same update. The migration reads the order of the transactions, so each step is one of its own."""
    await conn.commit()
    if not marks:
        await conn.execute("UPDATE runner.schema_version SET applied_at = now() WHERE version = 20270102034527")
        await conn.commit()
    if own:
        await conn.execute("UPDATE runner.scope_key SET source = 'package'")
    await conn.execute("DELETE FROM runner.orchestrator_session")
    await conn.execute("ALTER TABLE runner.context_session DROP COLUMN recheck")
    genesis = {"body": {"type": "genesis", "private": private}, "sig": "x"}
    await conn.execute("DELETE FROM runner.log_entry WHERE org_id = %s", (ORG,))
    await conn.execute("INSERT INTO runner.log_entry VALUES (%s, 0, %s, 'x')", (ORG, json.dumps(genesis)))
    for name in ("20270101234653_rest_modes_proof", "20270102052000_former_orchestrators"):
        await conn.execute((MIGRATIONS_DIR / f"{name}.sql").read_bytes())


@pytest.mark.parametrize("modes_known", [True, False])
def test_a_proof_from_contents_alone_ends_with_the_restart_of_the_update(rig: Rig, *, modes_known: bool) -> None:
    """Somebody changed only an execute bit, and the runner before called the workspace `git`. That report may still
    wait in the outbox. The updated runner takes it back at once, before it can look again. Then it finds the changed
    bit, or stays `unknown` where nobody knows the modes of the commit."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await guest_changes(ck, guest_features.NO_WORKSPACE.name, guest_features.MODE_BITS.name)
        files, executable = {"run.sh": "1" * 40}, frozenset({"run.sh"}) if modes_known else None
        async with env.pool.connection() as conn:
            base = gittree.Base("repos/o/r", "o/r", "1" * 40, "main", files, executable=executable)
            await gittree.record_checkout(conn, sid, base)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        now = ck.contexts.now()
        async with env.pool.connection() as conn:  # the restart with the update
            await conn.execute("UPDATE runner.context_session SET last_at = %s", (now,))
            await updated(conn)
        assert await env.rows("SELECT last_at FROM runner.context_session") == [(now,)]
        assert await due_rows(ck) == []  # not before the correction
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False), ("unknown", False)]
        assert [row.session_id for row in await due_rows(ck)] == [sid]  # right behind it, by no time
        assert await rest.round(ck.contexts) == 0
        # what the guest finds: the changed bit where the request names the modes, else equal contents
        paths = ["repos/o/r/run.sh"] if modes_known else []
        unsaved = {"changed": len(paths), "deleted": 0, "outside": 0, "unread": 0, "paths": paths}
        head = json.dumps(context_json(workspace="none", workspace_files=1, unsaved=unsaved)).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head), ("transcript", None), (CONVERSATION, TURN)])
        assert await Checkpointer(ck.contexts).round() == 1
        assert ("executable_bits" in (ck.guest.trees[sid] or [{}])[0]) is modes_known
        assert await stored(ck, sid) == (("git_unsaved", "git_unsaved") if modes_known else ("git", None))
        assert await rest.round(ck.contexts) == (1 if modes_known else 0)
        assert (await reports(ck))[-1] == ("git_unsaved" if modes_known else "unknown", False)

    run(rig, body)


def test_each_rest_is_checked_again_only_behind_its_own_correction(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A device with more resting sessions than one round reports: the check of a session no round has reported yet
    would answer before the hub hears that the old answer is void. So it is for an earlier session of a task too, and a
    check that fails again waits its hour."""
    monkeypatch.setattr(rest, "LIMIT", 1)

    async def body(env: Any) -> None:
        ck, old = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        sids = [await ck.pk.add_session(number, task=uuid7()) for number in (2, 3)]
        newer = await ck.pk.add_session(4)
        for sid in (old, *sids, newer):
            await observe(ck, sid, state="idle", at=AT)
            await says(ck, sid, "git" if sid != newer else "git_unsaved")
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET created_at = created_at + interval '1 minute' WHERE id = %s", (newer,)
            )
            await conn.execute(
                "UPDATE runner.context_session SET rest_reported = workspace_state, last_at = %s", (ck.contexts.now(),)
            )
            await updated(conn)
        seen = []
        for _ in range(3):
            assert await rest.round(ck.contexts) == 1
            seen.append({row.session_id for row in await due_rows(ck)})
        assert [len(found) for found in seen] == [1, 2, 3]
        assert seen[0] < seen[1] < seen[2] == {old, *sids}
        async with env.pool.connection() as conn:
            for row in await due_rows(ck):
                await store.drop_due(conn, row.session_id, due_seq=row.due_seq, at=ck.contexts.now())
        await rest.round(ck.contexts)
        assert await due_rows(ck) == []

    run(rig, body)


def test_a_turn_ends_the_check_of_the_answer_an_update_took_back(rig: Rig) -> None:
    """A prompt opens a turn before any round reported the correction: a request of the next rest that is dropped waits
    its hour like every other."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        async with env.pool.connection() as conn:
            await updated(conn)
        assert await env.rows("SELECT recheck FROM runner.context_session") == [(True,)]
        await turn_start(ck, sid)
        assert await env.rows("SELECT recheck FROM runner.context_session") == [(False,)]
        await observe(ck, sid, state="idle", at=AT)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 403, "forbidden")
        assert await Checkpointer(ck.contexts).round() == 1
        assert await rest.round(ck.contexts) == 1
        assert await due_rows(ck) == []

    run(rig, body)


@pytest.mark.parametrize("vm_state", ["running", "stopped"])
def test_a_proof_of_a_session_that_ended_before_the_update_ends_without_a_new_check(rig: Rig, vm_state: str) -> None:
    """It may have been the main orchestrator, which is never checkpointed, and its answer does not tell. So its rest
    is unknown until its VM is deleted."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        vm = await ck.pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
            await conn.execute("UPDATE runner.vm SET state = %s WHERE id = %s", (vm_state, vm.id))
            await updated(conn)
            await conn.execute("UPDATE runner.context_session SET last_at = %s", (ck.contexts.now() - rest.AGAIN,))
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        assert await objects_due(ck, vm.id) == []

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


def test_a_hub_hears_what_was_compared_once_it_takes_it(rig: Rig) -> None:
    """Red before: the report did not say what stood behind its `git`, so the hub could not tell an older runner."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        for version in (rest.BOUND_API, rest.CHECKS_API):  # the hub is updated while the session rests
            api(ck, version)
            assert await rest.round(ck.contexts) == 1
            assert await rest.round(ck.contexts) == 0
        assert [item["detail"].get("checks") for item in await ck.audits(rest.ACTION)] == [None, rest.CHECKS]
        assert await reports(ck) == [("git", False)] * 2

    run(rig, body)


async def ended(env: Any, sid: str, state: str = "stopped") -> None:
    """The session ended after its turn."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))


@pytest.mark.parametrize("state", ["stopped", "failed"])
def test_an_earlier_main_session_of_the_task_is_reported_too(rig: Rig, state: str) -> None:
    """Red before: only the newest one was, so the hub never heard of files an earlier one had left."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git_unsaved")
        await ended(env, sid, state)
        newest = await ck.pk.add_session(2, state="working")
        await observe(ck, newest, state="idle", at=AT)
        await says(ck, newest, "git")
        assert await rest.round(ck.contexts) == 2
        found = {item["session_id"]: item["detail"]["workspace"] for item in await ck.audits(rest.ACTION)}
        assert found == {sid: "git_unsaved", newest: "git"}

    run(rig, body)


def test_a_checkpoint_git_held_answers_once_its_vm_is_deleted(rig: Rig) -> None:
    """Nobody knew the file modes, so its rest was `unknown`. With the VM its files are gone and git holds what the
    checkpoint named: the task must not stay open for ever for it. Red before: `unknown` stayed."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET workspace_state = NULL")
        assert await rest.round(ck.contexts) == 1
        vm = await ck.pk.vm()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (vm.id,))
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False), ("git", False)]

    run(rig, body)


@pytest.mark.parametrize("state", ["stopped", "failed"])
@pytest.mark.parametrize("vm_state", ["running", "stopped"])
def test_an_ended_session_without_an_answer_is_not_asked_by_the_time_of_the_device(
    rig: Rig, state: str, vm_state: str
) -> None:
    """Red before for the running VM: it was asked every hour for as long as that VM ran."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 403, "forbidden")
        assert await Checkpointer(ck.contexts).round() == 1
        assert await stored(ck, sid) == ("dropped", None)
        await ended(env, sid, state)
        vm = await ck.pk.vm()
        await vm_runs(env, vm.id, vm_state)
        await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        assert await objects_due(ck, vm.id) == []

    run(rig, body)


@pytest.mark.parametrize(("vm_state", "asked"), [("running", True), ("stopped", False)])
def test_a_terminal_gone_from_an_ended_session_asks_only_a_vm_that_runs(rig: Rig, vm_state: str, asked: bool) -> None:
    """Red before for the stopped VM: the request stayed due, so the VM was never replaced, and nothing was reported."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        async with granted(ck, sid):
            pass
        await ended(env, sid)
        vm = await ck.pk.vm()
        await vm_runs(env, vm.id, vm_state)
        assert await rest.round(ck.contexts) == 0  # the terminal is seen to be gone
        assert [row.session_id for row in await objects_due(ck, vm.id)] == [sid] * asked
        if asked:
            return
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        await vm_runs(env, vm.id, "running")
        await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
        assert await rest.round(ck.contexts) == 0
        assert await objects_due(ck, vm.id) == []

    run(rig, body)


async def unreachable(ck: CKit) -> None:
    """The VM's guest does not answer any more: the runner fails its sessions itself, with no record of the guest."""
    await SessionService(ck.pk.kit.session_env, handlers=HANDLERS).vm_unreachable(await ck.pk.vm())


@pytest.mark.parametrize("end", ["failed", "stopped"])
def test_a_session_the_runner_ends_in_the_middle_of_its_turn_is_reported(rig: Rig, end: str) -> None:
    """ADR-4681 section 8. Red before: only a record of the guest ended the turn, so no report was ever sent. The device
    asks the ended session by no time of its own; the record its guest still sends later asks it."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        await turn_start(ck, sid)
        vm = await ck.pk.vm()
        if end == "failed":
            await unreachable(ck)
        else:  # its VM does not run, so no guest says that the session stopped
            await vm_runs(env, vm.id, "stopped")
            assert await stop_session(ck.pk.kit.session_env, sid)
            await vm_runs(env, vm.id, "running")
        assert (await ck.pk.session(sid)).state == end
        assert await rest.round(ck.contexts) == 1
        assert await objects_due(ck, vm.id) == []  # a due request would keep a dead VM from being replaced
        await idle_for(env, sid, int(rest.AGAIN.total_seconds()) + 1)
        assert await rest.round(ck.contexts) == 0
        assert await objects_due(ck, vm.id) == []
        await observe(ck, sid, state="failed", at=AT)
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 409, "state_conflict", cause="workspace_clean")
        assert await Checkpointer(ck.contexts).round() == 1
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False), ("unknown", False), ("git", False)]

    run(rig, body)


async def vm_runs(env: Any, vm_id: str, state: str) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.vm SET state = %s WHERE id = %s", (state, vm_id))


def test_an_export_begun_before_the_runner_ended_the_turn_is_no_answer(rig: Rig) -> None:
    """The periodic checkpoint read the workspace while the agent worked: it proves nothing of the rest."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.CHECKS_API)
        await observe(ck, sid, state="idle", at=AT)
        await turn_start(ck, sid)
        [export] = await due_rows(ck)
        await unreachable(ck)
        async with env.pool.connection() as conn:
            await store.taken(conn, sid, due_seq=export.due_seq, sha256="a" * 64, workspace="git", at=ck.contexts.now())
        assert (await stored(ck, sid))[1] is None
        assert [row.session_id for row in await due_rows(ck)] == [sid]

    run(rig, body)


@pytest.mark.parametrize("depth", [0, 1])
def test_a_session_that_never_worked_and_a_subagent_have_no_rest(rig: Rig, depth: int) -> None:
    async def body(env: Any) -> None:
        ck = (await prepared(env, state="idle"))[0]
        api(ck, rest.CHECKS_API)
        other = await ck.pk.add_session(2, state="working", depth=depth)
        if depth:
            await turn_start(ck, other)
        await unreachable(ck)
        assert (await ck.pk.session(other)).state == "failed"
        assert await rest.round(ck.contexts) == 0

    run(rig, body)


@pytest.mark.parametrize("version", [rest.REST_API - 1, rest.REST_API, rest.BOUND_API])
def test_a_report_the_outbox_passed_on_grants_no_terminal(rig: Rig, version: int) -> None:
    """Red before: the outbox stood behind the report of the terminal and the device state listed an open task, which
    counted as the proof. A rejected report moves the outbox on just the same, and the hub may keep the clean report of
    before: without its answer to the join nobody gets the terminal, whatever `contexts.api` it names."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, version)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        await rest.round(ck.contexts)
        flow = Flow({**BODY, "session": sid})

        async def locate(_context: Any, _session: str) -> tuple[str, str | None] | None:
            return "idle", "agent-vm-1"

        async def hold(_context: Any, session: str) -> int | None:
            number = await terminal.hold(ck.contexts.sessions.context, session)
            sent = await rest.round(ck.contexts)
            assert sent == (1 if version >= rest.REST_API else 0)
            async with env.pool.connection() as conn:  # accepted or rejected: the position is the same
                await outbox.acknowledge(conn, await outbox.last_origin_seq(conn))
            return number

        listed = {"session_id": sid, "state": "idle", "task_closed": False}
        ck.hub.answers["/v1/device/state"] = [{"state": "active", "sessions": [listed]}]
        flow.context.terminal_options = options(Wire(), locate=locate, hold=hold, connect=joined(None))
        await terminal.terminal_attach(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": "flow_unavailable"}, True)]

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
