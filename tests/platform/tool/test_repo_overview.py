"""The repository overview in the agent tool (ADR-1035 section 8 as ADR-1137 sections 7 and 9 replace its read):
`repo overview` prints every core repository with its pull requests as the hub keeps them in the clear - the summary,
the pull requests filtered where the hub's route takes the filter, cut to the asked fields, paged with `next`, the
release pull requests, the changes since a time - without a key and without a switch; `repo watch add|list|remove`
seal and open the names of ADR-1035's watched list under the workgroup key, rows the user cannot open are `locked`;
against the hub double. Answers outside the API shape are refused."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import repos as tool_repos
from agent_platform.account import Account
from agent_runner.crypto import repos as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from tests.platform.contracts.harness import CONTRACTS

from .conftest import Tool
from .fakes.repo_overview import repos
from .hubfake import HubFake, User
from .seeding import default_wg
from .test_attention import org_of

NOW = "2026-12-12T12:00:00.000Z"


@pytest.fixture(autouse=True)
def switched_on(hub: HubFake) -> None:
    """A hub with the overview on, set by the test (a test that needs it off sets its own `features`)."""
    hub.features = {"work_management": True, "repo_overview": True}


@pytest.mark.parametrize("features", [None, {}, {"repo_overview": False}, {"repo_overview": "true"}, []])
def test_switched_off_reads_and_sends_nothing(tool: Tool, hub: HubFake, account: User, features: Any) -> None:
    """ADR-1035 section 9: with the hub's switch off every `repo watch` command says so before a route is asked (the
    overview reads the routes of ADR-1137, which have no switch: `test_the_overview_reads_the_hubs_core_pull_…`).
    """
    org, _wg, _keys = place(hub, account)
    hub.features = features
    for argv in (
        ("repo", "watch", "list", "--org", org),
        ("repo", "watch", "add", "--org", org, "a/b"),
        ("repo", "watch", "remove", "--org", org, "a/b"),
    ):
        code, shown = tool.run(*argv)
        assert code != 0
        assert (shown["error"], shown["reason"]) == ("hub_refused", "repo_overview_off")
        assert "pr list" in shown["next"]
    assert not [request for request in hub.requests if "/repo-" in request.path]
    assert repos(hub).watches == []


def place(hub: HubFake, account: User) -> tuple[str, str, dict[str, bytes]]:
    wg = default_wg(hub, account)
    org = org_of(hub, wg)
    return org, wg, crypto.keys(hub.org_key(org, account, WG, wg))


def watched(tool: Tool, org: str, *names: str) -> dict[str, str]:
    code, added = tool.run("repo", "watch", "add", "--org", org, *names)
    assert code == 0, added
    return {item["repo"]: item["watch_id"] for item in added["added"]}


def test_the_watched_list_is_sealed_and_opened(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, keys = place(hub, account)
    ids = watched(tool, org, "Example-Org/Backend", "example-org/app")
    stored = repos(hub).watches[0]
    assert stored["wg_id"] == wg
    assert stored["id"] == ids["Example-Org/Backend"]
    assert crypto.open_watch(
        keys["watch"], org=org, wg=wg, epoch=1, watch_id=stored["id"], sealed=stored["sealed"]
    ) == ("Example-Org/Backend")
    # a repository listed already (whatever its case) is not added again
    code, again = tool.run("repo", "watch", "add", "--org", org, "example-org/backend", "Example-Org/Docs")
    assert code == 0
    assert again["listed_already"] == ["example-org/backend"]
    assert [item["repo"] for item in again["added"]] == ["Example-Org/Docs"]
    code, listed = tool.run("repo", "watch", "list", "--org", org)
    assert code == 0
    assert listed["max"] == 50
    assert [item["repo"] for item in listed["watches"]] == [
        "Example-Org/Backend",
        "example-org/app",
        "Example-Org/Docs",
    ]
    code, removed = tool.run("repo", "watch", "remove", "--org", org, "EXAMPLE-ORG/APP")
    assert code == 0
    assert removed["removed"] == [ids["example-org/app"]]
    assert tool.run("repo", "watch", "remove", "--org", org, "example-org/app")[0] != 0
    assert tool.run("repo", "watch", "add", "--org", org, "no-slash")[0] != 0
    assert tool.run("repo", "watch", "add", "--org", org, "--wg", uuid7(), "a/b")[0] != 0


REPO_ID = "01a2742e-0000-7000-8000-0000000000a1"
APP_ID = "01a2742e-0000-7000-8000-0000000000a2"
SHA = "a" * 40
CORE_COUNTS = {
    "open": 2,
    "draft": 1,
    "conflict": 0,
    "red": 0,
    "merge_ready": 1,
    "superseded": 0,
    "release": 1,
    "open_issues": 3,
}


def summary_repo(**changes: Any) -> dict[str, Any]:
    """One repository of `GET /v1/orgs/{org}/pulls/summary` (`contracts/api/pulls-summary.response.json`)."""
    row = {
        "id": REPO_ID,
        "repo": "dfxswiss/backend",
        "alias": "api",
        "github_id": 7,
        "private": False,
        "default_branch": "develop",
        "listed_at": NOW,
        "read_at": NOW,
        "read_error": None,
        "reader": {"state": "ok", "reconcile_seconds": 60, "reset_at": None},
        "branches": [{"name": "develop", "head_sha": SHA, "ci": "failure", "ci_counts": {}, "read_at": NOW}],
        "blocked": True,
        "counts": CORE_COUNTS,
        "ignored": 0,
    }
    row.update(changes)
    return row


def core_pull(number: int, **changes: Any) -> dict[str, Any]:
    """One pull request of `GET /v1/orgs/{org}/pulls` (`contracts/api/pulls.response.json`)."""
    review = {"count": 0, "result": None, "head_sha": None, "on_head": False}
    row = {
        "id": f"01a2742e-0000-7000-8000-00000000{number:04d}",
        "repo": "dfxswiss/backend",
        "alias": "api",
        "number": number,
        "title": f"Change {number}",
        "author": "someone",
        "draft": False,
        "labels": [],
        "state": "open",
        "base": "develop",
        "head": f"feature/{number}",
        "head_sha": SHA,
        "merged_by": None,
        "created_at": NOW,
        "updated_at": NOW,
        "merged_at": None,
        "closed_at": None,
        "review_decision": "APPROVED",
        "mergeable": "clean",
        "mergeable_for": None,
        "mergeable_current": True,
        "mergeable_pending_since": None,
        "ci": "success",
        "ci_counts": {},
        "review1": review,
        "review2": review,
        "comments": 0,
        "comment": None,
        "class": "merge_ready",
        "counted": True,
        "merge_ready": True,
        "release": False,
        "read_at": NOW,
        "written_by": "read",
        "delivery_seq": None,
        "task": None,
        "ignored": False,
    }
    row.update(changes)
    return row


def core(hub: HubFake, org: str) -> dict[str, Any]:
    """Two core repositories with their pull requests in the double; the task of pull request 1."""
    task = {"id": uuid7(), "number": 4, "state": "working", "living": True, "source": "operation", "role": None}
    app = summary_repo(
        id=APP_ID,
        repo="dfxswiss/app",
        alias=None,
        blocked=False,
        branches=[],
        reader={"state": "throttled", "reconcile_seconds": None, "reset_at": NOW},
        counts={**dict.fromkeys(CORE_COUNTS, 0), "open": 1, "open_issues": None},
    )
    totals = {**CORE_COUNTS, "open": 3}
    repos(hub).summaries[org] = {"repos": [summary_repo(), app], "totals": totals, "blocked": 1, "ignored": 1}
    repos(hub).pulls = [
        core_pull(1, task=task),
        core_pull(2, **{"class": "draft", "draft": True, "merge_ready": False}, author="other", review_decision=None),
        core_pull(3, **{"class": "release", "release": True, "counted": False}),
        core_pull(5, ignored=True),
        core_pull(7, repo="dfxswiss/app", alias=None),
    ]
    return task


def test_the_overview_reads_the_hubs_core_pull_requests_without_a_switch(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1137 sections 7 and 9: `repo overview` reads `/pulls/summary` and `/pulls` as the hub keeps them, opens no
    key and reads no switch."""
    org, _wg, _keys = place(hub, account)
    hub.features = {}
    task = core(hub, org)
    asked = len(hub.requests)
    code, shown = tool.run("repo", "overview", "--org", org)
    assert code == 0, shown
    assert (shown["totals"]["open"], shown["blocked"], shown["ignored"], shown["more"]) == (3, 1, 1, False)
    first, second = shown["repos"]
    assert {name: first[name] for name in ("repo", "alias", "blocked", "counts", "read_at", "read_error")} == {
        "repo": "dfxswiss/backend",
        "alias": "api",
        "blocked": True,
        "counts": CORE_COUNTS,
        "read_at": NOW,
        "read_error": None,
    }
    assert second["reader"] == {"state": "throttled", "reconcile_seconds": None, "reset_at": NOW}
    assert [item["number"] for item in first["pulls"]] == [1, 2]
    assert first["pulls"][0] == {
        "number": 1,
        "title": "Change 1",
        "author": "someone",
        "draft": False,
        "head": "feature/1",
        "base": "develop",
        "class": "merge_ready",
        "mergeable": "clean",
        "ci": "success",
        "review": "approved",
        "merge_ready": True,
        "merge_hold": None,  # a hub from before it answers the pull request without it
        "ignored": False,
        "updated_at": NOW,
        "url": "https://github.com/dfxswiss/backend/pull/1",
        # the pull request's task with the link of its page (`agent_platform.weblinks`)
        "task": {**task, "url": f"{hub.origin}/o/{org}/t/{task['id']}"},
    }
    assert (first["pulls"][1]["review"], first["pulls"][1]["task"]) == ("none", None)
    assert [item["number"] for item in second["pulls"]] == [7]
    assert [request.path.rsplit("/", 1)[-1] for request in hub.requests[asked:] if "/orgs/" in request.path] == [
        "summary",
        "pulls",
    ]
    assert not [request for request in hub.requests[asked:] if request.path == "/v1/config"]


