"""U-HUB-tasks (completion, HOT-53 stage 2): a main session books its own task as done with `task.complete`
(`agent_hub.tasks.completion.agent_done`) - at the end of its turn, only while nothing is open; an open pull
request keeps the task open (attention `done/pull_*`, or `needs_decision/merge` once only a person's merge is missing)
until the system books it (`pulls_done`); a subagent may not book it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.attention import jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

COMPLETE = "task.complete"


def _end_turn(ops: Ops, session: str) -> None:
    """The device reports the end of the turn: the main session is idle (through the outbox)."""
    seq = ops.outbox.position() + 1
    statuses = ops.outbox.statuses(ops.outbox.transition(seq, session, "idle"))
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def _task(ops: Ops, task: str) -> tuple[Any, ...]:
    return tuple(ops.desk.rows("SELECT state, status, completed_by FROM hub.task WHERE id = %s", task)[0])


def _attention(ops: Ops, task: str) -> tuple[Any, ...]:
    return tuple(ops.desk.rows("SELECT category, reason, since FROM hub.task_attention WHERE task_id = %s", task)[0])


def _closes(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT actor_kind, actor_id::text, on_behalf_of::text, detail FROM hub.audit"
            " WHERE action = 'task.close' AND task_id = %s ORDER BY seq",
            task,
        )
    ]


def _link(ops: Ops, session: str) -> None:
    response = ops.fleet.client(ops.device).post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG}
    )
    assert response.status_code == 200, response.text


def _outcome(ops: Ops, session: str, outcome: str = "merged", reviews: dict[str, str] | None = None) -> dict[str, Any]:
    ops.hub.clock.advance(1)
    at = format_time(ops.hub.clock())
    found: dict[str, Any] = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": outcome, "at": at}
    if reviews is not None:
        found["reviews"] = reviews
    body = {"items": [found]}
    response = ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json=body)
    assert response.status_code == 200, response.text
    return dict(response.json()["items"][0]["task"])


def test_the_agent_books_its_task_at_the_end_of_its_turn(ops: Ops) -> None:
    task, session = ops.session()
    operation, answer = ops.decide(session, COMPLETE)
    assert answer == {"state": "accepted"}
    # never in the middle of the turn: closing would stop the session that still writes its answer
    assert _task(ops, task)[0] == "working"
    ops.finish(operation)
    ops.hub.clock.advance(5)
    _end_turn(ops, session)
    assert _task(ops, task) == ("closed", "completed", "agent")
    category, reason, since = _attention(ops, task)
    # "Finished today" counts it from its close
    assert (category, reason, since) == ("done", "closed", ops.hub.clock())
    assert _closes(ops, task) == [
        ("main_agent", session, None, {"by": "agent", "reason": "agent_done", "operation": operation})
    ]


def test_an_open_pull_request_keeps_the_task_open(ops: Ops) -> None:
    task, session = ops.session()
    _link(ops, session)
    operation, _answer = ops.decide(session, COMPLETE)
    ops.finish(operation)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    # the start page's "Pull request open": the hub keeps no row of this pull request, so it claims no merge
    assert _attention(ops, task)[:2] == ("done", "pull_unread")
    summary = ops.scene.writer.browser.get(f"/v1/orgs/{ops.scene.org}/attention/summary").json()
    counted = [summary[f"open_{name}"] for name in ("merge", "waiting", "pull", "result", "no_agent")]
    assert counted == [0, 0, 1, 0, 1]
    listed = ops.scene.writer.browser.get(f"/v1/orgs/{ops.scene.org}/attention?situation=pull").json()
    assert [entry["task"]["task_id"] for entry in listed["items"]] == [task]
    # merged: the system books it, with its own reason
    assert _outcome(ops, session) == {"task_id": task, "state": "completed"}
    assert _task(ops, task) == ("closed", "completed", "system")
    assert [row[3]["reason"] for row in _closes(ops, task)] == ["pulls_done"]


def test_an_open_merge_obligation_keeps_the_task_open_against_its_own_report(ops: Ops) -> None:
    """ADR-1153: a merge without Review 2 at the merged head leaves an obligation; the agent's `task.complete` books
    nothing while it is open, and the task is booked once Review 2 of the merged head is there."""
    task, session = ops.session()
    _link(ops, session)
    missing = {"review1": "ok", "review2": "missing"}
    assert _outcome(ops, session, reviews=missing) == {"task_id": task, "state": "open", "waiting": "obligation"}
    operation, _answer = ops.decide(session, COMPLETE)
    ops.finish(operation)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"  # its own report does not close it
    assert _closes(ops, task) == []
    assert _outcome(ops, session, reviews={"review1": "ok", "review2": "clean"}) == {
        "task_id": task,
        "state": "completed",
    }
    assert _task(ops, task) == ("closed", "completed", "system")


def test_a_merge_whose_review_facts_were_never_read_keeps_the_task_open_against_its_own_report(ops: Ops) -> None:
    """ADR-1153: the device reported the merge before it read its review facts (`unread`, the first round after its
    restart); the agent's `task.complete` books nothing until the read facts arrive."""
    task, session = ops.session()
    _link(ops, session)
    unread = {"review1": "unread", "review2": "unread"}
    assert _outcome(ops, session, reviews=unread) == {"task_id": task, "state": "open", "waiting": "reviews"}
    operation, _answer = ops.decide(session, COMPLETE)
    ops.finish(operation)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"  # its own report does not close it
    assert _closes(ops, task) == []
    assert _outcome(ops, session, reviews={"review1": "ok", "review2": "clean"})["state"] == "completed"


