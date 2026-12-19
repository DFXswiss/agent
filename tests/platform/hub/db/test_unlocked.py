"""The unlocked read of a write path (agent_hub.db.unlocked, ADR-1191 section 4)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg import errors

from agent_hub.db import unlocked


def test_a_writer_ends_only_an_unlocked_read() -> None:
    assert not unlocked.active()
    unlocked.changes()  # outside a read: nothing
    with unlocked.unlocked():
        assert unlocked.active()
        with pytest.raises(unlocked.WouldChange):
            unlocked.changes()
    assert not unlocked.active()


SETTINGS = "SELECT current_setting('transaction_read_only'), current_setting('transaction_isolation')"


def test_the_read_is_one_snapshot_read_only_and_leaves_the_connection_as_it_was(
    writer: psycopg.Connection[Any],
) -> None:
    with unlocked.begin_read(writer):
        assert writer.execute(SETTINGS).fetchone() == ("on", "repeatable read")
        with pytest.raises(errors.ReadOnlySqlTransaction):
            writer.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (gen_random_uuid(), 'user', now())")
    with pytest.raises(unlocked.WouldChange), unlocked.begin_read(writer):
        raise unlocked.WouldChange
    assert (writer.read_only, writer.isolation_level) == (None, None)
    with writer.transaction():  # the next transaction of the connection runs as every other
        assert writer.execute(SETTINGS).fetchone() == ("off", "read committed")


def chained(error: BaseException, cause: BaseException) -> BaseException:
    """`error` raised while `cause` was handled, as a pipeline's later statement after a refused write."""
    try:
        try:
            raise cause
        except BaseException:
            raise error  # noqa: B904 - the implicit context is what the test needs
    except BaseException as found:
        return found


def test_only_a_change_ends_the_read_without_its_error() -> None:
    """`would_change`: a change found by the code (`WouldChange`), a write PostgreSQL refused in the read-only
    transaction, and a statement of the pipeline aborted after one - also as the cause or context of another error -
    end the read; any other error is the request's own and is raised (`agent_hub.tasks.routes._unchanged`)."""
    assert unlocked.would_change(unlocked.WouldChange())
    assert unlocked.would_change(errors.ReadOnlySqlTransaction("cannot execute UPDATE in a read-only transaction"))
    assert unlocked.would_change(psycopg.errors.PipelineAborted("pipeline aborted"))
    assert unlocked.would_change(chained(RuntimeError("later"), unlocked.WouldChange()))
    assert unlocked.would_change(chained(psycopg.OperationalError("later"), errors.ReadOnlySqlTransaction("refused")))
    assert not unlocked.would_change(RuntimeError("a defect of the route"))
    assert not unlocked.would_change(errors.UniqueViolation("duplicate key"))
    assert not unlocked.would_change(chained(RuntimeError("later"), ValueError("first")))
