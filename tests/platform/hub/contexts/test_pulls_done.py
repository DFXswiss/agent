"""U-HUB-tasks (completion, HOT-53; the owner on 2026-12-16: "es sollte nicht notwendig sein dass du die tasks manuell
schliessen musst"): a task whose pull requests all ended closes by itself, also when no report arrives after its
agent went idle (the job `contexts.pulls_done`, `agent_hub.tasks.completion.pulls_ended`) and when the device that
opened a pull request does not report its merge (the watch's `merged`, `completion.settle_watched`; its `closed` is
left to the device, so a reopened pull request stays watched).

Red on the old state: the rule ran only when a device reported an outcome (`POST /v1/device/pr-outcomes`). A report
that came while the agent still worked - the merge notice wakes it - answered `agent`, and the task stayed open until
the device reported again, which a gone device never did; and the watch's read of a merged pull request was booked only
for a link no device reports (a `github.merge_base` row), so the pull request stayed "open" (`pr_open`).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import store as attention
from agent_hub.contexts import jobs
from agent_hub.db.pool import transaction
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_outcomes import MERGED_AT, answer, idle, task_row
from tests.platform.hub.contexts.test_pr_outcomes import item as outcome
from tests.platform.hub.contexts.test_pr_outcomes import report as outcomes
from tests.platform.hub.contexts.test_pr_watch import checkpoints_wg, item, report, watched
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

NONE = {"review1": "none", "review2": "none"}
"""The review facts of a base whose rule asks no A38 reviews (a repository outside the approval policy, ADR-1153)."""


def settle(checkpoints: Checkpoints, task: str, session: str) -> None:
    """The agent ended its turn: session and task idle and the task's attention record derived again, as the device's
    transition leaves them (`agent_hub.sessions.taskstate.refresh_task`)."""
    idle(checkpoints, task, session)
    hub = checkpoints.outbox.hub
    with transaction(hub.pool) as connection:
        attention.refresh(connection, UUID(task), hub.clock(), Effects())


def working(checkpoints: Checkpoints, task: str, session: str) -> None:
    """A prompt woke the agent again (as a merge notice does)."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    desk.execute("UPDATE hub.task SET state = 'working' WHERE id = %s", task)


def candidates(checkpoints: Checkpoints) -> list[UUID]:
    with transaction(checkpoints.outbox.hub.pool) as connection:
        return completion.pulls_ended(connection, checkpoints.outbox.hub.clock())


def closed_by_system(checkpoints: Checkpoints, task: str) -> bool:
    found = task_row(checkpoints, task)
    return (found["state"], found["status"], found.get("completed_by")) == ("closed", "completed", "system")


