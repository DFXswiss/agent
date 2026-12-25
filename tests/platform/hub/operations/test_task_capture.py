"""U-HUB-operations: `task.capture` (ADR-2778) - a session captures the task that repairs an ignored entry of a list of
its repository. The accepted registration captures an unassigned task of the task owner in the workgroup of the asking
task; while a task for the entry is open - also for a registration of the same moment, of another task or under
another epoch of the workgroup key - the answer names that task and nothing is captured. The hub refuses a registration
without its entry and a new entry beyond the bound of the asking task; the asking task never waits for such a task."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.tasks.requests import MAX_OPEN_REPAIRS
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops, tag
from tests.platform.hub.orgs.support import new_id

TYPE = "task.capture"
ENTRY = [{"epoch": 1, "tag": tag("run a")}]


def _body(ops: Ops, session: str, entry: list[Json] | None = None, **extra: Any) -> tuple[Json, str]:
    body, task = ops.request(session, TYPE), new_id()
    meta = ops.scene.wg_event(ops.device, "task.meta", task=task)
    body["task_capture"] = {"task_id": task, "entry": ENTRY if entry is None else entry, "meta_event": meta, **extra}
    return body, task


def _capture(ops: Ops, session: str, entry: list[Json] | None = None) -> tuple[Json, str, Json]:
    body, task = _body(ops, session, entry)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, task, dict(response.json())


def _child(ops: Ops, session: str) -> str:
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = ops.scene.sessions[session]
    return child


def _close(ops: Ops, task: str) -> None:
    done = ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text


def _exists(ops: Ops, task: str) -> bool:
    return bool(ops.desk.rows("SELECT 1 FROM hub.task WHERE id = %s", task))


def _rows(ops: Ops) -> list[tuple[Any, ...]]:
    found = ops.desk.rows("SELECT epoch, tag, task_id::text, asking_task_id::text FROM hub.repair_task ORDER BY epoch")
    return [tuple(row) for row in found]


@pytest.mark.parametrize("subagent", [False, True])
def test_a_session_captures_the_task_of_an_entry(ops: Ops, subagent: bool) -> None:
    """The task belongs to the owner of the asking task, in its workgroup, without an assignee; the audit names the
    session on behalf of the owner. A subagent may ask as well: nobody is asked or told."""
    asking, session = ops.session()
    if subagent:
        session = _child(ops, session)
    body, task, answer = _capture(ops, session)
    assert answer == {"state": "accepted", "request_task_id": task}
    owner = ops.scene.writer.id
    assert ops.desk.rows(
        "SELECT owner_id::text, wg_id::text, assignee_id, status, state, urgency, handling,"
        " request_operation_id::text FROM hub.task WHERE id = %s",
        task,
    ) == [(owner, ops.scene.wg, None, "todo", "idle", "normal", "todo", body["operation_id"])]
    assert ops.desk.rows(
        "SELECT actor_kind, actor_id::text, on_behalf_of::text, detail FROM hub.audit"
        " WHERE action = 'task.create' AND task_id = %s",
        task,
    ) == [
        (
            "subagent" if subagent else "main_agent",
            session,
            owner,
            {"origin": "device", "captured": True, "urgency": "normal", "assignee_id": None, "topic_id": None},
        )
    ]
    assert _rows(ops) == [(1, ENTRY[0]["tag"], task, asking)]


def test_while_its_task_is_open_a_second_request_answers_it(ops: Ops) -> None:
    """Also of another task of the workgroup; a repetition of either request answers the same."""
    first_task, first = ops.session()
    _other_task, second = ops.session()
    body, task, _answer = _capture(ops, first)
    again, other, answer = _capture(ops, second)
    assert answer == {"state": "accepted", "request_task_id": task}
    assert not _exists(ops, other)
    assert _rows(ops) == [(1, ENTRY[0]["tag"], task, first_task)]
    for sent in (body, again):
        assert ops.register(sent).json() == {"state": "accepted", "request_task_id": task, "replayed": True}
    assert _capture(ops, first, [{"epoch": 1, "tag": tag("run b")}])[2]["request_task_id"] != task


def test_two_requests_at_the_same_moment_capture_one_task(ops: Ops) -> None:
    """Both registrations wait for the audit lock, under which `capture` reads and takes the entry."""
    sent = [_body(ops, ops.session()[1]) for _ in range(2)]
    answers: list[Json] = []
    threads = [
        threading.Thread(target=lambda body=body: answers.append(dict(ops.register(body).json()))) for body, _ in sent
    ]
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 10
        while ops.desk.rows("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'") != [(2,)]:
            assert time.monotonic() < deadline, "the registrations never waited together"
            time.sleep(0.02)
    for thread in threads:
        thread.join(30)
    assert [answer["state"] for answer in answers] == ["accepted", "accepted"]
    (captured,) = {str(answer["request_task_id"]) for answer in answers}
    assert [_exists(ops, task) for _, task in sent].count(True) == 1
    assert captured in {task for _, task in sent}


def test_a_rotated_key_opens_no_second_task(ops: Ops) -> None:
    """A request names the entry under every epoch its device holds; the row of an epoch no request named before is
    added, so a device that holds the new epoch alone finds the task too."""
    asking, session = ops.session()
    task = _capture(ops, session)[1]
    second = {"epoch": 2, "tag": tag("run a under epoch 2")}
    assert _capture(ops, session, [second, *ENTRY])[2]["request_task_id"] == task
    assert _capture(ops, session, [second])[2]["request_task_id"] == task
    assert _rows(ops) == [(1, ENTRY[0]["tag"], task, asking), (2, second["tag"], task, asking)]


def test_a_closed_task_gives_way_to_a_new_one(ops: Ops) -> None:
    """The row is taken over and keeps the task before it in the history (E-66). A repetition of the request that was
    answered with the closed task names the entry's task of now, open or not."""
    _asking, session = ops.session()
    first = _capture(ops, session)[1]
    repeated = _capture(ops, session)[0]
    _close(ops, first)
    assert ops.register(repeated).json()["request_task_id"] == first
    _body_sent, second, answer = _capture(ops, session)
    assert answer == {"state": "accepted", "request_task_id": second}
    assert _exists(ops, second)
    assert ops.register(repeated).json()["request_task_id"] == second
    kept = ops.desk.rows("SELECT old_values->>'task_id' FROM hub.row_history WHERE table_name = 'repair_task'")
    assert kept == [(first,)]


