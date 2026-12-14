"""`pr who` (ADR-930, `agent_platform.prwho`) and the one read of `involvement.read` against the hub double: the
person, the task and the session that made a pull request and the other tasks, without `--wg`, in one hub read; an
agent owner named by its person; a person who sees only the workgroups they read; a pull request made outside the
platform answered with its GitHub author (every answer form of GitHub); an older hub; answers that do not verify."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_platform import involvement, prwho
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import AGENT, USER, Principal

from .conftest import Tool
from .fakes.pulls import device_involvement, device_link, index
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader

PULL = ("Octo/Repo", 919)
REF = "https://github.com/Octo/Repo/pull/919"


def at(minute: int) -> str:
    return f"2026-12-11T10:{minute:02d}:00.000Z"


def session(task_session: str, parent: str | None = None) -> dict[str, Any]:
    return {
        "session_id": task_session,
        "parent_session_id": parent,
        "depth": 0 if parent is None else 1,
        "state": "working",
        "model_id": "claude-opus-5-5",
        "created_at": at(0),
        "ended_at": None,
    }


class GitHub:
    """GitHub's public API as a double: the requests it got; it answers the first of `answers` (a response or an
    error), by default a pull request whose author is `octo-author`."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answers: list[Any] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        found = self.answers[0] if self.answers else httpx.Response(200, json={"user": {"login": "octo-author"}})
        if isinstance(found, Exception):
            raise found
        return found


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    double = GitHub()
    monkeypatch.setattr(prwho, "TRANSPORT", httpx.MockTransport(double.handle))
    return double


def made(tool: Tool, hub: HubFake, account: User, wg: str) -> tuple[str, str, str, str]:
    """Task A's session opens the pull request (link and row), task B pushes to it: `(a, a_main, b, b_main)`."""
    first, second = new_task(tool, wg), new_task(tool, wg, "Finish it")
    main, other = uuid7(), uuid7()
    index(hub).sessions = {first: [session(main)], second: [session(other)]}
    device_link(hub, account, first, *PULL, session=main)
    device_involvement(hub, account, first, PULL, "created", session=main, at=at(1))
    device_involvement(hub, account, second, PULL, "pushed", session=other, at=at(2))
    return first, main, second, other


