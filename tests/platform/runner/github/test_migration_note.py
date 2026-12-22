"""U-RUN-github ADR-855: the wording of `github.merge`'s migration refusal (`agent_runner.github.migration_note`), the
branch keeper's note until ADR-1316 P9a, finding by finding: each reason, the fix it names (a rename, a number or ID to
take, nothing), the renames that keep the branch's order, the closing sentence of a branch or of a repair and the bound
of the named findings. The refusal through `github.merge` itself is `test_merge_migrations.py`'s."""

from __future__ import annotations

from agent_runner.github import migration_note
from agent_runner.github.migration_numbers import REPAIR_TEXT, Assessment, Finding, Series

BASE = "develop"
SERIES_OF = {"db": "hub", "ids": "run"}


def note(*findings: Finding, renames: list[tuple[str, str]] | None = None, **kw: object) -> str:
    assessment = Assessment(findings=findings, **kw)  # type: ignore[arg-type]
    return migration_note.note(assessment, renames or [], SERIES_OF, BASE)


def test_no_finding_says_nothing() -> None:
    assert note() == ""


def test_each_reason_of_a_numbered_series() -> None:
    cases = {
        Finding("hub", "taken", "0002_a.sql", free=3): "0002 is taken on develop; give it the number 0003",
        Finding("hub", "duplicate", "0003_b.sql"): "0003 is used twice in this branch",
        Finding("hub", "gap", "0009_c.sql", free=4): "0009 leaves a gap after the last number on develop",
        Finding("hub", "name", "bad.sql"): "the name is not NNNN_<name>.sql",
        Finding("hub", "changed", "0001_a.sql"): "it is on develop already and must not change",
        Finding("hub", "requires", "0004_d.sql"): "a -- requires: line names a migration that is not in this series",
    }
    for finding, words in cases.items():
        found = note(finding)
        assert found.startswith(f"Migration numbers: the new migrations of this branch do not fit {BASE}: hub ")
        assert words in found, finding
        assert found.endswith("never change a migration or a reference to a migration or an ADR that is on develop."), (
            finding
        )


def test_each_reason_of_an_id_series() -> None:
    ids = frozenset({"run"})
    suggested = note(Finding("run", "duplicate", "20261209120000_a.sql", free=20261209120001), ids=ids)
    assert "its ID is not unique (develop, this branch or an open pull request with a lower number has it)" in suggested
    assert "give it the ID 20261209120001" in suggested
    numbered = note(Finding("run", "name", "0002_b.sql"), ids=ids)
    assert "a new migration of this series takes an ID (scripts/new_migration.py --convert)" in numbered
    neither = note(Finding("run", "name", "bad.sql"), ids=ids)
    assert "name a new migration of this series with scripts/new_migration.py, or <UTC timestamp>_<name>.sql" in neither


def test_a_repair_names_its_repair_text_and_closing() -> None:
    found = note(Finding("hub", "changed", "0058_b.sql", repair=REPAIR_TEXT), repairs=frozenset({"hub"}))
    assert f"hub 0058_b.sql: {REPAIR_TEXT}" in found
    assert found.endswith(
        "This branch repairs a duplicate on develop: move only unreleased migrations of the series from the duplicate"
        " on, keep the dependency order, and rewrite the references to them, also in lines on develop."
    )


def test_renames_name_the_target_and_keep_the_order() -> None:
    renames = [("db/0002_a.sql", "db/0003_a.sql"), ("db/0003_c.sql", "db/0004_c.sql")]
    found = note(Finding("hub", "taken", "0002_a.sql", free=3), renames=renames)
    assert "to keep their order, rename also db/0003_c.sql -> db/0004_c.sql;" in found
    assert "hub 0002_a.sql: 0002 is taken on develop; rename it to 0003_a.sql." in found


def test_more_findings_than_named_are_counted() -> None:
    findings = [Finding("hub", "name", f"bad{n}.sql") for n in range(migration_note.NAMED_MAX + 2)]
    found = note(*findings)
    assert found.count("the name is not NNNN_<name>.sql") == migration_note.NAMED_MAX
    assert "; and 2 more." in found
    many = [(f"db/{n:04d}_x.sql", f"db/{n + 100:04d}_x.sql") for n in range(migration_note.NAMED_MAX + 1)]
    ordered = note(Finding("hub", "taken", "0500_y.sql"), renames=many)
    assert " and 1 more;" in ordered


def test_the_renumbering_starts_at_the_free_number_once_one_is_due() -> None:
    series = Series("hub", "db")
    due = Assessment(findings=(Finding("hub", "taken", "0002_a.sql"),), free={"hub": 3})
    assert migration_note._renumbered(series, ["0003_c.sql", "0002_a.sql", "bad.sql"], due) == [
        ("db/0002_a.sql", "db/0003_a.sql"),
        ("db/0003_c.sql", "db/0004_c.sql"),
    ]
    in_place = Assessment(findings=(Finding("hub", "gap", "0003_a.sql"),), free={"hub": 3})
    assert migration_note._renumbered(series, ["0003_a.sql"], in_place) == []  # already the free number
    none_due = Assessment(findings=(Finding("hub", "name", "bad.sql"),), free={"hub": 3})
    assert migration_note._renumbered(series, ["0002_a.sql"], none_due) == []


def test_only_printable_ascii_leaves() -> None:
    assert migration_note._ascii("aü\nb") == "a??b"
