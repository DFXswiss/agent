"""The merge owners in the agent tool (ADR-695, addendum of 2026-12-28): `repo merge-owner list` prints the persons
whose finished pull requests the hub merges at once, `repo merge-owner set` names one or ends it; the hub's refusals
pass through, a person that is no UUIDv7 is refused before anything is sent; against the hub double. An answer outside
the API shape is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import Tool
from .fakes.repo_overview import OWNERS_MAX, repos
from .hubfake import HubFake, User
from .seeding import default_wg, reader
from .test_attention import org_of

PERSON = "01a2bd00-0000-7000-8000-000000000001"
OTHER = "01a2bd00-0000-7000-8000-000000000002"


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    """The account's organization, whose hub takes `PERSON` as an admin."""
    found = str(org_of(hub, default_wg(hub, account)))
    repos(hub).admins[found] = [PERSON]
    return found


def puts(hub: HubFake) -> list[Any]:
    sent = [request for request in hub.requests if request.method == "PUT" and request.path.endswith("/merge-owners")]
    return [json.loads(request.raw) for request in sent]


def test_an_owner_is_named_listed_and_ended(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run("repo", "merge-owner", "list", "--org", org)
    assert (code, shown) == (0, {"ok": True, "owners": [], "total": 0})
    save = ("repo", "merge-owner", "set", "--org", org, "--person", PERSON, "--merges")
    code, shown = tool.run(*save, "on")
    assert (code, [(row["person_id"], row["merges"], row["counts"]) for row in shown["owners"]]) == (
        0,
        [(PERSON, True, True)],
    )
    code, shown = tool.run(*save, "off")
    assert (code, shown["owners"][0]["merges"], shown["total"]) == (0, False, 1)
    assert puts(hub) == [{"person_id": PERSON, "merges": True}, {"person_id": PERSON, "merges": False}]
    code, listed = tool.run("repo", "merge-owner", "list", "--org", org)
    assert (code, listed["owners"][0]["merges"]) == (0, False)


def test_a_person_that_is_no_uuid7_is_refused_before_anything_is_sent(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run("repo", "merge-owner", "set", "--org", org, "--person", "someone", "--merges", "on")
    assert (code != 0, shown["error"]) == (True, "invalid_argument")
    assert puts(hub) == []


def test_a_refusal_of_the_hub_is_shown(tool: Tool, hub: HubFake, org: str) -> None:
    code, shown = tool.run("repo", "merge-owner", "set", "--org", org, "--person", OTHER, "--merges", "on")
    assert (code != 0, shown["error"]) == (True, "hub_refused")
    assert repos(hub).owners == {}


def test_an_ordinary_member_reads_the_owners_and_changes_none(
    tool: Tool, hub: HubFake, org: str, tmp_path: Path
) -> None:
    member, _bob, team, _wg = reader(tool, hub, tmp_path)
    repos(hub).admins[team] = [PERSON]
    save = ("repo", "merge-owner", "set", "--org", team, "--person", PERSON, "--merges")
    code, shown = tool.run(*save, "on")
    assert code == 0, shown
    code, shown = member.run(*save, "off")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
    code, shown = member.run("repo", "merge-owner", "list", "--org", team)
    assert (code, [row["merges"] for row in shown["owners"]]) == (0, [True])


def test_the_double_answers_as_the_hubs_statement(tool: Tool, hub: HubFake, org: str) -> None:
    """The double agrees with the hub (`agent_hub.automerge.owners._LIST` and `put`; Review 2 of #3829, to-do 27): the
    current persons first and the newest save before older ones, a row counts only while its person is an admin, asked
    at the answer, and a new person past `OWNERS_MAX` is refused. Red before: rows came in the order of their saves,
    `counts` kept the value of the save, and no bound held."""
    repos(hub).admins[org] = [PERSON, OTHER]
    save = ("repo", "merge-owner", "set", "--org", org, "--merges")
    for person in (PERSON, OTHER):
        assert tool.run(*save, "on", "--person", person)[0] == 0
    code, shown = tool.run("repo", "merge-owner", "list", "--org", org)
    assert (code, [row["person_id"] for row in shown["owners"]]) == (0, [OTHER, PERSON])  # the newest save first
    assert tool.run(*save, "off", "--person", OTHER)[0] == 0
    repos(hub).admins[org] = [OTHER]  # PERSON is no admin any longer
    code, shown = tool.run("repo", "merge-owner", "list", "--org", org)
    rows = [(row["person_id"], row["merges"], row["counts"]) for row in shown["owners"]]
    assert (code, rows) == (0, [(PERSON, True, False), (OTHER, False, False)])  # the current one first
    full = [{**shown["owners"][0], "person_id": f"01a2bd00-0000-7000-8000-{n:012d}"} for n in range(100, 200)]
    repos(hub).owners[org] = full
    repos(hub).admins[org] = [PERSON]
    code, refused = tool.run(*save, "on", "--person", PERSON)
    assert (code != 0, refused["error"], len(repos(hub).owners[org])) == (True, "hub_refused", OWNERS_MAX)


def test_each_organization_has_its_own_owners(tool: Tool, hub: HubFake, org: str, tmp_path: Path) -> None:
    """The double keeps rows, admins and the bound per organization, as the hub's table does (Review 2 of #5035, to-do
    27; the hub's own route: `test_the_route_orders_counts_and_bounds_the_owners_of_its_organization`). Red before: one
    organization showed the persons of the other, took its admins, and its rows filled the other's bound."""
    _member, _bob, team, _wg = reader(tool, hub, tmp_path)
    row = {"merges": True, "counts": True, "set_by": None, "set_at": "2026-12-28T12:00:00.000Z"}
    repos(hub).owners[team] = [{**row, "person_id": f"01a2bd00-0000-7000-8000-{n:012d}"} for n in range(100, 200)]
    repos(hub).admins[team] = [OTHER]
    save = ("repo", "merge-owner", "set", "--merges", "on", "--org", org, "--person")
    code, shown = tool.run(*save, PERSON)
    assert (code, [item["person_id"] for item in shown["owners"]]) == (0, [PERSON])
    code, refused = tool.run(*save, OTHER)  # an admin of the other organization alone
    assert (code != 0, refused["error"]) == (True, "hub_refused")
    code, listed = tool.run("repo", "merge-owner", "list", "--org", team)
    assert (code, listed["total"], PERSON in {item["person_id"] for item in listed["owners"]}) == (0, OWNERS_MAX, False)


@pytest.mark.parametrize("owners", ["x", [1]])
def test_an_answer_outside_the_contract_is_refused(tool: Tool, hub: HubFake, org: str, owners: Any) -> None:
    repos(hub).owners[org] = owners
    code, shown = tool.run("repo", "merge-owner", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