def test_who_names_the_person_the_task_and_the_session_in_one_read(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    org, wg, _device = assign_device(tool, hub, account)
    first, main, second, other = made(tool, hub, account, wg)
    before = len(hub.bodies)
    code, found = tool.run("pr", "who", REF)
    assert code == 0, found
    assert index(hub).who_calls == 1  # one read for every workgroup and epoch, no read per workgroup
    assert (found["repo"], found["number"], found["made_on_platform"]) == ("Octo/Repo", 919, True)
    creator = found["creator"]
    number = hub.tasks[first]["task"]["number"]
    assert {key: creator[key] for key in ("task_id", "number", "handle", "title", "state", "org_id", "wg_id")} == {
        "task_id": first,
        "number": number,
        "handle": f"#{number}",
        "title": "Fix the login bug",
        "state": "working",
        "org_id": org,
        "wg_id": wg,
    }
    assert (creator["role"], creator["session_id"], creator["at"]) == ("created", main, at(1))
    assert creator["url"] == f"{hub.origin}/o/{org}/t/{first}"  # the task's page (`agent_platform.weblinks`)
    person = creator["person"]
    assert (person["user_id"], person["you"], person["verified"]) == (account.id, True, True)
    assert (person["owner_id"], person["owner_kind"]) == (account.id, "user")
    [also] = found["others"]
    assert also["url"] == f"{hub.origin}/o/{org}/t/{second}"
    assert (also["task_id"], also["title"], also["roles"], also["sessions"]) == (
        second,
        "Finish it",
        ["pushed"],
        [other],
    )
    assert found["github_author"] is None  # made on the platform: GitHub is not asked
    assert github.asked == []
    assert found["answer"].startswith(f"{person['name'] or 'user ' + account.id} (you) made it with task #{number}")
    assert f"session {main}." in found["answer"]
    assert f'Also took part: task #{also["number"]} "Finish it" (working)' in found["answer"]
    assert (found["unread"], found["unverified"], found["truncated"]) == ([], 0, False)
    # the hub never saw the repository or the number
    assert b"Octo" not in b"".join(hub.bodies[before:])
    # `pr show` names the same person, number and title on each task
    shown = tool.run("pr", "show", REF, "--no-status")[1]
    tasks = {task["task_id"]: task for task in shown["involved"]["tasks"]}
    assert tasks[first]["person"] == person
    assert (tasks[first]["number"], tasks[first]["title"]) == (number, "Fix the login bug")
    assert shown["involved"]["unread"] == []


def test_an_agent_owner_names_its_person_and_an_adopted_pull_request(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    main = uuid7()
    device_involvement(hub, account, task, PULL, "adopted", session=main, at=at(1))
    agent = uuid7()
    hub.tasks[task]["task"]["owner_id"] = agent
    index(hub).agent_owners[agent] = account.id
    found = tool.run("pr", "who", "Octo/Repo#919")[1]
    person = found["creator"]["person"]
    # the hub names the person behind the agent; the organization's log does not know that agent: not verified
    assert (person["user_id"], person["owner_id"], person["owner_kind"], person["verified"]) == (
        account.id,
        agent,
        "agent",
        False,
    )
    assert found["creator"]["role"] == "adopted"
    assert "as the hub names the owner took it over (adopted) with task" in found["answer"]
    assert found["others"] == []


class _Log:
    def __init__(self, principals: dict[str, Principal]) -> None:
        self.state = SimpleNamespace(principals=principals)


class _Account:
    """The parts of an account `involvement._person` reads: the verified log and the profile names of the org."""

    user_id = "01a264a0-0000-7000-8000-000000000001"

    def __init__(self, principals: dict[str, Principal]) -> None:
        self.log = _Log(principals)
        self.reads = 0

    def org_log(self, org: str) -> _Log:
        return self.log

    def names(self, org: str) -> SimpleNamespace:
        self.reads += 1
        return SimpleNamespace(members={self.user_id: "Alice"})


def test_the_log_confirms_an_agent_owner_of_its_person() -> None:
    person, agent, stranger = _Account.user_id, uuid7(), uuid7()
    principals = {
        person: Principal(person, USER, "member", "k", "s", 1),
        agent: Principal(agent, AGENT, "agent", "k", "s", 2, parent=person),
    }
    account = _Account(principals)
    names: dict[str, dict[str, str]] = {}
    owner = {"owner_id": agent, "owner_kind": "agent", "person_id": person}
    found = involvement._person(account, "org", owner, names)  # type: ignore[arg-type]
    assert found == {
        "user_id": person,
        "name": "Alice",
        "you": True,
        "verified": True,
        "owner_id": agent,
        "owner_kind": "agent",
    }
    # the hub names another person than the log, or an owner of another kind: not verified; the names are read once
    assert involvement._person(account, "org", {**owner, "person_id": stranger}, names)["verified"] is False  # type: ignore[arg-type,index]
    assert involvement._person(account, "org", {**owner, "owner_kind": "user"}, names)["verified"] is False  # type: ignore[arg-type,index]
    user = {"owner_id": person, "owner_kind": "user", "person_id": person}
    assert involvement._person(account, "org", user, names)["verified"] is True  # type: ignore[arg-type,index]
    assert account.reads == 1


def test_a_person_sees_only_the_workgroups_they_read(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, github: GitHub
) -> None:
    bob_tool, bob, org, research = reader(tool, hub, tmp_path)
    hidden = str(tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Board")[1]["wg_id"])
    seen, secret = new_task(tool, research, "Research it"), new_task(tool, hidden, "Board matter")
    device_involvement(hub, account, seen, PULL, "pushed", session=uuid7(), at=at(1))
    device_link(hub, account, secret, *PULL, session=uuid7())
    device_involvement(hub, account, secret, PULL, "created", session=uuid7(), at=at(2))
    # the owner reads both: the hidden task made it
    mine = tool.run("pr", "who", REF)[1]
    assert mine["creator"]["task_id"] == secret
    assert [task["task_id"] for task in mine["others"]] == [seen]
    # Bob reads only Research: the hidden task and its person never reach him, so GitHub names the author
    code, found = bob_tool.run("pr", "who", REF)
    assert code == 0, found
    assert (found["made_on_platform"], found["creator"]) == (False, None)
    assert [task["task_id"] for task in found["others"]] == [seen]
    assert secret not in str(found)
    assert "Board matter" not in str(found)
    assert found["others"][0]["person"]["user_id"] == account.id
    assert found["github_author"] == {"login": "octo-author", "error": None}
    assert len(github.asked) == 1
    assert github.asked[0].url.path == "/repos/Octo/Repo/pulls/919"
    assert "Authorization" not in github.asked[0].headers
    # Bob is never told that nobody on the platform made it: only that nobody in the workgroups he reads did
    assert found["answer"].startswith(
        "No platform session in the workgroups you read made this pull request; GitHub names its author: octo-author."
    )
    assert bob.id != account.id


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(404, json={"message": "Not Found"}), "not_found"),
        (httpx.Response(429, json={"message": "Too Many Requests"}), "rate_limited"),
        (
            httpx.Response(403, json={"message": "API rate limit exceeded"}, headers={"x-ratelimit-remaining": "0"}),
            "rate_limited",
        ),
        (
            httpx.Response(403, json={"message": "Forbidden"}, headers={"x-ratelimit-remaining": "42"}),
            "response_invalid",
        ),
        (httpx.Response(500, text="boom"), "response_invalid"),
        (httpx.Response(200, text="not json"), "response_invalid"),
        (httpx.Response(200, json={"user": None}), "response_invalid"),
        (httpx.Response(200, json={"user": {"login": ""}}), "response_invalid"),
        (httpx.Response(200, json=[]), "response_invalid"),
        (httpx.ConnectError("refused"), "unreachable"),
    ],
)
def test_a_pull_request_made_outside_the_platform(
    tool: Tool, hub: HubFake, account: User, github: GitHub, *, answer: Any, error: str
) -> None:
    assign_device(tool, hub, account)
    github.answers.append(answer)
    found = tool.run("pr", "who", REF)[1]
    assert (found["made_on_platform"], found["creator"], found["others"]) == (False, None, [])
    assert found["github_author"] == {"login": None, "error": error}
    assert found["answer"] == f"{prwho.NONE_HERE}; its author on GitHub could not be read ({error})."


