"""U-HUB-tasks (Jira-like tickets, ADR-455): the kinds `topic.fields`, `label.profile`, `view.profile` and
`task.fields` with their rights, the links between two tasks (`POST`/`GET /v1/tasks/{task}/links`,
`DELETE /v1/tasks/{task}/links/{link}`, audit `task.link`/`task.unlink` on both tasks), `imported` and the initial
ticket fields of `task.create`, and the history rows of a task through `GET /v1/orgs/{org}/audit?task=`."""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.device import pull
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.log.events import kind_rule
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.tasks import links, requests, service
from tests.platform.hub.events.support import Json, Scene
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

INITIAL = {"urgency": "normal", "assignee_id": None, "topic_id": None}
WAIT_S = 120
"""The bound of a wait for the other threads of a test (generous: a loaded machine is slow, never a reason to fail)."""


def _meta(desk: Desk, actor: Actor, task: str, wg: str | None = None) -> Json:
    scope = wg or desk.wg
    return desk.scene.wg_event(actor, "task.meta", task=task, scope_id=scope, wg=scope)


def _capture(desk: Desk, actor: Actor | None = None, wg: str | None = None, **extra: Any) -> str:
    """A captured task of `actor` (default the writer) in `wg` (default the scene's workgroup); its ID."""
    who = actor or desk.scene.writer
    task = new_id()
    body = {"task_id": task, "wg_id": wg or desk.wg, "events": [_meta(desk, who, task, wg)], **extra}
    response = who.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    return task


def _second_wg(desk: Desk, *writers: Actor) -> str:
    """A second workgroup of the organization that only the admin and `writers` (write access) read."""
    draft, admin = desk.scene.draft, desk.scene.admin
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    for writer in writers:
        draft.add("grant", admin, subject=writer.id, wg=wg, access="write")
    response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, *writers]))
    assert response.status_code == 200, response.text
    return wg


def _link(
    actor: Actor,
    task: str,
    to: str,
    kind: str = "blocks",
    *,
    link: str | None = None,
    direction: str | None = None,
    **options: Any,
) -> Any:
    body = {"link_id": link or new_id(), "to_task_id": to, "kind": kind}
    if direction is not None:
        body["direction"] = direction
    return actor.browser.post(f"/v1/tasks/{task}/links", json=body, **options)


def _links(actor: Actor, task: str) -> Any:
    return actor.browser.get(f"/v1/tasks/{task}/links")


def _history(desk: Desk, actor: Actor, task: str, action: str) -> list[Json]:
    response = actor.browser.get(f"/v1/orgs/{desk.org}/audit?task={task}&action={action}&limit=200")
    assert response.status_code == 200, response.text
    return list(response.json()["rows"])


def test_the_ticket_kinds_and_their_rights(desk: Desk) -> None:
    scene = desk.scene
    for kind in ("topic.fields", "label.profile", "view.profile"):
        ref = new_id()
        # every member writes them (org_member), like topic.profile
        for author in (scene.writer, scene.reader, scene.admin):
            response = scene.post(author, scene.org_event(author, kind, ref=ref))
            assert response.status_code == 200, (kind, response.text)
        found = scene.reader.browser.get(f"/v1/scopes/{desk.org}/events?kinds={kind}")
        assert found.status_code == 200, found.text
        assert [item["event"]["header"]["ref"] for item in found.json()["events"]] == [ref, ref, ref]
        # a stranger writes none, and the ref names the object
        by_stranger = scene.post(scene.stranger, scene.org_event(scene.stranger, kind, ref=new_id()))
        assert (by_stranger.status_code, by_stranger.json()["error"]) == (400, "author_not_writer")
        assert scene.post(scene.writer, scene.org_event(scene.writer, kind, ref="")).json()["error"] == "header_invalid"
    task = _capture(desk)
    values = scene.wg_event(scene.writer, "task.fields", task=task, scope_id=desk.wg, wg=desk.wg)
    assert scene.post(scene.writer, values).status_code == 200
    # the rule of a user's task.meta: wg_write, the task named, no session; never a device
    refused = scene.wg_event(scene.reader, "task.fields", task=task, scope_id=desk.wg, wg=desk.wg)
    assert scene.post(scene.reader, refused).json()["error"] == "author_not_writer"
    no_task = scene.wg_event(scene.writer, "task.fields", task="", scope_id=desk.wg, wg=desk.wg)
    assert scene.post(scene.writer, no_task).json()["error"] == "header_invalid"
    with pytest.raises(CryptoError, match="kind_not_allowed"):
        kind_rule("task.fields", "wg", "device")
    # runners never receive the field values of captured tasks
    assert "task.fields" not in pull.WG_KINDS
    assert "task.meta" in pull.WG_KINDS


