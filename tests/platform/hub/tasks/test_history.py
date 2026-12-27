"""U-HUB-tasks (LISTS-HUB-PARTS): `GET /v1/tasks/{task}/history` joins the audit rows that changed a task, with the
values before them, and its sealed events `task.meta` and `task.fields`, with the event before them, newest first; and
`GET /v1/tasks/{task}/people` names each person of the task once with their roles. Every answer is checked against its
contract by the harness."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.tasks import history
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.tasks.test_tickets import _capture, _history, _link, _second_wg

PARTS = ("history", "people", "charges/people", "consumption/sessions", "consumption/workvms")


def _get(actor: Actor, path: str, **query: str) -> Any:
    response = actor.browser.get(path, params=query)
    assert response.status_code == 200, response.text
    return response.json()


def _walk(actor: Actor, path: str, key: str, limit: int) -> tuple[list[Json], list[int]]:
    """Every row over all pages of `limit`, and the size of each page; `total` is the same on every page."""
    rows: list[Json] = []
    sizes: list[int] = []
    totals: set[int] = set()
    query = {"limit": str(limit)}
    while True:
        page = _get(actor, path, **query)
        rows += page[key]
        sizes.append(len(page[key]))
        totals.add(page["total"])
        if page["next_before"] is None:
            assert totals == {len(rows)}
            return rows, sizes
        query["before"] = page["next_before"]


def _event(desk: Desk, task: str) -> None:
    writer = desk.scene.writer
    sealed = desk.scene.wg_event(writer, "task.fields", task=task, scope_id=desk.wg, wg=desk.wg)
    assert desk.scene.post(writer, sealed).status_code == 200


def _fields(desk: Desk, task: str, **values: Any) -> None:
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json=values)
    assert response.status_code == 200, response.text


@pytest.fixture
def changed(desk: Desk) -> str:
    """A captured task, one second later its urgency, then its person, two sealed `task.fields` and its end."""
    clock = desk.hub.clock
    task = _capture(desk)
    clock.advance(1)
    _fields(desk, task, urgency="high")
    clock.advance(1)
    _fields(desk, task, assignee_id=desk.scene.reader.id)
    for _ in range(2):
        clock.advance(1)
        _event(desk, task)
    clock.advance(1)
    _fields(desk, task, status="completed")
    return task


def test_the_history_names_every_change_with_the_value_before_it(desk: Desk, changed: str) -> None:
    reader = desk.scene.reader
    body = _get(reader, f"/v1/tasks/{changed}/history")
    entries = body["entries"]
    assert (body["total"], body["next_before"]) == (len(entries), None)
    said = [
        (entry["row"]["action"], entry["old"])
        if entry["source"] == "audit"
        else (entry["event"]["event"]["header"]["kind"], entry["previous"])
        for entry in entries
    ]
    first_fields = entries[3]["event"]
    assert said == [
        # the close completes the task; the row of the fields it writes right after it finds it completed
        ("task.fields", {"status": "completed", "status_id": None}),
        ("task.close", {"status": "todo"}),
        ("task.fields", first_fields),
        ("task.fields", None),
        ("task.fields", {"assignee_id": None}),
        ("task.fields", {"urgency": "normal"}),
        # at one time the event stands before the audit row
        ("task.meta", None),
        ("task.create", {}),
    ]
    # each row as the audit of the organization answers it, under the name of its source and number
    rows = {row["seq"]: row for row in _history(desk, reader, changed, "task")}
    for entry in entries:
        if entry["source"] == "audit":
            assert entry["row"] == rows[entry["row"]["seq"]]
            assert (entry["id"], entry["at"]) == (f"a{entry['row']['seq']}", entry["row"]["at"])
        else:
            assert (entry["id"], entry["at"]) == (f"e{entry['event']['scope_seq']}", entry["event"]["received_at"])


@pytest.mark.parametrize("limit", [1, 2, 3, 8])
def test_the_pages_of_the_history_are_the_whole_history(desk: Desk, changed: str, limit: int) -> None:
    reader, path = desk.scene.reader, f"/v1/tasks/{changed}/history"
    rows, sizes = _walk(reader, path, "entries", limit)
    assert rows == _get(reader, path, limit="200")["entries"]
    assert max(sizes) == limit


def test_a_change_between_two_pages_moves_no_entry(desk: Desk, changed: str) -> None:
    reader, path = desk.scene.reader, f"/v1/tasks/{changed}/history"
    whole = _get(reader, path)["entries"]
    first = _get(reader, path, limit="3")
    desk.hub.clock.advance(1)
    _event(desk, changed)
    rest = _get(reader, path, before=first["next_before"])
    assert first["entries"] + rest["entries"] == whole
    assert rest["total"] == first["total"] + 1


def test_a_page_ends_at_its_bytes_and_goes_on(desk: Desk, changed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    reader, path = desk.scene.reader, f"/v1/tasks/{changed}/history"
    whole = _get(reader, path)["entries"]
    monkeypatch.setattr(history, "PAGE_BYTES", 1)
    rows, sizes = _walk(reader, path, "entries", 200)
    assert rows == whole
    assert len(sizes) > 1
    assert min(sizes) >= 1


def test_a_value_set_too_far_back_is_absent(desk: Desk, changed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "OLDER_FIRST", 1)
    monkeypatch.setattr(history, "OLDER_MAX", 1)
    page = _get(desk.scene.reader, f"/v1/tasks/{changed}/history", limit="1")
    # the one row before it is the close, which says both; the one before the close names the person alone
    assert page["entries"][0]["old"] == {"status": "completed", "status_id": None}
    older = _get(desk.scene.reader, f"/v1/tasks/{changed}/history", limit="1", before=page["next_before"])
    assert older["entries"][0]["row"]["action"] == "task.close"
    assert older["entries"][0]["old"] == {}


def _links_of(rows: list[Json]) -> list[tuple[str, str]]:
    """The action and the other task of each link row of a history."""
    audited = [entry["row"] for entry in rows if entry["source"] == "audit"]
    return [
        (row["action"], row["detail"]["other_task_id"])
        for row in audited
        if row["action"] in ("task.link", "task.unlink")
    ]


@pytest.mark.parametrize("limit", [1, 2, 200])
def test_a_link_to_a_task_the_reader_does_not_read_is_in_no_row_total_or_cursor(
    desk: Desk, changed: str, limit: int
) -> None:
    """Links to a task of a workgroup only the admin reads, made, removed and made again: the reader's history is the
    one without them on every page, the admin sees each of their rows, and both see the link to a task both read."""
    admin, reader, clock = desk.scene.admin, desk.scene.reader, desk.hub.clock
    path = f"/v1/tasks/{changed}/history"
    secret = _capture(desk, admin, wg=_second_wg(desk))
    shared = _capture(desk)
    first = new_id()
    clock.advance(1)
    assert _link(admin, changed, secret, link=first).status_code == 200
    clock.advance(1)
    assert _link(admin, changed, shared).status_code == 200
    clock.advance(1)
    assert admin.browser.delete(f"/v1/tasks/{changed}/links/{first}").status_code == 200
    clock.advance(1)
    assert _link(admin, changed, secret).status_code == 200
    everything, _sizes = _walk(admin, path, "entries", limit)
    assert _links_of(everything) == [
        ("task.link", secret),
        ("task.unlink", secret),
        ("task.link", shared),
        ("task.link", secret),
    ]
    seen, _sizes = _walk(reader, path, "entries", limit)
    assert _links_of(seen) == [("task.link", shared)]
    assert seen == [entry for entry in everything if secret not in str(entry)]


def test_a_link_to_a_task_that_is_gone_is_in_nobody_s_history(desk: Desk, changed: str) -> None:
    """Who read it cannot be told any more, so its rows are hidden: rows and total are those from before the link."""
    admin, path = desk.scene.admin, f"/v1/tasks/{changed}/history"
    before = _get(admin, path)
    other = _capture(desk)
    assert _link(admin, changed, other).status_code == 200
    assert _get(admin, path)["total"] == before["total"] + 1
    desk.execute("DELETE FROM hub.task WHERE id = %s", other)
    assert _get(admin, path) == before


@pytest.mark.parametrize("side", ["before_task_id", "after_task_id"])
def test_a_move_beside_a_task_of_another_workgroup_names_it_to_nobody(desk: Desk, side: str) -> None:
    """A drop beside a task of a workgroup the reader does not read stands in the history without that task, for the
    reader and the admin alike; a drop beside a task of the same workgroup, which every reader reads, names it."""
    admin, reader, writer, clock = desk.scene.admin, desk.scene.reader, desk.scene.writer, desk.hub.clock
    # in this order, so that each of the two drops moves the task
    task, near = _capture(desk), _capture(desk)
    foreign = _capture(desk, writer, wg=_second_wg(desk, writer))
    assert reader.browser.get(f"/v1/tasks/{foreign}").status_code == 404
    path = f"/v1/tasks/{task}/history"
    before = _get(reader, path)["total"]
    clock.advance(1)
    _fields(desk, task, urgency="low", rank={side: foreign})
    clock.advance(1)
    _fields(desk, task, urgency="high", rank={side: near})
    page = _get(reader, path)
    assert page["total"] == before + 2
    assert [entry["row"]["detail"] for entry in page["entries"][:2]] == [
        {"urgency": "high", "rank": "moved", side: near},
        {"urgency": "low", "rank": "moved"},
    ]
    assert foreign not in str(page)
    assert _get(admin, path) == page


def test_the_people_of_a_task_with_their_roles(desk: Desk) -> None:
    writer, reader, admin = desk.scene.writer, desk.scene.reader, desk.scene.admin
    created = desk.create(writer)
    assert created.status_code == 200, created.text
    task = created.json()["task"]["task_id"]
    path = f"/v1/tasks/{task}/people"
    owner = {"user_id": writer.id, "roles": ["owner", "starter"]}
    assert _get(reader, path) == {"people": [owner], "next_before": None, "total": 1}
    _fields(desk, task, assignee_id=reader.id)
    desk.execute("UPDATE hub.session SET triggered_by = %s WHERE task_id = %s", admin.id, task)
    expected = [
        {"user_id": writer.id, "roles": ["owner"]},
        {"user_id": reader.id, "roles": ["person"]},
        {"user_id": admin.id, "roles": ["starter"]},
    ]
    assert _get(reader, path) == {"people": expected, "next_before": None, "total": 3}
    assert _walk(reader, path, "people", 1) == (expected, [1, 1, 1])
    # one person with every role stands once
    _fields(desk, task, assignee_id=writer.id)
    desk.execute("UPDATE hub.session SET triggered_by = %s WHERE task_id = %s", writer.id, task)
    everything = {"user_id": writer.id, "roles": ["owner", "person", "starter"]}
    assert _get(reader, path) == {"people": [everything], "next_before": None, "total": 1}


@pytest.mark.parametrize("part", PARTS)
def test_the_parts_of_a_task_need_its_right(desk: Desk, part: str) -> None:
    task = _capture(desk)
    outsider = desk.scene.world.user()
    desk.scene.world.join(desk.scene.draft, outsider)
    assert desk.scene.reader.browser.get(f"/v1/tasks/{task}/{part}").status_code == 200
    for actor, asked in ((outsider, task), (desk.scene.stranger, task), (desk.scene.reader, new_id())):
        response = actor.browser.get(f"/v1/tasks/{asked}/{part}")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("query", [{"limit": "0"}, {"limit": "201"}, {"before": "x"}])
def test_the_parts_of_a_task_refuse_bad_paging(desk: Desk, part: str, query: dict[str, str]) -> None:
    task = _capture(desk)
    response = desk.scene.reader.browser.get(f"/v1/tasks/{task}/{part}", params=query, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_a_cursor_of_the_history_is_none_of_another_part(desk: Desk, changed: str) -> None:
    reader = desk.scene.reader
    cursor = _get(reader, f"/v1/tasks/{changed}/history", limit="1")["next_before"]
    for part in PARTS[1:]:
        response = reader.browser.get(
            f"/v1/tasks/{changed}/{part}", params={"before": cursor}, extensions={"contract": False}
        )
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), part


def test_the_parts_of_a_task_are_read_logged(desk: Desk, hub: HubHarness) -> None:
    task, reader = _capture(desk), desk.scene.reader
    for part in PARTS:
        _get(reader, f"/v1/tasks/{task}/{part}")
    hub.flush_read_log()
    rows = desk.rows("SELECT action FROM hub.audit WHERE actor_id = %s AND task_id = %s ORDER BY seq", reader.id, task)
    assert {row[0] for row in rows} == {f"read.task.{part.replace('/', '.')}" for part in PARTS}
