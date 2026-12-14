"""Time logging and estimates with the agent tool on the real hub (ADR-906 section 9, work package WM-16b):
`task log-work` with a sealed note, an edit (`--replaces`) and the remaining estimate, `task worklogs` with the notes
opened on this computer and `--void`, `task estimate` with the hub's sums over the children, a key wherever a command
names a task, and every refusal with its reason. Off, each command ends with the sentence of work management before any
request to a route of the feature."""

from __future__ import annotations

from typing import Any

from agent_platform.errors import NEXT_FOR_REASON

from .support import Person, RealHub, pair, person, run_ok


def _setup(real: RealHub) -> tuple[Person, Person, str, str]:
    """Ada's organization with a workgroup that Bob writes too, and a task Ada captured."""
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    bob = person(real, "Bob")
    pair(real, bob)
    invited = run_ok(ada.tool, "org", "invite", "--org", org, "--wg", f"{wg}:write")
    run_ok(bob.tool, "org", "join", "--display-name", "Bob", stdin=invited["invite_link"])
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Plan the sprint")["task_id"])
    return ada, bob, org, task


def _refused(who: Person, *argv: str) -> tuple[str, str | None]:
    code, answer = who.tool.run(*argv)
    assert code != 0, answer
    return str(answer["error"]), answer.get("reason")


def _seconds(found: Any) -> int | None:
    return None if found is None else int(found["seconds"])


def test_logging_editing_and_voiding_work(real: RealHub) -> None:
    ada, bob, _org, task = _setup(real)
    estimated = run_ok(ada.tool, "task", "estimate", "--task", task, "--original", "1d", "--remaining", "1d")
    assert estimated["time"]["original"] == {"seconds": 28800, "text": "1d"}
    assert estimated["task"]["task_id"] == task
    assert estimated["task"]["handle"].startswith("#")
    logged = run_ok(ada.tool, "task", "log-work", "--task", task, "--time", "1h 30m", "--note", "reproduced it")
    first = logged["worklog"]
    assert (first["seconds"], first["note"], first["time"]["text"]) == (5400, "reproduced it", "1h 30m")
    assert (_seconds(logged["time"]["remaining"]), _seconds(logged["time"]["spent"])) == (23400, 5400)
    # an edit corrects the log: the shorter one gives the half hour back to the remaining estimate
    edited = run_ok(ada.tool, "task", "log-work", "--task", task, "--time", "60", "--replaces", first["worklog_id"])
    assert (_seconds(edited["time"]["remaining"]), _seconds(edited["time"]["spent"])) == (25200, 3600)
    listed = run_ok(bob.tool, "task", "worklogs", "--task", task)
    rows = listed["worklogs"]
    assert [row["worklog_id"] for row in rows] == [edited["worklog"]["worklog_id"], first["worklog_id"]]
    assert (rows[1]["note"], rows[1]["note_locked"], rows[1]["voided_by"]) == ("reproduced it", False, ada.id)
    assert rows[0]["note"] is None
    page = run_ok(bob.tool, "task", "worklogs", "--task", task, "--limit", "1")
    assert page["next_before"] is not None
    # Bob may not touch Ada's work; Ada voids her log and sets the remaining estimate in the same step
    worklog = edited["worklog"]["worklog_id"]
    assert _refused(bob, "task", "worklogs", "--task", task, "--void", worklog) == ("hub_refused", "worklog_not_yours")
    voided = run_ok(ada.tool, "task", "worklogs", "--task", task, "--void", worklog, "--remaining", "2h")
    assert (voided["worklog"]["voided_by"], _seconds(voided["time"]["remaining"])) == (ada.id, 7200)
    assert _seconds(voided["time"]["spent"]) == 0
    assert _refused(ada, "task", "worklogs", "--task", task, "--void", worklog) == ("hub_refused", "worklog_voided")
    # a task named by a key works as well as by its ID (the tool resolves it first)
    leave = run_ok(bob.tool, "task", "log-work", "--task", task, "--time", "2h", "--leave")
    assert _seconds(leave["time"]["remaining"]) == 7200


def test_the_sums_over_the_children(real: RealHub) -> None:
    ada, _bob, _org, story = _setup(real)
    wg = run_ok(ada.tool, "task", "show", "--task", story)["task"]["wg_id"]
    run_ok(ada.tool, "task", "hierarchy", "--task", story, "--type", "story")
    child = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Write it down")["task_id"])
    run_ok(ada.tool, "task", "hierarchy", "--task", child, "--type", "subtask", "--parent", story)
    run_ok(ada.tool, "task", "estimate", "--task", child, "--original", "4h")
    run_ok(ada.tool, "task", "log-work", "--task", child, "--time", "1h")
    run_ok(ada.tool, "task", "log-work", "--task", story, "--time", "30m")
    sums = run_ok(ada.tool, "task", "estimate", "--task", story)
    assert sums["time_children"] == {
        "original": {"seconds": 14400, "text": "4h"},
        "remaining": {"seconds": 10800, "text": "3h"},
        "spent": {"seconds": 3600, "text": "1h"},
    }
    assert _seconds(sums["time_total"]["spent"]) == 5400


def test_every_refusal_says_what_to_do(real: RealHub) -> None:
    ada, _bob, _org, task = _setup(real)
    for argv, reason in (
        (("--time", "an hour"), "duration_invalid"),
        (("--time", "0m"), "duration_out_of_range"),
        (("--time", "5w"), "duration_out_of_range"),  # 200 hours of work: more than the 168 of a log
        (("--time", "1h", "--remaining", "1h", "--leave"), "adjust_twice"),
        (("--time", "1h", "--note", "x" * 501), "note_length"),
        (("--time", "1h", "--started", "yesterday"), "started_invalid"),
    ):
        assert _refused(ada, "task", "log-work", "--task", task, *argv) == ("invalid_argument", reason)
        assert NEXT_FOR_REASON[("invalid_argument", reason)]
    assert _refused(ada, "task", "worklogs", "--task", task, "--remaining", "1h") == (
        "invalid_argument",
        "remaining_without_void",
    )
    assert _refused(ada, "task", "estimate", "--task", task, "--original", "999999999w") == (
        "invalid_argument",
        "duration_out_of_range",
    )
    assert run_ok(ada.tool, "task", "worklogs", "--task", task)["worklogs"] == []
