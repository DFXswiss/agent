"""U-HUB-requests (ADR-100 amendment of 2026-12-12, the owner's decision "the hub stores no pictures"): the picture of a
check for humans of a `claude.login` or a `program.login` is no stored response; the device posts it to `POST
/v1/device/requests/{id}/picture` and the hub only relays it - the newest one per request in the unlogged
`hub.request_picture`, named as `picture` of `GET /v1/device-requests/{id}` while the request is active, gone with the
next response after its `verify`, with the end of the chain, the retirement of the device and the expiry pass.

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
from tests.platform.hub.credentials.test_device import program_device

LOGINS = ("claude.login", "program.login")
PICTURE = {"frame": 1, "image": {"width": 1, "height": 1, "data": "/9j/"}}
FIFTEEN_MINUTES = 15 * 60


@pytest.fixture(params=LOGINS)
def login(request: pytest.FixtureRequest, desk: Desk) -> str:
    """The login request kind of either program; the device runs both."""
    program_device(desk, desk.scene.device)
    return str(request.param)


def _root(desk: Desk, kind: str, **options: Any) -> str:
    envelope = desk.request(desk.scene.writer, desk.scene.device, kind, **options)
    answer = desk.send(desk.scene.writer, envelope)
    assert answer.status_code == 200, answer.text
    return str(envelope["header"]["id"])


def _picture(desk: Desk, kind: str, request_id: str, frame: int = 1, **header: Any) -> Json:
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


def _respond(desk: Desk, kind: str, client: SignedClient, request_id: str, seq: int, *, final: bool = False) -> None:
    body = {"step": "verify", "frame": seq} if not final else {"step": "done"}
    envelope = desk.response(desk.scene.device, desk.scene.writer, request_id, kind, seq=seq, final=final, body=body)
    answer = client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": envelope})
    assert answer.status_code == 200, answer.text


def _view(desk: Desk, request_id: str) -> Json:
    return dict(desk.scene.writer.browser.get(f"/v1/device-requests/{request_id}").json())


def _rows(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.world.rows("SELECT request_id::text, frame, after_seq FROM hub.request_picture ORDER BY request_id")


def test_the_picture_is_relayed_beside_the_responses_and_never_stored_as_one(
    desk: Desk, login: str, published: MemoryPublisher
) -> None:
    root = _root(desk, login)
    client = desk.client(desk.scene.device)
    assert _view(desk, root)["picture"] is None
    published.clear()
    first = _picture(desk, login, root)
    answer = _post(client, root, first)
    assert (answer.status_code, answer.json()) == (200, {})
    assert published.items() == []  # the `verify` response that follows tells the browsers
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    assert _rows(desk) == [(root, 1, 0)]
    # the `verify` of the frame keeps it; a picture not newer is answered and dropped; a newer one replaces it
    _respond(desk, login, client, root, 1)
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    assert _post(client, root, _picture(desk, login, root)).status_code == 200
    assert _view(desk, root)["picture"] == {"frame": 1, "envelope": first}
    second = _picture(desk, login, root, 2)
    assert _post(client, root, second).status_code == 200
    assert _rows(desk) == [(root, 2, 1)]
    _respond(desk, login, client, root, 2)  # the verify of frame 2
    assert _view(desk, root)["picture"] == {"frame": 2, "envelope": second}
    # the next step of the login ends the picture: it lives only while its `verify` is the newest response
    _respond(desk, login, client, root, 3)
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
def test_pictures_refused(desk: Desk, login: str, case: str, status: int, error: str) -> None:
    client = desk.client(desk.scene.device)
    kind = "github.connect" if case == "other_kind" else login
    root = _root(desk, kind)
    target = root
    envelope = _picture(desk, kind, root)
    if case == "follow_up":
        target = _root(desk, login, follows=root)
        envelope = _picture(desk, login, target)
    elif case == "final":
        envelope = _picture(desk, login, root, final=True)
    elif case == "frame_beyond":
        envelope = _picture(desk, login, root, 101)
    elif case == "other_user":
        envelope = _picture(desk, login, root, user=desk.scene.reader.id)
    elif case == "other_request":
        envelope = _picture(desk, login, root, in_reply_to=_root(desk, "mailbox.check"))
    elif case == "signer":
        envelope = desk.response(desk.scene.other_device, desk.scene.writer, root, login, body=PICTURE)
    elif case == "unknown":
        target = "01930000-0000-7000-8000-00000000dead"
    elif case == "ended":
        _respond(desk, login, client, root, 1, final=True)
    answer = _post(client, target, envelope)
    assert (answer.status_code, answer.json()) == (status, {"error": error})
    assert _rows(desk) == []


def _relayed(desk: Desk, login: str) -> tuple[str, SignedClient]:
    root = _root(desk, login)
    client = desk.client(desk.scene.device)
    assert _post(client, root, _picture(desk, login, root)).status_code == 200
    assert len(_rows(desk)) == 1
    return root, client


def test_the_end_of_the_chain_removes_the_picture(desk: Desk, login: str) -> None:
    root, client = _relayed(desk, login)
    _respond(desk, login, client, root, 1, final=True)
    assert (desk.state(root), _rows(desk)) == ("answered", [])
    # a new root of the same slot replaces (fails) the older one, and its picture goes with it
    older, _client = _relayed(desk, login)
    _root(desk, login)
    assert (desk.state(older), _rows(desk)) == ("failed", [])


def test_the_expiry_pass_removes_the_picture_of_an_expired_request(desk: Desk, login: str) -> None:
    root, _client = _relayed(desk, login)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert _view(desk, root)["picture"] is None  # past its expiry the hub names it no more
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.drop_ended_pictures(connection, desk.hub.clock()) == 1
    assert _rows(desk) == []
    later, _client = _relayed(desk, login)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    assert jobs.expire(desk.hub.app.state.hub) == 1
    assert (desk.state(later), _rows(desk)) == ("expired", [])


def test_the_picture_stays_while_its_verify_is_the_newest_response_however_long_nobody_reads(
    desk: Desk, login: str
) -> None:
    """No watch rule: a picture nobody read for minutes is still handed out while its `verify` is the newest response
    of the active request (only the next response, the request's end or its expiry remove it)."""
    root, client = _relayed(desk, login)
    _respond(desk, login, client, root, 1)
    desk.hub.clock.advance(121)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.drop_ended_pictures(connection, desk.hub.clock()) == 0
    assert _view(desk, root)["picture"]["frame"] == 1
    desk.hub.clock.advance(10 * 60)  # still within the request's 15 minutes, read again much later
    assert jobs.expire(desk.hub.app.state.hub) == 0
    assert _view(desk, root)["picture"]["frame"] == 1
    assert _rows(desk) == [(root, 1, 0)]


def test_a_retired_device_takes_the_pictures_of_its_requests_with_it(desk: Desk, login: str) -> None:
    root, _client = _relayed(desk, login)
    with desk.hub.pool.connection() as connection, connection.transaction():
        failed = store.fail_device(connection, UUID(desk.scene.device.id))
    assert [str(row.id) for row in failed] == [root]
    assert _rows(desk) == []
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert store.fail_device(connection, UUID(desk.scene.device.id)) == []  # nothing open any more
