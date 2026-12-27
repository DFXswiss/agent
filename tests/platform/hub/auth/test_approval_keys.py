"""U-HUB-passkeys (approval keys): the passkey a person signs in with is an approval key of a release (ADR-849 section 5
and ADR-1821 section 2 as amended on 2026-12-26, `agent_hub.auth.approval_keys`).

`GET /v1/me/approval-passkeys` offers the caller's active sign-in passkeys, most recently used first, without a
registration and without a row of its own: a removed one, one whose stored key is no point of P-256 (counted in
`sign_in_unusable` of its page) and another person's are not offered. The answer is one page over both kinds (`limit`,
`after`, `next_after`), so a key used long ago is reached as well, and `first` puts one of the caller's keys in front.
A page reads and checks its own rows only, however many keys the person has.

The barrier in honest code: no ceremony of a sign-in or of a fresh proof holds the challenge of an approval, and the
assertion of an approval is refused as a sign-in and as a fresh proof of the same credential. The other direction (the
assertion of a sign-in is no approval) is `tests/platform/hub/release/test_release_sign_in_key.py`."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.auth import approval_keys, approval_passkeys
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


def listed(client: SignedClient, query: str = "") -> dict[str, Any]:
    response = client.get(BASE + query)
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
        "next_after": None,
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
    # named, it is ignored like any other key that cannot approve
    assert listed(client, f"?first={b64url_encode(second.credential_id)}") == body
    # a page that holds nothing else still names the next one
    newest = browser.hub.clock() + timedelta(days=1)
    execute(
        browser.hub, "UPDATE hub.passkey SET last_used_at = %s WHERE credential_id = %s", newest, second.credential_id
    )
    page = listed(client, "?limit=1")
    assert (page["sign_in_passkeys"], page["sign_in_unusable"]) == ([], 1)
    after = listed(client, f"?limit=1&after={page['next_after']}")
    assert (ids_of(after), after["sign_in_unusable"], after["next_after"]) == (ids(account), 0, None)


def ids_of(page: dict[str, Any]) -> list[str]:
    """The credential IDs of a page in the order over both kinds."""
    return [str(key["credential_id"]) for name in ("sign_in_passkeys", "approval_passkeys") for key in page[name]]


def seeded(hub: HubHarness, account: Account, count: int, table: str = "passkey") -> list[str]:
    """`count` further keys of the account, stored in the hub's order: sign-in passkeys each used a day before the one
    before it (two of them at the same time), dedicated ones each a minute younger."""
    now, found = hub.clock(), []
    for n in range(count):
        raw = bytes([n]) + secrets.token_bytes(15)
        point = point_of(ec.generate_private_key(ec.SECP256R1()))
        used: datetime = now - timedelta(days=1 + (n if n != 1 else 0))
        if table == "passkey":
            query = "INSERT INTO hub.passkey (last_used_at, credential_id, user_id, public_key, created_at)"
        else:
            query = "INSERT INTO hub.approval_passkey (sign_count, credential_id, user_id, public_key, created_at)"
        first = used if table == "passkey" else 0
        made = now if table == "passkey" else now + timedelta(minutes=n)
        execute(hub, f"{query} VALUES (%s, %s, %s, %s, %s)", first, raw, account.user_id, point, made)
        found.append(b64url_encode(raw))
    return found


def pages(client: SignedClient, limit: int, first: str = "") -> list[dict[str, Any]]:
    """Every page of the list, each with the same `first`."""
    named = f"&first={first}" if first else ""
    found = [listed(client, f"?limit={limit}{named}")]
    while found[-1]["next_after"] is not None:
        found.append(listed(client, f"?limit={limit}&after={found[-1]['next_after']}{named}"))
    return found


@pytest.mark.parametrize("limit", [1, 7, 10, 26, 27, 100])
def test_every_active_key_is_reached_page_by_page(
    browser: FakeBrowser, account: Account, client: SignedClient, limit: int
) -> None:
    signs_in = ids(account) + seeded(browser.hub, account, 22)
    dedicated = seeded(browser.hub, account, 4, "approval_passkey")
    read = pages(client, limit)
    assert [key for page in read for key in ids_of(page)] == signs_in + dedicated
    assert [len(ids_of(page)) for page in read[:-1]] == [limit] * (len(read) - 1)
    assert 0 < len(ids_of(read[-1])) <= limit


@pytest.mark.parametrize("limit", [1, 5, 10, 100])
def test_the_pages_together_count_each_unusable_passkey_once(
    browser: FakeBrowser, account: Account, client: SignedClient, limit: int
) -> None:
    """Unusable keys of both kinds on the first, a middle and the last page: none is offered, and the pages count each
    unusable sign-in passkey once, also with a key named by `first`."""
    signs_in = ids(account) + seeded(browser.hub, account, 12)
    dedicated = seeded(browser.hub, account, 4, "approval_passkey")
    for table, broken in (("passkey", (signs_in[1], signs_in[7], signs_in[12])), ("approval_passkey", dedicated[3:])):
        for credential in broken:
            query = f"UPDATE hub.{table} SET public_key = %s WHERE credential_id = %s"
            execute(browser.hub, query, OFF_CURVE, b64url_decode(credential))
    usable = [key for n, key in enumerate(signs_in) if n not in (1, 7, 12)] + dedicated[:3]
    for first in ("", dedicated[0], dedicated[3]):
        read = pages(client, limit, first)
        assert sorted(key for page in read for key in ids_of(page)) == sorted(usable)
        # the unusable dedicated one is no sign-in passkey
        assert sum(page["sign_in_unusable"] for page in read) == 3


def test_a_page_checks_its_own_keys_only(
    browser: FakeBrowser, account: Account, client: SignedClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The work of a page is bounded by its limit, not by the number of the person's keys (KONZEPT E-87)."""
    every = ids(account) + seeded(browser.hub, account, 30)
    usable = approval_keys.usable
    checked: list[bytes] = []

    def counted(point: bytes) -> bool:
        checked.append(point)
        return usable(point)

    monkeypatch.setattr(approval_keys, "usable", counted)
    page = listed(client, "?limit=5")
    assert (ids_of(page), len(checked)) == (every[:5], 5)
    checked.clear()
    # the named key is checked once more than the others are
    assert ids_of(listed(client, f"?limit=5&after={page['next_after']}&first={every[20]}")) == every[5:10]
    assert len(checked) == 6


