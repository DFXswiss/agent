"""The merge owners in the agent tool (ADR-695, addendum of 2026-12-28): `repo merge-owner list` prints the persons whose
finished pull requests the hub merges at once, `repo merge-owner set` names one or ends it; the hub's refusals pass
through, a person that is no UUIDv7 is refused before anything is sent; against the hub double. An answer outside the
API shape is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import Tool
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import default_wg, reader
from .test_attention import org_of

PERSON = "01a2bd00-0000-7000-8000-000000000001"
OTHER = "01a2bd00-0000-7000-8000-000000000002"


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    """The account's organization, whose hub takes `PERSON` as an admin."""
    repos(hub).admins = [PERSON]
    return str(org_of(hub, default_wg(hub, account)))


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
    assert repos(hub).owners == []


def test_an_ordinary_member_reads_the_owners_and_changes_none(tool: Tool, hub: HubFake, tmp_path: Path) -> None:
    member, _bob, team, _wg = reader(tool, hub, tmp_path)
    repos(hub).admins = [PERSON]
    save = ("repo", "merge-owner", "set", "--org", team, "--person", PERSON, "--merges")
    code, shown = tool.run(*save, "on")
    assert code == 0, shown
    code, shown = member.run(*save, "off")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
    code, shown = member.run("repo", "merge-owner", "list", "--org", team)
    assert (code, [row["merges"] for row in shown["owners"]]) == (0, [True])


@pytest.mark.parametrize("owners", ["x", [1]])
def test_an_answer_outside_the_contract_is_refused(tool: Tool, hub: HubFake, org: str, owners: Any) -> None:
    repos(hub).owners = owners
    code, shown = tool.run("repo", "merge-owner", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
