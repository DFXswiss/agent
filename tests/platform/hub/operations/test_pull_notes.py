"""U-HUB-operations: the notes of tasks about a pull request (ADR-2925) - `pull.note`, `pull.note_list`, the read of the
pull request's page, the notice to the responsible task and the refusal of a plain comment, on a real PostgreSQL.

A session writes what it found about a pull request the hub keeps: the hub stores the clear facts, tells the task
responsible for the pull request once its main session ended its turn, and never sees the text."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.autofix.delivery import prompt_id
from agent_hub.coordinator import machine, texts
from agent_hub.notices import note as note_notice
from agent_hub.notices import routes as notice_routes
from agent_hub.records import notes
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from agent_runner.operations import pull_note
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_todos import HEAD, NUMBER, REPO, _ours, _overview_only, _repo
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

OTHER_HEAD = "b" * 40
PULL = {"repo": REPO, "number": NUMBER}
NOT_FOUND = {"state": "rejected", "error_code": "not_found"}
INVALID = {"state": "rejected", "error_code": "params_invalid"}


@pytest.fixture
def repo(ops: Ops) -> str:
    """The listed core repository `REPO` with the open pull request `NUMBER` at `HEAD`."""
    return _repo(ops)


@pytest.fixture
def published() -> Iterator[MemoryPublisher]:
    """A fresh in-process publisher that records every live frame."""
    recorder = MemoryPublisher()
    previous = set_publisher(recorder)
    yield recorder
    set_publisher(previous)


def _register(ops: Ops, session: str, op_type: str, **fields: Any) -> tuple[Json, Json]:
    body = ops.request(session, op_type) | fields
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def _note(ops: Ops, session: str, cls: str = "merge_blocker", **more: Any) -> tuple[Json, Json]:
    return _register(ops, session, notes.WRITE, pull_note=PULL | {"class": cls} | more)


def _written(ops: Ops, session: str, cls: str = "merge_blocker", **more: Any) -> str:
    """The ID of an accepted note."""
    _body, answer = _note(ops, session, cls, **more)
    assert answer["state"] == "accepted", answer
    return str(answer["note"]["id"])


def _list(ops: Ops, session: str, **more: Any) -> Json:
    _body, answer = _register(ops, session, notes.LIST, pull_note=PULL | more)
    assert answer["state"] == "accepted", answer
    return dict(answer["note"])


def _page(ops: Ops, actor: Any = None, *, repo: str = REPO, status: int = 200, **params: str) -> Json:
    client = (actor or ops.scene.writer).browser
    response = client.get(f"/v1/orgs/{ops.desk.org}/pulls/{repo}/{NUMBER}/notes", params=params)
    assert response.status_code == status, response.text
    return dict(response.json())


def _notices(ops: Ops, device: Any = None) -> list[Json]:
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == note_notice.KIND]


def _post(ops: Ops, key: str, session: str, covers: list[str], outcome: str = "delivered") -> Any:
    body = {"kind": note_notice.KIND, "outcome": outcome, "session_id": session, "covers": covers}
    return ops.fleet.client(ops.device).post(f"/v1/device/notices/{key}", json=body)


def _state(ops: Ops, session: str, state: str) -> None:
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)


def _outside(ops: Ops, task: str) -> str:
    """The row of the pull request in a repository the organization does not list."""
    row = new_id()
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now(), now())",
        *(row, ops.desk.org, ops.desk.wg, REPO, NUMBER, HEAD, task),
    )
    return row


def _rows(ops: Ops) -> list[tuple[Any, ...]]:
    found = ops.desk.rows(
        "SELECT id::text, class, head_sha, task_id::text, told_task_id::text, delivered_at IS NOT NULL"
        " FROM hub.pull_note ORDER BY id"
    )
    return [tuple(row) for row in found]


# ------------------------------------------------------------------------------------------------------- the writing


def test_a_note_about_another_tasks_pull_request_is_stored_and_told(
    ops: Ops, repo: str, published: MemoryPublisher
) -> None:
    owner_task, _owner = ops.session()
    _ours(ops, repo, owner_task)
    task, session = ops.session()
    published.clear()
    body, answer = _note(ops, session)
    key = body["operation_id"]
    assert answer == {
        "state": "accepted",
        "note": {"id": key, "class": "merge_blocker", "head_sha": HEAD, "told": True},
    }
    assert _rows(ops) == [(key, "merge_blocker", HEAD, task, owner_task, False)]
    assert ops.desk.rows("SELECT repo_id::text, pull_id, session_id::text, wg_id::text FROM hub.pull_note") == [
        (repo, None, session, ops.scene.wg)
    ]
    hinted = [str(item.audience.id) for item in published.items() if item.frame == notes.NOTICE_HINT]
    assert hinted == [str(ops.device.id)]


def test_the_authors_own_pull_request_and_one_without_a_task_tell_nobody(ops: Ops, repo: str) -> None:
    task, session = ops.session()
    assert _note(ops, session, "hint")[1]["note"]["told"] is False  # no responsible task
    _ours(ops, repo, task)
    assert _note(ops, session, "task_todo", head_sha=OTHER_HEAD)[1]["note"] | {"id": ""} == {
        "id": "",
        "class": "task_todo",
        "head_sha": OTHER_HEAD,
        "told": False,
    }
    _state(ops, session, "idle")
    assert _notices(ops) == []


def test_a_closed_responsible_task_is_told_nothing(ops: Ops, repo: str) -> None:
    owner_task, _owner = ops.session()
    _ours(ops, repo, owner_task)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", owner_task)
    task, session = ops.session()
    _body, answer = _note(ops, session)
    assert answer["note"]["told"] is False
    assert [(row[3], row[4]) for row in _rows(ops)] == [(task, None)]


def test_a_repetition_answers_the_note_and_writes_nothing(ops: Ops, repo: str) -> None:
    task, _owner = ops.session()
    _ours(ops, repo, task)
    _task, session = ops.session()
    body, answer = _note(ops, session, "measurement")
    again = ops.register(body)
    assert (again.status_code, again.json()) == (200, answer | {"replayed": True})
    assert len(_rows(ops)) == 1
    for other in ({"class": "hint"}, {"class": "measurement", "repo": "example-org/other"}):
        changed = ops.register(body | {"pull_note": PULL | other})
        assert (changed.status_code, changed.json()["error"]) == (409, "id_conflict"), other


def test_a_repetition_with_another_head_or_without_its_note_is_other_content(
    ops: Ops, repo: str, owner: psycopg.Connection[Any]
) -> None:
    _task, session = ops.session()
    body, answer = _note(ops, session, "hint")
    named = {"class": "hint", "head_sha": HEAD}  # the head the first registration left out and the hub kept
    again = ops.register(body | {"pull_note": PULL | named})
    assert (again.status_code, again.json()) == (200, answer | {"replayed": True})
    other = ops.register(body | {"pull_note": PULL | named | {"head_sha": OTHER_HEAD}})
    assert (other.status_code, other.json()["error"]) == (409, "id_conflict")
    owner.execute("DELETE FROM hub.pull_note WHERE id = %s", (body["operation_id"],))  # the hub itself never may
    gone = ops.register(body)
    assert (gone.status_code, gone.json()["error"]) == (409, "id_conflict")
    assert _rows(ops) == []


def test_a_repeated_list_reads_the_notes_as_of_now(ops: Ops, repo: str) -> None:
    _task, session = ops.session()
    first = _written(ops, session, "hint")
    body, answer = _register(ops, session, notes.LIST, pull_note=PULL)
    assert [note["id"] for note in answer["note"]["notes"]] == [first]
    later = _written(ops, session, "measurement")
    again = ops.register(body)
    assert again.status_code == 200, again.text
    found = again.json()
    assert (found["state"], found["replayed"]) == ("accepted", True)
    assert [note["id"] for note in found["note"]["notes"]] == sorted((first, later), reverse=True)


@pytest.mark.parametrize("op_type", sorted(notes.TYPES))
def test_a_repeated_refusal_answers_the_refusal_and_no_note(ops: Ops, repo: str, op_type: str) -> None:
    _task, session = ops.session()
    fields = {"class": "hint"} if op_type == notes.WRITE else {}
    unknown = _register(ops, session, op_type, pull_note=PULL | {"number": 999} | fields)
    unnamed = _register(ops, session, op_type)
    for (body, answer), refused in ((unknown, NOT_FOUND), (unnamed, INVALID)):
        assert answer == refused
        again = ops.register(body)
        assert (again.status_code, again.json()) == (200, refused | {"replayed": True})
    assert _rows(ops) == []


def test_a_pull_request_the_hub_does_not_keep_is_not_found(ops: Ops, repo: str) -> None:
    _task, session = ops.session()
    for op_type, fields in ((notes.WRITE, {"class": "hint"}), (notes.LIST, {})):
        for place in ({"repo": REPO, "number": 999}, {"repo": "example-org/unknown", "number": NUMBER}):
            assert _register(ops, session, op_type, pull_note=place | fields)[1] == NOT_FOUND
    _overview_only(ops, repo)
    assert _note(ops, session)[1] == NOT_FOUND
    assert _rows(ops) == []


def test_the_facts_must_be_those_of_the_type(ops: Ops, repo: str) -> None:
    _task, session = ops.session()
    assert _register(ops, session, notes.WRITE)[1] == INVALID
    assert _register(ops, session, notes.WRITE, pull_note=PULL)[1] == INVALID
    assert _register(ops, session, notes.LIST, pull_note=PULL | {"class": "hint"})[1] == INVALID
    foreign = ops.register(ops.request(session, "task.set_title") | {"pull_note": PULL | {"class": "hint"}})
    assert (foreign.status_code, foreign.json()["error"]) == (400, "request_invalid")
    assert _rows(ops) == []


def test_a_pull_request_outside_the_core_repositories_takes_notes(ops: Ops) -> None:
    owner_task, _owner = ops.session()
    _task, session = ops.session()
    row = _outside(ops, owner_task)
    key = _written(ops, session, "hint")
    assert ops.desk.rows("SELECT repo_id, pull_id::text, told_task_id::text FROM hub.pull_note") == [
        (None, row, owner_task)
    ]
    assert [note["id"] for note in _list(ops, session)["notes"]] == [key]
    outside = _page(ops)
    assert ([note["id"] for note in outside["notes"]], outside["total"]) == ([key], 1)
    with ops.hub.pool.connection() as connection:
        found = notes.place_of(connection, UUID(ops.desk.org), REPO, NUMBER, beyond=False)
    assert found is None  # while the hub does not keep them (`outside.on`)


# ------------------------------------------------------------------------------------------------------- the reading


def test_the_notes_are_read_newest_first_a_page_at_a_time(ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = ops.session()
    keys = sorted((_written(ops, session, cls) for cls in ("hint", "task_todo", "measurement")), reverse=True)
    monkeypatch.setattr(notes, "SESSION_PAGE", 2)
    first = _list(ops, session)
    assert (first["head_sha"], [note["id"] for note in first["notes"]], first["next"]) == (HEAD, keys[:2], keys[1])
    rest = _list(ops, session, before=first["next"])
    assert ([note["id"] for note in rest["notes"]], rest["next"]) == (keys[2:], None)
    whole = _page(ops)
    assert ([note["id"] for note in whole["notes"]], whole["next"]) == (keys, None)
    assert {**whole["notes"][0], "at": "", "class": ""} == {
        "id": keys[0],
        "wg_id": ops.scene.wg,
        "class": "",
        "head_sha": HEAD,
        "session_id": session,
        "task_id": task,
        "at": "",
    }
    assert [note["id"] for note in _page(ops, before=keys[0])["notes"]] == keys[1:]
    short = _page(ops, limit="2")
    assert ([note["id"] for note in short["notes"]], short["next"], short["total"]) == (keys[:2], keys[1], 3)
    monkeypatch.setattr(notes, "TOTAL_MAX", 2)
    assert _page(ops, before=keys[1])["total"] is None  # more than the hub counts, on every page


def test_the_page_is_for_members_of_the_organization(ops: Ops, repo: str) -> None:
    _task, session = ops.session()
    key = _written(ops, session)
    assert [note["id"] for note in _page(ops, ops.scene.reader)["notes"]] == [key]
    assert ops.scene.stranger.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/notes").status_code in {
        403,
        404,
    }
    _page(ops, repo="example-org/unknown", status=404)
    path = f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/notes"
    for params in ({"before": "no-id"}, {"limit": "0"}, {"limit": str(notes.PAGE + 1)}, {"limit": "9" * 5000}):
        wrong = ops.scene.reader.browser.get(path, params=params, extensions={"contract": False})
        assert wrong.status_code == 400, wrong.text


# -------------------------------------------------------------------------------------------------------- the notice


def test_the_responsible_task_gets_its_notes_once_its_turn_ended(ops: Ops, repo: str) -> None:
    owner_task, owner = ops.session()
    _ours(ops, repo, owner_task)
    _task, session = ops.session()
    keys = sorted(_written(ops, session, cls) for cls in ("merge_blocker", "hint"))
    assert _notices(ops) == []  # its session works: nothing interrupts a turn
    _state(ops, owner, "idle")
    [notice] = _notices(ops)
    text = notice.pop("text")
    assert notice == {
        "id": keys[-1],
        "kind": "note",
        "session_id": owner,
        "prompt_id": str(prompt_id(UUID(keys[-1]), UUID(owner))),
        "line": note_notice.LINE,
        "covers": keys,
        "shared": True,  # it may share its turn (ADR-5761)
    }
    assert f"{REPO}#{NUMBER}: merge_blocker, head {HEAD[:12]}" in text
    assert "pull.note_list" in text
    assert _notices(ops, ops.scene.other_device) == []  # not the session's device
    assert _post(ops, keys[-1], owner, keys, "held").json() == {"state": "open"}
    assert _post(ops, keys[-1], owner, keys[:1]).status_code == 400  # the notice's own note is not covered
    assert _post(ops, keys[-1], session, keys).status_code == 404  # not told to that task
    # the prompt starts the turn before the device reports it
    _state(ops, owner, "working")
    assert _post(ops, keys[-1], owner, keys).json() == {"state": "delivered"}
    assert _post(ops, keys[-1], owner, keys).json() == {"state": "delivered"}  # a repetition changes nothing
    assert [row[-1] for row in _rows(ops)] == [True, True]
    assert [row[3] for row in audit_rows(ops.desk, note_notice.AUDIT)] == [{"step": "delivered", "notes": 2}]
    _state(ops, owner, "idle")
    assert _notices(ops) == []
    later = _written(ops, session, "measurement")
    assert [item["covers"] for item in _notices(ops)] == [[later]]


def test_a_closed_task_and_an_older_session_get_no_notice(ops: Ops, repo: str) -> None:
    owner_task, owner = ops.session()
    _ours(ops, repo, owner_task)
    key = _written(ops, ops.session()[1])
    _state(ops, owner, "idle")
    assert len(_notices(ops)) == 1
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", owner_task)
    assert _notices(ops) == []
    assert _post(ops, key, owner, [key]).status_code == 404


def test_one_notice_carries_a_bounded_number_of_notes(ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(note_notice, "BATCH", 2)
    owner_task, owner = ops.session()
    _ours(ops, repo, owner_task)
    _task, session = ops.session()
    keys = sorted(_written(ops, session, "hint") for _ in range(3))
    _state(ops, owner, "idle")
    [first] = _notices(ops)
    assert first["covers"] == keys[:2]
    assert _post(ops, first["id"], owner, keys).status_code == 400  # no notice carries that many
    assert [row[-1] for row in _rows(ops)] == [False, False, False]
    assert _post(ops, first["id"], owner, first["covers"]).json() == {"state": "delivered"}
    assert [item["covers"] for item in _notices(ops)] == [keys[2:]]


def test_the_hint_is_the_one_of_the_notices() -> None:
    assert notes.NOTICE_HINT == notice_routes.NOTICE_HINT
    assert note_notice.BATCH == notes.SESSION_PAGE


# ------------------------------------------------------------------------------------------------- the plain comment


def test_a_plain_comment_on_a_kept_pull_request_is_refused(ops: Ops, repo: str) -> None:
    """Whatever the switches of the records say; the same text gets the same answer again, never `duplicate`: a
    refused operation holds its dedupe slot no longer (`agent_hub.operations.dedupe`)."""
    _task, session = ops.session()
    refused = INVALID | {"review_record": {"refused": "note_instead"}}
    for _ in range(2):
        body = ops.request(session, "github.comment", dedupe="the same note") | {"plain_comment": PULL}
        assert ops.register(body).json() == refused
        assert ops.state(body["operation_id"]) == "rejected"


def test_every_other_comment_is_decided_as_before(ops: Ops, repo: str) -> None:
    _task, session = ops.session()
    issue = PULL | {"number": 999}
    foreign = {"repo": "example-org/unknown", "number": NUMBER}
    assert _register(ops, session, "github.comment")[1]["state"] == "accepted"  # no note: a review, a command, …
    assert _register(ops, session, "github.comment", plain_comment=issue)[1]["state"] == "accepted"
    assert _register(ops, session, "github.comment", plain_comment=foreign)[1]["state"] == "accepted"
    _overview_only(ops, repo)
    assert _register(ops, session, "github.comment", plain_comment=PULL)[1]["state"] == "accepted"


@pytest.mark.parametrize("comments", [(101, 102), (None, None)], ids=["comments", "records"])
def test_the_coordinators_closing_comment_is_no_plain_comment(comments: tuple[int | None, ...]) -> None:
    """The device names no `plain_comment` for the text the hub orders a session to post while it does not keep the
    closing as a record: the line the device looks for is the one the hub writes."""
    order = machine.Order(UUID(int=1), machine.CLOSING, HEAD, datetime(2026, 12, 27, tzinfo=UTC), comments=comments)
    body = texts.closing_comment(order, REPO, NUMBER)
    assert pull_note.CLOSING in body.splitlines()
    assert pull_note.comment_field("github.comment", PULL | {"body": body}) == {}


def test_no_switch_turns_the_notes_off() -> None:
    assert [name for name in features.FEATURES if "note" in name.split("_")] == []
