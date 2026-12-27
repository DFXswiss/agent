"""The unique name of an organization (ADR-2813): how a link gets it - from `GET /v1/me`, read at most once per account,
also for many rows, and never a reason for a command to fail or to wait (`Account.unique_name`) - and the command `org
unique-name` that shows, sets and removes it with every answer of the hub, `org list`, `org show` and `status`."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_platform import weblinks
from agent_platform.account import Account
from agent_platform.state import Home

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org, reader

ELSEWHERE = "0190f000-0000-7000-8000-000000000009"
TASK = "0190f000-0000-7000-8000-000000000002"


def opened(tool: Tool) -> Account:
    return Account.open(Home.from_env(tool.env))


def profile_reads(hub: HubFake) -> int:
    return len([request for request in hub.requests if request.path == "/v1/me"])


def named(hub: HubFake, org: str, *names: str) -> None:
    """The organization had these names, the last one is the present one."""
    assert hub.unique_names is not None
    hub.unique_names[org] = list(names)


def answering(status: int, body: dict[str, Any]) -> Callable[..., Any]:
    """A hook of the hub that answers every request alike."""
    return lambda _body, _request: (status, body)


# --- how a link gets the name ---


def test_many_links_read_the_profile_once(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    named(hub, org, "old", "acme")
    mine = opened(tool)
    before = profile_reads(hub)
    urls = {weblinks.task_url(mine, org, TASK) for _ in range(50)}
    assert urls == {f"{hub.origin}/o/acme/t/{TASK}"}
    # an organization the user is not in has no name, and asking for it reads nothing again
    assert weblinks.task_url(mine, ELSEWHERE, TASK) == f"{hub.origin}/o/{ELSEWHERE}/t/{TASK}"
    assert profile_reads(hub) == before + 1


def test_a_profile_the_command_read_anyway_gives_the_names(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    named(hub, org, "acme")
    mine = opened(tool)
    mine.me()
    before = profile_reads(hub)
    assert mine.unique_name(org) == "acme"
    assert profile_reads(hub) == before
    # a later read of the profile takes the names of its answer
    named(hub, org, "acme", "acme-labs")
    mine.me()
    assert mine.unique_name(org) == "acme-labs"


def test_a_changed_name_is_learnt_without_a_read(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    mine = opened(tool)
    mine.learn_unique_name(org, "too-early")  # nothing read yet: the first read answers the name itself
    assert mine.unique_name(org) is None
    before = profile_reads(hub)
    mine.learn_unique_name(org, "acme")
    assert mine.unique_name(org) == "acme"
    mine.learn_unique_name(org, None)
    assert mine.unique_name(org) is None
    assert profile_reads(hub) == before


@pytest.mark.parametrize(
    "answer",
    [
        lambda _body, _request: (503, {"error": "unavailable"}),
        lambda _body, _request: (429, {"error": "rate_limited"}, {"Retry-After": "30"}),
        lambda _body, _request: (200, {"user_id": ELSEWHERE, "orgs": []}),
    ],
    ids=["unavailable", "rate_limited", "another_user"],
)
def test_a_profile_that_cannot_be_read_leaves_the_id_in_the_link(
    tool: Tool, hub: HubFake, account: User, answer: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    org = private_org(hub, account)
    named(hub, org, "acme")
    mine = opened(tool)
    waited: list[float] = []
    monkeypatch.setattr("agent_platform.hub.time.sleep", waited.append)
    hub.hooks[("GET", "/v1/me")] = answer
    before = profile_reads(hub)
    for _ in range(3):
        assert weblinks.task_url(mine, org, TASK) == f"{hub.origin}/o/{org}/t/{TASK}"
    # asked once, not again for the next row, and never waited for
    assert (profile_reads(hub), waited) == (before + 1, [])


@pytest.mark.parametrize(
    "orgs",
    [None, "none", [None, "text", {}], [{"org_id": "ORG"}], [{"org_id": "ORG", "unique_name": 7}]],
    ids=["missing", "no_list", "no_entries", "older_hub", "no_text"],
)
def test_a_profile_without_a_usable_name_leaves_the_id(tool: Tool, hub: HubFake, account: User, orgs: Any) -> None:
    org = private_org(hub, account)
    listed = json.loads(json.dumps(orgs).replace("ORG", org))
    hub.hooks[("GET", "/v1/me")] = lambda body, request: (200, {**hub.r_me(request, body)[1], "orgs": listed})
    assert weblinks.task_url(opened(tool), org, TASK) == f"{hub.origin}/o/{org}/t/{TASK}"


def test_a_command_about_a_task_carries_the_name(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg = private_org(hub, account), default_wg(hub, account)
    task = new_task(tool, wg)
    named(hub, org, "acme")
    url = f"{hub.origin}/o/acme/t/{task}"
    assert tool.run("task", "show", "--task", task)[1]["task"]["url"] == url
    assert [row["url"] for row in tool.run("task", "list", "--wg", wg)[1]["tasks"]] == [url]
    created = tool.run("task", "create", "--wg", wg, "--text", "Another one")[1]
    assert created["url"] == f"{hub.origin}/o/acme/t/{created['task_id']}"
    # the link read before a write: a profile the hub does not answer never stops it, the link carries the ID
    hub.hooks[("GET", "/v1/me")] = answering(503, {"error": "unavailable"})
    assert weblinks.of_task(opened(tool), task) == {"url": f"{hub.origin}/o/{org}/t/{task}"}


# --- org unique-name ---


def test_the_name_is_shown_set_and_removed(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    by_id, by_name = f"{hub.origin}/o/{org}", f"{hub.origin}/o/acme"

    def state(name: str | None, former: list[str], address: str) -> dict[str, Any]:
        return {"ok": True, "org_id": org, "unique_name": name, "former_names": former, "address": address}

    assert tool.run("org", "unique-name", "--org", org) == (0, state(None, [], by_id))
    # the hub stores capitals in lower case; the answer is what it stored
    assert tool.run("org", "unique-name", "--org", org, "--set", "Acme") == (0, state("acme", [], by_name))
    assert tool.run("org", "unique-name", "--org", org) == (0, state("acme", [], by_name))
    assert tool.run("org", "unique-name", "--org", org, "--clear") == (0, state(None, ["acme"], by_id))
    assert tool.run("org", "unique-name", "--org", org) == (0, state(None, ["acme"], by_id))
    changes = [json.loads(request.raw) for request in hub.requests if request.path == f"/v1/orgs/{org}/unique-name"]
    assert changes == [{"unique_name": "Acme"}, {"unique_name": None}]


def test_org_list_org_show_and_status_name_it(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    named(hub, org, "old", "acme")
    listed = tool.run("org", "list")[1]["orgs"]
    shown = tool.run("org", "show", "--org", org)[1]
    status = tool.run("status")[1]["orgs"]
    for row in (listed[0], shown, status[0]):
        assert (row["org_id"], row["unique_name"], row["former_names"]) == (org, "acme", ["old"])


def test_a_hub_from_before_the_names(tool: Tool, hub: HubFake, account: User) -> None:
    hub.unique_names = None
    org = private_org(hub, account)
    code, shown = tool.run("org", "unique-name", "--org", org)
    assert (code, shown["unique_name"], shown["former_names"]) == (0, None, [])
    assert tool.run("org", "list")[1]["orgs"][0]["unique_name"] is None
    assert tool.run("org", "show", "--org", org)[1]["former_names"] == []
    for option in (("--set", "acme"), ("--clear",)):
        refused = tool.run("org", "unique-name", "--org", org, *option)[1]
        assert (refused["error"], refused["reason"], refused["org_id"]) == ("hub_refused", "hub_outdated", org)
    assert not [request for request in hub.requests if request.path.endswith("/unique-name")]  # nothing sent


def test_every_refusal_of_the_hub_has_its_words(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, org, _wg = reader(tool, hub, tmp_path)
    named(hub, private_org(hub, account), "taken", "")

    def refusal(who: Tool, *option: str) -> dict[str, Any]:
        code, document = who.run("org", "unique-name", "--org", org, *option)
        assert code != 0
        assert document["org_id"] == org
        assert "<org_id>" not in document["next"]
        return document

    malformed = refusal(tool, "--set", "a b")
    assert (malformed["error"], malformed["reason"]) == ("invalid_argument", "unique_name_invalid")
    assert refusal(tool, "--set", "")["reason"] == "unique_name_invalid"  # an empty name is no removal
    taken = refusal(tool, "--set", "taken")  # a former name stays with its organization
    assert (taken["error"], taken["reason"]) == ("hub_refused", "name_taken")
    named(hub, org, *(f"name-{number}" for number in range(20)))
    limit = refusal(tool, "--set", "one-more")
    assert (limit["error"], limit["reason"]) == ("hub_refused", "names_limit")
    assert tool.run("org", "unique-name", "--org", org, "--set", "name-3")[1]["unique_name"] == "name-3"
    assert refusal(other, "--set", "mine")["error"] == "not_admin"
    assert other.run("org", "unique-name", "--org", org)[1]["unique_name"] == "name-3"  # a member reads it


def test_other_refusals_and_answers_out_of_form(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    assert tool.run("org", "unique-name", "--org", "acme")[1]["error"] == "invalid_argument"
    unknown = tool.run("org", "unique-name", "--org", ELSEWHERE)[1]
    assert (unknown["error"], unknown["org_id"]) == ("not_found", ELSEWHERE)
    assert tool.run("org", "unique-name", "--org", org, "--set", "acme", "--clear")[1]["error"] == "invalid_argument"
    path = ("PUT", f"/v1/orgs/{org}/unique-name")
    refusals: list[tuple[int, dict[str, Any]]] = [
        (503, {"error": "unavailable"}),
        (409, {"error": "conflict", "detail": {"reason": "something_new"}}),
        (400, {"error": "params_invalid", "detail": {"pointers": ["/other"]}}),
        (400, {"error": "params_invalid"}),
    ]
    for status, body in refusals:
        hub.hooks[path] = answering(status, body)
        refused = tool.run("org", "unique-name", "--org", org, "--set", "acme")[1]
        assert (refused["error"], refused["hub_error"]) == ("hub_refused", body["error"])
        assert "reason" not in refused
    answers: list[dict[str, Any]] = [
        {},
        {"org_id": org},
        {"org_id": ELSEWHERE, "unique_name": "acme"},
        {"org_id": org, "unique_name": 7},
        {"org_id": org, "unique_name": ""},
    ]
    for answer in answers:
        hub.hooks[path] = answering(200, answer)
        refused = tool.run("org", "unique-name", "--org", org, "--set", "acme")[1]
        assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid"), answer


def test_the_help_says_that_the_platform_reads_the_name(tool: Tool) -> None:
    text = " ".join(tool.run("org", "unique-name", "--help")[1]["help"].split())
    assert "part of addresses and readable by the platform, unlike the encrypted display name" in text
