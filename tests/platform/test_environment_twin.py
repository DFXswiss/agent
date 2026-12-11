"""The environment rule of ADR-758 section 1 has two implementations that cannot import each other: the runner's
`agent_runner.github.approval_policy.environment_of` (ADR-871 section 6) and the hub's
`agent_hub.features.environment_of` (ADR-906 section 11). Both are held to one list,
`contracts/vectors/environment/hosts.json`, so they cannot drift: where the list names an environment both answer it,
and where it names none the runner answers None (its gate runs nowhere else) and the hub `local`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub import features
from agent_runner.github import approval_policy

HOSTS = Path(__file__).resolve().parents[2] / "contracts" / "vectors" / "environment" / "hosts.json"
CASES: list[dict[str, Any]] = json.loads(HOSTS.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_hub_and_the_runner_name_the_same_environment(case: dict[str, Any]) -> None:
    runner = approval_policy.environment_of(case["url"])
    hub = features.environment_of(case["url"])
    assert runner == case["environment"]
    assert hub == (case["environment"] or features.LOCAL)
    assert (runner or features.LOCAL) == hub


def test_the_three_environments_are_the_same_names() -> None:
    assert (*approval_policy.ENVIRONMENTS, features.LOCAL) == features.ENVIRONMENTS
    assert {case["environment"] for case in CASES} == {*approval_policy.ENVIRONMENTS, None}
