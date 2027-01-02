"""U-HUB-push (sender): which notifications are pushed and with which variant, the content-free payload a browser
decrypts, the headers of RFC 8030/8291/8292, and what the answers of a push service do to a subscription."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_hub.notifications import rules
from agent_hub.push import jobs, sender, store, webpush
from agent_hub.stream import publish
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.push.test_webpush import _decrypt

ENDPOINT = "https://web.push.apple.com/QGuQ"
AUTH = bytes(range(16))


class Browser:
    """A subscribed browser: its receiving key and the stored subscription."""

    def __init__(self, hub: HubHarness, actor: Actor, endpoint: str = ENDPOINT, lang: str = "de") -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        body = {
            "endpoint": endpoint,
            "keys": {"p256dh": webpush.b64u(webpush.public_point(self.key)), "auth": webpush.b64u(AUTH)},
            "lang": lang,
        }
        response = actor.browser.post("/v1/me/push-subscriptions", json=body)
        assert response.status_code == 200, response.text
        self.id = response.json()["subscription_id"]

    def read(self, request: httpx.Request) -> dict[str, Any]:
        message: dict[str, Any] = json.loads(_decrypt(request.content, self.key, AUTH))
        return message


def _row(recipient: str, kind: str, ref: str | None = None, *, task: bool = True, org: bool = True) -> Any:
    return rules.Notification(
        id=UUID(new_id()),
        recipient_id=UUID(recipient),
        kind=kind,
        org_id=UUID(new_id()) if org else None,
        wg_id=None,
        task_id=UUID(new_id()) if task else None,
        ref=ref,
        created_at=datetime(2026, 12, 2, 12, 0),
        read_at=None,
    )


def _rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return connection.execute(query, params).fetchall()


Answer = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


def _client(requests: list[httpx.Request], answer: Answer | None = None) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return answer(request) if answer is not None else httpx.Response(201)

    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.fixture
def user(hub: HubHarness) -> Actor:
    return World(hub).user()


@pytest.mark.parametrize(
    ("kind", "ref", "expected"),
    [
        ("task.idle", None, "done"),
        ("task.failed", None, "failed"),
        ("task.reply", "completed", "done"),
        ("task.reply", "0193002d-0000-7000-8000-000000000042", "reply"),
        ("task.attention", "needs_decision:question:3", "answer"),
        ("task.attention", "needs_decision:approval:1", "answer"),
        ("task.attention", "needs_decision:assigned:1", "assigned"),
        ("task.attention", "needs_decision:credit_empty:2", "decision"),
        ("task.attention", "blocked:session_failed:4", "blocked"),
        ("task.attention", "blocked:device_unreachable:wg", "blocked"),
        ("task.attention", "working:x:1", None),
        ("task.attention", None, None),
        ("whiteboard.entry", "x", None),
        ("operator.request", "credit_exhausted:x", None),
        ("subscription.attention", "x", None),
        # ADR-904 stage S4b: a session waits for the owner's laptop
        ("host.waiting", "0193002d-0000-7000-8000-000000000042", "laptop"),
        ("message.direct", "0193002d-0000-7000-8000-000000000042:0193002d-0000-7000-8000-000000000043", "message"),
        # 2026-12-14: no model access of the organization is usable, to its admins
        ("model.access_none", "2026-12-14T21:40:00.000Z", "no_access"),
    ],
)
def test_variants(kind: str, ref: str | None, expected: str | None) -> None:
    assert sender.variant(kind, ref) == expected


def test_every_variant_has_its_sentence_in_the_service_worker() -> None:
    """The hub sends only the variant; the service worker (`web/public/sw.js`) turns it into its fixed sentence in both
    languages - a variant without one would show the generic text (ADR-904 stage S4b added `laptop`)."""
    worker = (Path(__file__).parents[4] / "web/public/sw.js").read_text(encoding="utf-8")
    variants = {value for value in sender.VARIANTS.values() if value is not None}
    variants |= {"answer", "decision", "assigned", "blocked"}  # the variants of `task.attention`
    for name in sorted(variants):
        assert worker.count(f"    {name}: [") == 2, name
    assert sender._urgency("laptop") == "high"  # the session waits at most 300 s


def test_the_payload_holds_no_content(hub: HubHarness, user: Actor, requests: list[httpx.Request]) -> None:
    browser = Browser(hub, user)
    row = _row(user.id, "task.attention", "needs_decision:assigned:1")
    with _client(requests) as client:
        assert sender.send(hub.app.state.hub, [row], client) == 1
    (request,) = requests
    assert str(request.url) == ENDPOINT
    assert request.headers["content-encoding"] == "aes128gcm"
    assert request.headers["content-type"] == "application/octet-stream"
    assert request.headers["ttl"] == str(sender.TTL_SECONDS)
    assert request.headers["urgency"] == "high"
    assert request.headers["authorization"].startswith("vapid t=")
    with hub.pool.connection() as connection:
        _private, public = store.key(connection, hub.clock())
    assert request.headers["authorization"].endswith(f", k={webpush.b64u(public)}")
    assert browser.read(request) == {
        "v": 1,
        "kind": "task.attention",
        "variant": "assigned",
        "url": f"/o/{row.org_id}/t/{row.task_id}",
        "tag": f"task.attention:{row.task_id}",
        "notification_id": str(row.id),
        "lang": "de",
        "unread": 0,
    }
    assert _rows(hub, "SELECT last_used_at FROM hub.push_subscription") == [(hub.clock(),)]


def test_a_link_carries_the_unique_name_where_the_recipient_resolves_it(
    hub: HubHarness, user: Actor, requests: list[httpx.Request]
) -> None:
    """ADR-2813: the path of a task names the organization by its current unique name for a member; for a person whose
    `GET /v1/me` does not name the organization, and for an organization without a name, it carries the ID."""
    world = World(hub)
    named, unnamed = world.public_org(user), world.public_org(user)
    for name in ("before", "dfx"):
        path = f"/v1/orgs/{named.id}/unique-name"
        assert user.browser.put(path, json={"unique_name": name}).status_code == 200
    outside = world.user()
    mine = Browser(hub, user)
    theirs = Browser(hub, outside, endpoint="https://fcm.googleapis.com/fcm/send/other")
    rows = [
        replace(_row(person.id, "task.idle"), org_id=UUID(org))
        for person, org in ((user, named.id), (user, unnamed.id), (outside, named.id))
    ]
    with _client(requests) as client:
        assert sender.send(hub.app.state.hub, rows, client) == 3
    read = [mine.read(requests[0]), mine.read(requests[1]), theirs.read(requests[2])]
    assert [message["url"] for message in read] == [
        f"/o/dfx/t/{rows[0].task_id}",
        f"/o/{unnamed.id}/t/{rows[1].task_id}",
        f"/o/{named.id}/t/{rows[2].task_id}",
    ]


def test_a_direct_message_is_pushed_without_sender_or_text(
    hub: HubHarness, user: Actor, requests: list[httpx.Request]
) -> None:
    """ADR-1050 C5: the variant `message`, the URL of the notifications, no sender ID (the row's `ref`) and no text."""
    browser = Browser(hub, user, lang="en")
    sender_id, message_id = new_id(), new_id()
    row = _row(user.id, "message.direct", f"{sender_id}:{message_id}", task=False)
    with _client(requests) as client:
        assert sender.send(hub.app.state.hub, [row], client) == 1
    (request,) = requests
    assert request.headers["urgency"] == "normal"
    message = browser.read(request)
    assert message == {
        "v": 1,
        "kind": "message.direct",
        "variant": "message",
        "url": "/notifications",
        "tag": f"message.direct:{row.id}",
        "notification_id": str(row.id),
        "lang": "en",
        "unread": 0,
    }
    assert sender_id not in json.dumps(message)
    assert message_id not in json.dumps(message)


def test_only_pushed_kinds_and_the_recipients_browsers(
    hub: HubHarness, user: Actor, requests: list[httpx.Request]
) -> None:
    world = World(hub)
    other = world.user()
    mine = Browser(hub, user, lang="en")
    Browser(hub, other, endpoint="https://fcm.googleapis.com/fcm/send/other")
    rows = [_row(user.id, "task.idle", task=False, org=False), _row(user.id, "whiteboard.entry", "x")]
    with _client(requests) as client:
        assert sender.send(hub.app.state.hub, rows, client) == 1
    (request,) = requests
    message = mine.read(request)
    assert (message["variant"], message["url"], message["lang"]) == ("done", "/notifications", "en")
    assert message["tag"] == f"task.idle:{rows[0].id}"
    assert request.headers["urgency"] == "normal"


def test_the_unread_count_is_the_badge_and_the_frames(
    hub: HubHarness, user: Actor, requests: list[httpx.Request], bound: None
) -> None:
    """`publish_rows` reads the count after the commit, once: the push payload and the frame carry the same number."""
    browser = Browser(hub, user)
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)"
            " VALUES (%s, %s, 'invite.accepted', %s, 'x', %s)",
            (new_id(), user.id, new_id(), hub.clock()),
        )
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    try:
        rules.publish_rows([_row(user.id, "task.failed")], hub.pool)
    finally:
        publish.set_publisher(previous)
    sender.wait()
    payload, [item] = browser.read(requests[0]), recorder.items()
    assert (payload["unread"], item.data["unread"]) == (1, 1)
    assert item.data["counted_at"] > 0
    assert "counted_at" not in payload


