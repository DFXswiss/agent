"""`migrated_db` copies a template that `run_migrate` migrated once per test process (tests/platform/hub/conftest.py)
instead of applying every migration for each test: the copy must be the database `run_migrate` leaves - the same
objects, owned by the database's owner role, with the same privileges for its writer role and the same privileges on
the database itself. `copy_template` makes such a copy for roles of its own. A migration that grants in a form that copy
does not carry over fails here."""

from __future__ import annotations

import re
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.db.migrate import run_migrate
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase, admin_params, copy_template, migrated_template, template_copy

# Every role an object of the database depends on (owner, privileges, policies), and every privilege list of the
# database, its relations, columns, schemas, functions, types and default privileges.
_FINGERPRINT = """
SELECT 'depends ' || pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) || ' ' || d.deptype::text,
       r.rolname::text
FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid
WHERE d.dbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())
UNION ALL
SELECT 'relation ' || c.oid::regclass::text, c.relacl::text FROM pg_catalog.pg_class c WHERE c.relacl IS NOT NULL
UNION ALL
SELECT 'column ' || t.attrelid::regclass::text || '.' || t.attname, t.attacl::text
FROM pg_catalog.pg_attribute t WHERE t.attacl IS NOT NULL
UNION ALL
SELECT 'schema ' || n.nspname, n.nspacl::text FROM pg_catalog.pg_namespace n WHERE n.nspacl IS NOT NULL
UNION ALL
SELECT 'function ' || p.oid::regprocedure::text, p.proacl::text FROM pg_catalog.pg_proc p WHERE p.proacl IS NOT NULL
UNION ALL
SELECT 'type ' || y.oid::regtype::text, y.typacl::text FROM pg_catalog.pg_type y WHERE y.typacl IS NOT NULL
UNION ALL
SELECT 'default ' || a.defaclobjtype::text, a.defaclacl::text FROM pg_catalog.pg_default_acl a
UNION ALL
SELECT 'database', pg_catalog.array_to_string(d.datacl, ',') || ' owner ' || d.datdba::regrole::text
FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database()
UNION ALL
SELECT 'migration ' || v.version::text || ' ' || v.name || ' ' || v.checksum, '' FROM hub.schema_version v
"""


def fingerprint(database: HubDatabase) -> list[tuple[str, str]]:
    """The sorted fingerprint rows with the database's name and roles written as `database`, `owner` and `writer`."""
    names = {database.name: "database", database.owner_role: "owner", database.writer_role: "writer"}
    pattern = re.compile("|".join(re.escape(name) for name in sorted(names, key=len, reverse=True)))

    def label(text: object) -> str:
        return pattern.sub(lambda found: names[found.group(0)], str(text))

    with database.admin() as admin:
        rows: list[tuple[Any, Any]] = admin.execute(_FINGERPRINT).fetchall()
    return sorted((label(key), label(value)) for key, value in rows)


def test_migrated_db_equals_a_migrated_database(hub_db: HubDatabase, migrated_db: HubDatabase) -> None:
    line, code = run_migrate(hub_db.migrate_env())
    assert code == 0, line
    assert fingerprint(migrated_db) == fingerprint(hub_db)
    assert run_migrate(migrated_db.migrate_env())[0].startswith("unchanged ")


def test_every_copy_is_a_database_of_its_own_with_the_templates_roles() -> None:
    template = migrated_template(admin_params(), shared=True)
    with template_copy() as one, template_copy() as other:
        assert len({template.name, one.name, other.name}) == 3
        for copy in (one, other):
            assert (copy.owner_role, copy.writer_role) == (template.owner_role, template.writer_role)
            assert copy.name.startswith(f"{template.name}_")  # no other process gives such a name


def test_a_copy_for_other_roles_leaves_a_living_copy_as_it_is() -> None:
    """`copy_template` hands over what its template's roles own on the whole server, so those are never the roles of a
    living `template_copy`: its owner, its privileges and its writer's connection stay."""
    with template_copy() as living, fresh_database() as other:
        before = fingerprint(living)
        copy_template(other, migrated_template(other.admin_params))
        assert fingerprint(living) == before
        with living.connect(living.writer_role, autocommit=True) as writer:
            assert writer.execute("SELECT count(*) FROM hub.schema_version").fetchone() is not None


