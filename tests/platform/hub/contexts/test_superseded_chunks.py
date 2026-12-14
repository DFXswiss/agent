"""U-HUB-contexts (owner's decision (a) under E-66/E-67, task 01a2699c; migration
20261214102521_superseded_chunks_kept_out): a checkpoint that a newer complete checkpoint of the same session
supersedes moves to `hub.context_object_removed` with `chunks_kept` false and without its chunks; every other removal
of a checkpoint, log or upload keeps archiving its chunks.

On real PostgreSQL: the commits go through the hub's own commit route (`agent_hub.contexts.store.commit`), the
retention and expiry through their jobs; the cascade order the migration relies on is checked here as well.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import jobs
from agent_hub.contexts import store as contexts_store
from agent_hub.storage import contexts as retention
from tests.platform.hub.contexts.support import Checkpoints, Limits

Connection = psycopg.Connection[Any]


def archived(checkpoints: Checkpoints) -> dict[str, tuple[bool | None, int]]:
    """Archived object -> (`chunks_kept`, the number of its archived chunks)."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT r.id, r.chunks_kept, (SELECT count(*) FROM hub.context_chunk_removed c WHERE c.object_id = r.id)"
        " FROM hub.context_object_removed r"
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


def test_two_commits_of_one_session_archive_the_first_without_its_chunks(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = checkpoints.saved(task, session)
    # the first is pruned by the second's commit: its row is archived, flagged, and none of its two chunks
    assert archived(checkpoints) == {first.object_id: (False, 0)}
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk_removed") == [(0,)]
    assert live_chunks(checkpoints, first.object_id) == 0
    assert live_chunks(checkpoints, second.object_id) == 2
    # the archive row is the whole object row as before (state, chunks, size, manifest)
    row = checkpoints.outbox.desk.rows(
        "SELECT session_id::text, kind, state, chunks, size, manifest_text IS NOT NULL FROM hub.context_object_removed"
    )
    assert row == [(session, "context", "complete", 2, first.manifest["size"], True)]


def test_a_checkpoint_superseded_by_another_session_keeps_its_chunks(checkpoints: Checkpoints, limits: Limits) -> None:
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(60)
    checkpoints.saved(task, second_session(checkpoints, task))
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_a_newer_upload_of_the_same_session_supersedes_nothing(checkpoints: Checkpoints, limits: Limits) -> None:
    """Only a COMPLETE newer checkpoint holds the prefix: an upload in progress may never complete."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    pending = checkpoints.seal(task, session)
    checkpoints.put(pending.object_id, 0, session, pending.chunks[0])
    checkpoints.outbox.hub.clock.advance(60)
    checkpoints.saved(task, second_session(checkpoints, task))  # prunes the first
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_an_expired_upload_keeps_its_chunks(checkpoints: Checkpoints) -> None:
    """`contexts.expire`: an upload (state uploading) is no complete checkpoint - also with a newer complete one of
    its session."""
    clock = checkpoints.outbox.hub.clock
    task, session = checkpoints.outbox.session()
    left = checkpoints.seal(task, session)
    checkpoints.put(left.object_id, 0, session, left.chunks[0])
    checkpoints.saved(task, session)
    clock.advance(contexts_store.STALE_UPLOAD.total_seconds() + 1)
    assert jobs.expire(SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=clock)) == 1
    assert archived(checkpoints) == {left.object_id: (True, 1)}


def test_a_pruned_log_keeps_its_chunks(checkpoints: Checkpoints, limits: Limits) -> None:
    """A log is no checkpoint: pruned, it keeps its chunks, also with a newer complete checkpoint of its session."""
    limits(log_keep=1)
    clock = checkpoints.outbox.hub.clock
    task, session = checkpoints.outbox.session()
    first = checkpoints.logged(task, session)
    clock.advance(1)
    checkpoints.saved(task, session)  # newer than the first log, same session
    clock.advance(1)
    checkpoints.logged(task, session)
    assert archived(checkpoints) == {first.object_id: (True, len(first.chunks))}
    assert len(first.chunks) > 0


def test_a_newer_log_of_the_session_supersedes_no_checkpoint(checkpoints: Checkpoints, limits: Limits) -> None:
    """Only a newer CHECKPOINT holds the transcript: a newer log of the same session does not."""
    limits(context_keep=1)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    checkpoints.logged(task, session)
    checkpoints.outbox.hub.clock.advance(60)
    checkpoints.saved(task, second_session(checkpoints, task))  # prunes the first
    assert archived(checkpoints) == {first.object_id: (True, 2)}


def test_the_retention_of_a_closed_task_keeps_every_chunk(checkpoints: Checkpoints, limits: Limits) -> None:
    """`storage.context_retention` removes one object per transaction, the older first: the newer one of the session
    is still live then, but a closed task is no open session's prefix chain any more."""
    limits(context_keep=2)
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    clock.advance(1)
    second = checkpoints.saved(task, session)
    desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", clock() - timedelta(days=40), task
    )
    rule = retention.closed(clock() - timedelta(days=30))
    with checkpoints.outbox.hub.pool.connection() as connection:
        found = retention.find(connection, rule, 10)
    assert [str(item) for item in found] == [first.object_id, second.object_id]  # the older first
    retention.delete(checkpoints.outbox.hub.pool, rule, found)
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


