"""U-HUB-notifications (routes): `GET /v1/notifications` lists the caller's own rows newest first with a cursor,
`POST /v1/notifications/read` marks own rows by ID or all of them, foreign IDs change nothing, and `GET /v1/me` counts
the unread rows (03-api.md sections 4.1 and 4.9; contracts validated by the harness)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import append_audit
from agent_hub.crypto.encoding import parse_time
from agent_hub.notifications import routes
from agent_hub.push import store
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.whiteboards.support import Board

EVERY_KIND = Path(__file__).parents[4] / "contracts/fixtures/api/notifications-list.response/valid/every-kind.json"


def _notify(board: Board, count: int) -> None:
    """`count` notified workgroup entries by the writer, one second apart (the reader and the admin are notified)."""
    scene = board.scene
    for _ in range(count):
        scene.world.hub.clock.advance(1)
        board.posted(scene.writer, board.entry(scene.writer), notify=[True])


def _page(actor: Actor, **query: str) -> Any:
    response = actor.browser.get("/v1/notifications", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def _unread(actor: Actor) -> int:
    count: int = actor.browser.get("/v1/me").json()["unread_notifications"]
    return count


def test_the_list_is_the_callers_own_newest_first(board: Board) -> None:
    scene = board.scene
    _notify(board, 3)
    rows = board.rows(
        "SELECT id::text, ref FROM hub.notification WHERE recipient_id = %s ORDER BY created_at DESC, id DESC",
        scene.reader.id,
    )
    first = _page(scene.reader, limit="2")
    assert [item["notification_id"] for item in first["notifications"]] == [rows[0][0], rows[1][0]]
    second = _page(scene.reader, limit="2", before=first["next_before"])
    assert [item["notification_id"] for item in second["notifications"]] == [rows[2][0]]
    assert second["next_before"] is None
    item = first["notifications"][0]
    assert item == {
        "notification_id": rows[0][0],
        "kind": "whiteboard.entry",
        "org_id": scene.org,
        "wg_id": scene.wg,
        "task_id": None,
        "ref": rows[0][1],
        "detail": {"entry": rows[0][1]},
        "target": {"kind": "board", "level": "workgroup", "org": scene.org, "wg": scene.wg},
        "created_at": item["created_at"],
        "read_at": None,
    }
    assert _page(scene.writer) == {"notifications": [], "next_before": None}
    assert _page(board.outsider)["notifications"] == []


def test_marking_read_by_id_and_all(board: Board, hub: HubHarness) -> None:
    scene = board.scene
    _notify(board, 3)
    assert _unread(scene.reader) == 3
    mine = [item["notification_id"] for item in _page(scene.reader)["notifications"]]
    theirs = [item["notification_id"] for item in _page(scene.admin)["notifications"]]
    response = scene.reader.browser.post("/v1/notifications/read", json={"ids": [mine[0], theirs[0], new_id()]})
    # the answer is the hub's count after the marking, the number of `GET /v1/me`
    first = response.json()
    assert (response.status_code, first["unread"]) == (200, 2)
    assert _unread(scene.reader) == 2
    assert _unread(scene.admin) == 3  # a foreign ID is ignored
    read = _page(scene.reader)["notifications"]
    assert read[0]["read_at"] is not None
    assert [item["read_at"] for item in read[1:]] == [None, None]
    # `unread=1`: only the unread rows, with the cursor of the list
    unread = _page(scene.reader, unread="1", limit="1")
    assert [item["notification_id"] for item in unread["notifications"]] == [mine[1]]
    rest = _page(scene.reader, unread="1", before=unread["next_before"])
    assert ([item["notification_id"] for item in rest["notifications"]], rest["next_before"]) == ([mine[2]], None)
    marked_at = hub.clock()
    hub.clock.advance(5)
    response = scene.reader.browser.post("/v1/notifications/read", json={"all": True})
    assert (response.status_code, response.json()["unread"]) == (200, 0)
    assert response.json()["counted_at"] > first["counted_at"]
    assert _unread(scene.reader) == 0
    assert _page(scene.reader, unread="1")["notifications"] == []
    assert board.rows("SELECT read_at FROM hub.notification WHERE id = %s", mine[0]) == [(marked_at,)]  # kept


def test_the_answer_of_a_marking_counts_after_its_commit(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time of the count lies after everything the marking wrote: a notice told meanwhile, whose count a browser may
    have already, is either in the count or has a later time (`agent_hub.push.store.counted`)."""
    _notify(board, 1)
    reader, asked = board.scene.reader, "SELECT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint"
    written: list[int] = []
    append = append_audit

    def noted(connection: Any, row: Any) -> Any:
        found = append(connection, row)
        written.append(connection.execute(asked).fetchone()[0])
        return found

    monkeypatch.setattr(routes, "append_audit", noted)
    answer = reader.browser.post("/v1/notifications/read", json={"all": True}).json()
    assert answer["unread"] == 0
    assert answer["counted_at"] > written[0]
    with hub.pool.connection() as connection:
        assert store.counted(connection, UUID(str(reader.id)))[1] > answer["counted_at"]


