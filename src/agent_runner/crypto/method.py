"""Copied from src/agent_hub/crypto/method.py.

The method-add signature and the proof text of the one account model (04-crypto.md section 4.18, ADR-563 section 7).

Every new sign-in method and every new or replaced slot carries `method_sig`, the identity's Ed25519 signature over
the method-add text

    P || "method-add\\0" || canonical({"bundle": b64u(SHA-256(bundle_ct_raw)), "kind", "material":
    b64u(SHA-256(material)), "method", "slot", "user"})

with the material of the kind (`MATERIAL_BYTES`): `passkey` - the 65-byte P-256 public key of the credential;
`passphrase` - that key followed by the 192-byte OPAQUE record of its passphrase; `password` - the 192-byte OPAQUE
record; `key` - `kem_pub || sig_pub`; `recovery` - the raw 16-byte `recovery_id`. `method` is the method's UUIDv7, the
empty string for `recovery` (no method); `slot` and `bundle_ct` are the slot the signature covers, and the slot must
be one of the kind (`passkey:`, `passphrase:`, `password`, `key:`, `recovery`).

`method_text` takes the two hashes, as `GET /v1/me` lists them (`material_hash`, `bundle_hash`), so a client checks
a signature without the other method's slot; `material_hash` and `bundle_hash` compute them. A new access key signs
the same text with its own key (`pop`, `accesskey.sign_text`).

`proof_text`: `P || "method-proof\\0" || canonical({"ceremony", "challenge", "key_id", "user"})`, signed by an access
key in a proof ceremony (section 5.14.5).
"""

from __future__ import annotations

import hashlib

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto import fields
from agent_runner.crypto.bundle import KEY_SLOT_PREFIX, PASSWORD_SLOT, RECOVERY_SLOT, check_slot
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, require_bytes
from agent_runner.crypto.errors import fail
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

LABEL_METHOD_ADD = b"method-add\x00"
LABEL_METHOD_PROOF = b"method-proof\x00"
HASH_BYTES = 32
CHALLENGE_BYTES = 32
P256_POINT_BYTES = 65
OPAQUE_RECORD_BYTES = 192
KIND_PASSKEY = "passkey"
KIND_PASSPHRASE = "passphrase"
KIND_PASSWORD = "password"
KIND_KEY = "key"
KIND_RECOVERY = "recovery"
MATERIAL_BYTES = {
    KIND_PASSKEY: P256_POINT_BYTES,
    KIND_PASSPHRASE: P256_POINT_BYTES + OPAQUE_RECORD_BYTES,
    KIND_PASSWORD: OPAQUE_RECORD_BYTES,
    KIND_KEY: 64,
    KIND_RECOVERY: 16,
}
"""The length of the material of every kind."""
_SLOT_OF_KIND = {
    KIND_PASSKEY: "passkey:",
    KIND_PASSPHRASE: "passphrase:",
    KIND_PASSWORD: PASSWORD_SLOT,
    KIND_KEY: KEY_SLOT_PREFIX,
    KIND_RECOVERY: RECOVERY_SLOT,
}


def check_kind(kind: object) -> str:
    """A kind of `MATERIAL_BYTES` (`header_invalid` otherwise, also for a value that is no text)."""
    if not isinstance(kind, str) or kind not in MATERIAL_BYTES:
        fail("header_invalid")
    return kind


def material_hash(kind: str, material: bytes) -> str:
    """`b64u(SHA-256(material))` of a material of the kind's length (`header_invalid` otherwise)."""
    require_bytes(material, MATERIAL_BYTES[check_kind(kind)])
    return b64u_encode(hashlib.sha256(material).digest())


def bundle_hash(bundle_ct: object) -> str:
    """`b64u(SHA-256(bundle_ct_raw))` of a slot ciphertext (b64u text; `header_invalid` otherwise)."""
    return b64u_encode(hashlib.sha256(b64u_decode(bundle_ct)).digest())


def _slot_of(kind: str, slot: object) -> str:
    """The slot, when it is a slot of the kind (`header_invalid` otherwise)."""
    checked, own = check_slot(slot), _SLOT_OF_KIND[kind]
    if checked != own and not (own.endswith(":") and checked.startswith(own)):
        fail("header_invalid")
    return checked


def _method_of(kind: str, method_id: object) -> str:
    """The method ID: `""` for `recovery` (no method), a UUIDv7 for every other kind (`header_invalid` otherwise)."""
    if kind == KIND_RECOVERY:
        fields.literal(method_id, "")
        return ""
    return fields.uuid(method_id)


def method_text(*, kind: str, method_id: str, material_hash: str, slot: str, bundle_hash: str, user_id: str) -> bytes:
    """The method-add text from the two hashes (`header_invalid` for a malformed field)."""
    checked = check_kind(kind)
    signed = {
        "bundle": fields.b64u_bytes(bundle_hash, HASH_BYTES),
        "kind": checked,
        "material": fields.b64u_bytes(material_hash, HASH_BYTES),
        "method": _method_of(checked, method_id),
        "slot": _slot_of(checked, slot),
        "user": fields.uuid(user_id),
    }
    return P + LABEL_METHOD_ADD + canonical(signed)


def method_add_text(*, kind: str, method_id: str, material: bytes, slot: str, bundle_ct: str, user_id: str) -> bytes:
    """The method-add text of a method's material and the slot ciphertext it writes."""
    return method_text(
        kind=kind,
        method_id=method_id,
        material_hash=material_hash(kind, material),
        slot=slot,
        bundle_hash=bundle_hash(bundle_ct),
        user_id=user_id,
    )


def sign_method(identity_sig: Ed25519PrivateKey, text: bytes) -> str:
    """`method_sig` (b64u): the identity's signature over a method-add text."""
    return b64u_encode(ed25519_sign(identity_sig, text))


def verify_method(identity_sig_pub: bytes, method_sig: object, text: bytes) -> None:
    """`signature_invalid` unless `method_sig` is the identity's signature over the method-add text."""
    ed25519_verify_b64u(identity_sig_pub, method_sig, text)


def proof_text(*, ceremony_id: str, challenge: bytes, key_id: str, user_id: str) -> bytes:
    """The text an access key signs in a proof ceremony."""
    signed = {
        "ceremony": fields.uuid(ceremony_id),
        "challenge": b64u_encode(require_bytes(challenge, CHALLENGE_BYTES)),
        "key_id": fields.uuid(key_id),
        "user": fields.uuid(user_id),
    }
    return P + LABEL_METHOD_PROOF + canonical(signed)
