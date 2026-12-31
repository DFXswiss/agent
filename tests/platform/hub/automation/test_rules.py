"""U-HUB-automation-rules (ADR-906 sections 8, 11 and 12; work package WM-14): the routes of rules, runs and offers -
who saves, what the catalog refuses (a reader, a task), the bounds, nothing revealed about tasks a reader cannot read
(invariant 2, with 0, 1 and 50 such tasks), no 5xx on any input, and every route, the kind `rule.profile` and the job
off while the switch is off."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_hub.automation import catalog, engine, store
from tests.platform.hub.automation.support import capture, ok, rule, run, save, spec
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orders import both_orders
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import second_wg

OFF: dict[str, Any] = {"extensions": {"contract": False}}
DONE = {"kind": "status", "status": "completed"}


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def test_an_admin_saves_every_member_reads_and_a_save_counts_its_version(desk: Desk) -> None:
    scene = desk.scene
    body = spec("pull_merged", DONE)
    rule_id = new_id()
    first = ok(save(desk, body, rule=rule_id))["rule"]
    assert (first["version"], first["state"], first["saved_by"], first["topic_id"]) == (
        1,
        "enabled",
        scene.admin.id,
        None,
    )
    # the same body again changes nothing, another one counts the version
    assert ok(save(desk, body, rule=rule_id))["rule"]["version"] == 1
    second = ok(save(desk, {**body, "enabled": False}, rule=rule_id))["rule"]
    assert (second["version"], second["state"]) == (2, "disabled")
    assert ok(scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules/{rule_id}"))["rule"] == second
    listed = ok(scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules"))
    assert (listed["rules"], listed["next_before"]) == ([second], None)
    # a writer who is no admin may not save
    assert _refusal(save(desk, body, actor=scene.writer))[:2] == (403, "forbidden")
    archived = ok(scene.admin.browser.post(f"/v1/orgs/{desk.org}/rules/{rule_id}/archive", json={}))["rule"]
    assert (archived["state"], archived["archived_by"]) == ("archived", scene.admin.id)
    assert _refusal(save(desk, body, rule=rule_id)) == (409, "conflict", {"reason": "state"})
    assert ok(scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules"))["rules"] == []
    assert ok(scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules", params={"archived": "true"}))["rules"] == [
        archived
    ]
    audited = desk.rows(
        "SELECT action FROM hub.audit WHERE target_id = %s AND action LIKE 'rule.%%' ORDER BY seq", rule_id
    )
    assert [row[0] for row in audited] == ["rule.put", "rule.put", "rule.archive"]


def test_the_catalog_answers_the_three_ready_rules_and_each_saves(desk: Desk) -> None:
    found = ok(desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/rule-catalog"))["catalog"]
    assert found["triggers"] == list(catalog.TRIGGERS)
    assert [item["template"] for item in found["templates"]] == [
        "children_done_parent_done",
        "pull_merged_task_done",
        "in_progress_without_agent_offer",
    ]
    for item in found["templates"]:
        ok(save(desk, item["rule"]))


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        (spec("task_deleted", DONE), "/trigger/kind"),
        (spec("field_changed", DONE), "/trigger"),
        (spec("field_changed", DONE, field="rank"), "/trigger/field"),
        (spec("task_created"), "/actions"),
        (spec("task_created", {"kind": "start_agent"}), "/actions/0"),
        (spec("task_created", {"kind": "field", "field": "parent_id", "value": None}), "/actions/0/field"),
        (spec("task_created", {"kind": "field", "field": "points", "value": "3"}), "/actions/0/value"),
        (spec("task_created", {"kind": "field", "field": "points", "value": 1000}), "/actions/0/value"),
        (spec("task_created", {"kind": "assign", "to": "everybody"}), "/actions/0/to"),
        (spec("task_created", DONE, actor="somebody"), "/condition/actor"),
        # a rule has no reader
        (
            spec("task_created", DONE, where={"field": "assignee", "op": "=", "value": {"fn": "currentUser"}}),
            "/condition/where",
        ),
        (
            spec("task_created", DONE, where={"field": "updated", "op": ">", "value": {"fn": "startOfDay"}}),
            "/condition/where",
        ),
        # a rule names no task, in no form (invariant 4)
        (spec("task_created", DONE, where={"field": "task", "op": "=", "value": {"number": 1}}), "/condition/where"),
        (spec("task_created", DONE, where={"field": "parent", "op": "=", "value": new_id()}), "/condition/where"),
        (spec("task_created", DONE, where={"field": "number", "op": ">", "value": 3}), "/condition/where"),
        (
            spec(
                "task_created",
                DONE,
                where={"field": "task", "op": "in", "list": {"fn": "linkedTasks", "args": [new_id()]}},
            ),
            "/condition/where",
        ),
        (spec("task_created", DONE, where={"field": "nope", "op": "=", "value": 1}), "/condition/where/field"),
    ],
)
def test_the_catalog_refuses_with_the_pointer(desk: Desk, body: dict[str, Any], pointer: str) -> None:
    assert _refusal(save(desk, body, **OFF)) == (400, "request_invalid", {"pointers": [pointer]})


def test_a_missing_parent_names_no_task_and_is_taken(desk: Desk) -> None:
    ok(save(desk, spec("task_created", DONE, where={"field": "parent", "op": "empty"})))


def test_the_topic_and_the_people_are_checked_when_saved(desk: Desk) -> None:
    scene = desk.scene
    assert _refusal(save(desk, spec("task_created", DONE, topic=new_id()))) == (
        400,
        "request_invalid",
        {"pointers": ["/topic_id"]},
    )
    stranger = {"kind": "assign", "to": scene.stranger.id}
    assert _refusal(save(desk, spec("task_created", stranger))) == (
        400,
        "request_invalid",
        {"pointers": ["/actions/0/to"]},
    )


def test_the_rules_of_an_organization_are_bounded(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "LIVE_MAX", 2)
    for _ in range(2):
        rule(desk, spec("task_created", DONE))
    assert _refusal(save(desk, spec("task_created", DONE))) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "object", "limit": 2, "used": 2}},
    )


def test_an_id_of_another_organization_is_a_taken_id(desk: Desk) -> None:
    scene = desk.scene
    taken = rule(desk, spec("task_created", DONE))
    other = scene.world.public_org()
    response = scene.stranger.browser.put(f"/v1/orgs/{other.id}/rules/{taken}", json=spec("task_created", DONE))
    assert response.status_code in (403, 404, 409)
    assert desk.rows("SELECT org_id::text FROM hub.automation_rule WHERE id = %s", taken) == [(desk.org,)]


@pytest.mark.parametrize("hidden", [0, 1, 50])
def test_runs_tell_nothing_of_tasks_a_reader_cannot_read(
    desk: Desk, hidden: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader reads the scene's workgroup only; the rule ran first on `hidden` tasks of a second workgroup, with a
    throttle of 3. What the reader sees - the outcomes of the runs on its tasks, the pages, the cursors and the
    refusals - is the same for 0, 1 and 50 such tasks: the throttle counts per workgroup."""
    monkeypatch.setattr(engine, "THROTTLE", 3)
    scene = desk.scene
    wg = second_wg(desk, scene.writer)
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    unseen = [capture(desk, wg=wg) for _ in range(hidden)]
    run(desk)
    seen = [capture(desk) for _ in range(3)]
    run(desk)
    assert desk.rows("SELECT count(*) FROM hub.automation_run WHERE rule_id = %s", saved)[0][0] == 3 + hidden
    path = f"/v1/orgs/{desk.org}/rules/{saved}/runs"
    first = ok(scene.reader.browser.get(path, params={"workgroup": desk.wg, "limit": "2"}))
    assert len(first["runs"]) == 2
    params = {"workgroup": desk.wg, "limit": "2", "before": first["next_before"]}
    rest = ok(scene.reader.browser.get(path, params=params))
    assert (len(rest["runs"]), rest["next_before"]) == (1, None)
    shown = first["runs"] + rest["runs"]
    assert sorted(item["task_id"] for item in shown) == sorted(seen)
    assert [item["outcome"] for item in shown] == ["done", "done", "done"]
    for task in seen:
        assert [item["outcome"] for item in ok(scene.reader.browser.get(f"/v1/tasks/{task}/rule-runs"))["runs"]] == [
            "done"
        ]
    # the workgroup the reader cannot read is answered like an unknown one, also with tasks and runs in it
    refused = scene.reader.browser.get(path, params={"workgroup": wg})
    never = scene.reader.browser.get(path, params={"workgroup": new_id()})
    assert (refused.status_code, refused.content) == (never.status_code, never.content)
    assert refused.status_code == 404
    for task in unseen[:1]:
        refused = scene.reader.browser.get(f"/v1/tasks/{task}/rule-runs")
        never = scene.reader.browser.get(f"/v1/tasks/{new_id()}/rule-runs")
        assert (refused.status_code, refused.content) == (never.status_code, never.content)
    # the hidden tasks' own workgroup throttles them alone: 3 acted there, the rest was throttled
    hidden_outcomes = sorted(row[0] for row in desk.rows("SELECT outcome FROM hub.automation_run WHERE wg_id = %s", wg))
    assert hidden_outcomes == sorted(["done"] * min(hidden, 3) + ["throttled"] * max(hidden - 3, 0))


