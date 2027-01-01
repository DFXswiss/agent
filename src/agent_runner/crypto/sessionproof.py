"""Copied from src/agent_hub/crypto/sessionproof.py.

The proof that a signed-in client of a person made a signature (04-crypto.md section 4.20, ADR-4880).

A browser signs its requests with a session key: a P-256 key that cannot leave the browser and that a passkey of the
person certified at the sign-in (the statement `agent-session-v1`, PASSKEY-PROTOCOL.md section 6.2). An agent never
has such a key, also one that holds a copy of its person's identity: it cannot make the gesture of a passkey. A text
that the identity alone must not decide therefore also carries

`{"authenticator_data", "client_data_json", "credential_id", "sig", "signature", "statement"}`,

the five values of that certificate and `sig`, the raw `r || s` of the session key over exactly the same text.

`require_session_proof` checks it without the hub: the passkeys, the origin and the RP ID come from the verifier's own
configuration (`Passkeys`), never from an answer of the hub, and a passkey it does not know is refused. The end of the
session in the statement is returned, not judged: the caller decides how long after a sign-in the text may be made. A
malformed structure is `header_invalid`, everything else `signature_invalid`.

`certify_session` and `sign_session_proof` are the client's side, for the vectors and the tests only.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from agent_runner.crypto.encoding import b64u_decode, b64u_encode, format_time, parse_json, parse_time, require_keys
from agent_runner.crypto.errors import fail
from agent_runner.crypto.keys import P256_ORDER, P256_POINT_BYTES, p256_public_raw, p256_sign_raw, p256_verify_raw

STATEMENT_LABEL = "agent-session-v1"
STATEMENT_LINES = 5
HUB_VALUE_BYTES = 32
RP_ID_HASH_BYTES = 32
AUTH_DATA_BYTES = 37
"""rpIdHash (32), flags (1) and counter (4); extensions may follow, attested data may not."""
FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_AT = 0x40
FLAG_ED = 0x80
PROOF_KEYS = frozenset(
    {"authenticator_data", "client_data_json", "credential_id", "sig", "signature", "statement"},
)


@dataclass(frozen=True)
class Passkeys:
    """The passkeys a verifier accepts for one person: credential ID (b64u) to the 65-byte public point, and the
    origin and RP ID they belong to. All of it is the verifier's own configuration."""

    points: Mapping[str, bytes]
    origin: str
    rp_id: str


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _statement(raw: bytes, origin: str) -> tuple[bytes, datetime]:
    """`(session key, end of the session)` of a statement for `origin`."""
    lines: list[str] = []
    try:
        lines = raw.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        lines = []
    if len(lines) != STATEMENT_LINES or lines[0] != STATEMENT_LABEL or not lines[4].endswith("Z"):
        fail("header_invalid")
    b64u_decode(lines[3], HUB_VALUE_BYTES)
    key, end = b64u_decode(lines[2], P256_POINT_BYTES), parse_time(f"{lines[4][:-1]}.000Z")
    if lines[1] != origin:
        fail("signature_invalid")
    return key, end


def _check_client_data(raw: bytes, challenge: bytes, origin: str) -> None:
    data = parse_json(raw)
    if not isinstance(data, dict):
        fail("header_invalid")
    named = (data.get("type"), data.get("challenge"), data.get("origin"))
    if named != ("webauthn.get", b64u_encode(challenge), origin):
        fail("signature_invalid")
    if data.get("crossOrigin", False) is not False or "topOrigin" in data:
        fail("signature_invalid")


def _check_authenticator_data(raw: bytes, rp_id: str) -> None:
    if len(raw) < AUTH_DATA_BYTES:
        fail("header_invalid")
    flags = raw[RP_ID_HASH_BYTES]
    if raw[:RP_ID_HASH_BYTES] != _sha256(rp_id.encode("utf-8")):
        fail("signature_invalid")
    if flags & (FLAG_UP | FLAG_UV | FLAG_AT) != FLAG_UP | FLAG_UV:
        fail("signature_invalid")
    if not flags & FLAG_ED and len(raw) != AUTH_DATA_BYTES:
        fail("signature_invalid")


def _raw_signature(der: bytes) -> bytes:
    """The DER signature of a passkey as `r || s`."""
    r = s = 0
    try:
        r, s = decode_dss_signature(der)
    except ValueError:
        r = 0
    if not (1 <= r < P256_ORDER and 1 <= s < P256_ORDER):
        fail("signature_invalid")
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def require_session_proof(proof: object, text: bytes, passkeys: Passkeys) -> datetime:
    """The end of the session whose key signed `text`, when one of `passkeys` certified that key (module docstring)."""
    value = require_keys(proof, PROOF_KEYS)
    statement = b64u_decode(value["statement"])
    authenticator_data = b64u_decode(value["authenticator_data"])
    client_data = b64u_decode(value["client_data_json"])
    signature, session_signature = b64u_decode(value["signature"]), b64u_decode(value["sig"])
    b64u_decode(value["credential_id"])
    session_key, end = _statement(statement, passkeys.origin)
    _check_client_data(client_data, _sha256(statement), passkeys.origin)
    _check_authenticator_data(authenticator_data, passkeys.rp_id)
    point = passkeys.points.get(str(value["credential_id"]))
    if point is None:
        fail("signature_invalid")
    p256_verify_raw(point, _raw_signature(signature), authenticator_data + _sha256(client_data))
    p256_verify_raw(session_key, session_signature, text)
    return end


def certify_session(
    passkey: ec.EllipticCurvePrivateKey,
    credential_id: bytes,
    session: ec.EllipticCurvePrivateKey,
    end: datetime,
    *,
    origin: str,
    rp_id: str,
    hub_value: bytes = bytes(HUB_VALUE_BYTES),
    flags: int = FLAG_UP | FLAG_UV,
) -> dict[str, str]:
    """The certificate a sign-in with `passkey` makes for the key `session` (vectors and tests only)."""
    key, moment = b64u_encode(p256_public_raw(session)), f"{format_time(end)[:19]}Z"
    statement = "\n".join((STATEMENT_LABEL, origin, key, b64u_encode(hub_value), moment)).encode()
    client_data = json.dumps(
        {
            "type": "webauthn.get",
            "challenge": b64u_encode(_sha256(statement)),
            "origin": origin,
            "crossOrigin": False,
        },
        separators=(",", ":"),
    ).encode()
    authenticator_data = _sha256(rp_id.encode("utf-8")) + bytes([flags]) + bytes(4)
    signed = authenticator_data + _sha256(client_data)
    return {
        "authenticator_data": b64u_encode(authenticator_data),
        "client_data_json": b64u_encode(client_data),
        "credential_id": b64u_encode(credential_id),
        "signature": b64u_encode(passkey.sign(signed, ec.ECDSA(hashes.SHA256(), deterministic_signing=True))),
        "statement": b64u_encode(statement),
    }


def sign_session_proof(session: ec.EllipticCurvePrivateKey, certificate: Mapping[str, str], text: bytes) -> object:
    """The proof over `text` by the key `session` that `certificate` names (vectors and tests only)."""
    return {**certificate, "sig": b64u_encode(p256_sign_raw(session, text, deterministic=True))}
