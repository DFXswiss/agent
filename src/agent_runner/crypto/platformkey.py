"""Copied from src/agent_hub/crypto/platformkey.py.

The platform key `PK_e` (04-crypto.md sections 2, 3 and 4.15, ADR-470, rule E-50).

One key of the whole platform per epoch `e`, held by every certified platform device and by nobody else; the hub stores
only wraps and a root-signed certificate of its public half and never sees the key.

- **Derivation.** `PK_e = HKDF(ikm=root_seed, info=P || "platform-key\\0" || ascii(e))`: the operator CLI derives every
  epoch from the platform root seed it already keeps offline, so there is no further secret to store or lose; a
  decertified device that held `PK_1 .. PK_e` cannot compute `PK_{e+1}`. The X25519 key of the epoch is
  `HKDF(ikm=PK_e, info=P || "platform-kem")` (`kem`), its public key `kem_pub`.
- **Certificate.** `{"cert": {"epoch", "kem", "seq", "v": 1}, "sig"}` with
  `sig = Ed25519_root(P || "platform-key-cert\\0" || canonical(cert))`; `seq` is the head of the platform log the root
  saw when it made the epoch. A verifier uses an epoch for new wraps only while its verified platform log has no
  `device_decertify` after `seq` (`usable`), so a hub that withholds a rotation cannot keep new secrets readable for a
  decertified device.
- **Key wrap to a device.** HPKE to the device's X25519 key from the verified platform log with
  `info = P || "platform-wrap\\0" || canonical({"epoch", "recipient"})`; the wrapper (the root, or a certified platform
  device holding the epoch) signs `P || "platform-wrap\\0" || canonical({"epoch", "recipient", "wrap"})`. The
  recipient accepts the key only when its `kem_pub` equals the certificate's `kem` (key confirmation): a wrapper can
  never hand a device a key the root did not certify.
- **Credential key for the platform.** A user's `CK_c` sealed by HPKE to `kem_pub` of epoch `p` with
  `info = P || "platform-cred\\0" || canonical({"cred_epoch": c, "platform_epoch": p, "user"})`; the wrapper signs
  `P || "platform-cred\\0" || canonical({"cred_epoch", "platform_epoch", "user", "wrap"})`. Who may wrap is decided
  by the verifiers (`agent_runner.platformkey`, `agent_hub.platformkey`), not here.
- **A GitHub delivery's routed fields** (ADR-798 addendum 1): `canonical({head_sha, number, repo, state})` (each null
  when the delivery names none) sealed by HPKE to `kem_pub` of epoch `e` with
  `info = P || "platform-github-delivery\\0" || canonical({"epoch": e, "seq": seq})`, `seq` the delivery's place in the
  hub's feed. The hub seals them at receipt and keeps only the ciphertext, so it stores no repository, commit or pull
  request; a platform device opens them in the feed. The label binds the epoch and the `seq`: a ciphertext moved to
  another row does not open.
"""

from __future__ import annotations

from typing import cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    canonical,
    parse_json,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.kdf import KEY_BYTES, hkdf
from agent_runner.crypto.keys import (
    ed25519_sign,
    ed25519_verify_b64u,
    x25519_private,
    x25519_public_raw,
)

VERSION = 1
PLATFORM_KEY = b"platform-key\x00"
PLATFORM_KEM = b"platform-kem"
LABEL_CERT = b"platform-key-cert\x00"
LABEL_WRAP = b"platform-wrap\x00"
LABEL_CRED = b"platform-cred\x00"
LABEL_DELIVERY = b"platform-github-delivery\x00"
DELIVERY_KEYS = frozenset({"head_sha", "number", "repo", "state"})
DELIVERY_TEXT_MAX = 140
"""The longest routed text: an `owner/name` of GitHub (39 + 1 + 100 characters); a SHA and a state are shorter."""
CERT_KEYS = frozenset({"cert", "sig"})
CERT_BODY_KEYS = frozenset({"epoch", "kem", "seq", "v"})
MAX_EPOCH = 2**31 - 1


