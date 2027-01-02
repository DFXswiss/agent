"""Every table the hub's migrations leave in the schema `hub` has an export rule or an `EXCLUDED` reason, without
PostgreSQL (02-data-model.md section 3, `agent_hub.backup.tables`).

`export_tables` compares the migrated schema with `RULE_BY_TABLE` and `EXCLUDED` and refuses every export when they
differ (`failed value_unwritable`); the tests of `tests/platform/hub/backup` check that on a migrated database, but they
belong to the heavy suite, which runs only by hand before a release. On 2026-12-17 the migration
`20261217193407_work_start_queue` (#1515) added `hub.work_start` without a rule, reached `main` and the production hub
that evening, and the nightly backup of 2026-12-18 ended with `failed value_unwritable` for the first org and without
any org export (#1600 added the rule). This light test reads the same fact from the migration files: it replays the
`CREATE TABLE`, `DROP TABLE` and `ALTER TABLE ... RENAME TO` statements of the schema `hub` in the order of
`load_migrations` (comments removed) and compares the tables that remain with the rules, so such a migration fails the
required check of its own pull request.

A relation the replay does not see would pass both comparisons silently (it is neither in the replay nor in the rules),
so `test_the_replay_reads_every_table_statement` fails for every form the replay does not read: a `CREATE`, `DROP` or
`ALTER ... RENAME TO` of a table that its pattern does not match (another schema, a temporary or foreign table, a table
name built in a string, a drop list it reads only in part), a view other than a plain `CREATE VIEW hub.<name> AS` (that
one holds no rows, and `schema_tables` leaves it out), `SELECT ... INTO hub.<name>`, an `ALTER ... SET SCHEMA` and
dynamic SQL (`EXECUTE`) that may create, drop, rename or move a table (`DYNAMIC_TABLE`). Such a migration then teaches
the replay its form, or is written in a form it reads.
"""

from __future__ import annotations

import re

from agent_hub.backup.tables import EXCLUDED, RULE_BY_TABLE
from agent_hub.db.migrate import load_migrations

COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
SCHEMA = r"\"?hub\"?\s*\.\s*"
CREATE = re.compile(
    rf"\bCREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{SCHEMA}\"?(\w+)\"?(?=[\s(])", re.IGNORECASE
)
QUOTED = r"\"?\w+\"?"
DROP = re.compile(
    rf"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?((?:{SCHEMA}{QUOTED}\s*,\s*)*{SCHEMA}{QUOTED})"
    r"(?=\s*(?:CASCADE|RESTRICT)?\s*(?:;|$))",
    re.IGNORECASE,
)
"""A whole drop list up to the end of its statement; a list the pattern reads only in part does not match at all."""
RENAME = re.compile(
    rf"\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{SCHEMA}\"?(\w+)\"?\s+RENAME\s+TO\s+\"?(\w+)\"?", re.IGNORECASE
)
NAME = re.compile(rf"{SCHEMA}\"?(\w+)\"?", re.IGNORECASE)
ANY_CREATE = re.compile(r"\bCREATE\s+(?:(?:GLOBAL|LOCAL|TEMP|TEMPORARY|UNLOGGED|FOREIGN)\s+)*TABLE\b", re.IGNORECASE)
VIEW = re.compile(
    r"\b(?:CREATE|DROP|ALTER)\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP|TEMPORARY|RECURSIVE|MATERIALIZED)\s+)*VIEW\b",
    re.IGNORECASE,
)
"""Every statement about a view, of which the replay reads `PLAIN_VIEW` alone."""
PLAIN_VIEW = re.compile(rf"\bCREATE\s+VIEW\s+{SCHEMA}\"?\w+\"?\s+AS\b", re.IGNORECASE)
"""A view is no table: `agent_hub.backup.tables.schema_tables` leaves it out, so it needs no rule."""
INTO_HUB = re.compile(rf"\bINTO\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?(?:TABLE\s+)?{SCHEMA}", re.IGNORECASE)
INSERT_BEFORE = re.compile(r"\b(?:INSERT|MERGE)\s*$", re.IGNORECASE)
SELECT_WORD = re.compile(r"\bSELECT\b", re.IGNORECASE)


def select_into(body: str) -> bool:
    """A `SELECT ... INTO hub.<name>`, which creates a table: an `INTO` of the schema `hub` in a statement with a
    `SELECT` before it that is no `INSERT INTO` or `MERGE INTO` (also after a `WITH` whose queries select). A plpgsql
    `SELECT ... INTO <variable>` names no schema."""
    for found in INTO_HUB.finditer(body):
        statement = body[body.rfind(";", 0, found.start()) + 1 : found.start()]
        if not INSERT_BEFORE.search(statement) and SELECT_WORD.search(statement):
            return True
    return False


