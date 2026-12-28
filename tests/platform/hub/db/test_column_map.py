"""U-HUB-db (ADR-046, 04-crypto.md section 7): the map of what the hub sees covers the migrated schema.

The map is `e2e/platform/checks/hub_columns.py`, whose own tests run in no workflow. This module lies beside the tests
of the migrations because a new migration touches their heavy run (`hub/crypto and db`): a pull request that adds or
drops a column owes that run and learns here of the entry it has to add or drop.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[4]


def _loaded(name: str, path: str) -> ModuleType:
    """A module of the repository that is no package of this suite and imports only the standard library."""
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checks() -> ModuleType:
    return _loaded("hub_columns_of_e2e", "e2e/platform/checks/hub_columns.py")


def test_every_column_is_mapped_onto_what_the_hub_sees(owner: psycopg.Connection[Any], checks: ModuleType) -> None:
    """Every column has its entry with a content type its SQL type fits, no entry is left without a column, and the
    query over the values runs."""
    rows = owner.execute(checks.COLUMNS_SQL).fetchall()
    columns = [{"table": table, "column": column, "type": data_type} for table, column, data_type in rows]
    assert checks.report(columns, [])["problems"] == []
    query = checks.values_sql(checks.checked(columns))
    assert query is not None
    assert {bad for _table, _column, bad in owner.execute(query).fetchall()} <= {0}


def test_a_new_migration_owes_the_run_of_this_module() -> None:
    heavy = _loaded("heavy_tests_of_column_map", "scripts/heavy_tests.py")
    definition = heavy.load(ROOT)
    touched = heavy.touched(definition, ["src/agent_hub/db/migrations/20991231235959_a_new_column.sql"])
    assert definition.run_of(Path(__file__).relative_to(ROOT).as_posix()) in touched.runs


@pytest.mark.parametrize(
    ("content", "sql_type", "values"),
    [
        ("code", "text", ("claude-x.1", "x@1")),
        ("word", "text", ("/v1/a/{object}/chunks/{index}", "two words")),
        ("word", "text", ("{[0,16),[17,18)}", "Zürich")),
        ("word", "text", ("owner/name#12", "a\ttab")),
        ("words", "text[]", (["family/model@1"], ["family/model@1", "two words"])),
        ("json", "jsonb", ({"a": ["b"]}, {"a": ["two words"]})),
        ("detail", "jsonb", ({"route": "/v1/a/{object}", "filter": "id = 5"}, {"filter": "Zürich"})),
        ("detail", "jsonb", ({"a": 1}, {"ä": 1})),
    ],
)
def test_the_query_finds_a_value_its_content_type_refuses(
    owner: psycopg.Connection[Any], checks: ModuleType, content: str, sql_type: str, values: tuple[Any, Any]
) -> None:
    """The first of the two values fits the content type, the second does not."""
    good, refused = values
    query = checks.values_sql([checks.Column("column_map_probe", "value", "audit", content)])
    with owner.transaction(force_rollback=True):
        owner.execute(f"CREATE TABLE hub.column_map_probe (value {sql_type})")
        for value, bad in ((good, 0), (refused, 1)):
            stored = json.dumps(value) if sql_type == "jsonb" else value
            owner.execute("INSERT INTO hub.column_map_probe (value) VALUES (%s)", (stored,))
            assert owner.execute(query).fetchall() == [("column_map_probe", "value", bad)]
