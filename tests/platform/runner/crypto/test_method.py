"""Copied from tests/platform/hub/crypto/test_method.py.

The method-add signature and the proof text of the one account model (04-crypto.md section 4.18, ADR-563 section 7):
the text of every kind, the binding of every field, the kind/slot rule and the proof of an access key."""

from __future__ import annotations

import hashlib
import json

import pytest

from agent_runner.crypto import bundle, keys, method
from agent_runner.crypto.encoding import P, b64u_encode
from agent_runner.crypto.errors import CryptoError

USER = "0192f3a0-0000-7000-8000-000000000003"
METHOD = "0192f3a0-0000-7000-8000-00000000000c"
KEY_ID = "0192f3a0-0000-7000-8000-00000000000a"
CEREMONY = "0192f3a0-0000-7000-8000-000000000002"
ALICE = keys.Identity.from_raw(bytes([3] * 32), bytes([4] * 32))
BUNDLE_CT = b64u_encode(bytes(range(60)))
SLOTS = {
    "passkey": "passkey:Y3JlZA",
    "passphrase": "passphrase:Y3JlZA",
    "password": "password",
    "key": "key:" + KEY_ID,
    "recovery": "recovery",
}


def refused(code: str) -> pytest.RaisesExc[CryptoError]:
    return pytest.raises(CryptoError, match=f"^{code}$")


def _b64u_sha256(raw: bytes) -> str:
    return b64u_encode(hashlib.sha256(raw).digest())


@pytest.mark.parametrize("kind", sorted(method.MATERIAL_BYTES))
def test_method_add_text_of_every_kind(kind: str) -> None:
    material = bytes([7]) * method.MATERIAL_BYTES[kind]
    method_id = "" if kind == "recovery" else METHOD
    text = method.method_add_text(
        kind=kind, method_id=method_id, material=material, slot=SLOTS[kind], bundle_ct=BUNDLE_CT, user_id=USER
    )
    assert text.startswith(P + b"method-add\x00")
    assert json.loads(text.removeprefix(P + b"method-add\x00")) == {
        "bundle": _b64u_sha256(bytes(range(60))),
        "kind": kind,
        "material": _b64u_sha256(material),
        "method": method_id,
        "slot": SLOTS[kind],
        "user": USER,
    }
    signature = method.sign_method(ALICE.sig, text)
    method.verify_method(ALICE.sig_public(), signature, text)
    with refused("signature_invalid"):
        method.verify_method(ALICE.sig_public(), signature, text + b" ")


def test_material_lengths() -> None:
    assert method.MATERIAL_BYTES == {"passkey": 65, "passphrase": 257, "password": 192, "key": 64, "recovery": 16}
    for kind, size in method.MATERIAL_BYTES.items():
        with refused("header_invalid"):
            method.material_hash(kind, bytes(size + 1))
    with refused("header_invalid"):
        method.material_hash("email", bytes(16))
    with refused("header_invalid"):
        method.bundle_hash("not b64u=")


@pytest.mark.parametrize("kind", [["password"], {"password": 1}, None])
def test_a_kind_that_is_no_text_is_refused(kind: object) -> None:
    """An unhashable or other non-text kind is `header_invalid`, never a `TypeError`."""
    with refused("header_invalid"):
        method.check_kind(kind)
    with refused("header_invalid"):
        method.material_hash(kind, b"")  # type: ignore[arg-type]
    with refused("header_invalid"):
        _text(kind=kind)


def _text(**changes: object) -> bytes:
    fields: dict[str, object] = {
        "kind": "password",
        "method_id": METHOD,
        "material_hash": _b64u_sha256(b"m"),
        "slot": "password",
        "bundle_hash": _b64u_sha256(b"b"),
        "user_id": USER,
    }
    fields.update(changes)
    return method.method_text(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"slot": "recovery"},
        {"slot": "passkey:Y3JlZA"},
        {"kind": "passkey", "slot": "passphrase:Y3JlZA"},
        {"kind": "key", "slot": "password"},
        {"kind": "recovery", "slot": "recovery", "method_id": METHOD},
        {"method_id": ""},
        {"method_id": METHOD.upper()},
        {"user_id": "user"},
        {"bundle_hash": "AAAA"},
        {"material_hash": _b64u_sha256(b"m")[:-1]},
        {"kind": 7},
    ],
)
def test_malformed_method_texts_are_refused(changes: dict[str, object]) -> None:
    with refused("header_invalid"):
        _text(**changes)


def test_kind_and_slot_pairs_that_pass() -> None:
    assert b'"slot":"passkey:Y3JlZA"' in _text(kind="passkey", slot="passkey:Y3JlZA")
    assert b'"slot":"passphrase:Y3JlZA"' in _text(kind="passphrase", slot="passphrase:Y3JlZA")
    assert b'"method":""' in _text(kind="recovery", slot="recovery", method_id="")
    assert bundle.key_slot(KEY_ID).encode() in _text(kind="key", slot=bundle.key_slot(KEY_ID))


def test_proof_text() -> None:
    text = method.proof_text(ceremony_id=CEREMONY, challenge=bytes(32), key_id=KEY_ID, user_id=USER)
    assert json.loads(text.removeprefix(P + b"method-proof\x00")) == {
        "ceremony": CEREMONY,
        "challenge": b64u_encode(bytes(32)),
        "key_id": KEY_ID,
        "user": USER,
    }
    with refused("header_invalid"):
        method.proof_text(ceremony_id=CEREMONY, challenge=bytes(16), key_id=KEY_ID, user_id=USER)
    with refused("header_invalid"):
        method.proof_text(ceremony_id=CEREMONY, challenge=bytes(32), key_id="key", user_id=USER)
