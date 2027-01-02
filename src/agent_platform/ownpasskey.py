"""`passkey add-own`: a passkey of the agent itself (ADR-5003 section 8, the twin of `agent_hub.agents.passkeys`).

Your user's passkey lives in their authenticator and is never copied. An agent with full access registers one of its
own: the key pair is drawn here, the registration is the agent's signed request, and the hub stores the credential with
the agent. It signs in that agent in a browser, never your user, and ends when your user revokes the agent or removes
it in the settings. The authenticator data claims neither presence nor verification of a person (`FLAGS`), because there
is none.

The private key goes into the state directory as `passkey-<credential_id>.json` (`0600`), in the form of a credential of
the WebAuthn domain of the Chrome DevTools protocol (`WebAuthn.addCredential`), so a browser the agent drives loads it
into a virtual authenticator. The command prints the path and never the key. The file is written before the hub stores
the credential, so a lost answer loses no key, and it goes when the hub refused the registration and with the agent's
other keys (`agent_platform.state.Home.delete`).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import secrets
import uuid
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError

FLAGS = 0x40
"""Attested credential data and nothing else: no user present, no user verified."""
ID_BYTES = 32
CHALLENGE_BYTES = 32


def _options(account: Account, begun: dict[str, Any]) -> tuple[str, str, bytes]:
    """The ceremony, the relying party and the challenge of the hub's answer: only for this hub and this user."""
    options, ceremony = begun.get("options"), begun.get("ceremony_id")
    if not isinstance(options, dict) or not isinstance(ceremony, str) or begun.get("user_id") != account.user_id:
        raise unverified("response_invalid")
    party = options.get("rp")
    host = urlsplit(account.origin).hostname
    if not isinstance(party, dict) or party.get("id") != host or host is None:
        raise unverified("response_invalid")
    try:
        return ceremony, host, b64u_decode(options.get("challenge"), CHALLENGE_BYTES)
    except CryptoError:
        raise unverified("response_invalid") from None


def _cbor_bytes(value: bytes) -> bytes:
    """A CBOR byte string below 65536 bytes."""
    size = len(value)
    if size < 24:
        return bytes([0x40 | size]) + value
    return (bytes([0x58, size]) if size < 256 else b"\x59" + size.to_bytes(2, "big")) + value


def _attestation(party: str, credential_id: bytes, key: ec.EllipticCurvePrivateKey) -> bytes:
    """The attestation object without a statement (`fmt: none`) of an ES256 credential."""
    point = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    # {1: 2 (EC2), 3: -7 (ES256), -1: 1 (P-256), -2: x, -3: y}
    cose = b"\xa5\x01\x02\x03\x26\x20\x01\x21" + _cbor_bytes(point[1:33]) + b"\x22" + _cbor_bytes(point[33:])
    data = (
        hashlib.sha256(party.encode("ascii")).digest()
        + bytes([FLAGS])
        + bytes(4)  # the counter
        + bytes(16)  # the AAGUID: no model of an authenticator
        + len(credential_id).to_bytes(2, "big")
        + credential_id
        + cose
    )
    return b"\xa3\x63fmt\x64none\x67attStmt\xa0\x68authData" + _cbor_bytes(data)


def add(account: Account) -> dict[str, Any]:
    """Register the credential and keep its key (module docstring)."""
    begun = account.call("POST", "/v1/passkeys/register/begin", {"add": True})
    ceremony, party, challenge = _options(account, begun)
    key, credential_id = ec.generate_private_key(ec.SECP256R1()), secrets.token_bytes(ID_BYTES)
    shown = b64u_encode(credential_id)
    client_data = json.dumps(
        {
            "type": "webauthn.create",
            "challenge": b64u_encode(challenge),
            "origin": account.origin,
            "crossOrigin": False,
        },
        separators=(",", ":"),
    ).encode("ascii")
    private = key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path = account.home.save_passkey(
        shown,
        {
            "credentialId": base64.b64encode(credential_id).decode("ascii"),
            "isResidentCredential": True,
            "rpId": party,
            "privateKey": base64.b64encode(private).decode("ascii"),
            "userHandle": base64.b64encode(uuid.UUID(account.user_id).bytes).decode("ascii"),
            "signCount": 0,
        },
    )
    credential = {
        "id": shown,
        "clientDataJSON": b64u_encode(client_data),
        "attestationObject": b64u_encode(_attestation(party, credential_id, key)),
        "transports": ["internal"],
    }
    try:
        stored = account.call(
            "POST", "/v1/passkeys/register/finish", {"ceremony_id": ceremony, "credential": credential}
        )
    except PlatformError as error:
        if "hub_error" in error.fields:  # the hub refused it: nothing is stored there
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        raise
    if stored.get("credential_id") != shown:
        raise unverified("response_invalid")
    return {"added": shown, "signs_in": "agent", "agent_id": account.agent_id, "file": str(path)}
