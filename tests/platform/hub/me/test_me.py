"""U-HUB-passkeys (identity): `GET /v1/me`, `GET /v1/me/bundles/recovery`, `PUT /v1/me/bundles/{slot}` and
`PUT /v1/me/settings` (03-api.md section 4.1, 02-data-model.md section 2.1, 04-crypto.md sections 4.1, 5.4, 5.5).

Also checks the zero-knowledge rule of 04-crypto.md section 7 for everything registration and login store: no
private key, recovery code or PRF output reaches the database.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from typing import Any

import psycopg.errors
import pytest

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.agents import retirement
from agent_hub.crypto.bundle import RECOVERY_SLOT, open_bundle, passkey_slot, seal_bundle
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.kdf import kek_from_recovery_code
from agent_hub.crypto.keys import ed25519_seed, x25519_private_raw
from agent_hub.crypto.recovery import generate_recovery_code, recovery_id
from agent_hub.events import tally, views
from tests.platform.hub.auth.authenticator import Account, FakeBrowser, point_of, seed_invite
from tests.platform.hub.conftest import HubHarness, SignedClient, switched_off, uuid7
from tests.platform.hub.walking import refused, walk

NO_CONTRACT = {"contract": False}

DEFAULT_FALLBACK = {"own_to_dfx": False, "operator_to_platform": True}
DEFAULT_THEME = {"theme": "system"}
"""The theme of a person who chose nothing, as the hub answers it with work management on or off (WM-04)."""
WORK = {
    "work_notifications": {
        "assigned": True,
        "branches": True,
        "changed": True,
        "conflict_fixes": True,
        "due": True,
        "mentioned": True,
        "offer": True,
        "rule": True,
        "sprint": True,
        "status": True,
    }
}
"""The notification preferences of work management in every settings answer of the test hub, where the feature is on
(ADR-906 section 9; their own tests: tests/platform/hub/watchers/test_kinds.py)."""


def rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


@pytest.fixture
def account(browser: FakeBrowser) -> Account:
    return browser.register(seed_invite(browser.hub))


@pytest.fixture
def client(browser: FakeBrowser, account: Account) -> SignedClient:
    return browser.client(browser.login(account))


# --- GET /v1/me -------------------------------------------------------------------------------------------------------


def test_me_of_a_new_user(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    response = client.get("/v1/me")
    assert response.status_code == 200
    now = format_time(browser.hub.clock())
    assert response.json() == {
        "user_id": account.user_id,
        "identity": {
            "kem_pub": b64url_encode(account.identity.kem_public()),
            "sig_pub": b64url_encode(account.identity.sig_public()),
        },
        "settings": {
            "model_access": "auto",
            "model_id": None,
            "locale": "en",
            "fallback": DEFAULT_FALLBACK,
            **DEFAULT_THEME,
            **WORK,
        },
        "orgs": [],
        "platform_roles": [],
        "unread_notifications": 0,
        "passkeys": [
            {
                "credential_id": b64url_encode(account.credential_id),
                "created_at": now,
                "last_used_at": now,
                "prf_seen": False,
            }
        ],
        "cred_holders": {"epoch": 1, "devices": []},
        # no decision of the user's own changes is open (`agent_hub.models.pending`)
        "access_decisions": {
            "pending": 0,
            "oldest_requested_at": None,
            "failed": 0,
            "children": {"pending": 0, "oldest_requested_at": None},
        },
    }


def seed_org(hub: HubHarness, user: uuid.UUID, *, role: str, removed: bool, offset: int) -> uuid.UUID:
    org, wg = uuid7(hub.clock()), uuid7(hub.clock())
    head = b64url_encode(secrets.token_bytes(32))
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash,"
            " rotation_pending) VALUES (%s, %s, %s, %s, %s, 3, %s, '[]')",
            (org, role == "admin", wg, user, hub.clock() + timedelta(seconds=offset), head),
        )
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, removed_seq)"
            " VALUES (%s, %s, 'user', %s, 1, %s)",
            (org, user, role, 2 if removed else None),
        )
    return org


def test_me_lists_orgs_roles_notifications_and_passkeys(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    user = uuid.UUID(account.user_id)
    older = seed_org(hub, user, role="admin", removed=False, offset=0)
    newer = seed_org(hub, user, role="member", removed=False, offset=1)
    seed_org(hub, user, role="member", removed=True, offset=2)
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'inviter', 1)", (user,)
        )
        for read in (None, None, hub.clock()):
            connection.execute(
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, created_at, read_at)"
                " VALUES (%s, %s, 'task.idle', %s, %s, %s)",
                (uuid.uuid4(), user, older, hub.clock(), read),
            )
        connection.execute(
            "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at, removed_at)"
            " SELECT %s, user_id, public_key, created_at, last_used_at, %s FROM hub.passkey",
            (b"\x09" * 16, hub.clock()),
        )
    hub.clock.advance(5)
    second = browser.authenticator.create(
        {"user": {"id": b64url_encode(user.bytes)}, "challenge": b64url_encode(bytes(32))}
    )
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at, prf_seen)"
            " SELECT %s, user_id, public_key, %s, %s, true FROM hub.passkey WHERE credential_id = %s",
            (b64url_decode(second["id"]), hub.clock(), hub.clock(), account.credential_id),
        )
    body = client.get("/v1/me").json()
    assert [org["org_id"] for org in body["orgs"]] == [str(newer), str(older)]
    assert body["orgs"][1]["role"] == "admin"
    assert body["orgs"][1]["private"] is True
    assert body["orgs"][1]["log_head"]["seq"] == 3
    # no name is chosen for an organization: links carry its ID (ADR-2813)
    assert [(org["unique_name"], org["former_names"]) for org in body["orgs"]] == [(None, []), (None, [])]
    assert body["platform_roles"] == ["inviter"]
    assert body["unread_notifications"] == 2
    assert [key["credential_id"] for key in body["passkeys"]] == [
        second["id"],
        b64url_encode(account.credential_id),
    ]
    assert body["passkeys"][0]["prf_seen"] is True


def test_me_of_a_session_without_identity_is_not_found(browser: FakeBrowser) -> None:
    response = browser.hub.browser().get("/v1/me")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_reads_are_logged(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    browser.hub.flush_read_log()  # the windows of the reads before (ADR-063 section 3)
    assert client.get("/v1/me").status_code == 200
    assert client.get("/v1/me/bundles/recovery").status_code == 200
    # recorded before the answers left the hub, no flush needed
    logged = rows(
        browser.hub,
        "SELECT action, actor_id, result FROM hub.audit WHERE action LIKE 'read.%%' ORDER BY seq DESC LIMIT 2",
    )[::-1]
    user = uuid.UUID(account.user_id)
    assert logged == [("read.me", user, "ok"), ("read.me.bundles.recovery", user, "ok")]


def test_me_needs_a_session(browser: FakeBrowser) -> None:
    assert browser.hub.anon.get("/v1/me").json() == {"error": "signature_missing"}
    assert browser.hub.device().get("/v1/me").json() == {"error": "forbidden"}


# --- bundles ----------------------------------------------------------------------------------------------------------


def test_the_recovery_bundle_unlocks_the_identity(account: Account, client: SignedClient) -> None:
    bundle = client.get("/v1/me/bundles/recovery").json()["bundle_ct"]
    identity = open_bundle(kek_from_recovery_code(account.recovery_code), account.user_id, RECOVERY_SLOT, bundle)
    assert x25519_private_raw(identity.kem) == x25519_private_raw(account.identity.kem)


def test_the_recovery_bundle_of_a_user_without_one_is_not_found(browser: FakeBrowser) -> None:
    response = browser.hub.browser().get("/v1/me/bundles/recovery")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_the_own_passkey_slot_is_stored_and_marks_prf(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    slot = passkey_slot(account.credential_id)
    bundle = browser.passkey_bundle(account)
    assert client.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": bundle}).json() == {}
    browser.hub.clock.advance(1)
    replaced = browser.passkey_bundle(account)
    assert client.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": replaced}).status_code == 200
    stored = rows(browser.hub, "SELECT ct, updated_at FROM hub.identity_bundle WHERE slot = %s", slot)
    assert [(bytes(ct), at) for ct, at in stored] == [(b64url_decode(replaced), browser.hub.clock())]
    assert rows(browser.hub, "SELECT prf_seen FROM hub.passkey") == [(True,)]
    # both writes are audited with the passkey as target (ADR-063 section 2)
    audited = rows(
        browser.hub, "SELECT actor_id::text, target_kind, target_id FROM hub.audit WHERE action = 'auth.passkey_bundle'"
    )
    reference = b64url_encode(account.credential_id)
    assert audited == [(account.user_id, "passkey", reference)] * 2


def test_a_foreign_or_removed_passkey_slot_is_forbidden(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    other = browser.register(seed_invite(browser.hub))
    bundle = browser.passkey_bundle(account)
    for credential in (other.credential_id, secrets.token_bytes(16)):
        response = client.put(f"/v1/me/bundles/{passkey_slot(credential)}", json={"bundle_ct": bundle})
        assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    with browser.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.passkey SET removed_at = %s WHERE credential_id = %s",
            (browser.hub.clock(), account.credential_id),
        )
    second = browser.login(other)
    # The session of `account` is revoked now; the slot of its removed passkey cannot be written by anybody.
    response = browser.client(second).put(
        f"/v1/me/bundles/{passkey_slot(account.credential_id)}", json={"bundle_ct": bundle}
    )
    assert response.json() == {"error": "forbidden"}
    assert rows(browser.hub, "SELECT count(*) FROM hub.identity_bundle WHERE slot LIKE 'passkey:%%'") == [(0,)]


def test_a_passkey_slot_takes_no_recovery_id(account: Account, client: SignedClient) -> None:
    slot = passkey_slot(account.credential_id)
    body = {"bundle_ct": b64url_encode(bytes(40)), "new_recovery_id": recovery_id(generate_recovery_code())}
    response = client.put(f"/v1/me/bundles/{slot}", json=body)
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid"})


@pytest.mark.parametrize("slot", ["passkey:AB", "other", "passkey:"], ids=["non-canonical", "name", "empty"])
def test_a_malformed_slot_is_refused(client: SignedClient, slot: str) -> None:
    response = client.put(
        f"/v1/me/bundles/{slot}", json={"bundle_ct": b64url_encode(bytes(40))}, extensions=NO_CONTRACT
    )
    assert (response.status_code, response.json()) == (400, {"error": "request_invalid"})


def finished_recovery(browser: FakeBrowser, account: Account, *, passkey: bool = True, proof: bool = False) -> Account:
    """A recovery ceremony of the account, used one second later than the recovery slot was written, and the passkey
    its finish added (HUB-11 creates it in `recovery/finish` and `register/finish` uses it); the account with that
    passkey, so a test signs in with it. `passkey=False`: a finish that added nothing (the account as it was);
    `proof=True`: the proof ceremony of `recovery/begin` (with `hub_value`) instead."""
    hub = browser.hub
    hub.clock.advance(1)
    now = hub.clock()
    user = uuid.UUID(account.user_id)
    added = account
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.ceremony (id, kind, challenge, user_id, hub_value, created_at, expires_at, used_at)"
            " VALUES (%s, 'recovery', %s, %s, %s, %s, %s, %s)",
            (uuid7(now), bytes(32), user, bytes(32) if proof else None, now, now + timedelta(seconds=300), now),
        )
        if passkey:
            created = browser.authenticator.create(
                {"user": {"id": b64url_encode(user.bytes)}, "challenge": b64url_encode(bytes(32))}
            )
            credential_id = b64url_decode(created["id"]) or b""
            public_key = point_of(browser.authenticator.credentials[credential_id].private_key)
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, sign_count, transports, created_at,"
                " last_used_at) VALUES (%s, %s, %s, 0, '{}', %s, %s)",
                (credential_id, user, public_key, now, now),
            )
            added = Account(account.user_id, credential_id, account.identity, account.recovery_code, account.cred_key)
    hub.clock.advance(1)
    return added


def recovered_client(browser: FakeBrowser, account: Account, **ceremony: bool) -> SignedClient:
    """A browser session signed in with the passkey of a further `finished_recovery`."""
    return browser.client(browser.login(finished_recovery(browser, account, **ceremony)))


def test_the_recovery_slot_is_replaced_once_after_a_recovery(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    hub = browser.hub
    code = generate_recovery_code()
    bundle = seal_bundle(kek_from_recovery_code(code), account.user_id, RECOVERY_SLOT, account.identity)
    body = {"bundle_ct": bundle, "new_recovery_id": recovery_id(code)}
    recovered = recovered_client(browser, account)
    response = recovered.put("/v1/me/bundles/recovery", json=body)
    assert (response.status_code, response.json()) == (200, {})
    assert rows(hub, "SELECT recovery_id FROM hub.user_identity") == [(recovery_id(code),)]
    assert recovered.get("/v1/me/bundles/recovery").json() == {"bundle_ct": bundle}
    # One replacement per finished recovery.
    again = recovered.put("/v1/me/bundles/recovery", json=body)
    assert (again.status_code, again.json()) == (403, {"error": "forbidden"})
    # A further recovery allows the next one, to the session of its own passkey only; the own current recovery ID
    # is no conflict.
    newer = recovered_client(browser, account)
    for other in (client, recovered):
        refused = other.put("/v1/me/bundles/recovery", json=body)
        assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert newer.put("/v1/me/bundles/recovery", json=body).status_code == 200


def test_the_replacement_after_a_recovery_belongs_to_the_session_of_its_passkey(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    """A session that signed in with another passkey of the user, before or after the recovery, needs an assertion;
    the session of the passkey the recovery added still has its one replacement afterwards."""
    hub = browser.hub
    recovered = finished_recovery(browser, account)
    later = browser.client(browser.login(account))
    body = {"bundle_ct": b64url_encode(bytes(40)), "new_recovery_id": recovery_id(generate_recovery_code())}
    for other in (client, later):
        refused = other.put("/v1/me/bundles/recovery", json=body)
        assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
    assert rows(hub, "SELECT recovery_id FROM hub.user_identity") == [(recovery_id(account.recovery_code),)]
    response = browser.client(browser.login(recovered)).put("/v1/me/bundles/recovery", json=body)
    assert (response.status_code, response.json()) == (200, {})


@pytest.mark.parametrize("ceremony", [{"passkey": False}, {"proof": True}], ids=["nothing-added", "proof-ceremony"])
def test_only_a_finished_recovery_allows_the_replacement(
    browser: FakeBrowser, account: Account, ceremony: dict[str, bool]
) -> None:
    """KOR-01 (review of A-14): a recovery ceremony whose finish added no passkey, or the proof ceremony, is no
    finished recovery."""
    client = recovered_client(browser, account, **ceremony)
    body = {"bundle_ct": b64url_encode(bytes(40)), "new_recovery_id": recovery_id(generate_recovery_code())}
    response = client.put("/v1/me/bundles/recovery", json=body)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})


def test_the_recovery_slot_is_not_replaced_without_a_recovery(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    # A stolen session cannot plant a recovery code of its own or destroy the recovery bundle.
    body = {"bundle_ct": b64url_encode(bytes(40)), "new_recovery_id": recovery_id(generate_recovery_code())}
    response = client.put("/v1/me/bundles/recovery", json=body)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert rows(browser.hub, "SELECT recovery_id FROM hub.user_identity") == [(recovery_id(account.recovery_code),)]
    assert client.get("/v1/me/bundles/recovery").status_code == 200


def test_the_recovery_slot_needs_a_new_recovery_id(client: SignedClient) -> None:
    response = client.put("/v1/me/bundles/recovery", json={"bundle_ct": b64url_encode(bytes(40))})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/new_recovery_id"]}},
    )


def test_a_recovery_id_of_another_user_is_a_conflict(browser: FakeBrowser, account: Account) -> None:
    other = browser.register(seed_invite(browser.hub))
    client = recovered_client(browser, account)
    body = {"bundle_ct": b64url_encode(bytes(40)), "new_recovery_id": recovery_id(other.recovery_code)}
    response = client.put("/v1/me/bundles/recovery", json=body)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})
    assert rows(
        browser.hub, "SELECT recovery_id FROM hub.user_identity WHERE user_id = %s", uuid.UUID(account.user_id)
    ) == [(recovery_id(account.recovery_code),)]


# --- settings ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("access", "model"),
    [
        ("auto", None),
        ("auto", "claude-opus-5-5"),
        ("auto", "deepseek/deepseek-v4-pro"),
        ("platform", "deepseek/deepseek-v4.1-flash-1017"),
        ("api_key", "claude-sonnet-5-5"),
        ("subscription", "claude-haiku-5-5"),
        ("subscription", None),
    ],
)
def test_settings_are_stored(browser: FakeBrowser, client: SignedClient, access: str, model: str | None) -> None:
    settings = {"model_access": access, "model_id": model, "locale": "de"}
    response = client.put("/v1/me/settings", json=settings)
    stored = {**settings, "fallback": DEFAULT_FALLBACK, **DEFAULT_THEME, **WORK}
    assert (response.status_code, response.json()) == (200, stored)
    assert client.get("/v1/me").json()["settings"] == stored
    assert rows(browser.hub, "SELECT updated_at FROM hub.user_settings") == [(browser.hub.clock(),)]
    # the new values are audited (metadata the hub stores in clear, ADR-063 section 2)
    audited = {**settings, **DEFAULT_FALLBACK, **DEFAULT_THEME}
    assert rows(browser.hub, "SELECT detail FROM hub.audit WHERE action = 'settings.put'") == [(audited,)]


def test_the_fallback_settings_are_stored_and_kept(browser: FakeBrowser, client: SignedClient) -> None:
    """KOR-50, ADR-081 section 1: `fallback` is optional; without it the stored values stay."""
    chosen = {"own_to_dfx": True, "operator_to_platform": False}
    settings = {"model_access": "auto", "model_id": None, "locale": "de", "fallback": chosen}
    assert client.put("/v1/me/settings", json=settings).json() == {**settings, **DEFAULT_THEME, **WORK}
    assert client.get("/v1/me").json()["settings"]["fallback"] == chosen
    later = {"model_access": "subscription", "model_id": None, "locale": "en"}
    assert client.put("/v1/me/settings", json=later).json() == {**later, "fallback": chosen, **DEFAULT_THEME, **WORK}
    details = rows(browser.hub, "SELECT detail FROM hub.audit WHERE action = 'settings.put' ORDER BY seq")
    assert [detail[0]["own_to_dfx"] for detail in details] == [True, True]
    back = {**later, "fallback": DEFAULT_FALLBACK}
    assert client.put("/v1/me/settings", json=back).json() == {**back, **DEFAULT_THEME, **WORK}
    # a new row takes the given values
    fresh = {"model_access": "platform", "model_id": None, "locale": "en", "fallback": chosen}
    assert browser.hub.browser().put("/v1/me/settings", json=fresh).json() == {**fresh, **DEFAULT_THEME, **WORK}


def test_overwritten_settings_are_kept(browser: FakeBrowser, client: SignedClient) -> None:
    """Rule E-66: the upsert of `PUT /v1/me/settings` keeps the values it overwrites in `hub.row_history` (scope: the
    user); the reader answers with the new values."""
    first = {"model_access": "auto", "model_id": None, "locale": "de"}
    second = {"model_access": "subscription", "model_id": None, "locale": "en"}
    assert client.put("/v1/me/settings", json=first).status_code == 200
    assert client.put("/v1/me/settings", json=second).status_code == 200
    assert client.get("/v1/me").json()["settings"] == {
        **second,
        "fallback": DEFAULT_FALLBACK,
        **DEFAULT_THEME,
        **WORK,
    }
    [(user,)] = rows(browser.hub, "SELECT user_id FROM hub.user_settings")
    kept = rows(
        browser.hub,
        "SELECT op, row_key, old_values ->> 'model_access', old_values ->> 'locale', sel_kind, sel_id"
        " FROM hub.row_history WHERE table_name = 'user_settings' ORDER BY id",
    )
    # the second put overwrote the first one's values (the first put already overwrote the row of the sign-up)
    assert ("update", {"user_id": str(user)}, "auto", "de", "user", user) in kept
    assert len(kept) == 2


@pytest.mark.parametrize(
    ("access", "model"),
    [("platform", "claude-opus-5-5"), ("api_key", "deepseek/deepseek-v4-pro"), ("auto", "unknown-model")],
)
def test_a_model_outside_the_catalog_is_refused(client: SignedClient, access: str, model: str) -> None:
    response = client.put("/v1/me/settings", json={"model_access": access, "model_id": model, "locale": "en"})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "params_invalid", "detail": {"pointers": ["/model_id"]}},
    )


@pytest.mark.parametrize(
    "body",
    [
        {"model_access": "auto", "model_id": None, "locale": "fr"},
        {"model_access": "other", "model_id": None, "locale": "en"},
        {"model_access": "auto", "locale": "en"},
        {"model_access": "auto", "model_id": " bad", "locale": "en"},
        {"model_access": "auto", "model_id": None, "locale": "en", "density": "compact"},
        {"model_access": "auto", "model_id": None, "locale": "en", "fallback": {"own_to_dfx": True}},
        {"model_access": "auto", "model_id": None, "locale": "en", "fallback": None},
        {"model_access": "auto", "model_id": None, "locale": "en", "theme": "sepia"},
        {"model_access": "auto", "model_id": None, "locale": "en", "theme": None},
    ],
    ids=[
        "locale",
        "access",
        "missing",
        "model-form",
        "unknown",
        "fallback-partial",
        "fallback-null",
        "theme",
        "theme-null",
    ],
)
def test_malformed_settings_are_refused(client: SignedClient, body: dict[str, Any]) -> None:
    response = client.put("/v1/me/settings", json=body, extensions=NO_CONTRACT)
    assert response.status_code == 400
    assert response.json()["error"] == "request_invalid"


def test_settings_of_a_user_without_a_settings_row_are_created(browser: FakeBrowser) -> None:
    settings = {"model_access": "platform", "model_id": None, "locale": "en"}
    assert browser.hub.browser().put("/v1/me/settings", json=settings).json() == {
        **settings,
        "fallback": DEFAULT_FALLBACK,
        **DEFAULT_THEME,
        **WORK,
    }


# --- the theme (ADR-906 section 10, work package WM-04) ---------------------------------------------------------------

PLAIN = {"model_access": "auto", "model_id": None, "locale": "en"}
"""A settings body as a client from before the theme sends it."""


def test_the_theme_is_stored_kept_and_audited(browser: FakeBrowser, client: SignedClient) -> None:
    """`theme` is optional: a body without it keeps the stored theme, so a client from before the theme (and the
    language and model pages, which send none) never resets a person's choice."""
    assert client.put("/v1/me/settings", json={**PLAIN, "theme": "dark"}).json() == {
        **PLAIN,
        "fallback": DEFAULT_FALLBACK,
        "theme": "dark",
        **WORK,
    }
    assert client.get("/v1/me").json()["settings"]["theme"] == "dark"
    assert client.put("/v1/me/settings", json={**PLAIN, "locale": "de"}).json()["theme"] == "dark"
    assert client.put("/v1/me/settings", json={**PLAIN, "theme": "light"}).json()["theme"] == "light"
    assert client.put("/v1/me/settings", json={**PLAIN, "theme": "system"}).json()["theme"] == "system"
    assert rows(browser.hub, "SELECT theme FROM hub.user_settings") == [("system",)]
    details = rows(browser.hub, "SELECT detail FROM hub.audit WHERE action = 'settings.put' ORDER BY seq")
    assert [detail[0]["theme"] for detail in details] == ["dark", "dark", "light", "system"]
    # rule E-66: every overwritten theme stays readable (the row of the sign-up held `system`; the put that changed
    # only the language overwrote no theme)
    kept = rows(
        browser.hub,
        "SELECT old_values ->> 'theme' FROM hub.row_history WHERE table_name = 'user_settings'"
        " AND old_values ? 'theme'",
    )
    assert sorted(old for (old,) in kept) == ["dark", "light", "system"]


