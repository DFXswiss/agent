"""U-HUB-watchers (ADR-906 section 9; work package WM-16a): who watches a task - by choice through `PUT` / `DELETE
/v1/tasks/{task}/watch`, added by another person through `POST /v1/tasks/{task}/watchers`, and from that moment as the
creator or an assignee -, the list `GET /v1/tasks/{task}/watchers`, `watching` of the per-reader object, the bound of
200 open watches, the rights of every route, and the switched-off state. Every answer is checked against its contract
by the test client."""

from __future__ import annotations

from typing import Any

from agent_hub.orgs import logs
from agent_hub.watchers import store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orders import both_orders
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import (
    access,
    audits,
    capture,
    execute,
    member,
    open_watches,
    put,
    tick,
    told,
    unwatch,
    watch,
    watchers,
)
from tests.platform.hub.whiteboards.support import Board

FREE = {"extensions": {"contract": False}}


def _reader(actor: Actor, task: str) -> dict[str, Any]:
    response = actor.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    # the part of the watchers: other areas add their own fields (`children`, ADR-906 section 2, WM-03)
    return {key: value for key, value in response.json()["reader"].items() if key in ("task_id", "watching")}


def test_a_person_watches_and_stops_watching(board: Board) -> None:
    """Watching is the caller's own choice: a watch is opened once, ended and never deleted (E-66), and opened again as
    a new row; each change is an audit row of the task, a repetition is none."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    assert open_watches(board, task) == [(writer.id, "creator")]
    tick(board)
    assert watch(reader, task) == {"task_id": task, "watching": True}
    assert watch(reader, task) == {"task_id": task, "watching": True}
    assert open_watches(board, task) == [(writer.id, "creator"), (reader.id, "manual")]
    assert audits(board, task, "task.watch") == [
        (writer.id, {"user_id": writer.id, "source": "creator"}),
        (reader.id, {"user_id": reader.id, "source": "manual"}),
    ]
    tick(board)
    assert unwatch(reader, task) == {"task_id": task, "watching": False}
    assert unwatch(reader, task) == {"task_id": task, "watching": False}
    assert open_watches(board, task) == [(writer.id, "creator")]
    assert audits(board, task, "task.unwatch") == [(reader.id, {"user_id": reader.id})]
    kept = board.rows(
        "SELECT ended_by::text, ended_at > since FROM hub.task_watcher WHERE task_id = %s AND user_id = %s",
        task,
        reader.id,
    )
    assert kept == [(reader.id, True)]
    tick(board)
    watch(reader, task)
    rows = board.rows(
        "SELECT ended_at IS NULL FROM hub.task_watcher WHERE task_id = %s AND user_id = %s ORDER BY since",
        task,
        reader.id,
    )
    assert rows == [(False,), (True,)]
    assert len(audits(board, task, "task.watch")) == 3


def test_watching_stands_in_the_per_reader_object(board: Board) -> None:
    """`watching` differs per caller, so it stands in `task_reader` beside the row, in both answers."""
    scene = board.scene
    first, second = capture(board, scene.writer), capture(board, scene.writer)
    watch(scene.reader, first)
    assert _reader(scene.reader, first) == {"task_id": first, "watching": True}
    assert _reader(scene.reader, second) == {"task_id": second, "watching": False}
    assert _reader(scene.writer, second) == {"task_id": second, "watching": True}
    assert _reader(scene.admin, first) == {"task_id": first, "watching": False}
    listed = scene.reader.browser.get(f"/v1/workgroups/{scene.wg}/tasks").json()
    assert "watching" not in listed["tasks"][0]
    assert {row["task_id"]: row["watching"] for row in listed["readers"]} == {first: True, second: False}
    unwatch(scene.reader, first)
    assert _reader(scene.reader, first)["watching"] is False


def test_the_list_is_newest_first_bounded_and_counted_by_the_hub(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    tick(board)
    watch(reader, task)
    tick(board)
    watch(admin, task)
    listed = watchers(reader, task)
    assert [(row["user_id"], row["source"]) for row in listed["watchers"]] == [
        (admin.id, "manual"),
        (reader.id, "manual"),
        (writer.id, "creator"),
    ]
    assert listed["next_before"] is None
    assert listed["total"] == 3
    assert listed["watchers"][0]["since"] > listed["watchers"][2]["since"]
    # paged with the cursor of the other lists; the count is the whole list's on every page
    page = watchers(reader, task, limit="1")
    assert [row["user_id"] for row in page["watchers"]] == [admin.id]
    assert page["total"] == 3
    rest = watchers(reader, task, limit="2", before=page["next_before"])
    assert [row["user_id"] for row in rest["watchers"]] == [reader.id, writer.id]
    assert (rest["next_before"], rest["total"]) == (None, 3)
    for limit in ("0", "201", "x"):
        refused = reader.browser.get(f"/v1/tasks/{task}/watchers", params={"limit": limit}, **FREE)
        assert refused.status_code == 400, limit
    assert reader.browser.get(f"/v1/tasks/{task}/watchers", params={"before": "x"}, **FREE).status_code == 400
    # a watcher who no longer reads the task is neither listed nor counted (invariant 2); the watch stays open and
    # counts again when the person reads the task again
    access(board, admin, revoked=True)
    listed = watchers(reader, task)
    assert ([row["user_id"] for row in listed["watchers"]], listed["total"]) == ([reader.id, writer.id], 2)
    assert (admin.id, "manual") in open_watches(board, task)
    access(board, admin, revoked=False)
    assert watchers(reader, task)["total"] == 3


def test_the_list_comes_in_both_orders(board: Board) -> None:
    """LISTS-VIEWS-TIMES: who watches longest first with `sort=oldest`, never a person who does not read the task."""
    scene = board.scene
    task = capture(board, scene.writer)
    for person in (scene.reader, scene.admin):
        tick(board)
        watch(person, task)
    listed = both_orders(scene.reader.browser, f"/v1/tasks/{task}/watchers", "watchers")
    assert [row["user_id"] for row in listed] == [scene.admin.id, scene.reader.id, scene.writer.id]
    assert watchers(scene.reader, task, limit="1", sort="oldest")["total"] == 3
    access(board, scene.admin, revoked=True)
    oldest = watchers(scene.reader, task, sort="oldest")
    assert [row["user_id"] for row in oldest["watchers"]] == [scene.writer.id, scene.reader.id]
    assert (oldest["total"], oldest["next_before"]) == (2, None)
    # the order is read after the right: a stranger learns nothing from a refused one
    refused = scene.stranger.browser.get(f"/v1/tasks/{task}/watchers", params={"sort": "name"}, **FREE)
    unknown = scene.stranger.browser.get(f"/v1/tasks/{new_id()}/watchers", params={"sort": "name"}, **FREE)
    assert (refused.status_code, refused.json()) == (unknown.status_code, unknown.json())


def test_another_person_is_added_by_whoever_writes_the_task(board: Board) -> None:
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    path = f"/v1/tasks/{task}/watchers"
    tick(board)
    added = writer.browser.post(path, json={"user_id": reader.id})
    assert added.status_code == 200, added.text
    assert added.json() == {"task_id": task, "user_id": reader.id, "watching": True}
    assert writer.browser.post(path, json={"user_id": reader.id}).status_code == 200
    assert open_watches(board, task) == [(writer.id, "creator"), (reader.id, "manual")]
    # the audit row names who added whom
    assert audits(board, task, "task.watch")[1:] == [(writer.id, {"user_id": reader.id, "source": "manual"})]
    # only a person who reads the task watches it: a member without access to the workgroup, a person of another
    # organization and an unknown ID are refused alike
    for person in (member(board).id, scene.stranger.id, new_id()):
        refused = writer.browser.post(path, json={"user_id": person})
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"] == {"pointers": ["/user_id"]}
    assert len(open_watches(board, task)) == 2
    for body in ({}, {"user_id": "bob"}, {"user_id": reader.id, "source": "rule"}):
        assert writer.browser.post(path, json=body, **FREE).status_code == 400


def test_the_creator_and_each_assignee_watch_from_that_moment(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer, reader)
    assert sorted(open_watches(board, task)) == sorted([(writer.id, "creator"), (reader.id, "assignee")])
    # the audit rows carry the actor of the act that made them watchers
    assert sorted(audits(board, task, "task.watch"), key=lambda row: row[1]["source"]) == [
        (writer.id, {"user_id": reader.id, "source": "assignee"}),
        (writer.id, {"user_id": writer.id, "source": "creator"}),
    ]
    put(board, writer, task, assignee_id=admin.id)
    assert (admin.id, "assignee") in open_watches(board, task)
    assert (reader.id, "assignee") in open_watches(board, task)  # a former assignee keeps watching
    # a task captured for oneself: the creator's watch alone
    own = capture(board, writer, writer)
    assert open_watches(board, own) == [(writer.id, "creator")]
    # a person assigned by a write that completes the task watches it too
    put(board, writer, own, status="completed", assignee_id=reader.id)
    assert (reader.id, "assignee") in open_watches(board, own)
    # a task of a bulk import (`task import`) is a task captured by a person like any other
    imported = capture(board, writer, admin, imported=True)
    assert sorted(open_watches(board, imported)) == sorted([(writer.id, "creator"), (admin.id, "assignee")])
    # an assignee who does not read the task's workgroup is no watcher (invariant 2)
    outside = member(board)
    put(board, writer, task, assignee_id=outside.id)
    assert outside.id not in {user for user, _source in open_watches(board, task)}


def test_a_persons_own_choice_holds_against_the_automatic_sources(board: Board) -> None:
    """A person who stopped watching is not added again by an assignment; watching again by choice lifts that."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer, reader)
    tick(board)
    unwatch(reader, task)
    put(board, writer, task, assignee_id=None)
    put(board, writer, task, assignee_id=reader.id)
    assert open_watches(board, task) == [(writer.id, "creator")]
    tick(board)
    watch(reader, task)
    assert (reader.id, "manual") in open_watches(board, task)
    # the creator, too, may stop watching their own task
    tick(board)
    unwatch(writer, task)
    assert open_watches(board, task) == [(reader.id, "manual")]


