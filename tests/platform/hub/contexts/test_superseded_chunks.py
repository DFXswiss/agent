"""U-HUB-contexts (owner's decision (a) under E-66/E-67, task 01a2699c; migration
20261214102521_superseded_chunks_kept_out): a checkpoint that a newer complete checkpoint of the same session AND the
same conversation supersedes in the commit that completes that successor moves to `hub.context_object_removed` with
`chunks_kept` false and without its chunks; every other removal of a checkpoint, log or upload keeps archiving its
chunks - also when the conversation changed (`/clear`, a resume under a new ID), is unknown (an older runner), the
checkpoint was sealed before 2026-12-12, or the successor was not written in the removing transaction.

On real PostgreSQL: the commits go through the hub's own commit route with the runner's `conversation_id`
(`agent_hub.contexts.store.commit`), the retention and expiry through their jobs, the writer's paths as raw SQL in
one transaction; the cascade order the migration relies on is checked here as well.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import jobs
from agent_hub.contexts import store as contexts_store
from agent_hub.storage import contexts as retention
from tests.platform.hub.contexts.support import Checkpoints, Limits, Sealed

Connection = psycopg.Connection[Any]

CONVERSATION = "6f1d2c3b-4a5e-4f60-9a1b-2c3d4e5f6a7b"
"""Claude Code's conversation ID (version 4) of the checkpoints of these tests."""
CLEARED = "0a9b8c7d-6e5f-4a3b-8c2d-1e0f9a8b7c6d"
"""The conversation after `/clear` or a resume under a new ID: same platform session, another conversation file."""
AFTER_CUT = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
"""A creation time at the hub after 2026-12-12 (no workspace, file history or pictures in the checkpoint)."""
BEFORE_CUT = datetime(2026, 12, 11, 23, 59, 59, tzinfo=UTC)


def saved(
    checkpoints: Checkpoints,
    task: str,
    session: str,
    *,
    conversation: str | None = CONVERSATION,
    created: datetime = AFTER_CUT,
) -> Sealed:
    """A checkpoint committed through the hub's route with the runner's `conversation_id` (None: an older runner
    sends none), created at the hub at `created`."""
    sealed = checkpoints.seal(task, session)
    checkpoints.upload(sealed, session)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.context_object SET created_at = %s WHERE id = %s", created, sealed.object_id
    )
    body: dict[str, Any] = {"manifest": sealed.manifest, "sig": sealed.sig}
    if conversation is not None:
        body["conversation_id"] = conversation
    response = checkpoints.client().post(f"/v1/device/contexts/{sealed.object_id}/commit", json=body)
    assert response.status_code == 200, response.text
    return sealed


def archived(checkpoints: Checkpoints) -> dict[str, tuple[bool | None, int]]:
    """Archived object -> (`chunks_kept` of its newest archive row, the number of its archived chunks)."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT DISTINCT ON (r.id) r.id, r.chunks_kept,"
        " (SELECT count(*) FROM hub.context_chunk_removed c WHERE c.object_id = r.id)"
        " FROM hub.context_object_removed r ORDER BY r.id, r.removed_seq DESC"
    )
    return {str(row[0]): (row[1], int(row[2])) for row in rows}


def live_chunks(checkpoints: Checkpoints, object_id: str) -> int:
    rows = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk WHERE object_id = %s", object_id)
    return int(rows[0][0])


def second_session(checkpoints: Checkpoints, task: str) -> str:
    """A further main session of `task`, created now on the hub clock (a later run of the task)."""
    desk = checkpoints.outbox.desk
    _other_task, session = checkpoints.outbox.session()
    desk.execute("UPDATE hub.session SET task_id = %s, created_at = %s WHERE id = %s", task, desk.hub.clock(), session)
    return session


@contextmanager
def one_transaction(checkpoints: Checkpoints) -> Iterator[Connection]:
    """A writer transaction (the hub's own role)."""
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        yield connection


def touch(connection: Connection, object_id: str) -> None:
    """Write a new version of the row in this transaction, as the commit route's completion of a successor does."""
    connection.execute("UPDATE hub.context_object SET updated_at = updated_at WHERE id = %s", (object_id,))


def clone(
    connection: Connection,
    source: str,
    object_id: str,
    *,
    kind: str = "context",
    state: str = "complete",
    conversation: str | None = CONVERSATION,
) -> None:
    """A row like the live `source` under `object_id` (with one chunk), its kind, state and conversation changed."""
    connection.execute(
        "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch,"
        " digest, manifest_text, sig, created_at, updated_at, completed_at, kind, conversation_id) SELECT %(id)s::uuid,"
        " org_id, wg_id, task_id, session_id, author_id, %(state)s::text, 1, 3, epoch, digest, manifest_text, sig,"
        " created_at, updated_at, CASE WHEN %(state)s::text = 'complete' THEN completed_at END, %(kind)s::text,"
        " %(conversation)s::uuid FROM hub.context_object WHERE id = %(source)s::uuid",
        {"id": object_id, "state": state, "kind": kind, "conversation": conversation, "source": source},
    )
    connection.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
        (object_id, b"ct!", bytes(32)),
    )


