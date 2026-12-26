"""What only a concurrent request reaches (ADR-1049 sections 1 and 5): an ID taken between the read and the insert, a
right or an end that changed between the first check and the lock of the milestone, and the forms of a cursor and of
a notification reference the hub refuses."""

from __future__ import annotations

import base64
import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.milestones import service
from agent_hub.notifications import view
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import new_id


def _error(response: Any) -> tuple[int, Any]:
    return response.status_code, response.json().get("error")


def test_a_milestone_id_taken_between_the_read_and_the_insert(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    milestone = board.created()
    real = service._row
    calls = {"count": 0}

    def unseen_once(connection: Any, milestone_id: Any, *, lock: bool = False) -> Any:
        calls["count"] += 1
        return None if calls["count"] == 1 else real(connection, milestone_id, lock=lock)

    monkeypatch.setattr(service, "_row", unseen_once)
    assert _error(board.create(board.scene.admin, milestone=milestone)) == (409, "id_conflict")


def test_an_item_id_taken_between_the_read_and_the_insert(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = board.scene
    milestone = board.created()
    item = board.item(scene.writer, board.created())
    real = service.stored_item
    calls = {"count": 0}

    def unseen_once(connection: Any, item_id: Any) -> Any:
        calls["count"] += 1
        return None if calls["count"] == 1 else real(connection, item_id)

    monkeypatch.setattr(service, "stored_item", unseen_once)
    assert _error(board.add_item(scene.writer, milestone, item)) == (409, "id_conflict")


def test_the_rights_and_the_end_are_checked_again_under_the_lock(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = board.scene
    milestone = board.created()
    answers = iter([True, False])
    monkeypatch.setattr(service, "is_manager", lambda *_: next(answers))
    assert _error(board.edit(scene.admin, milestone, {"responsible_id": scene.writer.id})) == (403, "forbidden")
    monkeypatch.undo()
    real = service._lock

    def cancelled_meanwhile(connection: Any, milestone_id: Any) -> service.Row:
        connection.execute(
            "UPDATE hub.milestone SET cancelled_at = %s, cancelled_by = created_by WHERE id = %s",
            (board.now(), milestone_id),
        )
        return real(connection, milestone_id)

    monkeypatch.setattr(service, "_lock", cancelled_meanwhile)
    response = board.edit(scene.admin, milestone, {"responsible_id": scene.writer.id})
    assert _error(response) == (409, "conflict")


def test_a_responsible_person_who_left_manages_no_more(board: Board) -> None:
    """The check under the lock: a responsible person whose membership ended after the route's check of `org:member`
    is no manager of a milestone of the organization any more."""
    scene = board.scene
    milestone = board.created(responsible=scene.writer)
    with board.hub.pool.connection() as connection:
        row = service.readable(connection, UUID(scene.writer.id), UUID(board.org), UUID(milestone))
        assert service.is_manager(connection, UUID(scene.writer.id), row) is True
        assert service.is_manager(connection, UUID(scene.reader.id), row) is False
    board.execute(
        "UPDATE hub.org_member SET removed_seq = 1000 WHERE org_id = %s AND principal_id = %s",
        board.org,
        scene.writer.id,
    )
    with board.hub.pool.connection() as connection:
        assert service.is_manager(connection, UUID(scene.writer.id), row) is False


def test_a_milestone_is_found_only_through_its_own_organization(board: Board) -> None:
    """A member of two organizations does not reach a milestone of one through the path of the other."""
    scene = board.scene
    milestone = board.created()
    other = scene.world.public_org(scene.writer)
    response = scene.writer.browser.get(f"/v1/orgs/{other.id}/milestones/{milestone}")
    assert _error(response) == (404, "not_found")
    assert board.show(scene.writer, milestone).status_code == 200


def test_a_session_links_only_its_own_task_and_its_link_rows(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    own, other = board.task(), board.task()
    link = board.link(other)
    actor = service.Actor(user=_uuid(scene.writer.id))
    with board.hub.pool.connection() as connection, connection.transaction():
        with pytest.raises(HubError) as refused:
            service.link_pr(
                connection,
                actor,
                _uuid(board.org),
                _uuid(milestone),
                service.PrLink(_uuid(link.wg), link.epoch, link.tag),
                now=board.now(),
                own_task=_uuid(own),
            )
        assert refused.value.code == "forbidden"
    with board.hub.pool.connection() as connection, connection.transaction():
        with pytest.raises(HubError) as refused:
            service.link_task(
                connection,
                actor,
                _uuid(board.org),
                _uuid(milestone),
                _uuid(other),
                now=board.now(),
                own_task=_uuid(own),
            )
        assert refused.value.code == "forbidden"


def _uuid(text: str) -> Any:
    from uuid import UUID  # noqa: PLC0415 - one helper

    return UUID(text)


@pytest.mark.parametrize(
    "cursor",
    [
        # valid base64url JSON of another form than the hub writes
        base64.urlsafe_b64encode(json.dumps({"at": 1, "id": "01a26af0-0000-7000-8000-000000000000"}).encode())
        .decode()
        .rstrip("="),
        base64.urlsafe_b64encode(json.dumps({"at": "x", "id": "y"}).encode()).decode().rstrip("="),
        base64.urlsafe_b64encode(b"[]").decode().rstrip("="),
    ],
)
def test_a_cursor_of_another_form_is_refused(board: Board, cursor: str) -> None:
    board.created()
    response = board.listed(board.scene.admin, cursor=cursor)
    assert response.status_code == 400
    assert response.json()["detail"]["pointers"] == ["/cursor"]


@pytest.mark.parametrize(
    "place",
    [
        [],
        {"group": 0, "at": 1},
        {"group": 0, "at": "1", "id": "a"},
        {"group": True, "at": 1, "id": "a"},
        {"group": 0, "at": 1, "id": "a", "more": 1},
    ],
)
@pytest.mark.parametrize("part", ["prs", "tasks", "items"])
def test_a_cursor_of_a_part_of_another_form_is_refused(board: Board, part: str, place: Any) -> None:
    cursor = base64.urlsafe_b64encode(json.dumps(place, separators=(",", ":"), sort_keys=True).encode()).decode()
    response = board.part(board.scene.admin, board.created(), part, cursor=cursor.rstrip("="))
    assert response.status_code == 400
    assert response.json()["detail"]["pointers"] == ["/cursor"]


@pytest.mark.parametrize(
    ("day", "at", "pointer"),
    [
        # forms ISO 8601 and `fromisoformat` know but the contract refuses (Review 1)
        ("2026-W50-1", None, "/target/day"),
        ("20261212", None, "/target/day"),
        ("2026-12-1", None, "/target/day"),
        ("2026-12-31", "T1200", "/target/time"),
        ("2026-12-31", "1200", "/target/time"),
        ("2026-12-31", "17:00:00", "/target/time"),
        ("2026-12-31", "7:00", "/target/time"),
        ("2026-12-31", "24:00", "/target/time"),
        ("2026-12-31", "12:60", "/target/time"),
    ],
)
def test_only_the_contracts_forms_of_a_target_are_taken(day: str, at: str | None, pointer: str) -> None:
    with pytest.raises(HubError) as refused:
        service.check_target(day, at, "UTC")
    assert refused.value.detail == {"pointers": [pointer]}


def test_the_contracts_forms_of_a_target_are_taken() -> None:
    found = service.check_target("2026-12-31", "23:59", "UTC")
    assert (found.day.isoformat(), found.time.isoformat() if found.time else None) == ("2026-12-31", "23:59:00")
    assert service.check_target("2026-12-31", "00:00", "UTC").time is not None


MILESTONE = "01a26af0-0000-7000-8000-000000000001"


@pytest.mark.parametrize(
    ("ref", "detail"),
    [
        (f"{MILESTONE}:1", {"milestone": MILESTONE, "seq": 1}),
        (f"{MILESTONE}:2147483647", {"milestone": MILESTONE, "seq": 2147483647}),
        (f"{MILESTONE}:2147483648", None),
        (f"{MILESTONE}:0", None),
        (f"{MILESTONE}:x", None),
        ("not-a-uuid:1", None),
        (MILESTONE, None),
        (None, None),
    ],
)
def test_the_notification_reference_of_a_milestone(ref: str | None, detail: dict[str, Any] | None) -> None:
    org = new_id()
    for kind in ("milestone.at_risk", "milestone.overdue", "milestone.reached"):
        assert view.detail(kind, ref) == detail
        expected = (
            {"kind": "org", "org": org} if detail is None else {"kind": "milestone", "org": org, "milestone": MILESTONE}
        )
        assert view.target(kind, _uuid(org), None, None, ref) == expected