def test_a_link_shows_on_both_tasks(desk: Desk) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    first, second = _capture(desk), _capture(desk)
    link = new_id()
    created = _link(writer, first, second, link=link)
    assert created.status_code == 200, created.text
    stored = created.json()["link"]
    assert {key: stored[key] for key in ("link_id", "from_task_id", "to_task_id", "kind", "created_by")} == {
        "link_id": link,
        "from_task_id": first,
        "to_task_id": second,
        "kind": "blocks",
        "created_by": writer.id,
    }
    assert stored["direction"] == "out"
    # one audit row on each task, seen from that task
    rows = desk.rows(
        "SELECT task_id::text, actor_id::text, target_kind, detail FROM hub.audit WHERE action = %s ORDER BY seq",
        "task.link",
    )
    detail = {"link_id": link, "kind": "blocks"}
    assert rows == [
        (first, writer.id, "task_link", {**detail, "other_task_id": second, "direction": "out"}),
        (second, writer.id, "task_link", {**detail, "other_task_id": first, "direction": "in"}),
    ]
    assert len(audit_rows(desk, "task.link")) == 2
    # both tasks list it, a reader of the workgroup as well
    out = _links(reader, first)
    assert out.status_code == 200, out.text
    assert out.json() == {"links": [stored], "next_before": None, "total": 1}
    seen_from_second = _links(reader, second).json()["links"]
    assert seen_from_second == [{**stored, "direction": "in"}]
    # a repetition answers the stored link and writes nothing
    again = _link(writer, first, second, link=link)
    assert (again.status_code, again.json()) == (200, {"link": stored})
    assert len(audit_rows(desk, "task.link")) == 2
    # other fields under the same ID, the same pair and kind under another ID
    assert _link(writer, first, second, "relates", link=link).json() == {"error": "id_conflict"}
    assert _link(writer, second, first, "blocks", link=link).json() == {"error": "id_conflict"}
    conflict = _link(writer, first, second)
    assert (conflict.status_code, conflict.json()) == (409, {"error": "conflict"})
    # mutual blocks or duplicates contradict each other; another kind is a link of its own
    mutual = _link(writer, second, first)
    assert (mutual.status_code, mutual.json()) == (409, {"error": "conflict"})
    assert _link(writer, first, second, "duplicates").status_code == 200
    assert _link(writer, second, first, "duplicates").json() == {"error": "conflict"}
    assert _link(writer, second, first, "blocks", direction="in").json() == {"error": "conflict"}
    # newest first: the duplicates link was written after the blocks link
    listed = [(item["kind"], item["direction"]) for item in _links(reader, first).json()["links"]]
    assert listed == [("duplicates", "out"), ("blocks", "out")]
    # direction in: written from the task's side, stored from the other task ("third is blocked by first")
    third = _capture(desk)
    inward = _link(writer, third, first, "blocks", direction="in")
    assert inward.status_code == 200, inward.text
    stored_in = inward.json()["link"]
    assert (stored_in["from_task_id"], stored_in["to_task_id"], stored_in["direction"]) == (first, third, "in")
    assert _links(reader, third).json()["links"] == [stored_in]
    assert {**stored_in, "direction": "out"} in _links(reader, first).json()["links"]
    repeated = _link(writer, third, first, "blocks", link=stored_in["link_id"], direction="in")
    assert (repeated.status_code, repeated.json()) == (200, {"link": stored_in})
    other_way = _link(writer, third, first, "blocks", link=stored_in["link_id"])
    assert other_way.json() == {"error": "id_conflict"}
    # relates reads the same from both tasks: the reverse pair is the same link
    assert _link(writer, first, second, "relates").status_code == 200
    reverse = _link(writer, second, first, "relates")
    assert (reverse.status_code, reverse.json()) == (409, {"error": "conflict"})
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE kind = 'relates'") == [(1,)]


