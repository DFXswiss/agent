"""Copied from src/agent_hub/crypto/central.py.

The central certificate of a central executor (ADR-538 section 1, rule E-62; 04-crypto.md section 4.15a).

A central executor is a platform device the platform log certifies like every other (`device_certify`); its **role**
is named in addition by a root-signed certificate outside the platform log, as the platform-key certificate of ADR-470
section 1 is, so that older verifiers do not stop at an unknown entry type:

- **Certificate.** `{"cert": {"device", "seq", "v": 1}, "sig"}` with
  `sig = Ed25519_root(P || "central-cert\\0" || canonical(cert))`. `device` is a device the verified platform log
  certifies at `seq` (its certification lies at or before `seq` and has not ended). A runner device is never named in
  one.

Only new code reads it: the hub routes credential work only to devices named in a valid one (step P1), and from step P5
the central platform key is wrapped only for them. Who is valid is decided by the verifiers (`agent_hub.central.store`
against the hub's verified platform log), not here.
"""

from __future__ import annotations

from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto.encoding import P, b64u_encode, canonical, require_int, require_keys
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

VERSION = 1
LABEL_CERT = b"central-cert\x00"
CERT_KEYS = frozenset({"cert", "sig"})
CERT_BODY_KEYS = frozenset({"device", "seq", "v"})
MAX_SEQ = 2**53 - 1


def _cert_body(device: str, seq: int) -> dict[str, object]:
    if not isinstance(device, str) or not is_uuid7(device):
        fail("header_invalid")
    return {"device": device, "seq": require_int(seq, 0, MAX_SEQ), "v": VERSION}


def make_certificate(root: Ed25519PrivateKey, *, device: str, seq: int) -> dict[str, object]:
    """The root-signed central certificate of `device` made at platform-log head `seq`."""
    body = _cert_body(device, seq)
    return {"cert": body, "sig": b64u_encode(ed25519_sign(root, P + LABEL_CERT + canonical(body)))}


def verify_certificate(root_public: bytes, certificate: object) -> dict[str, object]:
    """The checked body `{device, seq, v}` of a certificate (`header_invalid`, `signature_invalid`)."""
    data = require_keys(certificate, CERT_KEYS)
    body = require_keys(data["cert"], CERT_BODY_KEYS)
    if body["v"] != VERSION or not isinstance(body["device"], str):
        fail("header_invalid")
    checked = _cert_body(body["device"], cast(int, body["seq"]))
    ed25519_verify_b64u(root_public, data["sig"], P + LABEL_CERT + canonical(checked))
    return checked
