"""Monitors in the agent tool (ADR-940 sections 6 to 8, package P3a): `monitor list`, `monitor show`, `task pause`,
`task resume` and `task create --monitor [INTERVAL]`, against the hub double with the monitor routes of the hub
(`agent_hub.monitor.routes`)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import errors, monitors
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg

MONITOR_ROUTE = r"/v1/tasks/(?P<task>[0-9a-f-]+)/monitor"
ORG = "0193002d-0000-7000-8000-0000000000a1"
WG = "0193002d-0000-7000-8000-0000000000a2"


def record(task: str, **fields: Any) -> dict[str, Any]:
    """A monitor in the hub's API form (`agent_hub.monitor.store.as_json`)."""
    return {
        "task_id": task,
        "org_id": ORG,
        "wg_id": WG,
        "state": "running",
        "reason": None,
        "state_at": "2026-12-11T10:00:00.000Z",
        "interval_s": 180,
        "wakes_per_hour": 6,
        "daily_cost_cap_micro_usd": 10_000_000,
        "check_version": None,
        "last_started_at": None,
        "last_ok_at": None,
        "last_hit_at": None,
        "last_error_code": None,
        "last_run": None,
        "open_hits": [],
        "wakes_last_hour": 0,
        "cost_today_micro_usd": 0,
        **fields,
    }


def monitor_routes(hub: HubFake) -> list[tuple[str, str, Any]]:
    """GET and PUT of the task's monitor as the hub answers them; each call recorded as `(method, path, body)`."""
    seen: list[tuple[str, str, Any]] = []
    stored: dict[str, dict[str, Any]] = {}

    def get(request: Any, body: Any, task: str) -> tuple[int, Any]:
        seen.append((request.method, request.path, body))
        return 200, {"monitor": stored.get(task, record(task))}

    def put(request: Any, body: Any, task: str) -> tuple[int, Any]:
        seen.append((request.method, request.path, body))
        row = stored.get(task, record(task))
        if body.get("paused") is True:
            row = {**row, "state": "paused", "reason": "person"}
        if body.get("paused") is False:
            row = {**row, "state": "running", "reason": None}
        if "interval_s" in body:
            row = {**row, "interval_s": body["interval_s"]}
        stored[task] = row
        return 200, {"monitor": row}

    hub.add_route("GET", MONITOR_ROUTE, get)
    hub.add_route("PUT", MONITOR_ROUTE, put)
    return seen


# --- the interval ---


def test_interval_seconds() -> None:
    for text, seconds in (("300", 300), ("90s", 90), ("5m", 300), ("1h", 3600), ("24h", 86_400), (" 60 ", 60)):
        assert monitors.interval_seconds(text) == seconds, text
    for bad in ("59", "30s", "25h", "86401", "5 m", "5d", "x", "", "-60", "1.5h", "1234567"):
        with pytest.raises(PlatformError) as raised:
            monitors.interval_seconds(bad)
        assert (raised.value.code, raised.value.fields["reason"]) == ("invalid_argument", "interval_invalid"), bad


def test_with_monitor() -> None:
    assert monitors.with_monitor(None) == ["monitor"]
    assert monitors.with_monitor(["a38"]) == ["a38", "monitor"]
    assert monitors.with_monitor(["monitor", "a38"]) == ["monitor", "a38"]


# --- monitor list and monitor show ---


def by_state(**counts: int) -> dict[str, int]:
    """The hub's `by_state`: every monitor state, 0 where not given."""
    return {state: counts.get(state, 0) for state in ("running", "degraded", "stale", "paused", "off")}


def listing(rows: Any, *, total: Any, states: Any, truncated: Any = False) -> dict[str, Any]:
    """`GET /v1/monitors` in its contract form (`api/monitors-list.response.json`)."""
    return {"monitors": rows, "total": total, "by_state": states, "truncated": truncated}