def test_a_task_holds_a_bounded_number_of_links(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new link to or from a full task is refused, so `GET .../links` never cuts (ADR-086)."""
    monkeypatch.setattr(links, "LIST_MAX", 2)
    writer = desk.scene.writer
    full, one, two, three = (_capture(desk) for _ in range(4))
    assert _link(writer, full, one).status_code == 200
    assert _link(writer, two, full).status_code == 200
    quota = {"error": "quota_exceeded", "detail": {"quota": {"scope": "task", "limit": 2, "used": 2}}}
    # from the full task, and to it from a task with room
    for source, target in ((full, three), (three, full)):
        refused = _link(writer, source, target)
        assert (refused.status_code, refused.json()) == (413, quota)
    assert len(_links(writer, full).json()["links"]) == 2
    # a link that exists under another ID (here the reverse pair) is a conflict, also on the full task
    exists = _link(writer, one, full)
    assert (exists.status_code, exists.json()["error"]) == (409, "conflict")
    # a repetition of a stored link still answers it
    stored = _links(writer, full).json()["links"][0]
    again = _link(writer, stored["from_task_id"], stored["to_task_id"], stored["kind"], link=stored["link_id"])
    assert again.status_code == 200


def test_the_links_come_by_page_with_their_total(desk: Desk) -> None:
    """#2825: `limit` links older than `before`, the cursor of the next page and the number of links over all pages.
    The pages together are the whole list, in its order, also where links share their creation time."""
    writer = desk.scene.writer
    task = _capture(desk)
    for index in range(5):
        if index % 2:
            desk.hub.clock.advance(1)
        assert _link(writer, task, _capture(desk)).status_code == 200
    whole = _links(writer, task).json()
    assert (len(whole["links"]), whole["next_before"], whole["total"]) == (5, None, 5)
    seen: list[Json] = []
    sizes: list[int] = []
    params = {"limit": "2"}
    while True:
        response = writer.browser.get(f"/v1/tasks/{task}/links", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total"] == 5
        seen += page["links"]
        sizes.append(len(page["links"]))
        if page["next_before"] is None:
            break
        params = {"limit": "2", "before": page["next_before"]}
    assert (sizes, seen) == ([2, 2, 1], whole["links"])
    exact = writer.browser.get(f"/v1/tasks/{task}/links", params={"limit": "5"}).json()
    assert exact == whole


_FAR = [
    b64u_encode(b'{"at":' + b"9" * digits + b',"id":"0190f000-0000-7000-8000-000000000701"}') for digits in (100, 400)
]
"""Cursors whose time is an integer no time holds: a short one, and one longer than any cursor the hub writes."""


@pytest.mark.parametrize(
    "params",
    [
        *({"limit": value} for value in ("", "0", "201", "x", "9" * 5000)),
        *({"before": value} for value in ("", "nope", *_FAR)),
    ],
)
def test_the_links_refuse_a_bound_or_cursor_out_of_form(desk: Desk, params: dict[str, str]) -> None:
    writer = desk.scene.writer.browser
    response = writer.get(f"/v1/tasks/{_capture(desk)}/links", params=params, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_the_pair_index_still_decides_a_taken_pair(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The check before the bound (`_pair_taken`) is a courtesy of the answer: the unique pair index of `task_link`
    still refuses a taken pair as `conflict`, never as a server error, if a pair passed that check."""
    writer = desk.scene.writer
    first, second = _capture(desk), _capture(desk)
    assert _link(writer, first, second).status_code == 200
    monkeypatch.setattr(links, "_pair_taken", lambda *_args: False)
    for source, target in ((first, second), (second, first)):
        refused = _link(writer, source, target)
        assert (refused.status_code, refused.json()) == (409, {"error": "conflict"})
    assert len(_links(writer, first).json()["links"]) == 1


def test_a_link_needs_two_readable_tasks_of_one_organization(desk: Desk) -> None:
    scene = desk.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    first, second = _capture(desk), _capture(desk)
    hidden_wg = _second_wg(desk)
    hidden = _capture(desk, admin, hidden_wg)
    elsewhere = Desk(Scene.build(scene.world))
    foreign = _capture(elsewhere)
    # the other task: unknown, of another organization, or not readable by the caller
    for other in (new_id(), foreign, hidden):
        response = _link(writer, first, other)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), other
    # the task itself: unknown or not writable
    assert _link(writer, new_id(), second).status_code == 404
    assert _link(reader, first, second).status_code == 403
    assert _link(writer, hidden, first).status_code == 404  # a task the caller does not read
    # write access to either task is enough when both are readable
    shared = _capture(desk, admin, _second_wg(desk, reader))
    either = _link(reader, first, shared, "relates")
    assert either.status_code == 200, either.text
    assert _link(reader, first, shared, "duplicates", direction="in").status_code == 200
    # the same task, an unknown kind, malformed IDs
    for body, pointer in (
        ({"to_task_id": first, "kind": "blocks"}, "/to_task_id"),
        ({"to_task_id": second, "kind": "blocked-by"}, "/kind"),
        ({"to_task_id": second, "kind": "blocks", "direction": "both"}, "/direction"),
        ({"to_task_id": "task", "kind": "blocks"}, "/to_task_id"),
    ):
        response = writer.browser.post(
            f"/v1/tasks/{first}/links", json={"link_id": new_id(), **body}, extensions={"contract": False}
        )
        assert (response.status_code, response.json()["detail"]["pointers"]) == (400, [pointer]), body
    malformed = writer.browser.post(
        f"/v1/tasks/{first}/links",
        json={"link_id": "x", "to_task_id": second, "kind": "blocks"},
        extensions={"contract": False},
    )
    assert (malformed.status_code, malformed.json()["detail"]["pointers"]) == (400, ["/link_id"])
    not_v7 = writer.browser.post(
        f"/v1/tasks/{first}/links",
        json={"link_id": str(uuid4()), "to_task_id": second, "kind": "blocks"},
        extensions={"contract": False},
    )
    assert (not_v7.status_code, not_v7.json()["detail"]["pointers"]) == (400, ["/link_id"])
    unknown = writer.browser.post(
        "/v1/tasks/not-a-task/links",
        json={"link_id": new_id(), "to_task_id": second, "kind": "blocks"},
        extensions={"contract": False},
    )
    assert unknown.status_code == 404
    # the admin reads both workgroups: a link to the hidden task is listed for the admin only
    assert _link(admin, hidden, first, "relates").status_code == 200
    assert _link(admin, first, second, "relates").status_code == 200
    found = sorted(item["from_task_id"] for item in _links(admin, first).json()["links"])
    assert found == sorted([hidden, first, first, shared])
    assert [item["to_task_id"] for item in _links(writer, first).json()["links"]] == [second]
    # the total counts what the caller reads, so it names no link it leaves out (#2825)
    assert [_links(who, first).json()["total"] for who in (admin, writer)] == [4, 1]
    assert _links(writer, hidden).status_code == 404
    assert _links(writer, new_id()).status_code == 404
    assert _links(writer, "not-a-task").status_code == 404


