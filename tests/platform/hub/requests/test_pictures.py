"""U-HUB-requests (ADR-100 amendment of 2026-12-12, the owner's decision "the hub stores no pictures"): the picture of a
check for humans of a `claude.login` is no stored response; the device posts it to `POST
/v1/device/requests/{id}/picture` and the hub only relays it - the newest one per request in the unlogged
`hub.request_picture`, named as `picture` of `GET /v1/device-requests/{id}` while the request is active, gone with the
next response after its `verify`, with the end of the chain, the retirement of the device, when nobody watches it any
more (`WATCH_SECONDS` without a read of the requester) and the expiry pass.

Against the real PostgreSQL of the hub harness, with sealed envelopes of the device and the user.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.requests import jobs, store
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials.support import Desk, Json

LOGIN = "claude.login"
PICTURE = {"frame": 1, "image": {"width": 1, "height": 1, "data": "/9j/"}}
FIFTEEN_MINUTES = 15 * 60


def _root(desk: Desk, kind: str = LOGIN, **options: Any) -> str:
    envelope = desk.request(desk.scene.writer, desk.scene.device, kind, **options)
    answer = desk.send(desk.scene.writer, envelope)
    assert answer.status_code == 200, answer.text
    return str(envelope["header"]["id"])


def _picture(desk: Desk, request_id: str, frame: int = 1, kind: str = LOGIN, **header: Any) -> Json:
    """The picture's envelope as the runner seals it: a response with `seq` = frame, not final."""
    return desk.response(
        desk.scene.device,
        desk.scene.writer,
        request_id,
        kind,
        seq=frame,
        body={**PICTURE, "frame": frame},
        header=header,
    )


def _post(client: SignedClient, request_id: str, envelope: Json, **options: Any) -> Any:
    return client.post(f"/v1/device/requests/{request_id}/picture", json={"envelope": envelope}, **options)


def _respond(desk: Desk, client: SignedClient, request_id: str, seq: int, *, final: bool = False) -> None:
    body = {"step": "verify", "frame": seq} if not final else {"step": "done"}
    envelope = desk.response(desk.scene.device, desk.scene.writer, request_id, LOGIN, seq=seq, final=final, body=body)
    answer = client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": envelope})
    assert answer.status_code == 200, answer.text


def _view(desk: Desk, request_id: str) -> Json:
    return dict(desk.scene.writer.browser.get(f"/v1/device-requests/{request_id}").json())


def _rows(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT request_id::text, frame, after_seq FROM hub.request_picture ORDER BY request_id")


def test_the_picture_is_relayed_beside_the_responses_and_never_stored_as_one(
    desk: Desk, published: MemoryPublisher
) -> None:
    root = _root(desk)
    client = desk.client(desk.scene.device)
    assert _view(desk, root)["picture"] is None
    published.clear()
    first = _picture(desk, root)
    answer = _post(client, root, first)
    assert (answer.status_code, answer.json()) == (200, {})
    assert published.items() == []  # the `verify` response that follows tells the browsers
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    assert _rows(desk) == [(root, 1, 0)]
    # the `verify` of the frame keeps it; a picture not newer is answered and dropped; a newer one replaces it
    _respond(desk, client, root, 1)
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    assert _post(client, root, _picture(desk, root)).status_code == 200
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    second = _picture(desk, root, 2)
    assert _post(client, root, second).status_code == 200
    assert _rows(desk) == [(root, 2, 1)]
    _respond(desk, client, root, 2)  # the verify of frame 2
    assert _view(desk, root)["picture"] == {"frame": 2, "envelope": second}
    # the next step of the login ends the picture: it lives only while its `verify` is the newest response
    _respond(desk, client, root, 3)
    assert _view(desk, root)["picture"] is None
    assert _rows(desk) == []
    # no stored response holds a picture envelope (they are only the device's `verify` steps)
    stored = desk.world.rows("SELECT envelope FROM hub.device_response WHERE request_id = %s ORDER BY seq", root)
    assert len(stored) == 3
    assert all(first["ct"] not in row[0] and second["ct"] not in row[0] for row in stored)


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        ("other_kind", 403, "forbidden"),
        ("follow_up", 403, "forbidden"),
        ("final", 400, "header_invalid"),
        ("frame_beyond", 400, "header_invalid"),
        ("other_user", 400, "header_invalid"),
        ("other_request", 400, "header_invalid"),
        ("signer", 401, "signature_invalid"),
        ("unknown", 404, "not_found"),
        ("ended", 403, "forbidden"),
    ],
)
def test_pictures_refused(desk: Desk, case: str, status: int, error: str) -> None:
    client = desk.client(desk.scene.device)
    kind = "github.connect" if case == "other_kind" else LOGIN
    root = _root(desk, kind)
    target = root
    envelope = _picture(desk, root, kind=kind)
    if case == "follow_up":
        target = _root(desk, follows=root)
        envelope = _picture(desk, target)
    elif case == "final":
        envelope = _picture(desk, root, final=True)
    elif case == "frame_beyond":
        envelope = _picture(desk, root, 101)
    elif case == "other_user":
        envelope = _picture(desk, root, user=desk.scene.reader.id)
    elif case == "other_request":
        envelope = _picture(desk, root, in_reply_to=_root(desk, "mailbox.check"))
    elif case == "signer":
        envelope = desk.response(desk.scene.other_device, desk.scene.writer, root, LOGIN, body=PICTURE)
    elif case == "unknown":
        target = "01930000-0000-7000-8000-00000000dead"
    elif case == "ended":
        _respond(desk, client, root, 1, final=True)
    answer = _post(client, target, envelope)
    assert (answer.status_code, answer.json()) == (status, {"error": error})
    assert _rows(desk) == []


