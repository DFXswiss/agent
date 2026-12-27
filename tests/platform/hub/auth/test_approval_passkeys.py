"""U-HUB-passkeys (approval): the approval passkeys of deploy approvals (ADR-849 section 5, 03-api.md section 4.1b).

A signed-in user registers several approval passkeys after a fresh assertion of a sign-in passkey, lists them with
their points, and retires them; they never become sign-in passkeys (the proof of a fresh assertion refuses them),
extension outputs are refused, a 21st active one is `quota_exceeded`, another user's ceremony is `forbidden`, and a
retirement keeps the row. Audit `auth.recovery {step: passkey_add}`, `auth.passkey_add|remove {purpose: approval}` and
`read.me.approval_passkeys`.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_core.passkey.webauthn import verify_registration
from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.auth import approval_passkeys, ceremonies, jobs
from agent_hub.auth.ceremonies import lock_credential_id
from agent_hub.db.pool import transaction
from agent_hub.me import recovery_code
from tests.platform.hub.auth.authenticator import (
    FLAG_AT,
    FLAG_ED,
    FLAG_UP,
    FLAG_UV,
    Account,
    FakeBrowser,
    cbor,
    point_of,
    seed_invite,
)
from tests.platform.hub.auth.test_passkeys_manage import add_passkey, assertion, proof_begin, transactions
from tests.platform.hub.conftest import HubHarness, SignedClient

BASE = "/v1/me/approval-passkeys"


def rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


@pytest.fixture
def account(browser: FakeBrowser) -> Account:
    return browser.register(seed_invite(browser.hub))


@pytest.fixture
def client(browser: FakeBrowser, account: Account) -> SignedClient:
    return browser.client(browser.login(account))


def begin(browser: FakeBrowser, client: SignedClient, account: Account) -> Any:
    """`register/begin {assertion}` with a fresh assertion of the sign-in passkey of `account`."""
    proof = assertion(browser, account.credential_id, proof_begin(client))
    return client.post(f"{BASE}/register/begin", json={"assertion": proof})


def finish(client: SignedClient, started: dict[str, Any], credential: dict[str, Any]) -> Any:
    """`register/finish` of the ceremony `started` with `credential`."""
    body = {"ceremony_id": started["ceremony_id"], "credential": credential}
    return client.post(f"{BASE}/register/finish", json=body)


def register(browser: FakeBrowser, client: SignedClient, account: Account) -> str:
    """Begin, create, finish: the b64u credential ID of the new approval passkey."""
    response = begin(browser, client, account)
    assert response.status_code == 200, response.text
    started = response.json()
    credential = browser.authenticator.create(started["options"])
    finished = finish(client, started, credential)
    assert finished.status_code == 200, finished.text
    assert finished.json() == {"credential_id": credential["id"]}
    return str(credential["id"])


def test_register_two_list_and_retire(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    first = register(browser, client, account)
    hub.clock.advance(1)
    second = register(browser, client, account)
    listed = client.get(BASE)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["rp_id"] == hub.config.public.rp_id
    assert [key["credential_id"] for key in body["approval_passkeys"]] == [first, second]
    for key in body["approval_passkeys"]:
        point = b64url_decode(key["public_key"]) or b""
        assert len(point) == 65
        assert point[0] == 4
    # never a sign-in passkey
    assert rows(hub, "SELECT count(*) FROM hub.passkey WHERE user_id = %s", account.user_id) == [(1,)]
    retired = client.delete(f"{BASE}/{first}")
    assert retired.status_code == 200, retired.text
    assert [key["credential_id"] for key in client.get(BASE).json()["approval_passkeys"]] == [second]
    kept = rows(hub, "SELECT retired_at IS NOT NULL FROM hub.approval_passkey ORDER BY created_at")
    assert kept == [(True,), (False,)]
    again = client.delete(f"{BASE}/{first}")
    assert (again.status_code, again.json()["error"]) == (404, "not_found")
    audit = rows(
        hub,
        "SELECT action, target_id, detail->>'purpose' FROM hub.audit WHERE action IN"
        " ('auth.passkey_add', 'auth.passkey_remove') ORDER BY seq",
    )
    assert audit == [
        ("auth.passkey_add", first, "approval"),
        ("auth.passkey_add", second, "approval"),
        ("auth.passkey_remove", first, "approval"),
    ]
    hub.flush_read_log()
    # the same read twice in one window: one row and its repeat (ADR-063 section 3, `agent_hub.http.readlog`)
    assert rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'read.me.approval_passkeys'") == [(1,)]
    repeats = rows(hub, "SELECT detail->>'action', detail->>'repeats' FROM hub.audit WHERE action = 'audit.repeat'")
    assert repeats == [("read.me.approval_passkeys", "1")]


def test_the_options_offer_no_extension_and_a_handle_of_their_own(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    first = register(browser, client, account)
    options = begin(browser, client, account).json()["options"]
    assert "extensions" not in options
    assert options["pubKeyCredParams"] == [{"type": "public-key", "alg": -7}]
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["user"]["name"] == approval_passkeys.USER_NAME
    assert b64url_decode(options["user"]["id"]) != bytes.fromhex(account.user_id.replace("-", ""))
    assert [item["id"] for item in options["excludeCredentials"]] == [first]


def test_begin_needs_a_fresh_assertion_of_a_sign_in_passkey(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    # a body the contract refuses: the client's own contract check is off, so the hub's answer is what is checked
    missing = client.post(f"{BASE}/register/begin", json={}, extensions={"contract": False})
    assert missing.status_code == 400
    approval = b64url_decode(register(browser, client, account)) or b""
    # an approval passkey is no sign-in passkey: it cannot give the proof
    proof = assertion(browser, approval, proof_begin(client))
    refused = client.post(f"{BASE}/register/begin", json={"assertion": proof})
    assert (refused.status_code, refused.json()["error"]) == (400, "credential_invalid")


def count_transactions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every transaction the approval passkeys open from now on (`agent_hub.db.pool.transaction` as the modules of
    their begin and finish name it), by module."""
    opened: list[str] = []
    for module in (approval_passkeys, ceremonies, recovery_code):

        def counted(pool: Any, name: str = module.__name__) -> Any:
            opened.append(name)
            return transaction(pool)

        monkeypatch.setattr(module, "transaction", counted)
    return opened