def test_a_link_never_crosses_organizations(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The organization check stands on its own: even for a caller the rights let read and write both tasks, a task of
    another organization is unknown (`404`), and nothing is stored."""
    context: HubContext = desk.hub.app.state.hub
    writer = UUID(desk.scene.writer.id)
    first, second = _capture(desk), _capture(desk)
    foreign = _capture(Desk(Scene.build(desk.scene.world)))
    monkeypatch.setattr(rights, "can", lambda *_args, **_kwargs: True)
    with pytest.raises(HubError) as error:
        links.create(context, writer, UUID(first), link_id=UUID(new_id()), to_task_id=UUID(foreign), kind="relates")
    assert error.value.code == "not_found"
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE to_task_id = %s", foreign) == [(0,)]
    # the same rights within one organization: linked
    made = links.create(context, writer, UUID(first), link_id=UUID(new_id()), to_task_id=UUID(second), kind="relates")
    assert made["link"]["to_task_id"] == second


def test_a_task_deleted_before_the_lock_is_unknown(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task deleted after `create` read it and before it locked both rows: `404 not_found`, never the insert's
    foreign key violation (a `500`), and nothing is stored."""
    context: HubContext = desk.hub.app.state.hub
    writer = UUID(desk.scene.writer.id)
    first, second = _capture(desk), _capture(desk)
    lock = links._lock_tasks

    def deleted_first(connection: psycopg.Connection, tasks: tuple[UUID, UUID]) -> set[UUID]:
        assert desk.rows("DELETE FROM hub.task WHERE id = %s RETURNING id::text", second) == [(second,)]
        return lock(connection, tasks)

    monkeypatch.setattr(links, "_lock_tasks", deleted_first)
    with pytest.raises(HubError) as error:
        links.create(context, writer, UUID(first), link_id=UUID(new_id()), to_task_id=UUID(second), kind="relates")
    assert error.value.code == "not_found"
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE from_task_id = %s", first) == [(0,)]


def test_a_concurrent_create_of_the_same_id_for_another_pair(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two creates of one link ID for two different pairs lock different task rows: the loser's insert meets the
    primary key after its read found no row. It answers `id_conflict` (other fields), never the pair's `conflict`.
    Simulated with a row stored after the read."""
    context: HubContext = desk.hub.app.state.hub
    writer = UUID(desk.scene.writer.id)
    first, second, third, fourth = (_capture(desk) for _ in range(4))
    stored = links._stored
    calls: list[UUID] = []

    def after_the_read(connection: psycopg.Connection, link_id: UUID, lock: str = "") -> tuple[Any, ...] | None:
        # the first read (before the insert) sees nothing yet: the other create commits only afterwards
        calls.append(link_id)
        return None if len(calls) == 1 else stored(connection, link_id, lock)

    link = UUID(new_id())
    assert _link(desk.scene.writer, first, second, "relates", link=str(link)).status_code == 200
    monkeypatch.setattr(links, "_stored", after_the_read)
    with pytest.raises(HubError) as error:
        links.create(context, writer, UUID(third), link_id=link, to_task_id=UUID(fourth), kind="relates")
    assert error.value.code == "id_conflict"
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE from_task_id = %s", third) == [(0,)]
    # no row of the ID after the insert met the pair index (the pair check passed by a race): `conflict`
    monkeypatch.setattr(links, "_stored", stored)
    monkeypatch.setattr(links, "_pair_taken", lambda *_args: False)
    with pytest.raises(HubError) as error:
        links.create(context, writer, UUID(second), link_id=UUID(new_id()), to_task_id=UUID(first), kind="relates")
    assert error.value.code == "conflict"


def test_the_checks_and_the_cascade_of_the_link_table(desk: Desk) -> None:
    """Migration `0082_task_links`: a kind of the closed list, never a task to itself, and a link goes with either of
    its tasks."""
    first, second = _capture(desk), _capture(desk)
    insert = (
        "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, now())"
    )
    writer = desk.scene.writer.id
    for target, kind in ((second, "parent"), (first, "relates")):
        with desk.hub.pool.connection() as connection, pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(insert, (new_id(), desk.org, first, target, kind, writer))
    with desk.hub.pool.connection() as connection:
        connection.execute(insert, (new_id(), desk.org, first, second, "blocks", writer))
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE from_task_id = %s", first) == [(1,)]
    assert desk.rows("DELETE FROM hub.task WHERE id = %s RETURNING id::text", second) == [(second,)]
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE from_task_id = %s", first) == [(0,)]


def test_deleting_a_link(desk: Desk) -> None:
    scene = desk.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    first, second = _capture(desk), _capture(desk)
    link = _link(writer, first, second).json()["link"]["link_id"]
    path = f"/v1/tasks/{second}/links/{link}"
    # a reader of both tasks may not; a task that is not one of the link's, an unknown link: not found
    assert reader.browser.delete(path).status_code == 403
    assert writer.browser.delete(f"/v1/tasks/{_capture(desk)}/links/{link}").status_code == 404
    assert writer.browser.delete(f"/v1/tasks/{second}/links/{new_id()}").status_code == 404
    assert writer.browser.delete(f"/v1/tasks/{second}/links/not-a-link").status_code == 404
    # through either task
    deleted = writer.browser.delete(path)
    assert (deleted.status_code, deleted.json()) == (200, {"link_id": link})
    rows = desk.rows("SELECT task_id::text, detail FROM hub.audit WHERE action = 'task.unlink' ORDER BY seq")
    assert rows == [
        (first, {"link_id": link, "kind": "blocks", "other_task_id": second, "direction": "out"}),
        (second, {"link_id": link, "kind": "blocks", "other_task_id": first, "direction": "in"}),
    ]
    assert len(audit_rows(desk, "task.unlink")) == 2
    assert writer.browser.delete(path).status_code == 404
    assert _links(writer, first).json() == {"links": [], "next_before": None, "total": 0}
    # write access to one of the two tasks is enough; the route's task must be readable
    hidden = _capture(desk, admin, _second_wg(desk))
    other = _link(admin, hidden, first, "relates").json()["link"]["link_id"]
    assert writer.browser.delete(f"/v1/tasks/{hidden}/links/{other}").status_code == 404
    assert writer.browser.delete(f"/v1/tasks/{first}/links/{other}").status_code == 200
    assert desk.rows("SELECT count(*) FROM hub.task_link") == [(0,)]
    # rule E-66: both removed links are kept in row_history, selected by their org; the list stays empty
    kept = history(desk.hub.pool, "task_link", "delete")
    assert [row[1]["id"] for row in kept] == [link, other]
    assert {(row[3], row[4]) for row in kept} == {("org", desk.org)}
    assert _links(writer, first).json() == {"links": [], "next_before": None, "total": 0}
    # read on the path's task and write on the other task is enough (rights task:read + task:write)
    elsewhere = _capture(desk, admin, _second_wg(desk, reader))
    third = _link(admin, first, elsewhere, "relates").json()["link"]["link_id"]
    allowed = reader.browser.delete(f"/v1/tasks/{first}/links/{third}")
    assert (allowed.status_code, allowed.json()) == (200, {"link_id": third})


def test_the_imported_check_reads_the_audit_rows_of_one_task_by_index(desk: Desk) -> None:
    """`_was_imported` runs on every repetition of `POST /v1/tasks`: the index `audit_task` serves it, never a scan of
    the whole audit (sequential scans off, so the plan shows whether the index can be used at all)."""
    task = _capture(desk)
    with desk.hub.pool.connection() as connection:
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + service.IMPORTED_QUERY, (task,)))
    assert "audit_task" in plan, plan


def test_imported_and_the_initial_fields_of_a_new_task(desk: Desk) -> None:
    writer = desk.scene.writer
    topic = new_id()
    assert desk.scene.post(writer, desk.scene.org_event(writer, "topic.profile", ref=topic)).status_code == 200
    task = new_id()
    events = [_meta(desk, writer, task)]
    fields = {"urgency": "high", "assignee_id": desk.scene.reader.id, "topic_id": topic}
    body = {"task_id": task, "wg_id": desk.wg, "events": events, "imported": True, **fields}
    created = writer.browser.post("/v1/tasks", json=body)
    assert created.status_code == 200, created.text
    detail = {"origin": "browser", "captured": True, "imported": True, **fields}
    assert audit_rows(desk, "task.create")[-1][3] == detail
    # a repetition names the same value
    again = writer.browser.post("/v1/tasks", json=body)
    assert (again.status_code, again.json()["replayed"]) == (200, True)
    other = writer.browser.post("/v1/tasks", json={**body, "imported": False})
    assert (other.status_code, other.json()) == (409, {"error": "id_conflict"})
    # a captured task without imported: the initial defaults; a repetition with imported is another request
    plain = new_id()
    first = {"task_id": plain, "wg_id": desk.wg, "events": [_meta(desk, writer, plain)]}
    assert writer.browser.post("/v1/tasks", json=first).status_code == 200
    assert audit_rows(desk, "task.create")[-1][3] == {"origin": "browser", "captured": True, **INITIAL}
    assert writer.browser.post("/v1/tasks", json=first).status_code == 200
    assert writer.browser.post("/v1/tasks", json={**first, "imported": True}).status_code == 409
    # only a captured task is imported
    started = new_id()
    with_agent = {"task_id": started, "wg_id": desk.wg, "events": desk.task_events(writer, started), "imported": True}
    refused = writer.browser.post("/v1/tasks", json=with_agent)
    assert (refused.status_code, refused.json()["detail"]["pointers"]) == (400, ["/imported"])
    malformed = writer.browser.post(
        "/v1/tasks", json={**body, "task_id": new_id(), "imported": "yes"}, extensions={"contract": False}
    )
    assert malformed.status_code == 400


def test_the_bound_holds_for_concurrent_links(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two links to the same task at once: both creates wait for the row lock of that task and count one after the
    other, so only one fits under the bound (patched to 1)."""
    monkeypatch.setattr(links, "LIST_MAX", 1)
    context: HubContext = desk.hub.app.state.hub
    writer = UUID(desk.scene.writer.id)
    full, one, two = (_capture(desk) for _ in range(3))
    results: dict[str, str] = {}

    def link(source: str) -> None:
        try:
            links.create(context, writer, UUID(source), link_id=UUID(new_id()), to_task_id=UUID(full), kind="blocks")
            results[source] = "linked"
        except HubError as error:
            results[source] = error.code

    def blocked(watcher: Any, holder_pid: int) -> int:
        """The backends of this database blocked by a lock (PostgreSQL's own view, not a timing guess): the first
        create waits for the holder, the second one for the holder or for the first one in the queue of the row."""
        found = watcher.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> %s"
            " AND cardinality(pg_blocking_pids(pid)) > 0",
            (holder_pid,),
        ).fetchone()
        return int(found[0])

    workers = [threading.Thread(target=link, args=(source,), daemon=True) for source in (one, two)]
    # the holder and the watcher have connections of their own: the hub's pool is left whole to the two creates
    options = desk.hub.pool.kwargs
    with psycopg.connect(**options) as holder, psycopg.connect(**{**options, "autocommit": True}) as watcher:
        with holder.transaction():
            holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (full,))
            for worker in workers:
                worker.start()
            # a bounded poll of the lock table, with a generous bound for a loaded machine
            deadline = time.monotonic() + WAIT_S
            while blocked(watcher, holder.info.backend_pid) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert blocked(watcher, holder.info.backend_pid) == 2, "both creates wait for the task's row lock"
        for worker in workers:
            worker.join(timeout=WAIT_S)
    assert not any(worker.is_alive() for worker in workers)
    assert sorted(results.values()) == ["linked", "quota_exceeded"]
    assert desk.rows("SELECT count(*) FROM hub.task_link WHERE to_task_id = %s", full) == [(1,)]


