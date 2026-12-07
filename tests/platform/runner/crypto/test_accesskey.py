"""Copied from tests/platform/hub/crypto/test_accesskey.py.

The access key of the one account model (04-crypto.md section 4.16, ADR-563 section 5) and the slots of the sign-in
methods (section 4.1): key file, fingerprint, the HPKE slot `key:<key_id>`, the registration and login texts, the
widened slot names and the HPKE AAD."""

from __future__ import annotations

import hashlib
import json

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_runner.crypto import accesskey, bundle, hpke, keys
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError

USER = "0192f3a0-0000-7000-8000-000000000003"
OTHER_USER = "0192f3a0-0000-7000-8000-000000000004"
KEY_ID = "0192f3a0-0000-7000-8000-00000000000a"
OTHER_KEY = "0192f3a0-0000-7000-8000-00000000000b"
CEREMONY = "0192f3a0-0000-7000-8000-000000000002"
INVITE_ID = b64u_encode(bytes(range(16)))
SESSION_PUB = b"\x04" + bytes(range(64))
KEY = keys.Identity.from_raw(bytes([1] * 32), bytes([2] * 32))
ALICE = keys.Identity.from_raw(bytes([3] * 32), bytes([4] * 32))


def refused(code: str) -> pytest.RaisesExc[CryptoError]:
    return pytest.raises(CryptoError, match=f"^{code}$")


def test_fingerprint_and_request_key_id() -> None:
    digest = hashlib.sha256(P + b"access-key\x00" + KEY.kem_public() + KEY.sig_public()).digest()
    assert accesskey.fingerprint(KEY.kem_public(), KEY.sig_public()) == b64u_encode(digest[:16])
    assert accesskey.request_key_id(KEY_ID) == "key.0192f3a000007000800000000000000a"
    with refused("header_invalid"):
        accesskey.fingerprint(KEY.kem_public()[:31], KEY.sig_public())
    with refused("header_invalid"):
        accesskey.request_key_id(KEY_ID.upper())


def test_key_file_round_trip() -> None:
    raw = accesskey.key_file(KEY_ID, USER, KEY)
    assert json.loads(raw) == {
        "kem": b64u_encode(bytes([1] * 32)),
        "key_id": KEY_ID,
        "sig": b64u_encode(bytes([2] * 32)),
        "user": USER,
        "v": 1,
    }
    parsed = accesskey.parse_key_file(raw)
    assert (parsed.key_id, parsed.user_id, parsed.keys.public()) == (KEY_ID, USER, KEY.public())


@pytest.mark.parametrize(
    "change",
    [
        {"v": 2},
        {"v": True},
        {"user": "user"},
        {"key_id": KEY_ID.upper()},
        {"kem": b64u_encode(bytes(31))},
        {"sig": "AA=="},
        {"label": "laptop"},
    ],
)
def test_a_key_file_of_another_form_is_refused(change: dict[str, object]) -> None:
    content = {**json.loads(accesskey.key_file(KEY_ID, USER, KEY)), **change}
    with refused("header_invalid"):
        accesskey.parse_key_file(json.dumps(content, sort_keys=True, separators=(",", ":")).encode())


def test_a_key_file_must_be_canonical() -> None:
    raw = accesskey.key_file(KEY_ID, USER, KEY)
    for variant in (raw + b"\n", raw.replace(b",", b", "), b"not json", b"[]"):
        with refused("header_invalid"):
            accesskey.parse_key_file(variant)


def test_the_key_slot_opens_only_with_its_key_user_and_id() -> None:
    sealed = accesskey.seal_slot(KEY.kem_public(), USER, KEY_ID, ALICE)
    assert accesskey.open_slot(KEY.kem, USER, KEY_ID, sealed).public() == ALICE.public()
    slot = "key:" + KEY_ID
    info = P + b'bundle-key\x00{"slot":"' + slot.encode() + b'","user":"' + USER.encode() + b'"}'
    assert accesskey.slot_info(USER, KEY_ID) == info
    aad = P + b"bundle\x00" + USER.encode() + b"\x00" + slot.encode()
    # pyca's HPKE takes no AAD: the key schedule (checked against pyca in the wrap vectors) and pyca's AES-GCM with the
    # AAD of section 4.1
    ephemeral = keys.x25519_private(bytes([5] * 32))
    fixed = b64u_decode(accesskey.seal_slot(KEY.kem_public(), USER, KEY_ID, ALICE, ephemeral))
    setup = hpke.setup_values(ephemeral, KEY.kem_public(), info)
    nonce = setup["base_nonce"]
    assert AESGCM(setup["key"]).decrypt(nonce, fixed[32:], aad) == bundle.bundle_plaintext(ALICE)
    with pytest.raises(InvalidTag):
        AESGCM(setup["key"]).decrypt(nonce, fixed[32:], b"")
    with refused("decrypt_failed"):
        accesskey.open_slot(KEY.kem, OTHER_USER, KEY_ID, sealed)
    with refused("decrypt_failed"):
        accesskey.open_slot(KEY.kem, USER, OTHER_KEY, sealed)
    with refused("decrypt_failed"):
        accesskey.open_slot(ALICE.kem, USER, KEY_ID, sealed)
    with refused("header_invalid"):
        accesskey.seal_slot(KEY.kem_public(), USER, "key", ALICE)