ANY_DROP = re.compile(r"\bDROP\s+TABLE\b", re.IGNORECASE)
ANY_RENAME = re.compile(r"\bALTER\s+TABLE\b[^;]*?\bRENAME\s+TO\b", re.IGNORECASE)
SET_SCHEMA = re.compile(r"\bSET\s+SCHEMA\b", re.IGNORECASE)
DYNAMIC = re.compile(r"\bEXECUTE\s+(?!FUNCTION\b|PROCEDURE\b|ON\b)(?:'[^']*'|[^;'])*", re.IGNORECASE)
"""Dynamic SQL up to the end of its statement, over a semicolon within its strings; not a trigger's
`EXECUTE FUNCTION` or a `GRANT EXECUTE ON`."""
KEEPS_TABLE = re.compile(r"\b(?:ALTER|LOCK)\s+TABLE\b", re.IGNORECASE)
DYNAMIC_TABLE = re.compile(r"TABLE(?!_name\b)|RENAME|SCHEMA", re.IGNORECASE)
"""Dynamic SQL is read as no table statement when, without its `ALTER TABLE`s and `LOCK TABLE`s, it holds none of these
words: it then changes a constraint, a trigger or a column of a table (the migrations rebuild a check constraint and
pause a trigger this way) or takes its lock, but never creates, drops, renames or moves one - also not with the words
split over joined strings. `table_name` is the column of `hub.row_history`, which a trigger function names in a dynamic
`INSERT`."""


def plain(text: str) -> str:
    """The text of a migration without its comments."""
    return COMMENT.sub("", text)


def replay(texts: list[str]) -> set[str]:
    """The tables of the schema `hub` that the migration texts, applied in this order, leave."""
    tables: set[str] = set()
    for text in texts:
        body = plain(text)
        steps: list[tuple[int, str, tuple[str, ...]]] = []
        steps += [(found.start(), "create", (found.group(1),)) for found in CREATE.finditer(body)]
        steps += [(found.start(), "drop", tuple(NAME.findall(found.group(1)))) for found in DROP.finditer(body)]
        steps += [(found.start(), "rename", (found.group(1), found.group(2))) for found in RENAME.finditer(body)]
        for _position, kind, names in sorted(steps):
            lowered = tuple(name.lower() for name in names)
            if kind == "create":
                tables.add(lowered[0])
            elif kind == "drop":
                tables.difference_update(lowered)
            else:
                tables.discard(lowered[0])
                tables.add(lowered[1])
    return tables


def unread(text: str) -> list[str]:
    """The table statements of a migration text the replay does not read (module docstring), by kind."""
    body = plain(text)
    found = []
    if len(ANY_CREATE.findall(body)) != len(CREATE.findall(body)):
        found.append("create")
    if len(ANY_DROP.findall(body)) != len(DROP.findall(body)):
        found.append("drop")
    if len(ANY_RENAME.findall(body)) != len(RENAME.findall(body)):
        found.append("rename")
    if SET_SCHEMA.search(body):
        found.append("schema")
    if len(VIEW.findall(body)) != len(PLAIN_VIEW.findall(body)):
        found.append("view")
    if select_into(body):
        found.append("select_into")
    dynamic = [match.group(0) for match in DYNAMIC.finditer(body)]
    if any(DYNAMIC_TABLE.search(KEEPS_TABLE.sub("", text)) for text in dynamic):
        found.append("execute")
    return found


def test_every_table_of_the_migrations_has_an_export_rule() -> None:
    tables = replay([migration.text for migration in load_migrations()])
    known = set(RULE_BY_TABLE) | set(EXCLUDED)
    assert sorted(tables - known) == [], "give each table a rule in RULES or a reason in EXCLUDED (backup/tables.py)"
    assert sorted(known - tables) == [], "remove the rule of a table no migration leaves (backup/tables.py)"


def test_the_replay_reads_every_table_statement() -> None:
    found = {migration.name: unread(migration.text) for migration in load_migrations()}
    assert {name: kinds for name, kinds in found.items() if kinds} == {}, "teach replay() these forms"


def test_the_replay_follows_create_drop_and_rename() -> None:
    texts = [
        "CREATE TABLE hub.a (id uuid);\n-- CREATE TABLE hub.commented (id uuid);\n/* DROP TABLE hub.a; */",
        'CREATE TABLE IF NOT EXISTS "hub"."b" (id uuid); create unlogged table hub.c(id uuid);',
        "ALTER TABLE hub.b RENAME TO d; DROP TABLE IF EXISTS hub.c, hub.missing;",
        "ALTER TABLE hub.a RENAME COLUMN id TO key;",
    ]
    assert replay(texts) == {"a", "d"}
    assert all(unread(text) == [] for text in texts)


