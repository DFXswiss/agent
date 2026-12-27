"""U-HUB-tasks (open tasks per responsible person, 06-web.md section 5.1a, `agent_hub.tasks.people`): `people=1` of
`GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` counts the open tasks (status `todo` or `inProgress`)
per responsible person - the task's person, else the person who opened it, an agent read as its user - and how many
of them work now; complete beyond any page of a list, with every other filter, only over the workgroups the caller
reads, and only while the feature `work_management` is on."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.attention.derive import WORK_STATES
from agent_hub.tasks import kept, people, read, routes
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, settle_counts

NOT_CONTRACT = {"contract": False}


def _capture(desk: Desk, actor: Actor, *, wg: str | None = None, **fields: Any) -> str:
    """A captured task of `actor` (its opener), no agent started; its ID."""
    task = new_id()
    scope = wg or desk.wg
    meta = desk.scene.wg_event(actor, "task.meta", task=task, scope_id=scope, wg=scope)
    desk.hub.clock.advance(1)
    response = actor.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scope, "events": [meta], **fields})
    assert response.status_code == 200, response.text
    return task


def _agent(desk: Desk, user: str) -> str:
    """An active agent of `user` in `hub.agent`."""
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


def _people(actor: Actor, path: str, **params: Any) -> dict[str, Any]:
    response = actor.browser.get(path, params={"people": "1", **params})
    assert response.status_code == 200, response.text
    return dict(response.json())


def _by_person(body: dict[str, Any]) -> dict[str, tuple[int, int]]:
    return {item["person_id"]: (item["open"], item["active"]) for item in body["people"]["items"]}


def _scene(desk: Desk) -> dict[str, str]:
    """The tasks of the workgroup: the writer opened three without an agent (one urgent), the admin one assigned to the
    reader and one without a person, one the writer opened and assigned to the admin, one of the admin that is
    completed, one whose agent works now and one opened by an agent of the writer."""
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    found = {
        "w1": _capture(desk, writer),
        "w2": _capture(desk, writer, urgency="urgent"),
        "w3": _capture(desk, writer),
        "to_reader": _capture(desk, admin, assignee_id=reader.id),
        "admins": _capture(desk, admin),
        "to_admin": _capture(desk, writer, assignee_id=admin.id),
        "done": _capture(desk, admin),
        "working": _capture(desk, admin),
        "by_agent": _capture(desk, writer),
    }
    done = admin.browser.put(f"/v1/tasks/{found['done']}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    desk.execute("UPDATE hub.task SET state = 'working', status = 'inProgress' WHERE id = %s", found["working"])
    # an owner that names an agent of `hub.agent` (the hub stores the user; an older row may hold the agent)
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", _agent(desk, writer.id), found["by_agent"])
    return found


def test_the_open_tasks_per_responsible_person(desk: Desk) -> None:
    """The person wins over the opener; a captured task without an agent counts for its opener; an agent counts for
    its user; a completed task counts nowhere; there is no entry without a person; the most open tasks first."""
    _scene(desk)
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    body = _people(writer, f"/v1/orgs/{desk.org}/tasks/counts")
    assert body["people"]["complete"] is True
    assert _by_person(body) == {writer.id: (4, 0), admin.id: (3, 1), reader.id: (1, 0)}
    assert [item["person_id"] for item in body["people"]["items"]] == [writer.id, admin.id, reader.id]
    # the sum is the open tasks the counters name (todo + inProgress): every open task has its person
    open_total = body["by_status"]["todo"] + body["by_status"]["inProgress"]
    assert sum(item["open"] for item in body["people"]["items"]) == open_total == 8
    # the same over every organization of the caller
    assert _people(writer, "/v1/me/tasks/counts")["people"] == body["people"]


def _states(body: dict[str, Any]) -> dict[str, dict[str, int]]:
    return {item["person_id"]: item["by_work_state"] for item in body["people"]["items"]}


def test_the_task_states_per_responsible_person(desk: Desk) -> None:
    """DFX-WORK-STATES: each person names the tasks `open` counts per task state of the design DFX Work, with the
    mapping of `by_work_state` of the counters (read from the attention record); a task without a record yet counts
    in none."""
    found = _scene(desk)
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    # the records the hub derived: every captured task without an agent lies in no agent, except the ones another
    # person assigned, which wait for their person (ADR-351); one waits for its merge, one works
    desk.execute(
        "UPDATE hub.task_attention SET category = 'needs_decision', reason = 'merge' WHERE task_id = %s", found["w1"]
    )
    desk.execute(
        "UPDATE hub.task_attention SET category = 'working', reason = 'working' WHERE task_id = %s", found["working"]
    )
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", found["w3"])
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    body = _people(writer, path)
    expected = {
        writer.id: {"merge": 1, "waiting": 0, "working": 0, "noagent": 2, "done": 0},
        admin.id: {"merge": 0, "waiting": 1, "working": 1, "noagent": 1, "done": 0},
        reader.id: {"merge": 0, "waiting": 1, "working": 0, "noagent": 0, "done": 0},
    }
    assert _states(body) == expected
    for item in body["people"]["items"]:
        assert sum(item["by_work_state"].values()) <= item["open"]
    # the counts follow the filters of the request, as `open` does
    assert _states(_people(writer, path, work_state="merge")) == {
        writer.id: {"merge": 1, "waiting": 0, "working": 0, "noagent": 0, "done": 0}
    }
    assert _states(_people(writer, "/v1/me/tasks/counts")) == expected


def test_an_agent_named_as_the_person_counts_for_its_user(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    task = _capture(desk, writer)
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", _agent(desk, reader.id), task)
    assert _by_person(_people(writer, f"/v1/orgs/{desk.org}/tasks/counts")) == {reader.id: (1, 0)}


def test_a_task_whose_person_is_cleared_counts_for_its_owner(desk: Desk) -> None:
    """The hub reads no signature of a `task.meta`: a task a person request captured (only a device signed its
    `task.meta`, `agent_hub.tasks.requests`) counts, once its person is cleared, for its owner - the person the web
    client attributes it to as well (Review 2 decision)."""
    writer, reader = desk.scene.writer, desk.scene.reader
    task = _capture(desk, writer, assignee_id=reader.id)
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    assert _by_person(_people(writer, path)) == {reader.id: (1, 0)}
    cleared = writer.browser.put(f"/v1/tasks/{task}/fields", json={"assignee_id": None})
    assert cleared.status_code == 200, cleared.text
    assert _by_person(_people(writer, path)) == {writer.id: (1, 0)}
    # an owner that names an agent counts for the agent's user
    desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", _agent(desk, reader.id), task)
    assert _by_person(_people(writer, path)) == {reader.id: (1, 0)}


def test_without_people_the_answer_is_the_counters_alone(desk: Desk) -> None:
    _scene(desk)
    plain = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts")
    assert plain.status_code == 200, plain.text
    assert "people" not in plain.json()
    asked = _people(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks/counts")
    assert {key: value for key, value in asked.items() if key != "people"} == plain.json()


def test_the_people_take_every_filter(desk: Desk) -> None:
    _scene(desk)
    admin, writer = desk.scene.admin, desk.scene.writer
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    assert _by_person(_people(writer, path, urgency="urgent")) == {writer.id: (1, 0)}
    assert _by_person(_people(writer, path, state="working")) == {admin.id: (1, 1)}
    assert _by_person(_people(writer, path, assignee=admin.id)) == {admin.id: (1, 0)}
    assert _by_person(_people(writer, path, status="completed")) == {}
    assert _by_person(_people(writer, path, status="todo"))[writer.id] == (4, 0)
    assert _by_person(_people(writer, path, wg=desk.wg))[writer.id] == (4, 0)
    # the hub part of a query is one more filter
    query = '{"where":{"field":"priority","op":"=","value":"urgent"}}'
    assert _by_person(_people(writer, path, query=query)) == {writer.id: (1, 0)}


def test_the_people_are_complete_beyond_a_page_of_the_list(desk: Desk) -> None:
    """More open tasks of one person than one page of a list holds (`LIST_DEFAULT`): the count names all of them."""
    writer = desk.scene.writer
    for _ in range(read.LIST_DEFAULT + 3):
        _capture(desk, writer)
    listed = writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks?order=activity")
    assert len(listed.json()["tasks"]) == read.LIST_DEFAULT
    assert listed.json()["next_before"] is not None
    assert _by_person(_people(writer, f"/v1/orgs/{desk.org}/tasks/counts")) == {writer.id: (read.LIST_DEFAULT + 3, 0)}


def test_more_people_than_an_answer_names(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _scene(desk)
    monkeypatch.setattr(people, "PEOPLE_MAX", 2)
    body = _people(desk.scene.writer, f"/v1/orgs/{desk.org}/tasks/counts")
    assert body["people"]["complete"] is False
    assert [item["person_id"] for item in body["people"]["items"]] == [desk.scene.writer.id, desk.scene.admin.id]


def test_only_the_readable_workgroups_count(desk: Desk) -> None:
    admin, writer = desk.scene.admin, desk.scene.writer
    _capture(desk, writer)
    hidden = _hidden_wg(desk)
    _capture(desk, admin, wg=hidden)
    _capture(desk, admin, wg=hidden)
    assert _by_person(_people(writer, f"/v1/orgs/{desk.org}/tasks/counts")) == {writer.id: (1, 0)}
    assert _by_person(_people(writer, "/v1/me/tasks/counts")) == {writer.id: (1, 0)}
    assert _by_person(_people(admin, f"/v1/orgs/{desk.org}/tasks/counts")) == {admin.id: (2, 0), writer.id: (1, 0)}
    assert _by_person(_people(admin, "/v1/me/tasks/counts", wg=[hidden])) == {admin.id: (2, 0)}
    assert _by_person(_people(admin, f"/v1/orgs/{desk.org}/tasks/counts", wg=hidden)) == {admin.id: (2, 0)}
    refused = writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts", params={"people": "1", "wg": hidden})
    assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})


def _zero(person: str) -> dict[str, Any]:
    return {"person_id": person, "open": 0, "active": 0, "by_work_state": dict.fromkeys(WORK_STATES, 0)}


def test_the_named_people_have_one_entry_each(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`members` (contracts/changes/LISTS-MEMBERS.md): the entry of `people` for each person it names, zeros for one
    without an open task - whoever the ID names -, counted from every person, not from the first `PEOPLE_MAX`; the
    counters beside it stay."""
    _scene(desk)
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    whole = _people(writer, path)
    entries = {item["person_id"]: item for item in whole["people"]["items"]}
    monkeypatch.setattr(people, "PEOPLE_MAX", 1)
    nobody = new_id()
    named = _people(writer, path, members=f"{nobody},{reader.id},{admin.id},{reader.id}")
    chosen = [entries[admin.id], entries[reader.id], _zero(nobody)]
    ordered = sorted(chosen, key=lambda item: (-item["open"], item["person_id"]))
    assert named["people"] == {"items": ordered, "complete": True}
    assert {key: value for key, value in named.items() if key != "people"} == {
        key: value for key, value in whole.items() if key != "people"
    }
    # with every filter of the request
    urgent = _people(writer, path, urgency="urgent", members=f"{writer.id},{admin.id}")
    assert _by_person(urgent) == {writer.id: (1, 0), admin.id: (0, 0)}


