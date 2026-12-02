"""Standard Web Push without a vendor kit: the payload encryption of RFC 8291 (`aes128gcm`, RFC 8188), the VAPID
authorization of RFC 8292 and the check of a subscription a browser hands in.

- `encrypt` seals a payload for one subscription: a fresh P-256 key pair and salt per message, ECDH with the browser's
  `p256dh` key, HKDF with its `auth` secret, AES-128-GCM in one record. The push service of the browser vendor carries
  the result and cannot read it.
- `vapid_header` signs the JWT (ES256) that tells the push service which application server sends; the key pair is the
  hub's push key (`agent_hub.push.store`), never the signing key.
- `check_subscription` accepts only an `https` endpoint on the default port of a known push service (`SERVICES`): the
  hub sends to that address, so any other host - an internal address above all - is refused before it is stored.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

RECORD_SIZE = 4096
"""The record size of the one record of a message (RFC 8188 `rs`); a payload must fit it."""
MAX_BODY = 4096
"""The largest message body every push service must accept (RFC 8030 section 7.2, RFC 8291 section 4)."""
MAX_PAYLOAD = MAX_BODY - 16 - 4 - 1 - 65 - 16 - 1
"""The most plaintext bytes of a message: the body minus the header (salt, record size, key length, key), the GCM tag
and the padding delimiter (3993 bytes)."""
MAX_ENDPOINT = 2048
MAX_HOST = 253
HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
"""A host name of DNS labels (1-63 letters, digits and inner hyphens), lower case, without port or user."""
JWT_SECONDS = 12 * 3600
"""Lifetime of a VAPID token (RFC 8292 section 2: at most 24 hours)."""
SERVICES: tuple[tuple[str, str], ...] = (
    ("fcm.googleapis.com", "google"),
    ("updates.push.services.mozilla.com", "mozilla"),
    ("push.services.mozilla.com", "mozilla"),
    ("web.push.apple.com", "apple"),
    ("push.apple.com", "apple"),
    ("notify.windows.com", "microsoft"),
)
"""Host (or parent domain of the host) of every push service a browser hands out today, and its name."""


class SubscriptionInvalid(ValueError):
    """A subscription the hub does not accept; the message names the rule, never the value."""


@dataclass(frozen=True)
class Subscription:
    """A checked subscription: endpoint, service name and the browser's two keys."""

    endpoint: str
    service: str
    p256dh: bytes
    auth: bytes


def b64u(data: bytes) -> str:
    """URL-safe base64 without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    """The bytes of URL-safe base64 text with or without padding; ValueError for anything else."""
    if not text or any(char not in _B64U for char in text.rstrip("=")):
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except binascii.Error as error:
        raise ValueError("not base64url") from error


_B64U = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def service_of(endpoint: str) -> str | None:
    """The push service of an endpoint, None for an endpoint the hub does not send to. The host is the whole network
    location (no user, no port, not even `:443`, so the VAPID audience is the origin) in lower case, made of DNS labels
    of letters, digits and hyphens only and no IDNA label (`xn--`): a host an HTTP client sends to without failing."""
    # no control character or space anywhere: urlsplit drops some of them before it parses
    unprintable = any(char <= " " or char == "\x7f" for char in endpoint)
    if len(endpoint) > MAX_ENDPOINT or not endpoint.isascii() or unprintable:
        return None
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return None
    host = parts.netloc
    if parts.scheme != "https" or HOST.fullmatch(host) is None or len(host) > MAX_HOST or "xn--" in host:
        return None
    if parts.fragment or not parts.path.startswith("/"):
        return None
    for domain, service in SERVICES:
        if host == domain or host.endswith(f".{domain}"):
            return service
    return None


def check_subscription(endpoint: str, p256dh: str, auth: str) -> Subscription:
    """The checked subscription of a browser (module docstring); SubscriptionInvalid otherwise."""
    service = service_of(endpoint)
    if service is None:
        raise SubscriptionInvalid("endpoint")
    try:
        key, secret = b64u_decode(p256dh), b64u_decode(auth)
    except ValueError as error:
        raise SubscriptionInvalid("keys") from error
    if len(key) != 65 or len(secret) != 16:
        raise SubscriptionInvalid("keys")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), key)
    except ValueError as error:
        raise SubscriptionInvalid("keys") from error
    return Subscription(endpoint=endpoint, service=service, p256dh=key, auth=secret)


def endpoint_digest(endpoint: str) -> str:
    """The hex SHA-256 of an endpoint: how a browser finds its own row in the list without the hub showing endpoints."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def new_key() -> tuple[bytes, bytes]:
    """A new VAPID key pair: the 32-byte private scalar and the 65-byte uncompressed public point."""
    private = ec.generate_private_key(ec.SECP256R1())
    scalar = private.private_numbers().private_value.to_bytes(32, "big")
    return scalar, public_point(private)


def public_point(private: ec.EllipticCurvePrivateKey) -> bytes:
    """The uncompressed point of a private key's public key."""
    return private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def private_key(scalar: bytes) -> ec.EllipticCurvePrivateKey:
    """The P-256 private key of a 32-byte scalar."""
    return ec.derive_private_key(int.from_bytes(scalar, "big"), ec.SECP256R1())


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    # one block is enough for every length used here (at most 32 bytes)
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(
    payload: bytes,
    p256dh: bytes,
    auth: bytes,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """The `aes128gcm` body of one push message (RFC 8291 section 3.4, RFC 8188 section 2.1). `sender` and `salt` are
    fresh for every message; tests pass the values of RFC 8291 appendix A."""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload too large")
    local = sender if sender is not None else ec.generate_private_key(ec.SECP256R1())
    seed = salt if salt is not None else os.urandom(16)
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    local_public = public_point(local)
    shared = local.exchange(ec.ECDH(), receiver)
    ikm = _hkdf_expand(_hkdf_extract(auth, shared), b"WebPush: info\x00" + p256dh + local_public, 32)
    prk = _hkdf_extract(seed, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    sealed = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = seed + RECORD_SIZE.to_bytes(4, "big") + bytes([len(local_public)]) + local_public
    return header + sealed


def _jwt_part(value: dict[str, object]) -> str:
    return b64u(json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def vapid_header(endpoint: str, key: ec.EllipticCurvePrivateKey, subject: str, *, now: float | None = None) -> str:
    """The `Authorization` value `vapid t=<jwt>, k=<public key>` for a message to `endpoint` (RFC 8292 section 3)."""
    parts = urlsplit(endpoint)
    issued = int(time.time() if now is None else now)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": issued + JWT_SECONDS, "sub": subject}
    signing_input = f"{_jwt_part({'alg': 'ES256', 'typ': 'JWT'})}.{_jwt_part(claims)}"
    r, s = decode_dss_signature(key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={signing_input}.{b64u(signature)}, k={b64u(public_point(key))}"