def derive_platform_key(root_seed: bytes, epoch: int) -> bytes:
    """`PK_e` from the 32-byte Ed25519 seed of the platform root."""
    require_bytes(root_seed, KEY_BYTES)
    return hkdf(root_seed, P + PLATFORM_KEY + str(require_int(epoch, 1, MAX_EPOCH)).encode("ascii"))


def platform_kem(platform_key: bytes) -> X25519PrivateKey:
    """The X25519 private key of an epoch."""
    return x25519_private(hkdf(require_bytes(platform_key, KEY_BYTES), P + PLATFORM_KEM))


def platform_kem_public(platform_key: bytes) -> str:
    """b64u of the X25519 public key of an epoch (the certificate's `kem`)."""
    return b64u_encode(x25519_public_raw(platform_kem(platform_key)))


# -- certificate ---------------------------------------------------------------------------------------------------


def _cert_body(epoch: int, kem: str, seq: int) -> dict[str, object]:
    b64u_decode(kem, 32)
    return {"epoch": require_int(epoch, 1, MAX_EPOCH), "kem": kem, "seq": require_int(seq, 0), "v": VERSION}


def make_certificate(root: Ed25519PrivateKey, platform_key: bytes, *, epoch: int, seq: int) -> dict[str, object]:
    """The root-signed certificate of epoch `epoch` made at platform-log head `seq`."""
    body = _cert_body(epoch, platform_kem_public(platform_key), seq)
    return {"cert": body, "sig": b64u_encode(ed25519_sign(root, P + LABEL_CERT + canonical(body)))}


def verify_certificate(root_public: bytes, certificate: object) -> dict[str, object]:
    """The checked body `{epoch, kem, seq, v}` of a certificate (`header_invalid`, `signature_invalid`)."""
    data = require_keys(certificate, CERT_KEYS)
    body = require_keys(data["cert"], CERT_BODY_KEYS)
    if body["v"] != VERSION or not isinstance(body["kem"], str):
        fail("header_invalid")
    checked = _cert_body(cast(int, body["epoch"]), body["kem"], cast(int, body["seq"]))
    ed25519_verify_b64u(root_public, data["sig"], P + LABEL_CERT + canonical(checked))
    return checked


# -- wrap of the platform key to one device -------------------------------------------------------------------------


def _wrap_fields(epoch: int, recipient: str) -> dict[str, object]:
    if not isinstance(recipient, str) or not is_uuid7(recipient):
        fail("header_invalid")
    return {"epoch": require_int(epoch, 1, MAX_EPOCH), "recipient": recipient}