def test_monitor_list(tool: Tool, hub: HubFake, account: User) -> None:
    first, second = uuid7(), uuid7()
    paused = record(first, state="paused", reason="wake_cap", check_version=3, last_ok_at="2026-12-11T09:57:00.000Z")
    paused["open_hits"] = [{"digest": "d" * 43, "severity": "warn"}]
    paused["wakes_last_hour"] = 7
    plain = record(second, open_hits=None)
    rows: list[Any] = [paused, plain, "junk", {"task_id": 1}]
    states = by_state(running=1, paused=1, off=3)
    hub.add_route("GET", r"/v1/monitors", lambda request, body: (200, listing(rows, total=5, states=states)))
    code, listed = tool.run("monitor", "list")
    assert code == 0, listed
    # each with the link of its task, from the organization the hub's record names (`agent_platform.weblinks`)
    assert listed["monitors"] == [
        {**paused, "url": f"{hub.origin}/o/{ORG}/t/{first}"},
        {**plain, "url": f"{hub.origin}/o/{ORG}/t/{second}"},
    ]
    assert (listed["total"], listed["by_state"], listed["truncated"]) == (5, states, False)
    assert listed["lines"] == [
        "total 5: running 1, degraded 0, stale 0, paused 1, off 3",
        f"{first}  paused (wake_cap)  every 180s  check v3  last ok 2026-12-11T09:57:00.000Z  open hits 1  wakes 7/6"
        " per hour",
        f"{second}  running  every 180s  check none  last ok never  open hits 0  wakes 0/6 per hour",
    ]
    assert account.id


def test_monitor_list_says_when_the_hub_cut_it(tool: Tool, hub: HubFake, account: User) -> None:
    task = uuid7()
    answer = listing([record(task)], total=101, states=by_state(running=99, stale=2), truncated=True)
    hub.add_route("GET", r"/v1/monitors", lambda request, body: (200, answer))
    code, listed = tool.run("monitor", "list")
    assert code == 0, listed
    assert (listed["total"], listed["truncated"]) == (101, True)
    assert listed["lines"] == [
        "total 101: running 99, degraded 0, stale 2, paused 0, off 0",
        f"{task}  running  every 180s  check none  last ok never  open hits 0  wakes 0/6 per hour",
        monitors.CUT_LINE,
    ]
    assert account.id


def test_monitor_list_of_one_state_by_page(tool: Tool, hub: HubFake, account: User) -> None:
    task = uuid7()
    asked: list[dict[str, str]] = []
    answer = listing([record(task, state="stale")], total=3, states=by_state(running=1001, stale=3), truncated=True)

    def page(request: Any, body: Any) -> tuple[int, Any]:
        asked.append(dict(request.query))
        return 200, answer

    hub.add_route("GET", r"/v1/monitors", page)
    row = f"{task}  stale  every 180s  check none  last ok never  open hits 0  wakes 0/6 per hour"
    figures = "total stale 3; all: running more than 1000, degraded 0, stale 3, paused 0, off 0"
    # the first page, the next one from its cursor, and the last one without a cursor
    answer["next_before"] = "next"
    first = tool.run("monitor", "list", "--state", "stale", "--limit", "1")[1]
    assert (first["total"], first["truncated"], first["next_before"]) == (3, True, "next")
    assert first["lines"] == [figures, row, monitors.NEXT_LINE.format(cursor="next")]
    answer |= {"next_before": None, "truncated": False}
    last = tool.run("monitor", "list", "--state", "stale", "--limit", "1", "--before", "next")[1]
    assert (last["next_before"], last["lines"]) == (None, [figures, row])
    # the state alone is no page: the answer has no cursor
    assert "next_before" not in tool.run("monitor", "list", "--state", "stale")[1]
    assert asked == [
        {"state": "stale", "limit": "1"},
        {"state": "stale", "before": "next", "limit": "1"},
        {"state": "stale"},
    ]
    assert tool.run("monitor", "list", "--state", "other")[0] != 0  # no state of a monitor: nothing is asked
    assert len(asked) == 3
    assert account.id


def test_a_figure_above_the_hubs_bound_is_more_than_it() -> None:
    assert [monitors.shown(count) for count in (0, 1000, 1001)] == ["0", "1000", "more than 1000"]
    line = monitors.figures_line(1001, by_state(running=1001, paused=1000, off=1001))
    expected = "running more than 1000, degraded 0, stale 0, paused 1000, off more than 1000"
    assert line == f"total more than 1000: {expected}"


