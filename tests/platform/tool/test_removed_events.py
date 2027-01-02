"""The placeholders of removed events in `task show` and `task follow` (owner decision of 2026-12-15, ADR-111 addendum
2026-12-15 on event contents; agent-parity.md, action `task-removed-events`; `agent_platform.removed`): each placeholder
stands as an item `event.removed` where its event stood, with the web's text; the pages are read along `next_before`
within the seqs a command shows; a hub without the route has none; an answer of another form or a refusal fails the
command - against the hub double with the route `GET /v1/scopes/{scope}/removed-events` added per test."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import removed

from .conftest import Tool
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, Request, User
from .seeding import assign_device, new_task

Answer = Callable[[dict[str, str]], tuple[int, Any]]
ROUTE = r"/v1/scopes/(?P<scope>[0-9a-f-]+)/removed-events"


def serve(hub: HubFake, answer: Answer) -> list[dict[str, str]]:
    """The route with `answer` for each request's query; the queries it was asked with."""
    asked: list[dict[str, str]] = []

    def handler(request: Request, body: Any, scope: str) -> tuple[int, Any]:
        asked.append(dict(request.query))
        return answer(dict(request.query))

    hub.add_route("GET", ROUTE, handler)
    return asked


def item(seq: int, task: str, session: str | None, kind: str = "workvm.run") -> dict[str, Any]:
    return {
        "scope_seq": seq,
        "kind": kind,
        "ts": "2026-12-01T10:00:00.000Z",
        "task": task,
        "session": session,
        "author": "01930037-0000-7000-8000-0000000000aa",
        "received_at": "2026-12-01T10:00:00.000Z",
        "removed_at": "2026-12-16T08:00:00.000Z",
        "reason": "cleanup-2026-12",
    }


def shown(task: str, seq: int, session: str | None, kind: str = "workvm.run") -> dict[str, Any]:
    return {
        "seq": seq,
        "kind": removed.KIND,
        "ts": "2026-12-01T10:00:00.000Z",
        "task": task,
        "session": session,
        "removed_kind": kind,
        "reason": "cleanup-2026-12",
        "line": "Entry removed (cleanup 2026-12)",
    }


def scene(tool: Tool, hub: HubFake, account: User) -> tuple[str, str, list[int]]:
    """`(task, session, gaps)`: a task with session events around at least two seqs that are not its own (another
    task's events stand there), the places of removed events."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    device_event(hub, account, device, "session.output", {"text": "one"}, wg=wg, task=task, session=session)
    other = new_task(tool, wg, "Another task")
    elsewhere = add_session(hub, other, device=device)
    device_event(hub, account, device, "session.output", {"text": "x"}, wg=wg, task=other, session=elsewhere)
    device_event(hub, account, device, "session.output", {"text": "two"}, wg=wg, task=task, session=session)
    seqs = {event["seq"] for event in tool.run("task", "show", "--task", task)[1]["events"]}
    others = {event["seq"] for event in tool.run("task", "show", "--task", other)[1]["events"]}
    gaps = sorted(seq for seq in others if min(seqs) < seq < max(seqs))
    assert len(gaps) >= 2
    return task, session, gaps


def test_a_hub_without_the_route_shows_no_placeholder(tool: Tool, hub: HubFake, account: User) -> None:
    task, _session, _gaps = scene(tool, hub, account)
    code, document = tool.run("task", "show", "--task", task)
    assert code == 0, document
    assert removed.KIND not in {event["kind"] for event in document["events"]}
    code, document = tool.run("task", "follow", "--task", task, "--wait", "0")
    assert code == 0, document
    assert removed.KIND not in {event["kind"] for event in document["events"]}


def test_the_task_says_up_to_when_its_tool_records_are_gone(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-3022: `task show` and `task follow` pass on the hub's time, null from an older hub."""
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    for given in (None, "2026-11-07T12:00:00.000Z"):
        if given is not None:
            hub.tasks[task]["contents_expired_before"] = given
        assert tool.run("task", "show", "--task", task)[1]["contents_expired_before"] == given
        assert tool.run("task", "follow", "--task", task, "--wait", "0")[1]["contents_expired_before"] == given