def test_the_last_pull_request_merged_while_the_agent_worked_closes_once_it_is_idle(
    checkpoints: Checkpoints, caplog: pytest.LogCaptureFixture
) -> None:
    """Case 2 of 2026-12-16: the device reported the merge of the task's last pull request while its agent worked (the
    merge notice woke it), so the rule waited for the agent - and no device reported again. The job books the task as
    soon as the agent is idle."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    job = jobs.JOBS[3]
    assert (job.name, job.interval_seconds, job.run) == ("contexts.pulls_done", 60.0, jobs.pulls_done)
    context = context_of(checkpoints)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert candidates(checkpoints) == []  # the agent still works
    assert jobs.pulls_done(context) == 0
    settle(checkpoints, task, session)
    assert task_row(checkpoints, task)["state"] == "idle"  # nothing else would ever close it
    assert candidates(checkpoints) == [UUID(task)]
    assert jobs.pulls_done(context) == 1
    assert closed_by_system(checkpoints, task)
    [close] = audit_rows(checkpoints.outbox.desk, "task.close")
    assert (close[0], close[3]["reason"], close[3]["pulls"], close[3]["tag"]) == ("hub", "pulls_done", 1, TAG)
    assert caplog.messages == ["contexts.pulls_done completed=1"]
    assert jobs.pulls_done(context) == 0  # closed once
    assert candidates(checkpoints) == []


def next_step(checkpoints: Checkpoints, task: str) -> str | None:
    """The stored next step of the hub (ADR-4783)."""
    [(found,)] = checkpoints.outbox.desk.rows("SELECT hub_next FROM hub.task_attention WHERE task_id = %s", task)
    return None if found is None else str(found)


def test_a_resting_task_the_hub_is_about_to_book_never_says_that_nothing_happens(checkpoints: Checkpoints) -> None:
    """ADR-4783: between the end of the agent's turn and the pass of the job the record says that the task goes on by
    itself; with a pull request that is still open it does not."""
    context = context_of(checkpoints)
    task, session = checkpoints.outbox.session()
    settle(checkpoints, task, session)
    assert next_step(checkpoints, task) == "nothing"  # no pull request: whether it counts as delivered is open
    working(checkpoints, task, session)
    assert device_link(checkpoints, session)[0] == 200
    settle(checkpoints, task, session)
    assert next_step(checkpoints, task) == "watches_pull"
    working(checkpoints, task, session)
    assert outcomes(checkpoints, outcome(session))[0] == 200
    settle(checkpoints, task, session)
    assert (next_step(checkpoints, task), candidates(checkpoints)) == ("continues", [UUID(task)])
    found = checkpoints.outbox.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    assert found == [("done", "idle")]  # its result is there: unlike a prompt that waits, a due close is no wait
    assert jobs.pulls_done(context) == 1
    assert next_step(checkpoints, task) is None


def test_a_task_that_only_waits_for_a_continuation_is_not_finished(checkpoints: Checkpoints) -> None:
    """ADR-4783: a wait that ends by itself stands in `blocked`, and the turn after it still belongs to the task, so
    the rule books the task only once the wait is over."""
    context = context_of(checkpoints)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    until = hub.clock() + timedelta(minutes=5)
    desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
    settle(checkpoints, task, session)
    found = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    assert [tuple(row) for row in found] == [("blocked", "model_retry")]
    assert candidates(checkpoints) == []
    assert jobs.pulls_done(context) == 0
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    desk.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE id = %s", session)
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context) == 1
    assert closed_by_system(checkpoints, task)


def test_a_task_whose_first_pull_request_merged_early_closes_after_the_second(checkpoints: Checkpoints) -> None:
    """Case 1 of 2026-12-16: the first pull request merged while the second was open (the task waits for it, idle for
    a day), then the second merged while the agent worked. The job books the task once the agent is idle, naming both
    pull requests and the last that ended."""
    context = context_of(checkpoints)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert device_link(checkpoints, session, tag=OTHER)[0] == 200
    settle(checkpoints, task, session)
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "pulls_open")]})
    assert candidates(checkpoints) == []  # the second is still open
    assert jobs.pulls_done(context) == 0
    working(checkpoints, task, session)
    later = "2026-12-16T18:45:42.000Z"
    assert outcomes(checkpoints, outcome(session, tag=OTHER, at=later)) == (
        200,
        {"items": [answer(OTHER, task, "open", "agent")]},
    )
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context) == 1
    assert closed_by_system(checkpoints, task)
    [close] = audit_rows(checkpoints.outbox.desk, "task.close")
    assert (close[3]["pulls"], close[3]["tag"], close[3]["at"]) == (2, OTHER, later)


def test_a_merge_its_device_does_not_report_is_booked_from_the_watch(checkpoints: Checkpoints) -> None:
    """The device that opened the pull request has not reported its merge (it reads only every 15 minutes, never while
    the agent works, not at all once it is gone): the watch's `merged` is booked at once - the pull request no longer
    counts as open - and the task waits for that device's review facts (ADR-1153); with them it closes. A pull request
    closed without a merge is not booked from the watch (Review 2 of #1428, defect 2): it stays watched, so a reopen is
    seen, and its device reports the close."""
    context = context_of(checkpoints)
    desk = checkpoints.outbox.desk
    checkpoints_wg[0] = str(desk.wg)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session, sealed=sealed(task, f"device:{session}"))[0] == 200
    settle(checkpoints, task, session)
    assert report(checkpoints, item("merged", tag=TAG))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1
    assert desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", TAG) == [("merged",)]
    assert [(row[0], row[3]) for row in audit_rows(desk, "pr.outcome")] == [("hub", {"epoch": 1, "outcome": "merged"})]
    assert task_row(checkpoints, task)["state"] == "idle"  # waits for the review facts
    assert candidates(checkpoints) == []  # the device's report brings them and applies the rule itself
    assert jobs.pulls_done(context) == 0
    merged = {**outcome(session), "reviews": NONE}
    status, body = outcomes(checkpoints, merged)
    assert (status, body["items"][0]["task"]) == (200, {"task_id": task, "state": "completed"})
    assert closed_by_system(checkpoints, task)
    # GitHub's time of the merge replaced the hub's time of the watch's read, without a second `pr.outcome`
    [close] = audit_rows(desk, "task.close")
    assert (close[3]["outcome"], close[3]["at"]) == ("merged", MERGED_AT)
    assert len(audit_rows(desk, "pr.outcome")) == 1
    # a pull request closed without a merge
    second, other = checkpoints.outbox.session()
    assert device_link(checkpoints, other, tag=OTHER, sealed=sealed(second, f"device:{other}", tag=OTHER))[0] == 200
    settle(checkpoints, second, other)
    assert report(checkpoints, item("closed", tag=OTHER))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 0
    assert desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", OTHER) == [(None,)]
    assert [entry["tag"] for entry in watched(checkpoints)["items"]] == [OTHER]  # still watched: a reopen is seen
    assert report(checkpoints, item("clean", tag=OTHER))[0] == 200
    assert task_row(checkpoints, second)["state"] == "idle"
    status, body = outcomes(checkpoints, outcome(other, "closed", tag=OTHER))  # its device reports the close
    assert (status, body["items"][0]["task"]) == (200, {"task_id": second, "state": "completed"})


def test_a_merge_booked_from_the_watch_fixes_no_obligation_before_its_device_reported_it(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #1428, defect 1: a merge the hub booked from the watch carries the hub's time of the read, which says
    nothing of when GitHub merged it. While it waits for its review facts it is no fix of the task's obligation
    (ADR-1153, `_FIX`), also when the watch read it after the Review 2 defect was seen; once its device reported it
    with GitHub's time after the defect and its facts, it is."""
    desk = checkpoints.outbox.desk
    context = context_of(checkpoints)
    checkpoints_wg[0] = str(desk.wg)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert device_link(checkpoints, session, tag=OTHER, sealed=sealed(task, f"device:{session}", tag=OTHER))[0] == 200
    defects = {**outcome(session), "reviews": {"review1": "ok", "review2": "defects"}}
    status, body = outcomes(checkpoints, defects)
    assert (status, body["items"][0]["obligation"]["state"]) == (200, "fix")
    assert report(checkpoints, item("merged", tag=OTHER))[0] == 200
    assert jobs.pr_watch_outcomes(context) == 1  # booked after the defect was seen, at the hub's time of the read
    status, body = outcomes(checkpoints, defects)
    assert (status, body["items"][0]["obligation"]["state"]) == (200, "fix")  # no fix yet
    assert desk.rows("SELECT kind FROM hub.merge_obligation_step WHERE kind IN ('fixed', 'met')") == []
    later = "2099-01-01T00:00:00.000Z"  # GitHub's time, after the defect was seen
    fixed = {**outcome(session, tag=OTHER, at=later), "reviews": {"review1": "ok", "review2": "clean"}}
    assert outcomes(checkpoints, fixed)[0] == 200
    status, body = outcomes(checkpoints, defects)
    assert (status, body["items"][0]["obligation"]["state"]) == (200, "met")


def test_what_keeps_a_task_out_of_the_reconciliation(checkpoints: Checkpoints) -> None:
    """A task is no candidate while its attention record is not the overview's "No agent", while a merge owes reviews
    (an open obligation, ADR-1153) or once a person reopened it after its last outcome; the job leaves them all."""
    context = context_of(checkpoints)
    # the record not derived since the agent went idle (a transition the hub has not taken yet)
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert outcomes(checkpoints, outcome(session, "closed"))[0] == 200
    idle(checkpoints, task, session)
    assert candidates(checkpoints) == []
    # booked, then reopened by a person: it stays open until a pull request ends again
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context) == 1
    reopened = checkpoints.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert reopened.status_code == 200, reopened.text
    settle(checkpoints, task, session)
    assert candidates(checkpoints) == []
    # a merge whose reviews were missing opens an obligation
    second, other = checkpoints.outbox.session()
    assert device_link(checkpoints, other, tag=OTHER)[0] == 200
    missing = {**outcome(other, tag=OTHER), "reviews": {"review1": "missing", "review2": "missing"}}
    status, body = outcomes(checkpoints, missing)
    assert (status, body["items"][0]["task"]["waiting"]) == (200, "obligation")
    settle(checkpoints, second, other)
    assert candidates(checkpoints) == []
    assert jobs.pulls_done(context) == 0
    found: dict[str, Any] = task_row(checkpoints, second)
    assert found["state"] == "idle"


