"""U-HUB-push (routes): the key is created once and stays, a browser's subscription is stored on the hub, listed
without its endpoint and removed by its owner only; endpoints off the known push services and broken keys are refused;
every write is audited and every read logged (03-api.md section 4.9; contracts validated by the harness)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_hub.push import store, webpush
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import Actor, World, new_id

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"
AUTH = webpush.b64u(bytes(range(16)))


def _p256dh() -> str:
    return webpush.b64u(webpush.public_point(ec.generate_private_key(ec.SECP256R1())))


def _body(endpoint: str = ENDPOINT, lang: str = "de", p256dh: str | None = None) -> dict[str, Any]:
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh or _p256dh(), "auth": AUTH}, "lang": lang}


def _rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return connection.execute(query, params).fetchall()


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def user(world: World) -> Actor:
    return world.user()


def _subscribe(actor: Actor, body: dict[str, Any]) -> str:
    response = actor.browser.post("/v1/me/push-subscriptions", json=body)
    assert response.status_code == 200, response.text
    subscription_id: str = response.json()["subscription_id"]
    return subscription_id


def _list(actor: Actor) -> list[dict[str, Any]]:
    response = actor.browser.get("/v1/me/push-subscriptions")
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["subscriptions"]
    return rows


def test_the_key_is_created_once(hub: HubHarness, user: Actor, world: World) -> None:
    first = user.browser.get("/v1/push/key")
    assert first.status_code == 200, first.text
    key = webpush.b64u_decode(first.json()["public_key"])
    assert len(key) == 65
    assert key[0] == 4
    assert world.user().browser.get("/v1/push/key").json() == first.json()
    assert _rows(hub, "SELECT count(*) FROM hub.push_key") == [(1,)]
    with hub.pool.connection() as connection:
        assert store.key(connection, hub.clock())[1] == key
    hub.flush_read_log()
    assert _rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'read.push.key'") == [(2,)]  # one per reader


def test_subscribe_list_and_remove(hub: HubHarness, user: Actor) -> None:
    assert _list(user) == []
    subscription_id = _subscribe(user, _body())
    hub.clock.advance(5)
    again = _subscribe(user, _body(lang="en"))  # the same browser renews keys and language, same ID
    assert again == subscription_id
    rows = _list(user)
    assert rows == [
        {
            "subscription_id": subscription_id,
            "service": "google",
            "created_at": rows[0]["created_at"],
            "last_used_at": None,
            "endpoint_sha256": webpush.endpoint_digest(ENDPOINT),
        }
    ]
    assert _rows(hub, "SELECT lang, updated_at > created_at FROM hub.push_subscription") == [("en", True)]
    audits = _rows(
        hub,
        "SELECT action, target_kind, target_id, detail::text FROM hub.audit WHERE action LIKE %s ORDER BY seq",
        "notification.push%",
    )
    assert [(action, kind, target) for action, kind, target, _ in audits] == [
        ("notification.push_subscribe", "push_subscription", subscription_id),
        ("notification.push_subscribe", "push_subscription", subscription_id),
    ]
    assert '"created": true' in audits[0][3]
    assert '"created": false' in audits[1][3]
    response = user.browser.delete(f"/v1/me/push-subscriptions/{subscription_id}")
    assert (response.status_code, response.json()) == (200, {})
    assert _list(user) == []
    assert _rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'notification.push_unsubscribe'") == [(1,)]
    hub.flush_read_log()
    assert _rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'read.me.push_subscriptions'") == [(1,)]
    # rule E-66: the renewal (its language) and the removal are kept, with the digest the list shows and no key
    kept = _rows(
        hub,
        "SELECT op, old_values, sel_kind, sel_id::text FROM hub.row_history WHERE table_name = 'push_subscription'"
        " ORDER BY changed_at",
    )
    assert [(op, kind, sel) for op, _, kind, sel in kept] == [("update", "user", user.id), ("delete", "user", user.id)]
    assert kept[0][1] == {"lang": "de"}
    removed = kept[1][1]
    assert removed["endpoint_sha256"] == webpush.endpoint_digest(ENDPOINT)
    assert {"endpoint", "p256dh", "auth"}.isdisjoint(removed)
    assert (removed["id"], removed["lang"]) == (subscription_id, "en")
    # the removed subscription stays removed for its owner and the sender
    with hub.pool.connection() as connection:
        assert store.targets(connection, [UUID(user.id)]) == []


def test_only_the_owner_removes(user: Actor, world: World) -> None:
    subscription_id = _subscribe(user, _body())
    other = world.user()
    for path in (subscription_id, new_id(), "not-an-id"):
        response = other.browser.delete(f"/v1/me/push-subscriptions/{path}", extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (404, "not_found"), path
    assert _list(other) == []
    assert [row["subscription_id"] for row in _list(user)] == [subscription_id]


def test_a_browser_moves_to_the_user_signed_in(hub: HubHarness, user: Actor, world: World) -> None:
    subscription_id = _subscribe(user, _body())
    other = world.user()
    assert _subscribe(other, _body()) == subscription_id
    assert _list(user) == []
    assert [row["subscription_id"] for row in _list(other)] == [subscription_id]
    created = _rows(
        hub,
        "SELECT detail->>'created' FROM hub.audit WHERE action = 'notification.push_subscribe' ORDER BY seq",
    )
    assert created == [("true",), ("true",)]  # new for each of the two users


def test_the_oldest_gives_way_beyond_the_limit(hub: HubHarness, user: Actor) -> None:
    ids = []
    for index in range(store.PER_USER + 1):
        hub.clock.advance(1)
        ids.append(_subscribe(user, _body(endpoint=f"{ENDPOINT}/{index}")))
    assert [row["subscription_id"] for row in _list(user)] == ids[1:]


def test_a_moved_browser_keeps_the_limit(hub: HubHarness, user: Actor, world: World) -> None:
    other = world.user()
    moved = _subscribe(other, _body(endpoint=f"{ENDPOINT}/moved"))
    ids = []
    for index in range(store.PER_USER):
        hub.clock.advance(1)
        ids.append(_subscribe(user, _body(endpoint=f"{ENDPOINT}/{index}")))
    hub.clock.advance(1)
    assert _subscribe(user, _body(endpoint=f"{ENDPOINT}/moved")) == moved
    assert [row["subscription_id"] for row in _list(user)] == [moved, *ids[1:]]  # listed by creation
    assert _list(other) == []


def test_the_same_new_browser_twice_in_one_transaction(hub: HubHarness, user: Actor) -> None:
    subscription = webpush.check_subscription(ENDPOINT, _p256dh(), AUTH)
    with hub.pool.connection() as connection, connection.transaction():
        first = store.save(connection, UUID(user.id), subscription, "de", hub.clock())
        second = store.save(connection, UUID(user.id), subscription, "en", hub.clock())
    assert (first[1], second) == (True, (first[0], False))


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        (_body(endpoint="https://example.com/push"), "/endpoint"),
        (_body(endpoint="http://fcm.googleapis.com/fcm/send/x"), "/endpoint"),
        (_body(endpoint="https://intranet.example/x"), "/endpoint"),
        (_body(p256dh=webpush.b64u(b"\x04" + bytes(64))), "/keys"),
        (_body(p256dh=webpush.b64u(bytes(10))), "/keys"),
    ],
)
def test_refused_subscriptions(hub: HubHarness, user: Actor, body: dict[str, Any], pointer: str) -> None:
    response = user.browser.post("/v1/me/push-subscriptions", json=body, extensions={"contract": False})
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"
    assert pointer in response.text
    assert _rows(hub, "SELECT count(*) FROM hub.push_subscription") == [(0,)]


@pytest.mark.parametrize(
    "body",
    [
        {**_body(), "lang": "fr"},
        {**_body(), "extra": 1},
        {"endpoint": ENDPOINT, "keys": {"p256dh": "x"}, "lang": "de"},
        {"endpoint": ENDPOINT, "keys": {"p256dh": "a b", "auth": AUTH}, "lang": "de"},
    ],
)
def test_malformed_bodies(user: Actor, body: dict[str, Any]) -> None:
    response = user.browser.post("/v1/me/push-subscriptions", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_the_targets_of_a_user(hub: HubHarness, user: Actor, world: World) -> None:
    _subscribe(user, _body())
    _subscribe(world.user(), _body(endpoint=f"{ENDPOINT}/other"))
    with hub.pool.connection() as connection:
        rows = store.targets(connection, [UUID(user.id)])
    assert [(row.endpoint, row.lang, str(row.user_id)) for row in rows] == [(ENDPOINT, "de", user.id)]


def test_a_short_list_names_the_total_and_the_browsers_own_row(hub: HubHarness, user: Actor, world: World) -> None:
    """contracts/changes/LISTS-ACCOUNT.md: the newest `limit` rows, newest first, the total and the caller browser's
    row, also when it is not among the shown ones."""
    for index in range(4):
        _subscribe(user, _body(f"{ENDPOINT}-{index}"))
        hub.clock.advance(1)
    foreign = f"{ENDPOINT}-other"
    _subscribe(world.user(), _body(foreign))
    rows = _list(user)

    def short(**params: str) -> dict[str, Any]:
        response = user.browser.get("/v1/me/push-subscriptions", params=params)
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer

    oldest = webpush.endpoint_digest(f"{ENDPOINT}-0")
    assert rows[0]["endpoint_sha256"] == oldest
    assert short(limit="2", endpoint_sha256=oldest) == {"subscriptions": [rows[3], rows[2]], "total": 4, "own": rows[0]}
    assert short(endpoint_sha256=oldest) == {"subscriptions": rows[::-1], "total": 4, "own": rows[0]}
    assert short(limit="2") == {"subscriptions": [rows[3], rows[2]], "total": 4, "own": None}
    # the other way round (LISTS-VIEWS-ACCOUNT); an order alone asks for this answer too
    assert short(sort="oldest", limit="2", endpoint_sha256=oldest) == {
        "subscriptions": rows[:2],
        "total": 4,
        "own": rows[0],
    }
    assert short(sort="oldest") == {"subscriptions": rows, "total": 4, "own": None}
    assert short(sort="newest") == {"subscriptions": rows[::-1], "total": 4, "own": None}
    # the browser of another user is nobody's own row here
    assert short(limit="1", endpoint_sha256=webpush.endpoint_digest(foreign))["own"] is None


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "21"}, None),
        ({"limit": "9" * 5000}, None),
        ({"sort": ""}, "/sort"),
        ({"sort": "service"}, "/sort"),
        ({"endpoint_sha256": ""}, "/endpoint_sha256"),
        ({"endpoint_sha256": "ab"}, "/endpoint_sha256"),
        ({"endpoint_sha256": "A" * 64}, "/endpoint_sha256"),
    ],
)
def test_a_short_list_refuses_other_values(user: Actor, params: dict[str, str], pointer: str | None) -> None:
    response = user.browser.get("/v1/me/push-subscriptions", params=params, extensions={"contract": False})
    named: dict[str, Any] = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid", **named})