def test_another_workgroup_with_the_same_tag_is_another_entry(ops: Ops) -> None:
    _asking, session = ops.session()
    elsewhere = ops.scene.draft.default_wg
    theirs = ops.scene.new_task(wg=elsewhere)
    ops.desk.execute(
        "INSERT INTO hub.repair_task (wg_id, epoch, tag, task_id, asking_task_id, taken_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        elsewhere,
        ENTRY[0]["tag"],
        theirs,
        theirs,
    )
    _sent, task, answer = _capture(ops, session)
    assert answer == {"state": "accepted", "request_task_id": task}


def test_the_bound_of_open_tasks_of_one_task(ops: Ops) -> None:
    """At the bound an entry whose task is open is still answered, a new one is denied; a closed task makes room."""
    asking, session = ops.session()
    task = _capture(ops, session)[1]
    for index in range(1, MAX_OPEN_REPAIRS):
        ops.desk.execute(
            "INSERT INTO hub.repair_task (wg_id, epoch, tag, task_id, asking_task_id, taken_at)"
            " VALUES (%s, 1, %s, %s, %s, now())",
            ops.scene.wg,
            tag(f"run {index}"),
            ops.scene.new_task(),
            asking,
        )
    assert _capture(ops, session)[2]["request_task_id"] == task
    body, refused, answer = _capture(ops, session, [{"epoch": 1, "tag": tag("one more")}])
    assert answer == {"state": "denied", "error_code": "limit_exceeded"}
    assert ops.state(str(body["operation_id"])) == "denied"
    assert not _exists(ops, refused)
    _close(ops, task)
    assert _capture(ops, session, [{"epoch": 1, "tag": tag("one more")}])[2]["state"] == "accepted"


def test_a_registration_without_its_entry_is_rejected(ops: Ops) -> None:
    _asking, session = ops.session()
    assert ops.decide(session, TYPE)[1] == {"state": "rejected", "error_code": "params_invalid"}
    twice = [*ENTRY, {"epoch": 1, "tag": tag("run b")}]
    _sent, task, answer = _capture(ops, session, twice)  # an epoch has one tag of an entry
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert not _exists(ops, task)


@pytest.mark.parametrize("change", [{"type": "task.set_title"}, {"local_check": "rejected", "error_code": "timeout"}])
def test_the_field_belongs_to_a_checked_request_alone(ops: Ops, change: Json) -> None:
    _asking, session = ops.session()
    body, task = _body(ops, session)
    response = ops.register(body | change, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/task_capture"]})
    assert not _exists(ops, task)


def test_a_meta_event_of_another_task_is_refused(ops: Ops) -> None:
    _asking, session = ops.session()
    body, _task = _body(ops, session, meta_event=ops.scene.wg_event(ops.device, "task.meta", task=new_id()))
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/task_capture/meta_event/header/task"]


def test_the_asking_task_is_booked_while_the_captured_one_is_open(ops: Ops) -> None:
    """Nobody's answer comes back from a repair task: the agent's `task.complete` books the asking task at the end of
    its turn, as if it had captured none."""
    asking, session = ops.session()
    task = _capture(ops, session)[1]
    done, _answer = ops.decide(session, "task.complete")
    ops.finish(done)
    ended = ops.outbox.transition(ops.outbox.position() + 1, session, "idle")
    assert all(status == "ok" for _seq, status, _error in ops.outbox.statuses(ended))
    states = dict(ops.desk.rows("SELECT id::text, state FROM hub.task WHERE id IN (%s, %s)", asking, task))
    assert states == {asking: "closed", task: "idle"}
