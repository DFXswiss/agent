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
    stands = {"since": "2026-12-31T01:00:00.000Z", "at": "2026-12-31T03:15:00.000Z", "reason": "not_placed"}
    failed = {"since": "2026-12-31T03:16:00.000Z", "reason": "check_violation"}
    run = {"id": RUN, "state": "measuring", "stands": stands, "stands_failed": failed}
    page = {"runs": [run], "next_before": RUN, "repositories": []}
    asked = answer(hub, "GET", ROUTE, page)
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, {name: shown[name] for name in page}) == (0, page)
    assert tool.run("measure", "list", "--org", org, "--before", RUN)[0] == 0
    assert [query for _body, query in asked] == [{}, {"before": RUN}]
    assert tool.run("measure", "list", "--org", org, "--before", "yesterday")[1]["argument"] == "before"


def test_list_shows_the_nights_without_a_run(tool: Tool, hub: HubFake, org: str) -> None:
    night = {"id": RUN, "repo": "invented-org/core", "alias": None, "night": "2027-01-14", "reason": "no_pass"}
    page = {"runs": [], "next_before": None, "nights": [night], "next_nights_before": RUN, "repositories": []}
    asked = answer(hub, "GET", ROUTE, page)
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, shown["nights"], shown["next_nights_before"]) == (0, [night], RUN)
    assert tool.run("measure", "list", "--org", org, "--nights-before", RUN)[0] == 0
    assert tool.run("measure", "list", "--org", org, "--nights-before", RUN, "--nights-sort", "oldest")[0] == 0
    ordered = {"nights_before": RUN, "nights_sort": "oldest"}
    assert [query for _body, query in asked] == [{}, {"nights_before": RUN}, ordered]
    assert tool.run("measure", "list", "--org", org, "--nights-before", "x")[1]["argument"] == "nights_before"


def test_list_shows_the_rows_that_need_a_person(tool: Tool, hub: HubFake, org: str) -> None:
    row = {"repo": "invented-org/core", "alias": None, "list": "test-results", "due_at": "2027-01-14T00:20:48.000Z"}
    left = {**row, "entry": "repository/contracts", "tries": 3, "reason": "no_room", "number": None}
    to_merge = {**row, "entry": "repository/rules", "tries": 0, "reason": "to_merge", "number": 42}
    waits = {**row, "entry": "hub/audit", "tries": 1, "reason": "not_placed", "number": None}
    given_up = {"total": 3, "rows": [left, to_merge, waits]}
    page: dict[str, Any] = {"runs": [], "next_before": None, "repositories": []}
    asked = answer(hub, "GET", ROUTE, {**page, "given_up": given_up, "next_given_from": 10})
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, shown["given_up"], shown["next_given_from"]) == (0, given_up, 10)
    assert tool.run("measure", "list", "--org", org, "--given-from", "10")[0] == 0
    assert [query for _body, query in asked] == [{}, {"given_from": "10"}]
    for place in ("0", "1000000"):
        assert tool.run("measure", "list", "--org", org, "--given-from", place)[1]["argument"] == "given-from"
    assert len(asked) == 2


def test_list_names_no_row_given_up_of_a_hub_from_before_them(tool: Tool, hub: HubFake, org: str) -> None:
    answer(hub, "GET", ROUTE, {"runs": [], "next_before": None, "repositories": []})
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, shown["given_up"]) == (0, {"total": 0, "rows": []})


@pytest.mark.parametrize(
    ("page", "said"),
    [
        ({"repositories": [{"repo": None, "alias": "back"}], "setting": None}, True),
        ({"repositories": [{"repo": None, "alias": "back"}], "setting": {"task_id": RUN, "free_percent": 30}}, False),
        ({"repositories": [], "setting": None}, False),
    ],
)
def test_list_says_that_an_organization_without_a_setting_gets_no_run(
    tool: Tool, hub: HubFake, org: str, page: dict[str, Any], said: bool
) -> None:
    answer(hub, "GET", ROUTE, {"runs": [], "next_before": None, **page})
    code, shown = tool.run("measure", "list", "--org", org)
    assert (code, shown["nights"]) == (0, [])  # a hub from before the nights
    assert ("note" in shown) is said
    assert not said or "measure setting" in shown["note"]


def test_stop_names_the_run(tool: Tool, hub: HubFake, org: str) -> None:
    asked = answer(hub, "POST", ROUTE + r"/(?P<run>[0-9a-f-]+)/stop", {"id": RUN, "stopped": True})
    code, shown = tool.run("measure", "stop", "--org", org, RUN)
    assert (code, shown["id"], shown["stopped"]) == (0, RUN, True)
    assert tool.run("measure", "stop", "--org", org, "core")[1]["argument"] == "run"
    assert len(asked) == 1


def test_setting_names_the_task_and_the_free_share(tool: Tool, hub: HubFake, org: str) -> None:
    kept = {"task_id": RUN, "free_percent": 30}
    asked = answer(hub, "PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/measuring-setting", kept)
    code, shown = tool.run("measure", "setting", "--org", org, "--task", RUN)
    assert (code, {name: shown[name] for name in kept}) == (0, kept)
    assert tool.run("measure", "setting", "--org", org, "--task", RUN, "--free", "0")[0] == 0
    # the free share the hub keeps is not known here, so one that is not named is not sent
    assert [body for body, _query in asked] == [{"task_id": RUN}, {"task_id": RUN, "free_percent": 0}]
    assert tool.run("measure", "setting", "--org", org, "--task", "mine")[1]["argument"] == "task"
    assert tool.run("measure", "setting", "--org", org, "--task", RUN, "--free", "91")[1]["argument"] == "free"
    assert len(asked) == 2


def test_setting_names_the_bounds_that_were_given(tool: Tool, hub: HubFake, org: str) -> None:
    bounds = {"device_vms": 1, "device_cores": 2, "total_vms": 4, "total_cores": 16, "renew_hours": 24}
    kept = {"task_id": RUN, "free_percent": 30, **bounds}
    asked = answer(hub, "PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/measuring-setting", kept)
    base = ("measure", "setting", "--org", org, "--task", RUN)
    options = [(f"--{name.replace('_', '-')}", str(value)) for name, value in bounds.items()]
    code, shown = tool.run(*base, *(part for option in options for part in option))
    assert (code, {name: shown[name] for name in kept}) == (0, kept)
    assert tool.run(*base, "--total-cores", "64")[0] == 0
    assert [body for body, _query in asked] == [{"task_id": RUN, **bounds}, {"task_id": RUN, "total_cores": 64}]
    refused = {"device-vms": (0, 5), "device-cores": (0, 7), "total-vms": (0, 33), "total-cores": (15, 65)}
    refused["renew-hours"] = (3, 49)
    for option, values in refused.items():
        for value in values:
            assert tool.run(*base, f"--{option}", str(value))[1]["argument"] == option
    assert len(asked) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"runs": "none", "repositories": []},
        {"runs": [1], "repositories": []},
        {"runs": []},
        {"runs": [], "repositories": [], "nights": 1},
    ],
)
def test_an_answer_out_of_form_is_refused(tool: Tool, hub: HubFake, org: str, body: Any) -> None:
    answer(hub, "GET", ROUTE, body)
    code, shown = tool.run("measure", "list", "--org", org)
    assert code != 0
    assert shown["reason"] == "response_invalid"
