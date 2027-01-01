"""U-HUB-automation: the actor of a trigger when an agent made the change (ADR-906 section 8, amended by ADR-4749).

An agent with full access - one its person connected, or the hosted orchestrator - causes a change as its person: the
condition `person` holds, `nobody` does not, and an action that names the actor acts on the person. The agent of a
session, another person's agent and a revoked agent give the person nothing. The audit names the agent either way.

Red on the state before: every change by an agent had no person as its actor."""

from __future__ import annotations

import secrets
from dataclasses import replace
from uuid import UUID

import pytest

from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.automation.support import capture, fields, ok, rule, run, runs, spec, task_row
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk

POINTS = {"kind": "field", "field": "points", "value": 5}
TO_ACTOR = {"kind": "assign", "to": "actor"}
FULL_ACCESS = pytest.mark.parametrize("hosted", [False, True], ids=["local", "hosted"])


def paired(desk: Desk, person: Actor, *, hosted: bool) -> TestAgent:
    """An agent of the person paired to a main session: the hosted orchestrator, else the session's agent."""
    desk.online(desk.scene.device)
    task, session = desk.started(person)
    if hosted:
        profile = '{"name": "orchestrator", "operations": [], "reads": "all"}'
        desk.execute("UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", profile, task)
    agent = stored_agent(desk.hub, UUID(person.id))
    desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        *(session, desk.scene.device.id, secrets.token_bytes(64), agent.agent_id),
    )
    return agent


def full_access(desk: Desk, person: Actor, hosted: bool) -> TestAgent:
    return paired(desk, person, hosted=True) if hosted else stored_agent(desk.hub, UUID(person.id))


def acting(desk: Desk, person: Actor, agent: TestAgent) -> Actor:
    """The person's requests as their agent signs them."""
    return replace(person, client=agent.client(desk.hub))


def matched(desk: Desk, task: str) -> set[str]:
    """The rules whose condition held for a change of the task."""
    return {rule_id for rule_id, outcome, _depth in runs(desk, task) if outcome != "not_matched"}


def who(desk: Desk, task: str, action: str) -> list[tuple[str, str, str | None]]:
    """The audit rows of the action on the task: actor kind, actor and agent."""
    found = desk.rows(
        "SELECT actor_kind, actor_id::text, agent_id::text FROM hub.audit WHERE task_id = %s AND action = %s"
        " AND actor_kind = 'user' ORDER BY seq",
        *(task, action),
    )
    return [(row[0], row[1], row[2]) for row in found]


@FULL_ACCESS
def test_a_change_by_the_agent_is_a_change_by_its_person(desk: Desk, hosted: bool) -> None:
    writer, admin = desk.scene.writer, desk.scene.admin
    agent = full_access(desk, writer, hosted)
    by = acting(desk, writer, agent)
    person = rule(desk, spec("field_changed", TO_ACTOR, field="urgency", actor="person"))
    named = rule(desk, spec("field_changed", {"kind": "watch", "who": "actor"}, field="urgency", actor=writer.id))
    nobody = rule(desk, spec("field_changed", POINTS, field="urgency", actor="nobody"))
    other = rule(desk, spec("field_changed", POINTS, field="urgency", actor=admin.id))
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}, by))
    run(desk)
    assert {rule_id for rule_id, _outcome, _depth in runs(desk, task)} == {person, named, nobody, other}
    assert matched(desk, task) == {person, named}
    assert (task_row(desk, task)["assignee_id"], task_row(desk, task)["points"]) == (writer.id, None)
    assert who(desk, task, "task.fields") == [("user", writer.id, str(agent.agent_id))]


@FULL_ACCESS
def test_a_task_the_agent_captures_and_closes_is_its_persons(desk: Desk, hosted: bool) -> None:
    """The triggers of the creation and of the status, through their own routes."""
    writer = desk.scene.writer
    by = acting(desk, writer, full_access(desk, writer, hosted))
    created = rule(desk, spec("task_created", TO_ACTOR, actor="person"))
    unclaimed = rule(desk, spec("task_created", POINTS, actor="nobody"))
    closed = rule(desk, spec("status_changed", {"kind": "notify", "to": "actor"}, actor="person"))
    hub_closed = rule(desk, spec("status_changed", {"kind": "notify", "to": "assignee"}, actor="nobody"))
    task = capture(desk, by)
    run(desk)
    assert (matched(desk, task), task_row(desk, task)["assignee_id"]) == ({created}, writer.id)
    ok(by.browser.post(f"/v1/tasks/{task}/close", json={}))
    run(desk)
    assert matched(desk, task) == {created, closed}
    assert {rule_id for rule_id, _outcome, _depth in runs(desk, task)} == {created, unclaimed, closed, hub_closed}


def test_a_change_by_the_agent_of_a_session_has_no_person(desk: Desk) -> None:
    writer = desk.scene.writer
    agent = paired(desk, writer, hosted=False)
    person = rule(desk, spec("field_changed", TO_ACTOR, field="urgency", actor="person"))
    nobody = rule(desk, spec("field_changed", POINTS, field="urgency", actor="nobody"))
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}, acting(desk, writer, agent)))
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(person, "not_matched", 0), (nobody, "done", 0)])
    assert (task_row(desk, task)["assignee_id"], task_row(desk, task)["points"]) == (None, 5)
    # who made the change stays in the audit
    assert who(desk, task, "task.fields") == [("user", writer.id, str(agent.agent_id))]


@FULL_ACCESS
def test_a_change_by_another_persons_agent_is_that_persons(desk: Desk, hosted: bool) -> None:
    writer, admin = desk.scene.writer, desk.scene.admin
    by = acting(desk, admin, full_access(desk, admin, hosted))
    mine = rule(desk, spec("field_changed", POINTS, field="urgency", actor=writer.id))
    actor = rule(desk, spec("field_changed", TO_ACTOR, field="urgency", actor="person"))
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "high"}, by))
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(mine, "not_matched", 0), (actor, "done", 0)])
    assert (task_row(desk, task)["assignee_id"], task_row(desk, task)["points"]) == (admin.id, None)


def test_a_revoked_agent_changes_nothing_and_what_it_did_before_stays_its_persons(desk: Desk) -> None:
    writer = desk.scene.writer
    agent = stored_agent(desk.hub, UUID(writer.id))
    by = acting(desk, writer, agent)
    saved = rule(desk, spec("field_changed", TO_ACTOR, field="urgency", actor="person"))
    task, other = capture(desk), capture(desk)
    ok(fields(desk, task, {"urgency": "high"}, by))
    ok(writer.browser.delete(f"/v1/me/agents/{agent.agent_id}"))
    response = fields(desk, other, {"urgency": "high"}, by)
    assert (response.status_code, response.json()["error"]) == (401, "key_revoked")
    run(desk)
    assert (runs(desk, task), runs(desk, other)) == ([(saved, "done", 0)], [])
    assert (task_row(desk, task)["assignee_id"], task_row(desk, other)["urgency"]) == (writer.id, "normal")
