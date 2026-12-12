"""U-RUN-relay (ADR-538 section 3a, 04-crypto.md section 4.15c): a session grant sealed by the central executor opens
with the guest's boot key only, for its own session only; the executor keeps the token's digest only."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import relay_grant
from agent_runner.relay import grants

SESSION = "01a269d0-0000-7000-8000-000000000001"
OTHER = "01a269d0-0000-7000-8000-000000000002"
DEVICE = "01a269d0-0000-7000-8000-000000000003"
EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
GRANT = "01a269d0-0000-7000-8000-000000000005"
TOKEN = bytes(range(32))
NOW = datetime(2026, 12, 12, 12, 0, 0, 123000, tzinfo=UTC)
RELAY = "https://relay.example/relay/v1"


class Boot:
    """The guest's boot key as `agent_guest.bootkey.BootKey` uses it: pyca's HPKE suite of 04-crypto.md section 1."""

    def __init__(self) -> None:
        self.private = X25519PrivateKey.generate()
        self.suite = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)

    @property
    def public_text(self) -> str:
        return base64.urlsafe_b64encode(self.private.public_key().public_bytes_raw()).rstrip(b"=").decode()

    def open(self, info: bytes, sealed: bytes) -> bytes:
        opened: bytes = self.suite.decrypt(sealed, self.private, info=info)
        return opened


def issued(boot: Boot, session: str = SESSION) -> grants.Issued:
    return grants.issue(
        session_id=session,
        device_id=DEVICE,
        executor=EXECUTOR,
        boot_key=boot.public_text,
        family="claude",
        wire="anthropic-messages",
        relay=RELAY,
        now=NOW,
        token=TOKEN,
        grant_id=GRANT,
    )


def test_the_guest_opens_the_grant_the_executor_sealed() -> None:
    boot = Boot()
    grant = issued(boot)
    assert grant.token_digest == grants.digest(TOKEN)
    assert grant.item() == {
        "session_id": SESSION,
        "grant_id": GRANT,
        "boot_key": boot.public_text,
        "sealed": grant.sealed,
    }
    opened = relay_grant.open_grant(boot, SESSION, GRANT, grant.sealed)
    assert (opened.grant_id, opened.session_id, opened.relay, opened.wire) == (
        GRANT,
        SESSION,
        RELAY,
        "anthropic-messages",
    )
    assert grants.bearer(f"Bearer {opened.token}") == TOKEN
    # the token is in the opened grant's memory only: never in its text
    assert opened.token not in repr(opened)
    assert opened.token not in repr(grant)


def test_the_document() -> None:
    document = json.loads(
        grants.document(
            grant_id=GRANT,
            session_id=SESSION,
            device_id=DEVICE,
            executor=EXECUTOR,
            family="claude",
            wire="anthropic-messages",
            relay=RELAY,
            token=TOKEN,
            issued_at=NOW,
        )
    )
    assert document == {
        "device_id": DEVICE,
        "executor": EXECUTOR,
        "family": "claude",
        "grant_id": GRANT,
        "issued_at": "2026-12-12T12:00:00.123Z",
        "relay": RELAY,
        "session_id": SESSION,
        "token": base64.urlsafe_b64encode(TOKEN).rstrip(b"=").decode(),
        "v": 1,
        "wire": "anthropic-messages",
    }


def test_another_boot_key_cannot_open_it() -> None:
    grant = issued(Boot())
    with pytest.raises(relay_grant.GrantStale):
        relay_grant.open_grant(Boot(), SESSION, GRANT, grant.sealed)


def test_a_grant_of_one_session_does_not_open_as_another_sessions() -> None:
    boot = Boot()
    grant = issued(boot, OTHER)
    with pytest.raises(relay_grant.GrantStale):
        relay_grant.open_grant(boot, SESSION, GRANT, grant.sealed)


def test_a_changed_byte_does_not_open() -> None:
    boot = Boot()
    raw = bytearray(base64.urlsafe_b64decode(issued(boot).sealed + "=="))
    raw[-1] ^= 1
    changed = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    with pytest.raises(relay_grant.GrantStale):
        relay_grant.open_grant(boot, SESSION, GRANT, changed)


def sealed_document(boot: Boot, session: str, document: Any) -> str:
    text = document if isinstance(document, bytes) else json.dumps(document).encode()
    return grants.seal(boot.public_text, session, text)


def good() -> dict[str, Any]:
    return {
        "device_id": DEVICE,
        "executor": EXECUTOR,
        "family": "claude",
        "grant_id": GRANT,
        "issued_at": "2026-12-12T12:00:00.000Z",
        "relay": RELAY,
        "session_id": SESSION,
        "token": "A" * 43,
        "v": 1,
        "wire": "anthropic-messages",
    }


@pytest.mark.parametrize(
    "document",
    [
        b"not json",
        [1],
        {**good(), "extra": 1},
        {**good(), "v": 2},
        {**good(), "session_id": OTHER},
        {**good(), "grant_id": OTHER},
        {**good(), "relay": "ftp://x"},
        {**good(), "relay": 5},
        {**good(), "wire": "Bad Wire"},
        {**good(), "token": "short"},
    ],
)
def test_a_document_out_of_form_is_invalid(document: Any) -> None:
    boot = Boot()
    with pytest.raises(relay_grant.GrantInvalid):
        relay_grant.open_grant(boot, SESSION, GRANT, sealed_document(boot, SESSION, document))


@pytest.mark.parametrize("sealed", ["a+b", "A"])
def test_a_sealed_text_out_of_form_is_invalid(sealed: str) -> None:
    with pytest.raises(relay_grant.GrantInvalid):
        relay_grant.open_grant(Boot(), SESSION, GRANT, sealed)


def test_the_loopback_relay_of_a_test_double_opens() -> None:
    boot = Boot()
    document = {**good(), "relay": "http://127.0.0.1:8080/relay/v1/"}
    found = relay_grant.open_grant(boot, SESSION, GRANT, sealed_document(boot, SESSION, document))
    assert found.relay == "http://127.0.0.1:8080/relay/v1"


def test_the_credential_body_carries_the_grant_and_the_policy_only() -> None:
    grant = relay_grant.Grant(GRANT, SESSION, RELAY, "anthropic-messages", "T" * 43)
    request = {
        "relay": {"grant_id": GRANT, "sealed": "x"},
        "access": "subscription",
        "models_allowed": [{"model_id": "m", "context_window": 1}],
        "budget": {"usd_per_day": 1.0, "spent_usd": 0.0},
    }
    assert relay_grant.credential_body(grant, request) == {
        "upstream_base_url": f"{RELAY}/anthropic-messages",
        "auth_header": "authorization",
        "auth_value": "Bearer " + "T" * 43,
        "extra_headers": [],
        "relay": True,
        "access": "subscription",
        "models_allowed": [{"model_id": "m", "context_window": 1}],
        "budget": {"usd_per_day": 1.0, "spent_usd": 0.0},
    }


@pytest.mark.parametrize(
    ("header", "token"),
    [
        (None, None),
        ("Basic abc", None),
        ("Bearer short", None),
        ("Bearer " + "A" * 43, bytes(32)),
        ("bearer " + "A" * 42 + "=", None),
    ],
)
def test_the_bearer_token(header: str | None, token: bytes | None) -> None:
    assert grants.bearer(header) == token


def test_the_executor_keeps_the_digest_only(store_dsn: str) -> None:
    boot = Boot()
    grant = issued(boot)

    async def main() -> list[Any]:
        async with await psycopg.AsyncConnection.connect(store_dsn, autocommit=True) as conn:
            await grants.store(conn, grant, NOW)
            await grants.store(conn, grant, NOW)  # a repetition changes nothing
            first = await grants.load(conn)
            await grants.end(conn, GRANT, NOW)
            cursor = await conn.execute("SELECT * FROM runner.relay_grant")
            rows = await cursor.fetchall()
            return [first, await grants.load(conn), rows]

    first, after, rows = asyncio.run(main())
    assert first == [(GRANT, SESSION, boot.public_text, grants.digest(TOKEN))]
    assert after == []
    assert TOKEN not in repr(rows).encode()
    assert base64.urlsafe_b64encode(TOKEN).rstrip(b"=").decode() not in repr(rows)
