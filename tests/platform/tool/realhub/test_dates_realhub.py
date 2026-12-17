"""Start and due dates and the timeline with the agent tool on the real hub (ADR-906 section 5, work package WM-09):
`task dates` sets and clears the dates and answers whether the task is overdue for the zone it names, a key works
where a command names a task, `timeline show` answers the epics of a topic with their spans, the children of one epic,
the late `blocks` links and the summary, page by page and with `--all`; every refusal says what to do."""

from __future__ import annotations

from agent_platform.errors import NEXT_FOR_REASON

from .support import RealHub, pair, person, run_ok


def test_dates_and_the_timeline(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    org = str(
        run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    epics = []
    for title in ("Harden the login", "Rotate the keys"):
        task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", title, "--topic", topic)["task_id"])
        run_ok(tool, "task", "hierarchy", "--task", task, "--type", "epic")
        epics.append(task)
    story = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Review the flow")["task_id"])
    run_ok(tool, "task", "hierarchy", "--task", story, "--type", "story", "--parent", epics[1])
    set_dates = run_ok(
        tool, "task", "dates", "--task", epics[0], "--start", "2020-01-01", "--due", "2020-01-31", "--tz", "UTC"
    )
    assert (set_dates["start_date"], set_dates["due_date"], set_dates["overdue"], set_dates["tz"]) == (
        "2020-01-01",
        "2020-01-31",
        True,
        "UTC",
    )
    run_ok(tool, "task", "dates", "--task", story, "--start", "2999-12-01", "--due", "2999-12-31")
    cleared = run_ok(tool, "task", "dates", "--task", epics[0], "--start", "none")
    assert (cleared["start_date"], cleared["due_date"]) == (None, "2020-01-31")
    # a key names the task as well as its ID
    run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")
    run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic)
    by_key = run_ok(tool, "task", "dates", "--task", "SEC-1")
    assert by_key["task"]["task_id"] == epics[0]
    shown = run_ok(
        tool, "timeline", "show", "--org", org, "--topic", topic, "--tz", "Europe/Zurich", "--limit", "1", "--all"
    )
    assert [row["task"]["task_id"] for row in shown["rows"]] == epics
    assert [row["span"] for row in shown["rows"]] == [
        {"start": "2020-01-31", "due": "2020-01-31", "from_children": False},
        {"start": "2999-12-01", "due": "2999-12-31", "from_children": True},
    ]
    assert [row["overdue"] for row in shown["rows"]] == [True, False]
    assert shown["rows"][1]["children"]["total"] == 1
    assert (shown["summary"]["epics_open"], shown["total"], shown["tz"]) == (2, 2, "Europe/Zurich")
    children = run_ok(tool, "timeline", "show", "--org", org, "--topic", topic, "--epic", epics[1])
    assert [row["task"]["task_id"] for row in children["rows"]] == [story]
    for argv, reason in (
        (("task", "dates", "--task", story, "--due", "2999-11-01"), "dates_order"),
        (("task", "dates", "--task", story, "--due", "31.12.2026"), "due_invalid"),
        (("timeline", "show", "--org", org, "--topic", topic, "--from", "2026-01-01"), "window_invalid"),
        (("timeline", "show", "--org", org, "--topic", topic, "--tz", "CET"), "tz_invalid"),
    ):
        code, answer = tool.run(*argv)
        assert (code != 0, answer.get("reason")) == (True, reason), answer
        assert NEXT_FOR_REASON[(str(answer["error"]), reason)]
