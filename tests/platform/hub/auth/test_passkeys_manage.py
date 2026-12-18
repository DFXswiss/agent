"""U-HUB-passkeys (management): `POST /v1/passkeys/register/begin {add:true}` and `DELETE /v1/passkeys/{id}`
(03-api.md section 4.1, 04-crypto.md section 5.6).

A signed-in user adds a passkey (ceremony of kind `add_passkey`, opened only after a fresh assertion of an active
passkey of the user, finished by HUB-03's `register/finish`), logs in with it and uploads its slot; the user is
notified of the added passkey (`passkey_added`); a passkey is removed with its slot, its sessions and their open
streams; the last one is refused (`last_passkey`); foreign, unknown and removed passkeys are `not_found`. Audit
`auth.passkey_add|remove`.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.auth import passkeys_manage
from agent_hub.auth.ceremonies import credential_reference
from agent_hub.errors import HubError
from tests.platform.hub.auth.authenticator import FLAG_UP, Account, FakeBrowser, seed_invite
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import World
from tests.platform.hub.stream.support import free_port, live_hub

NO_CONTRACT = {"contract": False}
LIVE_PORT_OFFSET = 19


def rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def proof_begin(client: SignedClient) -> dict[str, Any]:
    """`POST /v1/me/recovery/begin`: the ceremony of a fresh passkey assertion (KOR-01)."""
    response = client.post("/v1/me/recovery/begin", json={})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def assertion(browser: FakeBrowser, credential_id: bytes, started: dict[str, Any], **get: Any) -> dict[str, str]:
    """`get()` over the ceremony challenge with the passkey `credential_id`."""
    challenge = b64url_decode(started["challenge"]) or b""
    signed = browser.authenticator.get(credential_id, challenge, **get)
    return {
        "ceremony_id": started["ceremony_id"],
        "credential_id": b64url_encode(credential_id),
        "authenticator_data": b64url_encode(signed["authenticator_data"]),
        "client_data_json": b64url_encode(signed["client_data_json"]),
        "signature": b64url_encode(signed["signature"]),
    }


def add_begin(browser: FakeBrowser, client: SignedClient, account: Account) -> Any:
    """`register/begin {add: true, assertion}` with a fresh assertion of the passkey of `account`."""
    proof = assertion(browser, account.credential_id, proof_begin(client))
    return client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": proof})


def add_passkey(browser: FakeBrowser, client: SignedClient, account: Account) -> Account:
    """04-crypto.md 5.6: fresh assertion, begin (signed), create, finish; the account with the new credential."""
    begin = add_begin(browser, client, account)
    assert begin.status_code == 200, begin.text
    started = begin.json()
    assert started["user_id"] == account.user_id
    credential = browser.authenticator.create(started["options"])
    finish = client.post(
        "/v1/passkeys/register/finish", json={"ceremony_id": started["ceremony_id"], "credential": credential}
    )
    assert finish.status_code == 200, finish.text
    assert finish.json() == {"user_id": account.user_id, "credential_id": credential["id"]}
    raw = b64url_decode(credential["id"]) or b""
    return Account(account.user_id, raw, account.identity, account.recovery_code, account.cred_key)


@pytest.fixture
def account(browser: FakeBrowser) -> Account:
    return browser.register(seed_invite(browser.hub))


@pytest.fixture
def client(browser: FakeBrowser, account: Account) -> SignedClient:
    return browser.client(browser.login(account))


def active(hub: HubHarness, account: Account) -> list[str]:
    found = rows(
        hub,
        "SELECT credential_id FROM hub.passkey WHERE user_id = %s AND removed_at IS NULL ORDER BY created_at",
        account.user_id,
    )
    return [b64url_encode(bytes(row[0])) for row in found]


def test_add_a_passkey_and_use_it(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    begin = add_begin(browser, client, account)
    options = begin.json()["options"]
    assert [item["id"] for item in options["excludeCredentials"]] == [b64url_encode(account.credential_id)]
    assert rows(hub, "SELECT kind, user_id::text FROM hub.ceremony WHERE id = %s", begin.json()["ceremony_id"]) == [
        ("add_passkey", account.user_id)
    ]
    hub.clock.advance(1)
    second = add_passkey(browser, client, account)
    assert active(hub, account) == [b64url_encode(account.credential_id), b64url_encode(second.credential_id)]
    session = browser.login(second)
    other = browser.client(session)
    slot = "passkey:" + b64url_encode(second.credential_id)
    put = other.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": browser.passkey_bundle(second)})
    assert put.status_code == 200, put.text
    me = other.get("/v1/me").json()
    assert [item["credential_id"] for item in me["passkeys"]] == active(hub, account)[::-1]
    audit = rows(hub, "SELECT actor_id::text, target_id FROM hub.audit WHERE action = 'auth.passkey_add'")
    assert audit == [(account.user_id, b64url_encode(second.credential_id))]
    # each opened addition audits its proof with the confirming passkey (twice here: two begins)
    proofs = rows(
        hub,
        "SELECT actor_id::text, target_kind, target_id FROM hub.audit WHERE action = 'auth.recovery'"
        " AND detail->>'step' = 'passkey_add'",
    )
    assert proofs == [(account.user_id, "passkey", b64url_encode(account.credential_id))] * 2


def test_add_ceremony_belongs_to_its_user(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    started = add_begin(browser, client, account).json()
    credential = browser.authenticator.create(started["options"])
    stranger = browser.hub.browser()
    response = stranger.post(
        "/v1/passkeys/register/finish", json={"ceremony_id": started["ceremony_id"], "credential": credential}
    )
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})


def transactions(hub: HubHarness, proof: str, ceremony: str, credential_id: bytes) -> dict[str, str]:
    """The transactions (`xmin`) that last wrote the consumed proof ceremony, the passkey that gave the proof (its
    counter), the newest audit row of that proof and the new ceremony."""
    query = (
        "SELECT (SELECT xmin::text FROM hub.ceremony WHERE id = %s), (SELECT xmin::text FROM hub.passkey"
        " WHERE credential_id = %s), (SELECT xmin::text FROM hub.audit WHERE action = 'auth.recovery'"
        " AND detail->>'step' = 'passkey_add' ORDER BY seq DESC LIMIT 1),"
        " (SELECT xmin::text FROM hub.ceremony WHERE id = %s)"
    )
    [found] = rows(hub, query, uuid.UUID(proof), credential_id, uuid.UUID(ceremony))
    return dict(zip(("proof", "counter", "audit", "ceremony"), found, strict=True))


def test_the_add_ceremony_is_stored_in_the_commit_of_the_proof(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    """ADR-1191 section 4: the passkey's counter, the audit row of the proof and the new `add_passkey` ceremony are one
    transaction, so the begin waits for two flushes of the write-ahead log, not three; the consumed proof ceremony
    stays a commit of its own before it (a failed assertion consumes it as well, see the refusals below)."""
    started = proof_begin(client)
    signed = assertion(browser, account.credential_id, started)
    begun = client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": signed})
    assert begun.status_code == 200, begun.text
    found = transactions(browser.hub, started["ceremony_id"], begun.json()["ceremony_id"], account.credential_id)
    assert found["counter"] == found["audit"] == found["ceremony"], found
    assert found["proof"] != found["ceremony"], found


def add_ceremonies(hub: HubHarness) -> int:
    return int(rows(hub, "SELECT count(*) FROM hub.ceremony WHERE kind = 'add_passkey'")[0][0])


def test_a_session_alone_adds_no_passkey(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    hub.clock.advance(3 * 3600)
    response = client.post("/v1/passkeys/register/begin", json={"add": True}, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert add_ceremonies(hub) == 0
    # a fresh assertion of the user's passkey opens the ceremony at any age of the session
    assert add_begin(browser, client, account).status_code == 200
    assert add_ceremonies(hub) == 1


@pytest.mark.parametrize(
    ("case", "refusal"),
    [
        ("used", (400, "ceremony_invalid")),
        ("expired", (400, "ceremony_invalid")),
        ("foreign-ceremony", (400, "ceremony_invalid")),
        ("foreign-passkey", (400, "credential_invalid")),
        ("signature", (401, "signature_invalid")),
        ("no-uv", (400, "user_verification_missing")),
    ],
)
def test_the_assertion_must_be_fresh_and_of_an_own_active_passkey(
    browser: FakeBrowser, account: Account, client: SignedClient, case: str, refusal: tuple[int, str]
) -> None:
    hub = browser.hub
    other_browser = FakeBrowser(hub, browser.authenticator)
    other = other_browser.register(seed_invite(hub))
    started = proof_begin(client)
    signer = account.credential_id
    get: dict[str, Any] = {}
    if case == "used":
        signed = assertion(browser, signer, started)
        assert client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": signed}).status_code == 200
    elif case == "expired":
        hub.clock.advance(301)
    elif case == "foreign-ceremony":
        started = proof_begin(other_browser.client(other_browser.login(other)))
    elif case == "foreign-passkey":
        signer = other.credential_id
    else:
        get = {"corrupt": True} if case == "signature" else {"flags": FLAG_UP}
    before = add_ceremonies(hub)
    signed = assertion(browser, signer, started, **get)
    response = client.post("/v1/passkeys/register/begin", json={"add": True, "assertion": signed})
    assert (response.status_code, response.json()) == (refusal[0], {"error": refusal[1]})
    assert add_ceremonies(hub) == before


def test_the_user_is_notified_of_an_added_passkey(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    hub.clock.advance(1)
    second = add_passkey(browser, client, account)
    query = "SELECT kind, org_id, ref FROM hub.notification WHERE recipient_id = %s"
    found = rows(hub, query, uuid.UUID(account.user_id))
    assert found == [("agent.account_change", None, f"passkey_added::{credential_reference(second.credential_id)}")]


def test_remove_a_passkey(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    hub.clock.advance(1)
    second = add_passkey(browser, client, account)
    other = browser.client(browser.login(second))
    put = client.put(
        f"/v1/me/bundles/passkey:{b64url_encode(account.credential_id)}",
        json={"bundle_ct": browser.passkey_bundle(account)},
    )
    assert put.status_code == 200
    hub.clock.advance(1)
    response = other.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
    assert (response.status_code, response.json()) == (200, {})
    assert active(hub, account) == [b64url_encode(second.credential_id)]
    assert rows(hub, "SELECT slot FROM hub.identity_bundle WHERE user_id = %s ORDER BY slot", account.user_id) == [
        ("recovery",)
    ]
    # rule E-66: the removed passkey's bundle is kept in row_history without its sealed content
    slot = f"passkey:{b64url_encode(account.credential_id)}"
    removed = [row for row in history(hub.pool, "identity_bundle", "delete") if row[1]["slot"] == slot]
    assert [(row[3], row[4], "ct" in row[2]) for row in removed] == [("user", account.user_id, False)]
    # the passkey row itself stays, marked removed; its removal is kept in row_history (the mark it replaced)
    marked = rows(hub, "SELECT removed_at FROM hub.passkey WHERE credential_id = %s", account.credential_id)
    assert marked == [(hub.clock(),)]
    passkeys = [row for row in history(hub.pool, "passkey") if row[2].get("removed_at", "x") is None]
    assert [(row[0], row[3], row[4]) for row in passkeys] == [("update", "user", account.user_id)]
    # the session certified by the removed passkey has ended
    refused = client.get("/v1/me")
    assert (refused.status_code, refused.json()) == (401, {"error": "key_revoked"})
    ended = rows(hub, "SELECT ended_at FROM hub.browser_session WHERE credential_id = %s", account.credential_id)
    assert ended == [(hub.clock(),)]
    audit = rows(
        hub,
        "SELECT actor_id::text, target_kind, target_id, detail FROM hub.audit WHERE action = %s",
        "auth.passkey_remove",
    )
    reference = b64url_encode(account.credential_id)
    assert audit == [(account.user_id, "passkey", reference, {"passkey_id": reference})]
    # the removed passkey can no longer log in, nor be removed again
    begin = browser.login_begin()
    certificate, _key, _statement = browser.certificate(b64url_decode(begin["hub_value"]) or b"", account.credential_id)
    login = hub.anon.post(
        "/v1/passkeys/login/finish", json={"ceremony_id": begin["ceremony_id"], "certificate": certificate}
    )
    assert (login.status_code, login.json()) == (400, {"error": "credential_invalid"})
    again = other.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
    assert (again.status_code, again.json()) == (404, {"error": "not_found"})


def test_removing_a_passkey_ends_the_open_streams_of_its_sessions(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    hub.clock.advance(1)
    second = add_passkey(browser, client, account)
    other = browser.client(browser.login(second))
    world = World(hub)
    org = world.public_org(world.user())
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user',"
            " 'member', 0)",
            (org.id, account.user_id),
        )
    assert client.key is not None
    assert other.key is not None
    with live_hub(hub, free_port(LIVE_PORT_OFFSET)) as live:
        removed = live.stream(client.key, org=org.id, account="1")
        kept = live.stream(other.key, org=org.id, account="1")
        for stream in (removed, kept):
            hello = stream.frame()
            assert hello is not None
            assert hello.event == "hello"
        response = other.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
        assert (response.status_code, response.json()) == (200, {})
        # the stream of the removed passkey's session ends at once; the other session's stream stays open
        assert removed.ended()
        assert not kept.ended(0.2)


def test_the_last_passkey_stays(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    response = client.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
    assert (response.status_code, response.json()) == (403, {"error": "last_passkey"})
    assert active(browser.hub, account) == [b64url_encode(account.credential_id)]


def test_removing_the_own_session_passkey_ends_that_session(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    browser.hub.clock.advance(1)
    add_passkey(browser, client, account)
    response = client.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
    assert response.status_code == 200
    assert client.get("/v1/me").json() == {"error": "key_revoked"}


def test_foreign_unknown_and_malformed_passkeys_are_not_found(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    other = browser.register(seed_invite(browser.hub))
    browser.hub.clock.advance(1)
    add_passkey(browser, client, account)
    for target in (b64url_encode(other.credential_id), b64url_encode(b"\x01" * 16)):
        response = client.delete(f"/v1/passkeys/{target}")
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    response = client.delete("/v1/passkeys/AB", extensions=NO_CONTRACT)  # not canonical b64u
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert len(active(browser.hub, other)) == 1


def test_anonymous_removal_is_refused(browser: FakeBrowser, account: Account) -> None:
    response = browser.hub.anon.delete(f"/v1/passkeys/{b64url_encode(account.credential_id)}")
    assert (response.status_code, response.json()["error"]) == (401, "signature_missing")


def test_parallel_removals_keep_one_passkey(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    hub = browser.hub
    hub.clock.advance(1)
    second = add_passkey(browser, client, account)
    context = hub.app.state.hub
    principal = client.key.principal if client.key is not None else None
    assert principal is not None
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def remove(credential: bytes) -> None:
        barrier.wait()
        try:
            passkeys_manage.remove(context, principal, b64url_encode(credential))
            outcomes.append("removed")
        except HubError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=remove, args=(raw,)) for raw in (account.credential_id, second.credential_id)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["last_passkey", "removed"]
    assert len(active(hub, account)) == 1
