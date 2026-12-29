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

**A pending renewal handed over** (ADR-538 section 6, step P2; 04-crypto.md section 4.15c). A runner device hands a
renewal of a further subscription the hub has not confirmed (`runner.subscription_renewal`, ADR-092 section 2) to a
central executor "sealed to the central executor" (ADR-538 section 1: before step P5 the device key of every certified
central executor, one item each):

- **Fields.** `{"base_version", "owner", "recipient", "sender", "subscription", "v": 1}`: the handing device, the
  central executor, the record, its owner and the record version the renewal replaces.
- **Sealed.** `HPKE(recipient's X25519 key, info = P || "central-renewal\\0" || canonical(fields),
  canonical({"base_record", "record"}))` - the two sealed records of the row, which stay ciphertext under the owner's
  `CK` inside.
- **Signature.** `Ed25519_sender(P || "central-renewal\\0" || canonical(fields + {"sealed"}))`, which the hub checks
  without any key and the central executor checks again with the sender's key from its own verified platform log.
- **Generation.** `generation = hex(SHA-256(P || "central-renewal-generation\\0" || base_record.sig))`: the record the
  renewal replaces, exactly. A record that is deleted and created again under its ID counts its versions from the start,
  so the ID and the version alone name renewals of two logins. The generation stays the same for one renewal, however
  often it is sealed, and is signed beside the fields: `generation_sig = Ed25519_sender(P ||
  "central-renewal-generation-sig\\0" || canonical(fields + {"generation", "sealed"}))`. The form above stays as it is,
  so an executor of an older release opens the copy too; one that knows the generation also checks that the opened
  `base_record` yields it.

**A minted GitHub token handed over** (ADR-538 section 6, step P4; 04-crypto.md section 4.15h). A runner device hands
each row of `runner.github_minted` - the owner and the SHA-256 of a token it minted through the device flow, never the
token - to the central executors in the same way, so that a disconnect still revokes the token at GitHub after the
strip:

- **Reference.** `ref = hex(SHA-256(P || "central-minted-ref\\0" || token_sha256))`, the row's name at the hub, which
  keeps one copy per sender, owner, reference and executor without learning the token's hash.
- **Fields.** `{"owner", "recipient", "ref", "sender", "v": 1}`.
- **Sealed.** `HPKE(recipient's X25519 key, info = P || "central-minted\\0" || canonical(fields),
  canonical({"token_sha256"}))`; the executor takes it only when the opened hash yields `ref`.
- **Signature.** `Ed25519_sender(P || "central-minted\\0" || canonical(fields + {"sealed"}))`, checked like the
  renewal's.
"""

from __future__ import annotations

import hashlib
import re
from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical, parse_json, require_int, require_keys
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

VERSION = 1
LABEL_CERT = b"central-cert\x00"
LABEL_RENEWAL = b"central-renewal\x00"
CERT_KEYS = frozenset({"cert", "sig"})
CERT_BODY_KEYS = frozenset({"device", "seq", "v"})
RENEWAL_KEYS = frozenset({"base_record", "record"})
LABEL_GENERATION = b"central-renewal-generation\x00"
LABEL_GENERATION_SIG = b"central-renewal-generation-sig\x00"
LABEL_MINTED = b"central-minted\x00"
LABEL_MINTED_REF = b"central-minted-ref\x00"
MINTED_KEYS = frozenset({"token_sha256"})
DIGEST = re.compile(r"[0-9a-f]{64}")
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
    if body["v"] != VERSION:
        fail("header_invalid")
    checked = _cert_body(cast(str, body["device"]), cast(int, body["seq"]))
    ed25519_verify_b64u(root_public, data["sig"], P + LABEL_CERT + canonical(checked))
    return checked


# -- a pending renewal handed over to a central executor --------------------------------------------------------------


def renewal_fields(
    *, sender: str, recipient: str, subscription: str, owner: str, base_version: int
) -> dict[str, object]:
    """The checked fields a handed-over renewal is bound to (module docstring; `header_invalid`)."""
    for value in (sender, recipient, subscription, owner):
        if not isinstance(value, str) or not is_uuid7(value):
            fail("header_invalid")
    return {
        "base_version": require_int(base_version, 0, MAX_SEQ),
        "owner": owner,
        "recipient": recipient,
        "sender": sender,
        "subscription": subscription,
        "v": VERSION,
    }


def _renewal_text(fields: dict[str, object], sealed: str) -> bytes:
    b64u_decode(sealed)
    return P + LABEL_RENEWAL + canonical({**fields, "sealed": sealed})


def seal_renewal(
    recipient_kem_public: bytes,
    sender: Ed25519PrivateKey,
    fields: dict[str, object],
    *,
    base_record: object,
    record: object,
    ephemeral: X25519PrivateKey | None = None,
) -> dict[str, str]:
    """`{"sealed", "sig"}`: the two sealed records of a pending renewal for one central executor, signed by the
    handing device (module docstring); `ephemeral` only for tests."""
    plaintext = canonical({"base_record": base_record, "record": record})
    info = P + LABEL_RENEWAL + canonical(fields)
    sealed = b64u_encode(hpke.seal(recipient_kem_public, info, plaintext, ephemeral))
    return {"sealed": sealed, "sig": b64u_encode(ed25519_sign(sender, _renewal_text(fields, sealed)))}


def verify_renewal(sender_sig_public: bytes, fields: dict[str, object], *, sealed: str, sig: object) -> None:
    """The handing device's signature (`signature_invalid`); the hub checks it without any key."""
    ed25519_verify_b64u(sender_sig_public, sig, _renewal_text(fields, sealed))