def test_a_question_of_the_same_turn_keeps_the_task_open(ops: Ops) -> None:
    task, session = ops.session()
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    question, _answer = ops.decide(session, "human.question")
    ops.finish(question)
    _end_turn(ops, session)
    # the question waits for its person: the agent's report does not close the task (the scene's session has no turn
    # history, so this holds without the attention record's rule 3 as well)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []


def test_a_turn_without_the_report_leaves_the_result_to_a_person(ops: Ops) -> None:
    task, session = ops.session()
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    assert _attention(ops, task)[:2] == ("done", "idle")
    summary = ops.scene.writer.browser.get(f"/v1/orgs/{ops.scene.org}/attention/summary").json()
    assert (summary["open_result"], summary["open_stuck"], summary["closed_since"]) == (1, 0, 0)


def test_a_subagent_may_not_book_the_task(ops: Ops) -> None:
    task, session = ops.session()
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = ops.scene.sessions[session]
    assert ops.decide(child, COMPLETE)[1] == {"state": "denied", "error_code": "rights_denied"}
    _end_turn(ops, session)
    assert _task(ops, task)[0] != "closed"


def test_a_prompt_written_during_the_turn_is_answered_first(ops: Ops) -> None:
    """Somebody writes while the agent works and the agent then reports done in the same turn: the prompt waits for
    delivery, so the report does not close the task (review of #404)."""
    task, session = ops.session()
    ops.hub.clock.advance(1)
    response = ops.desk.prompt(ops.scene.writer, task)
    assert response.status_code == 200, response.text
    operation, _answer = ops.decide(session, COMPLETE)
    ops.finish(operation)
    _end_turn(ops, session)
    assert _task(ops, task)[0] != "closed"
    assert _closes(ops, task) == []


def _person_request(ops: Ops, task: str, session: str, *, state: str) -> None:
    """A `person.request` of the session that captured a task for another person, in `state` (rows as the hub keeps
    them, `agent_hub.tasks.requests`)."""
    operation, _answer = ops.decide(session, "github.comment")
    ops.desk.execute("UPDATE hub.operation SET type = 'person.request' WHERE id = %s", operation)
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at,"
        " request_operation_id) SELECT %s, org_id, wg_id, owner_id, %s, now(), now(), now(),"
        " CASE WHEN %s = 'closed' THEN now() END, %s FROM hub.task WHERE id = %s",
        new_id(),
        state,
        state,
        operation,
        task,
    )