@pytest.mark.parametrize(("status", "kept"), [(404, False), (410, False), (429, True), (500, True), (400, True)])
def test_answers_of_the_push_service(hub: HubHarness, user: Actor, status: int, kept: bool, caplog: Any) -> None:
    browser = Browser(hub, user)
    caplog.set_level(logging.INFO, logger="agent_hub.push")
    with _client([], lambda _request: httpx.Response(status)) as client:
        assert sender.send(hub.app.state.hub, [_row(user.id, "task.failed")], client) == 0
    assert _rows(hub, "SELECT count(*) FROM hub.push_subscription") == [(1 if kept else 0,)]
    assert _rows(hub, "SELECT last_used_at FROM hub.push_subscription") == ([(None,)] if kept else [])
    assert browser.id in caplog.text
    assert ENDPOINT not in caplog.text


def test_a_network_failure_is_logged_without_the_endpoint(
    hub: HubHarness, user: Actor, requests: list[httpx.Request], caplog: Any
) -> None:
    Browser(hub, user)

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    with _client(requests, fail) as client:
        assert sender.send(hub.app.state.hub, [_row(user.id, "task.failed")], client) == 0
    assert "push_failed" in caplog.text
    assert "ConnectTimeout" in caplog.text
    assert ENDPOINT not in caplog.text
    assert _rows(hub, "SELECT count(*) FROM hub.push_subscription") == [(1,)]