def test_a_task_has_at_most_200_open_watches(board: Board) -> None:
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    now = scene.world.hub.clock()
    for _ in range(store.OPEN_MAX - 1):
        execute(
            board,
            "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source)"
            " VALUES (%s, %s, %s, %s, %s, 'manual')",
            new_id(),
            task,
            scene.org,
            new_id(),
            now,
        )
    refused = reader.browser.put(f"/v1/tasks/{task}/watch", json={})
    assert refused.status_code == 413, refused.text
    assert refused.json()["error"] == "quota_exceeded"
    assert refused.json()["detail"] == {"quota": {"scope": "task", "limit": 200, "used": 200}}
    # an automatic watch beyond the bound is left out, and the act that caused it succeeds
    put(board, writer, task, status="inProgress", assignee_id=reader.id)
    assert reader.id not in {user for user, _source in open_watches(board, task)}
    assert [kind for kind, _detail in told(board, reader, task)] == ["task.assigned"]
    # the list and its count hold the watchers who read the task: at most the bound
    assert watchers(reader, task)["total"] == 1
    # with room again the person watches
    execute(board, "UPDATE hub.task_watcher SET ended_at = since, ended_by = user_id WHERE task_id = %s", task)
    assert watch(reader, task)["watching"] is True


def test_nothing_tells_of_a_task_the_caller_cannot_read(board: Board) -> None:
    """Every route answers a person who cannot read the task like an unknown task (invariant 2); a reader without
    `task:write` is refused on the two write routes."""
    scene = board.scene
    task = capture(board, scene.writer)
    body = {"event_id": new_id(), "user_ids": [scene.reader.id]}
    for person in (scene.stranger, member(board)):
        browser = person.browser
        for missing in (task, new_id(), "nope"):
            answers = [
                browser.put(f"/v1/tasks/{missing}/watch", json={}, **FREE),
                browser.delete(f"/v1/tasks/{missing}/watch", **FREE),
                browser.get(f"/v1/tasks/{missing}/watchers", **FREE),
                browser.post(f"/v1/tasks/{missing}/watchers", json={"user_id": scene.reader.id}, **FREE),
                browser.post(f"/v1/tasks/{missing}/mentions", json=body, **FREE),
            ]
            assert [answer.status_code for answer in answers] == [404] * 5, missing
            assert {answer.json()["error"] for answer in answers} == {"not_found"}
    reader = scene.reader.browser
    assert reader.post(f"/v1/tasks/{task}/watchers", json={"user_id": scene.admin.id}).status_code == 403
    assert reader.post(f"/v1/tasks/{task}/mentions", json=body).status_code == 403
    assert reader.put(f"/v1/tasks/{task}/watch", json={"x": 1}, **FREE).status_code == 400
    assert open_watches(board, task) == [(scene.writer.id, "creator")]


