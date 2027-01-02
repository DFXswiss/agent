"""The form of `core_repos.json` (ADR-1137 section 1, `agent_hub.pulls.core_repos`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automerge.rules import gate, light
from agent_hub.pulls import core_repos
from agent_hub.pulls.core_repos import CoreRepo, CoreReposInvalid

CI = ".github/workflows/ci.yaml"
LIGHT: dict[str, Any] = {"lifecycle": {"required_workflows": [CI], "required_checks": {CI: ["Lint", "Tests"]}}}
"""The light checks as a repository of a second organization names them in its trusted `.github/pr-guard.json`."""
GOOD: dict[str, Any] = {"repo": "DFXswiss/Agent", "branches": ["develop", "main"]}


def test_the_shipped_file_loads_with_both_aliases() -> None:
    entries = core_repos.load()
    assert {entry.alias for entry in entries if entry.alias is not None} == {"api", "internal"}
    assert all(entry.branches for entry in entries)
    assert core_repos.PATH.name == "core_repos.json"


@pytest.mark.parametrize("suites", [[], ["Full-stack E2E"]], ids=["an empty list", "a suite"])
def test_a_heavy_suite_cannot_come_back_into_the_list(suites: list[str]) -> None:
    """ADR-4554: no heavy suite runs in the CI of any repository, so the hub knows none it could show or wait for."""
    shipped = json.loads(core_repos.PATH.read_text(encoding="utf-8"))["repositories"]
    assert {key for entry in shipped for key in entry} == {"repo", "alias", "branches", "when"}
    for entry in shipped:
        with pytest.raises(CoreReposInvalid, match="unknown keys \\['heavy_suites'\\]"):
            core_repos.parse({"repositories": [{**entry, "heavy_suites": suites}]})


@pytest.mark.parametrize(
    ("ran", "green"),
    [((), ()), ((CI,), ()), ((CI,), ("Lint",)), ((), ("Lint", "Tests"))],
    ids=["no check at all", "a workflow without a job", "one of two jobs", "jobs without their workflow"],
)
def test_a_head_without_its_light_checks_is_missing_them_and_never_green(
    ran: tuple[str, ...], green: tuple[str, ...]
) -> None:
    """ADR-2869: a repository whose checks do not run (Actions off) waits; "no checks" is no pass."""
    done = {"status": "completed", "conclusion": "success"}
    workflows = [
        light.workflow_run_of({**done, "id": 1, "path": path, "created_at": "2026-12-26T10:00:00Z"}) for path in ran
    ]
    runs = gate.app_runs_of([{**done, "id": index, "name": name} for index, name in enumerate(green, 1)])
    found = light.refusal(light.light_of(LIGHT, "develop", frozenset()), workflows, runs)
    assert found is not None
    assert found.startswith(f"{light.PREFIX}light_missing:")


def test_an_entry_is_keyed_by_its_lower_case_name_or_its_alias() -> None:
    assert CoreRepo("DFXswiss/Agent", None, ("main",)).key == "dfxswiss/agent"
    assert CoreRepo(None, "api", ("main",)).key == "alias:api"


def test_parse_keeps_the_order_and_the_values() -> None:
    assert core_repos.parse({"repositories": [GOOD, {"alias": "api", "branches": ["main"]}]}) == (
        CoreRepo("DFXswiss/Agent", None, ("develop", "main")),
        CoreRepo(None, "api", ("main",)),
    )


def test_an_entry_may_wait_for_the_app_to_reach_its_repository() -> None:
    waiting, always = core_repos.parse({"repositories": [{**GOOD, "when": "reached"}, {**GOOD, "repo": "a/b"}]})
    assert (waiting.when_reached, always.when_reached) == (True, False)


def test_the_repositories_outside_the_organization_of_the_platform_wait_for_the_app() -> None:
    entries = [entry for entry in core_repos.load() if entry.repo is not None]
    outside = {entry.key for entry in entries if not entry.key.startswith("dfxswiss/")}
    assert outside == {entry.key for entry in entries if entry.when_reached}
    assert outside == {
        "21gifts/app",
        "21gifts/api",
        "dfxserver/server",
        "dfxserver/dfxcore",
        "dfxserver/dfxstuff",
        "dfxserver/cloudflare",
    }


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
        ({"repositories": [{"branches": ["main"]}]}, "exactly one"),
        ({"repositories": [{**GOOD, "repo": "no-slash"}]}, "owner/name"),
        ({"repositories": [{**GOOD, "repo": 7}]}, "owner/name"),
        ({"repositories": [{"alias": "Api", "branches": ["main"]}]}, "alias must"),
        ({"repositories": [{"alias": 1, "branches": ["main"]}]}, "alias must"),
        ({"repositories": [{"repo": "a/b"}]}, "needs branches"),
        ({"repositories": [{**GOOD, "branches": "main"}]}, "must be a list"),
        ({"repositories": [{**GOOD, "branches": []}]}, "no branch"),
        ({"repositories": [{**GOOD, "branches": [1]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "branches": [""]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "branches": [" main"]}]}, "non-empty string"),
        ({"repositories": [{**GOOD, "branches": ["a b"]}]}, "no valid entry"),
        ({"repositories": [{**GOOD, "branches": ["main", "main"]}]}, "named twice"),
        ({"repositories": [{**GOOD, "branches": ["x" * 201]}]}, "longer than"),
        ({"repositories": [GOOD, {**GOOD, "repo": "dfxswiss/agent"}]}, "listed twice"),
        ({"repositories": [{**GOOD, "when": "always"}]}, "when is only"),
        ({"repositories": [{**GOOD, "when": None}]}, "when is only"),
        ({"repositories": [{"alias": "api", "branches": ["main"], "when": "reached"}]}, "when is"),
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
