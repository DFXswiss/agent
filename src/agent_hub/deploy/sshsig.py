"""OpenSSH SSHSIG signatures of a deploy device (ADR-849 section 3.2), pure functions.

A deploy device signs its hub requests, proposals and status texts with `ssh-keygen -Y sign` and its Ed25519 key, each
in a namespace of its own. This module builds the SSHSIG signed-data blob, parses armored signatures and the one-line
form of the hub request header, verifies an Ed25519 SSHSIG against one expected key and namespace, and signs (for the
shared vectors and the tests only; a device signs with `ssh-keygen`). Every refusal is `header_invalid` for a malformed
structure and `signature_invalid` for a key, namespace or signature that does not fit.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.crypto.errors import fail
from agent_hub.crypto.keys import ed25519_public_raw, ed25519_sign, ed25519_verify

MAGIC = b"SSHSIG"
VERSION = 1
ED25519 = b"ssh-ed25519"
ARMOR_BEGIN = "-----BEGIN SSH SIGNATURE-----"
ARMOR_END = "-----END SSH SIGNATURE-----"
ARMOR_LINE = 70
MAX_SIGNATURE_BYTES = 16384
"""The gate's `MAX_SIGNATURE_BYTES`: an armored signature longer than this is refused."""

NS_HUB = "dfx-deploy-hub"
NS_PROPOSAL = "dfx-deploy-proposal"
NS_STATUS = "dfx-deploy-status"
NS_PRD = "dfx-deploy-prd"


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


HASHES: dict[str, Callable[[bytes], bytes]] = {"sha512": _sha512, "sha256": _sha256}
_B64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")


@dataclass(frozen=True)
class Signature:
    """The fields of one SSHSIG (version 1)."""

    public_key: bytes
    namespace: str
    hash_alg: str
    signature: bytes


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _read(buf: bytes, pos: int) -> tuple[bytes, int]:
    if pos + 4 > len(buf):
        fail("header_invalid")
    (size,) = struct.unpack(">I", buf[pos : pos + 4])
    end = pos + 4 + size
    if end > len(buf):
        fail("header_invalid")
    return buf[pos + 4 : end], end


def _ascii(raw: bytes) -> str:
    if not all(0x20 <= b <= 0x7E for b in raw):
        fail("header_invalid")
    return raw.decode("ascii")


def signed_data(message: bytes, namespace: str, hash_alg: str = "sha512") -> bytes:
    """The SSHSIG signed-data blob: `"SSHSIG" || string(namespace) || string("") || string(alg) || string(H(m))`."""
    if not namespace or hash_alg not in HASHES:
        fail("header_invalid")
    digest = HASHES[hash_alg](message)
    parts = [_string(namespace.encode("ascii")), _string(b""), _string(hash_alg.encode("ascii")), _string(digest)]
    return MAGIC + b"".join(parts)


def ed25519_key_blob(public_raw: bytes) -> bytes:
    """The OpenSSH public key blob of a 32-byte Ed25519 key."""
    if len(public_raw) != 32:
        fail("header_invalid")
    return _string(ED25519) + _string(public_raw)


def ed25519_key_line(public_raw: bytes) -> str:
    """`ssh-ed25519 <base64 blob>` (without a comment)."""
    return "ssh-ed25519 " + base64.b64encode(ed25519_key_blob(public_raw)).decode("ascii")


def _b64(text: str) -> bytes:
    if not _B64_RE.fullmatch(text) or len(text) % 4:
        fail("header_invalid")
    raw: bytes | None
    try:
        raw = base64.b64decode(text, validate=True)
    except binascii.Error:
        raw = None
    # `fail` outside the except block, so the refusal carries no context (agent_hub.crypto.errors.fail)
    if raw is None or base64.b64encode(raw).decode("ascii") != text:
        fail("header_invalid")
    return raw


def parse_ed25519_key_line(line: str) -> bytes:
    """The 32 raw bytes of an `ssh-ed25519 <base64> [comment]` line; anything else is `header_invalid`."""
    parts = line.strip().split(" ")
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        fail("header_invalid")
    blob = _b64(parts[1])
    key_type, pos = _read(blob, 0)
    raw, pos = _read(blob, pos)
    if key_type != ED25519 or len(raw) != 32 or pos != len(blob):
        fail("header_invalid")
    return raw