def test_a_begin_and_a_finish_commit_once(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 4 (V38 of docs/platform/hub-call-inventory.md): the consumed proof ceremony, the sign-in
    passkey's counter, the audit row of the proof and the new ceremony are one transaction, so the begin waits for one
    flush of the write-ahead log; the finish likewise for the consumed ceremony, the stored passkey and its audit row.
    The work runs in a savepoint of that transaction (`ceremonies.consumed`), so its rows share one subtransaction."""
    started = proof_begin(client)
    signed = assertion(browser, account.credential_id, started)
    opened = count_transactions(monkeypatch)
    begun = client.post(f"{BASE}/register/begin", json={"assertion": signed})
    assert begun.status_code == 200, begun.text
    assert opened == ["agent_hub.auth.ceremonies"]
    found = transactions(browser.hub, started["ceremony_id"], begun.json()["ceremony_id"], account.credential_id)
    assert found["counter"] == found["audit"] == found["ceremony"], found
    again = client.post(f"{BASE}/register/begin", json={"assertion": signed})  # the consumed proof
    assert (again.status_code, again.json()["error"]) == (400, "ceremony_invalid")
    credential = browser.authenticator.create(begun.json()["options"])
    opened.clear()
    finished = finish(client, begun.json(), credential)
    assert finished.status_code == 200, finished.text
    assert opened == ["agent_hub.auth.ceremonies"]


def test_a_failed_assertion_consumes_the_proof_and_leaves_nothing_else(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    """One attempt per challenge: the savepoint of the work is rolled back, the consumption alone is committed."""
    hub = browser.hub
    started = proof_begin(client)
    signed = assertion(browser, account.credential_id, started)
    counter = rows(hub, "SELECT sign_count FROM hub.passkey WHERE credential_id = %s", account.credential_id)
    forged = {**signed, "signature": b64url_encode(bytes(64))}
    refused = client.post(f"{BASE}/register/begin", json={"assertion": forged})
    assert (refused.status_code, refused.json()["error"]) == (401, "signature_invalid")
    proof = uuid.UUID(started["ceremony_id"])
    assert rows(hub, "SELECT used_at IS NOT NULL FROM hub.ceremony WHERE id = %s", proof) == [(True,)]
    assert rows(hub, "SELECT sign_count FROM hub.passkey WHERE credential_id = %s", account.credential_id) == counter
    assert rows(hub, "SELECT count(*) FROM hub.ceremony WHERE kind = %s", approval_passkeys.KIND) == [(0,)]
    steps = "SELECT count(*) FROM hub.audit WHERE action = 'auth.recovery' AND detail->>'step' = 'passkey_add'"
    assert rows(hub, steps) == [(0,)]
    # the valid assertion over the consumed challenge is refused as well
    again = client.post(f"{BASE}/register/begin", json={"assertion": signed})
    assert (again.status_code, again.json()["error"]) == (400, "ceremony_invalid")


def test_a_ceremony_another_request_holds_is_refused_without_waiting(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    """ADR-1191 section 7: `SKIP LOCKED`, never a wait for another request's consumption of the same ceremony."""
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    proof = assertion(browser, account.credential_id, proof_begin(client))
    held = "SELECT 1 FROM hub.ceremony WHERE id = %s FOR UPDATE"
    with browser.hub.pool.connection() as other, other.transaction():
        other.execute(held, (uuid.UUID(started["ceremony_id"]),))
        other.execute(held, (uuid.UUID(proof["ceremony_id"]),))
        refused = finish(client, started, credential)
        proof_refused = client.post(f"{BASE}/register/begin", json={"assertion": proof})
    assert (refused.status_code, refused.json()["error"]) == (400, "ceremony_invalid")
    assert (proof_refused.status_code, proof_refused.json()["error"]) == (400, "ceremony_invalid")
    # nothing was consumed: both still succeed once the other transaction ended
    assert finish(client, started, credential).status_code == 200
    assert client.post(f"{BASE}/register/begin", json={"assertion": proof}).status_code == 200


def test_a_finish_of_a_user_disabled_meanwhile_consumes_and_stores_nothing(
    browser: FakeBrowser,
    account: Account,
    client: SignedClient,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = browser.hub
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    found = approval_passkeys._user

    def disabled_meanwhile(principal: Any) -> Any:
        # after the request was authenticated, before its transaction
        owner.execute("UPDATE hub.principal SET disabled_at = %s WHERE id = %s", (hub.clock(), account.user_id))
        return found(principal)

    monkeypatch.setattr(approval_passkeys, "_user", disabled_meanwhile)
    refused = finish(client, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (400, "ceremony_invalid")
    ceremony = uuid.UUID(started["ceremony_id"])
    assert rows(hub, "SELECT used_at IS NOT NULL FROM hub.ceremony WHERE id = %s", ceremony) == [(True,)]
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]
    assert rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'auth.passkey_add'") == [(0,)]


def test_sign_in_passkeys_are_never_excluded(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    # the authenticator that holds a sign-in passkey must be able to hold an approval passkey too
    add_passkey(browser, client, account)
    assert begin(browser, client, account).json()["options"]["excludeCredentials"] == []


def test_an_approval_passkey_never_becomes_a_sign_in_passkey(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    approval = b64url_decode(register(browser, client, account)) or b""
    proof = assertion(browser, account.credential_id, proof_begin(client))
    started = client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": proof}).json()
    credential = browser.authenticator.create(started["options"], credential_id=approval)
    body = {"ceremony_id": started["ceremony_id"], "credential": credential}
    refused = client.post("/v1/passkeys/register/finish", json=body)
    assert (refused.status_code, refused.json()["error"]) == (400, "credential_invalid")
    assert rows(browser.hub, "SELECT count(*) FROM hub.passkey WHERE credential_id = %s", approval) == [(0,)]


def test_releasing_an_unaccepted_registration_releases_its_approval_passkeys(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    register(browser, client, account)
    hub.clock.advance(24 * 3600)
    assert jobs.release_orphan_registrations(hub.app.state.hub) == 1
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey WHERE user_id = %s", account.user_id) == [(0,)]
    kept = rows(hub, "SELECT count(*) FROM hub.row_history WHERE table_name = 'approval_passkey' AND op = 'delete'")
    assert kept == [(1,)]


def test_a_finish_after_the_release_of_its_registration_stores_nothing(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = browser.hub
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    found = approval_passkeys._user

    def release_meanwhile(principal: Any) -> Any:
        # the release runs after the request was authenticated, before its transaction
        hub.clock.advance(24 * 3600)
        assert jobs.release_orphan_registrations(hub.app.state.hub) == 1
        return found(principal)

    monkeypatch.setattr(approval_passkeys, "_user", release_meanwhile)
    refused = finish(client, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (400, "ceremony_invalid")
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]
    assert rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'auth.passkey_add'") == [(0,)]


def test_a_release_during_a_finish_waits_for_nothing_in_a_circle(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finish locks the user's principal row before the ceremony (`ceremonies.consumed`), the order of
    `jobs._release`: a release that runs while the finish holds it skips the user (`SKIP LOCKED`) and releases the
    registration, with the new approval passkey, on its next run."""
    hub = browser.hub
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    skipped: list[int] = []

    def release_meanwhile(**arguments: Any) -> Any:
        hub.clock.advance(24 * 3600)
        skipped.append(jobs.release_orphan_registrations(hub.app.state.hub))
        return verify_registration(**arguments)

    monkeypatch.setattr(approval_passkeys, "verify_registration", release_meanwhile)
    stored = finish(client, started, credential)
    assert stored.status_code == 200, stored.text
    assert skipped == [0]
    assert jobs.release_orphan_registrations(hub.app.state.hub) == 1
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]


def _with_extensions(browser: FakeBrowser, options: dict[str, Any]) -> dict[str, Any]:
    """An attestation whose authenticator data carries an extensions map (flag ED), otherwise valid."""
    key = ec.generate_private_key(ec.SECP256R1())
    raw_id = secrets.token_bytes(32)
    point = point_of(key)
    cose: dict[int, object] = {1: 2, 3: -7, -1: 1, -2: point[1:33], -3: point[33:]}
    auth_data = (
        hashlib.sha256(browser.authenticator.rp_id.encode()).digest()
        + bytes([FLAG_UP | FLAG_UV | FLAG_AT | FLAG_ED])
        + bytes(4)
        + bytes(16)
        + len(raw_id).to_bytes(2, "big")
        + raw_id
        + cbor(cose)
        + cbor({"credProps": {"rk": True}})
    )
    challenge = b64url_decode(options["challenge"]) or b""
    client_data = browser.authenticator._client_data("webauthn.create", challenge, None, {})
    return {
        "id": b64url_encode(raw_id),
        "clientDataJSON": b64url_encode(client_data),
        "attestationObject": b64url_encode(cbor({"fmt": "none", "attStmt": {}, "authData": auth_data})),
        "transports": ["internal"],
    }


def test_an_extension_output_is_refused(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    started = begin(browser, client, account).json()
    refused = finish(client, started, _with_extensions(browser, started["options"]))
    assert (refused.status_code, refused.json()["error"]) == (400, "credential_invalid")
    assert rows(browser.hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]


def test_without_user_verification_nothing_is_stored(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"], flags=FLAG_UP | FLAG_AT)
    refused = finish(client, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (400, "user_verification_missing")
    assert rows(browser.hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]
    # the refusal consumed the ceremony (one attempt per challenge): a valid credential over it is refused too
    again = finish(client, started, browser.authenticator.create(started["options"]))
    assert (again.status_code, again.json()["error"]) == (400, "ceremony_invalid")


def test_another_users_ceremony_is_forbidden(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    started = begin(browser, client, account).json()
    other_account = browser.register(seed_invite(browser.hub))
    other = browser.client(browser.login(other_account))
    credential = browser.authenticator.create(started["options"])
    refused = finish(other, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    # the ceremony is not consumed by the refusal: its owner still finishes it
    own = finish(client, started, credential)
    assert own.status_code == 200, own.text


def test_a_foreign_or_malformed_credential_is_not_found(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    first = register(browser, client, account)
    other = browser.client(browser.login(browser.register(seed_invite(browser.hub))))
    assert other.delete(f"{BASE}/{first}").json()["error"] == "not_found"
    assert client.delete(f"{BASE}/not=b64u").json()["error"] == "not_found"
    assert client.delete(f"{BASE}/{b64url_encode(b'unknown')}").json()["error"] == "not_found"


def test_the_twenty_first_active_one_is_refused(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(approval_passkeys, "PER_USER", 2)
    register(browser, client, account)
    # two registrations opened below the limit: the first takes the last place, the second is refused at its end
    last, late = (begin(browser, client, account).json() for _ in range(2))
    assert finish(client, last, browser.authenticator.create(last["options"])).status_code == 200
    refused = finish(client, late, browser.authenticator.create(late["options"]))
    assert (refused.status_code, refused.json()["error"]) == (413, "quota_exceeded")
    # at the limit the hub says so before the person makes a passkey it would not take
    early = begin(browser, client, account)
    assert (early.status_code, early.json()["error"]) == (413, "quota_exceeded")


def test_a_registration_of_an_id_held_by_a_parallel_one_is_refused_without_waiting(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    raw = b64url_decode(credential["id"]) or b""
    with browser.hub.pool.connection() as other, other.transaction():
        lock_credential_id(other, raw)
        refused = finish(client, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (400, "credential_invalid")
    assert rows(browser.hub, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]


def test_a_sign_in_credential_id_never_becomes_an_approval_passkey(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    started = begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"], credential_id=account.credential_id)
    refused = finish(client, started, credential)
    assert (refused.status_code, refused.json()["error"]) == (400, "credential_invalid")