def test_a_new_settings_row_takes_the_given_theme(browser: FakeBrowser) -> None:
    body = {**PLAIN, "theme": "light"}
    assert browser.hub.browser().put("/v1/me/settings", json=body).json() == {
        **body,
        "fallback": DEFAULT_FALLBACK,
        **WORK,
    }


def test_a_row_written_by_the_previous_release_has_the_default_theme(
    browser: FakeBrowser, client: SignedClient
) -> None:
    """ADR-906 section 12, invariant 6: the previous hub code inserts and updates `user_settings` without naming the
    column; the row is valid and reads as `system`. The check of the column refuses any other code."""
    [(user,)] = rows(browser.hub, "SELECT user_id FROM hub.user_settings")
    with browser.hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.user_settings WHERE user_id = %s", (user,))
        connection.execute(
            "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
            " VALUES (%s, 'auto', NULL, 'de', now())",
            (user,),
        )
    assert client.get("/v1/me").json()["settings"]["theme"] == "system"
    with pytest.raises(psycopg.errors.CheckViolation), browser.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.user_settings SET theme = 'sepia' WHERE user_id = %s", (user,))


@switched_off
def test_switched_off_the_theme_is_still_read_and_stored(browser: FakeBrowser, client: SignedClient) -> None:
    """Owner decision of 2026-12-18: the theme is no field of work management's switch - while `work_management` is
    off, `GET /v1/me` answers the stored theme and `PUT /v1/me/settings` stores and audits it, as while it is on. The
    other fields of work management stay behind the switch (`work_notifications` is neither answered nor taken)."""
    assert client.get("/v1/me").json()["settings"] == {**PLAIN, "fallback": DEFAULT_FALLBACK, **DEFAULT_THEME}
    stored = {**PLAIN, "fallback": DEFAULT_FALLBACK, "theme": "dark"}
    assert client.put("/v1/me/settings", json={**PLAIN, "theme": "dark"}).json() == stored
    assert client.get("/v1/me").json()["settings"] == stored
    assert rows(browser.hub, "SELECT theme FROM hub.user_settings") == [("dark",)]
    # a body without the theme keeps it
    kept = client.put("/v1/me/settings", json={**PLAIN, "locale": "de"}).json()
    assert kept == {**stored, "locale": "de"}
    assert rows(browser.hub, "SELECT detail FROM hub.audit WHERE action = 'settings.put' ORDER BY seq") == [
        ({**PLAIN, **DEFAULT_FALLBACK, "theme": "dark"},),
        ({**PLAIN, "locale": "de", **DEFAULT_FALLBACK, "theme": "dark"},),
    ]
    # the rest of work management stays behind the switch
    refused = client.put("/v1/me/settings", json={**PLAIN, **WORK}, extensions=NO_CONTRACT)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


