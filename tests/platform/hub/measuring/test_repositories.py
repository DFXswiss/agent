"""The versioned file of the measured repositories (`agent_hub.measuring.repositories`, ADR-2852 point 10)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.measuring import plan, repositories, rules

ENTRY = {"repo": "DFXswiss/agent", "endpoints_per_vm": 20, "seconds_per_endpoint": 30}


def test_the_file_is_in_form() -> None:
    """Whichever repositories it names: `measured` refuses every form error."""
    keys = [repo.key for repo in repositories.measured()]
    assert len(set(keys)) == len(keys)


def test_an_entry_names_a_repository_or_its_alias() -> None:
    by_alias = {"alias": "api", "endpoints_per_vm": 1, "seconds_per_endpoint": 2}
    assert repositories.parse({"repositories": [ENTRY, by_alias]}) == (
        repositories.Repository("dfxswiss/agent", 20, 30),
        repositories.Repository("alias:api", 1, 2),
    )


def test_an_entry_names_the_repositories_its_vms_need() -> None:
    [found] = repositories.parse({"repositories": [{**ENTRY, "beside": ["DFXswiss/wallet-api", "alias:api"]}]})
    assert found.beside == ("dfxswiss/wallet-api", "alias:api")


def test_a_repository_keeps_the_directory_its_neighbours_look_for_after_a_rename() -> None:
    numbers = {"endpoints_per_vm": 1, "seconds_per_endpoint": 2}
    renamed = {"repo": "DFXswiss/api", **numbers}
    beside = {**ENTRY, "beside": ["alias:api", "DFXswiss/api"]}
    found = repositories.parse({"repositories": [beside, {**renamed, "folder": "front-api"}]})
    assert found[1].folder == "front-api"
    with pytest.raises(repositories.RepositoriesInvalid, match="share a directory"):  # both would be `/api`
        repositories.parse({"repositories": [beside, renamed]})
    with pytest.raises(repositories.RepositoriesInvalid, match="folder"):
        repositories.parse({"repositories": [{**renamed, "folder": "../api"}]})


def test_the_vm_of_a_test_run_has_at_least_the_cores_its_entry_names() -> None:
    few, more = repositories.parse(
        {"repositories": [ENTRY, {"alias": "api", "endpoints_per_vm": 1, "seconds_per_endpoint": 2, "least_cores": 4}]}
    )
    rows = [("test-results", "a", 5.0, 1), ("test-results", "b", 5.0, 7), ("response-times", "GET /", 5.0, None)]
    assert [planned.cores for planned in plan.vms(few, rows)] == [1, 8, plan.TIME_CORES]
    assert [planned.cores for planned in plan.vms(more, rows)] == [4, 8, plan.TIME_CORES]


def test_only_the_test_runs_an_entry_names_get_its_cores() -> None:
    [found] = repositories.parse({"repositories": [{**ENTRY, "least_cores": 2, "least_cores_of": {"e2e/": 8}}]})
    rows = [
        ("test-results", "e2e/a", 5.0, 4),
        ("test-results", "e2e/b", 5.0, 16),
        ("test-results", "e2e/c", None, None),
        ("test-results", "jest/e2e/a", 5.0, 1),
        ("test-results", "jest/b", 5.0, 4),
    ]
    assert [planned.cores for planned in plan.vms(found, rows)] == [8, 16, 8, 2, 4]


def test_the_vm_of_a_full_stack_or_visual_run_of_the_app_can_build_it() -> None:
    """Its CONTRIBUTING.md: neither runs on 4 cores with 8 GiB, whatever cores a run on GitHub left in the row."""
    [app] = [repo for repo in repositories.measured() if repo.key == "dfxswiss/app"]
    rows = [("test-results", name, 5.0, 4) for name in ("e2e/sell from a wallet", "visual/support", "jest/support")]
    assert [planned.cores for planned in plan.vms(app, rows)] == [8, 8, 4]


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"repositories": {}},
        {"repositories": [], "more": 1},
        {"repositories": ["dfxswiss/agent"]},
        {"repositories": [{"repo": "DFXswiss/agent"}]},
        {"repositories": [{**ENTRY, "alias": "agent"}]},
        {"repositories": [{**ENTRY, "repo": "invented-org/unknown"}]},
        {"repositories": [{**ENTRY, "endpoints_per_vm": 0}]},
        {"repositories": [{**ENTRY, "endpoints_per_vm": rules.MAX_ROWS + 1}]},
        {"repositories": [{**ENTRY, "seconds_per_endpoint": True}]},
        {"repositories": [ENTRY, ENTRY]},
        {"repositories": [{**ENTRY, "least_cores": 3}]},
        {"repositories": [{**ENTRY, "least_cores": True}]},
        {"repositories": [{**ENTRY, "least_cores_of": 8}]},
        {"repositories": [{**ENTRY, "least_cores_of": {"": 8}}]},
        {"repositories": [{**ENTRY, "least_cores_of": {"e2e/": 3}}]},
        {"repositories": [{**ENTRY, "least_cores_of": {"e2e/": True}}]},
        {"repositories": [{**ENTRY, "beside": "alias:api"}]},
        {"repositories": [{**ENTRY, "beside": [1]}]},
        {"repositories": [{**ENTRY, "beside": ["DFXswiss/agent"]}]},
        {"repositories": [{**ENTRY, "beside": ["invented-org/unknown"]}]},
        {"repositories": [{**ENTRY, "beside": ["alias:api", "alias:api"]}]},
    ],
)
def test_a_file_out_of_form_is_refused(document: Any) -> None:
    with pytest.raises(repositories.RepositoriesInvalid):
        repositories.parse(document)
