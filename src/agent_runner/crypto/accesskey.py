"""Copied from src/agent_hub/crypto/accesskey.py.

The access key of the one account model (04-crypto.md section 4.16, ADR-563 section 5).

An access key is a key pair of the form of agent and device keys, X25519 `kem` + Ed25519 `sig`, with a UUIDv7
`key_id` drawn with it. The Ed25519 half signs in, the X25519 half opens the slot `key:<key_id>`.

- `fingerprint`: `b64u(SHA-256(P || "access-key\\0" || kem_pub || sig_pub)[:16])` (22 characters).
- `request_key_id`: the key ID of a request signed with the access key, `key.<32 hex>` (`agent-request-v1`).
- `key_file`/`parse_key_file`: the key file `canonical({"kem", "key_id", "sig", "user", "v": 1})` with both 32-byte
  seeds; anything else is `header_invalid` (the client shows it as `key_file_invalid`).
- `seal_slot`/`open_slot`: the identity bundle plaintext (section 4.1) HPKE-sealed to `kem` with
  `info = P || "bundle-key\\0" || canonical({"slot", "user"})` and `aad = P || "bundle\\0" || user || "\\0" || slot`.
- `register_text`: `P || "key-register\\0" || canonical({"invite_id", "key": {"id", "kem", "sig"}, "pub": {"kem",
  "sig"}, "user"})`, signed by `sk_inv` (`inv_sig`), the new identity (`id_sig`) and the access key (`key_sig`).
- `login_text`: `P || "key-login\\0" || canonical({"ceremony", "challenge", "key_id", "session_pub", "user"})`, signed
  by the access key; `session_pub` is the 65-byte uncompressed P-256 point of the new browser session.

The hub uses only the texts, `fingerprint` and the signature check; the key file and the slot belong to the clients
(this module is the reference for the vectors).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import fields, hpke
from agent_runner.crypto.bundle import bundle_aad, bundle_plaintext, key_slot, parse_bundle_plaintext
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, parse_json, require_bytes, require_keys
from agent_runner.crypto.errors import fail
from agent_runner.crypto.keys import (
    P256_POINT_BYTES,
    RAW_KEY_BYTES,
    Identity,
    ed25519_seed,
    ed25519_sign,
    ed25519_verify_b64u,
    x25519_private_raw,
)

LABEL_ACCESS_KEY = b"access-key\x00"
LABEL_BUNDLE_KEY = b"bundle-key\x00"
LABEL_KEY_REGISTER = b"key-register\x00"
LABEL_KEY_LOGIN = b"key-login\x00"
FINGERPRINT_BYTES = 16
CHALLENGE_BYTES = 32
INVITE_ID_BYTES = 16
KEY_FILE_VERSION = 1
REQUEST_KEY_PREFIX = "key."
_KEY_FILE_KEYS = frozenset({"kem", "key_id", "sig", "user", "v"})


@dataclass(frozen=True)
class KeyFile:
    """The content of a key file: the access key's ID, the user it signs in and both key pairs."""

    key_id: str
    user_id: str
    keys: Identity


def fingerprint(kem_pub: bytes, sig_pub: bytes) -> str:
    """The 22-character fingerprint of an access key's public keys."""
    require_bytes(kem_pub, RAW_KEY_BYTES)
    require_bytes(sig_pub, RAW_KEY_BYTES)
    return b64u_encode(hashlib.sha256(P + LABEL_ACCESS_KEY + kem_pub + sig_pub).digest()[:FINGERPRINT_BYTES])


def request_key_id(key_id: object) -> str:
    """`key.<32 hex>`: the key ID of a request signed with the access key (`key_id` without dashes)."""
    return REQUEST_KEY_PREFIX + fields.uuid(key_id).replace("-", "")


def key_file(key_id: str, user_id: str, keys: Identity) -> bytes:
    """The canonical key file of an access key."""
    content = {
        "kem": b64u_encode(x25519_private_raw(keys.kem)),
        "key_id": fields.uuid(key_id),
        "sig": b64u_encode(ed25519_seed(keys.sig)),
        "user": fields.uuid(user_id),
        "v": KEY_FILE_VERSION,
    }
    return canonical(content)


