"""U-HUB-automation-engine (ADR-906 section 8; work package WM-14): the job `automation.rules` - every trigger, the
condition, every action, the rights of the person who last saved the rule (also after they were reduced), the loop
protection, once across a crash and under two passes at once, the offer that starts nothing, and nothing at all while
the feature is off."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from agent_hub.automation import engine, jobs
from agent_hub.jobs.runner import Job
from tests.platform.hub.automation.support import (
    OFF,
    capture,
    context,
    cursor,
    event,
    fields,
    ok,
    rule,
    run,
    runs,
    spec,
    task_row,
)
from tests.platform.hub.tasks.support import Desk

DONE = {"kind": "status", "status": "completed"}


class Ended(BaseException):
    """The end of the hub's process (a signal, a lost machine): nothing of the job catches it, unlike an error of one
    run (`engine.run_one`)."""


def _audit(desk: Desk, task: str, action: str) -> list[tuple[str, str | None, dict[str, Any]]]:
    found = desk.rows(
        "SELECT actor_kind, actor_id::text, detail FROM hub.audit WHERE task_id = %s AND action = %s ORDER BY seq",
        task,
        action,
    )
    return [(row[0], row[1], row[2]) for row in found]


def test_the_job_is_registered_once() -> None:
    (job,) = jobs.JOBS
    assert isinstance(job, Job)
    assert (job.name, job.interval_seconds, job.run) == ("automation.rules", engine.INTERVAL_SECONDS, engine.run)


def test_a_merged_pull_request_moves_its_task_to_done_once(desk: Desk) -> None:
    saved = rule(desk, spec("pull_merged", DONE))
    task = capture(desk)
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    assert run(desk) > 0
    assert task_row(desk, task)["status"] == "completed"
    assert runs(desk, task) == [(saved, "done", 0)]
    # the change is the hub's, naming the rule and the run
    ((kind, actor, detail),) = _audit(desk, task, "task.close")
    (run_id,) = [row[0] for row in desk.rows("SELECT id::text FROM hub.automation_run WHERE task_id = %s", task)]
    assert (kind, actor, detail) == ("hub", None, {"by": "hub", "rule_id": saved, "run_id": run_id})
    assert [row[2]["rule_id"] for row in _audit(desk, task, "task.fields")] == [saved]
    # a later pass changes nothing, and a pull request closed without a merge is no trigger
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "closed"})
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]


def test_children_done_moves_the_parent(desk: Desk) -> None:
    saved = rule(desk, spec("children_done", DONE))
    parent = capture(desk)
    ok(fields(desk, parent, {"issue_type": "story"}))
    children = [capture(desk) for _ in range(2)]
    for child in children:
        ok(fields(desk, child, {"issue_type": "subtask", "parent_id": parent}))
    ok(fields(desk, children[0], {"status": "completed"}))
    run(desk)
    assert task_row(desk, parent)["status"] == "todo"
    assert runs(desk, parent) == []
    ok(fields(desk, children[1], {"status": "completed"}))
    run(desk)
    assert task_row(desk, parent)["status"] == "completed"
    assert runs(desk, parent) == [(saved, "done", 0)]


def test_the_condition_and_the_actor_decide(desk: Desk) -> None:
    scene = desk.scene
    urgent = {"field": "priority", "op": "=", "value": "urgent"}
    person = rule(
        desk, spec("field_changed", {"kind": "assign", "to": "actor"}, field="urgency", where=urgent, actor="person")
    )
    nobody = rule(
        desk, spec("field_changed", {"kind": "field", "field": "points", "value": 5}, field="urgency", actor="nobody")
    )
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}))
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(person, "not_matched", 0), (nobody, "not_matched", 0)])
    ok(fields(desk, task, {"urgency": "urgent"}))
    run(desk)
    assert task_row(desk, task)["assignee_id"] == scene.writer.id
    assert task_row(desk, task)["points"] is None


def test_rights_removed_between_save_and_run_act_on_nothing_and_judge_nothing(desk: Desk) -> None:
    """The saver loses the access to the task's workgroup after saving: the run is `no_access`, the task unchanged,
    and the condition is not even judged (a rule reveals nothing about a task its saver cannot read)."""
    scene = desk.scene
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "urgent"}))
    desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 999 WHERE wg_id = %s AND user_id = %s", desk.wg, scene.admin.id
    )
    task = capture(desk)
    judged: list[Any] = []
    original = engine._matches

    def matches(*args: Any) -> bool:
        judged.append(args)
        return original(*args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(engine, "_matches", matches)
        run(desk)
    assert runs(desk, task) == [(saved, "no_access", 0)]
    assert task_row(desk, task)["urgency"] == "normal"
    assert judged == []


def test_a_saver_who_only_reads_judges_but_never_acts(desk: Desk) -> None:
    scene = desk.scene
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "urgent"}))
    desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s", desk.wg, scene.admin.id)
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "no_access", 0)]
    assert task_row(desk, task)["urgency"] == "normal"


def test_a_saver_who_is_no_admin_any_more_acts_on_nothing(desk: Desk) -> None:
    scene = desk.scene
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "urgent"}))
    desk.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", desk.org, scene.admin.id
    )
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "no_access", 0)]
    assert task_row(desk, task)["urgency"] == "normal"


def test_a_loop_of_two_rules_stops_and_is_recorded(desk: Desk) -> None:
    to_points = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 3}, field="urgency"))
    to_urgent = rule(desk, spec("field_changed", {"kind": "field", "field": "urgency", "value": "low"}, field="points"))
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}))
    run(desk)
    # urgency high -> points 3 (depth 0) -> urgency low (depth 1) -> the first rule again on the task: loop
    assert runs(desk, task) == [(to_points, "done", 0), (to_urgent, "done", 1), (to_points, "loop", 2)]
    assert (task_row(desk, task)["urgency"], task_row(desk, task)["points"]) == ("low", 3)


def test_a_chain_stops_at_its_depth(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "DEPTH_MAX", 1)
    to_points = rule(desk, spec("field_changed", {"kind": "field", "field": "points", "value": 3}, field="urgency"))
    to_low = rule(desk, spec("field_changed", {"kind": "field", "field": "urgency", "value": "low"}, field="points"))
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}))
    run(desk)
    assert runs(desk, task) == [(to_points, "done", 0), (to_low, "done", 1), (to_points, "depth", 2)]


def test_a_rule_that_fires_too_often_is_throttled(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "THROTTLE", 2)
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    tasks = [capture(desk) for _ in range(3)]
    run(desk)
    assert [runs(desk, task) for task in tasks] == [
        [(saved, "done", 0)],
        [(saved, "done", 0)],
        [(saved, "throttled", 0)],
    ]
    assert task_row(desk, tasks[2])["urgency"] == "normal"


def test_a_crash_before_the_record_leaves_nothing_and_the_next_pass_acts_once(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    task = capture(desk)
    before = cursor(desk)

    def crash(*_args: Any, **_kwargs: Any) -> None:
        raise Ended("the process ended")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_record", crash)
        with pytest.raises(Ended):
            engine.run(context(desk))
    assert (task_row(desk, task)["urgency"], runs(desk, task), cursor(desk)) == ("normal", [], before)
    assert _audit(desk, task, "task.fields") == []
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert len(_audit(desk, task, "task.fields")) == 1


def test_a_crash_after_the_run_before_the_cursor_moves_repeats_nothing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = rule(
        desk,
        spec("task_created", {"kind": "notify", "to": "reporter"}, {"kind": "field", "field": "points", "value": 1}),
    )
    task = capture(desk)
    before = cursor(desk)

    def crash(*_args: Any, **_kwargs: Any) -> None:
        raise Ended("the process ended")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_move", crash)
        with pytest.raises(Ended):
            engine.run(context(desk))
    assert cursor(desk) == before
    assert runs(desk, task) == [(saved, "done", 0)]
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert len(_audit(desk, task, "task.fields")) == 1


def test_two_passes_at_once_run_every_rule_once(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "points", "value": 2}))
    other = rule(desk, spec("field_changed", {"kind": "field", "field": "urgency", "value": "high"}, field="points"))
    tasks = [capture(desk) for _ in range(6)]
    failures: list[BaseException] = []

    def go() -> None:
        try:
            run(desk)
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    run(desk)
    assert failures == []
    for task in tasks:
        assert runs(desk, task) == [(saved, "done", 0), (other, "done", 1)]
        assert len(_audit(desk, task, "task.fields")) == 2


def test_the_offer_starts_nothing_and_is_answered_once(desk: Desk) -> None:
    scene = desk.scene
    saved = rule(desk, spec("task_created", {"kind": "offer"}))
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task)[0][0] == 0
    (offer,) = ok(scene.reader.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    assert (offer["state"], offer["offered_to"], offer["rule_id"]) == ("open", scene.writer.id, saved)
    told = desk.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE task_id = %s AND kind = 'task.agent_offer'", task
    )
    assert told == [(scene.writer.id, f"{saved}:{offer['offer_id']}")]
    # a reader may not answer, a writer answers once
    path = f"/v1/tasks/{task}/offers/{offer['offer_id']}/answer"
    assert scene.reader.browser.post(path, json={"answer": "dismissed"}).status_code == 403
    answered = ok(scene.writer.browser.post(path, json={"answer": "dismissed"}))["offer"]
    assert (answered["state"], answered["answered_by"]) == ("dismissed", scene.writer.id)
    assert scene.writer.browser.post(path, json={"answer": "taken"}).status_code == 409
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task)[0][0] == 0


def test_a_status_the_workflow_does_not_have_skips_the_run(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", {"kind": "status", "status_id": "0193a000-0000-7000-8000-00000000dead"}))
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "skipped", 0)]
    assert task_row(desk, task)["status"] == "todo"


def test_due_reached_reads_the_record_of_the_due_day_job(desk: Desk) -> None:
    from agent_hub.dates import due  # noqa: PLC0415
    from tests.platform.hub.dates.support import set_clock  # noqa: PLC0415

    saved = rule(desk, spec("due_reached", {"kind": "field", "field": "urgency", "value": "urgent"}))
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    task = capture(desk)
    ok(fields(desk, task, {"due_date": "2026-11-21"}))
    assert due.run(context(desk)) == 1
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    assert task_row(desk, task)["urgency"] == "urgent"


def test_switched_off_the_job_writes_nothing(desk: Desk) -> None:
    rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    task = capture(desk)
    before = cursor(desk)
    assert run(desk, OFF) == 0
    assert (cursor(desk), runs(desk, task), task_row(desk, task)["urgency"]) == (before, [], "normal")


def test_without_an_enabled_rule_the_cursor_moves_to_the_newest_row_at_once(desk: Desk) -> None:
    for _ in range(3):
        capture(desk)
    newest = desk.rows("SELECT max(seq) FROM hub.audit")[0][0]
    assert engine.run(context(desk)) > 0
    assert cursor(desk) == newest