def test_the_runs_on_a_task_come_in_both_orders(desk: Desk) -> None:
    """LISTS-VIEWS-TIMES: the first run first with `sort=oldest`, by the ID of the run, which begins with its time."""
    for _ in range(3):
        rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    task = capture(desk)
    run(desk)
    listed = both_orders(desk.scene.reader.browser, f"/v1/tasks/{task}/rule-runs", "runs")
    ids = [item["run_id"] for item in listed]
    assert (len(ids), ids) == (3, sorted(ids, reverse=True))


def test_a_support_person_reads_no_run_and_no_offer(desk: Desk) -> None:
    scene = desk.scene
    task = capture(desk)
    desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 999 WHERE wg_id = %s AND user_id = %s", desk.wg, scene.reader.id
    )
    for path in (f"/v1/tasks/{task}/rule-runs", f"/v1/tasks/{task}/offers"):
        assert scene.reader.browser.get(path).status_code == 404


@pytest.mark.parametrize(
    "params",
    [
        {"limit": "9" * 5000},
        {"limit": "0"},
        {"limit": "-1"},
        {"before": "x" * 5000},
        {"before": "é́"},
        {"topic": "퟿"},
        {"archived": "TRUE"},
    ],
)
def test_odd_queries_are_refused_never_failed(desk: Desk, params: dict[str, str]) -> None:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules", params=params, **OFF)
    assert response.status_code == 400


