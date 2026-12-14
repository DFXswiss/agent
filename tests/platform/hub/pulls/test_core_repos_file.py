"""The form of `core_repos.json` (ADR-1137 section 1, `agent_hub.pulls.core_repos`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.pulls import core_repos
from agent_hub.pulls.core_repos import CoreRepo, CoreReposInvalid

GOOD: dict[str, Any] = {"repo": "DFXswiss/Agent", "branches": ["develop", "main"], "heavy_suites": ["test"]}


def test_the_shipped_file_loads_with_both_aliases() -> None:
    entries = core_repos.load()
    assert {entry.alias for entry in entries if entry.alias is not None} == {"api", "internal"}
    assert all(entry.branches for entry in entries)
    assert core_repos.PATH.name == "core_repos.json"


def test_an_entry_is_keyed_by_its_lower_case_name_or_its_alias() -> None:
    assert CoreRepo("DFXswiss/Agent", None, ("main",), ()).key == "dfxswiss/agent"
    assert CoreRepo(None, "api", ("main",), ()).key == "alias:api"


def test_parse_keeps_the_order_and_the_values() -> None:
    assert core_repos.parse({"repositories": [GOOD, {"alias": "api", "branches": ["main"], "heavy_suites": []}]}) == (
        CoreRepo("DFXswiss/Agent", None, ("develop", "main"), ("test",)),
        CoreRepo(None, "api", ("main",), ()),
    )


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "one object"),
        ({"repositories": [GOOD], "more": 1}, "one object"),
        ({"repositories": []}, "non-empty list"),
        ({"repositories": {}}, "non-empty list"),
        ({"repositories": ["x"]}, "must be an object"),
        ({"repositories": [{**GOOD, "url": "x"}]}, "unknown keys"),
        ({"repositories": [{**GOOD, "alias": "api"}]}, "exactly one"),
        ({"repositories": [{"branches": ["main"], "heavy_suites": []}]}, "exactly one"),
        ({"repositories": [{**GOOD, "repo": "no-slash"}]}, "owner/name"),
        ({"repositories": [{**GOOD, "repo": 7}]}, "owner/name"),
        ({"repositories": [{"alias": "Api", "branches": ["main"], "heavy_suites": []}]}, "alias must"),
        ({"repositories": [{"alias": 1, "branches": ["main"], "heavy_suites": []}]}, "alias must"),
        ({"repositories": [{"repo": "a/b", "heavy_suites": []}]}, "needs branches"),
        ({"repositories": [{"repo": "a/b", "branches": ["main"]}]}, "needs branches"),
        ({"repositories": [{**GOOD, "branches": "main"}]}, "must be a list"),
        ({"repositories": [{**GOOD, "branches": []}]}, "no branch"),
        ({"repositories": [{**GOOD, "branches": [1]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "branches": [""]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "heavy_suites": [" test"]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "branches": ["a b"]}]}, "no valid entry"),
        ({"repositories": [{**GOOD, "branches": ["main", "main"]}]}, "named twice"),
        ({"repositories": [{**GOOD, "heavy_suites": ["x" * 201]}]}, "longer than"),
        ({"repositories": [GOOD, {**GOOD, "repo": "dfxswiss/agent"}]}, "listed twice"),
    ],
)
def test_parse_refuses_every_form_error(document: object, message: str) -> None:
    with pytest.raises(CoreReposInvalid, match=message):
        core_repos.parse(document)


def test_load_refuses_a_repeated_key_no_json_and_a_large_file(tmp_path: Path) -> None:
    path = tmp_path / "core_repos.json"
    path.write_text('{"repositories": [], "repositories": []}', encoding="utf-8")
    with pytest.raises(CoreReposInvalid, match="repeated"):
        core_repos.load(path)
    path.write_bytes(b"\xff{")
    with pytest.raises(CoreReposInvalid, match="no UTF-8 JSON"):
        core_repos.load(path)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(CoreReposInvalid, match="no UTF-8 JSON"):
        core_repos.load(path)
    path.write_text(" " * (core_repos.MAX_FILE_BYTES + 1), encoding="utf-8")
    with pytest.raises(CoreReposInvalid, match="64 KiB"):
        core_repos.load(path)
    path.write_text(json.dumps({"repositories": [GOOD]}), encoding="utf-8")
    assert core_repos.load(path)[0].repo == "DFXswiss/Agent"
