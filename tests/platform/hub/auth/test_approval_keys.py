"""U-HUB-passkeys (approval keys): the passkey a person signs in with is an approval key of a release (ADR-849 section 5
and ADR-1821 section 2 as amended on 2026-12-26, `agent_hub.auth.approval_keys`).

`GET /v1/me/approval-passkeys` offers the caller's active sign-in passkeys, most recently used first, without a
registration and without a row of its own: a removed one, one whose stored key is no point of P-256 (counted in
`sign_in_unusable`) and another person's are not offered.

The barrier in honest code: no ceremony of a sign-in or of a fresh proof holds the challenge of an approval, and the
assertion of an approval is refused as a sign-in and as a fresh proof of the same credential. The other direction (the
assertion of a sign-in is no approval) is `tests/platform/hub/release/test_release_sign_in_key.py`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_core.signing import b64url_encode
from agent_hub.auth import approval_passkeys
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import sshsig
from tests.platform.hub.auth.authenticator import Account, FakeBrowser, point_of, seed_invite
from tests.platform.hub.auth.test_passkeys_manage import add_passkey, assertion, proof_begin
from tests.platform.hub.conftest import HubHarness, SignedClient

BASE = "/v1/me/approval-passkeys"
OFF_CURVE = b"\x04" + bytes.fromhex("ab" * 64)
"""65 bytes beginning with 04, as the CHECK of the table asks for, that are no point of P-256."""
APPROVAL = sshsig.signed_data(b"dfx-agent-release-v1\nany release text\n", sshsig.NS_PRD)
"""The challenge of an approval: the SSHSIG blob the authenticator signs (ADR-849 section 1)."""


def rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def execute(hub: HubHarness, query: str, *params: Any) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


@pytest.fixture
def account(browser: FakeBrowser) -> Account:
    return browser.register(seed_invite(browser.hub))


@pytest.fixture
def client(browser: FakeBrowser, account: Account) -> SignedClient:
    return browser.client(browser.login(account))


def listed(client: SignedClient) -> dict[str, Any]:
    response = client.get(BASE)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def offered(client: SignedClient) -> list[str]:
    """The credential IDs of the sign-in passkeys the hub offers, in its order."""
    return [str(key["credential_id"]) for key in listed(client)["sign_in_passkeys"]]


def ids(*accounts: Account) -> list[str]:
    return [b64url_encode(account.credential_id) for account in accounts]


def test_the_sign_in_passkey_is_offered_without_a_registration(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    [(created,)] = rows(hub, "SELECT created_at FROM hub.passkey WHERE user_id = %s", account.user_id)
    point = point_of(browser.authenticator.credentials[account.credential_id].private_key)
    assert listed(client) == {
        "rp_id": hub.config.public.rp_id,
        "approval_passkeys": [],
        "sign_in_passkeys": [
            {
                "credential_id": b64url_encode(account.credential_id),
                "public_key": b64url_encode(point),
                "created_at": format_time(created),
            }
        ],
        "sign_in_unusable": 0,
    }
    # the listing stores nothing: one sign-in passkey as before, no approval passkey
    assert rows(hub, "SELECT count(*) FROM hub.passkey") == [(1,)]
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]


def test_several_are_offered_most_recently_used_first(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    second = add_passkey(browser, client, account)
    hub.clock.advance(60)
    browser.login(account)
    assert offered(client) == ids(account, second)
    hub.clock.advance(60)
    browser.login(second)
    assert offered(client) == ids(second, account)
    # used at the same time: by credential ID, so the order is the same on every read
    execute(hub, "UPDATE hub.passkey SET last_used_at = %s", hub.clock())
    ordered = sorted((account, second), key=lambda found: found.credential_id)
    assert offered(client) == ids(*ordered)


def test_a_removed_one_is_not_offered(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    second = add_passkey(browser, client, account)
    assert sorted(offered(client)) == sorted(ids(account, second))
    removed = client.delete(f"/v1/passkeys/{b64url_encode(second.credential_id)}")
    assert removed.status_code == 200, removed.text
    body = listed(client)
    assert [key["credential_id"] for key in body["sign_in_passkeys"]] == ids(account)
    assert body["sign_in_unusable"] == 0  # removed is not unusable


def test_a_stored_key_that_is_no_point_of_the_curve_is_counted_not_offered(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    second = add_passkey(browser, client, account)
    execute(
        browser.hub, "UPDATE hub.passkey SET public_key = %s WHERE credential_id = %s", OFF_CURVE, second.credential_id
    )
    body = listed(client)
    assert [key["credential_id"] for key in body["sign_in_passkeys"]] == ids(account)
    assert body["sign_in_unusable"] == 1


def test_at_most_the_newest_ones_are_read(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    second, third = add_passkey(browser, client, account), add_passkey(browser, client, account)
    for found in (account, second, third):
        browser.hub.clock.advance(60)
        browser.login(found)
    monkeypatch.setattr(approval_passkeys, "PER_USER", 2)
    assert offered(client) == ids(third, second)


def test_another_persons_are_never_offered(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    other = browser.register(seed_invite(browser.hub))
    assert offered(client) == ids(account)
    assert offered(browser.client(browser.login(other))) == ids(other)


# ------------------------------------------------------------------------------------------------------- the barrier


def test_no_ceremony_holds_the_challenge_of_an_approval(browser: FakeBrowser) -> None:
    """The challenge of an approval is longer than 32 bytes, the only length `hub.ceremony` stores."""
    assert APPROVAL.startswith(b"SSHSIG")
    assert len(APPROVAL) != 32
    now = browser.hub.clock()
    for kind in ("login", "recovery"):
        with pytest.raises(psycopg.errors.CheckViolation) as refused:
            execute(
                browser.hub,
                "INSERT INTO hub.ceremony (id, kind, challenge, created_at, expires_at) VALUES (%s, %s, %s, %s, %s)",
                uuid7(),
                kind,
                APPROVAL,
                now,
                now + timedelta(minutes=5),
            )
        assert refused.value.diag.constraint_name == "ceremony_challenge_check"


def test_an_assertion_of_an_approval_is_no_sign_in(browser: FakeBrowser, account: Account) -> None:
    hub = browser.hub
    before = rows(hub, "SELECT sign_count, last_used_at FROM hub.passkey")
    begun = browser.login_begin()
    signed = browser.authenticator.get(account.credential_id, APPROVAL)
    certificate, _key, _statement = browser.certificate(bytes(32), account.credential_id)
    certificate |= {name: b64url_encode(value) for name, value in signed.items()}
    refused = hub.anon.post(
        "/v1/passkeys/login/finish", json={"ceremony_id": begun["ceremony_id"], "certificate": certificate}
    )
    assert refused.json() == {"error": "challenge_mismatch"}
    assert rows(hub, "SELECT count(*) FROM hub.browser_session") == [(0,)]
    assert rows(hub, "SELECT sign_count, last_used_at FROM hub.passkey") == before


@pytest.mark.parametrize("target", [f"{BASE}/register/begin", "/v1/passkeys/register/begin"])
def test_an_assertion_of_an_approval_is_no_fresh_proof(
    browser: FakeBrowser, account: Account, client: SignedClient, target: str
) -> None:
    started = proof_begin(client) | {"challenge": b64url_encode(APPROVAL)}
    body: dict[str, Any] = {"assertion": assertion(browser, account.credential_id, started)}
    if target == "/v1/passkeys/register/begin":
        body["add"] = True
    refused = client.post(target, json=body)
    assert refused.json() == {"error": "challenge_mismatch"}
    opened = "SELECT count(*) FROM hub.ceremony WHERE kind IN ('add_passkey', 'add_approval_passkey')"
    assert rows(browser.hub, opened) == [(0,)]
    # the same credential still gives a proof over the hub's own challenge
    body["assertion"] = assertion(browser, account.credential_id, proof_begin(client))
    again = client.post(target, json=body)
    assert again.status_code == 200, again.text
