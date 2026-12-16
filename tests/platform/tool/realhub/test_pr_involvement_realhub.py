"""`pr show` from a pull request to every task and session involved in it, against the real hub (ADR-650): the rows
the devices registered for the operations of three tasks and their review subagents (stored as
`agent_hub.contexts.involvement.register` stores them, with the operations they name), served by `agent_hub`'s own
route and opened by the tool; a pull request no platform session touched says so until a person links it; `pr
fix-conflicts` records that the task was asked; a member of another organization sees nothing of it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7

from .support import RealHub, pair, person, ring, run_ok

REPO, NUMBER = "DFXswiss/agent", 544
ADDRESS = f"https://github.com/{REPO}/pull/{NUMBER}"


class Scene:
    """The organization of Ada with its tasks, sessions and operations, written as the hub stores them."""

    def __init__(self, real: RealHub, ada: Any, wg: str) -> None:
        self.real, self.ada, self.wg = real, ada, wg
        self.key = ring(ada)[("wg", wg, 1)]
        self.tag = crypto.pr_link_tag(crypto.pr_link_key(self.key), REPO, NUMBER)

    def main(self, task: str) -> str:
        """The main session the hub created with the task."""
        with self.real.harness.pool.connection() as connection:
            found = connection.execute(
                "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0", (task,)
            ).fetchall()
        assert len(found) == 1
        return str(found[0][0])

    def session(self, task: str, parent: str, model: str = "claude-opus-5-5", later: int = 0) -> str:
        """A subagent session under `parent`, created `later` seconds after the hub's time: the hub lists a task's
        sessions by `created_at` and then by ID (`agent_hub.contexts.involvement._sessions`), so two sessions of the
        same time come in the order of their random IDs."""
        session, now = uuid7(), self.real.harness.clock() + timedelta(seconds=later)
        with self.real.harness.pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
                " created_at, model_id) SELECT %s, id, org_id, wg_id, owner_id, %s, 1, 'working', %s, %s"
                " FROM hub.task WHERE id = %s",
                (session, parent, now, model, task),
            )
        return session

    def sealed(self, task: str, origin: str) -> str:
        return crypto.seal_pr_link(
            crypto.pr_link_body_key(self.key),
            wg_id=self.wg,
            epoch=1,
            tag=self.tag,
            task_id=task,
            origin=origin,
            repo=REPO,
            number=NUMBER,
        )

    def touched(self, task: str, session: str, op_type: str, role: str, minutes: int) -> str:
        """A succeeded operation of the session and the row its device registered for it."""
        operation = uuid7()
        at = self.real.harness.clock() + timedelta(minutes=minutes)
        with self.real.harness.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " created_at, finished_at) SELECT %s, org_id, wg_id, %s, %s, %s, owner_id, %s, 'succeeded', %s, %s"
                " FROM hub.task WHERE id = %s",
                (operation, task, session, uuid7(), op_type, at, at, task),
            )
            connection.execute(
                "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at,"
                " created_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s)",
                (operation, self.wg, self.tag, task, session, role, self.sealed(task, f"device:{session}"), at, at),
            )
        return operation

    def device_link(self, task: str, session: str) -> None:
        with self.real.harness.pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at)"
                " VALUES (%s, 1, %s, %s, %s, %s, %s)",
                (self.wg, self.tag, task, session, self.sealed(task, f"device:{session}"), self.real.harness.clock()),
            )


def test_a_pull_request_leads_to_every_task_and_session(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    first = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Open the pull request")["task_id"])
    second = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Finish the pull request")["task_id"])
    third = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Resolve its conflicts")["task_id"])
    scene = Scene(real, ada, wg)
    # nothing yet: the pull request says that no platform session worked on it
    shown = run_ok(ada.tool, "pr", "show", ADDRESS, "--no-status")
    assert (shown["links"], shown["involved"]["platform"]) == ([], False)
    assert f"pr link {ADDRESS} --task" in shown["involved"]["note"]
    # task 1 opens it and its review subagents review it; task 2 fixes the findings; task 3 resolves conflicts
    main = scene.main(first)
    # the second review subagent starts after the first: the listed order of a task's sessions is their creation
    review_1, review_2 = scene.session(first, main, later=1), scene.session(first, main, "claude-fable-5-2", later=2)
    created = scene.touched(first, main, "github.create_pull_request", "created", 1)
    scene.device_link(first, main)
    scene.touched(first, review_1, "review.verdict", "reviewed", 2)
    scene.touched(first, review_2, "github.comment", "reviewed", 3)
    fixer = scene.main(second)
    scene.touched(second, fixer, "github.get_pull_request", "read", 4)
    scene.touched(second, fixer, "github.push", "pushed", 5)
    resolver = scene.main(third)
    scene.touched(third, resolver, "github.merge_base", "resolved_conflicts", 6)
    scene.touched(third, resolver, "github.push", "pushed", 7)
    shown = run_ok(ada.tool, "pr", "show", ADDRESS, "--no-status")
    assert shown["unverified"] == 0
    assert [(link["task_id"], link["session_id"]) for link in shown["links"]] == [(first, main)]
    tasks = shown["involved"]["tasks"]
    # newest first: the task that last took part leads
    assert [(t["task_id"], t["title"], t["roles"]) for t in tasks] == [
        (third, "Resolve its conflicts", ["resolved_conflicts", "pushed"]),
        (second, "Finish the pull request", ["read", "pushed"]),
        (first, "Open the pull request", ["created", "reviewed"]),
    ]
    opener = tasks[2]
    sessions = [(s["session_id"], s["kind"], [r["role"] for r in s["roles"]]) for s in opener["sessions"]]
    assert sessions == [
        (main, "main", ["created"]),
        (review_1, "subagent", ["reviewed"]),
        (review_2, "subagent", ["reviewed"]),
    ]
    assert [s["model_id"] for s in opener["sessions"]] == [
        None,
        "claude-opus-5-5",
        "claude-fable-5-2",
    ]  # no model before the start
    entries = shown["involved"]["entries"]
    assert entries[0]["id"] == created
    assert [e.get("review") for e in entries if e["role"] == "reviewed"] == [1, 2]
    assert [e["after_review"] for e in entries if e["role"] == "pushed"] == [True, True]
    # the hub holds neither the repository nor the number
    with real.harness.pool.connection() as connection:
        stored = connection.execute("SELECT * FROM hub.pr_involvement WHERE wg_id = %s", (wg,)).fetchall()
    assert len(stored) == 7
    assert "DFXswiss" not in str(stored)
    assert "544" not in str([row[3] for row in stored])
    # a person asks the first task to resolve conflicts: recorded as `asked`
    sent = run_ok(ada.tool, "pr", "fix-conflicts", ADDRESS, "--task", first, "--anyway")
    assert sent["asked"] == {"recorded": True, "code": None}
    again = run_ok(ada.tool, "pr", "show", ADDRESS, "--no-status")["involved"]["tasks"]
    asked = next(task for task in again if task["task_id"] == first)["asked"]
    assert [item["user_id"] for item in asked] == [ada.id]
    # a member of another organization finds nothing of it
    eve = person(real, "Eve")
    pair(real, eve)
    hidden = run_ok(eve.tool, "pr", "show", ADDRESS, "--no-status")
    assert (hidden["links"], hidden["involved"]["tasks"], hidden["involved"]["platform"]) == ([], [], False)


def test_a_pull_request_pushed_from_outside_is_linked_by_a_person(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Window wording")["task_id"])
    outside = f"{REPO}#614"
    assert run_ok(ada.tool, "pr", "show", outside, "--no-status")["involved"]["platform"] is False
    assert run_ok(ada.tool, "pr", "link", outside, "--task", task)["created"] is True
    shown = run_ok(ada.tool, "pr", "show", outside, "--no-status")
    assert shown["involved"]["platform"] is True
    [entry] = shown["involved"]["entries"]
    assert (entry["role"], entry["task_id"], entry["user_id"]) == ("linked", task, ada.id)
    assert shown["involved"]["tasks"][0]["state"] == "scheduling"  # as the hub created it
