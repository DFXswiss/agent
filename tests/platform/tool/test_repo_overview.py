"""The repository overview in the agent tool (ADR-1035 section 8): `repo watch add|list|remove` seal and open the names
under the workgroup key, `repo overview` prints every repository with its pull requests from one read - opened with
the user's keys, filtered and cut to the asked fields, a summary, the release pull requests, the changes since a time -
against the hub double. Rows the user cannot open are `locked`; answers outside the API shape are refused."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import repos as tool_repos
from agent_platform.account import Account
from agent_runner.crypto import repos as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .fakes.repo_overview import COUNTS, repos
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
    """ADR-1035 section 9: with the hub's switch off every `repo` command says so before a route is asked."""
    org, _wg, _keys = place(hub, account)
    hub.features = features
    for argv in (
        ("repo", "overview", "--org", org),
        ("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z"),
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


def pull(keys: dict[str, bytes], watch: str, repo: str, number: int, **changes: Any) -> dict[str, Any]:
    body = {
        "author": changes.pop("author", "someone"),
        "base": "develop",
        "head": f"feature/{number}",
        "number": number,
        "repo": repo,
        "title": f"Change {number}",
        "updated_at": NOW,
    }
    tag, sealed, _fp = crypto.seal_pull(keys, watch_id=watch, epoch=1, body=body)
    item = {
        "tag": tag,
        "state": "open",
        "class": "ready",
        "draft": False,
        "release": False,
        "counted": True,
        "ci": "success",
        "mergeable": "clean",
        "review": "approved",
        "epoch": 1,
        "sealed": sealed,
        "changed_at": NOW,
        "task": None,
    }
    item.update(changes)
    return item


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


def test_the_overview_prints_every_repository_from_one_read(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, keys = place(hub, account)
    ids = watched(tool, org, "Example-Org/Backend", "Example-Org/App")
    backend, app = ids["Example-Org/Backend"], ids["Example-Org/App"]
    living = {"id": uuid7(), "number": 4, "state": "working", "living": True}
    counts = dict.fromkeys(COUNTS, 1)
    repos(hub).state[backend] = {
        "private": False,
        "branches": {"develop": "failure", "staging": "success", "main": None},
        "counts": counts,
        "pulls": [
            pull(keys, backend, "Example-Org/Backend", 1, task=living),
            pull(keys, backend, "Example-Org/Backend", 2, **{"class": "draft", "draft": True}, author="other"),
            pull(keys, backend, "Example-Org/Backend", 3, **{"class": "release", "release": True, "counted": False}),
            {**pull(keys, backend, "Example-Org/Backend", 9), "sealed": "A" * 300},  # does not open: left out
        ],
    }
    repos(hub).state[app] = {"counts": counts, "pulls": [pull(keys, app, "Example-Org/App", 7)]}
    code, shown = tool.run("repo", "overview", "--org", org)
    assert code == 0, shown
    assert shown["totals"] == dict.fromkeys(COUNTS, 2)
    assert shown["blocked"] == 1
    first = shown["repos"][0]
    assert (first["repo"], first["blocked"], first["locked"], first["counts"]) == (
        "Example-Org/Backend",
        True,
        False,
        counts,
    )
    assert [item["number"] for item in first["pulls"]] == [1, 2]
    assert first["pulls"][0] == {
        "number": 1,
        "title": "Change 1",
        "author": "someone",
        "draft": False,
        "head": "feature/1",
        "base": "develop",
        "class": "ready",
        "mergeable": "clean",
        "ci": "success",
        "review": "approved",
        "updated_at": NOW,
        "url": "https://github.com/Example-Org/Backend/pull/1",
        # the pull request's task with the link of its page (`agent_platform.weblinks`)
        "task": {**living, "url": f"{hub.origin}/o/{org}/t/{living['id']}"},
    }
    assert first["pulls"][1]["task"] is None  # a pull request without a task names none
    # filters of what the hub sent, the asked fields, one repository, a summary, the release pull requests
    code, shown = tool.run("repo", "overview", "--org", org, "--class", "draft", "--fields", "number,author")
    assert shown["repos"][0]["pulls"] == [{"number": 2, "author": "other"}]
    assert shown["repos"][1]["pulls"] == []
    code, shown = tool.run("repo", "overview", "--org", org, "--author", "OTHER", "--fields", "number")
    assert [repo["pulls"] for repo in shown["repos"]] == [[{"number": 2}], []]
    code, shown = tool.run("repo", "overview", "--org", org, "--no-task", "--fields", "number")
    assert [repo["pulls"] for repo in shown["repos"]] == [[{"number": 2}], [{"number": 7}]]
    code, shown = tool.run("repo", "overview", "--org", org, "--repo", "example-org/app", "--fields", "number")
    assert [repo["repo"] for repo in shown["repos"]] == ["Example-Org/App"]
    assert "totals" not in shown
    code, shown = tool.run("repo", "overview", "--org", org, "--summary")
    assert all("pulls" not in repo for repo in shown["repos"])
    assert len(shown["repos"]) == 2
    code, shown = tool.run("repo", "overview", "--org", org, "--release", "--fields", "number,class")
    assert shown["repos"][0]["pulls"] == [{"number": 3, "class": "release"}]
    for bad in (("--fields", "number,nope"), ("--fields", ","), ("--repo", "no-slash"), ("--since", "yesterday")):
        assert tool.run("repo", "overview", "--org", org, *bad)[0] != 0
    assert tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T12:00:00")[0] != 0


def test_a_row_without_a_key_is_locked_and_a_broken_name_refused(tool: Tool, hub: HubFake, account: User) -> None:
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
    code, shown = tool.run("repo", "overview", "--org", org)
    assert code == 0, shown
    assert [(repo["repo"], repo["locked"], repo["pulls"]) for repo in shown["repos"]] == [
        ("Example-Org/Backend", False, []),
        (None, True, []),
    ]
    code, listed = tool.run("repo", "watch", "list", "--org", org)
    assert [item["locked"] for item in listed["watches"]] == [False, True]
    repos(hub).watches[1]["epoch"] = 1  # a key now, but the name does not open: named by nobody, counted
    code, shown = tool.run("repo", "overview", "--org", org)
    assert code == 0, shown
    assert [(repo["repo"], repo["locked"], repo["unverified"]) for repo in shown["repos"]][1] == (None, False, True)
    code, listed = tool.run("repo", "watch", "list", "--org", org)
    assert [item["unverified"] for item in listed["watches"]] == [False, True]


def test_the_changes_since_a_time(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    org, _wg, keys = place(hub, account)
    ids = watched(tool, org, "Example-Org/Backend", "Example-Org/App")
    backend, app = ids["Example-Org/Backend"], ids["Example-Org/App"]
    opened = pull(keys, backend, "Example-Org/Backend", 5)
    repos(hub).changes = [
        {
            "id": uuid7(),
            "watch_id": backend,
            "at": "2026-12-12T12:00:01.000Z",
            "kind": "opened",
            "from": None,
            "to": "ready",
            "tag": opened["tag"],
            "epoch": 1,
            "sealed": opened["sealed"],
        },
        {
            "id": uuid7(),
            "watch_id": backend,
            "at": "2026-12-12T12:00:02.000Z",
            "kind": "class",
            "from": "ready",
            "to": "red",
            "tag": opened["tag"],
            "epoch": 1,
            "sealed": "A" * 300,
        },
        {
            "id": uuid7(),
            "watch_id": app,
            "at": "2026-12-12T12:00:03.000Z",
            "kind": "branch",
            "from": "success",
            "to": "failure",
            "branch": "develop",
        },
        {
            "id": uuid7(),
            "watch_id": app,
            "at": "2026-12-11T00:00:00.000Z",
            "kind": "branch",
            "from": None,
            "to": "success",
            "branch": "main",
        },
    ]
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T13:00:00+01:00")
    assert code == 0, shown
    assert shown["since"] == NOW
    assert shown["more"] is False
    assert shown["changes"] == [
        {
            "at": "2026-12-12T12:00:01.000Z",
            "repo": "Example-Org/Backend",
            "kind": "opened",
            "from": None,
            "to": "ready",
            "number": 5,
            "title": "Change 5",
            "url": "https://github.com/Example-Org/Backend/pull/5",
        },
        {
            "at": "2026-12-12T12:00:02.000Z",
            "repo": "Example-Org/Backend",
            "kind": "class",
            "from": "ready",
            "to": "red",
            "number": None,
            "title": None,
            "url": None,
        },
        {
            "at": "2026-12-12T12:00:03.000Z",
            "repo": "Example-Org/App",
            "kind": "branch",
            "from": "success",
            "to": "failure",
            "branch": "develop",
        },
    ]
    code, shown = tool.run(
        "repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z", "--repo", "Example-Org/App"
    )
    assert [item["kind"] for item in shown["changes"]] == ["branch"]
    # the hub's pages are followed to the end, and the tool says when it stopped before it
    repos(hub).page = 1
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z")
    assert ([item["kind"] for item in shown["changes"]], shown["more"]) == (["opened", "class", "branch"], False)
    monkeypatch.setattr(tool_repos, "CHANGE_PAGES", 2)
    code, shown = tool.run("repo", "overview", "--org", org, "--since", "2026-12-12T11:00:00Z")
    assert (len(shown["changes"]), shown["more"]) == (2, True)


def test_a_locked_row_names_no_pull_request(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, keys = place(hub, account)
    watch = uuid7()
    repos(hub).watches.append(
        {
            "org": org,
            "id": watch,
            "wg_id": wg,
            "epoch": 99,
            "sealed": "A" * 250 + "Q",
            "added_by": account.id,
            "added_at": NOW,
            "read_at": None,
            "read_error": None,
        }
    )
    repos(hub).state[watch] = {"counts": dict.fromkeys(COUNTS, 0), "pulls": [pull(keys, watch, "a/b", 1)]}
    code, shown = tool.run("repo", "overview", "--org", org)
    assert code == 0
    assert shown["repos"][0]["pulls"] == []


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
    watched(tool, org, "Example-Org/Backend")
    overview = r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-overview"
    for answer in ({"repos": None}, {"repos": ["x"]}, {"changes": None}, {"changes": ["x"]}):
        first(hub, overview, answer)
        arguments = ("--since", "2026-12-12T12:00:00Z") if "changes" in answer else ()
        assert tool.run("repo", "overview", "--org", org, *arguments)[0] != 0
        hub.routes.pop(0)
    first(hub, r"/v1/orgs/(?P<org>[0-9a-f-]+)/repo-watches", {"watches": ["x"]})
    assert tool.run("repo", "watch", "list", "--org", org)[0] != 0