def test_the_checks_of_a_task_a_session_captures_for_a_person(desk: Desk) -> None:
    """`agent_hub.tasks.requests` (ADR-351), whose audit row now carries the initial fields: a member who does not read
    the workgroup is refused, a `task.meta` without a header object is malformed, a known task ID is a conflict."""
    scene = desk.scene
    task = _capture(desk)
    row = TaskRow(UUID(task), UUID(desk.org), UUID(desk.wg), UUID(scene.writer.id), "idle", None)
    outsider = scene.world.user()
    scene.world.join(scene.draft, outsider)

    def request(person: str, task_id: str | None = None, meta: Json | None = None) -> requests.PersonRequest:
        return requests.PersonRequest(
            task_id=task_id or new_id(), assignee_id=person, meta_event=meta or _meta(desk, scene.writer, task)
        )

    asker = UUID(scene.writer.id)
    with desk.hub.pool.connection() as connection:
        assert requests.refusal(connection, request(scene.reader.id), row, asker) is None
        assert requests.refusal(connection, request(outsider.id), row, asker) == "params_invalid"
        with pytest.raises(HubError) as malformed:
            requests.check_meta(request(scene.reader.id, meta={"header": "x"}), UUID(desk.wg))
        assert malformed.value.detail == {"pointers": ["/person_request/meta_event/header"]}
        with pytest.raises(HubError) as known:
            requests.create(
                connection,
                row,
                request(scene.reader.id, task_id=task),
                operation=uuid4(),
                session=uuid4(),
                device=UUID(scene.device.id),
                owner=asker,
                now=desk.hub.clock(),
                effects=Effects(),
                switches=desk.hub.config.features,
            )
        assert known.value.code == "id_conflict"