def test_monitor_list_of_none(tool: Tool, hub: HubFake, account: User) -> None:
    hub.add_route("GET", r"/v1/monitors", lambda request, body: (200, listing([], total=0, states=by_state())))
    code, listed = tool.run("monitor", "list")
    assert code == 0, listed
    assert listed["lines"] == ["total 0: running 0, degraded 0, stale 0, paused 0, off 0"]
    assert account.id


@pytest.mark.parametrize(
    "answer",
    [
        listing(None, total=0, states=by_state()),
        {"monitors": [], "total": 0, "by_state": by_state()},
        listing([], total=0, states=by_state(), truncated="yes"),
        listing([], total=0, states=by_state(), truncated=None),
        listing([], total=0, states=by_state(), truncated=1),
        # the figures: a total that is no non-negative integer
        {"monitors": [], "by_state": by_state(), "truncated": False},
        listing([], total=None, states=by_state()),
        listing([], total="1", states=by_state()),
        listing([], total=-1, states=by_state()),
        listing([], total=True, states=by_state()),
        listing([], total=1.0, states=by_state()),
        # a by_state without exactly the monitor states, or a count that is no non-negative integer
        {"monitors": [], "total": 0, "truncated": False},
        listing([], total=0, states=None),
        listing([], total=0, states=[0, 0, 0, 0, 0]),
        listing([], total=0, states={"running": 0, "degraded": 0, "stale": 0, "paused": 0}),
        listing([], total=0, states={**by_state(), "other": 0}),
        listing([], total=0, states={**by_state(), "off": -1}),
        listing([], total=0, states={**by_state(), "off": "1"}),
        listing([], total=0, states={**by_state(), "off": None}),
        listing([], total=0, states={**by_state(), "off": False}),
        listing([], total=0, states={**by_state(), "off": 1.5}),
        # a cursor that is no text
        {**listing([], total=0, states=by_state()), "next_before": 1},
    ],
)
def test_monitor_list_refuses_a_malformed_answer(
    tool: Tool, hub: HubFake, account: User, answer: dict[str, Any]
) -> None:
    hub.add_route("GET", r"/v1/monitors", lambda request, body: (200, answer))
    code, refused = tool.run("monitor", "list")
    assert code != 0
    assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid")
    assert account.id


def test_monitor_show(tool: Tool, hub: HubFake, account: User) -> None:
    seen = monitor_routes(hub)
    task = uuid7()
    code, shown = tool.run("monitor", "show", "--task", task)
    assert code == 0, shown
    assert shown["monitor"] == record(task)
    assert shown["url"] == f"{hub.origin}/o/{ORG}/t/{task}"
    assert shown["lines"] == [
        f"{task}  running  every 180s  check none  last ok never  open hits 0  wakes 0/6 per hour"
    ]
    assert seen == [("GET", f"/v1/tasks/{task}/monitor", None)]
    # the open hits, one line each (the hub knows only their digests)
    hits: list[Any] = [
        {"digest": "a" * 43, "severity": "critical", "opened_at": "2026-12-11T09:00:00.000Z", "acked": False},
        {
            "digest": "b" * 43,
            "severity": "warn",
            "opened_at": "2026-12-11T08:00:00.000Z",
            "acked": True,
            "muted_until": "2026-12-11T20:00:00.000Z",
        },
        "junk",
    ]
    answer = {"monitor": record(task, state="degraded", reason="error", last_error_code="timeout", open_hits=hits)}
    hub.hooks[("GET", f"/v1/tasks/{task}/monitor")] = lambda body, request: (200, answer)
    shown = tool.run("monitor", "show", "--task", task)[1]
    assert shown["lines"] == [
        f"{task}  degraded (error)  every 180s  check none  last ok never  open hits 3  wakes 0/6 per hour",
        f"hit {'a' * 43}  critical  opened 2026-12-11T09:00:00.000Z",
        f"hit {'b' * 43}  warn  opened 2026-12-11T08:00:00.000Z  acknowledged  muted until 2026-12-11T20:00:00.000Z",
    ]
    answer["monitor"]["open_hits"] = "junk"
    assert tool.run("monitor", "show", "--task", task)[1]["lines"][1:] == []