def test_a_due_continuation_of_a_refused_turn_keeps_the_task_open(checkpoints: Checkpoints) -> None:
    """ADR-4686: the model provider refused the last turn and the platform continues it at a known time. The record is
    `blocked/model_retry`, one of the overview's "No agent", but neither the device's report of the last pull request
    nor the job books the task: that would stop the session before its next try. Once no try is due, the job books
    it."""
    context, desk = context_of(checkpoints), checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    due = checkpoints.outbox.hub.clock() + timedelta(minutes=10)
    desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    desk.execute("UPDATE hub.task SET state_reason = 'model_rate_limit' WHERE id = %s", task)
    settle(checkpoints, task, session)
    record = "SELECT category, reason FROM hub.task_attention WHERE task_id = %s"
    assert desk.rows(record, task) == [("blocked", "model_retry")]
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert desk.rows(record, task) == [("blocked", "model_retry")]
    assert candidates(checkpoints) == []
    assert jobs.pulls_done(context) == 0
    assert desk.rows("SELECT state FROM hub.session WHERE id = %s", session) == [("idle",)]
    desk.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE id = %s", session)
    desk.execute("UPDATE hub.task SET state_reason = NULL WHERE id = %s", task)
    settle(checkpoints, task, session)
    assert candidates(checkpoints) == [UUID(task)]
    assert jobs.pulls_done(context) == 1
    assert closed_by_system(checkpoints, task)


