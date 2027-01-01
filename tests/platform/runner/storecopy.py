"""One migrated runner store per test process, copied for every test that needs a store.

Applying every migration file for each test cost about half a second of it; `CREATE DATABASE ... TEMPLATE` gives a test
the same database in a tenth of that (`test_store_copy.py` compares a copy with a migrated store). The tests of the
migrations themselves start from the empty database of `runner_dsn`."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql

from agent_cli.pg import create_database, drop_database, dsn_with_db
from agent_runner.store.migrate import migrate


@contextmanager
def store_template(admin_dsn: str) -> Iterator[str]:
    """The name of a fresh migrated store, closed for connections, so it can be copied at any time; dropped at the
    end."""
    name = "t_run_template_" + uuid.uuid4().hex[:12]
    dsn = create_database(admin_dsn, name)
    try:
        migrated = migrate(dsn)
        assert migrated.status == "applied"
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(name)))
        yield name
    finally:
        drop_database(admin_dsn, name)


@contextmanager
def store_copy(admin_dsn: str, template: str) -> Iterator[str]:
    """The DSN of a database of its own that is a copy of the template; dropped at the end."""
    name = "t_run_" + uuid.uuid4().hex[:12]
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(template)))
    try:
        yield dsn_with_db(admin_dsn, name)
    finally:
        drop_database(admin_dsn, name)
