"""U-HUB-starts (reads and pins): `GET /v1/orgs/{org}/session-starts` - the whole start tree of an organization in one
request (three levels below a main session), each task's attention record as a task list delivers it, its group and
the figures per creator, the creator of each task (a person, an agent, an orchestrator session only where the caller
reads it), the window of the tasks (open, closed within a day, pinned), their order (pinned
first, then the newest activity), the limits and the view of one task - and the caller's pin, `PUT` / `DELETE
/v1/tasks/{task}/pin`, stored centrally with its audit rows. The rights: a workgroup the caller cannot read never shows
up, neither as a task nor as a session nor in a count (03-api.md section 4.6, ADR-715). Every answer is checked
against its contract by the test client."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.attention.derive import WORK_STATES
from agent_hub.attention.read import DONE_WINDOW
from agent_hub.crypto.encoding import b64u_encode, canonical, format_time
from agent_hub.sessions import starts as read
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.mainagents.support import NOT_CONTRACT, hidden_workgroup
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.starts.support import (
    FABLE,
    OPUS,
    REFUSED_LIMITS,
    agent,
    captured,
    meta,
    pin,
    refused_cursors,
    session,
    starts,
    task,
    tree,
    unpin,
)

MODELS = [
    {"model": OPUS, "model_label": "Claude Opus 5.5", "count": 3},
    {"model": FABLE, "model_label": "Claude Fable 5.2", "count": 2},
    {"model": None, "model_label": None, "count": 1},
]
"""The totals of the two tests that count the same sessions: each model with its name in the hub's catalog."""


def _ids(body: dict[str, object], key: str = "tasks") -> list[str]:
    rows = body[key]
    assert isinstance(rows, list)
    if key == "tasks":
        return [row["task"]["task_id"] for row in rows]
    return [row["session_id"] for row in rows]


def test_the_whole_tree_comes_in_one_request(situation: Situation) -> None:
    scene, hub = situation.scene, situation.hub
    created, main = situation.started()  # a task the writer created through the browser API: a signed task.meta
    situation.desk.execute("UPDATE hub.session SET model_id = %s WHERE id = %s", FABLE, main)
    hub.clock.advance(1)
    first = session(situation, created, parent=main)
    hub.clock.advance(1)
    second = session(situation, created, parent=main, model=None)
    hub.clock.advance(1)
    grandchild = session(situation, created, parent=first, model=FABLE)
    hub.clock.advance(1)
    great = session(situation, created, parent=grandchild)
    body = tree(situation, scene.reader)
    assert body["generated_at"] == format_time(hub.clock())
    assert _ids(body) == [created]
    item = body["tasks"][0]
    assert item["task"]["task_id"] == created
    assert item["task"]["org_id"] == situation.desk.org
    assert item["pinned_at"] is None
    assert item["creator"] == {"kind": "user", "id": scene.writer.id, "session": None}
    assert body["more"] == 0
    assert body["sessions_cut"] is False
    nodes = {row["session_id"]: row for row in body["sessions"]}
    assert _ids(body, "sessions") == [main, first, second, grandchild, great]  # oldest first
    assert nodes[main]["parent_session_id"] is None
    assert nodes[main]["model_id"] == FABLE
    assert nodes[first]["parent_session_id"] == main
    assert nodes[first]["model_id"] == OPUS
    assert nodes[second]["parent_session_id"] == main
    assert nodes[second]["model_id"] is None
    assert nodes[grandchild]["parent_session_id"] == first
    assert nodes[great]["parent_session_id"] == grandchild  # three levels below the main session
    assert all(
        set(row) == {"session_id", "task_id", "parent_session_id", "model_id", "model_label", "created_at"}
        for row in nodes.values()
    )