def test_hpke_aad_defaults_to_empty() -> None:
    sealed = hpke.seal(KEY.kem_public(), b"info", b"plain", aad=b"aad")
    assert hpke.open_(KEY.kem, b"info", sealed, aad=b"aad") == b"plain"
    with refused("decrypt_failed"):
        hpke.open_(KEY.kem, b"info", sealed)
    assert hpke.open_(KEY.kem, b"info", hpke.seal(KEY.kem_public(), b"info", b"plain")) == b"plain"


def test_register_and_login_texts() -> None:
    register = accesskey.register_text(
        invite_id=INVITE_ID,
        key_id=KEY_ID,
        key_kem=KEY.kem_public(),
        key_sig=KEY.sig_public(),
        user_id=USER,
        user_kem=ALICE.kem_public(),
        user_sig=ALICE.sig_public(),
    )
    assert register.startswith(P + b"key-register\x00")
    assert json.loads(register.removeprefix(P + b"key-register\x00")) == {
        "invite_id": INVITE_ID,
        "key": {"id": KEY_ID, **KEY.public()},
        "pub": ALICE.public(),
        "user": USER,
    }
    signature = accesskey.sign_text(KEY, register)
    accesskey.verify_text(KEY.sig_public(), signature, register)
    with refused("signature_invalid"):
        accesskey.verify_text(ALICE.sig_public(), signature, register)
    login = accesskey.login_text(
        ceremony_id=CEREMONY, challenge=bytes(32), key_id=KEY_ID, session_pub=SESSION_PUB, user_id=USER
    )
    assert json.loads(login.removeprefix(P + b"key-login\x00")) == {
        "ceremony": CEREMONY,
        "challenge": b64u_encode(bytes(32)),
        "key_id": KEY_ID,
        "session_pub": b64u_encode(SESSION_PUB),
        "user": USER,
    }
    with refused("header_invalid"):
        accesskey.login_text(
            ceremony_id=CEREMONY, challenge=bytes(31), key_id=KEY_ID, session_pub=SESSION_PUB, user_id=USER
        )
    with refused("header_invalid"):
        accesskey.register_text(
            invite_id="AAAA",
            key_id=KEY_ID,
            key_kem=KEY.kem_public(),
            key_sig=KEY.sig_public(),
            user_id=USER,
            user_kem=ALICE.kem_public(),
            user_sig=ALICE.sig_public(),
        )


def test_slot_names_of_the_sign_in_methods() -> None:
    assert bundle.passphrase_slot(b"\xfb\xff") == "passphrase:-_8"
    assert bundle.key_slot(KEY_ID) == "key:" + KEY_ID
    for slot in ("recovery", "password", "passkey:-_8", "passphrase:-_8", "key:" + KEY_ID):
        assert bundle.check_slot(slot) == slot
    refused_slots: tuple[object, ...] = ("passphrase:", "passphrase:Zh", "key:", "key:" + KEY_ID.upper(), "Password", 7)
    for bad in refused_slots:
        with refused("header_invalid"):
            bundle.check_slot(bad)
    with refused("header_invalid"):
        bundle.passphrase_slot(b"")


def test_password_and_passphrase_slots_are_kek_slots_and_the_key_slot_is_not() -> None:
    kek = bytes(range(32))
    for slot in ("password", "passphrase:Y3JlZA"):
        sealed = bundle.seal_bundle(kek, USER, slot, ALICE)
        assert bundle.open_bundle(kek, USER, slot, sealed).public() == ALICE.public()
        raw = b64u_decode(sealed)
        aad = P + b"bundle\x00" + USER.encode() + b"\x00" + slot.encode()
        assert AESGCM(kek).decrypt(raw[:12], raw[12:], aad) == bundle.bundle_plaintext(ALICE)
    with refused("header_invalid"):
        bundle.seal_bundle(kek, USER, "key:" + KEY_ID, ALICE)
    with refused("header_invalid"):
        bundle.open_bundle(kek, USER, "key:" + KEY_ID, bundle.seal_bundle(kek, USER, "password", ALICE))