def again(connection: Connection, object_id: str) -> None:
    """The removed object's row (its first archived version) and one chunk inserted again under the same ID."""
    connection.execute(
        "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch,"
        " digest, manifest_text, sig, created_at, updated_at, completed_at, kind, conversation_id) SELECT id, org_id,"
        " wg_id, task_id, session_id, author_id, state, 1, 3, epoch, digest, manifest_text, sig, created_at,"
        " updated_at, completed_at, kind, conversation_id FROM hub.context_object_removed WHERE id = %s"
        " ORDER BY removed_seq LIMIT 1",
        (object_id,),
    )
    connection.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
        (object_id, b"ct!", bytes(32)),
    )


def delete(connection: Connection, *object_ids: str) -> None:
    connection.execute("DELETE FROM hub.context_object WHERE id = ANY(%s::uuid[])", (list(object_ids),))


def two(checkpoints: Checkpoints, limits: Limits, **options: Any) -> tuple[str, str, Sealed, Sealed]:
    """Two live checkpoints of one session and conversation (`context_keep` 2: nothing pruned)."""
    limits(context_keep=2)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session, **options)
    checkpoints.outbox.hub.clock.advance(1)
    second = saved(checkpoints, task, session, **options)
    assert archived(checkpoints) == {}
    return task, session, first, second


# --- the commit route ----------------------------------------------------------------------------------------------


def test_two_commits_of_one_conversation_archive_the_first_without_its_chunks(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = saved(checkpoints, task, session)
    # pruned by the second's commit: its row is archived, flagged, and none of its two chunks
    assert archived(checkpoints) == {first.object_id: (False, 0)}
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk_removed") == [(0,)]
    assert live_chunks(checkpoints, first.object_id) == 0
    assert live_chunks(checkpoints, second.object_id) == 2
    row = checkpoints.outbox.desk.rows(
        "SELECT session_id::text, conversation_id::text, kind, state, chunks, size FROM hub.context_object_removed"
    )
    assert row == [(session, CONVERSATION, "context", "complete", 2, first.manifest["size"])]
    stored = checkpoints.outbox.desk.rows("SELECT conversation_id::text FROM hub.context_object")
    assert stored == [(CONVERSATION,)]


def test_another_conversation_of_the_same_session_keeps_the_chunks(checkpoints: Checkpoints, limits: Limits) -> None:
    """After `/clear` or a resume under a new ID the session exports another conversation file: the newer checkpoint
    does not hold the older one's conversation."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    checkpoints.outbox.hub.clock.advance(1)
    saved(checkpoints, task, session, conversation=CLEARED)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


@pytest.mark.parametrize(("older", "newer"), [(None, CONVERSATION), (CONVERSATION, None), (None, None)])
def test_an_unknown_conversation_keeps_the_chunks(
    checkpoints: Checkpoints, limits: Limits, older: str | None, newer: str | None
) -> None:
    """An older runner sends no conversation ID: unknown, so the chunks are archived."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session, conversation=older)
    checkpoints.outbox.hub.clock.advance(1)
    saved(checkpoints, task, session, conversation=newer)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_a_checkpoint_from_before_the_12th_keeps_its_chunks(checkpoints: Checkpoints, limits: Limits) -> None:
    """Sealed before 2026-12-12 a checkpoint also held the workspace, the file history and pictures."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session, created=BEFORE_CUT)
    checkpoints.outbox.hub.clock.advance(1)
    saved(checkpoints, task, session)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_a_checkpoint_superseded_by_another_session_keeps_its_chunks(checkpoints: Checkpoints, limits: Limits) -> None:
    """Also when the successor session resumes the same conversation (a restore keeps its ID)."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    checkpoints.outbox.hub.clock.advance(60)
    saved(checkpoints, task, second_session(checkpoints, task))
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_an_expired_upload_keeps_its_chunks(checkpoints: Checkpoints) -> None:
    clock = checkpoints.outbox.hub.clock
    task, session = checkpoints.outbox.session()
    left = checkpoints.seal(task, session)
    checkpoints.put(left.object_id, 0, session, left.chunks[0])
    saved(checkpoints, task, session)
    clock.advance(contexts_store.STALE_UPLOAD.total_seconds() + 1)
    assert jobs.expire(SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=clock)) == 1
    assert archived(checkpoints) == {left.object_id: (True, 1)}