def _relayed(desk: Desk) -> tuple[str, SignedClient]:
    root = _root(desk)
    client = desk.client(desk.scene.device)
    assert _post(client, root, _picture(desk, root)).status_code == 200
    assert len(_rows(desk)) == 1
    return root, client


def test_the_end_of_the_chain_removes_the_picture(desk: Desk) -> None:
    root, client = _relayed(desk)
    _respond(desk, client, root, 1, final=True)
    assert (desk.state(root), _rows(desk)) == ("answered", [])
    # a new root of the same slot replaces (fails) the older one, and its picture goes with it
    older, _client = _relayed(desk)
    _root(desk)
    assert (desk.state(older), _rows(desk)) == ("failed", [])


def test_the_expiry_pass_removes_the_picture_of_an_expired_request(desk: Desk) -> None:
    root, _client = _relayed(desk)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert _view(desk, root)["picture"] is None  # past its expiry the hub names it no more
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.drop_ended_pictures(connection, desk.hub.clock()) == 1
    assert _rows(desk) == []
    later, _client = _relayed(desk)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert jobs.expire(desk.hub.app.state.hub) == 1
    assert (desk.state(later), _rows(desk)) == ("expired", [])


def _sweep(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection, connection.transaction():
        return store.drop_ended_pictures(connection, desk.hub.clock())


def test_a_picture_nobody_watches_any_more_goes(desk: Desk) -> None:
    root, client = _relayed(desk)
    # the requester's reads keep it watched, also across more than `WATCH_SECONDS` in all
    for _ in range(3):
        desk.hub.clock.advance(store.WATCH_SECONDS - 1)
        assert _view(desk, root)["picture"] is not None
        assert _sweep(desk) == 0
    # a newer picture is no read: it replaces the older one and keeps its `watched_at`
    desk.hub.clock.advance(store.WATCH_SECONDS - 1)
    newer = _picture(desk, root, 2)
    assert _post(client, root, newer).status_code == 200
    assert _rows(desk) == [(root, 2, 0)]
    desk.hub.clock.advance(1)
    # nobody read it for `WATCH_SECONDS`: the hub names it no more, and the next pass removes it
    assert _view(desk, root)["picture"] is None
    assert _rows(desk) == [(root, 2, 0)]
    assert _sweep(desk) == 1
    assert _rows(desk) == []
    # the next picture of the still active login is relayed again; the expiry job's pass removes an unwatched one too
    assert _post(client, root, _picture(desk, root, 3)).status_code == 200
    assert _view(desk, root)["picture"]["frame"] == 3
    desk.hub.clock.advance(store.WATCH_SECONDS)
    assert jobs.expire(desk.hub.app.state.hub) == 0
    assert (desk.state(root), _rows(desk)) == ("pending", [])  # the login itself goes on


def test_a_retired_device_takes_the_pictures_of_its_requests_with_it(desk: Desk) -> None:
    root, _client = _relayed(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        failed = store.fail_device(connection, UUID(desk.scene.device.id))
    assert [str(row.id) for row in failed] == [root]
    assert _rows(desk) == []
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.fail_device(connection, UUID(desk.scene.device.id)) == []  # nothing open any more