def open_renewal(recipient_kem: X25519PrivateKey, fields: dict[str, object], *, sealed: str) -> dict[str, object]:
    """`{"base_record", "record"}` of a handed-over renewal (`decrypt_failed`; `header_invalid` for another form)."""
    info = P + LABEL_RENEWAL + canonical(fields)
    found = require_keys(parse_json(hpke.open_(recipient_kem, info, b64u_decode(sealed))), RENEWAL_KEYS)
    for name in sorted(RENEWAL_KEYS):
        if not isinstance(found[name], dict):
            fail("header_invalid")
    return found


def renewal_generation(base_record: object) -> str:
    """The generation of a renewal, from the signature of the record it replaces (module docstring; `header_invalid` for
    a record without one)."""
    sig = base_record.get("sig") if isinstance(base_record, dict) else None
    if not isinstance(sig, str):
        fail("header_invalid")
    return hashlib.sha256(P + LABEL_GENERATION + b64u_decode(sig, 64)).hexdigest()


def _generation_text(fields: dict[str, object], generation: str, sealed: str) -> bytes:
    b64u_decode(sealed)
    return P + LABEL_GENERATION_SIG + canonical({**fields, "generation": _digest(generation), "sealed": sealed})


def sign_generation(sender: Ed25519PrivateKey, fields: dict[str, object], generation: str, *, sealed: str) -> str:
    """The handing device's signature that the copy `sealed` is one of this generation (module docstring)."""
    return b64u_encode(ed25519_sign(sender, _generation_text(fields, generation, sealed)))


def verify_generation(
    sender_sig_public: bytes, fields: dict[str, object], generation: str, *, sealed: str, sig: object
) -> None:
    """The handing device's signature over the generation (`signature_invalid`); the hub checks it without any key."""
    ed25519_verify_b64u(sender_sig_public, sig, _generation_text(fields, generation, sealed))


# -- a minted GitHub token handed over to a central executor ---------------------------------------------------------


def _digest(value: object) -> str:
    if not isinstance(value, str) or DIGEST.fullmatch(value) is None:
        fail("header_invalid")
    return value


def minted_ref(token_sha256: str) -> str:
    """The reference of a minted token's hash at the hub (module docstring; `header_invalid` for another form)."""
    return hashlib.sha256(P + LABEL_MINTED_REF + _digest(token_sha256).encode("ascii")).hexdigest()


def minted_fields(*, sender: str, recipient: str, owner: str, ref: str) -> dict[str, object]:
    """The checked fields a handed-over minted token is bound to (module docstring; `header_invalid`)."""
    for value in (sender, recipient, owner):
        if not isinstance(value, str) or not is_uuid7(value):
            fail("header_invalid")
    return {"owner": owner, "recipient": recipient, "ref": _digest(ref), "sender": sender, "v": VERSION}


def _minted_text(fields: dict[str, object], sealed: str) -> bytes:
    b64u_decode(sealed)
    return P + LABEL_MINTED + canonical({**fields, "sealed": sealed})


def seal_minted(
    recipient_kem_public: bytes,
    sender: Ed25519PrivateKey,
    fields: dict[str, object],
    *,
    token_sha256: str,
    ephemeral: X25519PrivateKey | None = None,
) -> dict[str, str]:
    """`{"sealed", "sig"}`: the hash of a minted token for one central executor, signed by the handing device (module
    docstring; `header_invalid` when the hash does not yield the fields' `ref`); `ephemeral` only for tests."""
    if minted_ref(token_sha256) != fields.get("ref"):
        fail("header_invalid")
    info = P + LABEL_MINTED + canonical(fields)
    sealed = b64u_encode(hpke.seal(recipient_kem_public, info, canonical({"token_sha256": token_sha256}), ephemeral))
    return {"sealed": sealed, "sig": b64u_encode(ed25519_sign(sender, _minted_text(fields, sealed)))}


def verify_minted(sender_sig_public: bytes, fields: dict[str, object], *, sealed: str, sig: object) -> None:
    """The handing device's signature (`signature_invalid`); the hub checks it without any key."""
    ed25519_verify_b64u(sender_sig_public, sig, _minted_text(fields, sealed))


def open_minted(recipient_kem: X25519PrivateKey, fields: dict[str, object], *, sealed: str) -> str:
    """The token hash of a handed-over minted token (`decrypt_failed`; `header_invalid` for another form or a hash
    that does not yield the fields' `ref`)."""
    info = P + LABEL_MINTED + canonical(fields)
    found = require_keys(parse_json(hpke.open_(recipient_kem, info, b64u_decode(sealed))), MINTED_KEYS)
    token_sha256 = _digest(found["token_sha256"])
    if minted_ref(token_sha256) != fields["ref"]:
        fail("header_invalid")
    return token_sha256