# --- the model of the subagents (ADR-1032) ----------------------------------------------------------------------------

SUBAGENTS = "claude-sonnet-5-5"


def _subagent_details(browser: FakeBrowser) -> list[Any]:
    """`subagent_model_id` of every `settings.put` audit row, oldest first ("absent": the row does not carry it)."""
    details = rows(browser.hub, "SELECT detail FROM hub.audit WHERE action = 'settings.put' ORDER BY seq")
    return [detail[0].get("subagent_model_id", "absent") for detail in details]


def test_the_subagent_model_is_stored_kept_cleared_and_audited(browser: FakeBrowser, client: SignedClient) -> None:
    """`subagent_model_id` is optional: a model sets it, a body without it keeps the stored one - so a client from
    before the setting never resets a person's choice - and `null` clears it (like the main agent)."""
    base = {**PLAIN, "fallback": DEFAULT_FALLBACK, **DEFAULT_THEME, **WORK}
    assert client.put("/v1/me/settings", json={**PLAIN, "subagent_model_id": SUBAGENTS}).json() == {
        **base,
        "subagent_model_id": SUBAGENTS,
    }
    assert client.get("/v1/me").json()["settings"] == {**base, "subagent_model_id": SUBAGENTS}
    # a body without the field keeps it, whatever else it changes; the main agent's model is another setting
    later = {"model_access": "auto", "model_id": "claude-opus-5-5", "locale": "de"}
    assert client.put("/v1/me/settings", json=later).json() == {
        **later,
        "fallback": DEFAULT_FALLBACK,
        **DEFAULT_THEME,
        **WORK,
        "subagent_model_id": SUBAGENTS,
    }
    assert rows(browser.hub, "SELECT model_id, subagent_model_id FROM hub.user_settings") == [
        ("claude-opus-5-5", SUBAGENTS)
    ]
    # `null` clears it: the answer of that request echoes the null, every later answer is the one of before
    assert client.put("/v1/me/settings", json={**PLAIN, "subagent_model_id": None}).json() == {
        **base,
        "subagent_model_id": None,
    }
    assert client.get("/v1/me").json()["settings"] == base
    assert client.put("/v1/me/settings", json=PLAIN).json() == base
    assert rows(browser.hub, "SELECT subagent_model_id FROM hub.user_settings") == [(None,)]
    # the audit rows name it while one is set and whenever the request named it
    assert _subagent_details(browser) == [SUBAGENTS, SUBAGENTS, None, "absent"]
    # rule E-66: the overwritten model stays readable
    kept = rows(
        browser.hub,
        "SELECT old_values ->> 'subagent_model_id' FROM hub.row_history WHERE table_name = 'user_settings'"
        " AND old_values ->> 'subagent_model_id' IS NOT NULL",
    )
    assert {old for (old,) in kept} == {SUBAGENTS}


