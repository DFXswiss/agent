"""U-HUB-automation-lifecycle (ADR-906 section 8, "Built by WM-14"; work package WM-14): a rule starts at its save (no
event from before a save or an enabling is run), a failed run is recorded only where a run would be, an action named
twice is refused, two organizations saving one new ID at once get a taken ID (no 5xx), an open offer whose person lost
the right to write lapses, and every recipient of a run's notices is told once."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.automation import engine, store
from tests.platform.hub.automation.support import capture, event, ok, rule, run, runs, save, spec, task_row
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import topic

HIGH = {"kind": "field", "field": "urgency", "value": "high"}
NOTICE = "automation.notice"


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def test_a_rule_saved_after_a_change_does_not_act_on_it(desk: Desk) -> None:
    before = capture(desk)
    saved = rule(desk, spec("task_created", HIGH))
    after = capture(desk)
    run(desk)
    assert (runs(desk, before), runs(desk, after)) == ([], [(saved, "done", 0)])
    assert task_row(desk, before)["urgency"] == "normal"


def test_a_rule_enabled_again_does_not_act_on_the_time_it_was_disabled(desk: Desk) -> None:
    rule_id = new_id()
    body = spec("task_created", HIGH)
    ok(save(desk, body, rule=rule_id))
    run(desk)
    ok(save(desk, {**body, "enabled": False}, rule=rule_id))
    while_off = capture(desk)
    ok(save(desk, body, rule=rule_id))
    after = capture(desk)
    run(desk)
    assert (runs(desk, while_off), runs(desk, after)) == ([], [(rule_id, "done", 0)])
    stored = desk.rows(
        "SELECT since_seq FROM hub.automation_rule WHERE id = %s", rule_id
    )[0][0]  # fmt: skip
    newest_put = desk.rows(
        "SELECT max(seq) FROM hub.audit WHERE action = 'rule.put' AND target_id = %s", rule_id
    )[0][0]  # fmt: skip
    assert stored == newest_put


def test_a_failed_record_never_names_a_task_outside_the_rules_topic(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error outside the actions on an event the rule would not run - a task outside its topic, an event before its
    save - records nothing (`_fail` checks what a run checks)."""
    rule(desk, spec("task_created", HIGH, topic=topic(desk)))
    outside = capture(desk)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("a defect")

    monkeypatch.setattr(engine, "_task", broken)
    run(desk)
    assert runs(desk, outside) == []
    found = engine.Event(seq=1, trigger="task_created", task=UUID(outside), key="seq:1", org=UUID(desk.org),
                         person=None, cause=None)  # fmt: skip
    with desk.hub.pool.connection() as connection:
        (held,) = [engine.Rule(*row) for row in connection.execute(f"SELECT {engine._RULE} FROM hub.automation_rule")]
    desk.execute("UPDATE hub.automation_rule SET topic_id = NULL")
    desk.execute("UPDATE hub.automation_cursor SET seq = 0")
    assert engine._fail(desk.hub.pool, desk.hub.clock, found, held) is None


def test_an_action_named_twice_is_refused(desk: Desk) -> None:
    body = spec("task_created", HIGH, {"kind": "notify", "to": "watchers"}, {"kind": "notify", "to": "watchers"})
    assert _refusal(save(desk, body)) == (400, "request_invalid", {"pointers": ["/actions/2"]})
    ok(
        save(
            desk, spec("task_created", HIGH, {"kind": "notify", "to": "watchers"}, {"kind": "notify", "to": "reporter"})
        )
    )