def test_the_named_people_read_alike_from_the_kept_counts_and_from_the_tasks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scene(desk)
    writer = desk.scene.writer
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    members = f"{writer.id},{desk.scene.reader.id},{new_id()}"
    settle_counts(desk, 200)
    used: list[bool] = []
    original = kept.counted_people

    def spy(*args: Any, **options: Any) -> Any:
        rows = original(*args, **options)
        used.append(rows is not None)
        return rows

    with monkeypatch.context() as patched:
        patched.setattr(kept, "counted_people", spy)
        from_kept = _people(writer, path, members=members)
    assert used == [True]
    with monkeypatch.context() as patched:
        patched.setattr(kept, "counted_people", lambda *_args, **_options: None)
        assert _people(writer, path, members=members) == from_kept
    assert _by_person(from_kept)[writer.id] == (4, 0)


def test_the_named_people_tell_nothing_of_what_the_caller_does_not_read(desk: Desk) -> None:
    """The open tasks of a person in a workgroup the caller does not read are not counted, so that person, an account
    of nobody and one without a task are answered alike."""
    admin, writer = desk.scene.admin, desk.scene.writer
    _capture(desk, admin, wg=_hidden_wg(desk))
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    nobody = new_id()
    named = _people(writer, path, members=f"{admin.id},{nobody}")
    assert named["people"]["items"] == [_zero(person) for person in sorted([admin.id, nobody])]
    assert _by_person(_people(admin, path, members=admin.id)) == {admin.id: (1, 0)}