def test_a_new_settings_row_takes_the_given_subagent_model(browser: FakeBrowser) -> None:
    body = {**PLAIN, "subagent_model_id": SUBAGENTS}
    assert browser.hub.browser().put("/v1/me/settings", json=body).json() == {
        **body,
        "fallback": DEFAULT_FALLBACK,
        **DEFAULT_THEME,
        **WORK,
    }


@pytest.mark.parametrize(
    ("access", "model"),
    [
        ("auto", "claude-opus-5-5"),
        ("auto", "deepseek/deepseek-v4-pro"),
        ("platform", "deepseek/deepseek-v4.1-flash-1017"),
        ("api_key", "claude-sonnet-5-5"),
        ("subscription", "claude-haiku-5-5"),
    ],
)
def test_the_subagent_model_takes_what_the_main_agents_model_takes(
    client: SignedClient, access: str, model: str
) -> None:
    """The same list and the same per-access availability as `model_id` (`test_settings_are_stored`)."""
    body = {"model_access": access, "model_id": None, "locale": "en", "subagent_model_id": model}
    response = client.put("/v1/me/settings", json=body)
    assert (response.status_code, response.json()["subagent_model_id"]) == (200, model)


@pytest.mark.parametrize(
    ("access", "model"),
    [("platform", "claude-opus-5-5"), ("api_key", "deepseek/deepseek-v4-pro"), ("auto", "unknown-model")],
)
def test_a_subagent_model_outside_the_catalog_is_refused(
    browser: FakeBrowser, client: SignedClient, access: str, model: str
) -> None:
    """Refused exactly like `model_id` (`test_a_model_outside_the_catalog_is_refused`), with its own pointer."""
    body = {"model_access": access, "model_id": None, "locale": "en", "subagent_model_id": model}
    response = client.put("/v1/me/settings", json=body)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "params_invalid", "detail": {"pointers": ["/subagent_model_id"]}},
    )
    assert rows(browser.hub, "SELECT subagent_model_id FROM hub.user_settings") == [(None,)]
    assert rows(browser.hub, "SELECT count(*) FROM hub.audit WHERE action = 'settings.put'") == [(0,)]


