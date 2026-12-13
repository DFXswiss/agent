"""U-HUB-workitems (ADR-906 section 2; work package WM-03): the refusals and edges of the area the other suites do not
reach - malformed IDs and parameters, an ID of another organization's type, an unknown topic or task, a code that is
no type, a list that changes one entry and keeps another, a second number named twice, a check the trigger does not
own, and a standard task under its epic moved while the switch is off."""

from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest

from agent_hub.errors import HubError
from agent_hub.workitems import store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import (
    capture,
    fields,
    offer,
    own_type,
    refusal,
    start,
    stored,
    topic,
)

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}


def test_malformed_ids_and_parameters_are_refused_at_their_pointer(desk: Desk) -> None:
    org, admin = desk.org, desk.scene.admin.browser
    subject = topic(desk)
    found = admin.put(
        f"/v1/orgs/{org}/topics/{subject}/types",
        json={"types": [{"issue_type": "custom", "type_id": "x"}]},
        **OFF_CONTRACT,
    )
    assert refusal(found) == (400, "request_invalid", {"pointers": ["/types/0/type_id"]})
    listed = desk.scene.reader.browser.get(f"/v1/orgs/{org}/issue-types?archived=false", **OFF_CONTRACT)
    assert refusal(listed) == (400, "request_invalid", {"pointers": ["/archived"]})
    started = admin.post(
        f"/v1/orgs/{org}/topics/{subject}/keys/start", json={"items": [{"task_id": "x", "number": 1}]}, **OFF_CONTRACT
    )
    assert refusal(started) == (400, "request_invalid", {"pointers": ["/items/0/task_id"]})
    raw = admin.put(
        f"/v1/orgs/{org}/topics/{subject}/types", json={"types": [{"issue_type": "feature"}]}, **OFF_CONTRACT
    )
    assert refusal(raw) == (400, "request_invalid", {"pointers": ["/types/0/issue_type"]})


def test_an_id_of_another_organization_and_unknown_objects(desk: Desk) -> None:
    org, admin = desk.org, desk.scene.admin.browser
    foreign = new_id()
    desk.execute(
        "INSERT INTO hub.issue_type (id, org_id, level, icon, created_by, created_at)"
        " VALUES (%s, %s, 'epic', 'epic', %s, now())",
        foreign,
        new_id(),
        desk.scene.admin.id,
    )
    taken = admin.put(f"/v1/orgs/{org}/issue-types/{foreign}", json={"level": "epic", "icon": "epic"})
    assert refusal(taken)[1] == "id_conflict"
    assert refusal(desk.scene.reader.browser.get(f"/v1/orgs/{org}/topics/{new_id()}/types"))[:2] == (404, "not_found")
    # a task the hub does not have takes no lock and is not found
    for body in ({"urgency": "high"}, {"issue_type": "bug"}):
        assert refusal(fields(desk, new_id(), body))[:2] == (404, "not_found")


LONG = "9" * 4400  # beyond the 4300 digits Python's int() converts


def test_numbers_of_any_length_are_refused_never_a_failure(desk: Desk) -> None:
    """The reviewer's reproduction - a key number of 4400 digits in the path - and the same class wherever this
    package reads a number: the path of a key, the body of a start, the query fields `key` and `childrenOf`."""
    subject = topic(desk)
    reader, admin = desk.scene.reader.browser, desk.scene.admin.browser
    for text in (LONG, "1" + "0" * 9):
        found = reader.get(f"/v1/orgs/{desk.org}/topics/{subject}/keys/{text}")
        assert refusal(found)[:2] == (404, "not_found"), text[:12]
    body = f'{{"items": [{{"task_id": "{new_id()}", "number": {LONG}}}]}}'
    started = admin.post(
        f"/v1/orgs/{desk.org}/topics/{subject}/keys/start",
        content=body,
        headers={"content-type": "application/json"},
        extensions={"contract": False},
    )
    assert 400 <= started.status_code < 500, started.text
    children = {"function": "childrenOf", "args": [{"number": 0}]}
    for query in (
        json.dumps({"where": {"field": "key", "op": "=", "value": 0}}).replace(": 0}", f": {LONG}}}"),
        json.dumps({"where": {"field": "parent", "op": "in", "value": children}}).replace(": 0}", f": {LONG}}}"),
        f"key = {LONG}",
    ):
        assert LONG in query
        listed = reader.get(f"/v1/workgroups/{desk.wg}/tasks", params={"query": query}, extensions={"contract": False})
        assert 400 <= listed.status_code < 500, (query[:60], listed.status_code, listed.text[:200])


def test_a_list_that_changes_one_entry_keeps_the_other_as_it_is(desk: Desk) -> None:
    subject, kept = topic(desk), own_type(desk)
    assert offer(desk, subject, [{"issue_type": "bug"}, {"issue_type": "custom", "type_id": kept}]).status_code == 200
    before = desk.rows("SELECT id, position, hidden_at FROM hub.topic_type WHERE issue_type = 'bug'")
    changed = offer(desk, subject, [{"issue_type": "bug"}, {"issue_type": "custom", "type_id": kept, "hidden": True}])
    assert changed.json()["topic"]["hidden"] == 1
    assert desk.rows("SELECT id, position, hidden_at FROM hub.topic_type WHERE issue_type = 'bug'") == before


def test_a_number_named_twice_is_refused(desk: Desk) -> None:
    subject = topic(desk)
    first, second = capture(desk), capture(desk)
    for task in (first, second):
        assert fields(desk, task, {"topic_id": subject}).status_code == 200
    twice = start(desk, subject, [{"task_id": first, "number": 4}, {"task_id": second, "number": 4}])
    assert refusal(twice) == (400, "request_invalid", {"pointers": ["/items/1/number"]})


def test_the_list_of_a_topic_is_read_within_its_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    subject = topic(desk)
    assert offer(desk, subject, [{"issue_type": "bug"}, {"issue_type": "story"}]).status_code == 200
    monkeypatch.setattr(store, "TOPIC_TYPES_MAX", 1)
    read = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/types")
    assert [entry["issue_type"] for entry in read.json()["topic"]["types"]] == ["bug"]


def test_a_check_the_trigger_does_not_own_stays_what_it_is() -> None:
    with pytest.raises(psycopg.errors.CheckViolation), store.concurrent():
        raise psycopg.errors.CheckViolation("another check")
    with pytest.raises(HubError), store.concurrent():
        raise psycopg.errors.DeadlockDetected("deadlock")


@switched_off
def test_switched_off_a_standard_task_under_its_epic_moves_as_before(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    epic, story = capture(desk), capture(desk)
    desk.execute("UPDATE hub.task SET issue_type = 'epic' WHERE id = %s", epic)
    desk.execute(
        "UPDATE hub.task SET issue_type = 'story', parent_id = %s, topic_id = %s WHERE id = %s", epic, first, story
    )
    assert fields(desk, story, {"topic_id": second}).status_code == 200
    assert stored(desk, story)[4] == second
