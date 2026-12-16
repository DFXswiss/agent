"""`pr responsible` (PR-LIST-OPEN, `agent_platform.prwho.pr_responsible`, `involvement.responsible`) against the hub
double: the task that created the pull request first with its number, title and link, the others below it; the
responsible person - the task's assignee, else who opened the task, an agent account resolved to its person; never an
unknown person (an explicit `person_error`); a pull request without a linked task said explicitly; tasks of a
workgroup the user does not read never named; one hub read, no device and no GitHub request."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import involvement, prwho
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import AGENT, DEVICE, USER, Principal

from .conftest import Tool
from .fakes.pulls import device_involvement, device_link, index
from .fakes.sessions import device_event
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader
from .test_pr_who import PULL, REF, GitHub, at, github, made

__all__ = ["github"]


def opener_of(hub: HubFake, task: str) -> str:
    """The signed author of the task's first `task.meta` event in the double."""
    row = hub.tasks[task]["task"]
    return next(
        str(item["event"]["header"]["author"])
        for item in hub.events[row["wg_id"]]
        if item["event"]["header"]["kind"] == "task.meta" and item["event"]["header"]["task"] == task
    )


def test_the_creating_task_and_who_opened_it_lead_and_the_others_follow(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    org, wg, _device = assign_device(tool, hub, account)
    first, _main, second, _other = made(tool, hub, account, wg)
    before = len(hub.requests)
    code, found = tool.run("pr", "responsible", REF)
    assert code == 0, found
    assert index(hub).who_calls == 1
    asked = [request.path for request in hub.requests[before:]]
    assert not any(path.startswith("/v1/device-requests") or "/requests" in path for path in asked), asked
    assert github.asked == []  # no GitHub read, also not for the others
    number = hub.tasks[first]["task"]["number"]
    task = found["task"]
    assert (found["linked"], task["task_id"], task["number"], task["handle"], task["title"]) == (
        True,
        first,
        number,
        f"#{number}",
        "Fix the login bug",
    )
    assert task["url"].endswith(f"/o/{org}/t/{first}")
    # nobody is assigned: the person who opened the task - the tool's agent account, resolved to its person
    author = opener_of(hub, first)
    person = found["person"]
    assert (person["user_id"], person["you"], person["rule"]) == (account.id, True, "opener")
    assert person["via"] == (None if author == account.id else author)
    assert found["person_error"] is None
    [other] = found["others"]
    assert (other["task_id"], other["title"], other["roles"]) == (second, "Finish it", ["pushed"])
    assert (other["person"]["user_id"], other["person_error"]) == (account.id, None)
    assert found["answer"] == (
        f'Task #{number} "Fix the login bug" ({task["url"]}); responsible: {person["name"] or "user " + account.id}'
        " (you) (opened the task)."
    )


def test_each_read_goes_to_the_hub_once(tool: Tool, hub: HubFake, account: User, github: GitHub) -> None:
    """The command sends no request twice (owner order of 2026-12-16, E-87): the organization's profile events, which
    the involved tasks' persons and the responsible person both need, are read once (`involvement.read` fills the
    command's one cache of names); the rest are the reads it uses - the user's organizations, the logs, the wraps and
    the one read of the pull request."""
    _org, wg, _device = assign_device(tool, hub, account)
    made(tool, hub, account, wg)
    before = len(hub.requests)
    code, found = tool.run("pr", "responsible", REF)
    assert code == 0, found
    assert found["person"] is not None
    assert found["others"][0]["person"] is not None
    asked = [
        (
            request.method,
            request.path,
            tuple(sorted(request.query.items())),
            tuple(sorted((key, tuple(values)) for key, values in request.lists.items())),
        )
        for request in hub.requests[before:]
    ]
    doubled = sorted({item for item in asked if asked.count(item) > 1})
    assert doubled == [], asked
    profiles = [item for item in asked if item[1].endswith("/events") and "member.profile" in str(item[2:])]
    assert len(profiles) == 1, asked


def test_the_assignee_wins_and_an_agent_assignee_names_its_person(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, github: GitHub
) -> None:
    _bob_tool, bob, _org, wg = reader(tool, hub, tmp_path)
    first, _main, _second, _other = made(tool, hub, account, wg)
    hub.tasks[first]["task"]["assignee_id"] = bob.id
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["person"]["user_id"], found["person"]["rule"], found["person"]["via"]) == (bob.id, "assignee", None)
    assert found["person"]["you"] is False
    assert "(assignee)" in found["answer"]
    # (an agent account as the assignee or opener: `test_the_rule_...` below)
    # an assignee the log does not know is reported, never shown as unknown
    hub.tasks[first]["task"]["assignee_id"] = uuid7()
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["person"], found["person_error"]) == (None, "assignee_unresolved")
    assert "NOT RESOLVED (assignee_unresolved) - please report this" in found["answer"]


