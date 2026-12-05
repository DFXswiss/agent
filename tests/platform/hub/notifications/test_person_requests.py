"""U-HUB-notifications (agreements with people, ADR-351): a task captured for another person than its owner waits for
that person and tells them at once (`needs_decision/assigned`, `task.attention` to the assignee, "Waiting for me" of the
assignee); the answer and the follow-up question travel back and forth as task-level whiteboard entries, each one a
`task.reply` to the other side; the close of the task is one too."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.notifications import rules, signals
from agent_hub.stream import publish
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.whiteboards.support import Board, ref_of

RECORD = "SELECT category, reason, ref_kind, ref_id::text FROM hub.task_attention WHERE task_id = %s"


def _capture(board: Board, owner: Actor, assignee: Actor | None) -> str:
    """A task captured by `owner` for `assignee` (no agent; ADR-107)."""
    scene = board.scene
    task = new_id()
    meta = scene.wg_event(owner, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg)
    body: dict[str, Any] = {"task_id": task, "wg_id": scene.wg, "events": [meta]}
    if assignee is not None:
        body["assignee_id"] = assignee.id
    response = owner.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    return task


def _notes(board: Board, actor: Actor, kind: str | None = None) -> list[dict[str, Any]]:
    """The actor's notifications (oldest first), only of `kind` when given."""
    response = actor.browser.get("/v1/notifications")
    assert response.status_code == 200, response.text
    rows = list(reversed(response.json()["notifications"]))
    return [row for row in rows if kind is None or row["kind"] == kind]


def _summary(board: Board, actor: Actor) -> dict[str, Any]:
    response = actor.browser.get(f"/v1/orgs/{board.scene.org}/attention/summary")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _mine(board: Board, actor: Actor) -> list[str]:
    path = f"/v1/orgs/{board.scene.org}/attention?category=needs_decision&mine=1"
    response = actor.browser.get(path)
    assert response.status_code == 200, response.text
    return [item["task"]["task_id"] for item in response.json()["items"]]


def _reply(board: Board, author: Actor, task: str, *, notify: bool = False) -> str:
    entry = board.posted(author, board.entry(author, level="task", task=task), notify=[notify])[0]
    return ref_of(entry)


def test_there_and_back(board: Board, bound: None, published: publish.MemoryPublisher) -> None:
    scene = board.scene
    asker, person = scene.writer, scene.admin
    task = _capture(board, asker, person)
    signals.wait()
    # there: the task waits for the person, who is told at once and finds it under "Waiting for me"
    assert board.rows(RECORD, task) == [("needs_decision", "assigned", "user", person.id)]
    told = _notes(board, person, "task.attention")
    assert [(row["task_id"], row["ref"]) for row in told] == [(task, "needs_decision:assigned:1")]
    assert _notes(board, asker, "task.attention") == []
    assert _mine(board, person) == [task]
    assert _mine(board, asker) == []
    assert _summary(board, person)["needs_decision_mine"] == 1
    assert _summary(board, asker)["needs_decision_mine"] == 0
    assert _summary(board, asker)["open_waiting"] == 1
    frames = [item for item in published.items() if item.frame == "notification"]
    assert [str(item.audience.id) for item in frames] == [person.id]
    # back: the person answers on the task's whiteboard; the asker hears of it, the person does not hear of itself
    published.clear()
    answer = _reply(board, person, task)
    signals.wait()
    assert [(row["task_id"], row["ref"]) for row in _notes(board, asker, rules.TASK_REPLY)] == [(task, answer)]
    assert _notes(board, person, rules.TASK_REPLY) == []
    frames = [item for item in published.items() if item.frame == "notification"]
    assert [(str(item.audience.id), item.data["ref"]) for item in frames] == [(asker.id, answer)]
    # a follow-up question of the asker reaches the person
    question = _reply(board, asker, task)
    signals.wait()
    assert [row["ref"] for row in _notes(board, person, rules.TASK_REPLY)] == [question]
    # the person completes the task: the asker is told, the task waits for nobody any more
    done = person.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    signals.wait()
    assert {row["ref"] for row in _notes(board, asker, rules.TASK_REPLY)} == {answer, rules.COMPLETED_REF}
    assert [row["ref"] for row in _notes(board, person, rules.TASK_REPLY)] == [question]
    assert board.rows(RECORD, task) == [("done", "closed", None, None)]
    assert _mine(board, person) == []
    # a repeated close signal notifies nobody twice
    signals.on_task_state("task.state", {"task_id": task, "state": "closed"})
    signals.wait()
    assert len(_notes(board, asker, rules.TASK_REPLY)) == 2


