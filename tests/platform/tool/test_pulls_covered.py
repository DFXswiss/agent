"""`pr list` and `pr show` of a covered repository - no core one, of a GitHub owner whose webhook reaches the hub -
against the hub double: its state from the hub's stored states (`GET /v1/orgs/{org}/pulls/states`), the open pull
requests no task links, the reason of a repository the hub cannot read; and that such a repository is no core one for
`repo overview`, `pr merge`, `pr ci-start` and `pr fix-conflicts`, which answer as without it."""

from __future__ import annotations

from typing import Any

from agent_platform import cistart, pullstate
from agent_platform.account import Account
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import Contracts

from .conftest import Tool
from .fakes.pulls import (
    NOTHING_OUTSIDE,
    READ_AT,
    UNANSWERED,
    core_pull,
    covered_pull,
    device_link,
    index,
    keep_core,
    keep_covered,
)
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

CORE = [f"octo/core-{number}" for number in range(8)]
"""Eight core repositories, as the organization's list holds."""


def place(tool: Tool, hub: HubFake, user: User) -> tuple[str, str, str]:
    """`(org, wg, task)` of an organization with the eight core repositories and the covered `Else/Where`."""
    org, wg, _device = assign_device(tool, hub, user)
    for repo in CORE:
        keep_core(hub, org, repo)
    keep_covered(hub, org, "Else/Where")
    return org, wg, new_task(tool, wg)


def answering(answer: Any) -> Any:
    """A hook of the hub double that answers `answer`."""
    return lambda _body, _request: (200, answer)


def states_paths(hub: HubFake) -> list[dict[str, str]]:
    return [r.query for r in hub.requests if r.path.endswith("/pulls/states")]


def test_a_covered_pull_request_has_its_state(tool: Tool, hub: HubFake, account: User) -> None:
    """Red before: `status_error: not_kept` and `merge_state` null for every link outside the core repositories."""
    org, wg, task = place(tool, hub, account)
    device_link(hub, account, task, "Else/Where", 5)
    device_link(hub, account, task, "Octo/Core-1", 6)
    covered_pull(hub, org, "Else/Where", 5, ci="failure")
    core_pull(hub, org, "Octo/Core-1", 6, mergeable="clean")
    listed = tool.run("pr", "list", "--wg", wg)[1]
    found = {link["number"]: link for link in listed["links"]}
    assert {n: (link["merge_state"], link["status_error"]) for n, link in found.items()} == {
        5: ("conflict", None),
        6: ("clean", None),
    }
    assert (found[5]["pull"]["ci"], found[5]["pull"]["display_only"]) == ("failure", True)
    assert found[5]["state_line"] == f"state_source: hub, reader: ok, read at {READ_AT}"
    # only the list of an organization names what no task links
    assert not {"without_task", "unread"} & set(listed)
    shown = tool.run("pr", "show", "Else/Where#5")[1]
    assert (shown["merge_state"], shown["status_error"], shown["pull"]["ci"]) == ("conflict", None, "failure")
    # `pr fix-conflicts` serves core repositories alone, so the conflict is not offered as fixable
    assert shown["fixable"] is False
    # one nobody linked, found in the organizations of the user
    covered_pull(hub, org, "Else/Where", 7, mergeable="clean")
    assert tool.run("pr", "show", "Else/Where#7")[1]["merge_state"] == "clean"
    missing = tool.run("pr", "show", "Else/Where#8")[1]
    assert (missing["merge_state"], missing["status_error"]) == (None, "no_row")
    # outside the core and the covered repositories
    outside = tool.run("pr", "show", "No/Body#1")[1]
    assert outside["status_error"] == "not_kept"
    assert "the hub keeps no state row of No/Body: it is neither a core repository" in outside["state_line"]
    # a reader GitHub holds back: the row as last read, without a time the route does not name
    index(hub).covered[org][0]["reader"] = "throttled"
    held = tool.run("pr", "show", "Else/Where#5")[1]
    assert (held["merge_state"], held["status_error"]) == ("conflict", "throttled")
    assert held["state_line"] == f"state_source: hub, reader: throttled, read at {READ_AT} (the hub's last read)"