def fingerprint(key_blob: bytes) -> str:
    """`SHA256:<base64 without padding>` of a public key blob, as `ssh-keygen -l` prints it."""
    return "SHA256:" + base64.b64encode(_sha256(key_blob)).decode("ascii").rstrip("=")


def raw_fingerprint(raw: bytes) -> str:
    """The fingerprint of a raw X25519 key (ADR-849 section 3.1): `SHA256:` and base64 without padding."""
    return fingerprint(raw)


def blob_of_armored(armored: str) -> bytes:
    """The SSHSIG blob of an armored signature (at most `MAX_SIGNATURE_BYTES` characters)."""
    if len(armored) > MAX_SIGNATURE_BYTES:
        fail("size_exceeded")
    lines = armored.strip("\n").split("\n")
    if len(lines) < 3 or lines[0] != ARMOR_BEGIN or lines[-1] != ARMOR_END:
        fail("header_invalid")
    return _b64("".join(lines[1:-1]))


def blob_of_header(value: str) -> bytes:
    """The SSHSIG blob of the header `X-Deploy-Signature` (standard base64 on one line)."""
    if len(value) > MAX_SIGNATURE_BYTES:
        fail("size_exceeded")
    return _b64(value)


def armor(blob: bytes) -> str:
    """The armored form `ssh-keygen` writes: lines of 70 characters and a final line feed."""
    text = base64.b64encode(blob).decode("ascii")
    body = "\n".join(text[i : i + ARMOR_LINE] for i in range(0, len(text), ARMOR_LINE))
    return f"{ARMOR_BEGIN}\n{body}\n{ARMOR_END}\n"


def header_value(armored: str) -> str:
    """The one-line header form of an armored signature: its base64 without armor lines and line breaks."""
    return base64.b64encode(blob_of_armored(armored)).decode("ascii")


def parse(blob: bytes) -> Signature:
    """The fields of an SSHSIG blob; trailing bytes and another version are `header_invalid`."""
    if blob[:6] != MAGIC or blob[6:10] != struct.pack(">I", VERSION):
        fail("header_invalid")
    public_key, pos = _read(blob, 10)
    namespace, pos = _read(blob, pos)
    _reserved, pos = _read(blob, pos)
    hash_alg, pos = _read(blob, pos)
    signature, pos = _read(blob, pos)
    if pos != len(blob):
        fail("header_invalid")
    return Signature(public_key, _ascii(namespace), _ascii(hash_alg), signature)


def verify_ed25519(blob: bytes, message: bytes, public_raw: bytes, namespace: str) -> None:
    """Verify an SSHSIG made by exactly the Ed25519 key `public_raw` in exactly `namespace` over `message`."""
    sig = parse(blob)
    if sig.public_key != ed25519_key_blob(public_raw) or sig.namespace != namespace or sig.hash_alg not in HASHES:
        fail("signature_invalid")
    sig_type, pos = _read(sig.signature, 0)
    raw, pos = _read(sig.signature, pos)
    if sig_type != ED25519 or len(raw) != 64 or pos != len(sig.signature):
        fail("signature_invalid")
    ed25519_verify(public_raw, raw, signed_data(message, namespace, sig.hash_alg))


def sign_ed25519(key: Ed25519PrivateKey, message: bytes, namespace: str) -> str:
    """An armored SSHSIG as `ssh-keygen -Y sign` writes it (sha512); Ed25519 is deterministic, so vectors are fixed."""
    raw = ed25519_sign(key, signed_data(message, namespace))
    parts = [
        MAGIC,
        struct.pack(">I", VERSION),
        _string(ed25519_key_blob(ed25519_public_raw(key))),
        _string(namespace.encode("ascii")),
        _string(b""),
        _string(b"sha512"),
        _string(_string(ED25519) + _string(raw)),
    ]
    return armor(b"".join(parts))


def key_fingerprint_of(armored: str) -> str:
    """The fingerprint of the public key inside an armored signature (the `meta.fingerprint` of a signature entry)."""
    return fingerprint(parse(blob_of_armored(armored)).public_key)
