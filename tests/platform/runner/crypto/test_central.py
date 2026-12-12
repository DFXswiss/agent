"""Copied from tests/platform/hub/crypto/test_central.py.

U-CRY-central (ADR-538 section 1, 04-crypto.md section 4.15a): the root-signed certificate of a central executor."""

from __future__ import annotations

import secrets

import pytest

from agent_runner.crypto import central as crypto
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, ed25519_public_raw, x25519_private, x25519_public_raw

ROOT = ed25519_private(bytes(range(32)))


def test_the_certificate_verifies_only_under_the_root() -> None:
    device = "0193002d-0000-7000-8000-000000000042"
    root_public = ed25519_public_raw(ROOT)
    made = crypto.make_certificate(ROOT, device=device, seq=7)
    assert crypto.verify_certificate(root_public, made) == {"device": device, "seq": 7, "v": 1}
    other = ed25519_public_raw(ed25519_private(secrets.token_bytes(32)))
    with pytest.raises(CryptoError, match="signature_invalid"):
        crypto.verify_certificate(other, made)
    moved = {"cert": {**made["cert"], "seq": 8}, "sig": made["sig"]}  # type: ignore[dict-item]
    with pytest.raises(CryptoError, match="signature_invalid"):
        crypto.verify_certificate(root_public, moved)
    for broken in ({"cert": made["cert"]}, {**made, "cert": {**made["cert"], "v": 2}}):  # type: ignore[dict-item]
        with pytest.raises(CryptoError, match="header_invalid"):
            crypto.verify_certificate(root_public, broken)
    with pytest.raises(CryptoError, match="header_invalid"):
        crypto.make_certificate(ROOT, device="not-a-device", seq=1)


SENDER = "0193002d-0000-7000-8000-000000000001"
RECIPIENT = "0193002d-0000-7000-8000-000000000002"
SUBSCRIPTION = "0193002d-0000-7000-8000-000000000003"
OWNER = "0193002d-0000-7000-8000-000000000004"


def renewal_fields(**changes: object) -> dict[str, object]:
    named: dict[str, object] = {
        "sender": SENDER,
        "recipient": RECIPIENT,
        "subscription": SUBSCRIPTION,
        "owner": OWNER,
        "base_version": 3,
        **changes,
    }
    return crypto.renewal_fields(**named)  # type: ignore[arg-type]


def test_a_handed_over_renewal_opens_only_for_its_recipient_and_fields() -> None:
    """ADR-538 section 6, step P2 (04-crypto.md section 4.15c): sealed to one central executor, signed by the handing
    device, bound to the sender, the recipient, the record, its owner and the replaced version."""
    sender, kem = ed25519_private(bytes(range(1, 33))), x25519_private(bytes(range(2, 34)))
    fields = renewal_fields()
    assert fields == {
        "base_version": 3,
        "owner": OWNER,
        "recipient": RECIPIENT,
        "sender": SENDER,
        "subscription": SUBSCRIPTION,
        "v": 1,
    }
    base, new = {"ct": "old", "header": {"version": 3}}, {"ct": "new", "header": {"version": 4}}
    made = crypto.seal_renewal(x25519_public_raw(kem), sender, fields, base_record=base, record=new)
    assert sorted(made) == ["sealed", "sig"]
    crypto.verify_renewal(ed25519_public_raw(sender), fields, sealed=made["sealed"], sig=made["sig"])
    assert crypto.open_renewal(kem, fields, sealed=made["sealed"]) == {"base_record": base, "record": new}
    # a deterministic seal with a given ephemeral key, another one without
    ephemeral = x25519_private(bytes(range(3, 35)))
    again = [
        crypto.seal_renewal(x25519_public_raw(kem), sender, fields, base_record=base, record=new, ephemeral=ephemeral)
        for _ in range(2)
    ]
    assert again[0] == again[1] != made
    # another signer, another field and another recipient key are refused
    other = ed25519_public_raw(ed25519_private(secrets.token_bytes(32)))
    with pytest.raises(CryptoError, match="signature_invalid"):
        crypto.verify_renewal(other, fields, sealed=made["sealed"], sig=made["sig"])
    for changed in (
        renewal_fields(base_version=4),
        renewal_fields(owner=SENDER),
        renewal_fields(subscription=OWNER),
        renewal_fields(sender=RECIPIENT),
        renewal_fields(recipient=SENDER),
    ):
        with pytest.raises(CryptoError, match="signature_invalid"):
            crypto.verify_renewal(ed25519_public_raw(sender), changed, sealed=made["sealed"], sig=made["sig"])
        with pytest.raises(CryptoError, match="decrypt_failed"):
            crypto.open_renewal(kem, changed, sealed=made["sealed"])
    with pytest.raises(CryptoError, match="decrypt_failed"):
        crypto.open_renewal(x25519_private(secrets.token_bytes(32)), fields, sealed=made["sealed"])


def test_a_handed_over_renewal_of_another_form_is_refused() -> None:
    sender, kem = ed25519_private(bytes(range(1, 33))), x25519_private(bytes(range(2, 34)))
    for broken in ({"sender": "no-device"}, {"owner": 7}, {"base_version": -1}, {"base_version": "3"}):
        with pytest.raises(CryptoError, match="header_invalid"):
            renewal_fields(**broken)
    fields = renewal_fields()
    # the sealed records are objects, and nothing else is sealed with them
    for base, new in (("text", {}), ({}, ["list"])):
        made = crypto.seal_renewal(x25519_public_raw(kem), sender, fields, base_record=base, record=new)
        with pytest.raises(CryptoError, match="header_invalid"):
            crypto.open_renewal(kem, fields, sealed=made["sealed"])
    info = P + crypto.LABEL_RENEWAL + canonical(fields)
    extra = b64u_encode(hpke.seal(x25519_public_raw(kem), info, canonical({"record": {}})))
    with pytest.raises(CryptoError, match="header_invalid"):
        crypto.open_renewal(kem, fields, sealed=extra)
    with pytest.raises(CryptoError):
        crypto.verify_renewal(ed25519_public_raw(sender), fields, sealed="not base64url!", sig="x")
