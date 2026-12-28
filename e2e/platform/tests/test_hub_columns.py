"""checks/hub_columns.py: the map of every hub column onto 04-crypto.md section 7, the value query and the report."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from checks import hub_columns
from checks.hub_columns import CATEGORIES, MAP, Column, checked, parse, report, values_sql
from support import CORE

MIGRATIONS = CORE / "src" / "agent_hub" / "db" / "migrations"
_TABLE_RE = re.compile(r"CREATE (?:UNLOGGED )?TABLE (?:IF NOT EXISTS )?hub\.(\w+)\s*\((.*?)\n\)", re.DOTALL)
_VIEW_RE = re.compile(r"CREATE VIEW hub\.(\w+) AS\s+SELECT (.*?)\s+FROM\s", re.DOTALL)
_DROP_TABLE_RE = re.compile(r"^DROP TABLE hub\.(\w+)", re.MULTILINE)
_RENAME_TABLE_RE = re.compile(r"ALTER TABLE hub\.(\w+)\s+RENAME TO (\w+)", re.IGNORECASE)
# a definition starts at the indentation of the first one of its table (two or four spaces); a deeper line continues it
_INDENT_RE = re.compile(r"^( +)\"?\w", re.MULTILINE)
_COLUMN = r"^{}\"?(\w+)\"?\s+\w"
_ALTER_RE = re.compile(r"ALTER TABLE hub\.(\w+)\s(.*?);", re.IGNORECASE | re.DOTALL)
_ADD_RE = re.compile(r"\bADD COLUMN (?:IF NOT EXISTS )?(\w+)", re.IGNORECASE)
_DROP_RE = re.compile(r"\bDROP COLUMN (?:IF EXISTS )?(\w+)", re.IGNORECASE)
_RENAME_RE = re.compile(r"ALTER TABLE hub\.(\w+)\s+RENAME COLUMN (\w+) TO (\w+)", re.IGNORECASE)
_STATEMENTS = (_DROP_TABLE_RE, _RENAME_TABLE_RE, _TABLE_RE, _VIEW_RE, _ALTER_RE, _RENAME_RE)
_NOT_COLUMNS = {"PRIMARY", "UNIQUE", "CHECK", "FOREIGN", "CONSTRAINT", "EXCLUDE"}


def body_columns(body: str) -> set[str]:
    indent = _INDENT_RE.search(body)
    names = re.findall(_COLUMN.format(indent.group(1)), body, re.MULTILINE) if indent else []
    return {name for name in names if name.upper() not in _NOT_COLUMNS}


def migration_columns(directory: Path = MIGRATIONS) -> set[tuple[str, str]]:
    """The columns the hub migrations create (CREATE TABLE bodies, ADD COLUMN and views, which the live comparison
    lists as well), each statement in its place. An `ALTER TABLE` statement may add or drop several columns: every
    `ADD COLUMN` and `DROP COLUMN` up to its semicolon counts."""
    found: set[tuple[str, str]] = set()
    for path in sorted(directory.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        for match in sorted((m for form in _STATEMENTS for m in form.finditer(text)), key=re.Match.start):
            table, rest = match[1], match[2] if match.re.groups > 1 else ""
            if match.re is _DROP_TABLE_RE:
                found = {entry for entry in found if entry[0] != table}
            elif match.re is _RENAME_TABLE_RE:
                found = {(rest if name == table else name, column) for name, column in found}
            elif match.re is _TABLE_RE:
                found |= {(table, name) for name in body_columns(rest)}
            elif match.re is _VIEW_RE:
                found |= {(table, column.split(".")[-1].strip()) for column in rest.split(",")}
            elif match.re is _RENAME_RE:
                found = (found - {(table, rest)}) | {(table, match[3])}
            else:
                found |= {(table, name) for name in _ADD_RE.findall(rest)}
                found -= {(table, name) for name in _DROP_RE.findall(rest)}
    return found


def test_the_migration_parser_follows_added_dropped_and_renamed_columns(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE hub.t (\n  a uuid NOT NULL,\n  b text,\n  PRIMARY KEY (a)\n);\n")
    (tmp_path / "0002_b.sql").write_text(
        "ALTER TABLE hub.t ADD COLUMN c int;\nALTER TABLE hub.t DROP COLUMN b;\n"
        "ALTER TABLE hub.t RENAME COLUMN c TO d;\n"
    )
    assert migration_columns(tmp_path) == {("t", "a"), ("t", "d")}


def test_the_migration_parser_reads_every_column_of_one_alter_table_statement(tmp_path: Path) -> None:
    """One `ALTER TABLE` may add and drop several columns (hub migrations `0072_sample_vm_values` and
    `20261210092700_device_load`): each of them counts, a constraint added beside them is no column, and a statement of
    another table or schema adds nothing here."""
    (tmp_path / "0001_a.sql").write_text(
        "CREATE TABLE hub.t (\n  a uuid NOT NULL,\n  b text,\n  c text,\n  PRIMARY KEY (a)\n);\n"
        "CREATE TABLE hub.u (\n  a uuid NOT NULL\n);\n"
    )
    (tmp_path / "0002_b.sql").write_text(
        "ALTER TABLE hub.t\n"
        "  ADD COLUMN d smallint CHECK (d BETWEEN 0 AND 100),\n"
        "  ADD COLUMN IF NOT EXISTS e timestamptz,\n"
        "  ADD CHECK ((d IS NULL) = (e IS NULL));\n"
        "ALTER TABLE hub.t\n  DROP COLUMN b,\n  DROP COLUMN IF EXISTS c;\n"
        "ALTER TABLE hub.u ENABLE ALWAYS TRIGGER u_kept;\n"
        "ALTER TABLE other.t ADD COLUMN f int, ADD COLUMN g int;\n"
    )
    assert migration_columns(tmp_path) == {("t", "a"), ("t", "d"), ("t", "e"), ("u", "a")}


def test_the_migration_parser_reads_every_form_of_a_table_and_a_view(tmp_path: Path) -> None:
    """The forms of the hub migrations: unlogged, indented by four spaces, with a continued definition or storage
    parameters, dropped and created again, renamed, and a view over both tables."""
    (tmp_path / "0001_a.sql").write_text(
        "CREATE UNLOGGED TABLE hub.live (\n    a uuid PRIMARY KEY,\n    b text\n      CHECK (b <> ''),\n"
        "    CHECK (b <> 'x')\n) WITH (fillfactor = 50);\n"
        "CREATE TABLE hub.gone (\n  a uuid\n);\nCREATE TABLE hub.n (\n  a uuid\n);\n"
    )
    (tmp_path / "0002_b.sql").write_text("DROP TABLE hub.gone;\nDROP TABLE hub.live;\n")
    (tmp_path / "0003_c.sql").write_text(
        "CREATE TABLE IF NOT EXISTS hub.live (\n    a uuid,\n    c text\n);\n"
        "ALTER TABLE hub.n RENAME TO n_open;\n"
        "CREATE VIEW hub.n AS\n  SELECT o.a FROM hub.n_open o;\n"
    )
    assert migration_columns(tmp_path) == {("live", "a"), ("live", "c"), ("n_open", "a"), ("n", "a")}


def test_the_migration_parser_reads_a_table_without_a_column_and_the_statements_in_order(tmp_path: Path) -> None:
    """A table created without a column gets its columns from `ADD COLUMN`; a table created and renamed, or dropped
    after a change, in one migration ends as its last statement leaves it."""
    (tmp_path / "0001_a.sql").write_text(
        "CREATE TABLE hub.bare (\n);\nCREATE TABLE hub.kept (\n);\nALTER TABLE hub.bare ADD COLUMN a uuid;\n"
        "CREATE TABLE hub.old (\n  b uuid\n);\nALTER TABLE hub.old RENAME TO new;\n"
        "ALTER TABLE hub.new ADD COLUMN c text;\nALTER TABLE hub.new RENAME COLUMN c TO d;\n"
        "CREATE TABLE hub.gone (\n  e uuid\n);\nALTER TABLE hub.gone ADD COLUMN f text;\nDROP TABLE hub.gone;\n"
    )
    assert body_columns("") == set()
    assert migration_columns(tmp_path) == {("bare", "a"), ("new", "b"), ("new", "d")}


def test_the_map_covers_exactly_the_columns_of_the_migrations() -> None:
    # The live comparison runs in E2E-09 and in tests/platform/hub/db/test_column_map.py against the migrated database.
    assert set(MAP) == migration_columns()


def test_every_row_of_section_7_and_only_those_are_categories() -> None:
    used = {entry.category for entry in MAP.values()}
    assert used == set(CATEGORIES)
    assert MAP[("event", "ct")] == Column("event", "ct", "ciphertext", "bytes")
    assert MAP[("device", "capacity")].category == "metrics"
    assert [key for key, entry in MAP.items() if entry.category == "internal"] == [
        ("schema_version", name) for name in ("version", "name", "checksum", "applied_at")
    ]


def test_parse_refuses_bad_and_duplicate_entries() -> None:
    assert parse("t: ids | a:uuid b:code@logs\n  c:json\n") == {
        ("t", "a"): Column("t", "a", "ids", "uuid"),
        ("t", "b"): Column("t", "b", "logs", "code"),
        ("t", "c"): Column("t", "c", "ids", "json"),
    }
    for bad in ("t: nope | a:uuid", "t: ids | a:blob", "t: ids | a:uuid@nope"):
        with pytest.raises(ValueError, match="bad map entry"):
            parse(bad)
    with pytest.raises(ValueError, match="mapped twice"):
        parse("t: ids | a:uuid a:code")


def test_values_sql_checks_only_text_like_columns() -> None:
    entries = [
        Column("audit", "detail", "audit", "json"),
        Column("audit", "seq", "audit", "number"),
        Column("passkey", "transports", "auth", "codes"),
        Column("browser_session", "statement", "auth", "lines"),
        Column('we"ird', "kind", "events", "code"),
    ]
    sql = values_sql(entries)
    assert sql is not None
    assert sql.count("UNION ALL") == 3
    assert "jsonb_path_query(\"detail\"::jsonb, 'strict $.**')" in sql
    assert ".keyvalue().key" in sql  # object keys are checked as well
    assert "sample" not in sql  # no value leaves the database
    assert 'unnest("transports")' in sql
    assert "regexp_split_to_table(\"statement\", E'\\n')" in sql
    assert 'hub."we""ird"' in sql
    assert '"seq"' not in sql
    assert values_sql([Column("audit", "seq", "audit", "number")]) is None


def test_a_uuid_list_fits_an_array_and_is_not_checked_as_text() -> None:
    # `unnest` of a uuid[] yields uuids, which the token pattern of `codes` cannot compare (migration 0061)
    entry = MAP[("device_presence", "inbox_drained")]
    assert entry == Column("device_presence", "inbox_drained", "metrics", "uuids")
    assert checked([{"table": "device_presence", "column": "inbox_drained", "type": "ARRAY"}]) == [entry]
    assert values_sql([entry]) is None
    assert report([{"table": "device_presence", "column": "inbox_drained", "type": "uuid"}], [])["problems"][0] == (
        "device_presence.inbox_drained: type uuid does not hold uuids"
    )


def test_checked_skips_unknown_columns_and_wrong_types() -> None:
    columns = [
        {"table": "audit", "column": "detail", "type": "jsonb"},
        {"table": "audit", "column": "action", "type": "bytea"},
        {"table": "audit", "column": "invented", "type": "text"},
    ]
    assert checked(columns) == [MAP[("audit", "detail")]]


def test_report_lists_every_column_and_every_deviation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_columns, "MAP", parse("audit: audit | seq:number action:code detail:json gone:uuid"))
    columns = [
        {"table": "audit", "column": "seq", "type": "bigint"},
        {"table": "audit", "column": "action", "type": "bytea"},
        {"table": "audit", "column": "detail", "type": "jsonb"},
        {"table": "audit", "column": "extra", "type": "text"},
    ]
    bad = [
        {"table": "audit", "column": "detail", "bad": 2},
        {"table": "audit", "column": "action", "bad": 0},
    ]
    out = report(columns, bad)
    assert out["problems"] == [
        "audit.action: type bytea does not hold code",
        "audit.detail: 2 value(s) its content type refuses",
        "audit.extra: column not in the map of 04-crypto.md section 7",
        "audit.gone: mapped but not in the schema",
    ]
    rows = {row["column"]: row for row in out["columns"]}
    assert rows["seq"] == {
        "table": "audit",
        "column": "seq",
        "type": "bigint",
        "category": "audit",
        "section7": CATEGORIES["audit"],
        "content": "number",
        "values_checked": False,
    }
    assert rows["detail"]["bad"] == 2
    assert "bad" not in rows["action"]
    assert rows["extra"] == {"table": "audit", "column": "extra", "type": "text", "category": None}
    assert out["categories"] == {"audit": CATEGORIES["audit"]}