def test_the_status_the_hub_changes_itself_reaches_the_history(desk: Desk) -> None:
    """The first prompt of a captured task (todo -> inProgress) and a prompt that reopens a closed task (completed ->
    inProgress) write `task.fields {status}` like a person's change (ADR-455 section 1); a prompt that changes no status
    writes none."""
    writer = desk.scene.writer
    task = _capture(desk)

    def statuses() -> list[Any]:
        rows = desk.rows(
            "SELECT actor_id::text, detail FROM hub.audit WHERE action = 'task.fields' AND task_id = %s ORDER BY seq",
            task,
        )
        return [(actor, detail.get("status")) for actor, detail in rows]

    assert desk.prompt(writer, task).status_code == 200
    assert statuses() == [(writer.id, "inProgress")]
    assert desk.task(task)["status"] == "inProgress"
    assert desk.prompt(writer, task).status_code == 200
    assert statuses() == [(writer.id, "inProgress")]
    assert writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"}).status_code == 200
    assert desk.prompt(writer, task).status_code == 200
    reopened = desk.task(task)
    assert (reopened["state"], reopened["status"]) == ("starting", "inProgress")
    assert statuses() == [(writer.id, "inProgress"), (writer.id, "completed"), (writer.id, "inProgress")]
    assert len(audit_rows(desk, "task.fields")) == 3


