"""U-GST-purge (ADR-776): the control action ``purge`` removes what is left of an ended session at once - directories,
harness file, meta file, user and its rows in the journal database - whether or not the host holds its final state,
only of an ended session and only once the runner acknowledged every journal record of it
(``sessions.SessionManager.purge``, ``control_routes/purge.py``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_guest import contexts, draftpr, screenshots, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import purge as purge_route
from agent_guest.state import StateError
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import TASK, FakeSystem, request

FIRST = "01a1ee56-5e00-7003-8f1b-340691d99fc1"
LIVE = "01a1ee56-5e00-7003-8f1b-340691d99fc2"
UNKNOWN = "01a1ee56-5e00-7003-8f1b-340691d99fc3"
OTHER_TASK = "01a1ee56-5e00-7003-8f1b-340691d99fc4"
SESSION_TABLES = ("journal", "pending", "prompt_registry", "ping", "session")


def control(client: ControlClient, session_id: str, task_id: str | None = None) -> tuple[int, object]:
    body = {"action": "purge"} if task_id is None else {"action": "purge", "task_id": task_id}
    reply = client.request("POST", f"/v1/sessions/{session_id}/control", body)
    return reply.status, reply.json()


def rows_of(context: ControlContext, session_id: str) -> dict[str, int]:
    """The rows of the session in each table of the journal database that names sessions."""
    found: dict[str, int] = {}
    with context.journal.transaction() as db:
        for table in SESSION_TABLES:
            column = "id" if table == "session" else "session_id"
            (count,) = db.execute(f"SELECT count(*) FROM {table} WHERE {column} = ?", (session_id,)).fetchone()
            found[table] = int(count)
    return found


def meta_keys(context: ControlContext) -> list[str]:
    with context.journal.transaction() as db:
        return sorted(str(row[0]) for row in db.execute("SELECT key FROM guest_meta").fetchall())


def ack_all(context: ControlContext) -> None:
    context.journal.ack(context.journal.head)


def store_rows(context: ControlContext, session_id: str) -> None:
    """A pending call, a ping, a registered prompt of the session and the draft pull-request state of its task."""
    with context.journal.transaction() as db:
        db.execute(
            "INSERT INTO pending (id, session_id, kind, request, state, created_at)"
            " VALUES (?, ?, 'operation', '{}', 'answered', 't')",
            (f"p-{session_id}", session_id),
        )
        db.execute(
            "INSERT INTO ping (id, session_id, kind, ref, created_at) VALUES (?, ?, 'operation.finished', ?, 't')",
            (f"n-{session_id}", session_id, OTHER_TASK),
        )
        db.execute(
            "INSERT INTO prompt_registry (session_id, sha256, prompt_id, registered_at) VALUES (?, 'h', 'p1', 't')",
            (session_id,),
        )
        db.execute("INSERT INTO guest_meta (key, value) VALUES (?, 'work')", (f"early_stop_scope:{session_id}",))
        db.execute("INSERT INTO guest_meta (key, value) VALUES (?, '{}')", (f"draft_pr:{TASK}",))
        db.execute("INSERT INTO guest_meta (key, value) VALUES (?, '{}')", (f"draft_pr:{OTHER_TASK}",))


def test_purge_removes_an_ended_session_at_once(
    manager: sessions.SessionManager, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    context = manager.context
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)  # ended, its final state not saved on the host: the ADR-539 cleanup would keep it
    directory = Path(manager.paths.session_dir(FIRST))
    (directory / "work").mkdir(parents=True, exist_ok=True)
    (directory / "work" / "checkout.txt").write_text("content of the task", encoding="utf-8")
    store_rows(context, FIRST)
    draftpr.settled(context).update({(TASK, "example-org/example-repo"), (OTHER_TASK, "example-org/example-repo")})
    assert manager.cleanup() == []
    before = rows_of(context, FIRST)
    assert all(before.values()), before

    # the runner has not acknowledged the session's records yet: nothing goes, it asks again
    assert control(control_client, FIRST) == (503, {"error": "unavailable", "detail": {"cause": "journal_unacked"}})
    assert directory.exists()
    assert rows_of(context, FIRST) == before

    ack_all(context)
    assert control(control_client, FIRST) == (200, {})
    assert not directory.exists()
    assert not Path(manager.paths.harness_file(FIRST)).exists()
    assert not Path(manager._meta_file(FIRST)).exists()
    assert rows_of(context, FIRST) == dict.fromkeys(SESSION_TABLES, 0)
    assert not {f"draft_pr:{TASK}", f"early_stop_scope:{FIRST}"} & set(meta_keys(context))
    assert f"draft_pr:{OTHER_TASK}" in meta_keys(context)  # another task's state stays
    assert draftpr.settled(context) == {(OTHER_TASK, "example-org/example-repo")}
    assert context.state.session(FIRST) is None
    with context.journal.transaction() as db:
        rows = db.execute("SELECT session_id, body FROM journal").fetchall()
    assert not any(FIRST in f"{session} {body}" for session, body in rows)
    assert control(control_client, FIRST) == (404, {"error": "not_found"})  # purged: the guest knows it no more


def test_purge_forgets_the_screenshot_files_of_the_session(
    manager: sessions.SessionManager, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    """Review 2 of #1041: the record of the files a screenshot tool wrote (``guest_meta`` ``screenshots:<session>``,
    written from the runner's answer to the forwarded call) goes with the purge of its session
    (``SessionManager.purge``, ``screenshots.forget``); the record of another session stays."""
    context = manager.context
    for session_id in (FIRST, LIVE):
        manager.create(request(session_id=session_id))
        pending_id = context.pending.create(session_id, "workvm", {"tool": "browser_screenshot", "arguments": {}})
        answer = {"status": "ok", "result": {"file": {"path": "shots/a.png", "name": "a.png", "bytes": 4}}}
        context.pending.answer(pending_id, answer)
    with context.journal.transaction() as db:
        assert screenshots.recorded(db, context.journal.sealer, FIRST) == {("browser_screenshot", "shots/a.png")}
    assert {screenshots.key(FIRST), screenshots.key(LIVE)} <= set(meta_keys(context))
    manager.stop(FIRST)
    ack_all(context)
    assert control(control_client, FIRST) == (200, {})
    assert screenshots.key(FIRST) not in meta_keys(context)
    assert screenshots.key(LIVE) in meta_keys(context)


def test_purge_refuses_a_session_that_has_not_ended(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    manager.create(request(session_id=LIVE))
    assert control(control_client, LIVE) == (409, {"error": "state_conflict"})
    assert Path(manager.paths.session_dir(LIVE)).exists()
    assert control(control_client, UNKNOWN) == (404, {"error": "not_found"})


def test_a_user_that_cannot_be_removed_answers_unavailable(
    manager: sessions.SessionManager, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    ack_all(manager.context)
    fake_system.fail_remove = True
    assert control(control_client, FIRST) == (503, {"error": "unavailable", "detail": {"cause": "user_left"}})
    assert rows_of(manager.context, FIRST)["session"] == 1  # the rows stay until everything else went
    fake_system.fail_remove = False
    assert control(control_client, FIRST) == (200, {})
    assert rows_of(manager.context, FIRST) == dict.fromkeys(SESSION_TABLES, 0)


def test_a_session_without_a_known_task_is_purged_too(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    ack_all(manager.context)
    Path(manager._meta_file(FIRST)).unlink()  # its identity is gone: no task to drop the draft state of
    assert manager.task_id(FIRST) is None
    draftpr.settled(manager.context).add((TASK, "example-org/example-repo"))
    assert control(control_client, FIRST) == (200, {})
    assert manager.context.state.session(FIRST) is None
    assert draftpr.settled(manager.context) == {(TASK, "example-org/example-repo")}  # no task named: kept


def test_the_task_the_runner_names_goes_when_the_meta_file_is_gone(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    """ADR-776: the ADR-539 cleanup removed the meta file that names the session's task an hour after its end; the
    runner names the task, and its draft pull-request state and cache go with the session, another task's stay."""
    context = manager.context
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    store_rows(context, FIRST)
    ack_all(context)
    Path(manager._meta_file(FIRST)).unlink()
    draftpr.settled(context).update({(TASK, "example-org/example-repo"), (OTHER_TASK, "example-org/example-repo")})
    assert control(control_client, FIRST, TASK) == (200, {})
    assert f"draft_pr:{TASK}" not in meta_keys(context)
    assert f"draft_pr:{OTHER_TASK}" in meta_keys(context)
    assert draftpr.settled(context) == {(OTHER_TASK, "example-org/example-repo")}
    assert context.state.session(FIRST) is None


