"""The measuring runs in the agent tool (`agent_platform.measuring`, ADR-2852): start for one repository or all, the
pages of the list and the stop, against routes of the hub double that answer what the test gives them."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import Tool
from .hubfake import HubFake, Request, User
from .seeding import default_wg
from .test_attention import org_of

RUN = "01a2742e-0000-7000-8000-0000000000a1"
STARTED = {"repo": "invented-org/core", "alias": None, "id": RUN, "joined": True, "reason": None}
ROUTE = r"/v1/orgs/(?P<org>[0-9a-f-]+)/measuring-runs"


def answer(hub: HubFake, method: str, path: str, body: Any) -> list[tuple[Any, dict[str, str]]]:
    """Answers `body` on the route and keeps what was asked: the request's body and query."""
    asked: list[tuple[Any, dict[str, str]]] = []

    def route(request: Request, sent: Any, **_path: str) -> tuple[int, Any]:
        asked.append((sent, dict(request.query)))
        return 200, body

    hub.add_route(method, path, route)
    return asked


@pytest.fixture
def org(hub: HubFake, account: User) -> str:
    return org_of(hub, default_wg(hub, account))


def test_start_names_one_repository_or_all(tool: Tool, hub: HubFake, org: str) -> None:
    asked = answer(hub, "POST", ROUTE, {"runs": [STARTED]})
    for argv in ((), ("--repo", "Invented-Org/Core"), ("--repo", "back")):
        code, shown = tool.run("measure", "start", "--org", org, *argv)
        assert (code, shown["runs"]) == (0, [STARTED])
    assert [body for body, _query in asked] == [{"repo": None}, {"repo": "Invented-Org/Core"}, {"repo": "back"}]
    code, shown = tool.run("measure", "start", "--org", org, "--repo", "no repo")
    assert (code != 0, shown["error"], shown["argument"]) == (True, "invalid_argument", "repo")
    assert len(asked) == 3


def test_list_reads_a_page(tool: Tool, hub: HubFake, org: str) -> None:
    page = {"runs": [{"id": RUN, "state": "measuring"}], "next_before": RUN, "repositories": []}
    asked = answer(hub, "GET", ROUTE, page)
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, {name: shown[name] for name in page}) == (0, page)
    assert tool.run("measure", "list", "--org", org, "--before", RUN)[0] == 0
    assert [query for _body, query in asked] == [{}, {"before": RUN}]
    assert tool.run("measure", "list", "--org", org, "--before", "yesterday")[1]["argument"] == "before"


def test_stop_names_the_run(tool: Tool, hub: HubFake, org: str) -> None:
    asked = answer(hub, "POST", ROUTE + r"/(?P<run>[0-9a-f-]+)/stop", {"id": RUN, "stopped": True})
    code, shown = tool.run("measure", "stop", "--org", org, RUN)
    assert (code, shown["id"], shown["stopped"]) == (0, RUN, True)
    assert tool.run("measure", "stop", "--org", org, "core")[1]["argument"] == "run"
    assert len(asked) == 1


@pytest.mark.parametrize(
    "body", [{"runs": "none", "repositories": []}, {"runs": [1], "repositories": []}, {"runs": []}]
)
def test_an_answer_out_of_form_is_refused(tool: Tool, hub: HubFake, org: str, body: Any) -> None:
    answer(hub, "GET", ROUTE, body)
    code, shown = tool.run("measure", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
