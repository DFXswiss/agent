"""ADR-3826, amendment of 2026-12-28 (finding 5 of Review 2 of #3884): no reader of the merge rules leaves a stored rule
out (`agent_hub.automerge.mergerules`).

An admin's save leaves an organization at most `RULES_MAX` rules, but the migrations that seed a rule add theirs
whatever the organization stored before, so an organization at the bound gets more. The readers of one repository's
rules that a build enforces select by the organization, the repository and the flag and take no bound, and every read
of all rules is bounded by `STORED_MAX`, above what `put` and the seeds together allow. Without a database: the
statements as text, the readers over a recording connection, and the seeds counted from the migrations themselves."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

import agent_hub
from agent_hub.automerge import mergerules

MIGRATIONS = Path(agent_hub.__file__).parent / "db" / "migrations"
SEEDS = "INSERT INTO hub.core_merge_rule"
_NAMES = re.compile(r"lower\(r\.full_name\)\s*(?:=\s*'([^']+)'|IN\s*\(([^)]*)\))")
_BASE = re.compile(r"lower\(r\.full_name\),\s*'([^']+)'")


def seeded() -> dict[str, set[tuple[str, str]]]:
    """The repositories and bases each migration that writes a rule seeds, by its file name."""
    found: dict[str, set[tuple[str, str]]] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        source = path.read_text(encoding="utf-8")
        if SEEDS not in source:
            continue
        statement = source[source.index(SEEDS) : source.index(";", source.index(SEEDS))]
        base, names = _BASE.search(statement), _NAMES.search(statement)
        assert base is not None, f"{path.name}: a seed of another form, count it here"
        assert names is not None, f"{path.name}: a seed of another form, count it here"
        repos = [names.group(1)] if names.group(1) else re.findall(r"'([^']+)'", names.group(2))
        found[path.name] = {(repo, base.group(1)) for repo in repos}
    return found


def test_the_seeds_add_no_more_than_the_bound_allows() -> None:
    """Every rule a migration seeds counts once per organization; together they stay within `SEEDED_MAX`, so the
    reads bounded by `STORED_MAX` read every stored rule. A new seeding migration is counted here by itself."""
    every = {pair for pairs in seeded().values() for pair in pairs}
    assert ("dfxswiss/backend", "develop") in every  # the notice's seed is counted
    assert len(every) <= mergerules.SEEDED_MAX
    assert mergerules.STORED_MAX == mergerules.RULES_MAX + mergerules.SEEDED_MAX


@pytest.mark.parametrize("statement", [mergerules._GATED, mergerules.REPAIRING, mergerules.NOTICING])
def test_the_enforcing_readers_of_one_repository_take_no_bound(statement: str) -> None:
    """Before, each read the first `RULES_MAX` bases by name, so a rule of a base ordered after them held nowhere."""
    assert "LIMIT" not in statement
    assert "org_id = %s AND repo = lower(%s)" in statement


class Recording:
    """A connection that records each statement and its parameters and answers `rows`."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, statement: str, params: tuple[Any, ...]) -> Recording:
        self.executed.append((statement, params))
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


@pytest.mark.parametrize(
    ("reader", "statement"),
    [
        (mergerules.gated, mergerules._GATED),
        (mergerules.repairing, mergerules.REPAIRING),
        (mergerules.noticing, mergerules.NOTICING),
    ],
)
def test_an_enforcing_reader_names_every_base_it_finds(reader: Any, statement: str) -> None:
    org = uuid4()
    bases = [(f"base-{index:03d}",) for index in range(mergerules.STORED_MAX + 5)]
    connection = Recording(bases)
    assert reader(connection, org, "DFXswiss/Backend") == tuple(base for (base,) in bases)
    assert connection.executed == [(statement, (org, "DFXswiss/Backend"))]


def test_every_read_of_all_rules_is_bounded_above_what_can_be_stored() -> None:
    org = uuid4()
    assert mergerules.for_all_read(org).params == (org, mergerules.STORED_MAX)
    connection = Recording([])
    assert mergerules.answer(connection, org) == {"rules": [], "total": 0, "repos": []}  # type: ignore[arg-type]
    assert connection.executed[0] == (mergerules._RULES, (org, mergerules.STORED_MAX))
