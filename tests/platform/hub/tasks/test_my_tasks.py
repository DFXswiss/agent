"""U-HUB-tasks ("My tasks", contracts/changes/MY-TASKS.md): `mine=1` of `GET /v1/workgroups/{wg}/tasks`,
`GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` keeps and counts the tasks the caller created or is
assigned to - the caller being the authenticated principal, never an ID of the query - in every order, combined with
the other filters, and only within what the caller reads anyway."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.tasks import read, routes
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk

NOT_CONTRACT = {"contract": False}


def _capture(desk: Desk, actor: Actor, *, wg: str | None = None, **fields: Any) -> str:
    """A captured task of `actor` (its owner) with the given ticket fields; its ID."""
    task = new_id()
    scope = wg or desk.wg
    meta = desk.scene.wg_event(actor, "task.meta", task=task, scope_id=scope, wg=scope)
    desk.hub.clock.advance(1)
    response = actor.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scope, "events": [meta], **fields})
    assert response.status_code == 200, response.text
    return task


def _agent(desk: Desk, user: str) -> str:
    """An active agent account of `user`."""
    created = new_id()
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
        " expires_at, confirmed_at, claimed_at) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s, %s)",
        created,
        user,
        secrets.token_bytes(32),
        secrets.token_bytes(32),
        secrets.token_bytes(140),
        secrets.token_bytes(80),
        secrets.token_bytes(32),
        now - timedelta(seconds=1),
        now + timedelta(minutes=10),
        now,
        now,
    )
    return created


def _hidden_wg(desk: Desk) -> str:
    """A second workgroup of the organization that only the admin reads."""
    draft, admin = desk.scene.draft, desk.scene.admin
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin]))
    assert response.status_code == 200, response.text
    return wg


def _scene(desk: Desk) -> dict[str, str]:
    """Five tasks of the workgroup, oldest first: one the writer created, one assigned to the writer, one both, one of
    the admin assigned to the reader and one of the admin without a person."""
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    return {
        "created": _capture(desk, writer),
        "assigned": _capture(desk, admin, assignee_id=writer.id, urgency="urgent"),
        "both": _capture(desk, writer, assignee_id=writer.id),
        "readers": _capture(desk, admin, assignee_id=reader.id),
        "nobody": _capture(desk, admin),
    }


def _listed(desk: Desk, actor: Actor, query: str = "", wg: str | None = None) -> list[str]:
    response = actor.browser.get(f"/v1/workgroups/{wg or desk.wg}/tasks?order=activity{query}")
    assert response.status_code == 200, response.text
    return [row["task_id"] for row in response.json()["tasks"]]


def _counted(actor: Actor, path: str, **params: Any) -> dict[str, Any]:
    response = actor.browser.get(path, params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_my_tasks_are_the_ones_the_caller_created_or_is_assigned_to(desk: Desk) -> None:
    found = _scene(desk)
    writer, reader, admin = desk.scene.writer, desk.scene.reader, desk.scene.admin
    # created only, assigned only and both - newest activity first; never the task of another person the caller reads
    assert _listed(desk, writer, "&mine=1") == [found["both"], found["assigned"], found["created"]]
    assert _listed(desk, reader, "&mine=1") == [found["readers"]]
    assert _listed(desk, admin, "&mine=1") == [found["nobody"], found["readers"], found["assigned"]]
    # without it, and with `mine=0`, every task the caller reads
    everything = [found[name] for name in ("nobody", "readers", "both", "assigned", "created")]
    assert _listed(desk, writer) == everything
    assert _listed(desk, writer, "&mine=0") == everything
    # it combines with the other filters
    assert _listed(desk, writer, "&mine=1&urgency=urgent") == [found["assigned"]]
    assert _listed(desk, writer, f"&mine=1&assignee={writer.id}") == [found["both"], found["assigned"]]
    assert _listed(desk, writer, "&mine=1&assignee=none") == [found["created"]]
    assert _listed(desk, writer, "&mine=1&status=completed") == []
    assert _listed(desk, reader, f"&mine=1&assignee={writer.id}") == []
    # a member who neither created nor is assigned to a task has none
    outsider = desk.scene.world.user()
    desk.scene.world.join(desk.scene.draft, outsider)
    assert outsider.browser.get("/v1/me/tasks/counts?mine=1").json()["total"] == 0


def test_my_tasks_in_every_order_and_paged(desk: Desk) -> None:
    found = _scene(desk)
    writer = desk.scene.writer
    base = f"/v1/workgroups/{desk.wg}/tasks?mine=1"
    mine = {found["created"], found["assigned"], found["both"]}

    def paged(order: str) -> list[str]:
        ids: list[str] = []
        before = ""
        while True:
            response = writer.browser.get(f"{base}&order={order}&limit=1{before}")
            assert response.status_code == 200, response.text
            body = response.json()
            ids += [row["task_id"] for row in body["tasks"]]
            if body["next_before"] is None:
                return ids
            before = f"&before={body['next_before']}"

    assert paged("created") == [found["both"], found["assigned"], found["created"]]
    assert paged("activity") == [found["both"], found["assigned"], found["created"]]
    # the most urgent first, then the latest activity
    assert paged("urgency") == [found["assigned"], found["both"], found["created"]]
    # an order by a consumption figure lists exactly the same tasks
    assert set(paged("tokens")) == mine
    assert len(paged("tokens")) == 3


def test_the_counters_count_my_tasks(desk: Desk) -> None:
    found = _scene(desk)
    writer, reader = desk.scene.writer, desk.scene.reader
    done = writer.browser.put(f"/v1/tasks/{found['both']}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    org = f"/v1/orgs/{desk.org}/tasks/counts"
    everything = _counted(writer, org)
    assert (everything["total"], everything["by_status"]) == (5, {"todo": 4, "inProgress": 0, "completed": 1})
    mine = _counted(writer, org, mine="1")
    assert mine["total"] == 3
    assert mine["by_status"] == {"todo": 2, "inProgress": 0, "completed": 1}
    assert mine["by_urgency"] == {"low": 0, "normal": 2, "high": 0, "urgent": 1}
    assert sum(mine["by_situation"].values()) == 2  # the two open ones
    # a click on a counter gives that many rows: the facets hold under "My tasks"
    todo = _counted(writer, org, mine="1", status="todo")
    assert (todo["total"], todo["by_status"], todo["by_urgency"]["urgent"]) == (2, mine["by_status"], 1)
    assert len(_listed(desk, writer, "&mine=1&status=todo")) == todo["total"]
    assert _counted(writer, org, mine="0") == everything
    # one workgroup, and the route over every organization of the caller, count the same set
    assert _counted(writer, org, mine="1", wg=desk.wg) == mine
    assert _counted(writer, "/v1/me/tasks/counts", mine="1") == mine
    assert _counted(writer, "/v1/me/tasks/counts", mine="1", wg=[desk.wg]) == mine
    assert _counted(writer, "/v1/me/tasks/counts", mine="1", exclude_org=[desk.org])["total"] == 0
    # each caller counts their own
    assert _counted(reader, org, mine="1")["total"] == 1
    assert _counted(reader, "/v1/me/tasks/counts", mine="1")["total"] == 1


def test_my_tasks_include_those_of_my_agent_accounts(desk: Desk) -> None:
    """An agent acts for its user (ADR-082): a task an agent account of the caller created, or one assigned to it, is
    the caller's - and an agent that asks gets the tasks of its user."""
    found = _scene(desk)
    writer, reader = desk.scene.writer, desk.scene.reader
    agent = _agent(desk, writer.id)
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", agent, found["nobody"])
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", agent, found["readers"])
    listed = _listed(desk, writer, "&mine=1")
    assert listed == [found[name] for name in ("nobody", "readers", "both", "assigned", "created")]
    assert _counted(writer, f"/v1/orgs/{desk.org}/tasks/counts", mine="1")["total"] == 5
    # the agent of another person changes nothing for the reader
    assert _listed(desk, reader, "&mine=1") == []
    with desk.hub.pool.connection() as connection:
        asked = routes._own(connection, UUID(agent), read.TicketFilter(status="todo"), True)
        assert asked == read.TicketFilter(status="todo", mine=UUID(writer.id))
        plain = read.TicketFilter(status="todo")
        assert routes._own(connection, UUID(agent), plain, False) is plain
        assert routes._own(connection, UUID(reader.id), plain, True).mine == UUID(reader.id)


