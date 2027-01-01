"""Who started whom in the agent tool (ADR-715): `session starts` prints the start tree of an organization or of one
task from one read - creators, main sessions with their verified titles, subagents at any depth with short ID, model,
start time and how many they started, an orchestrator session with the tasks it created below it (inside the tree, at
the top, in a cycle), the sessions per model - and `task pin` / `task unpin` store the pin at the hub, against the hub
double. Answers outside the API shape are counted or refused."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_platform import starts as tool_starts
from agent_runner.crypto.ids import uuid7
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.kind_cases import each_kind

from .conftest import Tool
from .fakes.session_starts import SESSION_FIELDS, starts
from .hubfake import HubFake, User
from .test_attention import World

FABLE, OPUS = "claude-fable-5-2", "claude-opus-5-5"
LABELS = {FABLE: "Claude Fable 5.2", OPUS: "Claude Opus 5.5"}
"""The names the hub's catalog has for them (`model_label`)."""


def _session(task: str, sid: str, second: int, parent: str | None = None, model: str | None = OPUS) -> dict[str, Any]:
    row = {
        "session_id": sid,
        "task_id": task,
        "parent_session_id": parent,
        "depth": 0 if parent is None else 1,
        "state": "working",
        "model_id": model,
        "model_label": LABELS.get(str(model)),
        "created_at": f"2026-12-07T12:00:{second:02d}.000Z",
    }
    return {"session": row, "usage": None, "transitions": []}


def _tree(shown: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(node["level"], node["kind"], node.get("session_id") or node.get("creator")) for node in shown["nodes"]]


