"""The teardown of a record test database (`_record_database` in tests/conftest.py).

A test that replaces `psycopg.connect`, as the `no_connection` fixtures of the record tests do, or that sets a libpq
variable such as PGHOSTADDR, as `test_pghostaddr_does_not_redirect_the_connection` of tests/test_record_migrate.py
does, still has its database and both roles dropped at teardown.
The `monkeypatch` that the autouse fixtures of tests/conftest.py request is undone only after the teardown of
`record_db`, and step `writer` refuses a server that keeps a second user database (RECORD-PROTOCOL.md section 11.4),
so a database left behind fails every later record test of the run.
"""

from __future__ import annotations

import os
from typing import Any

import psycopg
import pytest

from tests import conftest
from tests.conftest import RecordDatabase, _record_database, admin_params, drop_roles_and_database

# As the record tests of `CORE_LEGACY_TESTS`: the server of AGENT_CORE_TEST_POSTGRES, no database of the agent part.
pytestmark = pytest.mark.no_pg


def leftovers(params: dict[str, Any], db: RecordDatabase) -> list[str]:
    """The database and the roles of `db` that exist on the server, the database first and the roles sorted."""
    with psycopg.connect(**params, autocommit=True) as admin:
        databases = admin.execute("SELECT datname FROM pg_database WHERE datname = %s", (db.name,)).fetchall()
        roles = admin.execute(
            "SELECT rolname FROM pg_roles WHERE rolname IN (%s, %s) ORDER BY rolname",
            (db.owner_role, db.writer_role),
        ).fetchall()
    return [row[0] for row in databases + roles]


def test_the_teardown_drops_the_database_and_both_roles_while_psycopg_connect_is_replaced() -> None:
    params = admin_params()
    made = _record_database(None)
    db = next(made)
    attempts: list[dict[str, Any]] = []

    def refuse(*args: Any, **kwargs: Any) -> None:
        attempts.append(kwargs)
        raise psycopg.OperationalError("no connection in this test")

    try:
        assert leftovers(params, db) == [db.name, *sorted((db.owner_role, db.writer_role))]
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(psycopg, "connect", refuse)
            # The teardown, as pytest runs it while a test's replacement of `psycopg.connect` is still in place.
            made.close()
        assert attempts == []
        assert leftovers(params, db) == []
    finally:
        # Without the fix the teardown fails and leaves the database: drop it here, so later record tests still run.
        made.close()
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_roles_and_database(admin, db.name, (db.writer_role, db.owner_role))


# Libpq variables as a test may set them, each of which redirects or breaks a connection that reads it: 192.0.2.1 is a
# documentation address (RFC 5737) that no test server listens on, port 9 (discard) has no PostgreSQL, the server
# refuses an unknown parameter at login, and no service file defines the service.
# PGCONNECT_TIMEOUT only keeps a connection to 192.0.2.1 from waiting for the timeout of the system.
TEST_SET_VARIABLES = {
    "PGHOSTADDR": "192.0.2.1",
    "PGPORT": "9",
    "PGOPTIONS": "-c t_no_such_parameter=1",
    "PGSERVICE": "t_no_such_service",
    "PGCONNECT_TIMEOUT": "2",
}


def test_the_teardown_drops_the_database_and_both_roles_while_a_test_sets_libpq_variables() -> None:
    params = admin_params()
    made = _record_database(None)
    db = next(made)
    try:
        assert leftovers(params, db) == [db.name, *sorted((db.owner_role, db.writer_role))]
        with pytest.MonkeyPatch.context() as patched:
            for name, value in TEST_SET_VARIABLES.items():
                patched.setenv(name, value)
            # The teardown, as pytest runs it while a test's variables are still set.
            made.close()
            # The test's variables are back in place once the administrator connection is made.
            assert {name: os.environ.get(name) for name in TEST_SET_VARIABLES} == TEST_SET_VARIABLES
        assert leftovers(params, db) == []
    finally:
        # Without the fix the teardown fails and leaves the database: drop it here, so later record tests still run.
        made.close()
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_roles_and_database(admin, db.name, (db.writer_role, db.owner_role))


def test_an_administrator_connection_sees_the_libpq_variables_of_the_start_of_the_run() -> None:
    params = admin_params()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(conftest, "_ADMIN_ENVIRONMENT", {**conftest._ADMIN_ENVIRONMENT, "PGAPPNAME": "t_of_the_run"})
        patched.setenv("PGAPPNAME", "t_set_by_a_test")
        patched.setenv("PGHOSTADDR", "192.0.2.1")
        patched.setenv("PGCONNECT_TIMEOUT", "2")
        with conftest.admin_connect(params) as admin:
            row = admin.execute("SELECT current_setting('application_name')").fetchone()
        assert {name: os.environ.get(name) for name in ("PGAPPNAME", "PGHOSTADDR", "PGCONNECT_TIMEOUT")} == {
            "PGAPPNAME": "t_set_by_a_test",
            "PGHOSTADDR": "192.0.2.1",
            "PGCONNECT_TIMEOUT": "2",
        }
    assert row == ("t_of_the_run",)