def test_a_reassignment_tells_the_new_person(board: Board, bound: None) -> None:
    scene = board.scene
    task = _capture(board, scene.writer, None)
    signals.wait()
    # captured for nobody: nobody started an agent on it (HOT-53, "Not started")
    assert board.rows(RECORD, task) == [("done", "unstarted", None, None)]
    path = f"/v1/tasks/{task}/fields"
    assert scene.writer.browser.put(path, json={"assignee_id": scene.reader.id}).status_code == 200
    assert scene.writer.browser.put(path, json={"assignee_id": scene.admin.id}).status_code == 200
    signals.wait()
    assert board.rows(RECORD, task) == [("needs_decision", "assigned", "user", scene.admin.id)]
    # the record's occasions: done/unstarted (1), assigned to the reader (2), assigned to the admin (3)
    assert [row["ref"] for row in _notes(board, scene.reader, "task.attention")] == ["needs_decision:assigned:2"]
    assert [row["ref"] for row in _notes(board, scene.admin, "task.attention")] == ["needs_decision:assigned:3"]
    # in progress (taken up by hand) or back to the owner, it waits for nobody
    assert scene.writer.browser.put(path, json={"status": "inProgress"}).status_code == 200
    assert board.rows(RECORD, task) == [("done", "unstarted", None, None)]
    assert scene.writer.browser.put(path, json={"status": "todo", "assignee_id": scene.writer.id}).status_code == 200
    assert board.rows(RECORD, task) == [("done", "unstarted", None, None)]
    # a task the owner keeps for itself tells nobody and answers nobody
    _reply(board, scene.writer, task)
    signals.wait()
    assert _notes(board, scene.admin, rules.TASK_REPLY) == []


def test_a_started_task_no_longer_waits_for_the_person(board: Board, bound: None) -> None:
    scene = board.scene
    task = _capture(board, scene.writer, scene.admin)
    event = scene.wg_event(scene.admin, "prompt", task=task, scope_id=scene.wg, wg=scene.wg)
    started = scene.admin.browser.post(f"/v1/tasks/{task}/prompts", json={"event": event})
    assert started.status_code == 200, started.text
    category, reason, _kind, _ref = board.rows(RECORD, task)[0]
    assert (category, reason) != ("needs_decision", "assigned")


def test_who_hears_of_a_reply(board: Board, bound: None) -> None:
    scene = board.scene
    task = _capture(board, scene.writer, scene.admin)
    # an entry sent with notify reaches every reader as `whiteboard.entry`: no second `task.reply`
    loud = _reply(board, scene.admin, task, notify=True)
    signals.wait()
    assert [row["kind"] for row in _notes(board, scene.writer) if row["ref"] == loud] == ["whiteboard.entry"]
    # an entry on an unassigned task or on the workgroup board answers nobody
    plain = _capture(board, scene.admin, None)
    refs = [_reply(board, scene.admin, plain)]
    refs.append(ref_of(board.posted(scene.admin, board.entry(scene.admin), notify=[False])[0]))
    # a party that no longer reads the workgroup hears nothing
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", (scene.wg, scene.writer.id)
        )
    refs.append(_reply(board, scene.admin, task))
    signals.wait()
    counted = "SELECT count(*) FROM hub.notification WHERE kind = %s AND ref = ANY(%s)"
    assert board.rows(counted, rules.TASK_REPLY, refs) == [(0,)]


def test_the_close_of_a_task_without_a_close_transition_notifies_nobody(board: Board, bound: None) -> None:
    scene = board.scene
    task = _capture(board, scene.writer, scene.admin)
    with scene.world.hub.pool.connection() as connection:
        assert rules.closed_rule(connection, UUID(task)) == []
        assert rules.closed_rule(connection, UUID(new_id())) == []
        # closed by the hub itself (no acting user): both parties hear of it
        closed = rules._reply(connection, UUID(task), None, scene.world.hub.clock(), rules.COMPLETED_REF)
        assert sorted(str(item.recipient_id) for item in closed) == sorted([scene.writer.id, scene.admin.id])