def test_a_workgroup_the_caller_cannot_read_never_shows_up(situation: Situation) -> None:
    scene = situation.scene
    reader, writer = scene.reader, scene.writer
    hidden = hidden_workgroup(situation)
    secret = task(situation, wg=hidden)
    secret_main = session(situation, secret, wg=hidden, model=FABLE)
    session(situation, secret, parent=secret_main, wg=hidden)
    # the orchestrator runs in the hidden workgroup and created a task the reader may read
    orchestrator = agent(situation, writer.id, secret_main)
    visible = task(situation)
    main = session(situation, visible)
    meta(situation, visible, orchestrator, kind="agent")  # as the hub stores an agent's own event
    seen = tree(situation, reader)
    assert _ids(seen) == [visible]
    assert _ids(seen, "sessions") == [main]
    assert seen["more"] == 0  # the hidden task is not counted either
    # the creator is named as the agent, without the session the reader cannot read: no ID, no model
    assert seen["tasks"][0]["creator"] == {"kind": "agent", "id": orchestrator, "session": None}
    full = tree(situation, writer)
    assert set(_ids(full)) == {visible, secret}
    creator = next(row for row in full["tasks"] if row["task"]["task_id"] == visible)["creator"]
    assert creator["kind"] == "agent"
    assert creator["session"]["session_id"] == secret_main
    assert creator["session"]["task_id"] == secret
    assert creator["session"]["model_id"] == FABLE
    assert len(full["sessions"]) == 3
    # the view of the hidden task is refused like an unknown one
    assert starts(reader, situation.desk.org, {"task": secret}).status_code == 404
    assert starts(reader, situation.desk.org, {"task": new_id()}).status_code == 404
    assert tree(situation, writer, task=secret)["tasks"][0]["task"]["task_id"] == secret
    # a stranger of the org and an unknown org alike
    assert starts(scene.stranger, situation.desk.org).status_code == 404
    assert starts(reader, new_id()).status_code == 404


def test_every_task_carries_its_attention_record_as_in_a_task_list(situation: Situation) -> None:
    """The record of each listed task comes in the same read, in the form of the rows of a task list (the same
    serializer), null without a record; a task of a workgroup the caller cannot read is not listed, so neither is its
    record (03-api.md section 4.6, ADR-715 addendum of 2026-12-23)."""
    scene = situation.scene
    reader, writer = scene.reader, scene.writer
    working, _main = situation.working()
    situation.hub.clock.advance(1)
    bare = task(situation)  # a task without a record
    session(situation, bare)
    hidden = hidden_workgroup(situation)
    secret = task(situation, wg=hidden)
    session(situation, secret, wg=hidden)
    situation.insert_record(secret, hidden, writer.id, ("working", "working"), situation.hub.clock())
    body = tree(situation, reader)
    records = {row["task"]["task_id"]: row["task"]["attention"] for row in body["tasks"]}
    assert set(records) == {working, bare}
    assert records[bare] is None
    assert records[working] is not None
    assert records[working]["task_id"] == working
    assert records[working]["work_state"] == "working"
    # exactly what the task list of the workgroup delivers for the same task
    listed = reader.browser.get(f"/v1/workgroups/{situation.desk.wg}/tasks")
    assert listed.status_code == 200, listed.text
    in_list = {row["task_id"]: row["attention"] for row in listed.json()["tasks"]}
    assert records[working] == in_list[working]
    # the task of the hidden workgroup is listed with its record only for a caller who reads that workgroup
    assert secret not in json.dumps(body)
    full = {row["task"]["task_id"]: row["task"]["attention"] for row in tree(situation, writer)["tasks"]}
    assert full[secret]["task_id"] == secret
    assert full[secret]["work_state"] == "working"
    # the view of one task carries its record as well
    assert tree(situation, reader, task=working)["tasks"][0]["task"]["attention"] == records[working]


