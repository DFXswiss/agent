"""Copied from tests/platform/hub/crypto/test_platformkey.py.

U-CRY-platformkey (04-crypto.md section 4.15, ADR-470): derivation, certificate, the wrap of the platform key to a
device with key confirmation and a user's credential key sealed for the platform key."""

from __future__ import annotations

import secrets

import pytest

from agent_runner.crypto import hpke
from agent_runner.crypto import platformkey as crypto
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity, ed25519_private, ed25519_public_raw

ROOT = ed25519_private(bytes(range(32)))
SEED = bytes(range(32))


def test_epochs_are_derived_and_distinct() -> None:
    first, second = crypto.derive_platform_key(SEED, 1), crypto.derive_platform_key(SEED, 2)
    assert first == crypto.derive_platform_key(SEED, 1)
    assert len(first) == 32
    assert first != second
    assert crypto.platform_kem_public(first) != crypto.platform_kem_public(second)
    with pytest.raises(CryptoError):
        crypto.derive_platform_key(SEED, 0)


def test_the_certificate_verifies_only_as_signed() -> None:
    key = crypto.derive_platform_key(SEED, 1)
    made = crypto.make_certificate(ROOT, key, epoch=1, seq=4)
    public = ed25519_public_raw(ROOT)
    assert crypto.verify_certificate(public, made) == {
        "epoch": 1,
        "kem": crypto.platform_kem_public(key),
        "seq": 4,
        "v": 1,
    }
    for broken in ({**made["cert"], "seq": 5}, {**made["cert"], "v": 2}, {**made["cert"], "kem": 7}):  # type: ignore[dict-item]
        with pytest.raises(CryptoError):
            crypto.verify_certificate(public, {"cert": broken, "sig": made["sig"]})
    with pytest.raises(CryptoError):
        crypto.verify_certificate(public, {"cert": made["cert"]})


def test_a_device_opens_only_the_certified_key() -> None:
    device, other = Identity.generate(), uuid7()
    recipient = uuid7()
    key = crypto.derive_platform_key(SEED, 3)
    wrap = crypto.wrap_platform_key(device.kem_public(), epoch=3, recipient=recipient, platform_key=key)
    sig = crypto.sign_platform_wrap(ROOT, epoch=3, recipient=recipient, wrap=wrap)
    crypto.verify_platform_wrap(ed25519_public_raw(ROOT), epoch=3, recipient=recipient, wrap=wrap, signature=sig)
    with pytest.raises(CryptoError):
        crypto.verify_platform_wrap(ed25519_public_raw(ROOT), epoch=3, recipient=other, wrap=wrap, signature=sig)
    certified = crypto.platform_kem_public(key)
    assert (
        crypto.unwrap_platform_key(device.kem, epoch=3, recipient=recipient, wrap=wrap, certified_kem=certified) == key
    )
    # another key than the certificate's, another epoch or recipient, a malformed recipient
    forged = crypto.wrap_platform_key(
        device.kem_public(), epoch=3, recipient=recipient, platform_key=secrets.token_bytes(32)
    )
    with pytest.raises(CryptoError, match="decrypt_failed"):
        crypto.unwrap_platform_key(device.kem, epoch=3, recipient=recipient, wrap=forged, certified_kem=certified)
    with pytest.raises(CryptoError):
        crypto.unwrap_platform_key(device.kem, epoch=4, recipient=recipient, wrap=wrap, certified_kem=certified)
    with pytest.raises(CryptoError, match="header_invalid"):
        crypto.wrap_platform_key(device.kem_public(), epoch=3, recipient="device", platform_key=key)


def test_a_credential_key_sealed_for_the_platform_key() -> None:
    user, signer = uuid7(), ed25519_private(secrets.token_bytes(32))
    key, ck = crypto.derive_platform_key(SEED, 2), secrets.token_bytes(32)
    public = b64u_decode(crypto.platform_kem_public(key), 32)
    wrap = crypto.wrap_cred_key(public, user=user, cred_epoch=5, platform_epoch=2, cred_key=ck)
    sig = crypto.sign_cred_wrap(signer, user=user, cred_epoch=5, platform_epoch=2, wrap=wrap)
    crypto.verify_cred_wrap(
        ed25519_public_raw(signer), user=user, cred_epoch=5, platform_epoch=2, wrap=wrap, signature=sig
    )
    assert crypto.unwrap_cred_key(key, user=user, cred_epoch=5, platform_epoch=2, wrap=wrap) == ck
    with pytest.raises(CryptoError):
        crypto.unwrap_cred_key(key, user=user, cred_epoch=6, platform_epoch=2, wrap=wrap)
    with pytest.raises(CryptoError, match="header_invalid"):
        crypto.wrap_cred_key(public, user="nobody", cred_epoch=5, platform_epoch=2, cred_key=ck)
    # a seal of anything but 32 bytes is refused
    info = P + crypto.LABEL_CRED + canonical({"cred_epoch": 5, "platform_epoch": 2, "user": user})
    short = b64u_encode(hpke.seal(public, info, b"sixteen-bytes-ok"))
    with pytest.raises(CryptoError, match="decrypt_failed"):
        crypto.unwrap_cred_key(key, user=user, cred_epoch=5, platform_epoch=2, wrap=short)
