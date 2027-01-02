"""U-HUB-terminal (routes): `GET /v1/sessions/{session}/terminal/{request}` and `GET /v1/device/terminal/{request}` on a
real uvicorn server with `websockets` clients (KONZEPT E-56, ADR-544): the request's user and the addressed device are
paired, both told the session and the access the hub granted - `write` for a person who may write the task, `read`
for a reader -, and their records relayed unchanged; another user, a person without a right on the task, a session
that ended, is unknown or runs on another device, another kind, a follow-up and a closed request are refused before
anything is relayed; the audit rows carry no content. A request the person's agent signed is the person's (E-49)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub import signals
from agent_hub.crypto.ids import uuid7
from agent_hub.requests import store
from agent_hub.sessions.due import FREED_SIGNAL
from agent_hub.terminal import routes
from agent_hub.vnc import relay
from agent_runner.terminal.requests import ATTACH_HEADER, HELD_HEADER
from tests.platform.hub.conftest import HubHarness, SigningKey, contracts_registry
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.operations.test_release_records import BASE, START
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIL1zAy4DaGQwe6tcrfvuk1uhNDuVspQa3YsijqpZhV04"


@pytest.fixture
def desk(world: World) -> Desk:
    return Desk.build(world)


def _request(desk: Desk, user: Actor, session: str, *, device: Actor | None = None, **options: Any) -> str:
    window = str(uuid7())
    body = {"session": session, "window": window, "public_key": KEY}
    envelope = desk.request(user, device or desk.scene.device, "terminal.attach", body=body, **options)
    response = user.browser.post("/v1/device-requests", json={"envelope": envelope, "slot": window})
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def _connect(live: LiveHub, key: SigningKey, path: str, extra: dict[str, str] | None = None) -> ClientConnection:
    opener = ws_connect(
        f"ws://127.0.0.1:{live.port}{path}",
        additional_headers={**signed_headers(key, live.clock, path), **(extra or {})},
        open_timeout=10,
        max_size=2**20,
    )
    socket = opener.__enter__()
    live.opened.append(socket.close)
    return socket


def _device(desk: Desk, device: Actor | None = None) -> SigningKey:
    key = desk.client(device or desk.scene.device).key
    assert key is not None
    return key


def _user(user: Actor) -> SigningKey:
    key = user.browser.key
    assert key is not None
    return key


def _audit(hub: HubHarness, request_id: str) -> list[tuple[str, dict[str, Any]]]:
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT action, detail FROM hub.audit WHERE target_id = %s AND action LIKE 'terminal.%%' ORDER BY seq",
            (request_id,),
        ).fetchall()
    for action, detail in rows:
        contracts_registry().validate(f"audit/{action}.json", detail)
    return [(str(action), dict(detail)) for action, detail in rows]


def _settled(hub: HubHarness, request_id: str, count: int) -> list[tuple[str, dict[str, Any]]]:
    rows = _audit(hub, request_id)
    for _ in range(200):
        if len(rows) == count:
            break
        rows = _audit(hub, request_id)
    return rows


@pytest.mark.parametrize(("person", "access"), [("writer", "write"), ("reader", "read")])
def test_the_person_and_the_device_are_paired_with_the_access_the_hub_grants(
    hub: HubHarness, live: LiveHub, desk: Desk, person: str, access: str
) -> None:
    user = getattr(desk.scene, person)
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, user, session)
    paired = json.dumps({"type": "paired", "session": session, "access": access}, separators=(",", ":"))
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    client_end = _connect(live, _user(user), f"/v1/sessions/{session}/terminal/{request_id}")
    for end in (device_end, client_end):
        message = end.recv(timeout=10)
        assert message == paired
        contracts_registry().validate("ws/terminal/record.json", json.loads(message))
    device_end.send(b"ssh-bytes-from-the-vm")
    assert client_end.recv(timeout=10) == b"ssh-bytes-from-the-vm"
    client_end.send(b"ssh-bytes-from-the-person")
    assert device_end.recv(timeout=10) == b"ssh-bytes-from-the-person"
    client_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    rows = _settled(hub, request_id, 2)
    assert [action for action, _ in rows] == ["terminal.connect", "terminal.close"]
    assert rows[0][1] == {"session_id": session, "access": access}
    assert rows[1][1]["reason"] == "client_left"
    assert rows[1][1]["bytes"] == len(b"ssh-bytes-from-the-vm") + len(b"ssh-bytes-from-the-person")
    assert "ssh-bytes" not in json.dumps(rows)


def test_a_closed_tunnel_frees_its_session(live: LiveHub, desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once, also when the end of the device leaves first, which does not know the session."""
    freed = threading.Event()
    told: list[dict[str, Any]] = []

    def on_freed(_name: str, ids: Mapping[str, Any]) -> None:
        told.append(dict(ids))
        freed.set()

    monkeypatch.setattr(signals, "_state", {"subscribers": {FREED_SIGNAL: (on_freed,)}})
    writer = desk.scene.writer
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, writer, session)
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    client_end = _connect(live, _user(writer), f"/v1/sessions/{session}/terminal/{request_id}")
    for end in (device_end, client_end):
        end.recv(timeout=10)
    assert told == []
    device_end.close()
    with pytest.raises(ConnectionClosed):
        client_end.recv(timeout=10)
    assert freed.wait(10)
    assert told == [{"session_id": UUID(session), "bound": 0}]