def test_the_hub_counts_each_creators_tasks_and_groups(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """Per creator the distinct listed tasks - one task with two main sessions (a continuation) counts once - and its
    tasks per group, from the records' `work_state`; `groups` null while a task of the creator has no record; a task of
    a workgroup the caller cannot read counts for nobody; a cut read counts nothing (ADR-715 addendum of 2026-12-23)."""
    scene = situation.scene
    reader, writer = scene.reader, scene.writer
    now = situation.hub.clock()
    # the reader's tasks: one running task with two main sessions, one finished, one with a result (No agent)
    running = task(situation, at=now - timedelta(minutes=3))
    session(situation, running, at=now - timedelta(minutes=3))
    session(situation, running, at=now - timedelta(minutes=2))  # a second main session of the same task
    finished = task(situation, at=now - timedelta(minutes=2))
    session(situation, finished)
    result = task(situation, at=now - timedelta(minutes=1))
    session(situation, result)
    for created in (running, finished, result):
        meta(situation, created, reader.id)
    wg = situation.desk.wg
    situation.insert_record(running, wg, writer.id, ("working", "working"), now)
    situation.insert_record(finished, wg, writer.id, ("done", "closed"), now)
    situation.insert_record(result, wg, writer.id, ("done", "idle"), now)
    # the writer's task without a record, and one in a workgroup the reader cannot read
    bare = task(situation, at=now - timedelta(minutes=4))
    session(situation, bare)
    meta(situation, bare, writer.id)
    hidden = hidden_workgroup(situation)
    secret = task(situation, wg=hidden)
    session(situation, secret, wg=hidden)
    meta(situation, secret, reader.id, scope=hidden)
    situation.insert_record(secret, hidden, writer.id, ("working", "working"), now)
    body = tree(situation, reader)
    groups = {row["task"]["task_id"]: row["group"] for row in body["tasks"]}
    assert groups == {running: "running", finished: "finished", result: "noagent", bare: None}
    # the sessions stay as they are: both main sessions of the running task are in the tree
    assert [row["task_id"] for row in body["sessions"]].count(running) == 2
    figures = {"waiting": 0, "running": 1, "noagent": 1, "finished": 1}
    unknown = {"creator": {"kind": "user", "id": writer.id, "session": None}, "tasks": 1}
    assert body["creators"] == [
        {
            "creator": {"kind": "user", "id": reader.id, "session": None},
            "tasks": 3,
            "groups": figures,
            "state_groups": {**figures, "pending": 0, "unknown": 0},
        },
        {**unknown, "groups": None, "state_groups": None},
    ]
    # the task goes on by itself: a client of before keeps its four groups, a newer one is told that it is no rest
    situation.desk.execute(
        "UPDATE hub.task_attention SET category = 'pending', reason = 'checks' WHERE task_id = %s", result
    )
    waiting = tree(situation, reader)
    named = {row["task"]["task_id"]: (row["group"], row["state_group"]) for row in waiting["tasks"]}
    assert named[result] == ("noagent", "pending")
    assert waiting["creators"][0]["groups"] == figures
    assert waiting["creators"][0]["state_groups"] == {**figures, "noagent": 0, "pending": 1, "unknown": 0}
    # the writer reads the hidden workgroup: the secret task counts for the reader as its creator there
    counted = {item["creator"]["id"]: item for item in tree(situation, writer)["creators"]}
    assert counted[reader.id]["tasks"] == 4
    assert counted[reader.id]["groups"]["running"] == 2
    # a cut read counts nothing, by tasks and by sessions alike
    monkeypatch.setattr(read, "TASKS_MAX", 2)
    assert tree(situation, reader)["creators"] is None
    monkeypatch.setattr(read, "TASKS_MAX", 200)
    monkeypatch.setattr(read, "SESSIONS_MAX", 2)
    assert tree(situation, reader)["creators"] is None


def test_every_task_state_has_its_group() -> None:
    assert set(read.GROUP_OF_STATE) == set(WORK_STATES)
    # the exact group of every state: a state in the wrong group fails here
    assert read.GROUP_OF_STATE == {
        "merge": "waiting",
        "waiting": "waiting",
        "working": "running",
        # a client of before ADR-4759 knows these four groups only, and a waiting task does not run
        "pending": "noagent",
        "unknown": "noagent",
        "noagent": "noagent",
        "done": "finished",
    }
    assert read.GROUPS == ("waiting", "running", "noagent", "finished")
    for state, group in read.GROUP_OF_STATE.items():
        assert read.group_of({"work_state": state}) == group
        own = state if state in ("pending", "unknown") else group
        assert read.state_group_of({"work_state": state}) == own
        assert own in read.STATE_GROUPS
    assert read.state_group_of(None) is None
    assert read.group_of(None) is None
    assert read.group_of({"work_state": None}) is None
    assert read.group_of({"work_state": "later"}) is None
    assert read.creator_key(None) == "unknown"


def test_the_creator_is_the_first_author_of_a_task_meta(situation: Situation) -> None:
    scene = situation.scene
    writer, reader = scene.writer, scene.reader
    unbound = agent(situation, writer.id)
    by_agent = task(situation)
    session(situation, by_agent)
    meta(situation, by_agent, scene.device.id, kind="device")  # a device's event names no creator
    meta(situation, by_agent, unbound, kind="agent")  # an agent's own event (`author_kind` agent)
    meta(situation, by_agent, writer.id)  # a later author does not change the creator
    situation.hub.clock.advance(1)
    # the first task.meta of another workgroup's scope (its own `scope_seq` count, here lower) decides nothing
    elsewhere = hidden_workgroup(situation)
    scoped = task(situation)
    session(situation, scoped)
    for _ in range(3):
        meta(situation, by_agent, writer.id)  # more events in the task's own scope
    meta(situation, scoped, writer.id)
    meta(situation, scoped, reader.id, scope=elsewhere)
    situation.hub.clock.advance(1)
    unknown = task(situation)
    session(situation, unknown)  # no task.meta at all
    situation.hub.clock.advance(1)
    by_person = task(situation)
    session(situation, by_person)
    meta(situation, by_person, reader.id)
    situation.hub.clock.advance(1)
    # an orchestrator bound to a main session the reader reads: that session is the creator
    host = task(situation)
    host_main = session(situation, host, model=FABLE)
    orchestrated = task(situation)
    session(situation, orchestrated)
    # one agent account per person
    meta(situation, orchestrated, agent(situation, scene.admin.id, host_main), kind="agent")
    body = tree(situation, reader)
    creators = {row["task"]["task_id"]: row["creator"] for row in body["tasks"]}
    assert creators[by_agent] == {"kind": "agent", "id": unbound, "session": None}
    assert creators[by_person] == {"kind": "user", "id": reader.id, "session": None}
    assert creators[scoped] == {"kind": "user", "id": writer.id, "session": None}
    assert (
        situation.desk.rows(
            "SELECT min(scope_seq) FROM hub.event WHERE task_id = %s AND scope_id = %s", scoped, elsewhere
        )[0][0]
        < situation.desk.rows(
            "SELECT min(scope_seq) FROM hub.event WHERE task_id = %s AND scope_id <> %s", scoped, elsewhere
        )[0][0]
    )
    assert creators[unknown] is None
    assert creators[host] is None
    session_of = creators[orchestrated]["session"]
    assert session_of == {
        "session_id": host_main,
        "task_id": host,
        "parent_session_id": None,
        "model_id": FABLE,
        "model_label": "Claude Fable 5.2",
        "created_at": body["sessions"][_ids(body, "sessions").index(host_main)]["created_at"],
    }


def test_a_task_a_session_captured_was_created_by_that_session(situation: Situation) -> None:
    scene = situation.scene
    writer, reader = scene.writer, scene.reader
    # a main session asked a person with `person.request`: the captured task's task.meta is the device's
    asker_task = task(situation)
    asker = session(situation, asker_task, model=FABLE)
    situation.hub.clock.advance(1)
    asked = task(situation)
    asked_main = session(situation, asked)
    meta(situation, asked, scene.device.id, kind="device")
    meta(situation, asked, reader.id)  # a later edit of the title does not make its author the creator
    captured(situation, asked, asker)
    body = tree(situation, reader)
    creators = {row["task"]["task_id"]: row["creator"] for row in body["tasks"]}
    # the person the session acted for (the task's owner) and the asking session, which the reader reads
    assert creators[asked]["kind"] == "user"
    assert creators[asked]["id"] == writer.id
    assert creators[asked]["session"]["session_id"] == asker
    assert creators[asked]["session"]["model_id"] == FABLE
    assert asked_main in _ids(body, "sessions")
    # an asking session in a workgroup the reader cannot read is not named: no ID, no model
    hidden = hidden_workgroup(situation)
    secret = task(situation, wg=hidden)
    secret_main = session(situation, secret, wg=hidden)
    situation.hub.clock.advance(1)
    other = task(situation)
    session(situation, other)
    captured(situation, other, secret_main)
    seen = {row["task"]["task_id"]: row["creator"] for row in tree(situation, reader)["tasks"]}
    assert seen[other] == {"kind": "user", "id": writer.id, "session": None}
    assert secret not in seen
    full = {row["task"]["task_id"]: row["creator"] for row in tree(situation, writer)["tasks"]}
    assert full[other]["session"]["session_id"] == secret_main


def test_the_window_and_the_order_of_the_tasks(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = situation.scene.reader
    now = situation.hub.clock()
    old = task(situation, at=now - timedelta(days=3))  # open: listed however old
    session(situation, old, at=now - timedelta(days=3))
    recent = task(situation, state="closed", at=now - timedelta(days=2), closed=now - timedelta(hours=23))
    session(situation, recent)
    gone = task(situation, state="closed", at=now - timedelta(days=2), closed=now - timedelta(hours=25))
    session(situation, gone)
    captured = task(situation)  # no session: not part of the tree
    newest = task(situation, at=now - timedelta(minutes=1))
    session(situation, newest)
    assert _ids(tree(situation, reader)) == [newest, recent, old]
    # a pin brings any task of the caller to the top, also one closed long ago; the newest pin first
    assert pin(reader, gone).status_code == 200
    situation.hub.clock.advance(5)
    assert pin(reader, old).status_code == 200
    assert _ids(tree(situation, reader)) == [old, gone, newest, recent]
    # another person's pins change nothing for the caller
    assert pin(situation.scene.writer, recent).status_code == 200
    body = tree(situation, reader)
    assert _ids(body) == [old, gone, newest, recent]
    assert [row["pinned_at"] is not None for row in body["tasks"]] == [True, True, False, False]
    # the limit keeps the first tasks of the order and counts the others
    monkeypatch.setattr(read, "TASKS_MAX", 2)
    cut = tree(situation, reader)
    assert _ids(cut) == [old, gone]
    assert cut["more"] == 2
    assert {row["task_id"] for row in cut["sessions"]} == {old, gone}
    # the view of one task: whatever its state and age, without a session it is not part of the tree
    assert _ids(tree(situation, reader, task=gone)) == [gone]
    assert starts(reader, situation.desk.org, {"task": captured}).status_code == 404
    malformed = starts(reader, situation.desk.org, {"task": "not-a-task"}, extensions=NOT_CONTRACT)
    assert malformed.status_code == 400
    assert malformed.json()["detail"] == {"pointers": ["/task"]}


def test_the_sessions_are_cut_at_their_limit(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    now = situation.hub.clock()
    # the older task's sessions are the newest ones, the newer task's the oldest: the cut follows the tasks' order
    later = task(situation, at=now - timedelta(minutes=5))
    later_main = session(situation, later, at=now - timedelta(minutes=1))
    session(situation, later, parent=later_main, at=now - timedelta(seconds=30))
    first = task(situation, at=now)
    first_main = session(situation, first, at=now - timedelta(minutes=9))
    children = [session(situation, first, parent=first_main, at=now - timedelta(minutes=8 - n)) for n in range(2)]
    monkeypatch.setattr(read, "SESSIONS_MAX", 2)
    body = tree(situation, situation.scene.reader)
    assert _ids(body) == [first, later]
    assert _ids(body, "sessions") == [first_main, children[0]]
    assert body["sessions_cut"] is True
    # the figures of the head are the database's over every session of the listed tasks, also the cut ones (owner rule
    # 2026-12-10: the client counts nothing)
    assert body["totals"]["sessions"] == 5
    assert sum(item["count"] for item in body["totals"]["models"]) == 5
    monkeypatch.setattr(read, "SESSIONS_MAX", 4)
    whole = tree(situation, situation.scene.reader)
    # oldest first over both tasks
    assert _ids(whole, "sessions") == [first_main, children[0], children[1], later_main]
    assert whole["sessions_cut"] is True
    monkeypatch.setattr(read, "SESSIONS_MAX", 5)
    assert tree(situation, situation.scene.reader)["sessions_cut"] is False


def test_the_totals_name_every_model_most_used_first(situation: Situation) -> None:
    """The head's figures by model (owner rule 2026-12-10: the hub counts them): most used first, on a tie by model, a
    session without a known model as `null` (ordered as the empty name)."""
    now = situation.hub.clock()
    created = task(situation, at=now)
    main = session(situation, created, model=FABLE, at=now - timedelta(minutes=9))
    for minutes, model in ((8, OPUS), (7, OPUS), (6, None), (5, FABLE), (4, OPUS)):
        session(situation, created, parent=main, model=model, at=now - timedelta(minutes=minutes))
    assert tree(situation, situation.scene.reader)["totals"] == {
        "sessions": 6,
        "models": MODELS,
    }


class _Counted:
    """A connection that counts its statements (`execute`) and hands everything else on."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def test_the_totals_are_the_same_uncut_and_cut_and_an_uncut_read_asks_once_less(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uncut, the hub counts the head's figures from the sessions it took; cut, the database counts them over every
    session of the listed tasks: the same figures in the same order, a session without a model included, and the uncut
    read runs one statement less (no time is measured)."""
    now = situation.hub.clock()
    created = task(situation, at=now)
    main = session(situation, created, model=FABLE, at=now - timedelta(minutes=9))
    for minutes, model in ((8, OPUS), (7, None), (6, FABLE), (5, OPUS), (4, OPUS)):
        session(situation, created, parent=main, model=model, at=now - timedelta(minutes=minutes))
    original = read.starts
    statements: list[int] = []

    def counted(connection: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        wrapped = _Counted(connection)
        body = original(cast(Any, wrapped), *args, **kwargs)
        statements.append(wrapped.statements)
        return body

    monkeypatch.setattr(read, "starts", counted)
    monkeypatch.setattr(read, "SESSIONS_MAX", 6)  # every session taken: uncut
    uncut = tree(situation, situation.scene.reader)
    monkeypatch.setattr(read, "SESSIONS_MAX", 5)  # one left out: cut
    cut = tree(situation, situation.scene.reader)
    assert (uncut["sessions_cut"], cut["sessions_cut"]) == (False, True)
    expected = {
        "sessions": 6,
        "models": MODELS,
    }
    assert uncut["totals"] == expected
    assert cut["totals"] == expected
    # the sessions in the same order (the IDs as text sort like the UUIDs), the cut one left out
    assert _ids(cut, "sessions") == _ids(uncut, "sessions")[:5]
    assert statements[1] - statements[0] == 1


def _audit(situation: Situation, created: str) -> list[tuple[str, str]]:
    rows = situation.desk.rows(
        "SELECT action, actor_id::text FROM hub.audit WHERE task_id = %s AND action IN ('task.pin', 'task.unpin')"
        " ORDER BY seq",
        created,
    )
    return [(str(action), str(actor)) for action, actor in rows]


def test_a_pin_is_stored_centrally_and_audited(situation: Situation) -> None:
    scene, hub = situation.scene, situation.hub
    reader = scene.reader
    created = task(situation)
    session(situation, created)
    first = pin(reader, created)
    assert first.status_code == 200, first.text
    pinned_at = first.json()["pinned_at"]
    assert first.json() == {"task_id": created, "pinned_at": pinned_at}
    hub.clock.advance(10)
    again = pin(reader, created)  # a repeat keeps the time and writes no row
    assert again.json() == {"task_id": created, "pinned_at": pinned_at}
    assert situation.desk.rows(
        "SELECT org_id::text FROM hub.task_pin WHERE user_id = %s AND task_id = %s", reader.id, created
    ) == [(situation.desk.org,)]
    assert tree(situation, reader)["tasks"][0]["pinned_at"] == pinned_at
    assert _audit(situation, created) == [("task.pin", reader.id)]
    hub.clock.advance(10)
    removed = unpin(reader, created)
    assert removed.status_code == 200
    assert removed.json() == {"task_id": created, "pinned_at": None}
    hub.clock.advance(10)
    assert unpin(reader, created).json() == {"task_id": created, "pinned_at": None}  # no open pin: nothing changes
    assert _audit(situation, created) == [("task.pin", reader.id), ("task.unpin", reader.id)]
    assert tree(situation, reader)["tasks"][0]["pinned_at"] is None
    # the hub does not delete (E-66): the unpin ended the row, it is still there with the time of the first unpin
    ended = situation.desk.rows(
        "SELECT pinned_at, unpinned_at FROM hub.task_pin WHERE user_id = %s AND task_id = %s", reader.id, created
    )
    assert len(ended) == 1
    assert ended[0][1] is not None
    assert ended[0][1] > ended[0][0]
    # a new pin is a new row; the ended one stays as it is
    hub.clock.advance(10)
    renewed = pin(reader, created).json()["pinned_at"]
    assert renewed != pinned_at
    assert tree(situation, reader)["tasks"][0]["pinned_at"] == renewed
    assert situation.desk.rows(
        "SELECT count(*), count(unpinned_at) FROM hub.task_pin WHERE user_id = %s AND task_id = %s", reader.id, created
    ) == [(2, 1)]
    # a task the caller cannot read is unknown to it, for a pin and for its removal
    hidden = task(situation, wg=hidden_workgroup(situation))
    assert pin(reader, hidden).status_code == 404
    assert unpin(reader, hidden).status_code == 404
    assert pin(reader, new_id()).status_code == 404
    assert pin(scene.stranger, created).status_code == 404
    # a deleted task neither deletes its pins nor is blocked by them (no foreign key); they are never listed again
    situation.desk.execute("DELETE FROM hub.session WHERE task_id = %s", created)
    situation.desk.execute("DELETE FROM hub.task WHERE id = %s", created)
    assert situation.desk.rows("SELECT count(*) FROM hub.task_pin WHERE task_id = %s", created) == [(2,)]
    assert all(entry["task"]["task_id"] != created for entry in tree(situation, reader)["tasks"])


def test_the_read_sees_one_snapshot(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    created, _main = situation.started()
    original = read.starts
    seen: list[tuple[str, int]] = []

    def gone_meanwhile(connection: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        # a task leaves the window after the read began (here: another connection closes it three days ago); the
        # read's statements still see the state of its snapshot, so the list and its count (`more`) agree
        with situation.hub.pool.connection() as other:
            other.execute(
                "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s",
                (situation.hub.clock() - timedelta(days=3), created),
            )
        isolation = connection.execute("SHOW transaction_isolation").fetchone()[0]
        body = original(connection, *args, **kwargs)
        seen.append((isolation, body["more"]))
        return body

    monkeypatch.setattr(read, "starts", gone_meanwhile)
    body = tree(situation, situation.scene.reader)
    assert seen == [("repeatable read", 0)]
    assert _ids(body) == [created]


def test_the_limits_of_the_contract() -> None:
    assert read.TASKS_MAX == 200
    assert read.SESSIONS_MAX == 5000
    assert read.COUNT_MAX == 1001
    assert timedelta(hours=24) == DONE_WINDOW  # the window of the situation view, reused


def test_the_pages_of_the_tree_are_the_one_read(situation: Situation) -> None:
    """Pages in the order of the whole list over pinned tasks, open ones and those closed within the window; `more`
    counts the tasks after the page, `total` is the same on every page, and the sessions are those of its tasks."""
    reader = situation.scene.reader
    now = situation.hub.clock()
    made = [task(situation, at=now - timedelta(minutes=n)) for n in range(5)]
    made.append(task(situation, state="closed", at=now - timedelta(minutes=9), closed=now - timedelta(hours=1)))
    long_ago = task(situation, state="closed", at=now - timedelta(days=9), closed=now - timedelta(days=9))
    mains = {created: session(situation, created) for created in [*made, long_ago]}
    for pinned in (made[3], long_ago):
        situation.hub.clock.advance(1)
        assert pin(reader, pinned).status_code == 200
    whole = tree(situation, reader)
    order = [long_ago, made[3], made[0], made[1], made[2], made[4], made[5]]
    assert _ids(whole) == order
    assert (whole["more"], whole["total"], whole["next_before"]) == (0, 7, None)
    assert whole["creators"] is not None
    seen: list[str] = []
    before: dict[str, str] = {}
    for left in (6, 5, 4, 3, 2, 1, 0):  # one task a page: a cursor after a pin, after the last pin and without one
        page = tree(situation, reader, limit="1", **before)
        assert (len(page["tasks"]), page["more"], page["total"]) == (1, left, 7)
        assert _ids(page, "sessions") == [mains[_ids(page)[0]]]
        assert page["totals"]["sessions"] == 1
        assert page["creators"] is None  # the page does not hold the whole list
        assert (page["next_before"] is None) == (left == 0)
        seen += _ids(page)
        before = {"before": page["next_before"]}
    assert seen == order
    first = tree(situation, reader, limit="3")
    second = tree(situation, reader, limit="4", before=first["next_before"])
    assert _ids(first) + _ids(second) == order
    assert second["next_before"] is None


def test_the_counts_end_at_their_bound(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """`total` and `more` end at `COUNT_MAX`, which means that many or more; below it they are exact, the list itself is
    the same, and only a page that holds the whole list counts per creator."""
    reader = situation.scene.reader
    now = situation.hub.clock()
    made = [task(situation, at=now - timedelta(minutes=n)) for n in range(5)]
    for created in made:
        session(situation, created)
    monkeypatch.setattr(read, "COUNT_MAX", 3)
    seen: list[str] = []
    before: dict[str, str] = {}
    for more in (3, 3, 2, 1, 0):  # 4, 3, 2, 1 and no task after the page
        page = tree(situation, reader, limit="1", **before)
        assert (page["more"], page["total"], page["creators"]) == (more, 3, None)
        assert (page["next_before"] is None) == (more == 0)
        seen += _ids(page)
        before = {"before": page["next_before"]}
    assert seen == made
    whole = tree(situation, reader)
    assert (_ids(whole), whole["more"], whole["total"]) == (made, 0, 3)
    assert sum(entry["tasks"] for entry in whole["creators"]) == 5


def test_the_pages_merge_the_workgroups_of_the_caller(situation: Situation) -> None:
    """The open tasks of all workgroups in one order, however they are spread over them: one workgroup holds most of the
    newest tasks, tasks of both share a time (the ID decides), and a page of every size walks the same list."""
    writer, hidden = situation.scene.writer, hidden_workgroup(situation)
    now = situation.hub.clock()
    placed: list[tuple[int, str]] = []
    for minutes, wg in ((0, None), (1, None), (2, None), (3, hidden), (3, None), (4, None), (5, hidden), (6, None)):
        created = task(situation, wg=wg, at=now - timedelta(minutes=minutes))
        session(situation, created, wg=wg)
        placed.append((minutes, created))
    placed.sort(key=lambda item: (-item[0], item[1]), reverse=True)
    order = [created for _, created in placed]
    assert _ids(tree(situation, writer)) == order
    for size in range(1, len(order) + 1):
        seen: list[str] = []
        before: dict[str, str] = {}
        while len(seen) < len(order):
            page = tree(situation, writer, limit=str(size), **before)
            seen += _ids(page)
            assert (page["more"], page["total"]) == (len(order) - len(seen), len(order))
            before = {"before": page["next_before"]}
        assert seen == order


def test_a_page_after_the_last_task_is_empty_and_keeps_the_total(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The figures of an empty page come from the list's own statement: it runs as many statements as a full one."""
    original = read.starts
    statements: list[int] = []

    def counted(connection: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        wrapped = _Counted(connection)
        body = original(cast(Any, wrapped), *args, **kwargs)
        statements.append(wrapped.statements)
        return body

    monkeypatch.setattr(read, "starts", counted)
    reader = situation.scene.reader
    now = situation.hub.clock()
    made = [task(situation, at=now - timedelta(minutes=n)) for n in range(2)]
    for created in made:
        session(situation, created)
    first = tree(situation, reader, limit="1")
    # the task after the page is closed long before the window meanwhile
    situation.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", now - timedelta(days=3), made[1]
    )
    page = tree(situation, reader, before=first["next_before"])
    assert (page["tasks"], page["sessions"], page["more"], page["total"]) == ([], [], 0, 1)
    assert statements[1] == statements[0]
    assert page["next_before"] is None
    empty = tree(situation, situation.scene.admin)
    assert empty["total"] == len(empty["tasks"])


def test_a_place_has_one_cursor(situation: Situation) -> None:
    """A cursor that names a place the hub could write, in another spelling than the hub's, is refused: the same fields
    in another order, with spaces, with a field named twice, and the ID without its dashes."""
    created = task(situation)
    place = {"at": 1, "id": created, "pin": None}
    text = canonical(place).decode()
    written = b64u_encode(text.encode())
    assert read.encode_place(read.decode_place(written)) == written
    spellings = [
        json.dumps(dict(reversed(place.items())), separators=(",", ":")),
        json.dumps(place),
        text.replace('"at":1', '"at":0,"at":1'),
        text.replace(created, created.replace("-", "")),
    ]
    for spelling in spellings:
        assert spelling != text
        refused = starts(situation.scene.reader, situation.desk.org, {"before": b64u_encode(spelling.encode())})
        assert refused.status_code == 400, spelling
        assert refused.json()["detail"] == {"pointers": ["/before"]}, spelling


def test_the_pages_refuse_what_the_hub_did_not_write(situation: Situation) -> None:
    reader, org = situation.scene.reader, situation.desk.org
    now = situation.hub.clock()
    created = task(situation, at=now)
    session(situation, created)
    good = read.encode_place((now, now, UUID(created)))
    assert read.decode_place(good) == (now, now, UUID(created))
    place = {"at": 1, "id": created, "pin": None}
    wrong: list[dict[str, Any]] = [
        {"at": 1, "id": created},
        {**place, "at": True},
        {**place, "at": "1"},
        {**place, "pin": "1"},
        {**place, "id": 1},
        {**place, "id": "no"},
    ]
    beyond = json.dumps({**place, "at": 10**30}, separators=(",", ":")).encode()  # no time of the calendar
    cursors = ["AAAA", "A", b64u_encode(beyond), *(b64u_encode(canonical(item)) for item in wrong)]
    for cursor in cursors:
        refused = starts(reader, org, {"before": cursor})
        assert refused.status_code == 400, cursor
        assert refused.json()["detail"] == {"pointers": ["/before"]}
    too_long = starts(reader, org, {"before": "A" * 1000}, extensions=NOT_CONTRACT)
    assert too_long.status_code == 400
    # a place has no meaning beside the view of one task
    beside = starts(reader, org, {"before": good, "task": created})
    assert beside.status_code == 400
    assert beside.json()["detail"] == {"pointers": ["/before"]}
    for name, values in (("limit", REFUSED_LIMITS), ("before", refused_cursors(place))):
        for value in values:
            refused = starts(reader, org, {name: value}, extensions=NOT_CONTRACT)
            assert refused.status_code == 400, (name, value[:20], len(value))
            assert refused.json()["detail"] == {"pointers": [f"/{name}"]}, (name, value[:20], len(value))