@pytest.mark.parametrize("value", ["", "x", "0" * 32, ",".join(["0193000a-0000-7000-8000-00000000000a"] * 51)])
def test_malformed_members_are_refused(desk: Desk, value: str) -> None:
    path = f"/v1/orgs/{desk.org}/tasks/counts"
    params = {"people": "1", "members": value}
    response = desk.scene.writer.browser.get(path, params=params, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/members"]})


def test_members_belong_to_the_people_of_one_organization(desk: Desk) -> None:
    """Without `people=1` there is nothing `members` chooses from; the counters over every organization do not take
    it."""
    writer = desk.scene.writer
    alone = writer.browser.get(
        f"/v1/orgs/{desk.org}/tasks/counts", params={"members": writer.id}, extensions=NOT_CONTRACT
    )
    assert (alone.status_code, alone.json()["detail"]) == (400, {"pointers": ["/members"]})
    # with one of these the hub reads every task, not the counts it keeps
    query = '{"where":{"field":"priority","op":"=","value":"urgent"}}'
    for name, value in {
        "assignee": writer.id,
        "topic": "none",
        "mine": "1",
        "query": query,
        "group": "status",
    }.items():
        params = {"people": "1", "members": writer.id, name: value}
        refused = writer.browser.get(f"/v1/orgs/{desk.org}/tasks/counts", params=params, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/members"]}), name
    everywhere = writer.browser.get(
        "/v1/me/tasks/counts", params={"people": "1", "members": writer.id}, extensions=NOT_CONTRACT
    )
    assert (everywhere.status_code, everywhere.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("value", ["0", "true", "", "2"])
def test_a_malformed_people_is_refused(desk: Desk, value: str) -> None:
    for path in (f"/v1/orgs/{desk.org}/tasks/counts", "/v1/me/tasks/counts"):
        response = desk.scene.writer.browser.get(path, params={"people": value}, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/people"]}), path


def test_people_is_a_parameter_of_work_management() -> None:
    assert routes.COUNT_PARAMETERS["people"] == "work_management"
    assert routes.ORG_COUNT_PARAMETERS == {**routes.COUNT_PARAMETERS, "members": "work_management"}
    assert routes.PEOPLE == {None: False, "1": True}
    assert people.OPEN_STATUSES == ("todo", "inProgress")
    assert people.ACTIVE_STATES == ("starting", "working")


@switched_off
def test_people_is_refused_while_work_management_is_off(desk: Desk) -> None:
    """Off, `people` is no parameter of the counter routes: refused like any unknown one; the counters stay."""
    writer = desk.scene.writer
    _capture(desk, writer)
    for path in (f"/v1/orgs/{desk.org}/tasks/counts", "/v1/me/tasks/counts"):
        response = writer.browser.get(path, params={"people": "1"}, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()) == (400, {"error": "request_invalid"}), path
        plain = writer.browser.get(path)
        assert (plain.status_code, plain.json()["total"]) == (200, 1)
