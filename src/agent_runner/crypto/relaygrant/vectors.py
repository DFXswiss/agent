"""Vectors of the session grant of the central model relay (`contracts/vectors/relay-grant.json`, 04-crypto.md section
4.15d, ADR-538 section 3a), discovered by the runner's generator `agent_runner.crypto.vectors` through `SECTIONS`.

A boot key (X25519, fixed seed), a grant document of `agent_runner.relay.grants`, its HPKE seal with a fixed ephemeral
key (so the bytes are reproducible) and the cases a guest must refuse: the grant opened for another session, a changed
byte and a sealed text too short for HPKE. The guest opens the file with pyca's HPKE suite
(`tests/platform/runner/relay/test_vectors.py`).
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.vectors import Section
from agent_runner.relay import grants

SESSION = "01a269d0-0000-7000-8000-000000000001"
OTHER = "01a269d0-0000-7000-8000-000000000002"


def build() -> dict[str, Any]:
    """The section `relay-grant` (module docstring)."""
    boot = X25519PrivateKey.from_private_bytes(bytes(range(32, 64)))
    ephemeral = X25519PrivateKey.from_private_bytes(bytes(range(64, 96)))
    boot_public = b64u_encode(boot.public_key().public_bytes_raw())
    document = grants.document(
        grant_id="01a269d0-0000-7000-8000-000000000005",
        session_id=SESSION,
        device_id="01a269d0-0000-7000-8000-000000000003",
        executor="01a269d0-0000-7000-8000-000000000004",
        family="claude",
        wire="anthropic-messages",
        relay="https://relay.example/relay/v1",
        token=bytes(range(32)),
        issued_at=datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
    )
    sealed = grants.seal(boot_public, SESSION, document, ephemeral)
    changed = bytearray(base64.urlsafe_b64decode(sealed + "=="))
    changed[40] ^= 1
    return {
        "description": (
            "04-crypto.md section 4.15d: the session grant of the central model relay, sealed to the guest's boot key"
        ),
        "boot_private": b64u_encode(boot.private_bytes_raw()),
        "boot_public": boot_public,
        "ephemeral_private": b64u_encode(ephemeral.private_bytes_raw()),
        "session_id": SESSION,
        "info": b64u_encode(grants.info(SESSION)),
        "document": document.decode("utf-8"),
        "token_digest": b64u_encode(grants.digest(bytes(range(32)))),
        "sealed": sealed,
        "refused": [
            {"case": "another_session", "session_id": OTHER, "sealed": sealed, "error": "decrypt_failed"},
            {
                "case": "changed_byte",
                "session_id": SESSION,
                "sealed": b64u_encode(bytes(changed)),
                "error": "decrypt_failed",
            },
            {"case": "short", "session_id": SESSION, "sealed": b64u_encode(bytes(40)), "error": "hpke_short"},
        ],
    }


SECTIONS = (Section("relay-grant", build),)