def wrap_platform_key(
    device_kem_public: bytes,
    *,
    epoch: int,
    recipient: str,
    platform_key: bytes,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """Seal `PK_e` to one device; `ephemeral` only for test vectors."""
    require_bytes(platform_key, KEY_BYTES)
    info = P + LABEL_WRAP + canonical(_wrap_fields(epoch, recipient))
    return b64u_encode(hpke.seal(device_kem_public, info, platform_key, ephemeral))


def wrap_signature_text(epoch: int, recipient: str, wrap: str) -> bytes:
    b64u_decode(wrap)
    return P + LABEL_WRAP + canonical({**_wrap_fields(epoch, recipient), "wrap": wrap})


def sign_platform_wrap(wrapper: Ed25519PrivateKey, *, epoch: int, recipient: str, wrap: str) -> str:
    return b64u_encode(ed25519_sign(wrapper, wrap_signature_text(epoch, recipient, wrap)))


def verify_platform_wrap(wrapper_sig_public: bytes, *, epoch: int, recipient: str, wrap: str, signature: str) -> None:
    """The wrapper's signature (`signature_invalid`); the hub checks it without any key."""
    ed25519_verify_b64u(wrapper_sig_public, signature, wrap_signature_text(epoch, recipient, wrap))


def unwrap_platform_key(
    device_kem: X25519PrivateKey, *, epoch: int, recipient: str, wrap: str, certified_kem: str
) -> bytes:
    """Open a wrap and confirm the key against the certificate's `kem` (`decrypt_failed` otherwise)."""
    info = P + LABEL_WRAP + canonical(_wrap_fields(epoch, recipient))
    key = hpke.open_(device_kem, info, b64u_decode(wrap))
    if len(key) != KEY_BYTES or platform_kem_public(key) != certified_kem:
        fail("decrypt_failed")
    return key


# -- a user's credential key sealed for the platform ----------------------------------------------------------------


def _cred_fields(user: str, cred_epoch: int, platform_epoch: int) -> dict[str, object]:
    if not isinstance(user, str) or not is_uuid7(user):
        fail("header_invalid")
    return {
        "cred_epoch": require_int(cred_epoch, 1, MAX_EPOCH),
        "platform_epoch": require_int(platform_epoch, 1, MAX_EPOCH),
        "user": user,
    }


def wrap_cred_key(
    platform_kem_pub: bytes,
    *,
    user: str,
    cred_epoch: int,
    platform_epoch: int,
    cred_key: bytes,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """Seal a user's `CK_c` to the platform key of epoch `platform_epoch`."""
    require_bytes(cred_key, KEY_BYTES)
    info = P + LABEL_CRED + canonical(_cred_fields(user, cred_epoch, platform_epoch))
    return b64u_encode(hpke.seal(platform_kem_pub, info, cred_key, ephemeral))


def cred_signature_text(user: str, cred_epoch: int, platform_epoch: int, wrap: str) -> bytes:
    b64u_decode(wrap)
    return P + LABEL_CRED + canonical({**_cred_fields(user, cred_epoch, platform_epoch), "wrap": wrap})


def sign_cred_wrap(wrapper: Ed25519PrivateKey, *, user: str, cred_epoch: int, platform_epoch: int, wrap: str) -> str:
    return b64u_encode(ed25519_sign(wrapper, cred_signature_text(user, cred_epoch, platform_epoch, wrap)))


def verify_cred_wrap(
    wrapper_sig_public: bytes, *, user: str, cred_epoch: int, platform_epoch: int, wrap: str, signature: str
) -> None:
    ed25519_verify_b64u(wrapper_sig_public, signature, cred_signature_text(user, cred_epoch, platform_epoch, wrap))


def unwrap_cred_key(platform_key: bytes, *, user: str, cred_epoch: int, platform_epoch: int, wrap: str) -> bytes:
    """Open a user's `CK_c` with `PK_p` (`hpke_short`, `decrypt_failed`)."""
    info = P + LABEL_CRED + canonical(_cred_fields(user, cred_epoch, platform_epoch))
    key = hpke.open_(platform_kem(platform_key), info, b64u_decode(wrap))
    if len(key) != KEY_BYTES:
        fail("decrypt_failed")
    return key


# -- the routed fields of a GitHub delivery sealed for the platform -------------------------------------------------


def _delivery_info(epoch: int, seq: int) -> bytes:
    return P + LABEL_DELIVERY + canonical({"epoch": require_int(epoch, 1, MAX_EPOCH), "seq": require_int(seq, 1)})


def _delivery_fields(fields: object) -> dict[str, object]:
    """The four routed fields, each null or of its form (`header_invalid` otherwise)."""
    data = require_keys(fields, DELIVERY_KEYS)
    for name in ("head_sha", "repo", "state"):
        value = data[name]
        if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= DELIVERY_TEXT_MAX):
            fail("header_invalid")
    if data["number"] is not None:
        require_int(data["number"], 1, MAX_EPOCH)
    return data


def seal_github_delivery(
    platform_kem_pub: bytes,
    *,
    epoch: int,
    seq: int,
    fields: dict[str, object],
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """Seal the routed fields `{head_sha, number, repo, state}` of the GitHub delivery `seq` to the platform key of
    epoch `epoch` (the hub, which holds only the certificate's `kem`)."""
    plaintext = canonical(_delivery_fields(fields))
    return b64u_encode(hpke.seal(platform_kem_pub, _delivery_info(epoch, seq), plaintext, ephemeral))


def open_github_delivery(platform_key: bytes, *, epoch: int, seq: int, sealed: str) -> dict[str, object]:
    """Open the routed fields of delivery `seq` with `PK_epoch` (`hpke_short`, `decrypt_failed`, `header_invalid`)."""
    plaintext = hpke.open_(platform_kem(platform_key), _delivery_info(epoch, seq), b64u_decode(sealed))
    return _delivery_fields(parse_json(plaintext))