def test_the_history_of_a_task_through_the_org_audit(desk: Desk) -> None:
    scene = desk.scene
    writer, reader = scene.writer, scene.reader
    task, other = _capture(desk), _capture(desk)
    values = scene.wg_event(writer, "task.fields", task=task, scope_id=desk.wg, wg=desk.wg)
    assert scene.post(writer, values).status_code == 200
    assert writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "high"}).status_code == 200
    assert _link(writer, task, other).status_code == 200
    link = _links(writer, task).json()["links"][0]["link_id"]
    assert writer.browser.delete(f"/v1/tasks/{task}/links/{link}").status_code == 200
    assert writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"}).status_code == 200
    # the history of both clients reads the task's own actions (`action=task`: every `task.*`, ADR-455 section 1); the
    # rows of its events (`event.append`) are filtered by the task as well, though no client reads them for it
    rows = _history(desk, reader, task, "task")
    assert all(row["task_id"] == task for row in rows)
    actions = [row["action"] for row in reversed(rows)]
    # `task.watch`: the creator watches the task from its creation (ADR-906 section 9, while work management is on)
    assert actions == [
        "task.create",
        "task.watch",
        "task.fields",
        "task.link",
        "task.unlink",
        "task.close",
        "task.fields",
    ]
    assert rows[-1]["detail"] == {"origin": "browser", "captured": True, **INITIAL}
    appended = _history(desk, reader, task, "event.append")
    assert all(row["task_id"] == task for row in appended)
    assert [row["detail"]["kind"] for row in reversed(appended)] == ["task.meta", "task.fields"]
    # a member of the organization who does not read the workgroup gets none of them
    outsider = scene.world.user()
    scene.world.join(scene.draft, outsider)
    assert _history(desk, outsider, task, "task") == []
    assert _history(desk, outsider, task, "event.append") == []
