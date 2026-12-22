"""U-HUB-automation-runs (ADR-906 section 8; work package WM-14): the edges of one run of the job `automation.rules` -
which audit row is an event and under which key, the switch off and on again, a failure of one run that never holds up
the others (a deadlock and a busy workflow tried again, a refusal of the database or of the hub recorded `failed`), two
runs at once that take turns so the throttle holds, the actor and the people of the actions, the offer that only
its person answers, and a rule's move of a parent whose sub-tasks follow in the job `workitems.follow` (the hub as the
requester; a run refused `follow_running` tried again like a busy workflow)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automation import engine
from agent_hub.errors import HubError
from agent_hub.tasks import fields as task_fields
from tests.platform.hub.automation.support import (
    OFF,
    ON,
    capture,
    context,
    cursor,
    event,
    fields,
    new_id,
    ok,
    rule,
    run,
    runs,
    spec,
    task_row,
)
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import topic
from tests.platform.hub.workitems.support import audited, followed, task_of

HIGH = {"kind": "field", "field": "urgency", "value": "high"}
NOTICE = "automation.notice"


def _keys(desk: Desk, task: str) -> list[tuple[str, str]]:
    found = desk.rows("SELECT event_key, outcome FROM hub.automation_run WHERE task_id = %s ORDER BY seq", task)
    return [(row[0], row[1]) for row in found]


def _seqs(desk: Desk, task: str, action: str) -> list[int]:
    return [
        row[0]
        for row in desk.rows("SELECT seq FROM hub.audit WHERE task_id = %s AND action = %s ORDER BY seq", task, action)
    ]


def _created(desk: Desk, task: str) -> engine.Event:
    (seq,) = _seqs(desk, task, "task.create")
    return engine.Event(
        seq=seq, trigger="task_created", task=UUID(task), key=f"seq:{seq}", org=UUID(desk.org), person=None, cause=None
    )


def _held(desk: Desk, saved: str) -> engine.Rule:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(f"SELECT {engine._RULE} FROM hub.automation_rule WHERE id = %s", (saved,)).fetchone()
    assert found is not None
    return engine.Rule(*found)


def _one(desk: Desk, found: engine.Event, held: engine.Rule) -> str | None:
    return engine.run_one(desk.hub.pool, ON, desk.hub.clock, found, held)


def _told(desk: Desk, task: str, kind: str) -> list[str]:
    found = desk.rows(
        "SELECT recipient_id::text FROM hub.notification WHERE task_id = %s AND kind = %s ORDER BY recipient_id",
        task,
        kind,
    )
    return [row[0] for row in found]


def _raise(state: str, text: str) -> Callable[..., Any]:
    """A stand-in of `fields.write_checked` whose statement the database refuses with `state` (a real error of the
    server, which aborts the run's savepoint as a real refusal does)."""

    def write(connection: Any, *_args: Any, **_kwargs: Any) -> None:
        connection.execute(f"DO $$ BEGIN RAISE EXCEPTION '{text}' USING ERRCODE = '{state}'; END $$")

    return write


# --- events ---


def test_a_refused_row_or_a_row_without_a_task_is_no_event(desk: Desk) -> None:
    row = {"seq": 1, "at": desk.hub.clock(), "action": "task.create", "actor_kind": "hub", "actor_id": None}
    row |= {"agent_id": None, "org_id": UUID(desk.org), "task_id": UUID(new_id()), "detail": {}}
    with desk.hub.pool.connection() as connection:
        assert engine.events_of(connection, {**row, "result": "denied"}) == []
        assert engine.events_of(connection, {**row, "result": "ok", "task_id": None}) == []
        assert engine.events_of(connection, {**row, "result": "ok", "org_id": None}) == []
        (found,) = engine.events_of(connection, {**row, "result": "ok"})
    assert (found.trigger, found.key, found.person, found.cause) == ("task_created", "seq:1", None, None)


def test_every_status_change_is_its_own_event_keyed_by_its_audit_row(desk: Desk) -> None:
    """The hub's clock stands still here, so two changes carry the same time: each is still one run of its own, keyed by
    its audit row; a close through the fields route (a `task.close` and a `task.fields` row of one request) is one."""
    saved = rule(desk, spec("status_changed", {"kind": "notify", "to": "reporter"}))
    task = capture(desk)
    ok(fields(desk, task, {"status": "inProgress"}))
    ok(fields(desk, task, {"status": "todo"}))
    ok(fields(desk, task, {"status": "completed"}))
    run(desk)
    changes = _seqs(desk, task, "task.fields")
    assert len(changes) == 3
    assert len(_seqs(desk, task, "task.close")) == 1
    assert _keys(desk, task) == [(f"seq:{seq}", "done") for seq in changes]
    assert runs(desk, task) == [(saved, "done", 0)] * 3


def test_a_close_by_another_path_is_one_status_event(desk: Desk) -> None:
    saved = rule(desk, spec("status_changed", HIGH))
    task = capture(desk)
    event(desk, task, "task.close", {"by": "hub"})
    run(desk)
    (closed,) = _seqs(desk, task, "task.close")
    assert _keys(desk, task) == [(f"seq:{closed}", "done")]
    assert runs(desk, task) == [(saved, "done", 0)]


def test_a_close_by_another_path_stays_an_event_beside_later_changes_of_the_same_time(desk: Desk) -> None:
    """The hub's clock stands still: a close by another path, a reopen and a completion through the fields route all
    carry one time. The other path's close is an event of its own, the fields route's close is none: the task's next
    row that sets its category decides, never the time."""
    rule(desk, spec("status_changed", {"kind": "notify", "to": "reporter"}))
    task = capture(desk)
    # a close by another path: its audit row, and the category it wrote
    event(desk, task, "task.close", {"by": "hub"})
    desk.execute("UPDATE hub.task SET status = 'completed' WHERE id = %s", task)
    ok(fields(desk, task, {"status": "todo"}))
    ok(fields(desk, task, {"status": "completed"}))
    run(desk)
    first, _by_fields = _seqs(desk, task, "task.close")
    reopened, completed = _seqs(desk, task, "task.fields")
    assert [key for key, _outcome in _keys(desk, task)] == [f"seq:{first}", f"seq:{reopened}", f"seq:{completed}"]


def test_a_linked_pull_request_is_the_trigger_pull_opened(desk: Desk) -> None:
    saved = rule(desk, spec("pull_opened", HIGH))
    task = capture(desk)
    event(desk, task, "session.pr_linked", {"epoch": 1})
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert task_row(desk, task)["urgency"] == "high"


def test_a_due_row_without_its_record_and_a_consequence_of_the_hub_are_no_events(desk: Desk) -> None:
    rule(desk, spec("due_reached", HIGH))
    rule(desk, spec("field_changed", HIGH, field="points"))
    task = capture(desk)
    event(desk, task, "task.due", {"day": "2026-01-01", "notified": 0})
    event(desk, task, "task.fields", {"points": 3, "cause": "parent_sprint"})
    run(desk)
    assert runs(desk, task) == []
    assert cursor(desk) == desk.rows("SELECT max(seq) FROM hub.audit")[0][0]


def test_a_cause_the_hub_does_not_know_starts_a_chain_of_its_own(desk: Desk) -> None:
    saved = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 1}, field="urgency"))
    task = capture(desk)
    event(desk, task, "task.fields", {"urgency": "high", "rule_id": new_id(), "run_id": new_id()})
    run(desk)
    ((run_id, chain, depth),) = desk.rows(
        "SELECT id::text, chain_id::text, depth FROM hub.automation_run WHERE rule_id = %s", saved
    )
    assert (chain, depth) == (run_id, 0)


