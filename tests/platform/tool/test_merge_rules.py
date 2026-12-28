"""When the hub merges, in the agent tool (ADR-1153, amendment of 2026-12-26): `repo merge-rule list` prints the
organization's rules per repository and base with the repositories one may name, `repo merge-rule set` saves one whole
rule - `develop` and everybody's pull requests unless named -, the hub's refusals pass through; against the hub double.
An answer outside the API shape is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import Tool
from .fakes.repo_overview import RULES_MAX, repos
from .hubfake import HubFake, User
from .seeding import default_wg, reader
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


def test_the_judged_database_change_notice_is_sent_only_when_it_is_named(tool: Tool, hub: HubFake, org: str) -> None:
    """ADR-3826, amendment of 2026-12-28: like `--repair-ignores`, a save without the option keeps the stored value."""
    save = ("repo", "merge-rule", "set", "--org", org, "--repo", AGENT, "--merge-after", "both")
    for options, stored in ((("--database-notice", "on"), True), ((), True), (("--database-notice", "off"), False)):
        code, shown = tool.run(*save, *options)
        assert (code, [rule["database_notice"] for rule in shown["rules"]]) == (0, [stored])
    sent = [json.loads(request.raw).get("database_notice") for request in hub.requests if request.method == "PUT"]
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


def test_the_rules_are_listed_by_repository_and_base(tool: Tool, hub: HubFake, org: str) -> None:
    for repo, base in ((APP, "develop"), (AGENT, "next"), (AGENT, "develop")):
        code, shown = tool.run(
            "repo", "merge-rule", "set", "--org", org, "--repo", repo, "--base", base, "--merge-after", "review1"
        )
        assert code == 0, shown
    code, shown = tool.run("repo", "merge-rule", "list", "--org", org)
    assert (code, [(rule["repo"], rule["base"]) for rule in shown["rules"]]) == (
        0,
        [(AGENT, "develop"), (AGENT, "next"), (APP, "develop")],
    )


def test_an_ordinary_member_reads_the_rules_and_changes_none(
    tool: Tool, hub: HubFake, org: str, tmp_path: Path
) -> None:
    member, _bob, team, _wg = reader(tool, hub, tmp_path)
    save = ("repo", "merge-rule", "set", "--org", team, "--repo", AGENT, "--merge-after")
    code, shown = tool.run(*save, "review1")
    assert code == 0, shown
    stored = [dict(rule) for rule in repos(hub).rules]
    code, shown = member.run(*save, "both")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
    assert repos(hub).rules == stored
    code, shown = member.run("repo", "merge-rule", "list", "--org", team)
    assert (code, [rule["merge_after"] for rule in shown["rules"]]) == (0, ["review1"])


def test_no_new_rule_beyond_the_limit(tool: Tool, hub: HubFake, org: str) -> None:
    row = {"repo": AGENT, "merge_after": "review1", "pulls": "all", "repair_ignores": False, "database_notice": False}
    row = {**row, "set_by": None, "set_at": "2026-12-26T12:00:00.000Z"}
    repos(hub).rules = [{**row, "base": f"base-{number:03d}"} for number in range(RULES_MAX)]
    save = ("repo", "merge-rule", "set", "--org", org, "--repo", AGENT)
    code, shown = tool.run(*save, "--merge-after", "review1")  # `develop`, a new rule
    assert (code != 0, shown["error"], repos(hub).refused) == (True, "hub_refused", [""])
    assert len(repos(hub).rules) == RULES_MAX
    code, shown = tool.run(*save, "--base", "base-000", "--merge-after", "both")  # a stored one still changes
    assert (code, shown["rules"][0]["merge_after"]) == (0, "both")


@pytest.mark.parametrize(
    ("changed", "pointer"),
    [
        ({"--base": "main"}, "/base"),
        ({"--base": "staging"}, "/base"),
        ({"--base": "Main"}, "/base"),
        ({"--base": "Staging"}, "/base"),
        ({"--repo": "example-org/no"}, "/repo"),
        ({"--merge-after": "both", "--pulls": "admins"}, "/pulls"),
        ({"--base": "main", "--merge-after": "release_gate", "--repair-ignores": "on"}, "/repair_ignores"),
        ({"--base": "main", "--merge-after": "release_gate", "--database-notice": "on"}, "/database_notice"),
    ],
)
def test_a_refusal_of_the_hub_is_shown(
    tool: Tool, hub: HubFake, org: str, changed: dict[str, str], pointer: str
) -> None:
    named = {"--repo": AGENT, "--merge-after": "review1", **changed}
    code, shown = tool.run(
        "repo", "merge-rule", "set", "--org", org, *(word for pair in named.items() for word in pair)
    )
    assert code != 0
    assert shown["error"] == "hub_refused"
    assert repos(hub).refused == [pointer]
    assert repos(hub).rules == []


@pytest.mark.parametrize("rules", ["x", [1]])
def test_an_answer_outside_the_contract_is_refused(tool: Tool, hub: HubFake, org: str, rules: Any) -> None:
    repos(hub).rules = rules
    code, shown = tool.run("repo", "merge-rule", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
