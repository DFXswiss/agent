from __future__ import annotations

import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from agent_core.app import create_app
from agent_core.config import Config
from agent_core.db import Store, utcnow
from agent_core.github import FakeGitHub
from agent_core.tokens import issue
from tests.conftest import idle_record, pair_device, sign_in


def test_me_requires_login(hub: TestClient) -> None:
    assert hub.get("/auth/me").status_code == 401


def test_github_login_and_visibility(hub: TestClient) -> None:
    sign_in(hub, "code-alice")
    me = hub.get("/auth/me")
    assert me.status_code == 200
    body = me.json()
    assert body["login"] == "alice"
    assert body["visible"] == ["alice", "bob"]
    assert body["teams"] == ["dfx"]


def test_dave_sees_only_self(hub: TestClient) -> None:
    sign_in(hub, "code-dave")
    body = hub.get("/auth/me").json()
    assert body["visible"] == ["dave"]
    assert body["teams"] == []


def test_pair_issues_token(hub: TestClient) -> None:
    token = pair_device(hub, "code-alice", "11111111-1111-1111-1111-111111111111")
    assert "." in token
    pushed = hub.post(
        "/sync/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"events": []},
    )
    assert pushed.status_code == 200
    assert pushed.json()["accepted"] == 0


def test_pair_rejects_reserved_web_device_ids(hub: TestClient) -> None:
    for index, device_id in enumerate(("web:alice", "WeB:pretender"), start=1):
        response = hub.post(
            "/pair/prepare",
            json={
                "device_id": device_id,
                "challenge": f"reserved-web-origin-{index}",
                "device_name": "browser impersonator",
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "web: device ids are reserved"


def test_pair_confirm_rejects_preupgrade_reserved_device_id(hub: TestClient) -> None:
    challenge = "reserved-before-upgrade"
    hub.app.state.hub.store.execute(
        "INSERT INTO pending_pair "
        "(challenge, device_id, device_name, created_at, token, github_login, pair_code) "
        "VALUES (?, ?, ?, ?, NULL, NULL, ?)",
        (challenge, "WeB:legacy", "legacy browser", utcnow(), "ABCDEFGH"),
    )
    sign_in(hub, "code-alice")

    response = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": "ABCD-EFGH"})

    assert response.status_code == 400
    assert response.json() == {"detail": "web: device ids are reserved"}


def _wait_status(client: TestClient, device_id: str, challenge: str) -> str:
    response = client.get("/pair/wait", params={"device_id": device_id, "challenge": challenge})
    assert response.status_code == 200
    return response.json()["status"]


def test_pair_confirm_needs_the_code_the_preparing_device_received(hub: TestClient) -> None:
    device_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbb01"
    challenge = "challenge-pair-code-0001"
    with TestClient(hub.app) as device:
        prepared = device.post(
            "/pair/prepare",
            json={"device_id": device_id, "challenge": challenge, "device_name": "laptop"},
        )
        assert prepared.status_code == 200
        code = prepared.json()["pair_code"]
        assert re.fullmatch(r"[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}", code)
        assert code not in prepared.json()["pair_url"]
        assert code.replace("-", "") not in prepared.json()["pair_url"]

        sign_in(hub, "code-alice")
        missing = hub.post("/pair/confirm", json={"challenge": challenge})
        assert missing.status_code == 400
        assert missing.json() == {"detail": "pair_code is required"}
        wrong = "AAAA-AAAA" if code != "AAAA-AAAA" else "BBBB-BBBB"
        refused = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": wrong})
        assert refused.status_code == 403
        assert refused.json() == {"detail": "pairing code does not match"}
        non_ascii = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": "ÄÖÜ-1234"})
        assert non_ascii.status_code == 403
        assert _wait_status(device, device_id, challenge) == "pending"
        assert hub.app.state.hub.store.query_one("SELECT id FROM device WHERE id = ?", (device_id,)) is None

        entered = " " + code.lower().replace("-", " - ") + " "
        confirmed = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": entered})
        assert confirmed.status_code == 200
        assert confirmed.json() == {"status": "paired", "login": "alice", "device_id": device_id}
        assert _wait_status(device, device_id, challenge) == "paired"


def test_pair_confirm_refuses_a_challenge_prepared_without_a_code(hub: TestClient) -> None:
    challenge = "prepared-before-pair-code"
    hub.app.state.hub.store.execute(
        "INSERT INTO pending_pair "
        "(challenge, device_id, device_name, created_at, token, github_login) "
        "VALUES (?, ?, ?, ?, NULL, NULL)",
        (challenge, "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbb02", "older laptop", utcnow()),
    )
    sign_in(hub, "code-alice")

    response = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": "ABCD-EFGH"})

    assert response.status_code == 403
    assert response.json() == {"detail": "pairing code does not match"}


def test_pair_prepare_keeps_a_pending_challenge_bound_to_its_device(hub: TestClient) -> None:
    challenge = "challenge-pair-keep-0001"
    first_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbb03"
    second_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbb04"
    first = hub.post(
        "/pair/prepare",
        json={"device_id": first_id, "challenge": challenge, "device_name": "first"},
    )
    assert first.status_code == 200
    again = hub.post(
        "/pair/prepare",
        json={"device_id": second_id, "challenge": challenge, "device_name": "second"},
    )
    assert again.status_code == 409
    assert again.json() == {"detail": "challenge is already in use"}
    row = hub.app.state.hub.store.query_one(
        "SELECT device_id, device_name, pair_code FROM pending_pair WHERE challenge = ?", (challenge,)
    )
    assert row is not None
    assert (row["device_id"], row["device_name"]) == (first_id, "first")
    assert row["pair_code"] == first.json()["pair_code"].replace("-", "")

    sign_in(hub, "code-alice")
    confirmed = hub.post("/pair/confirm", json={"challenge": challenge, "pair_code": first.json()["pair_code"]})
    assert confirmed.status_code == 200
    assert confirmed.json()["device_id"] == first_id
    stranger = hub.get("/pair/wait", params={"device_id": second_id, "challenge": challenge})
    assert stranger.status_code == 404
    assert _wait_status(hub, first_id, challenge) == "paired"


def test_reserved_preupgrade_device_token_is_unknown(hub: TestClient) -> None:
    token_id = "legacy-web-token"
    device_id = "web:legacy"
    hub.app.state.hub.store.execute(
        "INSERT INTO device "
        "(id, github_login, name, token_id, created_at, revoked_at, confirmed_by) "
        "VALUES (?, ?, ?, ?, ?, NULL, ?)",
        (device_id, "alice", "legacy browser", token_id, utcnow(), "alice"),
    )
    token = issue(hub.app.state.hub.cfg.session_secret, "alice", device_id, token_id)

    response = hub.post(
        "/sync/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"events": []},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "unknown device token"}


def test_unknown_code_rejected(hub: TestClient) -> None:
    start = hub.get("/auth/github", follow_redirects=False)
    state = start.headers["location"].split("state=")[1].split("&")[0]
    bad = hub.get("/auth/github/callback", params={"code": "nope", "state": state})
    assert bad.status_code == 401


def test_expired_state_rejected(hub: TestClient) -> None:
    bad = hub.get("/auth/github/callback", params={"code": "code-alice", "state": "wrong"})
    assert bad.status_code == 400


def test_oauth_returns_to_pair_url(hub: TestClient) -> None:
    start = hub.get("/auth/github", params={"next": "/pair?challenge=abc1234567890abc"}, follow_redirects=False)
    state = start.headers["location"].split("state=")[1].split("&")[0]
    done = hub.get("/auth/github/callback", params={"code": "code-alice", "state": state}, follow_redirects=False)
    assert done.status_code == 302
    assert done.headers["location"] == "/pair?challenge=abc1234567890abc"


def test_oauth_rejects_open_redirect(hub: TestClient) -> None:
    bad = hub.get("/auth/github", params={"next": "https://evil.example/"}, follow_redirects=False)
    assert bad.status_code == 400


def test_pair_token_is_one_shot(hub: TestClient) -> None:
    token = pair_device(hub, "code-alice", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaa09")
    assert token
    again = hub.get(
        "/pair/wait",
        params={"device_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaa09", "challenge": "challenge-aaaaaaaaaaaaaaaa"},
    )
    assert again.status_code == 200
    assert again.json()["status"] == "pending"


@pytest.mark.parametrize(
    ("public_url", "secure"),
    [("https://hub.example", True), ("HTTPS://hub.example", True), ("http://hub.example", False)],
)
def test_session_cookie_is_secure_for_an_https_public_url(
    cfg: Config, github: FakeGitHub, public_url: str, secure: bool
) -> None:
    store = Store(cfg.database)
    try:
        app = create_app(replace(cfg, public_url=public_url), github=github, store=store, record=idle_record)
        with TestClient(app, base_url=public_url.lower()) as client:
            start = client.get("/auth/github", follow_redirects=False)
    finally:
        store.close()
    attributes = [part.strip().lower() for part in start.headers["set-cookie"].split(";")]
    assert ("secure" in attributes) is secure