def test_my_tasks_never_widen_what_the_caller_reads(desk: Desk) -> None:
    """A task assigned to the caller in a workgroup the caller does not read stays unread: the list of that workgroup is
    refused as before and no counter counts it."""
    found = _scene(desk)
    admin, reader = desk.scene.admin, desk.scene.reader
    hidden = _hidden_wg(desk)
    secret = _capture(desk, admin, wg=hidden, assignee_id=reader.id)
    assert _listed(desk, admin, "&mine=1", wg=hidden) == [secret]
    refused = reader.browser.get(f"/v1/workgroups/{hidden}/tasks?mine=1")
    assert refused.status_code in (403, 404)
    assert refused.status_code == reader.browser.get(f"/v1/workgroups/{hidden}/tasks").status_code
    org = f"/v1/orgs/{desk.org}/tasks/counts"
    assert _counted(reader, org, mine="1")["total"] == 1
    assert _counted(reader, "/v1/me/tasks/counts", mine="1")["total"] == 1
    assert reader.browser.get(f"{org}?mine=1&wg={hidden}").status_code == 404
    assert reader.browser.get(f"/v1/me/tasks/counts?mine=1&wg={hidden}").status_code == 404
    # the query names no person: an ID in it is refused, so nobody asks for the selection of another person
    for value in (desk.scene.writer.id, "yes", "true", ""):
        for path in (f"/v1/workgroups/{desk.wg}/tasks", org, "/v1/me/tasks/counts"):
            response = reader.browser.get(path, params={"mine": value}, extensions=NOT_CONTRACT)
            assert response.status_code == 400, (path, value)
            assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/mine"]}}
    assert _listed(desk, reader, "&mine=1") == [found["readers"]]


