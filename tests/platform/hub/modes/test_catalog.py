"""U-HUB-modes: the catalogue of working modes equals `contracts/modes/` and offers the test mode only where configured
(ADR-098 section 1, KOR-75)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_hub.modes import catalog
from tests.platform.hub.conftest import contracts_registry


def test_catalog_equals_the_contract(repo_root: Path) -> None:
    index = json.loads((repo_root / "contracts/modes/INDEX.json").read_text(encoding="utf-8"))
    entries = [
        json.loads((repo_root / "contracts" / item["file"]).read_text(encoding="utf-8")) for item in index["modes"]
    ]
    assert [item["name"] for item in index["modes"]] == [entry["name"] for entry in entries]
    assert catalog.offered(True) == [{**entry, "needs_all": []} for entry in entries]
    for entry in entries:
        assert "needs_all" not in entry
        contracts_registry().validate(index["schema"], entry)
    contracts_registry().validate("api/modes-list.response.json", {"modes": catalog.offered(True)})


def test_a_listed_entry_is_a_catalogue_entry_with_needs_all(repo_root: Path) -> None:
    """`$defs/listed` names every field of `$defs/mode` with the same schema, and `needs_all` besides (E-57)."""
    defs = json.loads((repo_root / "contracts/modes/mode.json").read_text(encoding="utf-8"))["$defs"]
    mode, listed = defs["mode"], defs["listed"]
    assert listed["required"] == [*mode["required"], "needs_all"]
    assert listed["properties"] == {**mode["properties"], "needs_all": listed["properties"]["needs_all"]}


def test_needs_all_is_the_transitive_closure(monkeypatch: pytest.MonkeyPatch) -> None:
    def entry(name: str, *needs: str) -> dict[str, object]:
        return {**catalog.CATALOG[0], "name": name, "test": False, "needs": {"modes": list(needs), "prerequisites": []}}

    monkeypatch.setattr(
        catalog,
        "CATALOG",
        (
            entry("a38"),
            entry("merge_lane", "a38"),
            entry("train", "merge_lane", "a38"),
            entry("loop", "loop", "ghost", "back"),
            entry("back", "loop", "a38"),
        ),
    )
    assert catalog.needs_all("a38") == []
    assert catalog.needs_all("train") == ["merge_lane", "a38"]
    # a cycle ends at a mode found before and never names the mode itself; an unknown name needs nothing further
    assert catalog.needs_all("loop") == ["ghost", "back", "a38"]
    assert catalog.needs_all("back") == ["loop", "ghost", "a38"]
    assert catalog.needs_all("unknown") == []
    assert [item["needs_all"] for item in catalog.offered(False)] == [
        [],
        ["a38"],
        ["merge_lane", "a38"],
        ["ghost", "back", "a38"],
        ["loop", "ghost", "a38"],
    ]


def test_offered_and_found_only_where_configured() -> None:
    assert [entry["name"] for entry in catalog.offered(True)] == ["test"]
    assert catalog.offered(False) == []
    found = catalog.find("test", True)
    assert found is not None
    assert (found.name, found.version, found.needs, found.passes_on) == ("test", 1, (), True)
    assert catalog.find("test", False) is None
    assert catalog.find("a38", True) is None