def test_the_terminal_of_a_running_review_only_shows_it(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """Nobody types into a release review (`agent_hub.release.review_runs`), also not the person who may write its
    task; once it has ended the person may again."""
    writer, now = desk.scene.writer, hub.clock()
    task, session = desk.scene.start_session(desk.scene.device)
    repo = str(uuid7())
    scene = desk.scene
    values = (task, scene.org, scene.wg, repo, "security_review", BASE, "a" * 40, BASE, writer.id, now, now)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'invented-org/core', %s)",
            (repo, scene.org, now),
        )
        connection.execute(START, values)

    def access() -> str:
        request_id = _request(desk, writer, session)
        client_end = _connect(live, _user(writer), f"/v1/sessions/{session}/terminal/{request_id}")
        _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
        return str(json.loads(client_end.recv(timeout=10))["access"])

    assert access() == "read"
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'task_closed'")
    assert access() == "write"


def test_the_client_end_may_join_first(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    writer = desk.scene.writer
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, writer, session)
    client_end = _connect(live, _user(writer), f"/v1/sessions/{session}/terminal/{request_id}")
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    expected = json.dumps({"type": "paired", "session": session, "access": "write"}, separators=(",", ":"))
    assert client_end.recv(timeout=10) == expected
    assert device_end.recv(timeout=10) == expected
    device_end.close()
    with pytest.raises(ConnectionClosed):
        client_end.recv(timeout=10)
    assert _settled(hub, request_id, 2)[1][1]["reason"] == "device_left"


def _refused(live: LiveHub, key: SigningKey, path: str) -> None:
    with pytest.raises(InvalidStatus) as refused:
        _connect(live, key, path)
    assert refused.value.response.status_code == 403


