"""U-HUB-tasks (completion, HOT-53 stage 2): a main session books its own task as done with `task.complete`
(`agent_hub.tasks.completion.agent_done`) - at the end of its turn, only while nothing is open; an open pull
request keeps the task open (attention `done/pull_*`, or `needs_decision/merge` once only a person's merge is missing)
until the system books it (`pulls_done`); a subagent may not book it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention import jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import steps
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.operations.support import Ops, open_step
from tests.platform.hub.operations.test_step_wake import delivered
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import item
from tests.platform.hub.resting_sessions import unreported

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


WAKES = (("blocked", "wake_pending"), ("blocked", "wake_unknown"))
"""The records of a task whose agent the hub is waking for the end of a step (ADR-4685); which of the two depends on
whether the session's device is online."""


def _reports_again(ops: Ops, session: str, ended: str) -> str:
    """The woken turn: the device reports that it delivered the wake for the `ended` operation, which alone ends the
    wait for it (`agent_hub.attention.store`, ADR-4685), and the session works again, reports its task done and ends
    the turn; the report's operation."""
    ops.hub.clock.advance(1)
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(ended)))
    assert _closes(ops, ops.scene.sessions[session][0]) == []  # the report of the turn before books nothing now
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"
    again, _answer = ops.decide(session, COMPLETE)
    ops.finish(again)
    _end_turn(ops, session)
    return again


def test_an_operation_that_still_runs_holds_the_booking_and_its_end_wakes_the_agent(ops: Ops) -> None:
    """ADR-4581: the turn ends while another operation of the session is `executing`, so the task works on and is not
    booked. ADR-4685: the end of that operation wakes the resting main session, and the task is not booked during that
    wait; the report of the turn before does not answer the woken turn, whose own report books the task."""
    task, session = ops.session()
    other, _answer = ops.decide(session)
    ops.step(other, "executing")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "working"
    assert _closes(ops, task) == []
    ops.finish(other)
    assert _task(ops, task)[0] == "idle"
    assert _attention(ops, task)[:2] in WAKES
    assert _closes(ops, task) == []
    again = _reports_again(ops, session, other)
    assert _task(ops, task) == ("closed", "completed", "agent")
    assert [(row[0], row[1], row[3]["operation"]) for row in _closes(ops, task)] == [("main_agent", session, again)]


def test_the_expiry_of_the_last_running_operation_wakes_the_agent_as_its_end_does(ops: Ops) -> None:
    """The same through the job `operations.expire`: an `accepted` operation its device never starts holds the booking
    for the 30 minutes until it expires; the job tells the task that end as any other (`jobs._expire`, ADR-4685), so
    the task waits for its woken agent and is booked by the report of that turn."""
    task, session = ops.session()
    waiting, _answer = ops.decide(session)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "pending"  # nothing carries it out yet: a wait, no work (KONZEPT E-106)
    ops.hub.clock.advance(30 * 60 - 1)
    assert operation_jobs.expire(ops.hub.app.state.hub) == 0
    assert _task(ops, task)[0] == "pending"
    ops.hub.clock.advance(1)
    assert operation_jobs.expire(ops.hub.app.state.hub) == 1
    assert ops.state(waiting) == "expired"
    assert _task(ops, task)[0] == "idle"
    assert _attention(ops, task)[:2] in WAKES
    assert _closes(ops, task) == []
    _reports_again(ops, session, waiting)
    assert _task(ops, task) == ("closed", "completed", "agent")
    assert [row[3]["reason"] for row in _closes(ops, task)] == ["agent_done"]


def test_the_end_of_an_operation_that_wakes_nobody_books_the_task(ops: Ops) -> None:
    """An operation whose end gives the session nothing to do (`steps.QUIET`, here `workvm.release`) holds the booking
    while it runs like any other, and its end wakes nobody: the task rests then, and the report of the ended turn books
    it at that end (`refresh_task`, `agent_done`)."""
    task, session = ops.session()
    other, _answer = ops.decide(session)
    ops.desk.execute("UPDATE hub.operation SET type = 'workvm.release' WHERE id = %s", other)
    ops.step(other, "executing")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "working"
    assert _closes(ops, task) == []
    ops.finish(other)
    assert _task(ops, task) == ("closed", "completed", "agent")
    assert [(row[0], row[1], row[3]["operation"]) for row in _closes(ops, task)] == [("main_agent", session, done)]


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


