"""U-HUB-migrate: `compose` binds only `{database}` and `{writer}` and keeps every other brace.

`sql.SQL(text).format(...)` read the quantifier `{0,15}` of a regular expression in two migrations of #1085
(`20261214092727_device_vm_class`, `20261214122510_unheld_cost_hour`) as a placeholder, and `agent-hub migrate` failed
on every database that still had them pending (`failed migrate`, before any statement ran).

Many later migrations hold such a brace too: a route in a comment, a quantifier, an empty JSON object. No list names
them, so a new migration owes this test nothing: the expected text of every migration comes from psycopg itself.
"""

from __future__ import annotations

import re

import pytest
from psycopg import sql

from agent_hub.db.migrate import compose, load_migrations, run_migrate
from agent_hub.db.migration_files import MigrationFile
from tests.platform.hub.conftest import HubDatabase

QUANTIFIED = ("20261214092727_device_vm_class", "20261214122510_unheld_cost_hour")
KEPT_BY_FORMAT = re.compile(r"\{\{|\}\}|\{database\}|\{writer\}|[{}]")


def _file(text: str) -> MigrationFile:
    return MigrationFile(version=20990101000000, name="probe", text=text, checksum="0" * 64)


def _escaped(text: str) -> str:
    """`text` with every brace doubled that is neither doubled already nor part of one of the two placeholders, so
    `sql.SQL.format` gives each of them back as it stands in `text`."""
    return KEPT_BY_FORMAT.sub(lambda found: found[0] * 2 if len(found[0]) == 1 else found[0], text)


def test_the_two_migrations_the_old_way_refused_keep_their_quantifier(hub_db: HubDatabase) -> None:
    migrations = {item.stem: item for item in load_migrations()}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for stem in QUANTIFIED:
            text = compose(migrations[stem], hub_db.name, hub_db.writer_role).as_string(owner)
            assert "{0,15}" in text, stem
            assert "{writer}" not in text, stem
            assert "{database}" not in text, stem


def test_every_migration_binds_the_two_placeholders_and_keeps_every_other_brace(hub_db: HubDatabase) -> None:
    """The text of each migration is the one psycopg's own `format` gives: of the text itself where `format` accepts it
    (the old way), else of the text with its other braces escaped."""
    names = {"database": sql.Identifier(hub_db.name), "writer": sql.Identifier(hub_db.writer_role)}
    accepted, refused = 0, set()
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for item in load_migrations():
            try:
                expected = sql.SQL(item.text).format(**names)
                accepted += 1
            except (KeyError, ValueError, IndexError):
                expected = sql.SQL(_escaped(item.text)).format(**names)
                refused.add(item.stem)
            text = compose(item, hub_db.name, hub_db.writer_role).as_string(owner)
            assert text == expected.as_string(owner), item.stem
    assert accepted > 100
    assert refused >= set(QUANTIFIED)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("GRANT SELECT ON t TO {writer};", 'GRANT SELECT ON t TO "w";'),
        ("COMMENT ON DATABASE {database} IS 'x';", "COMMENT ON DATABASE \"d\" IS 'x';"),
        ("SELECT '{{}}', '{{writer}}';", "SELECT '{}', '{writer}';"),
        ("CHECK (v ~ '^[A-Z]{0,15}$')", "CHECK (v ~ '^[A-Z]{0,15}$')"),
        ("SELECT '{1}', '{x}', '}', '{';", "SELECT '{1}', '{x}', '}', '{';"),
        ("-- `GET /v1/tasks/{task}`, `{repo, number}`", "-- `GET /v1/tasks/{task}`, `{repo, number}`"),
        ("a jsonb NOT NULL DEFAULT '{}'", "a jsonb NOT NULL DEFAULT '{}'"),
        ("-- times ({window: time}) of {writer}", '-- times ({window: time}) of "w"'),
    ],
)
def test_only_the_two_placeholders_and_doubled_braces_change(hub_db: HubDatabase, text: str, expected: str) -> None:
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert compose(_file(text), "d", "w").as_string(owner) == expected


def test_a_fresh_database_migrates(hub_db: HubDatabase) -> None:
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