def test_nobody_else_and_nothing_else_joins(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    _task, session = desk.scene.start_session(device)
    request_id = _request(desk, writer, session)
    path = f"/v1/sessions/{session}/terminal/{request_id}"
    _refused(live, _user(reader), path)  # another user's request
    _refused(live, _device(desk, desk.scene.other_device), f"/v1/device/terminal/{request_id}")  # another device
    _refused(live, _user(writer), f"/v1/sessions/not-a-session/terminal/{request_id}")
    _refused(live, _user(writer), f"/v1/sessions/{uuid7()}/terminal/{request_id}")  # an unknown session
    _refused(live, _user(writer), f"/v1/sessions/{session}/terminal/not-a-request")
    _refused(live, _device(desk), "/v1/device/terminal/not-a-request")
    _other_task, elsewhere = desk.scene.start_session(desk.scene.other_device)
    _refused(live, _user(writer), f"/v1/sessions/{elsewhere}/terminal/{request_id}")  # on another device
    vnc = desk.request(writer, device, "vnc.open", body={"kind": "login", "id": uuid7()})
    assert desk.send(writer, vnc).status_code == 200
    _refused(live, _user(writer), f"/v1/sessions/{session}/terminal/{vnc['header']['id']}")  # another kind
    _refused(live, _device(desk), f"/v1/device/terminal/{vnc['header']['id']}")
    follow = desk.request(writer, device, "terminal.attach", follows=request_id, body={"session": session})
    assert desk.send(writer, follow).status_code == 200
    _refused(live, _user(writer), f"/v1/sessions/{session}/terminal/{follow['header']['id']}")  # a follow-up
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", (session,))
    _refused(live, _user(writer), path)  # the session ended
    assert _audit(hub, request_id) == []


def _attaches(hub: HubHarness, session: str) -> int | None:
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT terminal_attaches FROM hub.session WHERE id = %s", (session,)).fetchone()
    assert row is not None
    return None if row[0] is None else int(row[0])


def _held(end: ClientConnection) -> str | None:
    """The terminal the hub says it holds the task for, in its answer to the device's join."""
    assert end.response is not None
    return end.response.headers.get(HELD_HEADER)


def test_the_hub_keeps_the_terminal_before_it_pairs_anybody(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """ADR-4681 section 8: the person waits in the tunnel; once both ends are paired the number is stored."""
    writer = desk.scene.writer
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, writer, session)
    client_end = _connect(live, _user(writer), f"/v1/sessions/{session}/terminal/{request_id}")
    path = f"/v1/device/terminal/{request_id}"
    assert _attaches(hub, session) is None
    device_end = _connect(live, _device(desk), path, {ATTACH_HEADER: f"{session}:5"})
    assert _held(device_end) == "5"  # the device learns that it is stored, and starts nothing without that
    for end in (client_end, device_end):
        assert json.loads(end.recv(timeout=10))["session"] == session
        assert _attaches(hub, session) == 5
    client_end.close()
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)
    assert _attaches(hub, session) == 5  # only a report of the session at rest ends it
    # an earlier one joins later; an older runner names none
    for extra, held in (({ATTACH_HEADER: f"{session}:4"}, "4"), (None, None)):
        joined = _connect(live, _device(desk), f"/v1/device/terminal/{_request(desk, writer, session)}", extra)
        assert _held(joined) == held
        assert _attaches(hub, session) == 5


def test_a_join_for_no_session_of_the_device_is_refused(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    writer = desk.scene.writer
    task, session = desk.scene.start_session(desk.scene.device)
    _other, elsewhere = desk.scene.start_session(desk.scene.other_device)
    request_id = _request(desk, writer, session)
    path = f"/v1/device/terminal/{request_id}"
    child = _child(hub, session)
    wrong = [f"{elsewhere}:1", f"{child}:1", f"{uuid7()}:1", f"{session}:0", f"{session}:x", f"{session}", "x:1", ""]
    for named in (*wrong, f"{session}:2147483648"):
        with pytest.raises(InvalidStatus) as refused:
            _connect(live, _device(desk), path, {ATTACH_HEADER: named})
        assert refused.value.response.status_code == 403
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", (task,))
    with pytest.raises(InvalidStatus):
        _connect(live, _device(desk), path, {ATTACH_HEADER: f"{session}:1"})
    assert [_attaches(hub, found) for found in (session, elsewhere, child)] == [None, None, None]


def test_a_person_who_lost_the_right_on_the_task_is_refused(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    reader = desk.scene.reader
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, reader, session)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", (desk.scene.wg, reader.id)
        )
    _refused(live, _user(reader), f"/v1/sessions/{session}/terminal/{request_id}")
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device_request SET state = 'answered' WHERE id = %s", (request_id,))
    _refused(live, _device(desk), f"/v1/device/terminal/{request_id}")  # closed


def test_an_open_tunnel_ends_when_the_person_loses_the_right(
    hub: HubHarness, live: LiveHub, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub checks the person's right again while the tunnel is open: a reader removed from the workgroup is cut
    off at the next check instead of keeping the tunnel until the request expires."""
    monkeypatch.setattr(routes, "RECHECK_SECONDS", 0.2)
    reader = desk.scene.reader
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, reader, session)
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    client_end = _connect(live, _user(reader), f"/v1/sessions/{session}/terminal/{request_id}")
    assert json.loads(client_end.recv(timeout=10))["access"] == "read"
    assert json.loads(device_end.recv(timeout=10))["access"] == "read"
    device_end.send(b"still-allowed")
    assert client_end.recv(timeout=10) == b"still-allowed"
    time.sleep(0.6)  # checks that find the right unchanged keep the tunnel
    device_end.send(b"still-there")
    assert client_end.recv(timeout=10) == b"still-there"
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", (desk.scene.wg, reader.id)
        )
    with pytest.raises(ConnectionClosed):
        client_end.recv(timeout=10)
    with pytest.raises(ConnectionClosed):
        device_end.recv(timeout=10)


def _child(hub: HubHarness, main: str, state: str = "working") -> str:
    """A subagent session of the main session's task on the same device."""
    child = str(uuid7())
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
            " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, %s, created_at"
            " FROM hub.session WHERE id = %s",
            (child, state, main),
        )
    return child