def test_monitor_show_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    task = uuid7()
    path = ("GET", f"/v1/tasks/{task}/monitor")
    assert tool.run("monitor", "show", "--task", "x")[1]["error"] == "invalid_argument"
    # a task that never had the mode, or an unknown one
    hub.hooks[path] = lambda body, request: (404, {"error": "not_found"})
    document = tool.run("monitor", "show", "--task", task)[1]
    assert (document["error"], document["reason"]) == ("not_found", "monitor_or_task")
    assert document["next"] == errors.NEXT_FOR_REASON[("not_found", "monitor_or_task")]
    # any other refusal stays as the hub sent it
    hub.hooks[path] = lambda body, request: (403, {"error": "forbidden"})
    document = tool.run("monitor", "show", "--task", task)[1]
    assert (document["error"], document["hub_error"], "reason" in document) == ("hub_refused", "forbidden", False)
    # an answer for another task, or none
    for answer in ({"monitor": record(uuid7())}, {"monitor": None}, {"monitor": {"task_id": 1}}):

        def answered(body: Any, request: Any, found: dict[str, Any] = answer) -> tuple[int, dict[str, Any]]:
            return 200, found

        hub.hooks[path] = answered
        assert tool.run("monitor", "show", "--task", task)[1]["reason"] == "response_invalid"
    assert account.id


# --- task pause and task resume ---


def test_task_pause_and_resume(tool: Tool, hub: HubFake, account: User) -> None:
    seen = monitor_routes(hub)
    task = uuid7()
    code, paused = tool.run("task", "pause", "--task", task)
    assert code == 0, paused
    assert (paused["task_id"], paused["paused"], paused["monitor"]["state"]) == (task, True, "paused")
    assert paused["line"].startswith(f"{task}  paused (person)  every 180s")
    assert paused["url"] == f"{hub.origin}/o/{ORG}/t/{task}"  # the task's page (`agent_platform.weblinks`)
    code, resumed = tool.run("task", "resume", "--task", task)
    assert code == 0, resumed
    assert (resumed["paused"], resumed["monitor"]["state"]) == (False, "running")
    assert seen == [
        ("PUT", f"/v1/tasks/{task}/monitor", {"paused": True}),
        ("PUT", f"/v1/tasks/{task}/monitor", {"paused": False}),
    ]
    assert account.id


def test_task_pause_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    task = uuid7()
    path = ("PUT", f"/v1/tasks/{task}/monitor")
    for direction in ("pause", "resume"):
        assert tool.run("task", direction, "--task", "x")[1]["error"] == "invalid_argument"
    # the mode is off
    off = {"error": "conflict", "detail": {"reason": "monitor_off"}}
    hub.hooks[path] = lambda body, request: (409, off)
    document = tool.run("task", "pause", "--task", task)[1]
    assert (document["error"], document["hub_error"], document["reason"]) == ("hub_refused", "conflict", "monitor_off")
    assert document["next"] == errors.NEXT_FOR_REASON[("hub_refused", "monitor_off")]
    # the task is closed while the mode is on: the hub answers the same refusal, and the next step names both causes
    document = tool.run("task", "resume", "--task", task)[1]
    assert (document["error"], document["reason"]) == ("hub_refused", "monitor_off")
    assert "mode on" in document["next"]
    assert "reopen the task" in document["next"]
    # another conflict, a task without a monitor, a malformed answer
    hub.hooks[path] = lambda body, request: (409, {"error": "conflict"})
    document = tool.run("task", "resume", "--task", task)[1]
    assert (document["hub_error"], "reason" in document) == ("conflict", False)
    hub.hooks[path] = lambda body, request: (404, {"error": "not_found"})
    assert tool.run("task", "resume", "--task", task)[1]["reason"] == "monitor_or_task"
    hub.hooks[path] = lambda body, request: (200, {"monitor": None})
    assert tool.run("task", "pause", "--task", task)[1]["reason"] == "response_invalid"
    assert account.id


# --- task create --monitor ---


def created_bodies(hub: HubFake) -> list[dict[str, Any]]:
    wanted = ("POST", "/v1/tasks")
    return [json.loads(request.raw) for request in hub.requests if (request.method, request.path) == wanted]