def test_a_page_reads_its_sign_in_passkeys_from_the_index(browser: FakeBrowser, account: Account) -> None:
    """ADR-1191: a range of `passkey_user_used` that begins at the page's place, and no sort of all the passkeys."""
    values = {"user": account.user_id, "first": b"", "at": browser.hub.clock(), "id": b"", "rows": 11}
    with browser.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
            connection.execute(f"SET LOCAL {setting} = off")
        found = connection.execute(f"EXPLAIN {approval_passkeys._LISTED['sign_in']}", values).fetchall()
    plan = [str(row[0]) for row in found]
    assert any("passkey_user_used" in line for line in plan), plan
    assert any("Index Cond" in line and "last_used_at <=" in line for line in plan), plan
    assert not any("Sort" in line for line in plan), plan


@pytest.mark.parametrize("limit", [1, 10, 100])
def test_the_named_key_comes_first_and_only_once(
    browser: FakeBrowser, account: Account, client: SignedClient, limit: int
) -> None:
    signs_in = ids(account) + seeded(browser.hub, account, 22)
    dedicated = seeded(browser.hub, account, 2, "approval_passkey")
    every = signs_in + dedicated
    for chosen in (signs_in[-1], dedicated[1], signs_in[0]):
        read = pages(client, limit, chosen)
        assert chosen in ids_of(read[0])
        together = [key for page in read for key in ids_of(page)]
        assert sorted(together) == sorted(every)
        assert [key for key in together if key != chosen] == [key for key in every if key != chosen]


