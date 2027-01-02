"""U-HUB-requests (R-9.1, R-4.2): device requests between a user and one device (03-api.md sections 4.10, 6.1, 5,
6.2; 02-data-model.md section 2.7; ADR-035).

Creation (eligibility, signature, idempotency), delivery, responses (`seq`, `final`, retries), the user's view, the
replacement of an active request of the same kind, follow-ups, expiry after 15 minutes with the fake clock, failure of
requests whose device is no longer eligible, the `requests` section of `GET /v1/device/state` and the live frames.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.device.features import CENTRAL_HOST
from agent_hub.requests import jobs, store
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.orgs.support import Actor, new_id

NO_CONTRACT = {"contract": False}
FIFTEEN_MINUTES = 15 * 60


def _send(desk: Desk, user: Actor, device: Actor, kind: str = "github.connect", **options: Any) -> str:
    envelope = desk.request(user, device, kind, **options)
    response = desk.send(user, envelope)
    assert response.status_code == 200, response.text
    assert response.json() == {"request_id": envelope["header"]["id"], "state": "pending"}
    return str(envelope["header"]["id"])


def _respond(client: SignedClient, request_id: str, envelope: Json, **options: Any) -> Any:
    return client.post(f"/v1/device/requests/{request_id}/responses", json={"envelope": envelope}, **options)


def _requests(client: SignedClient) -> list[str]:
    return [item["request_id"] for item in client.get("/v1/device/state").json()["requests"]]


def _expire(desk: Desk) -> int:
    return jobs.expire(desk.hub.app.state.hub)


def test_create_deliver_respond_answer(desk: Desk, published: MemoryPublisher) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _send(desk, writer, device)
    assert [(item.frame, str(item.audience.id), dict(item.data)) for item in published.items()] == [
        ("request", device.id, {"request_id": request_id})
    ]
    client = desk.client(device)
    assert _requests(client) == [request_id]
    fetched = client.get(f"/v1/device/requests/{request_id}")
    assert fetched.status_code == 200
    assert fetched.json()["envelope"]["header"]["id"] == request_id
    assert desk.state(request_id) == "delivered"
    assert client.get(f"/v1/device/requests/{request_id}").status_code == 200
    published.clear()
    first = desk.response(device, writer, request_id, seq=1)
    assert _respond(client, request_id, first).json() == {}
    assert desk.state(request_id) == "delivered"
    second = desk.response(device, writer, request_id, seq=2, final=True, body={"step": "done"})
    assert _respond(client, request_id, second).status_code == 200
    assert desk.state(request_id) == "answered"
    frames = [(item.frame, item.audience.kind, str(item.audience.id), dict(item.data)) for item in published.items()]
    assert frames == [
        ("device_response", "user", writer.id, {"request_id": request_id, "seq": 1}),
        ("device_response", "user", writer.id, {"request_id": request_id, "seq": 2}),
    ]
    view = writer.browser.get(f"/v1/device-requests/{request_id}").json()
    assert view["state"] == "answered"
    assert view["kind"] == "github.connect"
    assert view["device_id"] == device.id
    assert view["expires_at"] == "2026-11-21T12:15:00.123Z"
    assert [item["envelope"] for item in view["responses"]] == [first, second]
    assert [item["seq"] for item in view["responses"]] == [1, 2]
    assert _requests(client) == []
    actions = [
        row[0]
        for row in desk.world.rows("SELECT action FROM hub.audit WHERE action LIKE 'device_request.%%' ORDER BY seq")
    ]
    assert actions == ["device_request.pending", "device_request.delivered", "device_request.answered"]
    [(actor_kind, actor_id, device_id, target_kind, target_id, detail)] = desk.audit("device_request.pending")
    assert (actor_kind, str(actor_id), str(device_id), target_kind, target_id) == (
        "user",
        writer.id,
        device.id,
        "device_request",
        request_id,
    )
    assert detail == {"kind": "github.connect", "error_code": None}


def test_retries_and_conflicts(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    envelope = desk.request(writer, device)
    assert desk.send(writer, envelope).json()["state"] == "pending"
    replay = desk.send(writer, envelope)
    assert replay.json() == {"request_id": envelope["header"]["id"], "state": "pending", "replayed": True}
    other = desk.request(writer, device, request_id=envelope["header"]["id"], body={"note": "other"})
    assert desk.send(writer, other).json() == {"error": "id_conflict"}
    foreign = desk.request(desk.scene.reader, device, request_id=envelope["header"]["id"])
    assert desk.send(desk.scene.reader, foreign).json() == {"error": "id_conflict"}
    assert len(desk.audit("device_request.pending")) == 1


def test_response_sequence_rules(desk: Desk, published: MemoryPublisher) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _send(desk, writer, device)
    client = desk.client(device)
    gap = _respond(client, request_id, desk.response(device, writer, request_id, seq=2))
    assert gap.status_code == 409
    assert gap.json() == {"error": "seq_conflict", "detail": {"expected_seq": 1}}
    first = desk.response(device, writer, request_id, seq=1)
    assert _respond(client, request_id, first).status_code == 200
    assert desk.state(request_id) == "delivered"
    published.clear()
    assert _respond(client, request_id, first).status_code == 200
    assert published.items() == []
    changed = desk.response(device, writer, request_id, seq=1, body={"step": "other"})
    assert _respond(client, request_id, changed).json() == {"error": "seq_conflict", "detail": {"expected_seq": 2}}
    final = desk.response(device, writer, request_id, seq=2, final=True)
    assert _respond(client, request_id, final).status_code == 200
    late = desk.response(device, writer, request_id, seq=3)
    assert _respond(client, request_id, late).json() == {"error": "forbidden"}
    assert _respond(client, request_id, final).status_code == 200


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        ("in_reply_to", 400, "header_invalid"),
        ("kind", 400, "header_invalid"),
        ("user", 400, "header_invalid"),
        ("signer", 401, "signature_invalid"),
        ("other_device", 404, "not_found"),
        ("unknown", 404, "not_found"),
        ("bad_id", 404, "not_found"),
        ("form", 400, "header_invalid"),
    ],
)
def test_responses_refused(desk: Desk, case: str, status: int, error: str) -> None:
    writer, device, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    request_id = _send(desk, writer, device)
    client, target = desk.client(device), request_id
    envelope = desk.response(device, writer, request_id)
    if case == "in_reply_to":
        envelope = desk.response(device, writer, _send(desk, writer, device, "mailbox.check"))
    elif case == "kind":
        envelope = desk.response(device, writer, request_id, "claude.login")
    elif case == "user":
        envelope = desk.response(device, desk.scene.reader, request_id)
    elif case == "signer":
        envelope = desk.response(other, writer, request_id, header={"device": device.id})
    elif case == "other_device":
        client = desk.client(other)
        envelope = desk.response(other, writer, request_id)
    elif case == "unknown":
        target = new_id()
    elif case == "bad_id":
        target = "nope"
    else:
        envelope = {"header": envelope["header"], "ct": envelope["ct"]}
    response = _respond(client, target, envelope, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (status, {"error": error})


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        ("stranger_device", 403, "device_not_assigned"),
        ("unknown_device", 403, "device_not_assigned"),
        ("other_user", 403, "forbidden"),
        ("signature", 401, "signature_invalid"),
        ("form", 400, "header_invalid"),
        ("unregistered", 403, "forbidden"),
    ],
)
def test_creation_refused(desk: Desk, case: str, status: int, error: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    user = writer
    if case == "stranger_device":
        envelope = desk.request(writer, desk.stranger_device())
    elif case == "unknown_device":
        envelope = desk.request(writer, Actor(new_id(), "device", device.identity))
    elif case == "other_user":
        envelope = desk.request(desk.scene.reader, device, signer=writer)
    elif case == "signature":
        envelope = desk.request(writer, device, signer=desk.scene.reader)
    elif case == "form":
        envelope = {"header": desk.request(writer, device)["header"], "sig": "x"}
    else:
        user = desk.world.user(registered=False)
        envelope = desk.request(user, device)
    response = desk.send(user, envelope, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (status, {"error": error})
    assert desk.world.rows("SELECT 1 FROM hub.device_request") == []


def _announce(desk: Desk, device: Actor, *features: str) -> None:
    for feature in features:
        desk.world.rows(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s RETURNING id", feature, device.id
        )


@pytest.mark.parametrize("certified", [False, True])
@pytest.mark.parametrize("kind", ["claude.login", "program.login"])
def test_no_new_login_is_stored_for_a_central_executor(desk: Desk, kind: str, *, certified: bool) -> None:
    """A login runs in a work VM of a runner device: whatever login features an executor announces, the hub stores none
    for it, known by the announcement of its Linux host or by a central certificate alone, and every other request goes
    there as before. A login that runs there when the hub learns of the role is running work: its steps still arrive."""
    writer, device = desk.scene.writer, desk.scene.device
    _announce(desk, device, "subscriptions", "subscriptions.parallel", "login.program", "vnc")
    running = _send(desk, writer, device, kind)
    if certified:
        desk.world.rows(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at)"
            " VALUES (%s, 0, %s, %s) RETURNING seq",
            device.id,
            bytes(64),
            desk.hub.clock(),
        )
    else:
        _announce(desk, device, CENTRAL_HOST)
    refused = desk.send(writer, desk.request(writer, device, kind))
    assert (refused.status_code, refused.json()) == (403, {"error": "device_not_assigned"})
    assert (desk.state(running), len(_requests(desk.client(device)))) == ("pending", 1)
    step = _send(desk, writer, device, kind, follows=running, body={"code": "authorization"})
    assert desk.state(step) == "pending"
    assert desk.state(_send(desk, writer, device, "mailbox.check")) == "pending"
    # a runner device takes the login
    _announce(desk, desk.scene.other_device, "login.program")
    assert desk.state(_send(desk, writer, desk.scene.other_device, kind)) == "pending"


def test_the_user_view_is_private(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    request_id = _send(desk, writer, device)
    assert desk.scene.reader.browser.get(f"/v1/device-requests/{request_id}").json() == {"error": "not_found"}
    assert writer.browser.get(f"/v1/device-requests/{new_id()}").status_code == 404
    bad = writer.browser.get("/v1/device-requests/nope", extensions=NO_CONTRACT)
    assert bad.status_code == 404
    assert desk.client(desk.scene.other_device).get(f"/v1/device/requests/{request_id}").status_code == 404
    assert desk.client(device).get("/v1/device/requests/nope", extensions=NO_CONTRACT).status_code == 404
    assert desk.state(request_id) == "pending"


def test_a_new_request_replaces_the_active_one_of_its_kind(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    first = _send(desk, writer, device)
    follow_up = _send(desk, writer, device, follows=first)
    other_kind = _send(desk, writer, device, "credential.check")
    other_device = _send(desk, writer, desk.scene.other_device)
    second = _send(desk, writer, device)
    assert desk.state(first) == "failed"
    assert desk.state(follow_up) == "failed"
    assert desk.state(other_kind) == "pending"
    assert desk.state(other_device) == "pending"
    assert desk.state(second) == "pending"
    failed = desk.audit("device_request.failed")
    assert [(row[0], str(row[1]), row[4]) for row in failed] == [
        ("user", writer.id, first),
        ("user", writer.id, follow_up),
    ]
    assert _requests(desk.client(device)) == [other_kind, second]
    response = _respond(desk.client(device), first, desk.response(device, writer, first))
    assert response.json() == {"error": "forbidden"}


def test_roots_of_different_slots_run_side_by_side(desk: Desk, published: MemoryPublisher) -> None:
    """KOR-73, ADR-100 section 2: logins of different subscriptions (`slot`) never replace each other; a new root of
    the same slot replaces the active one; a slot sent with a follow-up is not kept."""
    writer, device = desk.scene.writer, desk.scene.device
    slots = [new_id() for _ in range(5)]

    def send(slot: str | None, **options: Any) -> str:
        envelope = desk.request(writer, device, "claude.login", **options)
        body: Json = {"envelope": envelope} if slot is None else {"envelope": envelope, "slot": slot}
        response = writer.browser.post("/v1/device-requests", json=body)
        assert response.status_code == 200, response.text
        return str(envelope["header"]["id"])

    roots = [send(slot) for slot in slots]
    unslotted = send(None)
    assert [desk.state(root) for root in roots] == ["pending"] * 5
    follow_up = send(slots[0], follows=roots[0], body={"code": "authorization"})
    assert desk.world.rows("SELECT slot FROM hub.device_request WHERE id = %s", follow_up) == [(None,)]
    stored = desk.world.rows("SELECT slot::text FROM hub.device_request WHERE id = %s", roots[1])
    assert stored == [(slots[1],)]
    published.clear()
    again = send(slots[2])
    assert desk.state(roots[2]) == "failed"
    assert [desk.state(root) for root in (roots[0], roots[1], roots[3], roots[4], unslotted, follow_up)] == [
        "pending"
    ] * 6
    assert [(item.frame, dict(item.data)) for item in published.items()] == [
        ("reconcile", {}),
        ("request", {"request_id": again}),
    ]
    second = send(None)
    assert (desk.state(unslotted), desk.state(second), desk.state(roots[0])) == ("failed", "pending", "pending")
    refused = writer.browser.post(
        "/v1/device-requests",
        json={"envelope": desk.request(writer, device, "claude.login"), "slot": "not-a-slot"},
        extensions=NO_CONTRACT,
    )
    assert refused.status_code == 400


def test_a_final_response_to_a_follow_up_answers_the_chain(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device, "claude.login")
    client = desk.client(device)
    assert _respond(client, root, desk.response(device, writer, root, "claude.login")).status_code == 200
    follow_up = _send(desk, writer, device, "claude.login", follows=root, body={"code": "authorization"})
    final = desk.response(device, writer, follow_up, "claude.login", final=True)
    assert _respond(client, follow_up, final).status_code == 200
    assert (desk.state(root), desk.state(follow_up)) == ("answered", "answered")


@pytest.mark.parametrize("case", ["unknown", "answered", "expired", "other_kind", "other_device", "nested", "foreign"])
def test_follow_ups_need_an_open_root(desk: Desk, case: str) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device, "claude.login")
    user, target, follows = writer, device, root
    if case == "unknown":
        follows = new_id()
    elif case == "answered":
        final = desk.response(device, writer, root, "claude.login", final=True)
        assert _respond(desk.client(device), root, final).status_code == 200
    elif case == "expired":
        desk.hub.clock.advance(FIFTEEN_MINUTES)
    elif case == "other_kind":
        follows = _send(desk, writer, device, "mailbox.check")
    elif case == "other_device":
        target = desk.scene.other_device
    elif case == "nested":
        follows = _send(desk, writer, device, "claude.login", follows=root)
    else:
        user = desk.scene.reader
    envelope = desk.request(user, target, "claude.login", follows=follows)
    response = desk.send(user, envelope)
    assert response.status_code == 400
    assert response.json() == {"error": "params_invalid", "detail": {"pointers": ["/envelope/header/follows"]}}


def test_expiry_after_fifteen_minutes(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device, "claude.login")
    follow_up = _send(desk, writer, device, "claude.login", follows=root)
    desk.hub.clock.advance(60)
    lone = _send(desk, writer, device, "mailbox.check")
    lone_follow_up = _send(desk, writer, device, "mailbox.check", follows=lone)
    desk.hub.clock.advance(FIFTEEN_MINUTES - 61)
    assert _expire(desk) == 0
    desk.hub.clock.advance(1)
    view = writer.browser.get(f"/v1/device-requests/{root}").json()
    assert view["state"] == "expired"
    assert desk.state(root) == "pending"
    late = _respond(desk.client(device), root, desk.response(device, writer, root, "claude.login"))
    assert late.json() == {"error": "forbidden"}
    assert _requests(desk.client(device)) == [lone, lone_follow_up]
    assert _expire(desk) == 2
    assert (desk.state(root), desk.state(follow_up)) == ("expired", "expired")
    expired = desk.audit("device_request.expired")
    assert [(row[0], row[1], row[4]) for row in expired] == [("hub", None, root), ("hub", None, follow_up)]
    desk.hub.clock.advance(59)
    assert _expire(desk) == 0
    desk.hub.clock.advance(1)
    assert _expire(desk) == 2
    assert (desk.state(lone), desk.state(lone_follow_up)) == ("expired", "expired")
    assert [job.name for job in jobs.JOBS] == ["requests.expire"]


def test_a_new_request_closes_the_users_expired_ones_first(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    first = _send(desk, writer, device)
    desk.hub.clock.advance(FIFTEEN_MINUTES)
    second = _send(desk, writer, device)
    assert (desk.state(first), desk.state(second)) == ("expired", "pending")
    assert desk.audit("device_request.failed") == []


def test_requests_of_a_device_that_lost_eligibility_fail(desk: Desk) -> None:
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    lost = _send(desk, writer, device)
    kept = _send(desk, reader, device)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.wg_access SET revoked_seq = 999 WHERE user_id = %s", (writer.id,))
    client = desk.client(device)
    assert _requests(client) == [kept]
    assert client.get(f"/v1/device/requests/{lost}").status_code == 404
    assert _expire(desk) == 1
    assert (desk.state(lost), desk.state(kept)) == ("failed", "pending")
    [(actor_kind, _actor, _device, _kind, target_id, detail)] = desk.audit("device_request.failed")
    assert (actor_kind, target_id, detail) == (
        "hub",
        lost,
        {"kind": "github.connect", "error_code": "device_not_assigned"},
    )


def test_a_racing_insert_of_the_same_id_is_an_id_conflict(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another user's request with the same ID committed between the lookup and the insert (simulated by a lookup
    that misses it)."""
    writer, reader, device = desk.scene.writer, desk.scene.reader, desk.scene.device
    first = _send(desk, writer, device)
    original = store.load

    def missing(connection: Any, request_id: Any, *, lock: bool = False) -> Any:
        return None if str(request_id) == first else original(connection, request_id, lock=lock)

    monkeypatch.setattr(store, "load", missing)
    response = desk.send(reader, desk.request(reader, device, request_id=first))
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})


