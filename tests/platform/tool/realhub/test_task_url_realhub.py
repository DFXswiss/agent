"""The link of a task in every result of the agent tool that names one, against the real hub
(`agent_platform.weblinks`): `url` beside the `task_id` it links to, the task's page `<origin>/o/<org>/t/<task>` at
the hub's public address (the hub serves the web client itself) - for create, capture, start, prompt, show, follow,
wait, edit, close and every row of list, overview, search and children."""

from __future__ import annotations

from agent_platform import weblinks

from .support import RealHub, pair, person, run_ok


def test_every_result_that_names_a_task_carries_its_link(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    org = str(run_ok(tool, "org", "create", "--name", "Acme", "--display-name", "Ada")["org_id"])
    wg = str(run_ok(tool, "wg", "create", "--org", org, "--name", "Research")["wg_id"])

    def link(task: str) -> str:
        return f"{real.origin}/o/{org}/t/{task}"

    created = run_ok(tool, "task", "create", "--wg", wg, "--text", "Fix the login bug")
    task = str(created["task_id"])
    assert created[weblinks.FIELD] == link(task)
    assert run_ok(tool, "task", "prompt", "--task", task, "--text", "And add a test.")["url"] == link(task)
    assert run_ok(tool, "task", "show", "--task", task)["task"]["url"] == link(task)
    assert run_ok(tool, "task", "follow", "--task", task, "--wait", "0")["url"] == link(task)
    assert run_ok(tool, "task", "wait", "--task", task, "--timeout", "0")["url"] == link(task)

    captured = run_ok(tool, "task", "capture", "--wg", wg, "--title", "Look at the logs")
    todo = str(captured["task_id"])
    assert captured["url"] == link(todo)
    assert run_ok(tool, "task", "edit", "--task", todo, "--urgency", "high")["url"] == link(todo)
    child = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Read one log")["task_id"])
    run_ok(tool, "task", "hierarchy", "--task", child, "--type", "subtask", "--parent", todo)
    children = run_ok(tool, "task", "children", "--task", todo)
    assert children["task"]["url"] == link(todo)
    assert [row["url"] for row in children["children"]] == [link(child)]
    assert run_ok(tool, "task", "start", "--task", child)["url"] == link(child)

    expected = {task: link(task), todo: link(todo), child: link(child)}
    for argv in (
        ("task", "list", "--wg", wg),
        ("task", "list", "--org", org),
        ("task", "overview", "--org", org),
        ("task", "search", "--org", org, "--query", "created >= startOfDay()"),
    ):
        rows = run_ok(tool, *argv)["tasks"]
        assert {row["task_id"]: row["url"] for row in rows} == expected, argv
    grouped = run_ok(tool, "task", "list", "--wg", wg, "--by-person")["people"]
    assert {row["task_id"]: row["url"] for group in grouped for row in group["tasks"]} == expected

    closed = run_ok(tool, "task", "close", "--task", task)
    assert (closed["task"]["task_id"], closed["task"]["url"]) == (task, link(task))