def test_the_main_agents_model_is_refused_first(client: SignedClient) -> None:
    body = {"model_access": "auto", "model_id": "unknown-model", "locale": "en", "subagent_model_id": "unknown-too"}
    assert client.put("/v1/me/settings", json=body).json() == {
        "error": "params_invalid",
        "detail": {"pointers": ["/model_id"]},
    }


@pytest.mark.parametrize("model", [" bad", "", 5, ["claude-sonnet-5-5"]], ids=["form", "empty", "number", "list"])
def test_a_malformed_subagent_model_is_refused(browser: FakeBrowser, client: SignedClient, model: Any) -> None:
    """The field takes a model ID or null; anything else is refused and leaves the stored model as it is."""
    assert client.put("/v1/me/settings", json={**PLAIN, "subagent_model_id": SUBAGENTS}).status_code == 200
    response = client.put("/v1/me/settings", json={**PLAIN, "subagent_model_id": model}, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert rows(browser.hub, "SELECT subagent_model_id FROM hub.user_settings") == [(SUBAGENTS,)]


def test_a_stored_subagent_model_stays_when_only_the_access_changes(browser: FakeBrowser, client: SignedClient) -> None:
    """ADR-1032 section 1: a stored subagent model is checked when it is given, not again by a request that does
    not name it - it stays a required model, and a child no access serves fails visibly instead."""
    assert client.put("/v1/me/settings", json={**PLAIN, "subagent_model_id": SUBAGENTS}).status_code == 200
    moved = {"model_access": "platform", "model_id": None, "locale": "en"}
    assert client.put("/v1/me/settings", json=moved).json()["subagent_model_id"] == SUBAGENTS
    assert rows(browser.hub, "SELECT model_access, subagent_model_id FROM hub.user_settings") == [
        ("platform", SUBAGENTS)
    ]


@pytest.mark.parametrize("name", ["model_id", "subagent_model_id"])
def test_a_save_that_repeats_the_stored_model_is_taken_after_its_end_day(
    browser: FakeBrowser, client: SignedClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """ADR-1027 amendment of 2026-12-29: a client sends the stored model with every save, so from the model's end day
    on the language, the theme and the access can still be saved; the model itself can no longer be chosen."""
    catalog = browser.hub.config.model_catalog
    models = catalog.models()
    ended = next(model for model in catalog.allowed["subscription"] if "retires" in models[model])
    day = str(models[ended]["retires"])
    monkeypatch.setattr(retirement, "today", lambda: "2026-01-01")
    body = {**PLAIN, "model_access": "subscription", name: ended}
    assert client.put("/v1/me/settings", json=body).status_code == 200
    monkeypatch.setattr(retirement, "today", lambda: day)
    for change in ({"locale": "de"}, {"theme": "dark"}, {"model_access": "auto"}):
        body |= change
        response = client.put("/v1/me/settings", json=body)
        assert (response.status_code, response.json()[name]) == (200, ended), change
    # another model takes its place, and then it is no choice any more
    assert client.put("/v1/me/settings", json={**body, name: "claude-opus-5-5"}).status_code == 200
    response = client.put("/v1/me/settings", json=body)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "params_invalid", "detail": {"pointers": [f"/{name}"]}},
    )