@pytest.mark.parametrize("table", ["passkey", "approval_passkey"])
def test_a_removed_key_stays_away_while_another_credential_has_its_point(
    browser: FakeBrowser, account: Account, client: SignedClient, table: str
) -> None:
    """A key is its credential ID: an active credential with the same public point keeps no removed one on the page."""
    gone, kept = seeded(browser.hub, account, 2, table)
    query = f"UPDATE hub.{table} SET public_key = (SELECT public_key FROM hub.{table} WHERE credential_id = %s)"
    execute(browser.hub, f"{query} WHERE credential_id = %s", b64url_decode(gone), b64url_decode(kept))
    assert ids_of(listed(client, f"?first={gone}")).count(gone) == 1
    ended = "removed_at" if table == "passkey" else "retired_at"
    query = f"UPDATE hub.{table} SET {ended} = %s WHERE credential_id = %s"
    execute(browser.hub, query, browser.hub.clock(), b64url_decode(gone))
    for named in ("", f"?first={gone}"):
        assert sorted(ids_of(listed(client, named))) == sorted([*ids(account), kept])


def test_a_key_that_is_not_the_callers_active_one_is_ignored(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    second = add_passkey(browser, client, account)
    [retired] = seeded(browser.hub, account, 1, "approval_passkey")
    other = browser.register(seed_invite(browser.hub))
    [foreign] = seeded(browser.hub, other, 1, "approval_passkey")
    assert client.delete(f"/v1/passkeys/{b64url_encode(second.credential_id)}").status_code == 200
    assert client.delete(f"{BASE}/{retired}").status_code == 200
    plain = listed(client)
    unknown = b64url_encode(secrets.token_bytes(16))
    for named in (*ids(second, other), retired, foreign, unknown):
        assert listed(client, f"?first={named}") == plain


def cursor(**changed: Any) -> str:
    """A cursor of the listing's shape with `changed` in it."""
    return b64url_encode(json.dumps({"at": 1, "id": "YQ", "kind": "sign_in"} | changed, separators=(",", ":")).encode())


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        *[(f"limit={value}", None) for value in ("0", "101", "-1", "010", "ten", "")],
        *[(f"first={value}", "/first") for value in ("", "Y", "YR", "a%20b", b64url_encode(bytes(1024)))],
        *[(f"after={value}", "/after") for value in ("", "0", "YR", "bnVsbA", "a" * 2049, b64url_encode(b"\xff"))],
        (f"after={cursor(kind='other')}", "/after"),
        (f"after={cursor(kind=[])}", "/after"),
        (f"after={cursor(at='1')}", "/after"),
        (f"after={cursor(at=True)}", "/after"),
        (f"after={cursor(at=10**17)}", "/after"),
        (f"after={cursor(at=10**30)}", "/after"),
        (f"after={cursor(id=7)}", "/after"),
        (f"after={cursor(id='YR')}", "/after"),
        (f"after={cursor(id=b64url_encode(bytes(1024)))}", "/after"),
        (f"after={cursor(more=1)}", "/after"),
        (f"after={b64url_encode(b'{ }')}", "/after"),
    ],
)
def test_a_value_the_listing_does_not_know_is_refused(client: SignedClient, query: str, pointer: str | None) -> None:
    refused = client.get(f"{BASE}?{query}", extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), query
    if pointer is not None:
        assert refused.json()["detail"] == {"pointers": [pointer]}


def test_a_cursor_of_the_longest_credential_id_is_read(
    browser: FakeBrowser, account: Account, client: SignedClient
) -> None:
    now = browser.hub.clock()
    raw, point = b"\xff" * approval_passkeys.CREDENTIAL_MAX, point_of(ec.generate_private_key(ec.SECP256R1()))
    execute(
        browser.hub,
        "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        raw,
        account.user_id,
        point,
        now,
        now + timedelta(days=1),
    )
    page = listed(client, "?limit=1")
    assert ids_of(page) == [b64url_encode(raw)]
    assert len(page["next_after"]) <= approval_passkeys.CURSOR_MAX
    assert ids_of(listed(client, f"?limit=1&after={page['next_after']}")) == ids(account)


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
