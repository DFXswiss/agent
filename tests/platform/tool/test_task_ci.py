"""`task ci` (`agent_platform.taskci`; ADR-691, ADR-080 clarification of 2026-12-16): the platform's own CI checks of a
task as its tab CI shows them, with the masked failure tail of a red check, against the hub double with events a
device of the workgroup wrote."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import taskci
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

SHA_A, SHA_B = "a" * 40, "b" * 40
TAIL = "FAIL src/example.spec.ts\nTOKEN=[masked]\nTests: 1 failed, 41 passed, 42 total\n"


def body(check: str, state: str, *, sha: str = SHA_A, check_id: str | None = None, **changes: Any) -> dict[str, Any]:
    ended = state not in ("held", "queued", "running")
    found: dict[str, Any] = {
        "repo": "example-org/example-repo",
        "number": 7,
        "sha": sha,
        "check": check,
        "state": state,
        "reason": None,
        "check_id": check_id,
        "job_id": "j-0000000000" + check_id[-2:] if ended and check_id else None,
        "queued_at": "2026-12-16T11:00:00.000Z",
        "started_at": "2026-12-16T11:00:20.000Z",
        "ended_at": "2026-12-16T11:04:08.000Z" if ended else None,
        "duration_ms": 228100 if ended else None,
        "exit_code": (0 if state == "passed" else 1) if ended else None,
        "summary": None,
        "log": {"bytes": 29594, "kept": "nowhere"} if ended else None,
        "tail": TAIL if state == "failed" else None,
    }
    found.update(changes)
    return found


def test_task_ci_lists_the_runs_and_shows_the_tail_on_request(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    other = new_task(tool, wg, "Another task")
    session = add_session(hub, task, device=device)
    run_a, run_b = uuid7(), uuid7()

    def write(run: str, found: dict[str, Any], on: str = task, kind: str = "ci.check") -> None:
        device_event(hub, account, device, kind, found, wg=wg, task=on, session=session, ref=run)

    write(run_a, body("checks", "running", check_id="ck-0000000000a1"))
    write(run_a, body("checks", "failed", check_id="ck-0000000000a1"))
    older = {key: value for key, value in body("lint", "passed", check_id="ck-0000000000a2").items() if key != "tail"}
    write(run_a, older)  # an event of a runner before the tail
    write(run_a, body("lint", "passed", sha=SHA_B))  # another head in the same run: left out
    write(run_b, body("checks", "passed", sha=SHA_B, check_id="ck-0000000000b1"))
    write(run_b, body("checks", "failed", sha=SHA_B), on=other)  # another task's check: not read
    write(run_b, {"broken": True})  # out of contract: counted
    code, shown = tool.run("task", "ci", "--task", task)
    assert code == 0, shown
    assert shown["url"].endswith(f"/t/{task}?tab=ci")
    assert (shown["unverified"], shown["locked"], shown["next_before"]) == (1, 0, None)
    assert [(r["run"], r["sha"], r["state"]) for r in shown["runs"]] == [
        (run_b, SHA_B, "passed"),
        (run_a, SHA_A, "failed"),
    ]
    checks = shown["runs"][1]["checks"]
    assert [(c["check"], c["state"], c["exit_code"]) for c in checks] == [
        ("checks", "failed", 1),
        ("lint", "passed", 0),
    ]
    assert all("tail" not in c for c in checks)  # only on request
    logged = tool.run("task", "ci", "--task", task, "--log")[1]
    assert [c["tail"] for c in logged["runs"][1]["checks"]] == [TAIL, None]
    by_check = tool.run("task", "ci", "--task", task, "--job", "ck-0000000000a1")[1]
    assert [[(c["check_id"], c["tail"]) for c in r["checks"]] for r in by_check["runs"]] == [
        [("ck-0000000000a1", TAIL)]
    ]
    by_job = tool.run("task", "ci", "--task", task, "--job", "j-0000000000a1")[1]
    assert by_job["runs"] == by_check["runs"]
    one = tool.run("task", "ci", "--task", task, "--run", run_b)[1]
    assert [r["run"] for r in one["runs"]] == [run_b]
    page = tool.run("task", "ci", "--task", task, "--limit", "2")[1]
    assert page["next_before"] is not None
    rest = tool.run("task", "ci", "--task", task, "--before", str(page["next_before"]))[1]
    assert {r["run"] for r in rest["runs"]} <= {run_a, run_b}


def test_a_named_run_is_read_however_many_newer_events_the_task_has(tool: Tool, hub: HubFake, account: User) -> None:
    """`--run` asks the hub for the run itself: an old run is found behind newer ones, one of several pages whole."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    old, new = uuid7(), uuid7()

    def write(run: str, found: dict[str, Any]) -> None:
        device_event(hub, account, device, "ci.check", found, wg=wg, task=task, session=session, ref=run)

    write(old, body("coverage", "failed", check_id="ck-0000000000a1"))
    write(old, body("flow", "error", check_id="ck-0000000000a2", reason="runner_restarted"))
    write(old, body("lint", "passed", check_id="ck-0000000000a3"))
    for _ in range(3):
        write(new, body("coverage", "running", sha=SHA_B, check_id="ck-0000000000b1"))
    shown = tool.run("task", "ci", "--task", task, "--run", old, "--limit", "2", "--log")[1]
    (found,) = shown["runs"]
    assert (found["run"], found["state"], shown["next_before"]) == (old, "failed", None)
    assert [(c["check"], c["state"], c["reason"], c["tail"]) for c in found["checks"]] == [
        ("coverage", "failed", None, TAIL),
        ("flow", "error", "runner_restarted", None),
        ("lint", "passed", None, None),
    ]
    one = tool.run("task", "ci", "--task", task, "--run", old, "--job", "ck-0000000000a1")[1]
    assert [[c["check"] for c in r["checks"]] for r in one["runs"]] == [["coverage"]]
    foreign = tool.run("task", "ci", "--task", task, "--run", new, "--job", "ck-0000000000a1")[1]
    assert foreign["runs"] == []


