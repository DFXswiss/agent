"""Copied from src/agent_hub/crypto/bundle.py.

Identity bundle (04-crypto.md section 4.1), after Spike D `e2ee.wrap_bundle`/`unwrap_bundle`/`Identity.bundle`.

Plaintext `canonical({"kem","sig","v":1})`, ciphertext `b64u(nonce12 || AES-GCM(KEK, plaintext, AAD))` with
`AAD = P || "bundle\\0" || user_id || "\\0" || slot`. Slots: `passkey:<b64u(credential_id)>` and `recovery`, and the
slots of the sign-in methods (ADR-563 section 2): `password` (under `KEK_pw`), `passphrase:<b64u(credential_id)>`
(under `KEK_pp`) and `key:<key_id>`. The access-key slot is HPKE-sealed to the access key instead
(`agent_hub.crypto.accesskey`); `seal_bundle` and `open_bundle` refuse it.
"""

from __future__ import annotations

import re

from agent_runner.crypto import aead
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    canonical,
    is_printable_ascii,
    parse_json,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.kdf import KEY_BYTES, LABEL_BUNDLE
from agent_runner.crypto.keys import RAW_KEY_BYTES, Identity, ed25519_seed, x25519_private_raw

RECOVERY_SLOT = "recovery"
PASSWORD_SLOT = "password"
KEY_SLOT_PREFIX = "key:"
_CREDENTIAL_SLOT_RE = re.compile(r"(?:passkey|passphrase):[A-Za-z0-9_-]+")
_BUNDLE_KEYS = frozenset({"kem", "sig", "v"})


def _credential_slot(prefix: str, credential_id: bytes) -> str:
    if not credential_id:
        fail("header_invalid")
    return prefix + b64u_encode(credential_id)


def passkey_slot(credential_id: bytes) -> str:
    """The slot name of a passkey: `passkey:<b64u(credential_id)>`."""
    return _credential_slot("passkey:", credential_id)


def passphrase_slot(credential_id: bytes) -> str:
    """The slot name of the passphrase of a passkey without PRF: `passphrase:<b64u(credential_id)>`."""
    return _credential_slot("passphrase:", credential_id)


def key_slot(key_id: object) -> str:
    """The slot name of an access key: `key:<key_id>` with the access key's UUIDv7 (`header_invalid` otherwise)."""
    if not is_uuid7(key_id):
        fail("header_invalid")
    return KEY_SLOT_PREFIX + str(key_id)


def check_slot(slot: object) -> str:
    """`recovery`, `password`, a passkey or passphrase slot with a canonical, non-empty credential ID, or an access-key
    slot with a UUIDv7 (`header_invalid` otherwise)."""
    if slot in (RECOVERY_SLOT, PASSWORD_SLOT):
        return str(slot)
    if isinstance(slot, str) and slot.startswith(KEY_SLOT_PREFIX):
        return key_slot(slot.removeprefix(KEY_SLOT_PREFIX))
    if not isinstance(slot, str) or not _CREDENTIAL_SLOT_RE.fullmatch(slot):
        fail("header_invalid")
    b64u_decode(slot.split(":", 1)[1])
    return slot


def _kek_slot(slot: str) -> str:
    """A slot sealed under a KEK (every slot but `key:`)."""
    if check_slot(slot).startswith(KEY_SLOT_PREFIX):
        fail("header_invalid")
    return slot


def bundle_aad(user_id: str, slot: str) -> bytes:
    """`P || "bundle\\0" || user_id || "\\0" || slot`; both parts printable ASCII (`non_ascii`)."""
    if not isinstance(user_id, str) or not user_id:
        fail("header_invalid")
    if not is_printable_ascii(user_id):
        fail("non_ascii")
    return P + LABEL_BUNDLE + user_id.encode("ascii") + b"\x00" + check_slot(slot).encode("ascii")


def bundle_plaintext(identity: Identity) -> bytes:
    """`canonical({"kem": b64u(x25519 private), "sig": b64u(ed25519 seed), "v": 1})`."""
    return canonical(
        {"kem": b64u_encode(x25519_private_raw(identity.kem)), "sig": b64u_encode(ed25519_seed(identity.sig)), "v": 1}
    )


def parse_bundle_plaintext(plaintext: bytes) -> Identity:
    """The identity of a bundle plaintext; exact key set, `v == 1`, canonical bytes (`header_invalid`)."""
    data = require_keys(parse_json(plaintext), _BUNDLE_KEYS)
    require_int(data["v"], 1, 1)
    if canonical(data) != plaintext:
        fail("header_invalid")
    kem = b64u_decode(data["kem"], RAW_KEY_BYTES)
    sig = b64u_decode(data["sig"], RAW_KEY_BYTES)
    return Identity.from_raw(kem, sig)


def seal_bundle(kek: bytes, user_id: str, slot: str, identity: Identity, nonce: bytes | None = None) -> str:
    """Encrypt the identity for one slot; `nonce` only for test vectors."""
    require_bytes(kek, KEY_BYTES)
    return b64u_encode(aead.seal_blob(kek, bundle_plaintext(identity), bundle_aad(user_id, _kek_slot(slot)), nonce))


def open_bundle(kek: bytes, user_id: str, slot: str, sealed: str) -> Identity:
    """Decrypt a slot (`decrypt_failed` for a wrong KEK, user or slot) and parse the identity."""
    aad = bundle_aad(user_id, _kek_slot(slot))
    return parse_bundle_plaintext(aead.open_blob(kek, b64u_decode(sealed), aad))