def test_an_id_another_organization_takes_meanwhile_is_a_taken_id(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another organization saves the same new rule ID between this save's look-up and its insert: `409 id_conflict`,
    never a 5xx, and nothing of this save is stored."""
    rule_id = new_id()
    other = desk.scene.world.public_org(desk.scene.admin)
    original = store._quota

    def quota(connection: Any, org: Any) -> None:
        original(connection, org)
        with desk.hub.pool.connection() as racing, racing.transaction():
            racing.execute(
                "INSERT INTO hub.automation_rule (id, org_id, trigger, condition, actions, state, version, saved_by,"
                " saved_at, created_by, created_at, since_seq) SELECT %s, %s, 'task_created', '{}', %s, 'enabled', 1,"
                " %s, now(), %s, now(), 0",
                (rule_id, other.id, '[{"kind": "offer"}]', desk.scene.admin.id, desk.scene.admin.id),
            )

    monkeypatch.setattr(store, "_quota", quota)
    assert _refusal(save(desk, spec("task_created", HIGH), rule=rule_id))[:2] == (409, "id_conflict")
    assert desk.rows("SELECT org_id::text FROM hub.automation_rule WHERE id = %s", rule_id) == [(other.id,)]
    # the refused request's own record stays (the hub audits a refusal); no `rule.put` of it was kept
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE target_id = %s AND result = 'ok'", rule_id) == [(0,)]


def test_an_open_offer_whose_person_may_no_longer_write_lapses_at_the_next_offer(desk: Desk) -> None:
    scene = desk.scene
    rule(desk, spec("task_created", {"kind": "offer"}))
    rule(desk, spec("pull_merged", {"kind": "offer"}))
    task = capture(desk)
    run(desk)
    (first,) = ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    assert (first["state"], first["offered_to"]) == ("open", scene.writer.id)
    desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s", desk.wg, scene.writer.id)
    event(desk, task, "pr.outcome", {"epoch": 1, "outcome": "merged"})
    run(desk)
    offers = ok(scene.admin.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    (lapsed,) = [offer for offer in offers if offer["offer_id"] == first["offer_id"]]
    (second,) = [offer for offer in offers if offer["offer_id"] != first["offer_id"]]
    assert (lapsed["offer_id"], lapsed["state"], lapsed["answered_by"]) == (first["offer_id"], "lapsed", None)
    assert lapsed["answered_at"] is not None
    assert (second["state"], second["offered_to"]) == ("open", None)
    path = f"/v1/tasks/{task}/offers/{first['offer_id']}/answer"
    assert _refusal(scene.admin.browser.post(path, json={"answer": "taken"})) == (409, "conflict", {"reason": "state"})


def test_the_watchers_after_the_run_are_told_the_assignee_it_sets_and_the_watch_it_adds(desk: Desk) -> None:
    """The recipients are resolved before the run writes: the watchers it tells are those of then, the person its
    `watch` action adds and the assignee its `assign` action sets (an assignment adds a watch)."""
    scene = desk.scene
    rule(
        desk,
        spec(
            "task_created",
            {"kind": "assign", "to": scene.admin.id},
            {"kind": "watch", "who": scene.reader.id},
            {"kind": "notify", "to": "watchers"},
        ),
    )
    task = capture(desk)
    run(desk)
    told = desk.rows(
        "SELECT recipient_id::text FROM hub.notification WHERE task_id = %s AND kind = %s ORDER BY recipient_id",
        task,
        NOTICE,
    )
    assert [row[0] for row in told] == sorted([scene.writer.id, scene.admin.id, scene.reader.id])


def test_every_recipient_of_a_runs_notices_is_told_once(desk: Desk) -> None:
    """The assignee, the reporter and the watchers overlap: one notice each, written in one statement set."""
    scene = desk.scene
    saved = rule(
        desk,
        spec(
            "task_created",
            {"kind": "assign", "to": scene.admin.id},
            {"kind": "notify", "to": "assignee"},
            {"kind": "notify", "to": "reporter"},
            {"kind": "notify", "to": "watchers"},
            {"kind": "notify", "to": scene.admin.id},
        ),
    )
    task = capture(desk)
    run(desk)
    assert runs(desk, task) == [(saved, "done", 0)]
    told = desk.rows(
        "SELECT recipient_id::text, count(*) FROM hub.notification WHERE task_id = %s AND kind = %s"
        " GROUP BY recipient_id ORDER BY recipient_id",
        task,
        NOTICE,
    )
    assert told == sorted([(scene.admin.id, 1), (scene.writer.id, 1)])
