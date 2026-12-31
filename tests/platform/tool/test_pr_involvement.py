"""`pr show` from a pull request to every task and session involved in it, and the `asked` row of `pr fix-conflicts`
(ADR-650, `agent_platform.involvement`) against the hub double: rows opened and checked on this computer, roles,
reviews in their order, pushes with their commits, the sessions of each task, an unlinked pull request, rows that do
not verify, an older hub."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import involvement
from agent_runner.crypto.ids import uuid7
from tests.platform.kind_cases import each_kind

from .conftest import Tool
from .fakes.pulls import core_pull, device_involvement, device_link, index, keep_core
from .fakes.sessions import device_event
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader
from .test_pulls import device_requests

PULL = ("Octo/Repo", 544)
REF = "https://github.com/Octo/Repo/pull/544"


def at(minute: int) -> str:
    return f"2026-12-04T10:{minute:02d}:00.000Z"


def session(task_session: str, parent: str | None = None, model: str = "claude-opus-5-5") -> dict[str, Any]:
    return {
        "session_id": task_session,
        "parent_session_id": parent,
        "depth": 0 if parent is None else 1,
        "state": "stopped",
        "model_id": model,
        "created_at": at(0),
        "ended_at": at(59),
    }


def test_a_pull_request_shows_every_task_and_session_with_its_role(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)

    def result(row: dict[str, Any], body: dict[str, Any]) -> None:
        """The verified `operation.result` event of the row's operation, as its device wrote it."""
        event = {"operation_id": row["id"], **body}
        device_event(hub, account, device, "operation.result", event, wg=wg, ref=row["id"])

    first, second, third = new_task(tool, wg), new_task(tool, wg, "Finish it"), new_task(tool, wg, "Review it")
    main, review_1, review_2, other, last = (uuid7() for _ in range(5))
    found = index(hub)
    found.sessions = {
        first: [session(main), session(review_1, main), session(review_2, main, "claude-fable-5-2"), {"x": 1}],
        second: [session(other)],
    }
    device_link(hub, account, first, *PULL, session=main)

    def row(task: str, owner: str, role: str, minute: int) -> dict[str, Any]:
        return device_involvement(hub, account, task, PULL, role, session=owner, at=at(minute))

    row(first, main, "created", 1)
    row(first, review_1, "reviewed", 2)
    # the A38 comment of the same review: still review 1
    row(first, review_1, "reviewed", 2)
    row(first, review_2, "reviewed", 3)
    pushed = row(second, other, "pushed", 4)
    result(pushed, {"status": "succeeded", "result": {"commits": [{"sha": "a" * 40}, "x"]}})
    rebased = row(second, other, "rebased", 5)
    result(rebased, {"status": "succeeded", "result": {"written": [{"sha": "b" * 40}]}})
    row(second, other, "resolved_conflicts", 6)
    failed = row(third, last, "pushed", 7)
    result(failed, {"status": "failed", "error": {"code": "conflict"}})
    odd = row(third, last, "pushed", 8)
    result(odd, {"status": "succeeded", "result": {"commits": "x"}})
    row(third, last, "read", 9)
    code, shown = tool.run("pr", "show", REF, "--no-status")
    assert code == 0, shown
    assert shown["unverified"] == 0
    assert [(link["task_id"], link["title"]) for link in shown["links"]] == [(first, "Fix the login bug")]
    found_involved = shown["involved"]
    assert (found_involved["platform"], found_involved["note"]) == (True, None)
    tasks = found_involved["tasks"]
    # newest first: the task that last took part leads
    assert [(t["task_id"], t["title"], t["roles"]) for t in tasks] == [
        (third, "Review it", ["pushed", "read"]),
        (second, "Finish it", ["pushed", "rebased", "resolved_conflicts"]),
        (first, "Fix the login bug", ["created", "reviewed"]),
    ]
    opener = tasks[2]
    assert (opener["first_at"], opener["last_at"], opener["state"]) == (at(1), at(3), "working")
    assert (opener["org_id"], opener["wg_id"], opener["asked"]) == (org, wg, [])
    trees = [(s["session_id"], s["kind"], [r["role"] for r in s["roles"]]) for s in opener["sessions"]]
    assert trees == [
        (main, "main", ["created"]),
        (review_1, "subagent", ["reviewed", "reviewed"]),
        (review_2, "subagent", ["reviewed"]),
    ]
    assert opener["sessions"][2]["model_id"] == "claude-fable-5-2"
    assert tasks[0]["sessions"] == []  # the hub named none
    entries = found_involved["entries"]
    assert [(e["role"], e.get("review"), e.get("after_review"), e.get("commits")) for e in entries] == [
        ("created", None, None, None),
        ("reviewed", 1, None, None),
        ("reviewed", 1, None, None),
        ("reviewed", 2, None, None),
        ("pushed", None, True, ["a" * 40]),
        ("rebased", None, None, ["b" * 40]),
        ("resolved_conflicts", None, None, None),
        ("pushed", None, True, None),
        ("pushed", None, True, None),
        ("read", None, None, None),
    ]
    assert entries[4]["id"] == pushed["id"]
    assert found_involved["truncated"] is False
    # the hub never saw a repository or a number
    assert b"Octo" not in b"".join(hub.bodies)