def test_a_repeated_model_the_new_access_does_not_allow_is_refused(client: SignedClient) -> None:
    body = {"model_access": "subscription", "model_id": "claude-opus-5-5", "locale": "en"}
    assert client.put("/v1/me/settings", json=body).status_code == 200
    response = client.put("/v1/me/settings", json={**body, "model_access": "platform"})
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/model_id"]})


def test_the_column_of_the_subagent_model_takes_a_model_id_only(browser: FakeBrowser, client: SignedClient) -> None:
    assert client.put("/v1/me/settings", json=PLAIN).status_code == 200
    with pytest.raises(psycopg.errors.CheckViolation), browser.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.user_settings SET subagent_model_id = ''")
    with pytest.raises(psycopg.errors.CheckViolation), browser.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.user_settings SET subagent_model_id = %s", ("m" * 129,))


# --- zero knowledge ---------------------------------------------------------------------------------------------------


def test_no_secret_reaches_the_database(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    slot = passkey_slot(account.credential_id)
    assert client.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": browser.passkey_bundle(account)}).status_code == 200
    browser.login(account)
    secrets_of_the_user = {
        "kem": x25519_private_raw(account.identity.kem),
        "sig": ed25519_seed(account.identity.sig),
        "recovery code": account.recovery_code,
        "credential key": account.cred_key,
        "prf": browser.authenticator.prf(account.credential_id),
    }
    with browser.hub.pool.connection() as connection:
        tables = [
            name
            for (name,) in connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'hub'"
            ).fetchall()
        ]
        dump = b"".join(
            str(row).encode("utf-8") + b"".join(bytes(value) for value in row if isinstance(value, bytes | memoryview))
            for table in tables
            for row in connection.execute(f"SELECT * FROM hub.{table}").fetchall()
        )
    for name, secret in secrets_of_the_user.items():
        assert secret not in dump, name
        assert b64url_encode(secret).encode("ascii") not in dump, name


