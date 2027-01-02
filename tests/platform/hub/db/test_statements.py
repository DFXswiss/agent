"""The prepared statements of a connection over a rollback (`agent_hub.db.statements`)."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from importlib.metadata import version
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db import pool as pool_module
from tests.platform.hub.conftest import HubDatabase

READ = "SELECT %s::int + 1"


@pytest.fixture
def connection(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(migrated_db.writer_url) as found:
        pool_module.configure(found)
        yield found


def prepared(connection: psycopg.Connection[Any]) -> set[str]:
    rows = connection.execute("SELECT statement FROM pg_prepared_statements", prepare=False).fetchall()
    connection.commit()
    return {str(row[0]) for row in rows}


def read(connection: psycopg.Connection[Any], query: str = READ, params: Any = (1,)) -> Any:
    found = connection.execute(query, params, prepare=True).fetchone()
    assert found is not None
    return found[0]


def test_a_rollback_keeps_them(connection: psycopg.Connection[Any]) -> None:
    assert read(connection) == 2
    connection.rollback()
    with connection.transaction(force_rollback=True):
        assert read(connection) == 2
    with connection.transaction(), connection.transaction(force_rollback=True):
        assert read(connection) == 2
    assert prepared(connection) == {"SELECT $1::int + 1"}
    assert connection._prepared._prepared_idx == 1


def test_an_error_of_the_transaction_keeps_them(connection: psycopg.Connection[Any]) -> None:
    read(connection)
    with pytest.raises(psycopg.errors.DivisionByZero), connection.transaction():
        connection.execute("SELECT 1 / 0")
    assert read(connection) == 2
    assert connection._prepared._prepared_idx == 1


def test_a_failed_first_use_in_a_pipeline_leaves_the_record_true(connection: psycopg.Connection[Any]) -> None:
    """What the server prepared and what the record names stay the same when a statement before it fails."""

    def failing() -> None:
        with connection.transaction(), connection.pipeline():
            connection.execute("SELECT 1 / 0")
            connection.execute(READ, (1,), prepare=True)

    with pytest.raises(psycopg.errors.DivisionByZero):
        failing()
    assert prepared(connection) == set()
    assert read(connection) == 2
    assert prepared(connection) == {"SELECT $1::int + 1"}


def test_a_failed_savepoint_in_a_pipeline_keeps_them(connection: psycopg.Connection[Any]) -> None:
    read(connection)
    with connection.transaction(), connection.pipeline():
        with pytest.raises(psycopg.errors.DivisionByZero), connection.transaction():
            connection.execute("SELECT 1 / 0").fetchone()
        assert read(connection) == 2
    assert connection._prepared._prepared_idx == 1


def test_a_statement_whose_answer_changed_is_prepared_anew(
    connection: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Another connection changes the type of a column, as a migration does: one use fails, the next one works."""
    with psycopg.connect(migrated_db.owner_url, autocommit=True) as other:
        other.execute("CREATE TABLE public.shape (value int)")
        other.execute("INSERT INTO public.shape VALUES (1)")
        other.execute("GRANT SELECT ON public.shape TO PUBLIC")
        query = "SELECT value FROM public.shape WHERE value::text = %s"
        assert read(connection, query, ("1",)) == 1
        connection.commit()
        other.execute("ALTER TABLE public.shape ALTER value TYPE text")
        with pytest.raises(psycopg.errors.FeatureNotSupported), connection.transaction():
            read(connection, query, ("1",))
        assert read(connection, query, ("1",)) == "1"


def test_a_statement_the_server_lost_is_prepared_anew(connection: psycopg.Connection[Any]) -> None:
    read(connection)
    connection.pgconn.exec_(b"DEALLOCATE ALL")  # behind the back of the record
    with pytest.raises(psycopg.errors.InvalidSqlStatementName):
        read(connection)
    connection.rollback()
    assert read(connection) == 2


def test_a_statement_of_an_unknown_name_fails_once(connection: psycopg.Connection[Any]) -> None:
    """The server has statements of the next names, and the record names none. Red before: every name failed once."""
    for name in (b"_pg3_0", b"_pg3_1"):
        connection.pgconn.prepare(name, b"SELECT 1")  # behind the back of the record
    with pytest.raises(psycopg.errors.DuplicatePreparedStatement):
        read(connection)
    connection.rollback()
    assert read(connection) == 2


def test_a_connection_set_up_again_starts_without_them(connection: psycopg.Connection[Any]) -> None:
    """Red before: the new record used the names of the old one, which the server still had."""
    assert read(connection) == 2
    connection.commit()
    pool_module.configure(connection)
    assert prepared(connection) == set()
    assert read(connection) == 2
    assert prepared(connection) == {"SELECT $1::int + 1"}


def test_a_changed_object_drops_them(migrated_db: HubDatabase) -> None:
    with psycopg.connect(migrated_db.owner_url) as owner:
        pool_module.configure(owner)
        owner.execute("CREATE TABLE public.shape (value int)")
        read(owner)
        owner.execute("DROP TABLE public.shape")
        owner.commit()
        assert prepared(owner) == set()


def test_the_hub_pins_the_version_whose_private_calls_it_replaces() -> None:
    """Before 3.3.11 psycopg did not call `validate` for a statement already prepared and recorded one as prepared that
    an aborted pipeline never sent. An update is a change of its own: both pins, and the tests of this file."""
    project = tomllib.loads((Path(__file__).parents[4] / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]
    pin = f"psycopg[binary]=={version('psycopg')}"
    assert pin in extras["hub"]
    assert pin in extras["platform-test"]
    assert version("psycopg-binary") == version("psycopg")
