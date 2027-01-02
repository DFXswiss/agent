"""`task close|operations|overview` and `session show|stop|interrupt` against the hub double: rows checked
like the web, events opened and verified (session kinds with the session's device as author)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import sessions
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.sessions import add_operation, add_session, device_event, state_of
from .hubfake import HubFake, Request, User
from .seeding import assign_device, default_wg, new_task, private_org, reader


def test_task_close(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    plain = add_session(hub, task)
    remote = add_session(hub, task, device=uuid7())
    code, closed = tool.run("task", "close", "--task", task)
    assert code == 0, closed
    assert closed["task"]["state"] == "closed"
    # the task's page in the web client (`agent_platform.weblinks`)
    org = tool.run("task", "show", "--task", task)[1]["task"]["org_id"]
    assert closed["task"]["url"] == f"{hub.origin}/o/{org}/t/{task}"
    rows = state_of(hub).rows
    assert (rows[plain]["state"], rows[remote]["state"]) == ("stopped", "stopping")
    assert tool.run("task", "close", "--task", task)[1]["task"]["state"] == "closed"
    assert tool.run("task", "close", "--task", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "close", "--task", uuid7())[1]["hub_error"] == "not_found"
    hub.hooks[("POST", f"/v1/tasks/{task}/close")] = lambda body, request: (200, {"task": {"task_id": uuid7()}})
    assert tool.run("task", "close", "--task", task)[1]["reason"] == "response_invalid"
    # the right task, but no workgroup or another one: not the task's row
    answers: list[dict[str, Any]] = [
        {"task_id": task},
        {"task_id": task, "wg_id": uuid7()},
        {"task_id": task, "wg_id": 7},
    ]
    for answer in answers:

        def closed_as(body: object, request: Any, answer: dict[str, Any] = answer) -> tuple[int, Any]:
            return 200, {"task": answer}

        hub.hooks[("POST", f"/v1/tasks/{task}/close")] = closed_as
        assert tool.run("task", "close", "--task", task)[1]["reason"] == "response_invalid", answer
    del hub.hooks[("POST", f"/v1/tasks/{task}/close")]


def test_task_close_sends_nothing_before_its_link_is_known(tool: Tool, hub: HubFake, account: User) -> None:
    """The task's row and organization are read before the close: a refused read or lookup closes nothing."""
    task = new_task(tool, default_wg(hub, account))

    def closes() -> int:
        return sum(1 for request in hub.requests if request.path == f"/v1/tasks/{task}/close")

    hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("task", "close", "--task", task)[1]["hub_error"] == "forbidden"
    row = {"task_id": task, "wg_id": uuid7(), "state": "idle"}  # a workgroup of no organization of the user
    hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda body, request: (200, {"task": row})
    assert tool.run("task", "close", "--task", task)[1]["error"] == "no_org"
    assert closes() == 0
    del hub.hooks[("GET", f"/v1/tasks/{task}")]
    assert tool.run("task", "close", "--task", task)[1]["task"]["state"] == "closed"
    assert closes() == 1


def test_session_show_and_control(tool: Tool, hub: HubFake, account: User) -> None:
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    child = add_session(hub, task)
    state_of(hub).rows[child]["parent_session_id"] = session
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    assert (shown["session"]["session_id"], shown["children"]) == (session, [child])
    assert set(shown) == {
        "ok",
        "session",
        "transitions",
        "usage",
        "vm",
        "children",
        "undelivered_control",
        "contents_expired_before",
        "binding",
        "subscriptions",
        "runtime_s",
        "device_reachable",
    }
    assert (shown["undelivered_control"], shown["contents_expired_before"]) == (None, None)
    # a session no subscription served (ADR-103 section 5): `none`, with its access
    assert shown["subscriptions"] == {"access": None, "now": "none", "served": [], "unattributed_tokens": 0}
    late = {"action": "stop", "at": "2026-12-03T17:00:00.000Z", "since": "2026-12-03T17:01:00.000Z"}
    state_of(hub).undelivered[session] = {**late, "reason": "not_carried_out"}
    assert tool.run("session", "show", "--session", session)[1]["undelivered_control"]["reason"] == "not_carried_out"
    assert tool.run("session", "interrupt", "--session", session)[1]["action"] == "interrupt"
    assert state_of(hub).rows[session]["state"] == "working"
    assert tool.run("session", "stop", "--session", session)[1] == {"ok": True, "session_id": session, "action": "stop"}
    assert state_of(hub).controls == [(session, "interrupt"), (session, "stop")]
    assert state_of(hub).rows[session]["state"] == "stopped"
    placed = add_session(hub, task, device=uuid7())
    assert tool.run("session", "stop", "--session", placed)[1]["action"] == "stop"
    assert state_of(hub).rows[placed]["state"] == "stopping"  # the device's reconcile stops it, hint or not
    assert tool.run("session", "stop", "--session", uuid7())[1]["hub_error"] == "not_found"
    assert tool.run("session", "show", "--session", "nope")[1]["error"] == "invalid_argument"
    hub.hooks[("GET", f"/v1/sessions/{session}")] = lambda body, request: (200, {"session": {"session_id": session}})
    assert tool.run("session", "show", "--session", session)[1]["reason"] == "response_invalid"