def test_the_overview_prints_why_a_branch_is_red_as_the_hub_says_it(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-4679: the state of a branch, since when, its causes with the first red commit and the pull requests; the
    tool has no second page, so it asks for every one of them."""
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    answer = json.loads((CONTRACTS / "fixtures/api/pulls-summary.response/valid/light.json").read_text("utf-8"))
    repos(hub).summaries[org] = answer
    code, shown = tool.run("repo", "overview", "--org", org, "--summary")
    assert code == 0, shown
    branches = shown["repos"][0]["branches"]
    task = branches[0]["light"]["red"]["causes"][1]["repair"]["task"]
    assert task.pop("url").endswith(f"/o/{org}/t/{task['id']}")  # ADR-4983: who repairs it, with the way there
    assert branches == answer["repos"][0]["branches"]
    assert shown["repos"][0]["repair_owner"] == answer["repos"][0]["repair_owner"]
    assert [None if one["light"] is None else one["light"]["state"] for one in branches] == ["red", "green", None]
    assert [cause["pulls"] for cause in branches[0]["light"]["red"]["causes"]] == [[], [7, 8]]
    (asked,) = [request for request in hub.requests if request.path.endswith("/pulls/summary")]
    assert asked.query == {"evidence": "all"}


def test_a_pull_request_the_hub_holds_names_the_condition_and_is_not_merge_ready(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The overview prints the hub's own word: a held pull request is no merge ready one and names its condition."""
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    hold = {"kind": "all_checks", "found": {"code": "aggregate_earlier", "values": {}}}
    held = {"class": "waiting", "merge_ready": False, "merge_hold": hold}
    repos(hub).pulls = [core_pull(1, merge_hold=None), core_pull(2, **held)]
    fields = ("--fields", "number,class,merge_ready,merge_hold")
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "api", *fields)
    assert code == 0, shown
    assert shown["repos"][0]["pulls"] == [
        {"number": 1, "class": "merge_ready", "merge_ready": True, "merge_hold": None},
        {"number": 2, **held},
    ]
    code, shown = tool.run("repo", "overview", "--org", org, "--class", "merge_ready", "--fields", "number")
    assert code == 0, shown
    assert shown["repos"][0]["pulls"] == [{"number": 1}]


