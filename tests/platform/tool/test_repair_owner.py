"""The owner of the repair tasks in the agent tool (ADR-4983): `repo repair-owner set` names the caller with a workgroup
or takes the setting back with `--none`; the hub's refusals pass through; against the hub double."""

from __future__ import annotations

from pathlib import Path

import pytest

from .conftest import Tool
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import default_wg, reader
from .test_attention import org_of

SET = ("repo", "repair-owner", "set", "--org")
REPO = "invented-org/core"


@pytest.fixture
def wg(hub: HubFake, account: User) -> str:
    repos(hub).listed = [REPO]
    return str(default_wg(hub, account))


def test_an_admin_names_themself_and_takes_it_back(tool: Tool, hub: HubFake, account: User, wg: str) -> None:
    org = str(org_of(hub, wg))
    code, shown = tool.run(*SET, org, "--repo", REPO, "--wg", wg)
    assert (code, shown) == (0, {"ok": True, "repo": REPO, "owner_id": account.id, "wg_id": wg})
    code, shown = tool.run(*SET, org, "--repo", REPO, "--none")
    assert (code, shown) == (0, {"ok": True, "repo": REPO, "owner_id": None, "wg_id": None})
    assert len(repos(hub).repair_owners) == 2


@pytest.mark.parametrize("options", [(), ("--wg", "no-id"), ("--none", "--wg", "own")])
def test_exactly_one_of_the_two_is_said(tool: Tool, hub: HubFake, wg: str, options: tuple[str, ...]) -> None:
    given = [wg if option == "own" else option for option in options]
    code, shown = tool.run(*SET, str(org_of(hub, wg)), "--repo", REPO, *given)
    assert (code != 0, shown["error"], shown["argument"]) == (True, "invalid_argument", "wg")
    assert repos(hub).repair_owners == []


def test_the_refusals_of_the_hub_pass_through(tool: Tool, hub: HubFake, wg: str, tmp_path: Path) -> None:
    code, shown = tool.run(*SET, str(org_of(hub, wg)), "--repo", "invented-org/other", "--none")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "not_found", 404)
    member, _bob, team, _wg = reader(tool, hub, tmp_path)
    code, shown = member.run(*SET, team, "--repo", REPO, "--none")
    assert (code != 0, shown["hub_error"], shown["status"]) == (True, "forbidden", 403)
