"""ADR-871 section 3: the approval policy as code - the shipped file, every form error failing closed, a repository's
override, the release rule and the feature switch per environment (ADR-758)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import approval_policy as policy


def shipped() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(policy.PATH.read_text(encoding="utf-8"))
    return data


def test_the_shipped_policy_is_on_in_dev_only_and_serves_dfx() -> None:
    found = policy.load()
    assert found.check_name == "agent/approval"
    assert [found.enabled(name) for name in ("dev", "stg", "prd")] == [True, False, False]
    assert found.enabled(None) is False
    assert found.serves("DFXswiss/agent")
    assert found.serves("dfxswiss/APP")
    assert not found.serves("someone/agent")
    rule = found.rule
    assert rule.head_allowed("develop", "feature-x")
    assert not rule.head_allowed("develop", "staging")  # a base branch never flows back
    assert rule.head_allowed("staging", "develop")
    assert not rule.head_allowed("staging", "feature-x")
    assert rule.head_allowed("main", "staging")
    assert not rule.head_allowed("main", "develop")
    assert not rule.head_allowed("other", "develop")
    assert rule.base("main") is not None
    assert rule.base("main").merge == "human"  # type: ignore[union-attr]
    assert rule.base("develop").reviews == "a38"  # type: ignore[union-attr]
    assert rule.release_held_runs
    assert rule.never_release == frozenset()
    assert (rule.waiver_prefix, rule.waiver_accounts) == ("ohne review 2:", frozenset())


def test_load_fails_closed_for_a_missing_or_broken_file(tmp_path: Path) -> None:
    with pytest.raises(policy.PolicyInvalid, match="unreadable"):
        policy.load(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(policy.PolicyInvalid, match="no JSON"):
        policy.load(broken)
    good = tmp_path / "good.json"
    good.write_text(json.dumps(shipped()), encoding="utf-8")
    assert policy.load(good).check_name == "agent/approval"


def change(path: list[Any], value: Any) -> dict[str, Any]:
    data = copy.deepcopy(shipped())
    target = data
    for key in path[:-1]:
        target = target[key]
    if value is DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return data


DELETE = object()


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (["schema"], "approval-policy/v2", "schema must be"),
        (["extra"], 1, "unknown keys"),
        (["check_name"], DELETE, "misses keys"),
        (["check_name"], "bad\nname", "check_name"),
        (["environments", "dev"], "yes", "environments.dev"),
        (["environments", "qa"], True, "unknown keys"),
        (["repositories"], "DFXswiss/*", "repositories"),
        (["repositories"], ["DFXswiss/*", "DFXswiss/*"], "twice"),
        (["repositories"], ["not a repo"], "out of form"),
        (["bases"], {}, "non-empty"),
        (["bases"], {"bad branch": {"heads": "feature", "reviews": "a38", "merge": "agent"}}, "no branch name"),
        (["bases", "develop", "heads"], [], "bases.develop.heads"),
        (["bases", "develop", "heads"], "anything", "bases.develop.heads"),
        (["bases", "develop", "reviews"], "one", "reviews must be"),
        (["bases", "develop", "merge"], "bot", "merge must be"),
        (["bases", "develop"], [], "must be an object"),
        (["release_held_runs", "enabled"], 1, "release_held_runs.enabled"),
        (["release_held_runs", "never"], ["scripts/run.sh"], "out of form"),
        (["review2_waiver", "prefix"], " x", "trimmed"),
        (["review2_waiver", "prefix"], 3, "trimmed"),
        (["review2_waiver", "accounts"], "1", "at most"),
        (["review2_waiver", "accounts"], [0], "positive"),
        (["review2_waiver", "accounts"], [True], "positive"),
        (["review2_waiver", "accounts"], [5, 5], "positive"),
    ],
)
def test_every_form_error_fails_closed(path: list[Any], value: Any, message: str) -> None:
    with pytest.raises(policy.PolicyInvalid, match=message):
        policy.parse(change(path, value))


def test_the_policy_must_be_an_object() -> None:
    with pytest.raises(policy.PolicyInvalid, match="policy must be an object"):
        policy.parse([])


def test_an_override_replaces_whole_keys_and_keeps_the_rest() -> None:
    central = policy.load().rule
    assert policy.override(central, {"schema": policy.SCHEMA}) == central
    narrowed = policy.override(
        central,
        {
            "schema": policy.SCHEMA,
            "bases": {"develop": {"heads": ["feature-a"], "reviews": "none", "merge": "agent"}},
            "release_held_runs": {"enabled": False, "never": [".github/workflows/test.yml"]},
            "review2_waiver": {"prefix": "Ohne Review 2:", "accounts": [42]},
        },
    )
    assert set(narrowed.bases) == {"develop"}
    assert narrowed.head_allowed("develop", "feature-a")
    assert not narrowed.head_allowed("develop", "feature-b")
    assert (narrowed.release_held_runs, narrowed.never_release) == (False, frozenset({".github/workflows/test.yml"}))
    assert (narrowed.waiver_prefix, narrowed.waiver_accounts) == ("ohne review 2:", frozenset({42}))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "misses keys: schema"),
        ({"schema": "approval-policy/v0"}, "override schema"),
        ({"schema": policy.SCHEMA, "environments": {}}, "unknown keys"),
        ({"schema": policy.SCHEMA, "bases": []}, "non-empty"),
    ],
)
def test_an_override_out_of_form_fails_closed(data: dict[str, Any], message: str) -> None:
    with pytest.raises(policy.PolicyInvalid, match=message):
        policy.override(policy.load().rule, data)


@pytest.mark.parametrize(
    ("url", "environment"),
    [
        ("https://dev-agent.dfx.swiss", "dev"),
        ("https://stg-agent.dfx.swiss/v1", "stg"),
        ("https://agent.dfx.swiss", "prd"),
        ("https://DEV-hub.example.org", "dev"),
        ("http://127.0.0.1:8080", None),
        ("http://localhost:8080", None),
        ("", None),
        (None, None),
    ],
)
def test_the_environment_comes_from_the_hub_host(url: str | None, environment: str | None) -> None:
    assert policy.environment_of(url) == environment