def test_a_form_the_replay_does_not_read_is_named() -> None:
    assert unread("CREATE TABLE other.e (id uuid);") == ["create"]
    assert unread("CREATE TEMP TABLE scratch (id uuid);") == ["create"]
    assert unread("DROP TABLE scratch;") == ["drop"]
    assert unread("ALTER TABLE scratch RENAME TO kept;") == ["rename"]
    assert unread("ALTER TABLE other.e SET SCHEMA hub;") == ["schema"]
    assert unread("CREATE FOREIGN TABLE hub.f (id uuid) SERVER s;") == ["create"]
    assert unread("CREATE VIEW hub.v AS SELECT 1 AS x;") == []
    assert replay(["CREATE VIEW hub.v AS SELECT 1 AS x;"]) == set()
    assert unread("CREATE VIEW other.v AS SELECT 1 AS x;") == ["view"]
    assert unread("CREATE OR REPLACE VIEW hub.v AS SELECT 1 AS x;") == ["view"]
    assert unread("DROP VIEW hub.v;") == ["view"]
    assert unread("CREATE MATERIALIZED VIEW hub.m AS SELECT 1 AS x;") == ["view"]
    assert unread('DROP TABLE hub.a, hub."b" CASCADE;') == []
    assert replay(['CREATE TABLE hub.a (id uuid); CREATE TABLE hub.b (id uuid); DROP TABLE hub.a, hub."b";']) == set()
    assert unread("DROP TABLE hub.a, b;") == ["drop"]
    assert unread("SELECT id INTO hub.copy FROM hub.a;") == ["select_into"]
    assert unread("SELECT * INTO UNLOGGED TABLE hub.copy FROM hub.a;") == ["select_into"]
    assert unread("INSERT INTO hub.a (id) SELECT id FROM hub.b;") == []
    assert unread("WITH s AS (SELECT id FROM hub.b) INSERT  INTO hub.a (id) SELECT id FROM s;") == []
    assert unread("DO $$ DECLARE n int; BEGIN SELECT count(*) INTO n FROM hub.a; END $$;") == []
    assert unread("DO $$ BEGIN EXECUTE format('CREATE TABLE hub.%I (id uuid)', 'x'); END $$;") == [
        "create",
        "execute",
    ]
    assert unread("DO $$ BEGIN EXECUTE 'DR' || 'OP TABLE hub.' || name; END $$;") == ["execute"]
    assert unread("DO $$ BEGIN EXECUTE 'DROP TABLE ' || table_name; END $$;") == ["drop", "execute"]
    # what the migrations do with dynamic SQL and triggers today is read as no table statement
    assert unread("BEGIN EXECUTE format('INSERT INTO hub.row_history (table_name) VALUES (%L)', t); END") == []
    assert unread("DO $$ BEGIN EXECUTE 'ALTER TABLE hub.n ADD CONSTRAINT c CHECK (k IN (' || a || '))'; END $$;") == []
    assert unread("DO $$ BEGIN EXECUTE format('ALTER TABLE %s DISABLE TRIGGER %I', t, g); END $$;") == []
    assert unread("DO $$ BEGIN EXECUTE 'LOCK TABLE hub.' || quote_ident(t) || ' IN SHARE MODE'; END $$;") == []
    assert unread("DO $$ BEGIN EXECUTE 'LOCK TABLE hub.a; DROP ' || 'TABLE hub.a'; END $$;") == ["execute"]
    assert unread("DO $$ BEGIN EXECUTE format('ALTER TABLE %s RENAME TO %I', t, n); END $$;") == [
        "rename",
        "execute",
    ]
    assert unread("CREATE TRIGGER t AFTER UPDATE ON hub.a FOR EACH ROW EXECUTE FUNCTION hub.keep_row();") == []
    assert unread("GRANT EXECUTE ON FUNCTION hub.f() TO writer;") == []


def test_a_new_table_without_a_rule_is_found() -> None:
    """The case of 2026-12-17: the migrations of the release plus one that creates a table no rule names."""
    texts = [migration.text for migration in load_migrations()]
    texts.append("CREATE TABLE hub.work_start_without_rule (id uuid PRIMARY KEY);")
    assert replay(texts) - (set(RULE_BY_TABLE) | set(EXCLUDED)) == {"work_start_without_rule"}