def test_a_task_whose_agent_is_being_woken_is_not_closed(checkpoints: Checkpoints) -> None:
    """KONZEPT E-106: a step of the task ended and the hub is waking its agent for it. The task rests, but it is not
    finished: the rule waits until the agent worked for that step, and closes it then."""
    context = context_of(checkpoints)
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert device_link(checkpoints, session)[0] == 200
    assert outcomes(checkpoints, outcome(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at)"
        " VALUES (%s, %s, 'operation.finished', NULL, %s, %s, 1, %s)",
        new_id(),
        session,
        new_id(),
        now + timedelta(seconds=1),  # after the session's last turn began
        now + timedelta(minutes=2),
    )
    settle(checkpoints, task, session)
    assert desk.rows("SELECT reason FROM hub.task_attention WHERE task_id = %s", task) == [("wake_pending",)]
    assert candidates(checkpoints) == []
    assert jobs.pulls_done(context) == 0
    desk.execute("UPDATE hub.session_ping SET delivered_at = %s, next_at = NULL WHERE session_id = %s", now, session)
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context) == 1
    assert closed_by_system(checkpoints, task)


DONE_TASKS = """
CREATE TEMP TABLE done_task AS SELECT gen_random_uuid() AS id FROM generate_series(1, 500);
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(person)s::uuid, 'idle', now(), now(), now() FROM done_task;
INSERT INTO hub.task_transition (task_id, seq, state, at)
SELECT id, k, (ARRAY['scheduling', 'starting', 'working', 'idle', 'idle'])[k], now()
  FROM done_task, generate_series(1, 5) k;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)
SELECT %(wg)s::uuid, 1, md5(id::text) || 'aaaaaaaaaaA', id, gen_random_uuid(), now(), 'merged', now(), now()
  FROM done_task;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(person)s::uuid, 'done', 'idle', now(), 1, 0, 0, now() FROM done_task;
ANALYZE hub.task, hub.task_transition, hub.pr_link, hub.task_attention
"""
"""500 idle tasks whose one pull request merged, more than one pass of the job names, each with five transitions, and
the statistics of these rows: with them the planner reads the whole of `hub.task_transition` for a `NOT EXISTS`."""


def test_the_reconciliation_reads_the_transitions_of_its_candidates_alone(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """Both statements of `pulls_ended` - `completion._ENDED_TODOS`, while an open to-do keeps a task open, and
    `completion._ENDED` - read `hub.task_transition` for each candidate by its task, never the transitions of every task
    the hub ever had (ADR-1191), and one pass names `RECONCILE_MAX` tasks."""
    scene = checkpoints.scene
    for step in DONE_TASKS.split(";\n"):
        owner.execute(step, {"org": scene.org, "wg": scene.wg, "person": scene.writer.id})
    parameters = completion.ended_params(checkpoints.outbox.hub.clock())
    for statement in (completion._ENDED_TODOS, completion._ENDED):
        row = owner.execute("EXPLAIN (FORMAT JSON) " + statement, parameters).fetchone()
        assert row is not None
        nodes, read = [row[0][0]["Plan"]], []
        while nodes:
            node = nodes.pop()
            nodes += node.get("Plans", [])
            if node.get("Relation Name") == "task_transition":
                read.append(node.get("Index Cond") or node.get("Recheck Cond") or "")
        assert read, row[0]
        assert all("(task_id = " in condition for condition in read), row[0]
    assert len(candidates(checkpoints)) == completion.RECONCILE_MAX