def test_a_follow_up_never_outlives_its_root(desk: Desk) -> None:
    """Review M1: a follow-up expires with its root, also before the job runs."""
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device, "claude.login")
    desk.hub.clock.advance(10 * 60)
    follow_up = _send(desk, writer, device, "claude.login", follows=root)
    view = writer.browser.get(f"/v1/device-requests/{follow_up}").json()
    assert view["expires_at"] == "2026-11-21T12:15:00.123Z"
    desk.hub.clock.advance(5 * 60 + 5)
    client = desk.client(device)
    assert _requests(client) == []
    final = desk.response(device, writer, follow_up, "claude.login", final=True)
    assert _respond(client, follow_up, final).json() == {"error": "forbidden"}
    record = desk.record(writer, "claude_subscription", author=device)
    put = client.put(
        f"/v1/device/credentials/{writer.id}/claude_subscription",
        json={"record": record, "expected_version": 0, "request_id": follow_up},
    )
    assert put.json() == {"error": "forbidden"}
    assert writer.browser.get(f"/v1/device-requests/{root}").json()["state"] == "expired"
    assert _expire(desk) == 2
    assert (desk.state(root), desk.state(follow_up)) == ("expired", "expired")


def test_a_replacement_sends_a_reconcile_hint(desk: Desk, published: MemoryPublisher) -> None:
    """Review M5: the device learns at once that the replaced flow is gone."""
    writer, device = desk.scene.writer, desk.scene.device
    _send(desk, writer, device)
    published.clear()
    second = _send(desk, writer, device)
    assert [(item.frame, dict(item.data)) for item in published.items()] == [
        ("reconcile", {}),
        ("request", {"request_id": second}),
    ]