def test_the_github_address_comes_from_the_environment(tool: Tool, hub: HubFake, account: User, github: GitHub) -> None:
    assign_device(tool, hub, account)
    tool.run("pr", "who", REF, env={"AGENT_PLATFORM_GITHUB_API_URL": "http://127.0.0.1:9/api/"})
    assert str(github.asked[0].url) == "http://127.0.0.1:9/api/repos/Octo/Repo/pulls/919"


def test_an_older_hub_is_read_one_workgroup_at_a_time(tool: Tool, hub: HubFake, account: User, github: GitHub) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    first, main, _second, _other = made(tool, hub, account, wg)
    index(hub).older_who = True
    found = tool.run("pr", "who", REF)[1]
    # the task and session come from the workgroup route; the hub names no person, the title comes from the workgroup
    creator = found["creator"]
    assert (creator["task_id"], creator["session_id"], creator["title"]) == (first, main, "Fix the login bug")
    assert (creator["person"], creator["number"], creator["handle"]) == (None, None, None)
    assert found["answer"].startswith(
        f'an unknown person (the hub names none) made it with task {first} "Fix the login'
    )
    # a hub before ADR-650: the link alone
    index(hub).older = True
    assert tool.run("pr", "who", REF)[1]["creator"]["task_id"] == first


def test_many_tags_are_read_in_several_reads(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    made(tool, hub, account, wg)
    tool.run("wg", "create", "--session-vm-cpus", "4", "--org", _org, "--name", "Second")
    monkeypatch.setattr(involvement, "PLACES_MAX", 1)
    found = tool.run("pr", "who", REF)[1]
    assert found["made_on_platform"] is True
    assert index(hub).who_calls == 2  # two workgroups of one epoch each, one tag per read
    # no workgroup or epoch: nothing is asked
    assert involvement.answered(None, []) == ([], {}, [])  # type: ignore[arg-type]


def test_answers_that_do_not_verify_are_left_out(tool: Tool, hub: HubFake, account: User, github: GitHub) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    first, _main, second, _other = made(tool, hub, account, wg)
    other_task_title: dict[str, Any] = {}

    def edit(answer: dict[str, Any]) -> dict[str, Any]:
        rows = {row["task_id"]: row for row in answer["tasks"]}
        other_task_title["item"] = rows[second]["title"]
        place = answer["places"][0]
        stranger = {**place, "wg_id": uuid7()}  # a place nobody asked for
        broken = [
            {**rows[first], "title": rows[second]["title"], "person_id": "x", "number": True},  # another task's title
            {**rows[second], "title": None, "owner_kind": "device"},
            {"task_id": "x"},
            "x",
        ]
        # values of another form: no place, and the command does not fail
        odd = [{**place, "wg_id": [1]}, {**place, "epoch": {"x": 1}}, {**place, "tag": [place["tag"]]}]
        return {"places": [place, stranger, {**place, "answer": "x"}, *odd], "tasks": broken, "unread": "x"}

    index(hub).who_edit = edit
    found = tool.run("pr", "who", REF)[1]
    creator = found["creator"]
    assert (creator["task_id"], creator["title"], creator["person"], creator["number"]) == (first, None, None, None)
    [also] = found["others"]
    assert (also["title"], also["person"]) == (None, None)
    assert found["unread"] == []
    assert other_task_title["item"]["event"]["header"]["task"] == second

    def unopenable(answer: dict[str, Any]) -> dict[str, Any]:
        for row in answer["tasks"]:
            row["title"] = {"scope_seq": 1, "received_at": at(0), "event": {"header": {}}}
            row["wg_id"] = row["wg_id"] if row["task_id"] == first else uuid7()  # another place: the old titles
        answer["unread"] = [uuid7()]
        return answer

    index(hub).who_edit = unopenable
    found = tool.run("pr", "who", REF)[1]
    assert (found["creator"]["title"], found["others"][0]["title"]) == (None, "Finish it")
    assert len(found["unread"]) == 1
    # a hub that refuses the read otherwise fails the command
    index(hub).who_edit = None
    hub.hooks[("GET", "/v1/me/pr-involvement")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "who", REF)[1]["hub_error"] == "forbidden"