def test_a_failing_subscription_does_not_stop_the_others(
    hub: HubHarness, user: Actor, requests: list[httpx.Request], caplog: Any
) -> None:
    other = World(hub).user()
    Browser(hub, user, endpoint="https://fcm.googleapis.com/fcm/send/broken")
    working = Browser(hub, other)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/broken"):
            raise UnicodeError("label empty or too long")
        return httpx.Response(201)

    rows = [_row(user.id, "task.failed"), _row(other.id, "task.failed")]
    with _client(requests, answer) as client:
        assert sender.send(hub.app.state.hub, rows, client) == 1
    assert working.read(requests[-1])["variant"] == "failed"
    assert "push_failed" in caplog.text
    assert "UnicodeError" in caplog.text


@pytest.fixture
def bound(hub: HubHarness, requests: list[httpx.Request]) -> Iterator[None]:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201)

    sender.bind(hub.app.state.hub, httpx.MockTransport(handle))
    yield
    sender.wait()
    sender.bind(None)


def test_published_rows_are_pushed_after_the_commit(
    hub: HubHarness, user: Actor, requests: list[httpx.Request], bound: None
) -> None:
    browser = Browser(hub, user)
    rules.publish_rows([_row(user.id, "task.failed"), _row(user.id, "invite.accepted")], hub.pool)
    rules.publish_rows([_row(user.id, "invite.accepted")], hub.pool)  # nothing pushed, nothing queued
    rules.publish_rows([], hub.pool)  # nothing at all
    sender.wait()
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(201))) as client:
        assert sender.send(hub.app.state.hub, [_row(user.id, "invite.accepted")], client) == 0
    assert [browser.read(request)["variant"] for request in requests] == ["failed"]


def test_the_job_binds_the_context(hub: HubHarness, user: Actor, requests: list[httpx.Request]) -> None:
    assert [job.name for job in jobs.JOBS] == ["push.bind_context"]
    browser = Browser(hub, user)
    jobs.bind_context(hub.app.state.hub)
    try:
        with _client(requests) as client:
            assert sender.send(hub.app.state.hub, [_row(user.id, "task.idle")], client) == 1
    finally:
        sender.bind(None)
    assert browser.read(requests[0])["variant"] == "done"


def test_nothing_is_pushed_before_a_context_is_bound(hub: HubHarness, user: Actor) -> None:
    Browser(hub, user)
    sender.bind(None)
    rules.publish_rows([_row(user.id, "task.failed")], hub.pool)
    sender.wait()
    assert _rows(hub, "SELECT last_used_at FROM hub.push_subscription") == [(None,)]


def test_a_failing_run_is_logged(hub: HubHarness, user: Actor, caplog: Any) -> None:
    class Broken:
        pool = type("Pool", (), {"closed": False})()

    sender.bind(Broken())
    try:
        sender.deliver([_row(user.id, "task.failed")])
        sender.wait()
    finally:
        sender.bind(None)
    assert "push work failed" in caplog.text


def test_a_closed_pool_sends_nothing(hub: HubHarness, user: Actor, caplog: Any) -> None:
    class Closed:
        pool = type("Pool", (), {"closed": True})()

    Browser(hub, user)
    sender.bind(Closed())
    try:
        sender.deliver([_row(user.id, "task.failed")])
        sender.wait()
    finally:
        sender.bind(None)
    assert "push work failed" not in caplog.text
    assert _rows(hub, "SELECT last_used_at FROM hub.push_subscription") == [(None,)]