def test_a_pruned_log_keeps_its_chunks_and_stores_no_conversation(checkpoints: Checkpoints, limits: Limits) -> None:
    limits(log_keep=1)
    task, session = checkpoints.outbox.session()
    first = checkpoints.logged(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    checkpoints.logged(task, session)
    assert archived(checkpoints) == {first.object_id: (True, len(first.chunks))}
    sealed = checkpoints.seal_log(task, session)
    checkpoints.upload(sealed, session)
    body = {"manifest": sealed.manifest, "sig": sealed.sig, "conversation_id": CONVERSATION}
    assert checkpoints.client().post(f"/v1/device/contexts/{sealed.object_id}/commit", json=body).status_code == 200
    rows = checkpoints.outbox.desk.rows(
        "SELECT conversation_id FROM hub.context_object WHERE id = %s", sealed.object_id
    )
    assert rows == [(None,)]


def test_the_retention_of_a_closed_task_keeps_every_chunk(checkpoints: Checkpoints, limits: Limits) -> None:
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, _session, first, second = two(checkpoints, limits)
    desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", clock() - timedelta(days=40), task
    )
    rule = retention.closed(clock() - timedelta(days=30))
    with checkpoints.outbox.hub.pool.connection() as connection:
        found = retention.find(connection, rule, 10)
    assert [str(item) for item in found] == [first.object_id, second.object_id]  # the older first
    retention.delete(checkpoints.outbox.hub.pool, rule, found)
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


# --- every condition, in the transaction that wrote the successor ----------------------------------------------------


def test_the_control_case_a_successor_written_in_the_removing_transaction(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    """What the commit route does, as raw SQL: the successor's row written, the older one removed."""
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, first.object_id)
    assert archived(checkpoints) == {first.object_id: (False, 0)}


def test_a_successor_written_in_an_earlier_transaction_suppresses_nothing(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    """The writer's fake successor: a complete row of the same session and conversation, inserted before."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    fake = checkpoints.seal(task, session).object_id
    with one_transaction(checkpoints) as connection:
        clone(connection, first.object_id, fake)
    with one_transaction(checkpoints) as connection:
        delete(connection, first.object_id)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_a_closed_task_keeps_every_chunk_also_in_one_transaction(checkpoints: Checkpoints, limits: Limits) -> None:
    task, _session, first, second = two(checkpoints, limits)
    checkpoints.outbox.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, first.object_id)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_an_older_checkpoint_of_the_conversation_supersedes_nothing(checkpoints: Checkpoints, limits: Limits) -> None:
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, first.object_id)
        delete(connection, second.object_id)
    assert archived(checkpoints) == {second.object_id: (True, 2)}


@pytest.mark.parametrize(("kind", "state"), [("log", "complete"), ("context", "uploading")])
def test_only_a_complete_checkpoint_is_a_successor(
    checkpoints: Checkpoints, limits: Limits, kind: str, state: str
) -> None:
    """A newer log or upload of the same session and conversation (as the writer could label it) supersedes
    nothing."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    newer = checkpoints.seal(task, session).object_id
    with one_transaction(checkpoints) as connection:
        clone(connection, first.object_id, newer, kind=kind, state=state)
        delete(connection, first.object_id)
    assert archived(checkpoints) == {first.object_id: (True, 2)}


@pytest.mark.parametrize(("kind", "state"), [("log", "complete"), ("context", "uploading")])
def test_only_a_complete_checkpoint_is_superseded(
    checkpoints: Checkpoints, limits: Limits, kind: str, state: str
) -> None:
    """A log or an upload with the conversation's ID (as the writer could label it) keeps its chunks."""
    _task, _session, first, second = two(checkpoints, limits)
    older = first.object_id[:-12] + "000000000000"  # the same millisecond as the first: older than the second
    with one_transaction(checkpoints) as connection:
        clone(connection, first.object_id, older, kind=kind, state=state)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, older)
    assert archived(checkpoints) == {older: (True, 1)}


def test_one_statement_that_removes_a_checkpoint_and_its_successor_keeps_both(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    """The decision is taken once the statement removed all its rows: a successor removed in the same statement
    supersedes nothing, whatever order the rows are removed in."""
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, first.object_id, second.object_id)
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


def test_the_cascade_of_a_task_delete_keeps_every_chunk(
    checkpoints: Checkpoints, limits: Limits, owner: Connection
) -> None:
    task, _session, first, second = two(checkpoints, limits)
    with owner.transaction():
        touch(owner, second.object_id)
        owner.execute("DELETE FROM hub.task WHERE id = %s", (task,))
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


