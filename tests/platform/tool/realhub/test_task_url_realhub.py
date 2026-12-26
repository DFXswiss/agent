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
    org = str(
        run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])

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


def test_the_link_carries_the_unique_name_of_the_organization(real: RealHub) -> None:
    """ADR-2813: `org unique-name` sets the name at the real hub, and every link carries it until it is removed."""
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    created = run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")
    org, wg = str(created["org_id"]), str(created["default_wg"])
    task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Look at the logs")["task_id"])
    before = run_ok(tool, "org", "unique-name", "--org", org)
    assert (before["unique_name"], before["former_names"]) == (None, [])
    assert before["address"] == f"{real.origin}/o/{org}"

    named = run_ok(tool, "org", "unique-name", "--org", org, "--set", "Acme-Labs")
    assert (named["unique_name"], named["address"]) == ("acme-labs", f"{real.origin}/o/acme-labs")
    link = f"{real.origin}/o/acme-labs/t/{task}"
    assert run_ok(tool, "task", "show", "--task", task)["task"]["url"] == link
    assert [row["url"] for row in run_ok(tool, "task", "list", "--wg", wg)["tasks"]] == [link]
    assert run_ok(tool, "org", "show", "--org", org)["unique_name"] == "acme-labs"
    refused = tool.run("org", "unique-name", "--org", org, "--set", "no name")[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "unique_name_invalid")

    cleared = run_ok(tool, "org", "unique-name", "--org", org, "--clear")
    assert (cleared["unique_name"], cleared["former_names"]) == (None, ["acme-labs"])
    assert run_ok(tool, "task", "show", "--task", task)["task"]["url"] == f"{real.origin}/o/{org}/t/{task}"
    # the name stays with the organization that had it
    other = str(run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Other")["org_id"])
    taken = tool.run("org", "unique-name", "--org", other, "--set", "acme-labs")[1]
    assert (taken["error"], taken["reason"]) == ("hub_refused", "name_taken")


def test_the_other_commands_about_one_task_carry_its_link_too(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    org = str(
        run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])

    def link(task: str) -> str:
        return f"{real.origin}/o/{org}/t/{task}"

    # `task create --id` again with the ID of a task that exists: its answer, with the link
    made = run_ok(tool, "task", "create", "--wg", wg, "--text", "Fix the login bug")
    task = str(made["task_id"])
    again = run_ok(tool, "task", "create", "--wg", wg, "--text", "Fix the login bug", "--id", task)
    assert (again["existing"], again["url"]) == (True, link(task))
    for argv in (
        ("task", "queue", "--task", task),
        ("task", "operations", "--task", task),
        ("review", "verdicts", "--task", task),
        ("task", "charges", "--task", task),
        ("task", "usage", "--task", task),
        ("task", "history", "--task", task),
        ("task", "model", "--task", task, "--model", "default"),
        ("task", "profile", "--task", task, "--clear"),
        ("task", "pin", "--task", task),
        ("task", "unpin", "--task", task),
        ("task", "watch", "--task", task),
        ("task", "watchers", "--task", task),
        ("task", "unwatch", "--task", task),
        ("task", "log-work", "--task", task, "--time", "30m"),
        ("task", "worklogs", "--task", task),
        ("task", "estimate", "--task", task),
        ("session", "starts", "--org", org, "--task", task),
        ("agents", "show", "--task", task),
        ("agents", "rename", "--task", task, "--name", "Login doctor"),
        ("whiteboard", "add", "--org", org, "--task", task, "--text", "Morning or afternoon?"),
        ("whiteboard", "list", "--org", org, "--task", task),
    ):
        found = run_ok(tool, *argv)
        named = found["agent"] if argv[0] == "agents" and argv[1] == "show" else found
        named = named.get("task", named) if isinstance(named.get("task"), dict) else named
        assert (named["task_id"], named["url"]) == (task, link(task)), argv
    starts = run_ok(tool, "session", "starts", "--org", org)
    assert starts["url"] is None  # the tree of the whole organization names no one task
    assert all(node["url"] == link(node["task_id"]) for node in starts["nodes"] if "task_id" in node)

    # the main agents of a person and the situation view by category name every task with its link
    rows = run_ok(tool, "agents", "list", "--org", org)["agents"]
    assert {row["task_id"]: row["url"] for row in rows} == {task: link(task)}
    todo = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Look at the logs")["task_id"])
    waiting = run_ok(tool, "task", "list", "--org", org, "--state", "no-agent")["tasks"]
    assert {row["task_id"]: row["url"] for row in waiting} == {todo: link(todo)}
    replies = run_ok(tool, "task", "replies", "--task", todo)
    assert (replies["task_id"], replies["url"]) == (todo, link(todo))

    # links between two tasks: the task's link and the other task's (`other_url`)
    linked = run_ok(tool, "task", "link", "--task", task, "--to", todo, "--kind", "blocks")
    assert (linked["url"], linked["link"]["other_url"]) == (link(task), link(todo))
    listed = run_ok(tool, "task", "links", "--task", todo)
    assert (listed["url"], [row["other_url"] for row in listed["links"]]) == (link(todo), [link(task)])
    unlinked = run_ok(tool, "task", "unlink", "--task", task, "--link", str(linked["link"]["link_id"]))
    assert unlinked["url"] == link(task)
    entries = run_ok(tool, "task", "history", "--task", task)["entries"]
    links = [entry["new"] or entry["old"] for entry in entries if entry["field"] == "link"]
    assert links
    assert all(item["url"] == link(todo) for item in links)

    # the hierarchy and the keys: every task object of these commands with its link
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    epic = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Harden", "--topic", topic)["task_id"])
    sub = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Script", "--topic", topic)["task_id"])
    moved = run_ok(tool, "task", "hierarchy", "--task", sub, "--type", "subtask", "--parent", epic)["task"]
    assert (moved["task_id"], moved["url"]) == (sub, link(sub))
    run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")
    run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic)
    keyed = run_ok(tool, "task", "key", "--key", "SEC-1")["task"]
    assert (keyed["task_id"], keyed["url"]) == (epic, link(epic))
