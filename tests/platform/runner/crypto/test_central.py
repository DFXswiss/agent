"""Copied from tests/platform/hub/crypto/test_central.py.

U-CRY-central (ADR-538 section 1, 04-crypto.md section 4.15a): the root-signed certificate of a central executor."""

from __future__ import annotations

import secrets

import pytest

from agent_runner.crypto import central as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, ed25519_public_raw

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