def test_an_open_person_request_keeps_the_task_open_until_that_task_is_closed(ops: Ops) -> None:
    task, session = ops.session()
    _person_request(ops, task, session, state="idle")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    other, second = ops.session()
    _person_request(ops, other, second, state="closed")
    finished, _answer = ops.decide(second, COMPLETE)
    ops.finish(finished)
    _end_turn(ops, second)
    # the person completed the captured task: its answers are in, the agent's report books the task
    assert _task(ops, other) == ("closed", "completed", "agent")


def test_a_late_pull_request_link_shows_the_open_pull_request(ops: Ops) -> None:
    task, session = ops.session()
    _end_turn(ops, session)
    assert _attention(ops, task)[:2] == ("done", "idle")
    # the runner posts the link in the background, after the end of the turn: the record follows at once
    _link(ops, session)
    assert _attention(ops, task)[:2] == ("done", "pull_unread")


def _turn(ops: Ops, session: str) -> None:
    """The next turn: the device delivers the waiting prompt (`working`) and the turn ends (`idle`)."""
    seq = ops.outbox.position() + 1
    statuses = ops.outbox.statuses(
        ops.outbox.transition(seq, session, "working"), ops.outbox.transition(seq + 1, session, "idle")
    )
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def test_a_report_of_an_earlier_turn_does_not_book_the_next_one(ops: Ops) -> None:
    """Review of #404 (B1): the report answered the turn before the prompt; after the turn that answers the prompt the
    task stays open until the agent reports again."""
    task, session = ops.session()
    ops.hub.clock.advance(1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    first, _answer = ops.decide(session, COMPLETE)
    ops.finish(first)
    _end_turn(ops, session)
    ops.hub.clock.advance(1)
    _turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    # reported again in a new turn: booked
    ops.hub.clock.advance(1)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"
    again, _answer = ops.decide(session, COMPLETE)
    ops.finish(again)
    _end_turn(ops, session)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_a_pull_request_whose_link_comes_late_keeps_the_task_open(ops: Ops) -> None:
    """Review of #404 (B2): the runner registers the link after the end of the turn; until it arrives the task does
    not close, and then it stays open with its pull request."""
    task, session = ops.session()
    created, _answer = ops.decide(session, "github.create_pull_request")
    ops.finish(created)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    ops.hub.clock.advance(1)
    _link(ops, session)
    assert _attention(ops, task)[:2] == ("done", "pull_unread")
    assert _task(ops, task)[0] == "idle"
    assert _outcome(ops, session) == {"task_id": task, "state": "completed"}


def test_the_recheck_books_a_report_once_the_captured_task_is_closed(ops: Ops) -> None:
    """Review of #404 (M2): the person completes the captured task later; the minute job books the asking task."""
    task, session = ops.session()
    _person_request(ops, task, session, state="idle")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE request_operation_id IN"
        " (SELECT id FROM hub.operation WHERE task_id = %s AND type = 'person.request')",
        task,
    )
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_the_recheck_leaves_a_task_that_changed_after_it_was_listed(ops: Ops) -> None:
    """`attention.recheck` lists the candidates in one transaction and books each in its own: a candidate that is no
    longer idle (a prompt started the next turn) or no longer there (deleted with its org) is left alone."""
    task, session = ops.session()
    _person_request(ops, task, session, state="idle")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE request_operation_id IN"
        " (SELECT id FROM hub.operation WHERE task_id = %s AND type = 'person.request')",
        task,
    )
    context = ops.hub.app.state.hub
    with context.pool.connection() as connection:
        with connection.transaction():
            assert UUID(task) in completion.pending_reports(connection)
        ops.desk.execute("UPDATE hub.task SET state = 'working' WHERE id = %s", task)
        with connection.transaction():
            assert completion.recheck_reports(connection, UUID(task), context.clock(), Effects()) is False
            assert completion.recheck_reports(connection, UUID(new_id()), context.clock(), Effects()) is False
    assert _task(ops, task)[0] == "working"
    assert _closes(ops, task) == []
