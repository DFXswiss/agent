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
    """`$defs/listed` names every field of `$defs/mode` with the same schema, and `needs_all` besides (E-58)."""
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
            entry("train", "merge_lane"),
            entry("x", "a38", "merge_lane"),
            entry("y", "merge_lane", "a38"),
            entry("loop", "loop", "ghost", "back"),
            entry("back", "loop", "a38"),
        ),
    )
    assert catalog.needs_all("a38") == []
    # dependency order: each mode after the modes it needs, so switching on in this order meets every need
    assert catalog.needs_all("train") == ["a38", "merge_lane"]
    assert catalog.needs_all("x") == ["a38", "merge_lane"]  # X needs [A, B], B needs A
    assert catalog.needs_all("y") == ["a38", "merge_lane"]
    # a cycle ends at a mode reached before and never names the mode itself; an unknown name needs nothing further
    assert catalog.needs_all("loop") == ["ghost", "a38", "back"]
    assert catalog.needs_all("back") == ["ghost", "loop", "a38"]
    assert catalog.needs_all("unknown") == []
    listed = catalog.offered(False)
    assert [item["needs_all"] for item in listed] == [
        [],
        ["a38"],
        ["a38", "merge_lane"],
        ["a38", "merge_lane"],
        ["a38", "merge_lane"],
        ["ghost", "a38", "back"],
        ["ghost", "loop", "a38"],
    ]
    # outside a cycle, every listed mode comes after the modes it needs
    for item in listed[:5]:
        order = item["needs_all"]
        for position, need in enumerate(order):
            assert set(catalog.needs_all(need)) <= set(order[:position]), (item["name"], need)


def test_offered_and_found_only_where_configured() -> None:
    assert [entry["name"] for entry in catalog.offered(True)] == ["test", "auto_merge", "monitor", "coordinator"]
    assert [entry["name"] for entry in catalog.offered(False)] == ["auto_merge", "monitor", "coordinator"]
    found = catalog.find("test", True)
    assert found is not None
    assert (found.name, found.version, found.needs, found.passes_on) == ("test", 1, (), True)
    assert catalog.find("test", False) is None
    assert catalog.find("a38", True) is None


def test_auto_merge_is_offered_everywhere_and_passes_on_to_no_subtask() -> None:
    """ADR-695 section 10 point 1: the mode `auto_merge` has no driver (the hub decides, ADR-820) and a subtask does not
    inherit the merge of its parent's pull requests."""
    for test in (True, False):
        found = catalog.find("auto_merge", test)
        assert found is not None
        assert (found.name, found.version, found.needs, found.passes_on) == ("auto_merge", 1, (), False)
        assert (found.entry["drivers"], found.entry["operations"], found.entry["test"]) == ([], [], False)


def test_monitor_is_offered_everywhere_with_its_operations() -> None:
    """ADR-940 P2: the mode `monitor` is no test mode any more; its runs are the hub's (no driver)."""
    operations = ["monitor.set_check", "monitor.result", "monitor.mute", "monitor.configure"]
    for test in (True, False):
        found = catalog.find("monitor", test)
        assert found is not None
        assert (found.entry["drivers"], found.entry["operations"], found.entry["test"]) == ([], operations, False)


def test_the_coordinator_is_offered_everywhere_and_switches_nothing_on() -> None:
    """ADR-840 section 1: the mode `coordinator` is a production entry (`test` false) with its driver and no needs;
    being offered is no choice (ADR-098 section 2)."""
    found = catalog.find("coordinator", False)
    assert found is not None
    assert (found.name, found.version, found.needs, found.passes_on) == ("coordinator", 1, (), False)
    assert found.entry["drivers"] == ["coordinator"]
    assert found.entry["accesses"] == []
    assert catalog.needs_all("coordinator") == []
