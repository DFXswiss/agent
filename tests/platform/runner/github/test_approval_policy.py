"""ADR-871 section 3: the approval policy as code - the shipped file, every form error failing closed, a repository's
override that may only narrow, the release rule (a listed head only from the repository itself) and the feature switch
per environment (ADR-758)."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import approval_policy as policy

DELETE = object()


def shipped() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(policy.PATH.read_text(encoding="utf-8"))
    return data


SWITCH_RE = re.compile(r'^ *"(?P<environment>[a-z]+)": (?P<value>true|false),?$')
"""A line of the shipped file that holds the switch of one environment (`environments`)."""


def test_the_shipped_file_is_in_form_with_one_line_per_switch() -> None:
    """The one test that reads the shipped environment switches, and only for their form (CONTRIBUTING.md, "Switching a
    feature on or off is a one-line change"): the file loads, each environment's switch is a line of its own, and
    flipping any one switch is a change of exactly that line, after which the file still loads with only that
    environment changed. Which environment has the gate on is never a test's business."""
    text = policy.PATH.read_text(encoding="utf-8")
    shipped_policy = policy.load()
    lines = text.splitlines()
    opening = [number for number, line in enumerate(lines) if re.fullmatch(r' *"environments": \{', line)]
    assert len(opening) == 1  # the switches are an object of lines of their own, not one line `{...}`
    places: dict[str, tuple[int, re.Match[str]]] = {}
    number = opening[0] + 1
    while not lines[number].lstrip().startswith("}"):
        match = SWITCH_RE.fullmatch(lines[number])
        assert match is not None, lines[number]
        assert match["environment"] not in places, match["environment"]
        places[match["environment"]] = (number, match)
        number += 1
    assert set(places) == set(policy.ENVIRONMENTS)
    real = policy.real_repositories(shipped_policy.repositories)
    for environment, (number, match) in places.items():
        flipped = list(lines)
        value = "false" if match["value"] == "true" else "true"
        flipped[number] = lines[number][: match.start("value")] + value + lines[number][match.end("value") :]
        assert sum(a != b for a, b in zip(lines, flipped, strict=True)) == 1
        if value == "true" and environment != policy.PRODUCTION and real:
            # a non-production switch is never turned on against real DFX repositories (owner rule of 2026-12-19)
            with pytest.raises(policy.PolicyInvalid, match=f"environments.{environment} must be false"):
                policy.parse(json.loads("\n".join(flipped)))
            continue
        found = policy.parse(json.loads("\n".join(flipped)))
        for name in policy.ENVIRONMENTS:
            expected = shipped_policy.enabled(name)
            assert found.enabled(name) is (not expected if name == environment else expected), (environment, name)
        assert found.rule == shipped_policy.rule


SYNTHETIC = ["example-org/*"]
"""Repositories of the test's own: a synthetic fixture owner, never a real DFX repository."""


def synthetic(switches: dict[str, bool]) -> dict[str, Any]:
    """The shipped policy with switches of the test's own, serving only `SYNTHETIC` repositories."""
    data = change(["environments"], switches)
    data["repositories"] = list(SYNTHETIC)
    return data


@pytest.mark.parametrize("environment", policy.ENVIRONMENTS)
def test_the_switch_of_an_environment_turns_the_gate_on_there_alone(environment: str) -> None:
    """The mechanism of the switch, with switches and synthetic repositories of the test's own."""
    alone = policy.parse(synthetic({name: name == environment for name in policy.ENVIRONMENTS}))
    assert [alone.enabled(name) for name in policy.ENVIRONMENTS] == [
        name == environment for name in policy.ENVIRONMENTS
    ]
    others = policy.parse(synthetic({name: name != environment for name in policy.ENVIRONMENTS}))
    assert [others.enabled(name) for name in policy.ENVIRONMENTS] == [
        name != environment for name in policy.ENVIRONMENTS
    ]
    everywhere = policy.parse(synthetic(dict.fromkeys(policy.ENVIRONMENTS, True)))
    assert everywhere.enabled(None) is False  # a device outside the three environments never runs the gate
    assert everywhere.enabled("local") is False


@pytest.mark.parametrize("environment", ["dev", "stg"])
@pytest.mark.parametrize("repositories", [["DFXswiss/*"], ["dfxswiss/agent"], ["example-org/*", "DFXSWISS/app"]])
def test_a_non_production_switch_is_refused_against_real_dfx_repositories(
    environment: str, repositories: list[str]
) -> None:
    """Owner rule of 2026-12-19: DEV and STG never reach a real DFX repository, so no policy edit can switch their gate
    on while `repositories` names one; production alone may serve them."""
    outside = change(["environments"], {name: name == environment for name in policy.ENVIRONMENTS})
    outside["repositories"] = repositories
    with pytest.raises(policy.PolicyInvalid, match=f"environments.{environment} must be false"):
        policy.parse(outside)
    production = change(["environments"], {name: name == policy.PRODUCTION for name in policy.ENVIRONMENTS})
    production["repositories"] = repositories
    assert policy.parse(production).enabled(policy.PRODUCTION) is True


@pytest.mark.parametrize("environment", ["dev", "stg"])
def test_a_policy_built_without_parse_never_runs_outside_production_against_real_repositories(
    environment: str,
) -> None:
    """`Policy.enabled` holds the same rule for a policy that did not come through `parse`."""
    built = replace(
        policy.load(),
        environments=dict.fromkeys(policy.ENVIRONMENTS, True),
        repositories=("DFXswiss/*",),
    )
    assert built.enabled(environment) is False
    assert built.enabled(policy.PRODUCTION) is True
    assert replace(built, repositories=tuple(SYNTHETIC)).enabled(environment) is True


def test_the_shipped_policy_serves_real_repositories_so_it_loads_only_with_non_production_off() -> None:
    """The shipped file (owner rule of 2026-12-19): it serves real DFX repositories, and it loads, so the parser has
    found DEV and STG switched off (`test_a_non_production_switch_is_refused_against_real_dfx_repositories`); the form
    test shows that switching either on is refused. No switch value is read here (`test_feature_switch_pins.py`), and
    production's switch is the owner's separate step."""
    assert policy.real_repositories(policy.load().repositories) == ("DFXswiss/*",)


def test_the_shipped_policy_serves_dfx_by_the_release_rule() -> None:
    found = policy.load()
    assert found.check_name == "agent/approval"
    assert found.check_app_id == 6080269  # "DFX Agent", the rulesets' integration_id (ADR-871 section 2)
    assert found.serves("DFXswiss/agent")
    assert found.serves("dfxswiss/APP")
    assert not found.serves("someone/agent")
    rule = found.rule
    assert rule.head_allowed("develop", "feature-x", same_repo=False)  # a fork's feature branch into develop
    assert not rule.head_allowed("develop", "staging", same_repo=True)  # a base branch never flows back
    assert rule.head_allowed("staging", "develop", same_repo=True)
    assert not rule.head_allowed("staging", "develop", same_repo=False)  # a fork's branch named develop
    assert not rule.head_allowed("staging", "feature-x", same_repo=True)
    assert rule.head_allowed("main", "staging", same_repo=True)
    assert not rule.head_allowed("main", "develop", same_repo=True)
    assert not rule.head_allowed("other", "develop", same_repo=True)
    main, develop = rule.base("main"), rule.base("develop")
    assert main is not None
    assert main.merge == "human"
    assert develop is not None
    assert develop.reviews == "a38"
    assert rule.checks_for("staging") == ("A38 / report (staging)",)
    # on since the hub-only merge of 2026-12-18; the gate releases only where `a38.guard_removed` names the repository
    # (`approval_gate.judge`), so a guard that still approves never gets a second approver
    assert rule.release_held_runs is True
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


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (["schema"], "approval-policy/v2", "schema must be"),
        (["extra"], 1, "unknown keys"),
        (["check_name"], DELETE, "misses keys"),
        (["check_name"], "bad\nname", "check_name"),
        (["check_name"], "gate ({base})", "check_name"),
        (["check_app_id"], DELETE, "misses keys"),
        (["check_app_id"], 0, "check_app_id"),
        (["check_app_id"], -1, "check_app_id"),
        (["check_app_id"], "6080269", "check_app_id"),
        (["check_app_id"], True, "check_app_id"),
        (["check_app_id"], 6080269.0, "check_app_id"),
        (["environments", "dev"], "yes", "environments.dev"),
        (["environments", "qa"], True, "unknown keys"),
        (["repositories"], "DFXswiss/*", "repositories"),
        (["repositories"], ["DFXswiss/*", "DFXswiss/*"], "twice"),
        (["repositories"], ["not a repo"], "out of form"),
        (["required_checks"], ["bad\ncheck"], "out of form"),
        (["a38"], DELETE, "misses keys"),
        (["a38", "inline"], "DFXswiss/*", "a38.inline"),
        (["a38", "guard_removed"], ["DFXswiss/other"], "left unjudged"),
        (["a38", "accounts"], [], "a38.accounts"),
        (["a38", "accounts"], ["not a login!"], "out of form"),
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


def test_the_a38_switch_over_goes_repository_by_repository_and_never_leaves_one_unjudged() -> None:
    # shipped: this repository and the six whose guard the owner retired on 2026-12-18 are in phase 3 (ADR-871
    # section 7): the gate judges A38 alone, no guard status required; any other repository keeps its guard
    for repo in ("agent", "app", "backend", "front-api", "wallet-api", "packages", "docs"):
        assert policy.load().a38_for(f"DFXswiss/{repo}") == (True, True)
    assert policy.load().a38_for("DFXswiss/other") == (False, False)
    accounts = ["github-actions[bot]"]
    data = change(
        ["a38"], {"inline": ["DFXswiss/app", "DFXswiss/agent"], "guard_removed": ["DFXswiss/app"], "accounts": accounts}
    )
    found = policy.parse(data)
    assert found.a38_for("dfxswiss/APP") == (True, True)
    assert found.a38_for("DFXswiss/agent") == (True, False)
    assert found.a38_for("DFXswiss/front-api") == (False, False)
    assert found.a38_accounts == frozenset(accounts)
    assert policy.load().a38_accounts == frozenset({"github-actions[bot]", "dfxswiss-pr-guard[bot]"})


def test_the_policy_must_be_an_object() -> None:
    with pytest.raises(policy.PolicyInvalid, match="policy must be an object"):
        policy.parse([])


FABLE = "claude-fable-5-2"


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"review2_model": 5}, "must be a model number"),
        ({"review2_model": "Claude Fable 5.2"}, "must be a model number"),
        ({"review2_model": FABLE, "reviews": "none"}, "needs the reviews a38"),
        ({"model": FABLE}, "unknown keys: model"),
    ],
)
def test_the_review_2_model_of_a_base_is_a_model_number_of_a_base_with_a38_reviews(
    entry: dict[str, Any], message: str
) -> None:
    """ADR-1153: a base may name the model Review 2 must run with, only beside the reviews `a38`."""
    data = shipped()
    data["bases"]["develop"] = {"heads": "feature", "reviews": "a38", "merge": "agent", **entry}
    with pytest.raises(policy.PolicyInvalid, match=message):
        policy.parse(data)
    data["bases"]["develop"] = {"heads": "feature", "reviews": "a38", "merge": "agent"}
    assert policy.parse(data).rule.base("develop") == policy.BaseRule(None, "a38", "agent", None)