# --- the switch, the pass ---


def test_switched_off_the_cursor_is_marked_once_and_on_again_the_time_off_is_not_run(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    run(desk)
    marked_at = desk.hub.clock()
    assert run(desk, OFF) == 0
    assert desk.rows("SELECT paused, at FROM hub.automation_cursor WHERE id = 1") == [(True, marked_at)]
    during = capture(desk)
    desk.hub.clock._now += timedelta(seconds=5)
    assert run(desk, OFF) == 0
    # the second pass while off writes nothing: the mark keeps its time
    assert desk.rows("SELECT paused, at FROM hub.automation_cursor WHERE id = 1") == [(True, marked_at)]
    newest = desk.rows("SELECT max(seq) FROM hub.audit")[0][0]
    assert run(desk) == 0
    assert desk.rows("SELECT paused, seq FROM hub.automation_cursor WHERE id = 1") == [(False, newest)]
    assert (runs(desk, during), task_row(desk, during)["urgency"]) == ([], "normal")
    after = capture(desk)
    run(desk)
    assert runs(desk, after) == [(saved, "done", 0)]


def test_a_pass_ends_after_its_steps(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "PASS_STEPS", 1)
    monkeypatch.setattr(engine, "EVENTS_MAX", 1)
    saved = rule(desk, spec("task_created", HIGH))
    first, second = capture(desk), capture(desk)
    assert engine.run(context(desk)) > 0
    assert (runs(desk, first), runs(desk, second)) == ([(saved, "done", 0)], [])
    run(desk)
    assert runs(desk, second) == [(saved, "done", 0)]


def test_the_throttle_counts_only_runs_that_set_out_to_act(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rule whose condition seldom holds is not stopped by the events it does not match: with a throttle of two, three
    runs `not_matched` leave the rule free to act on the fourth task."""
    monkeypatch.setattr(engine, "THROTTLE", 2)
    saved = rule(desk, spec("field_changed", HIGH, field="points", where={"field": "points", "op": "=", "value": 8}))
    tasks = [capture(desk) for _ in range(4)]
    for task in tasks[:3]:
        ok(fields(desk, task, {"points": 1}))
    ok(fields(desk, tasks[3], {"points": 8}))
    run(desk)
    assert [runs(desk, task) for task in tasks] == [[(saved, "not_matched", 0)]] * 3 + [[(saved, "done", 0)]]


# --- rights ---


def test_an_archived_workgroup_is_read_only_to_a_rule(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", desk.wg)
    run(desk)
    assert runs(desk, task) == [(saved, "no_access", 0)]
    assert task_row(desk, task)["urgency"] == "normal"


# --- the condition's actor, the actions' people ---


def test_the_actor_of_a_condition_person_or_named(desk: Desk) -> None:
    scene = desk.scene
    person = rule(desk, spec("pull_merged", HIGH, actor="person"))
    reader = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 1}, field="urgency",
                             actor=scene.reader.id))  # fmt: skip
    writer = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 2}, field="urgency",
                             actor=scene.writer.id))  # fmt: skip
    task = capture(desk)
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    ok(fields(desk, task, {"urgency": "low"}))
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(person, "not_matched", 0), (reader, "not_matched", 0),
                                               (writer, "done", 0)])  # fmt: skip
    assert task_row(desk, task)["points"] == 2


def test_assign_to_a_named_person_to_nobody_and_to_an_actor_that_is_none(desk: Desk) -> None:
    scene = desk.scene
    named = rule(desk, spec("task_created", {"kind": "assign", "to": scene.admin.id}))
    task = capture(desk)
    run(desk)
    assert (runs(desk, task), task_row(desk, task)["assignee_id"]) == ([(named, "done", 0)], scene.admin.id)
    nobody = rule(desk, spec("pull_merged", {"kind": "assign", "to": "nobody"}))
    actor = rule(desk, spec("pull_merged", {"kind": "assign", "to": "actor"}))
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    run(desk)
    # the hub merged the pull request: there is no actor to assign, that rule changes nothing
    assert sorted(runs(desk, task)) == sorted([(named, "done", 0), (nobody, "done", 0), (actor, "unchanged", 0)])
    assert task_row(desk, task)["assignee_id"] is None


def test_watch_and_notify_reach_the_people_they_name(desk: Desk) -> None:
    scene = desk.scene
    saved = rule(
        desk,
        spec(
            "task_created",
            {"kind": "assign", "to": scene.admin.id},
            {"kind": "watch", "who": scene.reader.id},
            {"kind": "notify", "to": "assignee"},
        ),
    )
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert _told(desk, task, NOTICE) == [scene.admin.id]
    watching = sorted(
        row[0] for row in desk.rows("SELECT user_id::text FROM hub.task_watcher WHERE task_id = %s", task)
    )
    # the creator, the assignee the rule set and the person it named
    assert watching == sorted([scene.writer.id, scene.admin.id, scene.reader.id])
    desk.execute("DELETE FROM hub.notification WHERE task_id = %s", task)
    to_watchers = rule(desk, spec("field_changed", {"kind": "notify", "to": "watchers"}, field="urgency"))
    to_reader = rule(desk, spec("field_changed", {"kind": "notify", "to": scene.reader.id}, field="urgency"))
    watch_actor = rule(desk, spec("field_changed", {"kind": "watch", "who": "actor"}, field="urgency"))
    ok(fields(desk, task, {"urgency": "low"}))
    run(desk)
    later = sorted(item for item in runs(desk, task) if item[0] != saved)
    assert later == sorted([(to_watchers, "done", 0), (to_reader, "done", 0), (watch_actor, "unchanged", 0)])
    # every watcher - a rule is no person, so the writer who made the change is told too - and the reader once more;
    # the writer watched the task already
    assert _told(desk, task, NOTICE) == sorted([scene.writer.id, scene.admin.id, scene.reader.id, scene.reader.id])


def test_an_action_on_a_hub_change_without_a_person_changes_nothing(desk: Desk) -> None:
    saved = rule(desk, spec("pull_merged", {"kind": "notify", "to": "actor"}, {"kind": "watch", "who": "actor"}))
    task = capture(desk)
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    run(desk)
    assert runs(desk, task) == [(saved, "unchanged", 0)]
    assert _told(desk, task, NOTICE) == []


# --- the offer ---


def test_an_offer_is_answered_by_its_person_alone(desk: Desk) -> None:
    scene = desk.scene
    rule(desk, spec("task_created", {"kind": "offer"}))
    task = capture(desk)
    run(desk)
    (offer,) = ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    assert offer["offered_to"] == scene.writer.id
    path = f"/v1/tasks/{task}/offers/{offer['offer_id']}/answer"
    refused = scene.admin.browser.post(path, json={"answer": "taken"})
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    assert ok(scene.writer.browser.post(path, json={"answer": "taken"}))["offer"]["state"] == "taken"


def test_an_offer_to_nobody_is_answered_by_a_writer_and_one_offer_is_open_at_a_time(desk: Desk) -> None:
    """Neither the assignee (none) nor the owner may write the task any more: the offer is made to nobody, told to
    nobody, and whoever may write the task answers it. A second offer while one is open changes nothing."""
    scene = desk.scene
    first = rule(desk, spec("task_created", {"kind": "offer"}))
    again = rule(desk, spec("pull_merged", {"kind": "offer"}))
    task = capture(desk)
    desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s", desk.wg, scene.writer.id)
    run(desk)
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(first, "done", 0), (again, "unchanged", 0)])
    (offer,) = ok(scene.admin.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    assert offer["offered_to"] is None
    assert _told(desk, task, "task.agent_offer") == []
    path = f"/v1/tasks/{task}/offers/{offer['offer_id']}/answer"
    answered = ok(scene.admin.browser.post(path, json={"answer": "dismissed"}))["offer"]
    assert (answered["state"], answered["answered_by"]) == ("dismissed", scene.admin.id)


# --- one run never holds up the others ---


def test_a_stored_condition_the_catalog_no_longer_takes_fails_the_run(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", HIGH, where={"field": "priority", "op": "=", "value": "urgent"}))
    other = rule(desk, spec("task_created", {"kind": "field", "field": "points", "value": 1}))
    desk.execute(
        """UPDATE hub.automation_rule SET condition = '{"where": {"field": "nope", "op": "=", "value": 1}}'"""
        " WHERE id = %s",
        saved,
    )
    task = capture(desk)
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(saved, "failed", 0), (other, "done", 0)])
    assert (task_row(desk, task)["urgency"], task_row(desk, task)["points"]) == ("normal", 1)


def test_a_refusal_of_the_database_fails_the_run_alone(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`task_key_exhausted` (a check of the database) refuses the change: its savepoint is rolled back, the run is
    recorded `failed`, and the other rule of the same event runs."""
    saved = rule(desk, spec("task_created", HIGH))
    other = rule(desk, spec("task_created", {"kind": "notify", "to": "reporter"}))
    task = capture(desk)
    monkeypatch.setattr(task_fields, "write_checked", _raise("23514", "task_key_exhausted"))
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(saved, "failed", 0), (other, "done", 0)])
    assert task_row(desk, task)["urgency"] == "normal"
    assert cursor(desk) == desk.rows("SELECT max(seq) FROM hub.audit")[0][0]