def test_a_first_title_a_device_signed_is_skipped_on_the_real_path(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    """Review 2: the opener rule through the real verification - the task's first `task.meta` is signed by a device
    (it captured the task), the next one by the user's tool: the device is skipped and the person is named."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg, "Captured work")
    device_involvement(hub, account, task, PULL, "created", session=uuid7(), at=at(1))
    stored = hub.events[wg]
    titles = [i for i, item in enumerate(stored) if item["event"]["header"]["kind"] == "task.meta"]
    device_event(hub, account, device, "task.meta", {"title": "Captured by the device"}, wg=wg, task=task)
    # the device's title is the task's first one in the double (it captured the task before the tool named it)
    stored.insert(titles[0], stored.pop())
    assert opener_of(hub, task) == device
    found = tool.run("pr", "responsible", REF)[1]
    assert found["task"]["task_id"] == task
    person = found["person"]
    assert (person["user_id"], person["rule"], found["person_error"]) == (account.id, "opener", None)
    assert person["via"] in (None, opener_of_person(hub, task))
    # only the device's title: reported, never a device as the person
    hub.events[wg] = [
        item
        for item in stored
        if not (item["event"]["header"]["kind"] == "task.meta" and item["event"]["header"]["author"] != device)
    ]
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["person"], found["person_error"]) == (None, "opener_unresolved")


def opener_of_person(hub: HubFake, task: str) -> str:
    """The author of the task's first `task.meta` event that a device did not sign (the tool's agent or the user)."""
    row = hub.tasks[task]["task"]
    devices = set(hub.platform_devices)
    return next(
        str(item["event"]["header"]["author"])
        for item in hub.events[row["wg_id"]]
        if item["event"]["header"]["kind"] == "task.meta"
        and item["event"]["header"]["task"] == task
        and item["event"]["header"]["author"] not in devices
    )


def test_a_link_without_a_creating_session_and_no_linked_task(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    # nothing at all: said explicitly, no GitHub read
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["linked"], found["task"], found["person"], found["others"]) == (False, None, None, [])
    assert found["answer"] == "No task of the workgroups you read is linked to this pull request."
    # a task only pushed to it: still no linked task, the task is listed
    pusher = new_task(tool, wg, "Push it")
    device_involvement(hub, account, pusher, PULL, "pushed", session=uuid7(), at=at(1))
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["linked"], [task["task_id"] for task in found["others"]]) == (False, [pusher])
    # a person's link makes its task the responsible one
    linked = new_task(tool, wg, "Own it")
    assert tool.run("pr", "link", REF, "--task", linked)[0] == 0
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["linked"], found["task"]["task_id"]) == (True, linked)
    assert [task["task_id"] for task in found["others"]] == [pusher]
    assert github.asked == []


def test_the_responsible_task_is_the_creating_one_then_a_devices_link_then_a_persons() -> None:
    """A pull request has one link per workgroup; across workgroups the creating session's task leads, else a
    device's link (the creating task, ADR-084 section 1), else a person's link."""
    made_entry = {"role": "created", "session_id": uuid7(), "task_id": "made"}
    person_link = {"origin": "person", "task_id": "linked", "created_at": "2026-12-12T08:00:00.000Z"}
    device = {"origin": "device", "task_id": "device", "created_at": "2026-12-12T10:00:00.000Z"}
    pick = prwho._responsible_task
    assert (
        pick(
            {
                "entries": [{"role": "pushed", "session_id": uuid7(), "task_id": "p"}, made_entry],
                "links": [person_link, device],
            }
        )
        == "made"
    )
    assert pick({"entries": [{**made_entry, "session_id": None}], "links": [person_link, device]}) == "device"
    assert pick({"entries": [], "links": [person_link]}) == "linked"
    # two device links (two workgroups or epochs): the oldest, whatever the order of the places - as the web client
    newer = {"origin": "device", "task_id": "newer", "created_at": "2026-12-12T11:00:00.000Z"}
    older = {"origin": "device", "task_id": "older", "created_at": "2026-12-12T09:00:00.000Z"}
    assert pick({"entries": [], "links": [newer, older]}) == "older"
    assert pick({"entries": [], "links": [older, newer]}) == "older"
    # and two persons' links likewise; a device's link still comes before an older person's
    early_person = {"origin": "person", "task_id": "early", "created_at": "2026-12-12T08:00:00.000Z"}
    late_person = {"origin": "person", "task_id": "late", "created_at": "2026-12-12T12:00:00.000Z"}
    assert pick({"entries": [], "links": [late_person, early_person]}) == "early"
    assert pick({"entries": [], "links": [early_person, newer]}) == "newer"
    assert pick({"entries": [{"role": "pushed", "session_id": uuid7(), "task_id": "p"}], "links": []}) is None


def test_a_task_of_a_workgroup_the_user_does_not_read_is_never_named(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, github: GitHub
) -> None:
    bob_tool, _bob, org, research = reader(tool, hub, tmp_path)
    hidden = str(tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Board")[1]["wg_id"])
    seen, secret = new_task(tool, research, "Research it"), new_task(tool, hidden, "Board matter")
    device_involvement(hub, account, seen, PULL, "pushed", session=uuid7(), at=at(1))
    device_link(hub, account, secret, *PULL, session=uuid7())
    device_involvement(hub, account, secret, PULL, "created", session=uuid7(), at=at(2))
    assert tool.run("pr", "responsible", REF)[1]["task"]["task_id"] == secret  # the owner reads both
    code, found = bob_tool.run("pr", "responsible", REF)
    assert code == 0, found
    assert (found["linked"], [task["task_id"] for task in found["others"]]) == (False, [seen])
    assert secret not in str(found)
    assert "Board matter" not in str(found)
    assert found["unread"] == []  # the tool never names a workgroup Bob does not read


def test_an_older_hub_names_why_there_is_no_person(tool: Tool, hub: HubFake, account: User, github: GitHub) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    made(tool, hub, account, wg)
    index(hub).older_responsible = True
    found = tool.run("pr", "responsible", REF)[1]
    assert (found["linked"], found["person"], found["person_error"]) == (True, None, "older_hub")


# --- the rule itself ---


class _Log:
    def __init__(self, principals: dict[str, Principal]) -> None:
        def acting(principal: str) -> str:
            found = principals.get(principal)
            return principal if found is None or found.parent is None else found.parent

        self.state = SimpleNamespace(principals=principals, acting=acting)


class _Account:
    user_id = "01a264a0-0000-7000-8000-000000000001"

    def __init__(self, principals: dict[str, Principal]) -> None:
        self.log = _Log(principals)

    def org_log(self, org: str) -> _Log:
        return self.log

    def names(self, org: str) -> SimpleNamespace:
        return SimpleNamespace(members={self.user_id: "Alice"})


TASK, ORG, WG = uuid7(), uuid7(), uuid7()


def _event(author: str, *, kind: str = "task.meta", task: str = TASK) -> dict[str, Any]:
    return {"author": author, "kind": kind, "task": task}


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> None:
    """`open_item` of the rule: the stored item is already the opened event (or None: it does not verify)."""
    monkeypatch.setattr(involvement, "open_item", lambda account, org, scope, item: item.get("opened"))


@pytest.mark.usefixtures("opened")
def test_the_rule_assignee_then_opener_device_skipped_never_unknown() -> None:
    person, agent, device, stranger = _Account.user_id, uuid7(), uuid7(), uuid7()
    account = _Account(
        {
            person: Principal(person, USER, "member", "k", "s", 1),
            agent: Principal(agent, AGENT, "agent", "k", "s", 2, parent=person),
            device: Principal(device, DEVICE, "device", "k", "s", 3),
        }
    )

    def rule(**row: Any) -> tuple[Any, Any]:
        base: dict[str, Any] = {"org_id": ORG, "wg_id": WG, "assignee_id": None, "opened": []}
        return involvement.responsible(account, (ORG, WG), TASK, {**base, **row}, {})  # type: ignore[arg-type]

    def events(*items: dict[str, Any] | None) -> list[dict[str, Any]]:
        return [{"opened": item} for item in items]

    found, error = rule(assignee_id=agent, opened=events(_event(person)))
    assert (found["user_id"], found["rule"], found["via"], found["name"], error) == (
        person,
        "assignee",
        agent,
        "Alice",
        None,
    )
    found, _ = rule(assignee_id=person)
    assert (found["rule"], found["via"]) == ("assignee", None)
    assert rule(assignee_id=stranger) == (None, "assignee_unresolved")
    assert rule(assignee_id=device) == (None, "assignee_unresolved")
    assert rule(assignee_id="not-an-id") == (None, "assignee_unresolved")
    # the opener: a device's title is skipped, an event that does not verify or is of another task too
    found, error = rule(opened=events(None, _event(device), _event(stranger, task=uuid7()), _event(agent)))
    assert (found["user_id"], found["rule"], found["via"], error) == (person, "opener", agent, None)
    found, _ = rule(opened=[*events(_event(person)), "not an item"])
    assert (found["user_id"], found["via"]) == (person, None)
    assert rule(opened=events(_event(person, kind="task.agent_name"))) == (None, "opener_unresolved")
    # an author the log does not know, only devices, or no event: reported, never an unknown person
    assert rule(opened=events(_event(stranger), _event(person))) == (None, "opener_unresolved")
    assert rule(opened=events(_event(device))) == (None, "opener_unresolved")
    assert rule() == (None, "opener_unresolved")
    # an older hub, and a task the one read named in no row of its workgroup
    assert involvement.responsible(account, (ORG, WG), TASK, {"org_id": ORG, "wg_id": WG}, {}) == (  # type: ignore[arg-type]
        None,
        "older_hub",
    )
    assert involvement.responsible(account, (ORG, WG), TASK, None, {}) == (None, "task_unread")  # type: ignore[arg-type]
    other = {"org_id": ORG, "wg_id": uuid7(), "assignee_id": person, "opened": []}
    assert involvement.responsible(account, (ORG, WG), TASK, other, {}) == (None, "task_unread")  # type: ignore[arg-type]