def test_only_the_purge_names_a_task(manager: sessions.SessionManager, control_client: ControlClient) -> None:
    manager.create(request(session_id=LIVE))
    reply = control_client.request("POST", f"/v1/sessions/{LIVE}/control", {"action": "stop", "task_id": TASK})
    assert reply.status == 400
    assert Path(manager.paths.session_dir(LIVE)).exists()


def test_purge_of_an_unknown_session_raises_not_found(manager: sessions.SessionManager) -> None:
    with pytest.raises(StateError) as raised:
        manager.purge(UNKNOWN)
    assert raised.value.code == "not_found"


def stage_for(manager: sessions.SessionManager, session_id: str) -> Path:
    """A context staged for the session (decrypted transcript and workspace, outside its directory)."""
    staged = Path(contexts.stage_root(manager.paths.sessions_root)) / session_id
    (staged / "workspace").mkdir(parents=True)
    (staged / "workspace" / "transcript.jsonl").write_text("decrypted text of the task", encoding="utf-8")
    return staged


def test_purge_removes_the_context_staged_for_the_session(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    ack_all(manager.context)
    staged = stage_for(manager, FIRST)
    other = stage_for(manager, LIVE)
    assert control(control_client, FIRST) == (200, {})
    assert not staged.exists()
    assert other.exists()  # another session's staging stays


def test_purge_of_an_unknown_session_removes_its_staged_context(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    staged = stage_for(manager, UNKNOWN)
    assert control(control_client, UNKNOWN) == (404, {"error": "not_found"})  # the runner counts it as purged
    assert not staged.exists()


def test_a_purged_session_leaves_no_text_in_the_journal_files(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    context = manager.context
    marker = "purged-session-text-7f3a9c"
    manager.create(request(session_id=FIRST))
    manager.stop(FIRST)
    with context.journal.transaction() as db:
        db.execute(
            "INSERT INTO pending (id, session_id, kind, request, state, created_at)"
            " VALUES ('p-marker', ?, 'operation', ?, 'answered', 't')",
            (FIRST, json.dumps({"text": marker})),
        )
    ack_all(context)
    context.journal.checkpoint()  # the text in the database file as well as in the WAL
    path = Path(context.journal._path or "")
    wal = Path(f"{path}-wal")
    assert marker.encode() in path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
    assert control(control_client, FIRST) == (200, {})
    assert marker.encode() not in path.read_bytes()
    assert not wal.exists() or marker.encode() not in wal.read_bytes()
    with context.journal.transaction() as db:
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_truncate_of_a_closed_journal_does_nothing(manager: sessions.SessionManager) -> None:
    journal = manager.context.journal
    journal.close()
    journal.truncate()


def test_the_module_registers_the_action() -> None:
    assert sessions.control_actions()["purge"] is purge_route.purge
    assert set(purge_route.CONTROL_ACTIONS) == {"purge"}