def _deep(levels: int) -> str:
    return '{"not": ' * levels + '{"field": "status", "op": "=", "value": "todo"}' + "}" * levels


@pytest.mark.parametrize(
    "text",
    [
        # a condition nested deeper than any parser takes
        '{"topic_id": null, "trigger": {"kind": "task_created"}, "condition": {"where": ' + _deep(3000) + "},"
        ' "actions": [{"kind": "offer"}], "enabled": true}',
        # a number of 5000 digits, beyond Python's limit of a conversion to text
        '{"topic_id": null, "trigger": {"kind": "task_created"}, "condition": {}, "actions":'
        ' [{"kind": "field", "field": "points", "value": ' + "9" * 5000 + '}], "enabled": true}',
        # odd unicode: a direction mark before an ID, a lone surrogate, a combining mark
        json.dumps(spec("task_created", {"kind": "assign", "to": "\u202e" + new_id()})),
        '{"topic_id": null, "trigger": {"kind": "task\\udcff"}, "condition": {}, "actions": [], "enabled": true}',
        json.dumps(spec("task_created", {"kind": "status", "status": "todó"})),
        "[]",
        '{"topic_id": null}',
    ],
)
def test_odd_bodies_are_refused_never_failed(desk: Desk, text: str) -> None:
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/rules/{new_id()}", content=text, headers={"content-type": "application/json"}, **OFF
    )
    assert 400 <= response.status_code < 500, (response.status_code, response.text[:200])


@switched_off
def test_switched_off_every_route_and_the_kind_are_unknown(desk: Desk) -> None:
    scene = desk.scene
    task = capture(desk)
    values = {"org": desk.org, "rule": new_id(), "task": task, "offer": new_id()}
    routes = (
        ("GET", "/v1/orgs/{org}/rule-catalog"),
        ("GET", "/v1/orgs/{org}/rules"),
        ("GET", "/v1/orgs/{org}/rules/{rule}"),
        ("PUT", "/v1/orgs/{org}/rules/{rule}"),
        ("POST", "/v1/orgs/{org}/rules/{rule}/archive"),
        ("GET", "/v1/orgs/{org}/rules/{rule}/runs"),
        ("GET", "/v1/tasks/{task}/rule-runs"),
        ("GET", "/v1/tasks/{task}/offers"),
        ("POST", "/v1/tasks/{task}/offers/{offer}/answer"),
    )
    bodies: tuple[dict[str, Any] | None, ...] = (None, {})
    for method, template in routes:
        path = template.format(**values)
        for body in bodies:
            found = scene.admin.browser.request(method, path, json=body, **OFF)
            never = scene.admin.browser.request(method, path.replace("/v1/", "/v1/nope-", 1), json=body, **OFF)
            assert (found.status_code, found.content) == (never.status_code, never.content), (method, path)
            assert found.status_code == 404
    found = scene.post(scene.admin, scene.org_event(scene.admin, "rule.profile", ref=new_id()), **OFF)
    never = scene.post(scene.admin, scene.org_event(scene.admin, "nope.kind", ref=new_id()), **OFF)
    assert (found.status_code, found.content) == (never.status_code, never.content)


def test_switched_on_the_kind_is_written_by_an_admin_only(desk: Desk) -> None:
    scene = desk.scene
    taken = scene.post(scene.admin, scene.org_event(scene.admin, "rule.profile", ref=new_id()))
    assert taken.status_code == 200, taken.text
    refused = scene.post(scene.writer, scene.org_event(scene.writer, "rule.profile", ref=new_id()))
    assert refused.status_code != 200