def test_a_check_of_another_run_is_left_out_whatever_the_hub_answers(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signed `ref` of each event decides, not the hub's filter: with `--job` such a check ends no search either."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    asked, other = uuid7(), uuid7()

    def write(run: str, found: dict[str, Any]) -> None:
        device_event(hub, account, device, "ci.check", found, wg=wg, task=task, session=session, ref=run)

    write(asked, body("coverage", "failed", check_id="ck-0000000000a1"))
    write(other, body("coverage", "passed", check_id="ck-0000000000b1"))
    write(other, body("flow", "passed", check_id="ck-0000000000a1"))

    filtered = taskci.newest_events

    def unfiltered(account: Any, wg: str, query: dict[str, str], count: int, before: int | None) -> Any:
        return filtered(account, wg, {name: query[name] for name in query if name != "ref"}, count, before)

    monkeypatch.setattr(taskci, "newest_events", unfiltered)
    shown = tool.run("task", "ci", "--task", task, "--run", asked)[1]
    assert [(r["run"], [c["check"] for c in r["checks"]]) for r in shown["runs"]] == [(asked, ["coverage"])]
    assert shown["unverified"] == 2
    one = tool.run("task", "ci", "--task", task, "--run", asked, "--job", "ck-0000000000a1", "--limit", "1")[1]
    assert [(r["run"], [c["check"] for c in r["checks"]]) for r in one["runs"]] == [(asked, ["coverage"])]


def test_task_ci_refuses_wrong_arguments(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    for extra in (
        ("--job", "ck-1"),
        ("--job", "x"),
        ("--run", "not-a-run"),
        ("--limit", "0"),
        ("--limit", str(taskci.LIMIT_MAX + 1)),
        ("--before", "0"),
    ):
        code, shown = tool.run("task", "ci", "--task", task, *extra)
        assert code != 0, extra
        assert shown["error"] == "invalid_argument", extra
    code, empty = tool.run("task", "ci", "--task", task)
    assert code == 0, empty
    assert (empty["runs"], empty["next_before"]) == ([], None)


def test_the_state_of_a_run() -> None:
    assert taskci.run_state([]) == "running"
    assert taskci.run_state([{"state": "passed"}, {"state": "queued"}]) == "running"
    assert taskci.run_state([{"state": "passed"}, {"state": "error"}]) == "failed"
    assert taskci.run_state([{"state": "passed"}]) == "passed"


def test_a_run_lists_at_most_the_checks_of_the_definition() -> None:
    run = uuid7()
    events = [
        {"seq": n, "ref": run, "body": body(f"c{n}", "passed", check_id=f"ck-{n:012x}")}
        for n in range(taskci.CHECKS_MAX + 2)
    ]
    (found,) = taskci.runs_of(events, log=False)
    assert len(found["checks"]) == taskci.CHECKS_MAX


def test_events_that_do_not_open_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_opened`: an event that does not verify, one of another task or kind or without a run, one whose key the user
    lacks (`locked`) and one off the contract are left out and counted."""
    task, run = uuid7(), uuid7()
    good = {"task": task, "kind": "ci.check", "ref": run, "seq": 1, "body": body("unit", "passed")}
    answers: list[Any] = [
        None,
        {**good, "task": uuid7()},
        {**good, "kind": "prompt"},
        {**good, "ref": ""},
        {**good, "locked": True},
        {**good, "body": {"x": 1}},
        good,
    ]
    monkeypatch.setattr(taskci, "open_item", lambda *_args, **_kwargs: answers.pop(0))
    account = SimpleNamespace(keys=lambda _org: {})
    found, left, locked = taskci._opened(account, "org", "wg", task, list(range(7)))  # type: ignore[arg-type]
    assert (found, left, locked) == ([good], 5, 1)


def test_a_body_without_the_fields_is_not_valid() -> None:
    good = body("checks", "failed", check_id="ck-0000000000a1")
    assert taskci._valid(good)
    wrongs: tuple[object, ...] = (None, [], {**good, "number": "7"}, {**good, "tail": 5}, {**good, "state": 1})
    for wrong in wrongs:
        assert not taskci._valid(wrong), wrong
    assert not taskci._valid({key: value for key, value in good.items() if key != "log"})