def test_a_question_of_the_same_turn_does_not_keep_the_task_open(ops: Ops) -> None:
    task, session = ops.session()
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    ops.finish(ops.asked(session))
    _end_turn(ops, session)
    # ADR-2911: nothing waits for a person's answer, so the agent's report closes the task
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_an_old_question_does_not_keep_a_merged_task_open(ops: Ops) -> None:
    """ADR-2911: a question recorded before the hub refused them holds the booking of an ended pull request neither, on
    the outcome's arrival and for the job that applies the rule again (`completion.pulls_ended`)."""
    task, session = ops.session()
    _link(ops, session)
    ops.finish(ops.asked(session))
    _end_turn(ops, session)
    assert _attention(ops, task)[:2] == ("needs_decision", "question")
    ops.desk.execute("UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()")
    with ops.hub.pool.connection() as connection:
        assert completion.pulls_ended(connection, ops.hub.clock()) == [UUID(task)]
    ops.desk.execute("UPDATE hub.pr_link SET outcome = NULL, outcome_at = NULL, outcome_seen_at = NULL")
    assert _outcome(ops, session) == {"task_id": task, "state": "completed"}
    assert _task(ops, task) == ("closed", "completed", "system")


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


def test_an_open_step_of_before_holds_no_booking(ops: Ops) -> None:
    """ADR-2911 as amended by #3282: a step the session recorded for a person before the hub refused that is still
    open, and the report books the asking task all the same; the step itself stays in the person's list. The
    `person.request` of the step ended when it was recorded: its device reported the end at once
    (`agent_runner.operations.executors.request_person`), so the step is open as a task and no operation of the asking
    task runs for it (ADR-4581: only an operation that still runs holds the booking)."""
    task, session = ops.session()
    step = open_step(ops, session, ops.scene.admin.id)
    [(request,)] = ops.desk.rows("SELECT request_operation_id::text FROM hub.task WHERE id = %s", step)
    ops.finish(request)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task) == ("closed", "completed", "agent")
    assert _task(ops, step)[0] == "idle"
    listed = ops.scene.admin.browser.get("/v1/me/open-steps").json()["items"]
    assert [row["task"]["task_id"] for row in listed] == [step]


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


def _link_awaited(ops: Ops, session: str) -> str:
    """A pull request the session created whose link the runner has not registered yet."""
    created, _answer = ops.decide(session, "github.create_pull_request")
    ops.finish(created)
    return created


def _link_awaited_no_more(ops: Ops, created: str) -> None:
    ops.desk.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", created)