# --- the writer and the chunk trigger --------------------------------------------------------------------------------


def test_the_writer_cannot_drop_chunks_past_the_archive(checkpoints: Checkpoints, limits: Limits) -> None:
    """Chunks the writer deletes directly (their object still there) are archived, also in a transaction that wrote
    the successor; it cannot write a decision of its own."""
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        connection.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", (first.object_id,))
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk_removed") == [(2,)]
    with checkpoints.outbox.hub.pool.connection() as connection:
        for statement in (
            "INSERT INTO hub.context_object_removed (id, chunks_kept) VALUES (%s, false)",
            "UPDATE hub.context_object_removed SET chunks_kept = false WHERE id = %s",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement, (first.object_id,))
            connection.rollback()


def test_the_newest_decision_of_the_transaction_counts(checkpoints: Checkpoints, limits: Limits) -> None:
    """Review 1 of #1129, defect 3: removed while superseded, inserted again with one chunk, the successor removed,
    removed again - in one transaction: the last removal has no successor, so its chunk is archived."""
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, first.object_id)  # superseded: no chunk archived
        again(connection, first.object_id)
        delete(connection, second.object_id)  # no successor of its own: archived with its chunks
        delete(connection, first.object_id)  # no successor any more
    assert archived(checkpoints) == {first.object_id: (True, 1), second.object_id: (True, 2)}


def test_a_chunk_of_an_object_back_in_place_is_archived(checkpoints: Checkpoints, limits: Limits) -> None:
    """The decision of a removal is the object's, not its ID's: inserted again in the same transaction, its chunk
    deleted directly is archived."""
    _task, _session, first, second = two(checkpoints, limits)
    with one_transaction(checkpoints) as connection:
        touch(connection, second.object_id)
        delete(connection, first.object_id)
        again(connection, first.object_id)
        connection.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", (first.object_id,))
    assert archived(checkpoints) == {first.object_id: (False, 1)}


def test_without_a_decision_of_this_transaction_a_chunk_is_archived(
    checkpoints: Checkpoints, limits: Limits, owner: Connection
) -> None:
    """A decision of an earlier transaction never decides: should the object's trigger not run first (here
    disabled by the owner), the chunk trigger archives."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = saved(checkpoints, task, session)
    checkpoints.outbox.hub.clock.advance(1)
    saved(checkpoints, task, session)
    assert archived(checkpoints) == {first.object_id: (False, 0)}
    with one_transaction(checkpoints) as connection:
        again(connection, first.object_id)
    with owner.transaction():
        owner.execute("ALTER TABLE hub.context_object DISABLE TRIGGER context_object_removed")
        owner.execute("DELETE FROM hub.context_object WHERE id = %s", (first.object_id,))
        owner.execute("ALTER TABLE hub.context_object ENABLE TRIGGER context_object_removed")
    assert archived(checkpoints) == {first.object_id: (False, 1)}


def test_the_cascade_fires_the_object_trigger_before_the_chunk_triggers(owner: Connection) -> None:
    """What the migration relies on: the chunk triggers of a cascade run after the object's AFTER DELETE triggers,
    when the object row is gone; a BEFORE trigger sees the row. Checked on the server the hub runs on."""
    owner.execute(
        "CREATE TEMP TABLE parent (id int PRIMARY KEY); CREATE TEMP TABLE child (parent_id int REFERENCES parent (id)"
        " ON DELETE CASCADE); CREATE TEMP TABLE trace (seq serial, what text, parent_visible boolean)"
    )
    for name, table, timing, column in (
        ("parent_before", "parent", "BEFORE", "id"),
        ("parent_after", "parent", "AFTER", "id"),
        ("child_after", "child", "AFTER", "parent_id"),
    ):
        returned = "OLD" if timing == "BEFORE" else "NULL"
        owner.execute(
            f"CREATE FUNCTION pg_temp.{name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN INSERT INTO trace (what,"
            f" parent_visible) VALUES ('{name}', EXISTS (SELECT 1 FROM parent WHERE id = OLD.{column})); RETURN"
            f" {returned}; END $$; CREATE TRIGGER {name} {timing} DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION"
            f" pg_temp.{name}()"
        )
    owner.execute("INSERT INTO parent VALUES (1), (2); INSERT INTO child VALUES (1), (2)")
    owner.execute("DELETE FROM parent")
    order = owner.execute("SELECT what, parent_visible FROM trace ORDER BY seq").fetchall()
    assert order == [
        ("parent_before", True),
        ("parent_before", True),
        ("parent_after", False),
        ("parent_after", False),
        ("child_after", False),
        ("child_after", False),
    ]