def test_a_support_person_reads_the_task_and_does_not_watch_it(board: Board) -> None:
    """Watching is for the members of the workgroup: nothing of work management is released to support (invariant
    16)."""
    for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS):
        cache.clear()
    scene = board.scene
    person = scene.world.user()
    Roots(scene.world.hub).support(person)
    release(Desk(scene), scene.admin, "write", [person])
    task = capture(board, scene.writer)
    assert person.browser.get(f"/v1/tasks/{task}").status_code == 200
    assert person.browser.put(f"/v1/tasks/{task}/watch", json={}).status_code == 403
    assert person.browser.delete(f"/v1/tasks/{task}/watch").status_code == 403
    # the person is no watcher another person could add, and nobody a mention reaches
    added = scene.writer.browser.post(f"/v1/tasks/{task}/watchers", json={"user_id": person.id})
    assert added.status_code == 400
    assert open_watches(board, task) == [(scene.writer.id, "creator")]


@switched_off
def test_switched_off_no_route_exists_and_nobody_watches(board: Board) -> None:
    """Off: the five routes do not exist, no watcher row is written for anybody, the answers carry no reader object -
    and rows stored while the feature was on stay as they are (invariant 10)."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer, reader)
    put(board, writer, task, urgency="high", assignee_id=scene.admin.id)
    assert open_watches(board, task) == []
    body = {"event_id": new_id(), "user_ids": [reader.id]}
    audited = board.rows("SELECT count(*) FROM hub.audit")
    answers = [
        writer.browser.put(f"/v1/tasks/{task}/watch", json={}, **FREE),
        writer.browser.delete(f"/v1/tasks/{task}/watch", **FREE),
        writer.browser.get(f"/v1/tasks/{task}/watchers", **FREE),
        writer.browser.post(f"/v1/tasks/{task}/watchers", json={"user_id": reader.id}, **FREE),
        writer.browser.post(f"/v1/tasks/{task}/mentions", json=body, **FREE),
    ]
    assert [(answer.status_code, answer.json()["error"]) for answer in answers] == [(404, "not_found")] * 5
    # byte for byte the answer of a path the hub never had, with the same method and body, and no audit row
    unknown = [
        writer.browser.put(f"/v1/tasks/{task}/nope", json={}, **FREE),
        writer.browser.delete(f"/v1/tasks/{task}/nope", **FREE),
        writer.browser.get(f"/v1/tasks/{task}/nope", **FREE),
        writer.browser.post(f"/v1/tasks/{task}/nope", json={"user_id": reader.id}, **FREE),
        writer.browser.post(f"/v1/tasks/{task}/nope", json=body, **FREE),
    ]
    assert [(a.status_code, a.content, a.headers.get("content-type")) for a in answers] == [
        (a.status_code, a.content, a.headers.get("content-type")) for a in unknown
    ]
    assert board.rows("SELECT count(*) FROM hub.audit") == audited
    assert "reader" not in writer.browser.get(f"/v1/tasks/{task}").json()
    # a watch stored while the feature was on is kept, and nothing reads it
    execute(
        board,
        "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source)"
        " VALUES (%s, %s, %s, %s, %s, 'manual')",
        new_id(),
        task,
        scene.org,
        reader.id,
        scene.world.hub.clock(),
    )
    put(board, writer, task, urgency="low")
    assert open_watches(board, task) == [(reader.id, "manual")]
    assert told(board, reader) == []