def test_kinds_outside_the_closed_list_are_refused(desk: Desk) -> None:
    """Review M2."""
    writer, device = desk.scene.writer, desk.scene.device
    response = desk.send(writer, desk.request(writer, device, "foo.bar"), extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})


def test_a_pull_status_request_is_refused(desk: Desk) -> None:
    """ADR-1316 work package P2: no device reads the state of a pull request (the hub keeps it, ADR-1137), so the kind
    `github.pull_status` left the closed list and is refused like every unknown kind (the table keeps its old rows)."""
    writer, device = desk.scene.writer, desk.scene.device
    response = desk.send(writer, desk.request(writer, device, "github.pull_status"), extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})


def test_envelopes_and_responses_within_the_contract_limits(desk: Desk) -> None:
    """Review M3: `ct` at most 349526 characters, at most 100 responses per request."""
    writer, device = desk.scene.writer, desk.scene.device
    big = desk.request(writer, device, body={"note": "x" * 300000})
    assert desk.send(writer, big, extensions=NO_CONTRACT).json() == {"error": "size_exceeded"}
    request_id = _send(desk, writer, device)
    client = desk.client(device)
    large = desk.response(device, writer, request_id, body={"step": "x" * 300000})
    assert _respond(client, request_id, large, extensions=NO_CONTRACT).json() == {"error": "size_exceeded"}
    for seq in range(1, 101):
        assert _respond(client, request_id, desk.response(device, writer, request_id, seq=seq)).status_code == 200
    extra = _respond(client, request_id, desk.response(device, writer, request_id, seq=101))
    assert (extra.status_code, extra.json()) == (400, {"error": "size_exceeded"})
    assert len(writer.browser.get(f"/v1/device-requests/{request_id}").json()["responses"]) == 100