def _audited(board: Board) -> int:
    count: int = board.rows("SELECT count(*) FROM hub.audit WHERE action = 'notification.read'")[0][0]
    return count


@pytest.mark.parametrize("lost", [False, True], ids=["the count fails", "the connection is lost"])
def test_a_marking_stands_when_the_count_after_its_commit_fails(
    board: Board, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, *, lost: bool
) -> None:
    """The marking and its audit row are committed, so the answer is a success with the count of that transaction and
    without a time; an error would tell the caller that nothing was marked."""
    _notify(board, 3)
    reader, before = board.scene.reader, _audited(board)
    first = _page(reader)["notifications"][0]["notification_id"]

    def fails(connection: Any, _user: UUID) -> tuple[int, int]:
        if lost:
            connection.close()
        raise psycopg.OperationalError("the count failed")

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger="agent_hub.notifications"):
        patched.setattr(routes, "counted", fails)
        response = reader.browser.post("/v1/notifications/read", json={"ids": [first]})
    assert (response.status_code, response.json()) == (200, {"unread": 2})
    assert (_unread(reader), _audited(board)) == (2, before + 1)
    assert "after a committed marking" in caplog.text


def test_a_marking_that_fails_before_its_commit_marks_nothing(
    board: Board, hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _notify(board, 1)
    reader, before = board.scene.reader, _audited(board)

    def fails(_connection: Any, _row: Any) -> None:
        raise psycopg.OperationalError("the audit row failed")

    context: Any = SimpleNamespace(pool=hub.pool, clock=hub.clock)
    with monkeypatch.context() as patched:
        patched.setattr(routes, "append_audit", fails)
        with pytest.raises(psycopg.OperationalError):
            routes._read(context, UUID(str(reader.id)), None, account=False)
    assert (_unread(reader), _audited(board)) == (1, before)


def test_invalid_read_bodies_are_refused(board: Board) -> None:
    bodies: list[dict[str, Any]] = [{}, {"ids": []}, {"all": False}, {"ids": [new_id()], "all": True}, {"ids": ["x"]}]
    for body in bodies:
        response = board.scene.reader.browser.post("/v1/notifications/read", json=body, extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), body
    response = board.scene.reader.browser.get(
        "/v1/notifications", params={"before": "x"}, extensions={"contract": False}
    )
    assert response.status_code == 400
    for params, pointers in (
        ({"unread": "0"}, ["/unread"]),
        ({"account": "yes"}, ["/account"]),
        ({"account": "0", "unread": "true"}, ["/account", "/unread"]),
    ):
        response = board.scene.reader.browser.get("/v1/notifications", params=params, extensions={"contract": False})
        assert (response.status_code, response.json()["detail"]["pointers"]) == (400, pointers), params


def test_the_hub_serves_detail_and_target_of_every_kind(board: Board) -> None:
    """The shared fixture (`every-kind.json`): rows of every kind, as stored, come back with the hub's detail and target
    exactly as the fixture holds them; the web client renders the same file and the agent tool prints it."""
    expected = json.loads(EVERY_KIND.read_text(encoding="utf-8"))
    reader = board.scene.reader
    with board.scene.world.hub.pool.connection() as connection:
        for item in expected["notifications"]:
            connection.execute(
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at,"
                " read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    item["notification_id"],
                    reader.id,
                    item["kind"],
                    item["org_id"],
                    item["wg_id"],
                    item["task_id"],
                    item["ref"],
                    parse_time(item["created_at"]),
                    None if item["read_at"] is None else parse_time(item["read_at"]),
                ),
            )
    assert _page(reader, account="1") == expected


def test_the_list_is_read_logged(board: Board, hub: HubHarness) -> None:
    _page(board.scene.reader)
    hub.flush_read_log()
    assert board.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.notifications'") == [(1,)]
