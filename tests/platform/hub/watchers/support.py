"""Test support of the watchers suites (U-HUB-watchers): tasks through the browser API, the watcher rows, the
notification rows of work management and the audit rows, each read as the hub stored it."""

from __future__ import annotations

from typing import Any

from agent_hub.notifications import signals
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.whiteboards.support import Board, id_of

KINDS = ("task.assigned", "task.status", "task.changed", "task.mentioned")
Json = dict[str, Any]


def capture(board: Board, owner: Actor, assignee: Actor | None = None, **options: Any) -> str:
    """A task captured by `owner` (no agent, status `todo`; ADR-107), for `assignee` when given."""
    scene = board.scene
    task = new_id()
    meta = scene.wg_event(owner, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg)
    body: Json = {"task_id": task, "wg_id": scene.wg, "events": [meta], **options}
    if assignee is not None:
        body["assignee_id"] = assignee.id
    response = owner.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    return task


def tick(board: Board) -> None:
    """The hub's clock moves on by a second: the next write has a time of its own."""
    board.scene.world.hub.clock.advance(1)


def execute(board: Board, query: str, *params: object) -> None:
    with board.scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


def access(board: Board, person: Actor, *, revoked: bool) -> None:
    """Take the person's access to the scene's workgroup away, or give it back (the projection row, as a log entry
    `ungrant` / `grant` leaves it)."""
    execute(
        board,
        "UPDATE hub.wg_access SET revoked_seq = %s WHERE wg_id = %s AND user_id = %s",
        999 if revoked else None,
        board.scene.wg,
        person.id,
    )


def put(board: Board, actor: Actor, task: str, **changes: Any) -> None:
    """`PUT /v1/tasks/{task}/fields` at a time of its own, with the after-commit work done."""
    tick(board)
    response = actor.browser.put(f"/v1/tasks/{task}/fields", json=changes)
    assert response.status_code == 200, response.text
    signals.wait()


def read_all(actor: Actor) -> None:
    response = actor.browser.post("/v1/notifications/read", json={"all": True})
    assert response.status_code == 200, response.text


def watch(actor: Actor, task: str) -> Json:
    response = actor.browser.put(f"/v1/tasks/{task}/watch", json={})
    assert response.status_code == 200, response.text
    return dict(response.json())


def unwatch(actor: Actor, task: str) -> Json:
    response = actor.browser.delete(f"/v1/tasks/{task}/watch")
    assert response.status_code == 200, response.text
    return dict(response.json())


def watchers(actor: Actor, task: str, **params: str) -> Json:
    response = actor.browser.get(f"/v1/tasks/{task}/watchers", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def open_watches(board: Board, task: str) -> list[tuple[str, str]]:
    """`(user, source)` of the open watches of a task, oldest first."""
    found = board.rows(
        "SELECT user_id::text, source FROM hub.task_watcher WHERE task_id = %s AND ended_at IS NULL ORDER BY since, id",
        task,
    )
    return [(row[0], row[1]) for row in found]


def told(board: Board, actor: Actor, task: str | None = None) -> list[tuple[str, Any]]:
    """`(kind, detail)` of the actor's notifications of work management (oldest first), as the API answers them
    (checked against the contract by the test client); only those of `task` when given."""
    signals.wait()
    response = actor.browser.get("/v1/notifications")
    assert response.status_code == 200, response.text
    rows = [row for row in reversed(response.json()["notifications"]) if row["kind"] in KINDS]
    for row in rows:
        assert row["target"] == {"kind": "task", "org": board.scene.org, "task": row["task_id"]}
    return [(row["kind"], row["detail"]) for row in rows if task is None or row["task_id"] == task]


def other_kinds(board: Board, actor: Actor) -> list[tuple[str, str | None]]:
    """`(kind, ref)` of the actor's notifications of the kinds from before work management, oldest first."""
    signals.wait()
    rows = reversed(actor.browser.get("/v1/notifications").json()["notifications"])
    return [(row["kind"], row["ref"]) for row in rows if row["kind"] not in KINDS]


def audits(board: Board, task: str, action: str) -> list[tuple[str, Json]]:
    """`(actor, detail)` of the audit rows of an action on a task, each checked against its detail contract."""
    found = board.rows(
        "SELECT actor_id::text, detail FROM hub.audit WHERE task_id = %s AND action = %s ORDER BY seq", task, action
    )
    for row in found:
        contracts_registry().validate(f"audit/{action}.json", row[1])
    return [(row[0], row[1]) for row in found]


def member(board: Board) -> Actor:
    """A member of the organization without access to the scene's workgroup."""
    scene = board.scene
    person = scene.world.user()
    scene.world.join(scene.draft, person)
    return person


def prompt(board: Board, author: Actor, task: str) -> str:
    """A prompt of `author` in the task's chat; its event ID."""
    tick(board)
    event = board.scene.prompt(author, task)
    response = author.browser.post(f"/v1/tasks/{task}/prompts", json={"event": event})
    assert response.status_code == 200, response.text
    signals.wait()
    return id_of(event)


def entry(board: Board, author: Actor, task: str, *, notify: bool = False) -> Json:
    """A whiteboard entry of `author` on the task's board; the stored event."""
    return board.posted(author, board.entry(author, level="task", task=task), notify=[notify])[0]


def mention(board: Board, actor: Actor, task: str, event: str, *people: Actor) -> Json:
    tick(board)
    response = actor.browser.post(
        f"/v1/tasks/{task}/mentions", json={"event_id": event, "user_ids": [person.id for person in people]}
    )
    assert response.status_code == 200, response.text
    signals.wait()
    return dict(response.json())