def test_the_policy_is_read_from_the_path_at_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`load` reads `PATH` as it is when it is called, so the review rule's tests serve their own policy."""
    data = shipped()
    data["repositories"] = ["octo-org/*"]
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(policy, "PATH", path)
    assert policy.load().serves("octo-org/hello")


CENTRAL = replace(
    policy.load().rule,
    release_held_runs=True,
    never_release=frozenset({".github/workflows/test.yml"}),
    waiver_accounts=frozenset({42, 43}),
)


def test_an_override_narrows_and_keeps_the_rest() -> None:
    assert policy.override(CENTRAL, {"schema": policy.SCHEMA}) == CENTRAL
    narrowed = policy.override(
        CENTRAL,
        {
            "schema": policy.SCHEMA,
            "bases": {
                "develop": {"heads": ["feature-a"], "reviews": "a38", "merge": "human", "review2_model": FABLE},
                "staging": {"heads": ["develop"], "reviews": "a38", "merge": "agent", "review2_model": "model-b"},
            },
            "required_checks": ["A38 / report ({base})", "build"],
            "release_held_runs": {
                "enabled": False,
                "never": [".github/workflows/test.yml", ".github/workflows/e2e.yml"],
            },
            "review2_waiver": {"prefix": "Ohne Review 2:", "accounts": [42]},
        },
    )
    assert set(narrowed.bases) == {"develop", "staging"}
    # the central model stays; a base the center names none for may name one (narrower)
    assert (narrowed.bases["develop"].review2_model, narrowed.bases["staging"].review2_model) == (FABLE, "model-b")
    assert narrowed.head_allowed("develop", "feature-a", same_repo=True)
    assert not narrowed.head_allowed("develop", "feature-b", same_repo=True)
    assert narrowed.checks_for("develop") == ("A38 / report (develop)", "build")
    assert narrowed.release_held_runs is False
    assert narrowed.never_release == frozenset({".github/workflows/test.yml", ".github/workflows/e2e.yml"})
    assert (narrowed.waiver_prefix, narrowed.waiver_accounts) == ("ohne review 2:", frozenset({42}))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "misses keys: schema"),
        ({"schema": "approval-policy/v0"}, "override schema"),
        ({"environments": {}}, "unknown keys"),
        ({"bases": []}, "non-empty"),
        ({"bases": {"hotfix": {"heads": "feature", "reviews": "a38", "merge": "agent"}}}, "adds the base hotfix"),
        ({"bases": {"staging": {"heads": "feature", "reviews": "none", "merge": "agent"}}}, "widens the heads"),
        ({"bases": {"staging": {"heads": ["develop", "x"], "reviews": "none", "merge": "agent"}}}, "widens the heads"),
        ({"bases": {"develop": {"heads": "feature", "reviews": "none", "merge": "agent"}}}, "drops the reviews"),
        ({"bases": {"develop": {"heads": ["staging"], "reviews": "a38", "merge": "agent"}}}, "lets a base branch"),
        ({"bases": {"main": {"heads": ["staging"], "reviews": "none", "merge": "agent"}}}, "gives the merge"),
        (
            {"bases": {"develop": {"heads": "feature", "reviews": "a38", "merge": "agent"}}},
            "changes the Review 2 model",
        ),
        (
            {"bases": {"develop": {"heads": "feature", "reviews": "a38", "merge": "agent", "review2_model": "other"}}},
            "changes the Review 2 model",
        ),
        ({"required_checks": []}, "drops a required check"),
        ({"release_held_runs": {"enabled": True, "never": []}}, "widens the release"),
        ({"review2_waiver": {"prefix": "skip:", "accounts": []}}, "widens the Review 2 waiver"),
        ({"review2_waiver": {"prefix": "ohne review 2:", "accounts": [44]}}, "widens the Review 2 waiver"),
    ],
)
def test_an_override_out_of_form_or_wider_fails_closed(data: dict[str, Any], message: str) -> None:
    body = data if "schema" in data or not data else {"schema": policy.SCHEMA, **data}
    with pytest.raises(policy.PolicyInvalid, match=message):
        policy.override(CENTRAL, body)


def test_an_override_that_leaves_out_bases_keeps_them_no_feature_heads() -> None:
    feature = {"heads": "feature", "reviews": "a38", "merge": "agent", "review2_model": FABLE}
    only = policy.override(CENTRAL, {"schema": policy.SCHEMA, "bases": {"develop": feature}})
    assert set(only.bases) == {"develop"}
    assert not only.head_allowed("develop", "main", same_repo=True)
    assert not only.head_allowed("develop", "staging", same_repo=True)
    assert only.head_allowed("develop", "feature-a", same_repo=True)


def test_an_override_never_switches_on_a_release_the_center_keeps_off() -> None:
    off = replace(CENTRAL, release_held_runs=False, never_release=frozenset())
    with pytest.raises(policy.PolicyInvalid, match="widens the release"):
        policy.override(off, {"schema": policy.SCHEMA, "release_held_runs": {"enabled": True, "never": []}})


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