@pytest.mark.parametrize("value", ["0", "1"])
def test_the_contract_takes_mine(desk: Desk, value: str) -> None:
    """The test client checks every request against its contract: both values pass on the three routes."""
    writer = desk.scene.writer
    for path in (f"/v1/workgroups/{desk.wg}/tasks", f"/v1/orgs/{desk.org}/tasks/counts", "/v1/me/tasks/counts"):
        assert writer.browser.get(path, params={"mine": value}).status_code == 200


def test_my_tasks_combine_with_the_query_and_the_people_of_the_counters(desk: Desk) -> None:
    """While `work_management` is on: `mine=1` is one more filter beside the hub part of a query, and the open tasks
    per responsible person (`people=1`) are counted under it."""
    found = _scene(desk)
    writer = desk.scene.writer
    org = f"/v1/orgs/{desk.org}/tasks/counts"
    query = json.dumps({"where": {"field": "status", "op": "in", "values": ["todo", "inProgress"]}})
    everyone = _counted(writer, org, people="1")
    assert sum(item["open"] for item in everyone["people"]["items"]) == 5
    mine = _counted(writer, org, people="1", mine="1")
    assert mine["total"] == 3
    assert [(item["person_id"], item["open"]) for item in mine["people"]["items"]] == [(writer.id, 3)]
    assert _counted(writer, "/v1/me/tasks/counts", people="1", mine="1")["people"] == mine["people"]
    done = writer.browser.put(f"/v1/tasks/{found['both']}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    listed = writer.browser.get(
        f"/v1/workgroups/{desk.wg}/tasks", params={"order": "activity", "mine": "1", "query": query}
    )
    assert listed.status_code == 200, listed.text
    assert [row["task_id"] for row in listed.json()["tasks"]] == [found["assigned"], found["created"]]
    assert _counted(writer, org, mine="1", query=query)["total"] == 2
    assert _counted(writer, org, mine="1", group="status")["groups"]