def test_operations_with_their_verified_events(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    first = add_operation(hub, task, session)
    second = add_operation(hub, task, session, "github.list_repositories")
    device_event(hub, account, device, "operation.params", {"repo": "acme/app"}, wg=wg, ref=first)
    device_event(hub, account, device, "operation.result", {"ok": True}, wg=wg, ref=first)
    forged: Any = json.loads(json.dumps(hub.events[wg][-1]))
    forged["event"]["ct"] = forged["event"]["ct"][:-4] + "AAAA"
    hub.events[wg].append({**forged, "scope_seq": len(hub.events[wg]) + 1})
    code, listed = tool.run("task", "operations", "--task", task)
    assert code == 0, listed
    assert [row["operation_id"] for row in listed["operations"]] == [second, first]
    assert [event["body"] for event in listed["operations"][1]["events"]] == [{"repo": "acme/app"}, {"ok": True}]
    assert (listed["operations"][0]["events"], listed["unverified"], listed["next_before"]) == ([], 1, None)
    code, one = tool.run("task", "operations", "--task", task, "--operation", first)
    assert code == 0, one
    assert [event["kind"] for event in one["operation"]["events"]] == ["operation.params", "operation.result"]
    assert one["transitions"][0]["state"] == "succeeded"
    # a hub that hands over every event of the scope for one operation: the others are left out
    device_event(hub, account, device, "operation.params", {"x": 1}, wg=wg, ref=second)
    everything = list(hub.events[wg])
    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = lambda body, request: (
        200,
        {"events": everything, "next_after": None},
    )
    slipped = tool.run("task", "operations", "--task", task, "--operation", first)[1]
    assert (len(slipped["operation"]["events"]), slipped["unverified"]) == (2, 4)
    del hub.hooks[("GET", f"/v1/scopes/{wg}/events")]
    # paging, and another task's row slipped into the list is left out
    path = f"/v1/tasks/{task}/operations"
    foreign = {**state_of(hub).operations[first]["operation"], "task_id": uuid7()}
    nameless = {**foreign, "task_id": task, "operation_id": 5}
    hub.hooks[("GET", path)] = lambda body, request: (
        200,
        {"operations": [foreign, nameless, "x"], "next_before": "50"},
    )
    paged = tool.run("task", "operations", "--task", task, "--before", "0")[1]
    assert (paged["operations"], paged["next_before"]) == ([], "50")
    assert [request.query for request in hub.requests if request.path == path][-1]["before"] == "0"
    hub.hooks[("GET", path)] = lambda body, request: (200, {"operations": None})
    assert tool.run("task", "operations", "--task", task)[1]["reason"] == "response_invalid"
    # an operation of another task, a wrong ID, an unknown one
    other = add_operation(hub, new_task(tool, wg, "Other"), session)
    assert tool.run("task", "operations", "--task", task, "--operation", other)[1]["reason"] == "response_invalid"
    assert tool.run("task", "operations", "--task", task, "--operation", "x")[1]["error"] == "invalid_argument"
    assert tool.run("task", "operations", "--task", task, "--operation", uuid7())[1]["hub_error"] == "not_found"
    hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda body, request: (200, {"task": {"task_id": task}})
    assert tool.run("task", "operations", "--task", task)[1]["reason"] == "response_invalid"


def test_there_is_no_terminal_command(tool: Tool, hub: HubFake, account: User) -> None:
    """E-46: the terminal is never recorded, so the tool offers no command to read it; `session show` points to the
    text protocol of the task."""
    task = new_task(tool, default_wg(hub, account))
    session = add_session(hub, task)
    code, refused = tool.run("session", "terminal", "--session", session)
    assert code != 0, refused
    assert not hasattr(sessions, "session_terminal")
    assert not [request for request in hub.requests if "session.terminal" in json.dumps(request.query)]


def test_task_overview(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)
    second = tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Ops")[1]["wg_id"]
    first_task = new_task(tool, wg, "Fix the login bug")
    other_task = new_task(tool, second, "Deploy the app")
    device_event(hub, account, device, "task.meta", {"title": "Login bug, renamed"}, wg=wg, task=first_task)
    # a task the hub lists without any title event, and one titled by the device only
    bare = uuid7()
    hub.tasks[bare] = {"task": {**hub.tasks[first_task]["task"], "task_id": bare, "last_activity_at": "1"}}
    titled = uuid7()
    hub.tasks[titled] = {"task": {**hub.tasks[first_task]["task"], "task_id": titled, "last_activity_at": "0"}}
    device_event(hub, account, device, "task.meta", {"title": "Device"}, wg=wg, task=titled)
    device_event(hub, account, device, "task.meta", {"title": 5}, wg=wg, task=titled)
    code, overview = tool.run("task", "overview", "--org", org)
    assert code == 0, overview
    rows = overview["tasks"]
    assert [row["task_id"] for row in rows] == [other_task, first_task, bare, titled]
    assert [row["title"] for row in rows] == ["Deploy the app", "Login bug, renamed", None, "Device"]
    assert [row["owner_id"] for row in rows] == [account.id, account.id, None, None]
    assert rows[1]["workgroup"] == "Default"
    mine = tool.run("task", "overview", "--org", org, "--mine", "--search", "LOGIN")[1]["tasks"]
    assert [row["task_id"] for row in mine] == [first_task]
    assert tool.run("task", "overview", "--org", org, "--state", "closed")[1]["tasks"] == []
    # paging of a workgroup's list; rows of another workgroup are left out
    path = f"/v1/workgroups/{second}/tasks"
    # a new cursor on every page (the same request twice is answered from the command's read cache)
    hub.hooks[("GET", path)] = lambda body, request: (
        200,
        {"tasks": [hub.tasks[first_task]["task"]], "next_before": f"c{len(hub.requests)}"},
    )
    assert (overview["complete"], overview["read"]) == (True, 4)
    cut = tool.run("task", "overview", "--org", org)[1]
    paged = cut["tasks"]
    # the second workgroup's list was cut after its pages (the hub named a further one); its rows of another
    # workgroup are not counted as read
    assert (cut["complete"], cut["read"]) == (False, 3)
    assert other_task not in [row["task_id"] for row in paged]
    assert len([request for request in hub.requests if request.path == path]) == 3 + sessions.OVERVIEW_PAGES
    assert tool.run("task", "overview", "--org", "x")[1]["error"] == "invalid_argument"
    # counters without their status and urgency objects do not verify
    del hub.hooks[("GET", path)]
    hub.hooks[("GET", f"/v1/orgs/{org}/tasks/counts")] = lambda body, request: (200, {"by_status": {}, "total": 2})
    assert tool.run("task", "overview", "--org", org)[1]["reason"] == "response_invalid"
    assert private_org(hub, account) == org


def test_a_list_filtered_here_reads_every_page(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1517 section 4: `task list --org` with a filter applied here (`--search`, a sealed field such as `--repo`, a
    custom field) reads every page of each workgroup's list - before, it stopped after `OVERVIEW_PAGES` pages and missed
    every older task (1,007 of 1,962 read on 2026-12-17); a list without such a filter keeps the bound."""
    org, wg, _device = assign_device(tool, hub, account)
    old = new_task(tool, wg, "Take over the orphaned pull request")
    newer = new_task(tool, wg, "Something else")
    monkeypatch.setattr(sessions, "OVERVIEW_PAGES", 2)
    pages = [[hub.tasks[newer]["task"]]] * 3 + [[hub.tasks[old]["task"]]]

    def page(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        index = int(request.query.get("before", "0"))
        following = str(index + 1) if index + 1 < len(pages) else None
        return 200, {"tasks": pages[index], "next_before": following}

    hub.hooks[("GET", f"/v1/workgroups/{wg}/tasks")] = page
    code, found = tool.run("task", "list", "--org", org, "--search", "orphaned")
    assert code == 0, found
    assert [row["task_id"] for row in found["tasks"]] == [old]
    assert (found["complete"], found["read"]) == (True, len(pages))
    cut = tool.run("task", "list", "--org", org)[1]
    assert (cut["complete"], cut["read"]) == (False, sessions.OVERVIEW_PAGES)
    assert old not in [row["task_id"] for row in cut["tasks"]]


def test_which_lists_are_filtered_here() -> None:
    plain = sessions.Dashboard(org="o")
    assert sessions.filtered_here(plain, False, False) is False
    assert sessions.filtered_here(sessions.Dashboard(org="o", search="  "), False, False) is False
    assert sessions.filtered_here(sessions.Dashboard(org="o", search="Pull"), False, False) is True
    assert sessions.filtered_here(plain, True, False) is True  # a sealed field: --github-org, --repo, --label
    assert sessions.filtered_here(plain, False, True) is True  # a custom field


def test_task_overview_mine_is_the_hubs_filter(tool: Tool, hub: HubFake, account: User) -> None:
    """`--mine` is "My tasks" (contracts/changes/MY-TASKS.md): it asks the hub for the tasks the user created or is
    assigned to (`mine=1` on every list and on the counters, naming no person); the tool decides nothing about it."""
    org, wg, _device = assign_device(tool, hub, account)
    created = new_task(tool, wg, "Created by me")
    someone = uuid7()
    row = hub.tasks[created]["task"]
    assigned, foreign = uuid7(), uuid7()
    hub.tasks[assigned] = {
        "task": {**row, "task_id": assigned, "owner_id": someone, "assignee_id": account.id, "last_activity_at": "1"}
    }
    hub.tasks[foreign] = {"task": {**row, "task_id": foreign, "owner_id": someone, "last_activity_at": "0"}}

    def asked(suffix: str) -> dict[str, str]:
        return dict([request for request in hub.requests if request.path.endswith(suffix)][-1].query)

    code, everything = tool.run("task", "overview", "--org", org)
    assert code == 0, everything
    assert [item["task_id"] for item in everything["tasks"]] == [created, assigned, foreign]
    assert everything["counts"]["total"] == 3
    assert "mine" not in asked(f"/workgroups/{wg}/tasks")
    assert "mine" not in asked("/tasks/counts")
    code, mine = tool.run("task", "overview", "--org", org, "--mine")
    assert code == 0, mine
    # the task the user created and the one of another person assigned to the user; never the third
    assert [item["task_id"] for item in mine["tasks"]] == [created, assigned]
    assert (mine["complete"], mine["read"], mine["counts"]["total"]) == (True, 2, 2)
    assert asked(f"/workgroups/{wg}/tasks")["mine"] == "1"
    assert asked("/tasks/counts") == {"mine": "1"}
    assert not [request for request in hub.requests if account.id in json.dumps(request.query)]
    # over several organizations the hub's one count takes it as well
    tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")
    across = tool.run("task", "overview", "--mine")[1]
    assert (across["counts"]["total"], asked("/v1/me/tasks/counts")) == (2, {"mine": "1"})
    # the tool decides nothing: what the hub lists for `mine=1` is "My tasks", whoever signed a task
    path = f"/v1/workgroups/{wg}/tasks"
    hub.hooks[("GET", path)] = lambda body, request: (200, {"tasks": [hub.tasks[foreign]["task"]], "next_before": None})
    assert [item["task_id"] for item in tool.run("task", "overview", "--org", org, "--mine")[1]["tasks"]] == [foreign]
    del hub.hooks[("GET", path)]
    # the double refuses another value as the hub does
    for target in (path, f"/v1/orgs/{org}/tasks/counts", "/v1/me/tasks/counts"):
        refused = hub.route(Request("GET", target, {"mine": "yes"}, account.id, None, b""), None)
        assert refused == (400, {"error": "request_invalid", "detail": {"pointers": ["/mine"]}})


def test_task_overview_counts_over_organizations_are_the_hubs(tool: Tool, hub: HubFake, account: User) -> None:
    """HOME-TOTALS: without `--org` the tool lists every organization of the user, and the hub counts every membership
    (`GET /v1/me/tasks/counts` without a filter, also beyond 100 organizations); the tool adds nothing up; one
    organization keeps its own route; without an organization nothing is listed and nothing counted."""
    org, wg, _device = assign_device(tool, hub, account)
    new_task(tool, wg)
    second = str(tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["org_id"])
    counted = tool.run("task", "overview")[1]
    assert sorted(counted["organizations"]) == sorted([org, second])
    assert counted["counts"]["total"] == 1
    # a hub that names none of them: zero
    none = {"working": 0, "pending": 0, "unknown": 0, "waiting": 0, "no_agent": 0}
    assert counted["counts"]["by_overview"] == none
    asked = [request for request in hub.requests if request.path.endswith("/tasks/counts")]
    assert (asked[-1].path, asked[-1].lists) == ("/v1/me/tasks/counts", {})
    # more than 100 organizations: still one request without a list of organizations
    more = [
        hub.create_org(account, private=False, name=f"org-{index}", display_name=f"Org {index}") for index in range(101)
    ]
    hidden = uuid7()
    row = hub.tasks[next(iter(hub.tasks))]["task"]
    hub.tasks[hidden] = {"task": {**row, "task_id": hidden, "wg_id": hub.orgs[more[-1]].log.state.default_wg}}
    many = tool.run("task", "overview")[1]
    assert (len(many["organizations"]), many["counts"]["total"]) == (103, 2)
    asked = [request for request in hub.requests if request.path.endswith("/tasks/counts")]
    assert (asked[-1].path, asked[-1].lists) == ("/v1/me/tasks/counts", {})
    hub.hooks[("GET", "/v1/me/tasks/counts")] = lambda body, request: (
        200,
        {**hub.r_me_task_counts(request, body)[1], "by_overview": {"working": 1}, "total": 7},
    )
    assert tool.run("task", "overview", "--status", "todo")[1]["counts"]["total"] == 7
    assert tool.run("task", "overview")[1]["counts"]["by_overview"] == {**none, "working": 1}
    hub.hooks[("GET", "/v1/me/tasks/counts")] = lambda body, request: (200, {"total": 1})
    assert tool.run("task", "overview")[1]["reason"] == "response_invalid"
    # KEPT-COUNTS: while the hub counts the tasks again it answers no figure, and the tool shows that, never a figure
    hub.hooks[("GET", "/v1/me/tasks/counts")] = lambda body, request: (200, {"counting": {"reason": "building"}})
    assert tool.run("task", "overview")[1]["counts"] == {"counting": {"reason": "building"}}
    hub.hooks[("GET", "/v1/me/tasks/counts")] = lambda body, request: (200, {"counting": {"reason": "later"}})
    assert tool.run("task", "overview")[1]["reason"] == "response_invalid"
    del hub.hooks[("GET", "/v1/me/tasks/counts")]
    assert tool.run("task", "overview", "--org", org)[1]["counts"]["total"] == 1
    assert [request.path for request in hub.requests if request.path.endswith("/tasks/counts")][-1] == (
        f"/v1/orgs/{org}/tasks/counts"
    )
    # without an organization nothing is listed and nothing counted, and the hub is not asked
    before = len([request for request in hub.requests if request.path.endswith("/tasks/counts")])
    hub.hooks[("GET", "/v1/me")] = lambda body, request: (200, {**hub.r_me(request, body)[1], "orgs": []})
    alone = tool.run("task", "overview")[1]
    assert (alone["organizations"], alone["tasks"], alone["counts"]["total"]) == ([], [], 0)
    assert alone["counts"]["by_status"] == {"todo": 0, "inProgress": 0, "completed": 0}
    assert len([request for request in hub.requests if request.path.endswith("/tasks/counts")]) == before
    for query in (sessions.Dashboard(state="asleep"), sessions.Dashboard(order="loudest")):
        with pytest.raises(PlatformError, match="invalid_argument"):
            sessions.task_overview(cast(Any, None), query)


def test_search_text() -> None:
    assert sessions.search_text("  ÄBC ") == "äbc"


def test_read_only_members_cannot_close_or_control(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, _org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg)
    session = add_session(hub, task)
    assert other.run("task", "close", "--task", task)[1]["hub_error"] == "forbidden"
    assert other.run("session", "stop", "--session", session)[1]["hub_error"] == "forbidden"
    assert other.run("session", "show", "--session", session)[1]["session"]["state"] == "working"


class _Counted:
    """An account whose hub answers every counts request and records its target; `orgs` are the user's."""

    def __init__(self, orgs: list[str]) -> None:
        self.orgs = orgs
        self.asked: list[str] = []

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": org} for org in self.orgs]}

    def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        self.asked.append(path)
        return {"by_status": {}, "by_urgency": {}, "total": 3}


def _total(found: dict[str, Any] | None) -> int:
    assert found is not None
    return int(found["total"])


def test_the_counts_name_what_is_listed_as_the_web_client_does() -> None:
    """Rule E-58: several listed organizations leave out the user's others (`exclude_org`), chosen workgroups are named
    (`wg`; one of one organization by its route), more than 100 organizations left out name the listed workgroups
    instead (also a single one, across), counters no request can name are pending (None) as the web client's, and no
    listed workgroup counts none without a request."""
    query = sessions.Dashboard()
    two = [("a", ["w1"]), ("b", ["w2"])]
    hub = _Counted(["a", "b", "c"])
    assert _total(sessions._counts(cast(Any, hub), two, query)) == 3
    assert _total(sessions._counts(cast(Any, hub), two, query, ["w1", "w2"])) == 3
    assert _total(sessions._counts(cast(Any, hub), [("a", ["w1", "w3"])], query, ["w1"])) == 3
    assert _total(sessions._counts(cast(Any, hub), [("a", ["w1"])], sessions.Dashboard(state="idle"))) == 3
    assert hub.asked == [
        "/v1/me/tasks/counts?exclude_org=c",
        "/v1/me/tasks/counts?wg=w1&wg=w2",
        "/v1/orgs/a/tasks/counts?wg=w1",
        "/v1/orgs/a/tasks/counts?state=idle",
    ]
    crowded = _Counted(["a", "b", *(f"x{index}" for index in range(sessions.EXCLUDED_MAX + 1))])
    sessions._counts(cast(Any, crowded), two, query)
    sessions._counts(cast(Any, crowded), [("a", []), ("b", ["wb"])], query)
    assert crowded.asked == ["/v1/me/tasks/counts?wg=w1&wg=w2", "/v1/me/tasks/counts?wg=wb"]
    wide = [("a", [f"w{index}" for index in range(sessions.WG_MAX)]), ("b", ["z"])]
    assert sessions._counts(cast(Any, crowded), wide, query) is None
    assert sessions._counts(cast(Any, crowded), [("a", []), ("b", [])], query) is None
    assert sessions._counts(cast(Any, hub), [("a", []), ("b", [])], query) == sessions._counts(
        cast(Any, hub), [], query
    )
    assert _total(sessions._counts(cast(Any, hub), [], query)) == 0
    assert len(crowded.asked) == 2


def test_the_counts_of_a_saved_view_are_its_organizations_and_workgroups(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task view apply` counts what the web client counts for the view: its listed organizations (all when none of
    them is listed) and of them its workgroups (all when none of them is there)."""
    places = [("a", ["w1", "w2"]), ("b", ["w3"]), ("c", ["w4"])]
    monkeypatch.setattr(sessions, "_places", lambda _account, _query: places)
    hub = _Counted(["a", "b", "c"])
    for orgs, wgs in ((["a", "b"], []), (["b"], []), (["a", "b"], ["w1", "w3"]), ([], ["w2"]), (["z"], ["nope"])):
        sessions.view_counts(cast(Any, hub), sessions.Dashboard(), orgs, wgs)
    assert hub.asked == [
        "/v1/me/tasks/counts?exclude_org=c",
        "/v1/orgs/b/tasks/counts",
        "/v1/me/tasks/counts?wg=w1&wg=w3",
        "/v1/orgs/a/tasks/counts?wg=w2",
        "/v1/me/tasks/counts",
    ]
