"""When the hub merges, in the agent tool (ADR-1153, amendment of 2026-12-26): `repo merge-rule list` prints the
organization's rules per repository and base with the repositories one may name, `repo merge-rule set` saves one whole
rule - `develop` and everybody's pull requests unless named -, the hub's refusals pass through; against the hub double.
An answer outside the API shape is refused."""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import Tool
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import default_wg
from .test_attention import org_of

AGENT, APP = "example-org/agent", "example-org/app"


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    """The account's organization, whose hub lists two core repositories."""
    repos(hub).listed = [AGENT, APP]
    return str(org_of(hub, default_wg(hub, account)))


def test_a_rule_is_set_and_listed(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run("repo", "merge-rule", "list", "--org", org)
    assert (code, shown) == (0, {"ok": True, "rules": [], "repos": [AGENT, APP]})
    save = ("repo", "merge-rule", "set", "--org", org)
    code, shown = tool.run(*save, "--repo", AGENT, "--merge-after", "review1")
    assert code == 0, shown
    code, shown = tool.run(*save, "--repo", APP, "--base", "next", "--merge-after", "review1", "--pulls", "admins")
    assert code == 0, shown
    puts = [request for request in hub.requests if request.method == "PUT" and request.path.endswith("/merge-rules")]
    sent = [json.loads(request.raw) for request in puts]
    assert sent == [
        {"repo": AGENT, "base": "develop", "merge_after": "review1", "pulls": "all"},
        {"repo": APP, "base": "next", "merge_after": "review1", "pulls": "admins"},
    ]
    code, listed = tool.run("repo", "merge-rule", "list", "--org", org)
    assert (code, [(rule["repo"], rule["base"], rule["pulls"]) for rule in listed["rules"]]) == (
        0,
        [(AGENT, "develop", "all"), (APP, "next", "admins")],
    )


def test_the_repair_of_an_ignored_test_run_is_sent_only_when_it_is_named(tool: Tool, hub: HubFake, org: str) -> None:
    save = ("repo", "merge-rule", "set", "--org", org, "--repo", AGENT, "--merge-after", "both")
    for options, stored in ((("--repair-ignores", "on"), True), ((), True), (("--repair-ignores", "off"), False)):
        code, shown = tool.run(*save, *options)
        assert (code, [rule["repair_ignores"] for rule in shown["rules"]]) == (0, [stored])
    sent = [json.loads(request.raw).get("repair_ignores") for request in hub.requests if request.method == "PUT"]
    assert sent == [True, None, False]


def test_the_release_gate_of_main_is_set(tool: Tool, hub: HubFake, org: str) -> None:
    save = ("repo", "merge-rule", "set", "--org", org, "--repo", APP, "--merge-after", "release_gate")
    code, shown = tool.run(*save, "--base", "main")
    assert code == 0, shown
    assert [(rule["base"], rule["merge_after"], rule["pulls"]) for rule in shown["rules"]] == [
        ("main", "release_gate", "all")
    ]
    code, shown = tool.run(*save)  # `develop`
    assert (code != 0, shown["error"]) == (True, "hub_refused")


def test_the_default_is_stored_only_in_place_of_a_rule(tool: Tool, hub: HubFake, org: str) -> None:
    """Both reviews for everybody hold without a rule, so a first save of them stores none; after another value they
    are the stored form of the default."""
    save = ("repo", "merge-rule", "set", "--org", org, "--repo", AGENT, "--merge-after")
    for value, stored in (("both", []), ("review1", ["review1"]), ("both", ["both"])):
        code, shown = tool.run(*save, value)
        assert (code, [rule["merge_after"] for rule in shown["rules"]]) == (0, stored)


@pytest.mark.parametrize(
    "changed",
    [
        {"--base": "main"},
        {"--base": "staging"},
        {"--repo": "example-org/no"},
        {"--merge-after": "both", "--pulls": "admins"},
        {"--base": "main", "--merge-after": "release_gate", "--repair-ignores": "on"},
    ],
)
def test_a_refusal_of_the_hub_is_shown(tool: Tool, hub: HubFake, org: str, changed: dict[str, str]) -> None:
    named = {"--repo": AGENT, "--merge-after": "review1", **changed}
    code, shown = tool.run(
        "repo", "merge-rule", "set", "--org", org, *(word for pair in named.items() for word in pair)
    )
    assert code != 0
    assert shown["error"] == "hub_refused"
    assert repos(hub).rules == []


@pytest.mark.parametrize("rules", ["x", [1]])
def test_an_answer_outside_the_contract_is_refused(tool: Tool, hub: HubFake, org: str, rules: Any) -> None:
    repos(hub).rules = rules
    code, shown = tool.run("repo", "merge-rule", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