def test_the_number_of_the_passkeys_is_exact_above_the_bound_of_the_lists(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings show it as the number of the passkeys, never as "more than" the bound (`agent_hub.me.passkeys`)."""
    monkeypatch.setattr(tally, "TOTAL_MAX", 2)
    now = browser.hub.clock()
    with browser.hub.pool.connection() as connection:
        for _ in range(4):
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (secrets.token_bytes(32), uuid.UUID(account.user_id), b"\x04" + bytes(64), now, now),
            )
    assert client.get("/v1/me/passkeys", params={"limit": "1"}).json()["total"] == 5
    assert client.get("/v1/me", params={"passkeys": "1"}).json()["passkeys_total"] == 5


def test_the_passkeys_are_read_by_pages(browser: FakeBrowser, account: Account, client: SignedClient) -> None:
    """`GET /v1/me/passkeys` gives every active passkey once, the newest first, also those of one moment;
    `GET /v1/me?passkeys=<n>` the newest n beside their number, and without it the list stays whole."""
    now = browser.hub.clock()
    with browser.hub.pool.connection() as connection:
        for age, removed in ((1, None), (1, None), (1, None), (2, None), (3, now)):
            connection.execute(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at, removed_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    secrets.token_bytes(1_023),  # the longest ID: more than a cursor holds
                    uuid.UUID(account.user_id),
                    b"\x04" + bytes(64),
                    now - timedelta(days=age),
                    now,
                    removed,
                ),
            )
    me = client.get("/v1/me").json()
    assert "passkeys_total" not in me
    path = "/v1/me/passkeys"
    listed, totals = walk(client, path, "passkeys", limit=2)
    assert totals == {5}
    assert [item["created_at"] for item in listed] == sorted((item["created_at"] for item in listed), reverse=True)
    assert listed[0]["credential_id"] == b64url_encode(account.credential_id)

    def name(item: dict[str, Any]) -> str:
        return str(item["credential_id"])

    assert sorted(listed, key=name) == sorted(me["passkeys"], key=name)
    for limit in (1, 3, 5):
        assert walk(client, path, "passkeys", limit=limit) == (listed, {5})
    newest = client.get("/v1/me", params={"passkeys": "2"}).json()
    assert (newest["passkeys"], newest["passkeys_total"]) == (listed[:2], 5)
    assert {**newest, "passkeys": 0, "passkeys_total": 0} == {**me, "passkeys": 0, "passkeys_total": 0}
    # the other way round (LISTS-VIEWS-ACCOUNT), the digest deciding between those of one moment
    for limit in (1, 2, 5):
        assert walk(client, path, "passkeys", limit=limit, sort="oldest") == (listed[::-1], {5})
        assert walk(client, path, "passkeys", limit=limit, sort="newest") == (listed, {5})
    cursors = {
        sort: client.get(path, params={"sort": sort, "limit": "1"}).json()["next_before"] for sort in views.SORTS
    }
    assert refused(client, path, sort="oldest", before=cursors["newest"]) == ["/before"]
    assert refused(client, path, before=cursors["oldest"]) == ["/before"]
    assert refused(client, path, sort="last_used_at") == ["/sort"]
    assert refused(client, path, before="x") == ["/before"]
    assert refused(client, path, limit="201") == []
    assert refused(client, "/v1/me", passkeys="0") == ["/passkeys"]
    assert browser.hub.anon.get(path).status_code == 401
    browser.hub.flush_read_log()
    assert rows(browser.hub, "SELECT count(*) > 0 FROM hub.audit WHERE action = 'read.me.passkeys'") == [(True,)]
