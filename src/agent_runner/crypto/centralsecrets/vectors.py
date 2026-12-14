"""Copied from src/agent_hub/central/vectors.py.

Vectors of the central secret (`contracts/vectors/central-secret.json`, 04-crypto.md section 4.15e, ADR-538 sections
1, 2 and 5), discovered by the generator of `agent_hub.crypto.vectors` through `SECTIONS`.

One secret of the operator's pool sealed with fixed keys - the platform root's signing key, the central executor's
device `kem` and the ephemeral key of the HPKE seal - by `agent_hub.central.secretformat`, with the body it opens to and
the cases a central executor refuses (`agent_runner.relay.secrets.verify_open`): an item addressed to another device and
a changed version, whose signature no longer verifies.
"""

from __future__ import annotations

from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.centralsecrets.secretformat import seal
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.vectors import Section


def build() -> dict[str, Any]:
    """The section `central-secret` (module docstring)."""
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
    item = seal(root, fields, executor.public_key().public_bytes_raw(), body, ephemeral)
    return {
        "description": (
            "04-crypto.md section 4.15e: a central secret sealed to a central executor and signed by the root"
        ),
        "root_public": b64u_encode(root.public_key().public_bytes_raw()),
        "executor_private": b64u_encode(executor.private_bytes_raw()),
        "ephemeral_private": b64u_encode(ephemeral.private_bytes_raw()),
        "body": body,
        "item": item,
        "refused": [
            {"case": "another_recipient", "own_device": "01a269d0-0000-7000-8000-000000000009", "reason": "recipient"},
            {"case": "changed_version", "version": 2, "reason": "signature"},
        ],
    }


SECTIONS = (Section("central-secret", build),)