def test_a_response_to_a_follow_up_locks_the_root_first(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    root = _send(desk, writer, device, "claude.login")
    follow_up = _send(desk, writer, device, "claude.login", follows=root)
    response = _respond(desk.client(device), follow_up, desk.response(device, writer, follow_up, "claude.login"))
    assert response.status_code == 200
    assert (desk.state(root), desk.state(follow_up)) == ("pending", "delivered")


def _stored(desk: Desk, user: Actor, device: Actor, kind: str) -> str:
    """A request of `kind` the hub took before the kind was removed (the browser API refuses it now, so the request is
    sent outside its contract)."""
    envelope = desk.request(user, device, kind)
    response = desk.send(user, envelope, extensions=NO_CONTRACT)
    assert response.status_code == 200, response.text
    return str(envelope["header"]["id"])


def test_a_stored_pull_status_request_still_ends_and_is_audited(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1316 work package P2: a `github.pull_status` request stored before the kind was removed (the hub of that
    time took it; `stored_request_kind`) is still delivered, answered, read, expired and audited on real PostgreSQL -
    only a new one is refused."""
    writer, device = desk.scene.writer, desk.scene.device
    kind = "github.pull_status"
    with monkeypatch.context() as before:  # the hub before the change
        before.setattr(store, "request_kinds", lambda switches: store.REQUEST_KINDS | {kind})
        answered = _stored(desk, writer, device, kind)
    client = desk.client(device)
    assert _requests(client) == [answered]
    assert client.get(f"/v1/device/requests/{answered}").json()["envelope"]["header"]["kind"] == kind
    refused = {"step": "failed", "code": "forbidden"}
    progress = desk.response(device, writer, answered, kind, seq=1, body=refused)
    final = desk.response(device, writer, answered, kind, seq=2, final=True, body=refused)
    assert _respond(client, answered, progress).status_code == 200
    assert _respond(client, answered, final).status_code == 200
    view = writer.browser.get(f"/v1/device-requests/{answered}").json()
    assert (view["kind"], view["state"], len(view["responses"])) == (kind, "answered", 2)
    assert view["responses"][-1]["envelope"]["header"]["kind"] == kind
    # a second one stored before the change ends without an answer
    with monkeypatch.context() as before:
        before.setattr(store, "request_kinds", lambda switches: store.REQUEST_KINDS | {kind})
        expiring = _stored(desk, writer, device, kind)
    desk.hub.clock.advance(FIFTEEN_MINUTES + 1)
    assert _expire(desk) == 1
    expired = writer.browser.get(f"/v1/device-requests/{expiring}").json()
    assert (expired["kind"], expired["state"]) == (kind, "expired")
    audited = desk.world.rows(
        "SELECT action, detail->>'kind' FROM hub.audit WHERE action LIKE 'device_request.%%' AND target_id IN (%s, %s)"
        " ORDER BY seq",
        answered,
        expiring,
    )
    assert {row[1] for row in audited} == {kind}
    ends = {"device_request.pending", "device_request.answered", "device_request.expired"}
    assert {row[0] for row in audited} >= ends
    # a new one is refused like every unknown kind
    response = desk.send(writer, desk.request(writer, device, kind), extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})


# --- a request signed by the person's agent, after its revocation (ADR-4880) ------------------------------------------


def _sent_by_agent(desk: Desk, user: Actor, request_id: str) -> TestAgent:
    """The stored request as the hub keeps one the user's agent signed: the agent is the envelope's sender (ADR-082)."""
    agent = stored_agent(desk.hub, UUID(user.id))
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.device_request SET envelope = jsonb_set(envelope::jsonb, '{header,user}', to_jsonb(%s::text))"
            "::text WHERE id = %s",
            (str(agent.agent_id), request_id),
        )
    return agent


def _may_write(desk: Desk, request_id: str) -> bool:
    """The hub lets the scene's device write the credential of the writer's `github.connect` now."""
    writer, device = UUID(desk.scene.writer.id), UUID(desk.scene.device.id)
    with desk.hub.pool.connection() as connection:
        return store.authorizes_write(
            connection, device, writer, request_id=UUID(request_id), kind="github", now=desk.hub.clock()
        )


def test_the_revocation_ends_the_requests_its_agent_signed(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    of_agent = _send(desk, writer, device)
    agent = _sent_by_agent(desk, writer, of_agent)
    of_person = _send(desk, writer, device, "credential.check")
    of_other = _send(desk, desk.scene.reader, device)
    _sent_by_agent(desk, desk.scene.reader, of_other)
    assert _requests(client) == [of_agent, of_person, of_other]
    assert writer.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code == 200
    assert [desk.state(ident) for ident in (of_agent, of_person, of_other)] == ["failed", "pending", "pending"]
    assert _requests(client) == [of_person, of_other]
    assert not _may_write(desk, of_agent)
    assert client.get(f"/v1/device/requests/{of_agent}").json() == {"error": "not_found"}
    [(actor_kind, actor_id, _device, _kind, target, detail)] = desk.audit("device_request.failed")
    assert (actor_kind, str(actor_id), target) == ("user", writer.id, of_agent)
    assert detail == {"kind": "github.connect", "error_code": "key_revoked"}


def test_a_request_stored_at_the_moment_of_the_revocation_reaches_no_device(desk: Desk) -> None:
    """The hub took the agent's request in while the revocation ran, so the row is still open afterwards: the device is
    neither told of it nor served it again, a credential it writes for it and its answer are refused, and the job closes
    it."""
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    request_id = _send(desk, writer, device)
    agent = _sent_by_agent(desk, writer, request_id)
    assert client.get(f"/v1/device/requests/{request_id}").status_code == 200  # fetched before the revocation
    assert _may_write(desk, request_id)
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET state = 'revoked', revoked_at = %s, bundle_ct = NULL WHERE id = %s",
            (desk.hub.clock(), agent.agent_id),
        )
    assert desk.state(request_id) == "delivered"
    assert _requests(client) == []
    assert client.get(f"/v1/device/requests/{request_id}").json() == {"error": "not_found"}
    assert not _may_write(desk, request_id)
    answer = desk.response(device, writer, request_id, seq=1, final=True)
    assert _respond(client, request_id, answer).status_code in (403, 404)
    assert _expire(desk) == 1
    assert desk.state(request_id) == "failed"