@pytest.mark.parametrize("state", ["40P01", "40001", "55P03", "57014"])
def test_a_deadlock_or_a_serialization_failure_is_tried_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    original, calls = task_fields.write_checked, []
    refuse = _raise(state, "deadlock")

    def write(connection: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(state)
        if len(calls) == 1:
            return refuse(connection)
        return original(connection, *args, **kwargs)

    monkeypatch.setattr(task_fields, "write_checked", write)
    run(desk)
    assert (calls, runs(desk, task), task_row(desk, task)["urgency"]) == ([state, state], [(saved, "done", 0)], "high")


def test_a_deadlock_every_time_fails_the_run_after_its_tries(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    calls: list[int] = []
    refuse = _raise("40P01", "deadlock")

    def write(connection: Any, *_args: Any, **_kwargs: Any) -> None:
        calls.append(1)
        refuse(connection)

    monkeypatch.setattr(task_fields, "write_checked", write)
    held_passes(desk, task)
    assert (len(calls), runs(desk, task)) == (engine.RETRIES * engine.PASS_TRIES, [(saved, "failed", 0)])


def held_passes(desk: Desk, task: str) -> None:
    """The passes of a transient error every time: each ends at the event and leaves the cursor before it, nothing
    recorded; the `PASS_TRIES`-th records the run `failed` and moves the cursor past it."""
    (seq,) = _seqs(desk, task, "task.create")
    for tries in range(1, engine.PASS_TRIES):
        run(desk)
        held = desk.rows("SELECT seq, held_seq, held_tries FROM hub.automation_cursor WHERE id = 1")
        assert (runs(desk, task), held) == ([], [(seq - 1, seq, tries)])
    run(desk)
    assert desk.rows("SELECT held_seq, held_tries FROM hub.automation_cursor WHERE id = 1") == [(None, 0)]
    assert cursor(desk) == desk.rows("SELECT max(seq) FROM hub.audit")[0][0]


def test_a_busy_workflow_is_tried_again_and_then_fails(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    calls: list[int] = []

    def write(*_args: Any, **_kwargs: Any) -> None:
        calls.append(1)
        raise HubError("unavailable")

    monkeypatch.setattr(task_fields, "write_checked", write)
    held_passes(desk, task)
    assert (len(calls), runs(desk, task)) == (engine.RETRIES * engine.PASS_TRIES, [(saved, "failed", 0)])


def test_a_transient_error_that_passes_is_run_by_a_later_pass(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A deadlock through every try of one pass, none in the next: the event is run once, and the hold ends."""
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    original, calls = task_fields.write_checked, []
    refuse = _raise("40P01", "deadlock")

    def write(connection: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) <= engine.RETRIES:
            return refuse(connection)
        return original(connection, *args, **kwargs)

    monkeypatch.setattr(task_fields, "write_checked", write)
    run(desk)
    assert runs(desk, task) == []
    run(desk)
    assert (runs(desk, task), task_row(desk, task)["urgency"]) == ([(saved, "done", 0)], "high")
    assert desk.rows("SELECT held_seq, held_tries FROM hub.automation_cursor WHERE id = 1") == [(None, 0)]


def test_another_refusal_of_the_hub_fails_the_run(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)

    def write(*_args: Any, **_kwargs: Any) -> None:
        raise HubError("conflict", detail={"reason": "state"})

    monkeypatch.setattr(task_fields, "write_checked", write)
    run(desk)
    assert runs(desk, task) == [(saved, "failed", 0)]


# --- one run: when it is no run ---


def test_a_run_the_cursor_passed_a_rule_changed_or_a_task_elsewhere_is_no_run(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    found, held = _created(desk, task), _held(desk, saved)
    # a task the hub does not know, and one outside the rule's topic
    assert _one(desk, engine.Event(**{**found.__dict__, "task": UUID(new_id())}), held) is None
    desk.execute("UPDATE hub.automation_rule SET topic_id = %s WHERE id = %s", topic(desk), saved)
    assert _one(desk, found, held) is None
    desk.execute("UPDATE hub.automation_rule SET topic_id = NULL, state = 'disabled' WHERE id = %s", saved)
    assert _one(desk, found, held) is None
    desk.execute("UPDATE hub.automation_rule SET state = 'enabled' WHERE id = %s", saved)
    desk.execute("UPDATE hub.automation_cursor SET seq = %s WHERE id = 1", found.seq)
    assert _one(desk, found, held) is None
    assert runs(desk, task) == []


def test_a_record_written_meanwhile_rolls_the_run_back(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another writer recorded the run between the look-up and the record: the run's changes are rolled back."""
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    found, held = _created(desk, task), _held(desk, saved)
    original = engine._decide
    other = new_id()

    def decide(connection: Any, *args: Any, **kwargs: Any) -> str:
        outcome = original(connection, *args, **kwargs)
        row = connection.execute("SELECT org_id, wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        connection.execute(
            "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
            " event_key, chain_id, depth, outcome, acted_as, at)"
            " VALUES (%s, %s, 1, %s, %s, %s, 'task_created', %s, %s, %s, 0, 'done', %s, %s)",
            (other, saved, row[0], row[1], task, found.seq, found.key, other, held.saved_by, desk.hub.clock()),
        )
        return str(outcome)

    monkeypatch.setattr(engine, "_decide", decide)
    assert _one(desk, found, held) is None
    assert (runs(desk, task), task_row(desk, task)["urgency"]) == ([], "normal")


def test_two_runs_at_once_take_turns_so_the_throttle_holds(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two hub processes run the same rule on two tasks of one workgroup at once, with a throttle of one run. The
    first run has decided that it may act and holds on until the second either waits for the cursor's row or has
    decided too: each run takes the cursor's row first, so the second waits, decides only after the first committed,
    and is throttled. Without that lock the second would decide meanwhile, read no earlier run, and both would act."""
    monkeypatch.setattr(engine, "THROTTLE", 1)
    saved = rule(desk, spec("task_created", HIGH))
    first, second = tasks = [capture(desk) for _ in range(2)]
    held = _held(desk, saved)
    entered, decided = threading.Event(), threading.Event()
    original = engine._stopped

    def waiting() -> bool:
        found = desk.rows(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
            " AND starts_with(query, 'SELECT seq FROM hub.automation_cursor') AND position('FOR UPDATE' IN query) > 0"
        )
        return bool(found[0][0])

    def stopped(connection: Any, held_rule: Any, task: Any, *args: Any) -> str | None:
        found = original(connection, held_rule, task, *args)
        if str(task.id) == first:
            entered.set()
            deadline = time.monotonic() + 20
            while not decided.is_set() and not waiting() and time.monotonic() < deadline:
                time.sleep(0.002)
        else:
            decided.set()
        return found

    monkeypatch.setattr(engine, "_stopped", stopped)
    outcomes: dict[str, str | None] = {}
    failures: list[BaseException] = []

    def go(task: str) -> None:
        try:
            outcomes[task] = _one(desk, _created(desk, task), held)
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=go, args=(task,)) for task in tasks]
    threads[0].start()
    assert entered.wait(20)
    threads[1].start()
    for thread in threads:
        thread.join(60)
    assert failures == []
    assert outcomes == {first: "done", second: "throttled"}
    assert [task_row(desk, task)["urgency"] for task in tasks] == ["high", "normal"]


def _topic_of(desk: Desk, task: str) -> str | None:
    found = desk.rows("SELECT topic_id::text FROM hub.task WHERE id = %s", task)
    return str(found[0][0]) if found[0][0] is not None else None


def _run_of(desk: Desk, saved: str, task: str) -> str:
    (found,) = desk.rows("SELECT id::text FROM hub.automation_run WHERE rule_id = %s AND task_id = %s", saved, task)
    return str(found[0])


def _moved_to(target: str) -> dict[str, Any]:
    return {"kind": "field", "field": "topic_id", "value": target}


def test_a_rule_that_moves_a_parent_leaves_its_sub_tasks_to_the_job_under_the_hub(desk: Desk) -> None:
    """Decision 1 of the merge of #1957 into WM-14: a rule's action moves a parent with sub-tasks to another topic. The
    run is `done` and the parent moves in the run's transaction; the follow names the hub as its requester with the rule
    and the run (a rule is no person); the job moves the sub-tasks with audit rows of the hub that name the rule and the
    run and the `cause` `parent_moved` - no rule fires on them, and nothing loops. Before the requester could be the
    hub, the follow's row refused the hub (`requested_by` NOT NULL) and the run failed."""
    target = topic(desk)
    saved = rule(desk, spec("field_changed", _moved_to(target), field="urgency"))
    on_topic = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 3}, field="topic_id"))
    story = task_of(desk, "story")
    child = task_of(desk, "subtask", story)
    ok(fields(desk, story, {"urgency": "high"}))
    run(desk)
    assert runs(desk, story) == [(saved, "done", 0), (on_topic, "done", 1)]
    assert (_topic_of(desk, story), _topic_of(desk, child)) == (target, None)
    made = _run_of(desk, saved, story)
    follows = desk.rows(
        "SELECT requested_kind, requested_by, rule_id::text, run_id::text, state FROM hub.task_follow"
        " WHERE task_id = %s",
        story,
    )
    assert follows == [("hub", None, saved, made, "running")]
    assert followed(desk) == 1
    assert _topic_of(desk, child) == target
    rows = [
        (kind, actor, detail)
        for kind, actor, target_id, detail in audited(desk, "task.fields")
        if target_id == child and detail.get("cause") == "parent_moved"
    ]
    assert rows == [("hub", "None", {"topic_id": target, "cause": "parent_moved", "rule_id": saved, "run_id": made})]
    run(desk)
    assert (runs(desk, child), len(runs(desk, story))) == ([], 2)


def test_a_person_s_move_still_names_the_person(desk: Desk) -> None:
    story = task_of(desk, "story")
    task_of(desk, "subtask", story)
    ok(fields(desk, story, {"topic_id": topic(desk)}))
    found = desk.rows(
        "SELECT requested_kind, requested_by::text, rule_id, run_id FROM hub.task_follow WHERE task_id = %s", story
    )
    assert found == [("user", desk.scene.writer.id, None, None)]


def _held_on_the_sub_task(desk: Desk) -> tuple[str, str, str, str]:
    """A rule that names the parent's new topic for a sub-task whose parent's follow runs: the run is refused
    `follow_running` on every try of the pass, which ends at the event, nothing recorded."""
    target = topic(desk)
    saved = rule(desk, spec("field_changed", _moved_to(target), field="urgency"))
    story = task_of(desk, "story")
    child = task_of(desk, "subtask", story)
    ok(fields(desk, story, {"topic_id": target}))
    ok(fields(desk, child, {"urgency": "high"}))
    run(desk)
    assert runs(desk, child) == []
    assert desk.rows("SELECT held_tries FROM hub.automation_cursor WHERE id = 1") == [(1,)]
    return saved, story, child, target


def test_a_run_refused_while_the_follow_runs_is_tried_again_once_the_job_moved_the_sub_task(desk: Desk) -> None:
    """Decision 2: `follow_running` is transient like a busy workflow - the run is tried again, and after the job
    gave the sub-task its parent's topic it is `unchanged`."""
    saved, _story, child, target = _held_on_the_sub_task(desk)
    assert followed(desk) == 1
    run(desk)
    assert (runs(desk, child), _topic_of(desk, child)) == ([(saved, "unchanged", 0)], target)


def test_after_a_failed_follow_the_run_gives_the_sub_task_its_parent_s_topic(desk: Desk) -> None:
    """A failed follow lifts the refusal (only a `running` one refuses): the next try judges the write as any other, and
    a sub-task left behind takes its parent's topic from the rule's write."""
    saved, story, child, target = _held_on_the_sub_task(desk)
    desk.execute(
        "UPDATE hub.task_follow SET state = 'failed', reason = 'attempts_exhausted', finished_at = now()"
        " WHERE task_id = %s",
        story,
    )
    run(desk)
    assert (runs(desk, child), _topic_of(desk, child)) == ([(saved, "done", 0)], target)


def test_a_follow_that_never_ends_fails_the_run_after_its_passes(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bounded: refused on every try of every pass, the `PASS_TRIES`-th pass records the run `failed` and moves on."""
    calls: list[int] = []
    original = engine._following

    def following(error: HubError) -> bool:
        calls.append(1)
        return original(error)

    monkeypatch.setattr(engine, "_following", following)
    saved, _story, child, _target = _held_on_the_sub_task(desk)
    for _ in range(1, engine.PASS_TRIES):
        run(desk)
    assert runs(desk, child) == [(saved, "failed", 0)]
    assert len(calls) == engine.RETRIES * engine.PASS_TRIES
    assert desk.rows("SELECT held_seq, held_tries FROM hub.automation_cursor WHERE id = 1") == [(None, 0)]


def test_another_conflict_fails_the_run_at_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    calls: list[int] = []

    def write(*_args: Any, **_kwargs: Any) -> None:
        calls.append(1)
        raise HubError("conflict", detail={"reason": "hierarchy"})

    monkeypatch.setattr(task_fields, "write_checked", write)
    run(desk)
    assert (len(calls), runs(desk, task)) == (1, [(saved, "failed", 0)])