def test_create_a_monitor(tool: Tool, hub: HubFake, account: User) -> None:
    seen = monitor_routes(hub)
    wg = default_wg(hub, account)
    # without an interval: the mode only, the platform's interval
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Watch the payouts", "--monitor")
    assert code == 0, created
    assert created["modes"] == ["monitor"]
    assert created_bodies(hub)[-1]["modes"] == ["monitor"]
    assert "monitor" not in created
    assert seen == []
    # with an interval, set once the task exists; the modes given keep their order, monitor once
    argv = ("task", "create", "--wg", wg, "--text", "Watch the mails", "--mode", "a38", "--monitor", "5m")
    code, created = tool.run(*argv)
    assert code == 0, created
    task = created["task_id"]
    assert created_bodies(hub)[-1]["modes"] == ["a38", "monitor"]
    assert created["monitor"]["interval_s"] == 300
    assert created["monitor_line"].startswith(f"{task}  running  every 300s")
    assert seen == [("PUT", f"/v1/tasks/{task}/monitor", {"interval_s": 300})]
    argv = ("task", "create", "--wg", wg, "--text", "Again", "--mode", "monitor", "--monitor", "120")
    assert tool.run(*argv)[1]["modes"] == ["monitor"]


def test_create_a_monitor_with_a_bad_interval_sends_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    seen = monitor_routes(hub)
    wg = default_wg(hub, account)
    before = len(created_bodies(hub))
    for interval in ("30s", "2d", "x"):
        document = tool.run("task", "create", "--wg", wg, "--text", "Watch", "--monitor", interval)[1]
        assert (document["error"], document["reason"]) == ("invalid_argument", "interval_invalid"), interval
        assert document["next"] == errors.NEXT_FOR_REASON[("invalid_argument", "interval_invalid")]
    assert len(created_bodies(hub)) == before
    assert seen == []


def test_create_a_monitor_whose_interval_is_refused_names_the_task(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    off = {"error": "conflict", "detail": {"reason": "monitor_off"}}
    hub.add_route("PUT", MONITOR_ROUTE, lambda request, body, task: (409, off))
    code, document = tool.run("task", "create", "--wg", wg, "--text", "Watch", "--monitor", "1h")
    assert code == 1
    task = created_bodies(hub)[-1]["task_id"]
    assert (document["error"], document["reason"], document["task_id"], document["created"]) == (
        "hub_refused",
        "monitor_off",
        task,
        True,
    )


def test_another_refusal_of_the_interval_stays_the_hubs(tool: Tool, hub: HubFake, account: User) -> None:
    """A refusal of the interval other than `monitor_off` (here a `403 forbidden` of the user's rights) is passed on as
    the hub's error, with the task it created; the hosted orchestrator sets the interval as its user does (ADR-1528)."""
    wg = default_wg(hub, account)
    hub.add_route("PUT", MONITOR_ROUTE, lambda request, body, task: (403, {"error": "forbidden"}))
    code, document = tool.run("task", "create", "--wg", wg, "--text", "Watch", "--monitor", "1h")
    assert code == 1
    task = created_bodies(hub)[-1]["task_id"]
    assert (document["error"], document["hub_error"], document["task_id"]) == ("hub_refused", "forbidden", task)
    assert ("hub_refused", "paused_only") not in errors.NEXT_FOR_REASON


def test_create_a_monitor_again_with_its_id(tool: Tool, hub: HubFake, account: User) -> None:
    """A repetition with `--id` after a lost answer creates no second task and still sets the interval."""
    seen = monitor_routes(hub)
    wg = default_wg(hub, account)
    task = uuid7()
    argv = ("task", "create", "--wg", wg, "--text", "Watch", "--monitor", "10m", "--id", task)
    first = tool.run(*argv)[1]
    assert first["task_id"] == task
    code, again = tool.run(*argv)
    assert code == 0, again
    assert (again["task_id"], again["existing"], again["monitor"]["interval_s"]) == (task, True, 600)
    assert [body for _method, _path, body in seen] == [{"interval_s": 600}, {"interval_s": 600}]