def test_the_overview_filters_as_the_hub_and_pages_on(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, _wg, _keys = place(hub, account)
    core(hub, org)

    def numbers(*argv: str) -> list[list[int]]:
        code, shown = tool.run("repo", "overview", "--org", org, "--fields", "number", *argv)
        assert code == 0, shown
        return [[item["number"] for item in repo["pulls"]] for repo in shown["repos"]]

    def sent() -> dict[str, str]:
        return [request for request in hub.requests if request.path.endswith("/pulls")][-1].query

    assert numbers("--class", "draft") == [[2], []]
    assert sent() == {"class": "draft"}
    assert numbers("--class", "draft", "--class", "merge_ready") == [[1, 2], [7]]
    # several classes with release among them read the release pull requests too: without one class the hub leaves
    # them out
    assert numbers("--class", "release", "--class", "draft") == [[2, 3], []]
    assert sent() == {"release": "1"}
    # the hub compares the author exactly; the tool filters it without case, as GitHub's logins are
    assert numbers("--author", "OTHER") == [[2], []]
    assert sent() == {}
    assert numbers("--author", "other", "--no-task") == [[2], []]
    assert sent() == {"task": "none"}
    assert numbers("--no-task") == [[2], [7]]
    assert sent() == {"task": "none"}
    assert numbers("--release") == [[3], []]
    assert sent() == {"release": "1"}
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "DFXswiss/App", "--fields", "number,class")
    assert [repo["repo"] for repo in shown["repos"]] == ["dfxswiss/app"]
    assert shown["repos"][0]["pulls"] == [{"number": 7, "class": "merge_ready"}]
    assert sent() == {"repo": "DFXswiss/App"}
    assert "totals" not in shown
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "api", "--summary")
    assert code == 0, shown
    assert [repo["alias"] for repo in shown["repos"]] == ["api"]
    assert all("pulls" not in repo for repo in shown["repos"])
    # the hub's pages are followed to the end, and the tool says when it stopped before it
    repos(hub).page = 1
    assert numbers() == [[1, 2], [7]]
    monkeypatch.setattr(tool_repos, "PULL_PAGES", 2)
    _code, shown = tool.run("repo", "overview", "--org", org, "--fields", "number")
    assert ([item["number"] for item in shown["repos"][0]["pulls"]], shown["more"]) == ([1, 2], True)
    for bad in (
        ("--fields", "number,nope"),
        ("--fields", ","),
        ("--repo", "Not/An/Alias"),
        ("--repo", "Api"),
        ("--class", "ready"),
        ("--since", "yesterday"),
        ("--since", "2026-12-12T12:00:00"),
    ):
        assert tool.run("repo", "overview", "--org", org, *bad)[0] != 0