def parse_key_file(raw: bytes) -> KeyFile:
    """The content of a key file: exactly the canonical form of `key_file` (`header_invalid` otherwise)."""
    data = require_keys(parse_json(raw), _KEY_FILE_KEYS)
    fields.literal(data["v"], KEY_FILE_VERSION)
    keys = Identity.from_raw(b64u_decode(data["kem"], RAW_KEY_BYTES), b64u_decode(data["sig"], RAW_KEY_BYTES))
    parsed = KeyFile(fields.uuid(data["key_id"]), fields.uuid(data["user"]), keys)
    if key_file(parsed.key_id, parsed.user_id, keys) != raw:
        fail("header_invalid")
    return parsed


def slot_info(user_id: str, key_id: str) -> bytes:
    """The HPKE `info` of the access-key slot: `P || "bundle-key\\0" || canonical({"slot", "user"})`."""
    return P + LABEL_BUNDLE_KEY + canonical({"slot": key_slot(key_id), "user": fields.uuid(user_id)})


def seal_slot(
    kem_pub: bytes, user_id: str, key_id: str, identity: Identity, ephemeral: X25519PrivateKey | None = None
) -> str:
    """`bundle_ct` of the slot `key:<key_id>`: the identity sealed to the access key (`ephemeral` only for test
    vectors)."""
    info = slot_info(user_id, key_id)
    aad = bundle_aad(user_id, key_slot(key_id))
    return b64u_encode(hpke.seal(kem_pub, info, bundle_plaintext(identity), ephemeral, aad=aad))


def open_slot(kem: X25519PrivateKey, user_id: str, key_id: str, sealed: str) -> Identity:
    """The inverse of `seal_slot` (`hpke_short`, `decrypt_failed`, `header_invalid`)."""
    info = slot_info(user_id, key_id)
    aad = bundle_aad(user_id, key_slot(key_id))
    return parse_bundle_plaintext(hpke.open_(kem, info, b64u_decode(sealed), aad=aad))


def _public(kem_pub: bytes, sig_pub: bytes) -> dict[str, str]:
    return {
        "kem": b64u_encode(require_bytes(kem_pub, RAW_KEY_BYTES)),
        "sig": b64u_encode(require_bytes(sig_pub, RAW_KEY_BYTES)),
    }


def register_text(
    *,
    invite_id: str,
    key_id: str,
    key_kem: bytes,
    key_sig: bytes,
    user_id: str,
    user_kem: bytes,
    user_sig: bytes,
) -> bytes:
    """The text the invitation key, the new identity and the new access key sign at a registration."""
    signed = {
        "invite_id": fields.b64u_bytes(invite_id, INVITE_ID_BYTES),
        "key": {"id": fields.uuid(key_id), **_public(key_kem, key_sig)},
        "pub": _public(user_kem, user_sig),
        "user": fields.uuid(user_id),
    }
    return P + LABEL_KEY_REGISTER + canonical(signed)


def login_text(*, ceremony_id: str, challenge: bytes, key_id: str, session_pub: bytes, user_id: str) -> bytes:
    """The text the access key signs at a sign-in."""
    signed = {
        "ceremony": fields.uuid(ceremony_id),
        "challenge": b64u_encode(require_bytes(challenge, CHALLENGE_BYTES)),
        "key_id": fields.uuid(key_id),
        "session_pub": b64u_encode(require_bytes(session_pub, P256_POINT_BYTES)),
        "user": fields.uuid(user_id),
    }
    return P + LABEL_KEY_LOGIN + canonical(signed)


def sign_text(keys: Identity, text: bytes) -> str:
    """The b64u Ed25519 signature of a key pair's `sig` half over a text of this module."""
    return b64u_encode(ed25519_sign(keys.sig, text))


def verify_text(sig_pub: bytes, signature: object, text: bytes) -> None:
    """`signature_invalid` unless `signature` is the signature of `sig_pub` over `text`."""
    ed25519_verify_b64u(sig_pub, signature, text)
