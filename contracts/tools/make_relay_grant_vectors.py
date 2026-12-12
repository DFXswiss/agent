"""Generate `contracts/vectors/relay-grant.json` (04-crypto.md section 4.15c, ADR-538 section 3a).

The session grant of the central model relay: a boot key (X25519, fixed seed), a grant document, the HPKE seal with a
fixed ephemeral key (so the bytes are reproducible), and the cases a guest must refuse. Run from the repository root:

    python contracts/tools/make_relay_grant_vectors.py

The test `tests/platform/runner/relay/test_vectors.py` checks the file against the runner's seal and the guest's open.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.relay import grants

OUT = Path(__file__).resolve().parents[1] / "vectors" / "relay-grant.json"
SESSION = "01a269d0-0000-7000-8000-000000000001"
OTHER = "01a269d0-0000-7000-8000-000000000002"


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def build() -> dict[str, object]:
    boot = X25519PrivateKey.from_private_bytes(bytes(range(32, 64)))
    ephemeral = X25519PrivateKey.from_private_bytes(bytes(range(64, 96)))
    boot_public = b64u(boot.public_key().public_bytes_raw())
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
            "04-crypto.md section 4.15c: the session grant of the central model relay, sealed to the guest's boot key"
        ),
        "boot_private": b64u(boot.private_bytes_raw()),
        "boot_public": boot_public,
        "ephemeral_private": b64u(ephemeral.private_bytes_raw()),
        "session_id": SESSION,
        "info": b64u(grants.info(SESSION)),
        "document": document.decode("utf-8"),
        "token_digest": b64u(grants.digest(bytes(range(32)))),
        "sealed": sealed,
        "refused": [
            {"case": "another_session", "session_id": OTHER, "sealed": sealed, "error": "decrypt_failed"},
            {"case": "changed_byte", "session_id": SESSION, "sealed": b64u(bytes(changed)), "error": "decrypt_failed"},
            {"case": "short", "session_id": SESSION, "sealed": b64u(bytes(40)), "error": "hpke_short"},
        ],
    }


SECRETS_OUT = OUT.parent / "central-secret.json"


def build_secret() -> dict[str, object]:
    """04-crypto.md section 4.15d: one central secret with fixed keys (the operator's seal) and what it opens to."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415

    from agent_hub.central import secretformat  # noqa: PLC0415 - the operator's side is the hub package's

    root = Ed25519PrivateKey.from_private_bytes(bytes(range(96, 128)))
    executor = X25519PrivateKey.from_private_bytes(bytes(range(128, 160)))
    ephemeral = X25519PrivateKey.from_private_bytes(bytes(range(160, 192)))
    fields = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": "01a269d0-0000-7000-8000-000000000004",
        "id": "01a269d0-0000-7000-8000-0000000000a3",
        "kind": "operator_subscription",
        "name": "pool-a",
        "version": 1,
    }
    body = {"secret": "test-pool-token-not-real", "owner": "01a269d0-0000-7000-8000-000000000006"}
    item = secretformat.seal(root, fields, executor.public_key().public_bytes_raw(), body, ephemeral)
    return {
        "description": (
            "04-crypto.md section 4.15d: a central secret sealed to a central executor and signed by the root"
        ),
        "root_public": b64u(root.public_key().public_bytes_raw()),
        "executor_private": b64u(executor.private_bytes_raw()),
        "ephemeral_private": b64u(ephemeral.private_bytes_raw()),
        "body": body,
        "item": item,
        "refused": [
            {"case": "another_recipient", "own_device": "01a269d0-0000-7000-8000-000000000009", "reason": "recipient"},
            {"case": "changed_version", "version": 2, "reason": "signature"},
        ],
    }


def main() -> None:
    OUT.write_text(json.dumps(build(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    SECRETS_OUT.write_text(json.dumps(build_secret(), indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