def test_task_show_puts_each_placeholder_where_its_event_stood(tool: Tool, hub: HubFake, account: User) -> None:
    task, session, gaps = scene(tool, hub, account)
    first = gaps[0]
    asked = serve(hub, lambda query: (200, {"removed": [item(first, task, session)], "next_before": None}))
    code, document = tool.run("task", "show", "--task", task)
    assert code == 0, document
    seqs = [event["seq"] for event in document["events"]]
    assert seqs == sorted(seqs)
    placed = [event for event in document["events"] if event["kind"] == removed.KIND]
    assert placed == [shown(task, first, session)]
    assert asked == [{"task": task, "limit": str(removed.PAGE)}]
    # an older page names its `before`; the hub double answers every page with the same placeholder, and the tool keeps
    # only the seqs below `before`
    code, document = tool.run("task", "show", "--task", task, "--before", str(first))
    assert code == 0, document
    assert asked[-1] == {"task": task, "limit": str(removed.PAGE), "before": str(first)}
    assert removed.KIND not in {event["kind"] for event in document["events"]}


def test_the_pages_are_read_along_next_before(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session, gaps = scene(tool, hub, account)
    newer, older = gaps[-1], gaps[0]
    monkeypatch.setattr(removed, "PAGE", 1)
    pages = {
        None: {"removed": [item(newer, task, None, "session.tool")], "next_before": newer},
        str(newer): {"removed": [item(older, task, session)], "next_before": older},
        str(older): {"removed": [], "next_before": None},
    }
    asked = serve(hub, lambda query: (200, pages[query.get("before")]))
    code, document = tool.run("task", "show", "--task", task)
    assert code == 0, document
    placed = [event for event in document["events"] if event["kind"] == removed.KIND]
    assert placed == [shown(task, older, session), shown(task, newer, None, "session.tool")]
    assert [query.get("before") for query in asked] == [None, str(newer), str(older)]


def test_a_hub_that_does_not_page_back_ends_the_read(tool: Tool, hub: HubFake, account: User) -> None:
    task, session, gaps = scene(tool, hub, account)
    first = gaps[0]
    # a `next_before` that does not go back: one more page, then the read ends instead of looping, each seq once
    asked = serve(hub, lambda query: (200, {"removed": [item(first, task, session)], "next_before": first + 1}))
    code, document = tool.run("task", "show", "--task", task)
    assert code == 0, document
    assert len(asked) == 2
    assert [event for event in document["events"] if event["kind"] == removed.KIND] == [shown(task, first, session)]


@pytest.mark.parametrize(
    "answer",
    [
        {"removed": "x", "next_before": None},
        {"removed": [], "next_before": "7"},
        {"removed": [{"scope_seq": 3}], "next_before": None},
        {"removed": ["x"], "next_before": None},
        {"removed": [{**item(3, "t", None), "scope_seq": "3"}], "next_before": None},
    ],
)
def test_an_answer_of_another_form_fails_the_command(
    tool: Tool, hub: HubFake, account: User, answer: dict[str, Any]
) -> None:
    task, _session, _gaps = scene(tool, hub, account)
    serve(hub, lambda query: (200, answer))
    code, document = tool.run("task", "show", "--task", task)
    assert code != 0
    assert (document["error"], document.get("reason")) == ("hub_refused", "response_invalid")


def test_a_refusal_of_the_hub_fails_the_command(tool: Tool, hub: HubFake, account: User) -> None:
    task, _session, _gaps = scene(tool, hub, account)
    serve(hub, lambda query: (503, {"error": "unavailable"}))
    code, document = tool.run("task", "follow", "--task", task, "--wait", "0")
    assert code != 0
    assert document["error"] in ("hub_refused", "hub_unavailable"), document


def test_task_follow_shows_the_placeholders_after_its_position_and_passes_them(
    tool: Tool, hub: HubFake, account: User
) -> None:
    task, session, gaps = scene(tool, hub, account)
    top = max(gaps)
    answer = {"removed": [item(gap, task, session) for gap in reversed(gaps)], "next_before": None}
    asked = serve(hub, lambda query: (200, answer))
    code, document = tool.run("task", "follow", "--task", task, "--wait", "0")
    assert code == 0, document
    placed = [event for event in document["events"] if event["kind"] == removed.KIND]
    assert placed == [shown(task, gap, session) for gap in gaps]
    assert document["next_after"] >= top
    # from a position past them nothing is shown again
    code, document = tool.run("task", "follow", "--task", task, "--after", str(top), "--wait", "0")
    assert code == 0, document
    assert removed.KIND not in {event["kind"] for event in document["events"]}
    assert len(asked) == 2


def test_merged_keeps_an_event_without_a_seq_in_its_place() -> None:
    events: list[dict[str, Any]] = [{"seq": 1, "kind": "a"}, {"kind": "card"}, {"seq": 5, "kind": "b"}]
    gap = shown("t", 3, None)
    assert removed.merged(events, []) is events
    assert removed.merged(events, [gap]) == [events[0], events[1], gap, events[2]]
    assert removed.merged(events, [shown("t", 9, None)])[-1]["seq"] == 9