def test_one_statement_that_removes_a_checkpoint_and_its_successor_keeps_both(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    """The decision is taken once the statement removed all its rows: a successor removed in the same statement
    supersedes nothing, whatever order the rows are removed in."""
    limits(context_keep=2)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = checkpoints.saved(task, session)
    checkpoints.outbox.desk.execute("DELETE FROM hub.context_object WHERE task_id = %s", task)
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


def test_an_older_checkpoint_of_the_session_supersedes_nothing(checkpoints: Checkpoints, limits: Limits) -> None:
    """Only a NEWER checkpoint holds the removed one's transcript as its prefix: removing the newer of two keeps its
    chunks while the older one is live."""
    limits(context_keep=2)
    task, session = checkpoints.outbox.session()
    checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = checkpoints.saved(task, session)
    checkpoints.outbox.desk.execute("DELETE FROM hub.context_object WHERE id = %s", second.object_id)
    assert archived(checkpoints) == {second.object_id: (True, 2)}


def test_the_cascade_of_a_task_delete_keeps_every_chunk(
    checkpoints: Checkpoints, limits: Limits, owner: Connection
) -> None:
    limits(context_keep=2)
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = checkpoints.saved(task, session)
    owner.execute("DELETE FROM hub.task WHERE id = %s", (task,))
    assert archived(checkpoints) == {first.object_id: (True, 2), second.object_id: (True, 2)}


def test_the_writer_cannot_drop_chunks_past_the_archive(checkpoints: Checkpoints, limits: Limits) -> None:
    """The writer deletes chunks directly (their object still there): archived, even where the object would meet the
    rule; it cannot write a decision of its own; and an object ID uploaded again after its removal (as after an
    expired upload) is decided anew, never by the old archive row."""
    limits(context_keep=2)
    pool = checkpoints.outbox.hub.pool
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    checkpoints.saved(task, session)
    checkpoints.outbox.desk.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", first.object_id)
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk_removed") == [(2,)]
    with pool.connection() as connection:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                "INSERT INTO hub.context_object_removed (id, chunks_kept) VALUES (%s, false)", (first.object_id,)
            )
        connection.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("UPDATE hub.context_object_removed SET chunks_kept = false")
        connection.rollback()


def _object_again(connection: Connection, object_id: str) -> None:
    """The removed object's row and one chunk inserted again under the same ID (as by a new upload)."""
    connection.execute(
        "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch,"
        " digest, manifest_text, sig, created_at, updated_at, completed_at, kind) SELECT id, org_id, wg_id, task_id,"
        " session_id, author_id, state, 1, 3, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at,"
        " kind FROM hub.context_object_removed WHERE id = %s ORDER BY removed_seq LIMIT 1",
        (object_id,),
    )
    connection.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
        (object_id, b"ct!", bytes(32)),
    )


def test_an_object_id_used_again_is_decided_by_its_own_removal(checkpoints: Checkpoints, limits: Limits) -> None:
    limits(context_keep=1)
    pool = checkpoints.outbox.hub.pool
    task, session = checkpoints.outbox.session()
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    checkpoints.saved(task, session)
    assert archived(checkpoints) == {first.object_id: (False, 0)}
    # in the same transaction: removed (no chunk archived), back again, and its chunk deleted directly
    with pool.connection() as connection, connection.transaction():
        _object_again(connection, first.object_id)
    with pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.context_object WHERE id = %s", (first.object_id,))
        _object_again(connection, first.object_id)
        connection.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", (first.object_id,))
    assert checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.context_chunk_removed WHERE object_id = %s", first.object_id
    ) == [(1,)]
    # in a later transaction its removal without a live successor archives its chunk: an older archive row of the
    # same ID that said false decides nothing
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
        first.object_id,
        b"ct!",
        bytes(32),
    )
    checkpoints.outbox.desk.execute("DELETE FROM hub.context_object WHERE task_id = %s", task)
    assert checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.context_chunk_removed WHERE object_id = %s", first.object_id
    ) == [(2,)]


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