def test_an_unlinked_pull_request_says_so_and_a_person_links_it(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    shown = tool.run("pr", "show", "Octo/Repo#614", "--no-status")[1]
    assert (shown["links"], shown["involved"]["tasks"], shown["involved"]["platform"]) == ([], [], False)
    assert "pr link Octo/Repo#614 --task" in shown["involved"]["note"]
    assert tool.run("pr", "link", "Octo/Repo#614", "--task", task)[1]["created"] is True
    shown = tool.run("pr", "show", "Octo/Repo#614", "--no-status")[1]
    [entry] = shown["involved"]["entries"]
    assert (entry["role"], entry["task_id"], entry["user_id"], entry["session_id"]) == (
        "linked",
        task,
        account.id,
        None,
    )
    assert shown["involved"]["tasks"][0]["state"] == "working"
    # every entry and task of the involvement with the link of the task's page (`agent_platform.weblinks`)
    url = f"{hub.origin}/o/{org}/t/{task}"
    assert (entry["url"], shown["involved"]["tasks"][0]["url"], shown["links"][0]["url"]) == (url, url, url)
    # the state is the hub's row in the organization of the involvement's task (ADR-1316 P2), never a device's
    keep_core(hub, org, "Octo/Repo")
    core_pull(hub, org, "Octo/Repo", 614)
    assert tool.run("pr", "show", "Octo/Repo#614")[1]["merge_state"] == "conflict"
    assert device_requests(hub) == []


def test_a_pull_request_only_a_session_touched_reads_its_state_in_that_tasks_organization(
    tool: Tool, hub: HubFake, account: User
) -> None:
    org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    device_involvement(hub, account, task, PULL, "commented", session=uuid7(), at=at(1))
    keep_core(hub, org, PULL[0])
    core_pull(hub, org, *PULL)
    shown = tool.run("pr", "show", REF)[1]
    assert (shown["links"], shown["merge_state"], shown["state_source"]) == ([], "conflict", "hub")
    assert [t["task_id"] for t in shown["involved"]["tasks"]] == [task]
    assert device_requests(hub) == []


def test_the_state_is_the_hubs_row_with_or_without_a_link(tool: Tool, hub: HubFake, account: User) -> None:
    """The task list is newest first; the state is the hub's row of the organization of the link, else of the tasks
    that took part (ADR-1316 P2): no device of any of their workgroups is asked."""
    org, wg, _device = assign_device(tool, hub, account)
    opener, reviewer = new_task(tool, wg), new_task(tool, wg, "Review it")
    device_involvement(hub, account, opener, PULL, "commented", session=uuid7(), at=at(1))
    device_involvement(hub, account, reviewer, PULL, "reviewed", session=uuid7(), at=at(5))
    keep_core(hub, org, PULL[0])
    core_pull(hub, org, *PULL)
    shown = tool.run("pr", "show", REF)[1]
    assert [t["task_id"] for t in shown["involved"]["tasks"]] == [reviewer, opener]
    assert shown["merge_state"] == "conflict"
    # with a link the organization of its task reads, even when it took part after another one
    linked = new_task(tool, wg, "Owns it")
    device_link(hub, account, linked, *PULL, session=uuid7())
    core_pull(hub, org, *PULL, mergeable="clean")
    shown = tool.run("pr", "show", REF)[1]
    assert (shown["links"][0]["task_id"], shown["merge_state"]) == (linked, "clean")
    assert index(hub).core_reads.count("pull") == 2
    assert device_requests(hub) == []


def test_a_pull_request_taken_over_is_never_shown_as_opened(tool: Tool, hub: HubFake, account: User) -> None:
    """A session that found the pull request open already (CI-02) adopted it: its link and its row say `adopted`."""
    _org, wg, _device = assign_device(tool, hub, account)
    task, other = new_task(tool, wg), new_task(tool, wg, "Continue it")
    first, second = uuid7(), uuid7()
    device_link(hub, account, task, *PULL, session=first, adopted=True)
    # a row of the same session and role stands for the link; another session's adoption is its own entry
    device_involvement(hub, account, task, PULL, "adopted", session=first, at=at(1))
    device_involvement(hub, account, other, PULL, "adopted", session=second, at=at(2))
    shown = tool.run("pr", "show", REF, "--no-status")[1]
    assert shown["links"][0]["adopted"] is True
    entries = shown["involved"]["entries"]
    assert [(e["role"], e["session_id"]) for e in entries] == [("adopted", first), ("adopted", second)]
    assert [t["roles"] for t in shown["involved"]["tasks"]] == [["adopted"], ["adopted"]]
    # without a row the adopted link is its own entry
    index(hub).involved.clear()
    entries = tool.run("pr", "show", REF, "--no-status")[1]["involved"]["entries"]
    assert [(e["role"], e["id"]) for e in entries] == [("adopted", None)]


def test_rows_that_do_not_verify_are_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task, other = new_task(tool, wg), new_task(tool, wg, "Other")
    good = device_involvement(hub, account, task, PULL, "commented", session=uuid7(), at=at(1))
    rows = index(hub).involved
    for broken in (
        {"task_id": "x"},
        {"id": "x"},
        {"role": "linked"},
        {"at": "2026-12-04T10:01:00.000Z", "role": None},
        {"sealed": None},
        {"session_id": None},  # no origin
        {"session_id": None, "user_id": uuid7()},  # a person's row is only `asked`
        {"user_id": uuid7()},  # both origins
        {"task_id": other},  # sealed for another task
    ):
        rows.append({**good, "id": uuid7(), **broken})
    shown = tool.run("pr", "show", REF, "--no-status")[1]
    assert shown["unverified"] == 9
    assert [e["id"] for e in shown["involved"]["entries"]] == [good["id"]]
    # a hub answer with a row and a task that are no objects or name nothing: nothing to show
    path = f"/v1/workgroups/{wg}/pr-involvement/{good['epoch']}/{good['tag']}"
    hub.hooks[("GET", path)] = lambda body, request: (200, {"link": None, "involved": ["x"], "tasks": [{"x": 1}]})
    nothing = tool.run("pr", "show", REF, "--no-status")[1]
    assert (nothing["unverified"], nothing["involved"]["platform"], nothing["involved"]["truncated"]) == (
        0,
        False,
        False,
    )
    # a hub that cut a list: the answer says it is incomplete
    cuts: list[dict[str, Any]] = [
        {"truncated": True},
        {"tasks_truncated": True},
        {"tasks": [{"task_id": task, "sessions_truncated": True}]},
    ]
    for cut in cuts:
        answer: dict[str, Any] = {"link": None, "involved": [], "tasks": [], **cut}

        def hook(body: Any, request: Any, answer: dict[str, Any] = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("GET", path)] = hook
        assert tool.run("pr", "show", REF, "--no-status")[1]["involved"]["truncated"] is True
    # an answer without its lists does not verify
    hub.hooks[("GET", path)] = lambda body, request: (200, {"link": None})
    assert tool.run("pr", "show", REF, "--no-status")[1]["reason"] == "response_invalid"


def test_an_older_hub_shows_the_link_alone(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    main = uuid7()
    link = device_link(hub, account, task, *PULL, session=main)
    index(hub).older = True
    shown = tool.run("pr", "show", REF, "--no-status")[1]
    [entry] = shown["involved"]["entries"]
    assert (entry["role"], entry["session_id"], entry["id"]) == ("created", main, None)
    assert (shown["involved"]["tasks"][0]["state"], shown["involved"]["tasks"][0]["sessions"]) == (None, [])
    # a pull request the older hub has no link for: nothing
    assert tool.run("pr", "show", "Octo/Repo#999", "--no-status")[1]["involved"]["platform"] is False
    # the link route refuses otherwise: the command fails
    single = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}"
    hub.hooks[("GET", single)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "show", REF, "--no-status")[1]["hub_error"] == "forbidden"


def test_fix_conflicts_records_that_the_task_was_asked(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, *PULL)

    def ran(*argv: str) -> dict[str, Any]:
        """The answer of a command that must succeed; a failure names the tool's answer (develop 4bcc98f5, shard 40/63:
        `pr show` answered without `involved`, and the run kept no trace of why)."""
        code, answer = tool.run(*argv)
        assert code == 0, answer
        return answer

    sent = ran("pr", "fix-conflicts", REF, "--anyway")
    assert sent["asked"] == {"recorded": True, "code": None}
    shown = ran("pr", "show", REF, "--no-status")
    [found] = shown["involved"]["tasks"]
    assert found["roles"] == ["created", "asked"]
    assert [a["user_id"] for a in found["asked"]] == [account.id]
    # an older hub, a missing key: the instruction went out, the record did not, and the command says so

    def unrecorded() -> object:
        code, answer = tool.run("pr", "fix-conflicts", REF, "--anyway")
        assert (code, answer["error"], [item["step"] for item in answer["refused"]]) == (1, "partly_refused", ["asked"])
        return answer["asked"]

    index(hub).older = True
    assert unrecorded() == {"recorded": False, "code": "not_found"}
    index(hub).older = False
    monkeypatch.setattr(involvement, "seal_epoch", lambda state, scope, wg: 99)
    assert unrecorded() == {"recorded": False, "code": "epoch_stale"}


def test_a_reader_sees_only_the_workgroups_they_may_read(
    tool: Tool, hub: HubFake, account: User, tmp_path: Any
) -> None:
    other, _bob, _org, read_wg = reader(tool, hub, tmp_path)
    shared = new_task(tool, read_wg, "Shared")
    _own_org, own_wg, _device = assign_device(tool, hub, account)
    hidden = new_task(tool, own_wg, "Private")
    device_involvement(hub, account, shared, PULL, "pushed", session=uuid7(), at=at(1))
    device_involvement(hub, account, hidden, PULL, "pushed", session=uuid7(), at=at(2))
    mine = tool.run("pr", "show", REF, "--no-status")[1]
    assert {t["task_id"] for t in mine["involved"]["tasks"]} == {shared, hidden}
    theirs = other.run("pr", "show", REF, "--no-status")[1]
    assert [t["task_id"] for t in theirs["involved"]["tasks"]] == [shared]


@each_kind()
def test_a_session_names_its_model_as_the_hub_does(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """`model_label` is the hub's name of the model, for a model of every kind; a hub that sends none gives null."""
    _org, wg, _device = assign_device(tool, hub, account)
    task, main, review = new_task(tool, wg), uuid7(), uuid7()
    model = {"claude_subscription": "claude-opus-5-5", "openai_subscription": "gpt-6.3-astra"}[subscription_kind]
    label = {"claude_subscription": "Claude Opus 5.5", "openai_subscription": "GPT-6.3 Astra"}[subscription_kind]
    index(hub).sessions = {task: [{**session(main, None, model), "model_label": label}, session(review, main, model)]}
    device_link(hub, account, task, *PULL, session=main)
    code, shown = tool.run("pr", "show", REF, "--no-status")
    assert code == 0, shown
    [found] = shown["involved"]["tasks"]
    assert [(row["model_id"], row["model_label"]) for row in found["sessions"]] == [(model, label), (model, None)]