def test_the_recheck_books_a_report_once_its_wait_ended(ops: Ops) -> None:
    """Review of #404 (M2): what the report waits for ends later; the minute job books the task."""
    task, session = ops.session()
    created = _link_awaited(ops, session)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task)[0] == "idle"
    _link_awaited_no_more(ops, created)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def _suspend(ops: Ops, session: str) -> None:
    """The device suspends the resting session: no turn ends with it."""
    statuses = ops.outbox.statuses(ops.outbox.transition(ops.outbox.position() + 1, session, "suspended"))
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def test_a_late_booking_needs_the_proof_that_the_close_loses_nothing(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """ADR-4681 section 8: at the end of the turn the agent's own report is enough, later the device must have shown
    that git holds the session's files. Red before: the minute job booked it and the device removed them, and later the
    suspension of the resting session did, since every refresh of the task counted as the end of the turn."""
    task, session = ops.session()
    _end_turn(ops, session)
    ops.hub.clock.advance(1)
    assert ops.outbox.statuses(ops.outbox.transition(ops.outbox.position() + 1, session, "working"))[0][1] == "ok"
    created = _link_awaited(ops, session)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    _link_awaited_no_more(ops, created)
    ops.desk.execute("UPDATE hub.session SET rest_workspace = 'git_unsaved' WHERE id = %s", session)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    unreported(owner)  # the suspension brings no new report: the last one still holds
    ops.hub.clock.advance(1)
    _suspend(ops, session)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    ops.desk.execute("UPDATE hub.session SET rest_workspace = 'git' WHERE id = %s", session)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_the_end_of_the_reporting_turn_itself_asks_for_no_proof(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """ADR-4681 section 8: no checkpoint of that rest can exist yet, so the end transition of the reporting turn books
    the task without a report of its device."""
    unreported(owner)
    task, session = ops.session()
    _end_turn(ops, session)
    ops.hub.clock.advance(1)
    assert ops.outbox.statuses(ops.outbox.transition(ops.outbox.position() + 1, session, "working"))[0][1] == "ok"
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_an_operation_that_ends_after_the_turn_books_only_with_the_proof(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """ADR-4681 section 8: the end of an operation refreshes the task after the reporting turn ended. Red before: that
    refresh booked the task although git did not hold the session's files."""
    task, session = ops.session()
    _end_turn(ops, session)
    ops.hub.clock.advance(1)
    assert ops.outbox.statuses(ops.outbox.transition(ops.outbox.position() + 1, session, "working"))[0][1] == "ok"
    other, _answer = ops.decide(session)
    ops.desk.execute("UPDATE hub.operation SET type = 'workvm.release' WHERE id = %s", other)  # its end wakes nobody
    ops.step(other, "executing")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    unreported(owner)
    ops.desk.execute("UPDATE hub.session SET rest_workspace = 'git_unsaved' WHERE id = %s", session)
    ops.finish(other)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    ops.desk.execute("UPDATE hub.session SET rest_workspace = 'git' WHERE id = %s", session)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_an_operation_that_ends_behind_the_turn_in_one_push_books_only_with_the_proof(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """ADR-4681 section 8: a push derives the task once, after the end of the turn and the end of an operation behind it
    (`agent_hub.outbox.process`, rule 3b). That is not the end of the turn alone, which found the operation running."""
    task, session = ops.session()
    _end_turn(ops, session)
    ops.hub.clock.advance(1)
    assert ops.outbox.statuses(ops.outbox.transition(ops.outbox.position() + 1, session, "working"))[0][1] == "ok"
    other, _answer = ops.decide(session)
    ops.desk.execute("UPDATE hub.operation SET type = 'workvm.release' WHERE id = %s", other)  # its end wakes nobody
    ops.step(other, "executing")
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    unreported(owner)
    seq = ops.outbox.position() + 1
    result = ops.scene.wg_event(ops.device, "operation.result", ref=other)
    ended = {"operation_id": other, "state": "succeeded", "at": ops.outbox.now(-0.01)}
    statuses = ops.outbox.statuses(
        ops.outbox.event(seq, result),
        ops.outbox.transition(seq + 1, session, "idle"),
        item(seq + 2, "operation_transition", {**ended, "result_event_id": result["header"]["id"]}),
    )
    assert [status for _seq, status, _error in statuses] == ["ok"] * 3
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    ops.desk.execute(  # the device's report of this rest
        "UPDATE hub.session s SET rest_workspace = 'git', rest_terminal = false, rest_attaches = 0, rest_seq ="
        " (SELECT max(t.seq) FROM hub.session_transition t WHERE t.session_id = s.id) WHERE s.id = %s",
        session,
    )
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_a_report_waits_while_its_device_is_silent(ops: Ops) -> None:
    """ADR-4681 section 6: the agent's report shares the check of the hub's own rules (`completion.waits`). What still
    runs on a silent device is unknown, so the task is booked once the device is back. Red before: the minute job
    booked it."""
    task, session = ops.session()
    created = _link_awaited(ops, session)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    _link_awaited_no_more(ops, created)
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task)[0] == "idle"
    assert _closes(ops, task) == []
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    jobs.recheck(ops.hub.app.state.hub)
    assert _task(ops, task) == ("closed", "completed", "agent")


def test_the_recheck_leaves_a_task_that_changed_after_it_was_listed(ops: Ops) -> None:
    """`attention.recheck` lists the candidates in one transaction and books each in its own: a candidate that is no
    longer idle (a prompt started the next turn) or no longer there (deleted with its org) is left alone."""
    task, session = ops.session()
    created = _link_awaited(ops, session)
    done, _answer = ops.decide(session, COMPLETE)
    ops.finish(done)
    _end_turn(ops, session)
    _link_awaited_no_more(ops, created)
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