def test_repositories_without_an_alias_list_only_their_own_pull_requests(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A repository without an alias (`alias` null, as most core repositories) names nothing by it: it lists its own
    pull requests only, never those of another repository without one."""
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    docs = summary_repo(id="01a2742e-0000-7000-8000-0000000000a3", repo="dfxswiss/docs", alias=None, blocked=False)
    repos(hub).summaries[org]["repos"].append(docs)
    repos(hub).pulls.append(core_pull(8, repo="dfxswiss/docs", alias=None))
    code, shown = tool.run("repo", "overview", "--org", org, "--fields", "number")
    assert code == 0, shown
    assert {repo["repo"]: [item["number"] for item in repo["pulls"]] for repo in shown["repos"]} == {
        "dfxswiss/backend": [1, 2],
        "dfxswiss/app": [7],
        "dfxswiss/docs": [8],
    }


def test_repo_none_names_no_repository_without_an_alias(tool: Tool, hub: HubFake, account: User) -> None:
    """`--repo none` is an alias nobody has: a null alias never reads as the text `none`, also not with `--since`."""
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    repos(hub).changes = [
        {
            "id": uuid7(),
            "repo": "dfxswiss/app",
            "alias": None,
            "number": 7,
            "at": NOW,
            "kind": "opened",
            "from": None,
            "to": "open",
            "cause": "delivery",
            "delivery_seq": None,
        }
    ]
    for extra in ((), ("--summary",)):
        code, shown = tool.run("repo", "overview", "--org", org, "--repo", "none", *extra)
        assert code == 0, shown
        assert shown["repos"] == []
    since = ("--since", "2026-12-12T11:00:00Z")
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "none", *since)
    assert code == 0, shown
    assert shown["changes"] == []
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "dfxswiss/app", *since)
    assert [item["number"] for item in shown["changes"]] == [7]


def test_the_changes_since_a_time(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    org, _wg, _keys = place(hub, account)

    def change(at: str, kind: str, repo: str | None = "dfxswiss/backend", **extra: Any) -> dict[str, Any]:
        item = {"id": uuid7(), "repo": repo, "alias": None, "number": 5, "at": at, "kind": kind, "from": None}
        return {**item, "to": None, "cause": "delivery", "delivery_seq": None, **extra}

    repos(hub).changes = [
        change("2026-12-11T00:00:00.000Z", "opened"),
        change("2026-12-12T12:00:01.000Z", "opened", to="open"),
        change("2026-12-12T12:00:02.000Z", "class", **{"from": "waiting", "to": "red"}),
        change("2026-12-12T12:00:03.000Z", "merged", repo="dfxswiss/app", alias="app"),
    ]
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T13:00:00+01:00")
    assert code == 0, shown
    assert (shown["since"], shown["more"]) == (NOW, False)
    assert [request for request in hub.requests if request.path.endswith("/changes")][-1].query == {"since": NOW}
    assert shown["changes"][1] == {
        "at": "2026-12-12T12:00:02.000Z",
        "repo": "dfxswiss/backend",
        "alias": None,
        "number": 5,
        "kind": "class",
        "from": "waiting",
        "to": "red",
        "cause": "delivery",
        "url": "https://github.com/dfxswiss/backend/pull/5",
    }
    assert [item["kind"] for item in shown["changes"]] == ["opened", "class", "merged"]
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z", "--repo", "app")
    assert [item["kind"] for item in shown["changes"]] == ["merged"]
    # the hub's pages are followed with `after` to the end, and the tool says when it stopped before it
    repos(hub).page = 1
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z")
    assert ([item["kind"] for item in shown["changes"]], shown["more"]) == (["opened", "class", "merged"], False)
    monkeypatch.setattr(tool_repos, "CHANGE_PAGES", 2)
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z")
    assert (len(shown["changes"]), shown["more"]) == (2, True)


def test_a_watch_row_without_a_key_is_locked_and_a_broken_name_unverified(
    tool: Tool, hub: HubFake, account: User
) -> None:
    org, wg, _keys = place(hub, account)
    watched(tool, org, "Example-Org/Backend")
    repos(hub).watches.append(
        {
            "org": org,
            "id": uuid7(),
            "wg_id": wg,
            "epoch": 99,
            "sealed": "A" * 250 + "Q",
            "added_by": account.id,
            "added_at": NOW,
            "read_at": None,
            "read_error": None,
        }
    )
    code, listed = tool.run("repo", "watch", "list", "--org", org)
    assert code == 0, listed
    assert [item["locked"] for item in listed["watches"]] == [False, True]
    repos(hub).watches[1]["epoch"] = 1  # a key now, but the name does not open: named by nobody
    _code, listed = tool.run("repo", "watch", "list", "--org", org)
    assert [item["unverified"] for item in listed["watches"]] == [False, True]


def test_without_the_workgroup_key_nothing_is_added(tool: Tool, hub: HubFake, account: User, monkeypatch: Any) -> None:
    org, _wg, _keys = place(hub, account)
    monkeypatch.setattr(Account, "keys", lambda self, org: {})
    code, shown = tool.run("repo", "watch", "add", "--org", org, "a/b")
    assert code != 0
    assert (shown["error"], shown["reason"]) == ("hub_refused", "epoch_stale")
    assert repos(hub).watches == []


def first(hub: HubFake, pattern: str, answer: Any) -> None:
    """A route of the double that answers `answer` before the regular one."""
    hub.routes.insert(0, ("GET", pattern, lambda request, body, org: (200, answer)))


CORE = [
    {"id": f"01a2742e-0000-7000-8000-00000000000{n}", "repo": "dfxswiss/agent", "alias": None, "number": n}
    for n in (1, 2)
] + [{"id": "01a2742e-0000-7000-8000-000000000009", "repo": "dfxswiss/api", "alias": "api", "number": 9}]


def test_the_ignore_list_names_core_pull_requests_by_repository_and_number(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1035 amendment 1 as ADR-1137 re-keys it: `repo ignore add|remove|list` name a core pull request by its
    repository (or alias) and number, read no switch and open nothing."""
    org, _wg, _keys = place(hub, account)
    hub.features = {}
    repos(hub).core = [{**item, "title": f"Pull {item['number']}", "state": "open"} for item in CORE]
    code, added = tool.run("repo", "ignore", "add", "--org", org, "DFXswiss/Agent#1", "api#9")
    assert code == 0, added
    assert [item["pull"] for item in added["added"]] == ["DFXswiss/Agent#1", "api#9"]
    assert added["ignored_already"] == []
    assert [item["pull_id"] for item in repos(hub).ignores] == [CORE[0]["id"], CORE[2]["id"]]
    code, again = tool.run("repo", "ignore", "add", "--org", org, "dfxswiss/agent#1")
    assert (code, again["added"], [item["pull"] for item in again["ignored_already"]]) == (0, [], ["dfxswiss/agent#1"])
    code, listed = tool.run("repo", "ignore", "list", "--org", org)
    assert code == 0, listed
    assert [(item["repo"], item["number"], item["title"], item["url"]) for item in listed["ignores"]] == [
        ("dfxswiss/agent", 1, "Pull 1", "https://github.com/dfxswiss/agent/pull/1"),
        ("dfxswiss/api", 9, "Pull 9", "https://github.com/dfxswiss/api/pull/9"),
    ]
    # by its full name or its alias; one the user does not ignore ends nothing
    code, refused = tool.run("repo", "ignore", "remove", "--org", org, "api#9", "dfxswiss/agent#2")
    assert (code != 0, refused["error"]) == (True, "not_found")
    assert len(repos(hub).ignores) == 2
    code, removed = tool.run("repo", "ignore", "remove", "--org", org, "Dfxswiss/Agent#1", "dfxswiss/api#9")
    assert code == 0, removed
    assert [item["pull"] for item in removed["removed"]] == ["Dfxswiss/Agent#1", "dfxswiss/api#9"]
    assert repos(hub).ignores == []
    # a pull request the hub does not keep is the hub's refusal; a malformed one is refused before a request
    code, refused = tool.run("repo", "ignore", "add", "--org", org, "dfxswiss/agent#77")
    assert (code != 0, refused["error"]) == (True, "hub_refused")
    sent = len(hub.requests)
    for bad in ("dfxswiss/agent", "dfxswiss/agent#x", "dfxswiss/agent#0", "Api#1", "-x/y#1", "a/b#01"):
        assert tool.run("repo", "ignore", "add", "--org", org, bad)[0] != 0
        assert tool.run("repo", "ignore", "remove", "--org", org, bad)[0] != 0
    assert not [request for request in hub.requests[sent:] if "/pulls/ignores" in request.path]


def test_the_ignore_list_refuses_answers_outside_the_shape(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _keys = place(hub, account)
    for answer in ({"ignores": ["x"]}, {"ignores": None}, {}):
        first(hub, r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/ignores", answer)
        assert tool.run("repo", "ignore", "list", "--org", org)[0] != 0
        assert tool.run("repo", "ignore", "remove", "--org", org, "dfxswiss/agent#1")[0] != 0
        hub.routes.pop(0)


def test_answers_outside_the_shape_are_refused(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    summary = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/summary"
    answers: tuple[dict[str, Any], ...] = ({"repos": None}, {"repos": ["x"]}, {})
    for answer in answers:
        first(hub, summary, answer)
        assert tool.run("repo", "overview", "--org", org, "--summary")[0] != 0
        hub.routes.pop(0)
    pulls = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls"
    answers = ({"pulls": None}, {"pulls": ["x"]}, {"pulls": [{**core_pull(1), "number": "1"}]}, {})
    for answer in answers:
        first(hub, pulls, answer)
        assert tool.run("repo", "overview", "--org", org)[0] != 0
        hub.routes.pop(0)
    changes = r"/v1/orgs/(?P<org>[0-9a-f-]+)/pulls/changes"
    answers = ({"changes": None}, {"changes": ["x"]})
    for answer in answers:
        first(hub, changes, answer)
        assert tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T12:00:00Z")[0] != 0
        hub.routes.pop(0)
    first(hub, r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", {"watches": ["x"]})
    assert tool.run("repo", "watch", "list", "--org", org)[0] != 0