@pytest.mark.parametrize(("person", "access"), [("writer", "write"), ("reader", "read")])
def test_a_subagents_pane_is_paired_with_the_rights_of_its_task(
    hub: HubHarness, live: LiveHub, desk: Desk, person: str, access: str
) -> None:
    """KONZEPT E-56, change of 2026-12-04: every session of a task can be attached, a subagent's too; a writer of the
    task gets `write`, a reader `read`, as on the main session's pane."""
    user = getattr(desk.scene, person)
    _task, main = desk.scene.start_session(desk.scene.device)
    child = _child(hub, main)
    request_id = _request(desk, user, child)
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    client_end = _connect(live, _user(user), f"/v1/sessions/{child}/terminal/{request_id}")
    expected = json.dumps({"type": "paired", "session": child, "access": access}, separators=(",", ":"))
    assert client_end.recv(timeout=10) == expected
    assert device_end.recv(timeout=10) == expected
    device_end.send(b"the-subagents-pane")
    assert client_end.recv(timeout=10) == b"the-subagents-pane"
    client_end.close()
    rows = _settled(hub, request_id, 2)
    assert rows[0] == ("terminal.connect", {"session_id": child, "access": access})


def test_an_ended_subagent_or_one_of_another_task_is_refused(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """A subagent's session follows the same refusals as a main session: ended, or a task the person may not read."""
    writer, reader = desk.scene.writer, desk.scene.reader
    _task, main = desk.scene.start_session(desk.scene.device)
    ended = _child(hub, main, "stopped")
    request_id = _request(desk, writer, ended)
    _refused(live, _user(writer), f"/v1/sessions/{ended}/terminal/{request_id}")
    child = _child(hub, main)
    request_id = _request(desk, reader, child)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", (desk.scene.wg, reader.id)
        )
    _refused(live, _user(reader), f"/v1/sessions/{child}/terminal/{request_id}")
    assert _audit(hub, request_id) == []


def test_a_recheck_that_fails_closes_the_tunnel() -> None:
    """A right check that raises (the database away) closes the client end: the check fails closed."""

    closed: list[int] = []

    class End:
        async def close(self, code: int) -> None:
            closed.append(code)

    def broken() -> str | None:
        raise OSError("the pool is away")

    async def main() -> None:
        original = routes.RECHECK_SECONDS
        routes.RECHECK_SECONDS = 0.0
        try:
            await routes.rechecked(End(), broken, "write")  # type: ignore[arg-type]
            await routes.rechecked(End(), lambda: "read", "write")  # type: ignore[arg-type]
        finally:
            routes.RECHECK_SECONDS = original

    asyncio.run(main())
    assert closed == [relay.POLICY_VIOLATION, relay.POLICY_VIOLATION]


def test_a_request_of_the_persons_agent_is_the_persons(hub: HubHarness, live: LiveHub, desk: Desk) -> None:
    """E-49: the window is the person's agent tool; the hub stores its request under the person, and the person's
    access counts (unlike a screen taken over by VNC, which only the person's own identity may)."""
    writer = desk.scene.writer
    _task, session = desk.scene.start_session(desk.scene.device)
    request_id = _request(desk, writer, session)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.device_request SET envelope = jsonb_set(envelope::jsonb, '{header,user}', to_jsonb(%s::text))"
            "::text WHERE id = %s",
            (str(uuid7()), request_id),
        )
    device_end = _connect(live, _device(desk), f"/v1/device/terminal/{request_id}")
    client_end = _connect(live, _user(writer), f"/v1/sessions/{session}/terminal/{request_id}")
    assert json.loads(client_end.recv(timeout=10))["access"] == "write"
    assert json.loads(device_end.recv(timeout=10))["access"] == "write"


def test_the_pairing_message_and_the_request_lifetime() -> None:
    assert routes.paired("s", "read") == '{"type":"paired","session":"s","access":"read"}'
    assert store.TTL_BY_KIND["terminal.attach"].total_seconds() == 12 * 3600