def test_starts_prints_the_tree_from_one_read(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    first = world.task("Review the login flow")
    second = world.task("Draft the release notes")
    closed = world.task("An old task")
    main, child, grandchild, great, other = (uuid7() for _ in range(5))
    hub.tasks[first]["sessions"] = [
        _session(first, main, 1, model=FABLE),
        _session(first, child, 2, main),
        _session(first, grandchild, 3, child),
        _session(first, great, 4, grandchild, model=None),
    ]
    hub.tasks[second]["sessions"] = [_session(second, other, 5)]
    hub.tasks[closed]["sessions"] = [_session(closed, uuid7(), 6)]
    hub.tasks[closed]["task"]["state"] = "closed"
    # the second task was created by an orchestrator: the main session of the first
    orchestrator = {
        "session_id": main,
        "task_id": first,
        "parent_session_id": None,
        "model_id": FABLE,
        "created_at": "2026-12-07T12:00:01.000Z",
    }
    starts(hub).creators[second] = {"kind": "agent", "id": uuid7(), "session": orchestrator}
    code, shown = tool.run("session", "starts", "--org", world.org)
    assert code == 0, shown
    assert _tree(shown) == [
        (0, "creator", "user"),
        (1, "session", main),
        (2, "session", child),
        (3, "session", grandchild),
        (4, "session", great),
        (2, "session", other),
    ]
    nodes = {node.get("session_id"): node for node in shown["nodes"]}
    assert nodes[None]["id"] == account.id
    assert nodes[None]["started"] == 1  # the hub's figure of the card
    assert nodes[None]["groups"] is None  # the tasks have no group
    assert nodes[main] | {"title": None} == {
        "level": 1,
        "kind": "session",
        "session_id": main,
        "short_id": "-".join(main.split("-")[:2]),
        "model_id": FABLE,
        "model": "Claude Fable 5.2",
        "started_at": "2026-12-07T12:00:01.000Z",
        "started": 2,
        "task_id": first,
        "number": hub.tasks[first]["task"]["number"],
        "pinned": False,
        "title": None,
        "url": f"{hub.origin}/o/{world.org}/t/{first}",  # the task's page (`agent_platform.weblinks`)
    }
    assert shown["url"] is None  # the tree of the whole organization names no one task
    assert nodes[main]["title"] == "Review the login flow"
    assert nodes[other]["title"] == "Draft the release notes"
    assert nodes[great]["model"] is None
    assert nodes[great]["started"] == 0
    assert "task_id" not in nodes[great]
    assert shown["sessions"] == 5
    assert shown["models"] == [
        {"model_id": OPUS, "model": "Claude Opus 5.5", "sessions": 3},
        {"model_id": None, "model": None, "sessions": 1},  # equal counts by ID, no model first (as the web client)
        {"model_id": FABLE, "model": "Claude Fable 5.2", "sessions": 1},
    ]
    assert (shown["more"], shown["sessions_cut"], shown["unverified"]) == (0, False, 0)
    assert isinstance(shown["generated_at"], str)
    # the limit of the hub: the rest is counted
    starts(hub).limit = 1
    assert tool.run("session", "starts", "--org", world.org)[1]["more"] == 1


def _answering(answer: dict[str, Any]) -> Callable[[Any, Any], tuple[int, Any]]:
    """A hook of the fake hub that answers `answer`."""

    def hook(body: Any, request: Any) -> tuple[int, Any]:
        return 200, answer

    return hook


def test_a_creator_names_the_hubs_figures_never_counted_here(tool: Tool, hub: HubFake, account: User) -> None:
    """The figures of a creator's node are the hub's (`creators`): one task with two main sessions counts once, the
    groups as the hub counts them; none in a cut read and none from an older hub (ADR-715 addendum of 2026-12-23)."""
    world = World(tool, hub, account)
    first = world.task("A task continued once")
    second = world.task("A finished task")
    hub.tasks[first]["sessions"] = [_session(first, uuid7(), 1), _session(first, uuid7(), 2)]
    hub.tasks[second]["sessions"] = [_session(second, uuid7(), 3)]
    starts(hub).groups |= {first: "running", second: "finished"}
    shown = tool.run("session", "starts", "--org", world.org)[1]
    top = shown["nodes"][0]
    assert (top["kind"], top["started"]) == ("creator", 2)
    none = {"waiting": 0, "running": 0, "pending": 0, "unknown": 0, "noagent": 0, "finished": 0}
    assert top["groups"] == none | {"running": 1, "finished": 1}
    # a task that goes on by itself and an unknown one are no task without an agent
    starts(hub).groups |= {first: "pending", second: "unknown"}
    waiting = tool.run("session", "starts", "--org", world.org)[1]
    assert waiting["nodes"][0]["groups"] == none | {"pending": 1, "unknown": 1}
    assert waiting["unverified"] == 0
    # both main sessions stay nodes of the tree
    assert len([node for node in shown["nodes"] if node.get("task_id") == first]) == 2
    # a cut read and an older hub: no figure
    starts(hub).limit = 1
    assert tool.run("session", "starts", "--org", world.org)[1]["nodes"][0]["started"] is None
    starts(hub).limit = 200
    starts(hub).older = True
    older = tool.run("session", "starts", "--org", world.org)[1]["nodes"][0]
    assert (older["started"], older["groups"]) == (None, None)
    # figures outside the API form are left out, the tree stays
    person = {"kind": "user", "id": account.id, "session": None}
    main = hub.tasks[second]["sessions"][0]["session"]
    groups = {"waiting": 0, "running": 0, "noagent": 0, "finished": 1}
    for broken in (
        "x",
        ["x"],
        [{"creator": person, "tasks": 0, "groups": None}],
        [{"creator": person, "tasks": True, "groups": None}],
        [{"creator": {"kind": "device", "id": account.id, "session": None}, "tasks": 1, "groups": None}],
        [{"creator": person, "tasks": 1, "groups": groups | {"running": -1}}],
        [{"creator": person, "tasks": 1, "groups": {"waiting": 1}}],
        [{"creator": person, "tasks": 1, "groups": "x"}],
        [{"creator": person, "tasks": 1, "groups": groups, "state_groups": groups}],
    ):
        answer = {
            "generated_at": "2026-12-07T12:00:00.000Z",
            "tasks": [{"task": hub.tasks[second]["task"], "pinned_at": None, "creator": person, "group": "finished"}],
            "more": 0,
            "sessions": [{name: main[name] for name in SESSION_FIELDS}],
            "sessions_cut": False,
            "creators": broken,
        }
        hub.hooks[("GET", f"/v1/orgs/{world.org}/session-starts")] = _answering(answer)
        shown = tool.run("session", "starts", "--org", world.org)[1]
        assert (shown["nodes"][0]["started"], shown["nodes"][0]["groups"]) == (None, None), broken
        assert len(shown["nodes"]) == 2
        # the rejected row of `creators` is counted like every row outside the API form
        assert shown["unverified"] == 1, broken


def test_a_figure_without_its_key_creator_or_groups_is_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    """`start_count` requires `creator` and `groups`: a missing key is no explicit null - the entry is left out, while
    an explicit null of either is a figure (a creator the hub knows none of, groups it does not count)."""
    world = World(tool, hub, account)
    task = world.task("A task without a recorded creator")
    hub.tasks[task]["sessions"] = [_session(task, uuid7(), 1)]
    main = hub.tasks[task]["sessions"][0]["session"]
    groups = {"waiting": 0, "running": 1, "noagent": 0, "finished": 0}

    def figures(entry: dict[str, Any]) -> tuple[Any, Any, Any]:
        answer = {
            "generated_at": "2026-12-07T12:00:00.000Z",
            "tasks": [{"task": hub.tasks[task]["task"], "pinned_at": None, "creator": None, "group": "running"}],
            "more": 0,
            "sessions": [{name: main[name] for name in SESSION_FIELDS}],
            "sessions_cut": False,
            "creators": [entry],
        }
        hub.hooks[("GET", f"/v1/orgs/{world.org}/session-starts")] = _answering(answer)
        shown = tool.run("session", "starts", "--org", world.org)[1]
        top = shown["nodes"][0]
        assert top["creator"] == "unknown"
        return top["started"], top["groups"], shown["unverified"]

    # explicit nulls: figures of the card "unknown"
    assert figures({"creator": None, "tasks": 1, "groups": groups}) == (1, groups, 0)
    assert figures({"creator": None, "tasks": 1, "groups": None}) == (1, None, 0)
    # a missing key: left out and counted
    assert figures({"tasks": 1, "groups": groups}) == (None, None, 1)
    assert figures({"creator": None, "tasks": 1}) == (None, None, 1)


def test_a_cycle_of_two_creators_places_every_session_once(tool: Tool, hub: HubFake, account: User) -> None:
    """Two tasks that created each other, the first with two main sessions: each session is a node exactly once, and
    the count of sessions is the number of distinct sessions."""
    world = World(tool, hub, account)
    first = world.task("The first task")
    second = world.task("The second task")
    one, again, two = uuid7(), uuid7(), uuid7()
    hub.tasks[first]["sessions"] = [_session(first, one, 1), _session(first, again, 2)]
    hub.tasks[second]["sessions"] = [_session(second, two, 3)]
    # the first task is listed first (the newest activity), so its creator's tasks are placed first
    hub.tasks[first]["task"]["last_activity_at"] = "2026-12-07T12:00:00.000Z"
    hub.tasks[second]["task"]["last_activity_at"] = "2026-12-07T11:00:00.000Z"
    agent = uuid7()

    def node(session: str, task: str, second_: int) -> dict[str, Any]:
        return {
            "session_id": session,
            "task_id": task,
            "parent_session_id": None,
            "model_id": OPUS,
            "created_at": f"2026-12-07T12:00:{second_:02d}.000Z",
        }

    starts(hub).creators[first] = {"kind": "agent", "id": agent, "session": node(two, second, 3)}
    starts(hub).creators[second] = {"kind": "agent", "id": agent, "session": node(one, first, 1)}
    shown = tool.run("session", "starts", "--org", world.org)[1]
    ids = [item["session_id"] for item in shown["nodes"] if item["kind"] == "session"]
    assert sorted(ids) == sorted([one, again, two])
    assert len(ids) == len(set(ids))
    assert shown["sessions"] == 3
    assert sum(item["sessions"] for item in shown["models"]) == 3


def test_a_cycle_keeps_each_task_directly_in_its_creators_node(tool: Tool, hub: HubFake, account: User) -> None:
    """Two tasks that created each other and a third task created by the second creator: every session is a node once,
    and each task stands directly below the node of its creator, never below another node's session."""
    world = World(tool, hub, account)
    first = world.task("The first task")
    second = world.task("The second task")
    third = world.task("The third task")
    one, two, three = uuid7(), uuid7(), uuid7()
    hub.tasks[first]["sessions"] = [_session(first, one, 1)]
    hub.tasks[second]["sessions"] = [_session(second, two, 2)]
    hub.tasks[third]["sessions"] = [_session(third, three, 3)]
    for task, hour in ((first, 12), (second, 11), (third, 10)):
        hub.tasks[task]["task"]["last_activity_at"] = f"2026-12-07T{hour}:00:00.000Z"
    agent = uuid7()

    def node(session: str, task: str, second_: int) -> dict[str, Any]:
        return {
            "session_id": session,
            "task_id": task,
            "parent_session_id": None,
            "model_id": OPUS,
            "created_at": f"2026-12-07T12:00:{second_:02d}.000Z",
        }

    starts(hub).creators[first] = {"kind": "agent", "id": agent, "session": node(two, second, 2)}
    starts(hub).creators[second] = {"kind": "agent", "id": agent, "session": node(one, first, 1)}
    starts(hub).creators[third] = {"kind": "agent", "id": agent, "session": node(one, first, 1)}
    shown = tool.run("session", "starts", "--org", world.org)[1]
    ids = [item["session_id"] for item in shown["nodes"] if item["kind"] == "session"]
    assert sorted(ids) == sorted([one, two, three])
    assert len(ids) == len(set(ids))
    # the node at the top above each task's main session, and the level of that session
    above: dict[str, tuple[Any, int]] = {}
    head = None
    for item in shown["nodes"]:
        if item["level"] == 0:
            head = item["id"]
        else:
            above[item["session_id"]] = (head, item["level"])
    assert above == {one: (two, 1), two: (one, 1), three: (one, 1)}
    # the hub's figure of each node is the number of tasks it shows
    tops = {item["id"]: item["started"] for item in shown["nodes"] if item["level"] == 0}
    assert tops == {two: 1, one: 2}


def test_pin_orders_the_tasks_and_is_kept_at_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    older = world.task("Older task")
    newer = world.task("Newer task")
    for task, second in ((older, 1), (newer, 2)):
        hub.tasks[task]["sessions"] = [_session(task, uuid7(), second)]
    hub.tasks[older]["task"]["last_activity_at"] = "2026-12-07T11:00:00.000Z"
    hub.tasks[newer]["task"]["last_activity_at"] = "2026-12-07T12:00:00.000Z"

    def order() -> list[Any]:
        return [node.get("task_id") for node in tool.run("session", "starts", "--org", world.org)[1]["nodes"]]

    assert order() == [None, newer, older]
    code, pinned = tool.run("task", "pin", "--task", older)
    assert code == 0, pinned
    assert pinned["task_id"] == older
    assert pinned["url"] == f"{hub.origin}/o/{world.org}/t/{older}"
    assert pinned["pinned"] is True
    assert isinstance(pinned["pinned_at"], str)
    assert order() == [None, older, newer]
    shown = tool.run("session", "starts", "--org", world.org)[1]
    assert [node.get("pinned") for node in shown["nodes"]] == [None, True, False]
    code, removed = tool.run("task", "unpin", "--task", older)
    assert code == 0, removed
    assert {key: removed[key] for key in ("task_id", "pinned", "pinned_at")} == {
        "task_id": older,
        "pinned": False,
        "pinned_at": None,
    }
    assert order() == [None, newer, older]
    # an answer about another task is refused
    hub.hooks[("PUT", f"/v1/tasks/{older}/pin")] = lambda body, request: (200, {"task_id": newer, "pinned_at": None})
    code, refused = tool.run("task", "pin", "--task", older)
    assert code != 0, refused
    assert refused["reason"] == "response_invalid", refused


def test_one_task_and_the_creators_outside_the_tree(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    host = world.task("The orchestrator's own task")
    made = world.task("A task it made")
    unknown = world.task("A task without a recorded creator")
    host_main, made_main, unknown_main = uuid7(), uuid7(), uuid7()
    hub.tasks[host]["sessions"] = [_session(host, host_main, 1, model=FABLE)]
    hub.tasks[made]["sessions"] = [_session(made, made_main, 2)]
    hub.tasks[unknown]["sessions"] = [_session(unknown, unknown_main, 3)]
    agent = uuid7()
    host_session = {
        "session_id": host_main,
        "task_id": host,
        "parent_session_id": None,
        "model_id": FABLE,
        "created_at": "2026-12-07T12:00:01.000Z",
    }
    starts(hub).creators |= {made: {"kind": "agent", "id": agent, "session": host_session}, unknown: None}
    # the view of one task: the orchestrator's task is not listed, so its session is the node at the top
    code, shown = tool.run("session", "starts", "--org", world.org, "--task", made)
    assert code == 0, shown
    assert shown["task_id"] == made
    assert _tree(shown) == [(0, "session", host_main), (1, "session", made_main)]
    assert shown["nodes"][0]["started"] == 1
    assert shown["nodes"][0]["role"] == "orchestrator"
    assert "task_id" not in shown["nodes"][0]
    assert shown["sessions"] == 2
    # the same session as the one that asked a person with `person.request` (the hub names that person, `user`)
    starts(hub).creators[made] = {"kind": "user", "id": agent, "session": host_session}
    asked = tool.run("session", "starts", "--org", world.org, "--task", made)[1]
    assert asked["nodes"][0]["role"] == "asking"
    starts(hub).creators[made] = {"kind": "agent", "id": agent, "session": host_session}
    # the whole organization: an unknown creator and an agent without a session at the top
    starts(hub).creators[host] = {"kind": "agent", "id": agent, "session": None}
    whole = tool.run("session", "starts", "--org", world.org)[1]
    tops = [(node["creator"], node["id"]) for node in whole["nodes"] if node["kind"] == "creator"]
    assert sorted(tops, key=str) == sorted([("unknown", None), ("agent", agent)], key=str)
    # a cycle of creators: each orchestrator is a session node once and heads a node at the top with its own task
    # below it (as the web client shows it), and every session is counted once
    made_session = host_session | {"session_id": made_main, "task_id": made, "model_id": OPUS}
    starts(hub).creators[host] = {"kind": "agent", "id": agent, "session": made_session}
    cycle = tool.run("session", "starts", "--org", world.org)[1]
    shown_ids = [node["session_id"] for node in cycle["nodes"] if node["kind"] == "session"]
    assert sorted(shown_ids) == sorted([host_main, made_main, unknown_main])
    assert cycle["sessions"] == 3
    assert sum(item["sessions"] for item in cycle["models"]) == 3
    at_top = [node for node in cycle["nodes"] if node["level"] == 0]
    assert sorted(str(node.get("creator")) for node in at_top) == ["orchestrator", "orchestrator", "unknown"]
    orchestrators = [node for node in at_top if node.get("creator") == "orchestrator"]
    assert sorted(node["id"] for node in orchestrators) == sorted([host_main, made_main])
    assert all(node["short_id"] == node["id"][:13] for node in orchestrators)
    # a cycle of sessions that asked persons: the node says so
    starts(hub).creators[host] = {"kind": "user", "id": agent, "session": made_session}
    starts(hub).creators[made] = {"kind": "user", "id": agent, "session": host_session}
    asking = tool.run("session", "starts", "--org", world.org)[1]
    heads = sorted(str(node.get("creator")) for node in asking["nodes"] if node["level"] == 0)
    assert heads == ["asking", "asking", "unknown"]


def test_a_pinned_task_below_an_orchestrator_brings_its_tree_first(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    host = world.task("The orchestrator's own task")
    made = world.task("A task it made")
    other = world.task("A task of a person")
    host_main, made_main, other_main = uuid7(), uuid7(), uuid7()
    hub.tasks[host]["sessions"] = [_session(host, host_main, 1, model=FABLE)]
    hub.tasks[made]["sessions"] = [_session(made, made_main, 2)]
    hub.tasks[other]["sessions"] = [_session(other, other_main, 3)]
    hub.tasks[host]["task"]["last_activity_at"] = "2026-12-07T10:00:00.000Z"
    hub.tasks[made]["task"]["last_activity_at"] = "2026-12-07T09:00:00.000Z"
    hub.tasks[other]["task"]["last_activity_at"] = "2026-12-07T11:00:00.000Z"
    host_session = {
        "session_id": host_main,
        "task_id": host,
        "parent_session_id": None,
        "model_id": FABLE,
        "created_at": "2026-12-07T12:00:01.000Z",
    }
    agent = uuid7()
    starts(hub).creators |= {
        made: {"kind": "agent", "id": agent, "session": host_session},
        host: {"kind": "agent", "id": agent, "session": None},
    }
    assert tool.run("task", "pin", "--task", made)[0] == 0
    shown = tool.run("session", "starts", "--org", world.org)[1]
    assert _tree(shown) == [
        (0, "creator", "agent"),
        (1, "session", host_main),
        (2, "session", made_main),
        (0, "creator", "user"),
        (1, "session", other_main),
    ]


def test_answers_outside_the_api_shape(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    task = world.task("A task")
    main = uuid7()
    hub.tasks[task]["sessions"] = [_session(task, main, 1)]
    path = ("GET", f"/v1/orgs/{world.org}/session-starts")
    row = hub.tasks[task]["task"]
    session = {
        "session_id": main,
        "task_id": task,
        "parent_session_id": None,
        "model_id": OPUS,
        "created_at": "2026-12-07T12:00:01.000Z",
    }
    person = {"kind": "user", "id": account.id, "session": None}
    bad_tasks = [
        "x",
        {"task": "x", "pinned_at": None, "creator": None},
        {"task": row, "pinned_at": None, "creator": {"kind": "device", "id": account.id, "session": None}},
        {"task": row, "pinned_at": None, "creator": {"kind": "agent", "id": "x", "session": None}},
        {"task": row, "pinned_at": None, "creator": {"kind": "agent", "id": account.id, "session": {"x": 1}}},
        {"task": row | {"org_id": uuid7()}, "pinned_at": None, "creator": person},
        {"task": row | {"task_id": "x"}, "pinned_at": None, "creator": person},
        {"task": row | {"wg_id": "x"}, "pinned_at": None, "creator": person},
        # a required key missing is no explicit null: a creator without `session`, a task without `creator` or
        # `pinned_at` (the valid task below keeps the explicit nulls)
        {"task": row, "pinned_at": None, "creator": {"kind": "user", "id": account.id}},
        {"task": row, "pinned_at": None},
        {"task": row, "creator": person},
        {"task": row, "pinned_at": 5, "creator": person},
        # `pinned_at` a time of the API form, `group` absent, null or one of the four
        {"task": row, "pinned_at": "yesterday", "creator": person},
        {"task": row, "pinned_at": "2026-12-07T12:00:00Z", "creator": person},
        {"task": row, "pinned_at": None, "creator": person, "group": "later"},
        {"task": row, "pinned_at": None, "creator": person, "group": 1},
    ]
    bad_sessions = [
        "x",
        {name: value for name, value in session.items() if name != "parent_session_id"},
        {name: value for name, value in session.items() if name != "model_id"},
        session | {"session_id": "x"},
        session | {"task_id": "x"},
        session | {"parent_session_id": "x"},
        session | {"model_id": 5},
        session | {"created_at": None},
        session | {"created_at": "soon"},
        session | {"model_id": "a model"},
        session | {"model_id": "claude-opus-5-5\n"},
        session | {"task_id": uuid7()},
    ]
    answer = {
        "generated_at": "2026-12-07T12:00:00.000Z",
        "tasks": [*bad_tasks, {"task": row, "pinned_at": None, "creator": person}],
        "more": -1,
        "sessions": [*bad_sessions, session],
        "sessions_cut": "yes",
    }
    hub.hooks[path] = lambda body, request: (200, answer)
    code, shown = tool.run("session", "starts", "--org", world.org)
    assert code == 0, shown
    assert shown["unverified"] == len(bad_tasks) + len(bad_sessions)
    assert (shown["more"], shown["sessions_cut"], shown["sessions"]) == (0, False, 1)
    # the view of one task keeps only that task
    focused = tool.run("session", "starts", "--org", world.org, "--task", uuid7())[1]
    assert focused["nodes"] == []
    assert focused["unverified"] == len(bad_tasks) + 1 + len(bad_sessions) + 1
    # `tasks` or `sessions` that is no list: refused (a valid `tasks` with no `sessions` or `sessions` of another form)
    refusals: list[dict[str, Any]] = [
        {"tasks": None, "sessions": []},
        {"tasks": [{"task": row, "pinned_at": None, "creator": person}]},
        answer | {"sessions": {"x": session}},
    ]
    for broken in refusals:
        hub.hooks[path] = _answering(broken)
        code, refused = tool.run("session", "starts", "--org", world.org)
        assert code != 0, refused
        assert refused["reason"] == "response_invalid", refused


@each_kind()
def test_a_model_has_the_name_the_hub_sends_for_every_kind(
    subscription_kind: str, tool: Tool, hub: HubFake, account: User
) -> None:
    """A session and the list of the models name a model as the hub's catalog does (`model_label`), whichever kind
    serves it; without a name, or with one that is no text (an older hub, a model the catalog does not name), as
    before."""
    models = {"claude": (OPUS, LABELS[OPUS], "Opus 5.5"), "openai": ("gpt-6.3-astra", "GPT-6.3 Astra", "gpt-6.3-astra")}
    model, label, former = models[BY_KIND[subscription_kind].family]
    world = World(tool, hub, account)
    task = world.task("Name the model")
    entry = _session(task, uuid7(), 1, model=model)
    hub.tasks[task]["sessions"] = [entry]

    def named() -> tuple[Any, Any]:
        code, shown = tool.run("session", "starts", "--org", world.org)
        assert code == 0, shown
        (row,) = (node for node in shown["nodes"] if node["kind"] == "session")
        assert row["model_id"] == model
        assert [(item["model_id"], item["sessions"]) for item in shown["models"]] == [(model, 1)]
        return row["model"], shown["models"][0]["model"]

    entry["session"]["model_label"] = label
    assert named() == (label, label)
    for missing in (None, "", 7):
        entry["session"]["model_label"] = missing
        assert named() == (former, former), missing
    del entry["session"]["model_label"]
    assert named() == (former, former)


def test_model_names_and_short_ids() -> None:
    assert tool_starts.model_name("claude-sonnet-5-5") == "Sonnet 5.5"
    assert tool_starts.model_name("gpt-5") == "gpt-5"
    assert tool_starts.model_name(None) is None
    assert tool_starts.short_id("0193000a-1b2c-7000-8000-000000000001") == "0193000a-1b2c"