@pytest.mark.parametrize("step", ["REVOKE ALL ON DATABASE", "CREATE DATABASE"])
def test_a_copy_whose_making_fails_is_dropped(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    """The connection that makes the copy breaks after CREATE DATABASE, or before its answer arrives: the copy goes all
    the same, so the template's roles, which own it, can be dropped when the process ends."""
    template = migrated_template(admin_params(), shared=True)
    execute = psycopg.Connection.execute
    broken: list[str] = []

    def breaks(self: psycopg.Connection[Any], query: Any, *args: Any, **options: Any) -> Any:
        text = query.as_string(self) if isinstance(query, sql.Composable) else str(query)
        if text.startswith(step):
            if step == "CREATE DATABASE":
                execute(self, query, *args, **options)  # the server makes it, its answer is lost
                assert len(owned()) == len(before) + 1
            broken.append(text)
            self.close()
        return execute(self, query, *args, **options)

    def owned() -> list[tuple[Any, ...]]:
        with psycopg.connect(**admin_params(), autocommit=True) as admin:
            return admin.execute(
                "SELECT datname FROM pg_catalog.pg_database WHERE datdba = %s::regrole", (template.owner_role,)
            ).fetchall()

    before = owned()
    with monkeypatch.context() as patched:
        patched.setattr(psycopg.Connection, "execute", breaks)
        with pytest.raises(psycopg.OperationalError), template_copy():
            pytest.fail("the copy was made over a broken connection")
    assert len(broken) == 1
    assert owned() == before


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("connection kept", psycopg.errors.DuplicateDatabase),
        ("connection lost", psycopg.errors.DuplicateDatabase),
        ("refusal lost", psycopg.OperationalError),
        ("login fails", psycopg.OperationalError),
    ],
)
def test_a_copy_that_meets_the_name_of_a_living_one_leaves_it(
    monkeypatch: pytest.MonkeyPatch, case: str, error: type[psycopg.Error]
) -> None:
    """CREATE DATABASE refuses a name that is taken: the living database stays, also when the connection breaks with
    the refusal, when the refusal never arrives, and when the first login fails, so nothing was tried."""
    execute, connect = psycopg.Connection.execute, psycopg.connect
    refused: list[str] = []

    def loses(self: psycopg.Connection[Any], *args: Any, **options: Any) -> Any:
        try:
            return execute(self, *args, **options)
        except psycopg.errors.DuplicateDatabase:
            refused.append(case)
            self.close()
            if case == "refusal lost":
                raise psycopg.OperationalError("the connection is lost") from None
            raise

    def first_fails(*args: Any, **options: Any) -> Any:
        if not refused:
            refused.append(case)
            raise psycopg.OperationalError("no login")
        return connect(*args, **options)

    with template_copy() as living:
        before = fingerprint(living)
        number = int(living.name.rpartition("_")[2])
        with monkeypatch.context() as patched:
            patched.setattr(f"{template_copy.__module__}._COPY_NUMBERS", iter([number]))
            if case == "login fails":
                patched.setattr(psycopg, "connect", first_fails)
            elif case != "connection kept":
                patched.setattr(psycopg.Connection, "execute", loses)
            with pytest.raises(error), template_copy():
                pytest.fail("two copies got one name")
        assert refused == ([] if case == "connection kept" else [case])
        assert fingerprint(living) == before


def test_a_copy_for_other_roles_equals_a_migrated_database(hub_db: HubDatabase) -> None:
    line, code = run_migrate(hub_db.migrate_env())
    assert code == 0, line
    migrated = fingerprint(hub_db)
    template = migrated_template(hub_db.admin_params)
    with fresh_database() as copy:
        copy_template(copy, template)
        copied = fingerprint(copy)
        assert run_migrate(copy.migrate_env())[0].startswith("unchanged ")
    assert any(key.startswith("relation hub.") and "writer=" in value for key, value in migrated)
    assert any(key == "database" and "writer=c/owner" in value for key, value in migrated)
    assert copied == migrated
    for template_role in (template.owner_role, template.writer_role):
        assert template_role not in repr(copied)


def test_the_template_is_made_once_per_process(hub_db: HubDatabase) -> None:
    made = [migrated_template(hub_db.admin_params, shared=shared) for shared in (False, True)]
    again = [migrated_template(dict(hub_db.admin_params), shared=shared) for shared in (False, True)]
    assert [one is other for one, other in zip(made, again, strict=True)] == [True, True]
    assert len({role for template in made for role in (template.owner_role, template.writer_role)}) == 4


def test_the_writer_works_on_a_copy(migrated_db: HubDatabase) -> None:
    """The test's writer reads and writes a copy as on a migrated database; the owner owns its objects."""
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT count(*) FROM hub.schema_version").fetchone() is not None
        writer.execute("SET search_path = pg_catalog, hub")
        writer.execute("DELETE FROM hub.outbox_receipt")
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        found = owner.execute("SELECT nspowner::regrole::text FROM pg_catalog.pg_namespace WHERE nspname = 'hub'")
        assert found.fetchone() == (migrated_db.owner_role,)