def test_the_double_answers_as_the_contract(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _task = place(tool, hub, account)
    covered_pull(hub, org, "Else/Where", 5)
    core_pull(hub, org, "Octo/Core-1", 6)
    index(hub).states_page = 1
    path = f"/v1/orgs/{org}/pulls/states"
    opened = Account.open(Home.from_env(tool.env))
    first = opened.call("GET", path)
    second = opened.call("GET", f"{path}?after={first['next']}")
    for page in (first, second):
        Contracts.load().validate("api/pulls-states.response.json", page)
    assert (len(first["repos"]), second["repos"]) == (len(CORE) + 1, [])
    assert (first["more"], second["more"]) == (True, False)
    assert (first["unreadable_total"], second["unreadable_total"]) == (0, None)


def test_a_core_pull_request_alone_reads_no_states(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, task = place(tool, hub, account)
    device_link(hub, account, task, "Octo/Core-1", 6)
    core_pull(hub, org, "Octo/Core-1", 6)
    assert tool.run("pr", "list", "--wg", wg)[1]["links"][0]["merge_state"] == "conflict"
    assert tool.run("pr", "show", "Octo/Core-1#6")[1]["fixable"] is True
    assert states_paths(hub) == []


def test_the_open_pull_requests_without_a_task(tool: Tool, hub: HubFake, account: User) -> None:
    """`pr list --org` names the open pull requests the hub keeps that no task links, beside the unchanged `links`."""
    org, wg, task = place(tool, hub, account)
    device_link(hub, account, task, "Else/Where", 1)
    covered_pull(hub, org, "Else/Where", 1)  # linked, though the hub's row names no task
    covered_pull(hub, org, "Else/Where", 2, mergeable="clean")
    titled = {"id": uuid7(), "number": 4}
    covered_pull(hub, org, "Else/Where", 3, task=titled)  # a task the hub read from the title, and no link
    covered_pull(hub, org, "Else/Where", 4, task_hidden=True)  # a task the caller may not read is a task
    covered_pull(hub, org, "Else/Where", 5, state="merged")
    core_pull(hub, org, "Octo/Core-1", 6)
    index(hub).states_page = 2
    listed = tool.run("pr", "list", "--org", org)[1]
    assert [(link["repo"], link["number"]) for link in listed["links"]] == [("Else/Where", 1)]
    shown = {(item["repo"], item["number"]): item for item in listed["without_task"]}
    assert {key: item["merge_state"] for key, item in shown.items()} == {
        ("else/where", 2): "clean",
        ("octo/core-1", 6): "conflict",
    }
    item = shown[("else/where", 2)]
    assert (item["org_id"], item["status_error"], item["url"]) == (org, None, "https://github.com/else/where/pull/2")
    # Review of #4518: number 3 was in neither list, since its row names a task and no link names it
    (unlinked,) = listed["without_link"]
    assert (unlinked["repo"], unlinked["number"], unlinked["task"]) == ("else/where", 3, titled)
    assert (unlinked["org_id"], unlinked["url"]) == (org, "https://github.com/else/where/pull/3")
    assert (unlinked["merge_state"], unlinked["status_error"]) == ("conflict", None)
    assert listed["unread"] == []
    # five open rows in pages of two, each page once
    assert ["after" in query for query in states_paths(hub)] == [False, True, True]
    # a link takes number 3 out of `without_link`, as one takes number 1 out of `without_task`
    device_link(hub, account, task, "Else/Where", 3)
    again = tool.run("pr", "list", "--org", org)[1]
    assert (again["without_link"], len(again["without_task"]), len(again["links"])) == ([], 2, 2)
    # every link: as well; a list of other links, and one without states: not
    assert len(tool.run("pr", "list", "--org", org, "--all")[1]["without_task"]) == 2
    for option in ("--unknown", "--obligations", "--no-status"):
        assert "without_task" not in tool.run("pr", "list", "--org", org, option)[1], option
    assert "without_task" not in tool.run("pr", "list", "--wg", wg)[1]


def test_a_repository_the_hub_cannot_read_names_its_reason(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, task = place(tool, hub, account)
    keep_covered(hub, org, "Else/Refused", read_error="forbidden")
    keep_covered(hub, org, "Else/Absent", read_error="not_installed")
    device_link(hub, account, task, "Else/Refused", 1)
    device_link(hub, account, task, "Else/Absent", 2)
    covered_pull(hub, org, "Else/Absent", 2, **UNANSWERED)
    covered_pull(hub, org, "Else/Left", 3)  # of a repository a full list leaves out
    listed = tool.run("pr", "list", "--org", org)[1]
    found = {link["number"]: link for link in listed["links"]}
    assert {number: (link["merge_state"], link["status_error"]) for number, link in found.items()} == {
        1: (None, "forbidden"),
        2: ("unknown", "not_installed"),  # nobody tells the hub of its end: neither open nor in conflict
    }
    assert found[2]["pull"]["state"] == "unknown"
    assert "GitHub error: not_installed" in found[2]["state_line"]
    assert found[2]["state_line"].endswith("whether the pull request is still open is unknown")
    assert "GitHub error: forbidden (GitHub refuses the hub's GitHub App)" in found[1]["state_line"]
    assert listed["unread"] == [
        {"org_id": org, "repo": "else/refused", "read_error": "forbidden", "read_at": READ_AT},
        {"org_id": org, "repo": "else/absent", "read_error": "not_installed", "read_at": READ_AT},
    ]
    # a row without its repository is shown by itself: open where the hub knows it, else unknown
    left = tool.run("pr", "show", "Else/Left#3")[1]
    assert (left["merge_state"], left["status_error"], left["hub"]) == ("conflict", None, None)
    assert left["state_line"] == f"state_source: hub, read at {READ_AT}"
    del index(hub).covered[org][1:]
    hidden = tool.run("pr", "show", "Else/Absent#2")[1]
    assert (hidden["merge_state"], hidden["status_error"], hidden["hub"]) == ("unknown", "not_read_yet", None)
    # the hub names such a repository to an admin only: for anybody else a pull request without a row is `not_kept`,
    # whose line says so
    refused = tool.run("pr", "show", "Else/Refused#1")[1]
    assert refused["status_error"] == "not_kept"
    assert "named to an admin only" in refused["state_line"]


def test_one_of_an_unknown_state_is_named_apart_from_the_open_ones(tool: Tool, hub: HubFake, account: User) -> None:
    """#5838: GitHub never answered for it, or the hub cannot read its repository. `pr show` said `open` of it and the
    list named it among the open ones, also years after its merge; it says `unknown` with the reason."""
    org, _wg, task = place(tool, hub, account)
    titled = {"id": uuid7(), "number": 4}
    keep_covered(hub, org, "Else/Absent", read_error="not_installed")
    keep_covered(hub, org, "Else/Other", reader="not_configured")
    keep_covered(hub, org, "Else/Old", reader="failing")
    index(hub).outside[org] = {
        **{"unreadable_total": 1, "unreadable": [{"name": "Else/Old", "reason": "archived"}]},
        **{"pending_total": 0, "pending": []},
    }
    covered_pull(hub, org, "Else/Absent", 1, **UNANSWERED)
    covered_pull(hub, org, "Else/Absent", 2, task=titled, **UNANSWERED)
    covered_pull(hub, org, "Else/Other", 3, **UNANSWERED)
    covered_pull(hub, org, "Else/Old", 4, **UNANSWERED)
    covered_pull(hub, org, "Else/Where", 5, **UNANSWERED)
    covered_pull(hub, org, "Else/Where", 6)
    covered_pull(hub, org, "Else/Where", 7, **UNANSWERED)
    device_link(hub, account, task, "Else/Where", 7)
    listed = tool.run("pr", "list", "--org", org)[1]
    assert [item["number"] for item in listed["without_task"]] == [6]
    assert listed["without_link"] == []
    found = {item["number"]: item for item in listed["state_unknown"]}
    assert {number: (item["merge_state"], item["status_error"], item["task"]) for number, item in found.items()} == {
        1: ("unknown", "not_installed", None),
        2: ("unknown", "not_installed", titled),
        3: ("unknown", "not_configured", None),
        4: ("unknown", "archived", None),
        5: ("unknown", "not_read_yet", None),
    }
    assert all((item["pull"]["state"], item["state_current"]) == ("unknown", False) for item in found.values())
    [link] = listed["links"]
    assert (link["number"], link["merge_state"], link["status_error"]) == (7, "unknown", "not_read_yet")
    # the answer names each repository once as not read, with the reason, and stays a success
    assert listed["ok"] is True
    assert sorted((item["step"], item["org_id"], item["repo"], item["reason"]) for item in listed["not_read"]) == [
        ("pull_state", org, "else/absent", "not_installed"),
        ("pull_state", org, "else/old", "archived"),
        ("pull_state", org, "else/other", "not_configured"),
        ("pull_state", org, "else/where", "not_read_yet"),
    ]
    assert "not_read" not in tool.run("pr", "show", "Else/Where#6")[1]
    shown = tool.run("pr", "show", "Else/Absent#1", "--fresh")[1]
    assert [(item["step"], item["repo"], item["reason"]) for item in shown["not_read"]] == [
        ("pull_state", "else/absent", "not_installed")
    ]
    assert (shown["pull"]["state"], shown["merge_state"], shown["status_error"]) == (
        *("unknown", "unknown"),
        "not_installed",
    )
    assert "whether the pull request is still open is unknown" in shown["state_line"]
    # the hub names an archived repository to an admin only as that: a member learns that it is not read
    index(hub).outside[org] = {"unreadable_total": 1, "unreadable": None, "pending_total": 0, "pending": None}
    member = tool.run("pr", "list", "--org", org)[1]
    assert {item["number"]: item["status_error"] for item in member["state_unknown"]} == {
        **{1: "not_installed", 2: "not_installed", 3: "not_configured"},
        **{4: "failing", 5: "not_read_yet"},
    }
    assert [item["number"] for item in member["without_task"]] == [6]
    assert "its repository is archived or closed to the hub" in member["state_unknown"][3]["state_line"]
    # the hub names the repository to an admin only: the row alone says that it was never read
    index(hub).covered[org] = [one for one in index(hub).covered[org] if one["repo"] != "else/absent"]
    hidden = tool.run("pr", "show", "Else/Absent#1")[1]
    assert (hidden["merge_state"], hidden["status_error"], hidden["hub"]) == ("unknown", "not_read_yet", None)


def test_what_the_hub_cannot_read_or_has_not_read_yet_is_said_to_everybody(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Review 1 of #4518: an archived repository was in no answer, and a member learned nothing of any of them."""
    org, _wg, task = place(tool, hub, account)
    keep_covered(hub, org, "Else/Broken", reader="failing")
    covered_pull(hub, org, "Else/Broken", 3)
    for number, name in enumerate(("Old", "New", "Broken", "Broken"), start=1):
        device_link(hub, account, task, f"Else/{name}", number)
    totals = {"unreadable_total": 1, "pending_total": 2}
    index(hub).outside[org] = {
        **totals,
        "unreadable": [{"name": "Else/Old", "reason": "archived"}],
        "pending": [{"name": "Else/New", "reason": "budget_pause"}, {"name": "Else/Next", "reason": "not_read_yet"}],
    }
    path = f"/v1/orgs/{org}/pulls/states"
    Contracts.load().validate("api/pulls-states.response.json", Account.open(Home.from_env(tool.env)).call("GET", path))
    admin = tool.run("pr", "list", "--org", org)[1]
    assert [(one["repo"], one["read_error"], one["read_at"]) for one in admin["unread"]] == [
        ("else/broken", "read_failing", READ_AT),
        ("else/old", "archived", None),
        ("else/new", "budget_pause", None),
        ("else/next", "not_read_yet", None),
    ]
    assert {key: admin[key] for key in totals} == totals
    found = {link["number"]: link for link in admin["links"]}
    assert {number: (link["merge_state"], link["status_error"]) for number, link in found.items()} == {
        1: (None, "archived"),
        2: (None, "budget_pause"),
        3: ("conflict", "failing"),  # as the hub last read it
        4: (None, "no_row"),
    }
    assert "not read: archived (it is archived on GitHub)" in found[1]["state_line"]
    assert "reader: failing (the hub's newest read of the repository failed)" in found[3]["state_line"]
    # a member gets the numbers alone
    index(hub).outside[org] = {**totals, "unreadable": None, "pending": None}
    member = tool.run("pr", "list", "--org", org)[1]
    assert [one["repo"] for one in member["unread"]] == ["else/broken"]
    assert {key: member[key] for key in totals} == totals
    assert {link["number"]: link["status_error"] for link in member["links"]}[1] == "not_kept"


def test_a_hub_without_the_route_and_answers_of_another_form(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, task = place(tool, hub, account)
    device_link(hub, account, task, "Else/Where", 1)
    row = covered_pull(hub, org, "Else/Where", 1)
    index(hub).older_covered = True
    older = tool.run("pr", "list", "--org", org)[1]
    assert (older["links"][0]["status_error"], older["without_task"], older["unread"]) == ("not_kept", [], [])
    assert older["without_link"] == []
    assert (older["unreadable_total"], older["pending_total"]) == (None, None)
    index(hub).older_covered = False
    whole = {"pulls": [row], "repos": [], **NOTHING_OUTSIDE, "more": False, "next": None}
    path = ("GET", f"/v1/orgs/{org}/pulls/states")
    for wrong in (
        {**whole, "pulls": None},
        {**whole, "repos": None},
        {**whole, "pulls": [{"number": 1}]},
        {**whole, "repos": ["x"]},
        {**whole, "repos": [{"repo": "else/where", "reader": "busy", "read_error": None, "read_at": None}]},
        {**whole, "unreadable_total": None},
        {**whole, "pending_total": -1},
        {**whole, "unreadable": "x"},
        {**whole, "pending": [{"name": "else/new", "reason": "archived"}]},
        {**whole, "more": True},  # more without the next page would be a list cut in silence
    ):
        hub.hooks[path] = answering(wrong)
        assert tool.run("pr", "list", "--org", org)[1]["reason"] == "response_invalid", wrong
    # the same page again, and a later page the hub no longer finds
    hub.hooks[path] = lambda _body, _request: (200, {**whole, "more": True, "next": "x"})
    assert tool.run("pr", "list", "--org", org)[1]["reason"] == "response_invalid"
    hub.hooks[path] = lambda _body, request: (
        (404, {"error": "not_found"}) if "after" in request.query else (200, {**whole, "more": True, "next": "x"})
    )
    assert tool.run("pr", "list", "--org", org)[1]["hub_error"] == "not_found"
    hub.hooks[path] = lambda _body, _request: (403, {"error": "forbidden"})
    assert tool.run("pr", "list", "--org", org)[1]["hub_error"] == "forbidden"


def test_a_covered_repository_is_no_core_one(tool: Tool, hub: HubFake, account: User) -> None:
    """The core list and every path that asks for it answer the same with a covered repository as without it."""
    org, wg, task = place(tool, hub, account)
    device_link(hub, account, task, "Else/Where", 5)
    hub.features = {"merge_requests": True, cistart.FEATURE: True}
    commands: tuple[tuple[str, ...], ...] = (
        ("pr", "fix-conflicts", "Else/Where#5"),
        ("pr", "merge", "Else/Where#5", "--wg", wg),
        ("pr", "ci-start", "Else/Where#5", "--head", "a" * 40, "--check", "unit"),  # ADR-4552: at least one name
    )

    def answers() -> list[Any]:
        return [tool.run(*command)[1] for command in commands]

    kept = index(hub).covered.pop(org)
    before = answers()
    index(hub).covered[org] = kept
    covered_pull(hub, org, "Else/Where", 5)
    asked = len(states_paths(hub))
    assert answers() == before
    assert (before[0]["error"], before[0]["reason"]) == ("pr_state_unavailable", "not_kept")
    assert [blocker["code"] for blocker in before[1]["blockers"]] == ["not_kept"]
    assert before[2]["reason"] == "ci_start_not_kept"
    assert len(states_paths(hub)) == asked
    assert sorted(pullstate.Hub(Account.open(Home.from_env(tool.env))).repos(org)) == sorted(CORE)
    overview = tool.run("repo", "overview", "--org", org, "--summary")[1]
    assert sorted(repo["repo"] for repo in overview["repos"]) == sorted(CORE)
