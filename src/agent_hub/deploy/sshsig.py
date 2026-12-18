"""OpenSSH SSHSIG signatures of deploy approvals (ADR-849 sections 1 and 3.2), pure functions.

A deploy device signs its hub requests, proposals and status texts with `ssh-keygen -Y sign` and its Ed25519 key, each
in a namespace of its own. This module builds the SSHSIG signed-data blob, parses armored signatures and the one-line
form of the hub request header, verifies an Ed25519 SSHSIG against one expected key and namespace, and signs (for the
shared vectors and the tests only; a device signs with `ssh-keygen`).

The passkey part (section 1): an approval passkey is an `sk-ecdsa-sha2-nistp256@openssh.com` key whose `application`
is the RP ID; its WebAuthn assertion over the signed-data blob is wrapped unchanged as an SSHSIG of type
`webauthn-sk-ecdsa-sha2-nistp256@openssh.com`, which `ssh-keygen -Y verify` and the gate accept. `wrap_assertion`
refuses with `header_invalid` what OpenSSH or the gate would refuse; `verify_webauthn` checks a wrapped signature as
the approval page and the hub do. Every refusal is `header_invalid` for a malformed structure and `signature_invalid`
for a key, namespace or signature that does not fit.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from agent_hub.crypto.encoding import b64u_encode, is_printable_ascii
from agent_hub.crypto.errors import fail
from agent_hub.crypto.keys import P256_ORDER, ed25519_public_raw, ed25519_sign, ed25519_verify, p256_verify_raw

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
NS_RELEASE = "dfx-release"
"""The namespace of a release approval (ADR-1684, `agent_hub.merging.release_approvals`)."""
PASSKEY_NAMESPACES = frozenset({NS_PRD, NS_RELEASE})
"""The namespaces an approval passkey signs in: a production deploy approval and a release approval; no other."""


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
    # the alphabet, the padding at the end only and a length of a multiple of 4 leave nothing b64decode refuses
    raw = base64.b64decode(text, validate=True)
    if base64.b64encode(raw).decode("ascii") != text:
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
    """The SSHSIG blob of the header `X-Deploy-Signature` (standard base64 on one line, a malformed header form)."""
    if len(value) > MAX_SIGNATURE_BYTES:
        fail("header_invalid")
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


# --- Approval passkeys (ADR-849 section 1) ---

SK_ECDSA = b"sk-ecdsa-sha2-nistp256@openssh.com"
WEBAUTHN_SK = b"webauthn-sk-ecdsa-sha2-nistp256@openssh.com"
NISTP256 = b"nistp256"
FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_AT = 0x40
FLAG_ED = 0x80
RP_ID_HASH_BYTES = 32
AUTH_DATA_BYTES = 37
"""rpIdHash (32), flags (1) and counter (4): an assertion without attested data and without extensions."""
PRINCIPAL_PLACEHOLDER = "<principal>"


@dataclass(frozen=True)
class Webauthn:
    """The fields of the inner signature of a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` SSHSIG."""

    r: int
    s: int
    flags: int
    counter: bytes
    origin: bytes
    client_data: bytes
    extensions: bytes


def sk_key_blob(point: bytes, application: str) -> bytes:
    """The public key blob of an approval passkey: its 65-byte uncompressed P-256 point and the RP ID."""
    if len(point) != 65 or point[0] != 0x04 or not application or not is_printable_ascii(application):
        fail("header_invalid")
    return _string(SK_ECDSA) + _string(NISTP256) + _string(point) + _string(application.encode("ascii"))


def sk_key_line(point: bytes, application: str) -> str:
    """`sk-ecdsa-sha2-nistp256@openssh.com <base64 blob>`."""
    return SK_ECDSA.decode("ascii") + " " + base64.b64encode(sk_key_blob(point, application)).decode("ascii")


def allowed_signers_line(point: bytes, application: str) -> str:
    """The line the settings show for the operators (ADR-849 section 5); they replace the principal by hand."""
    return f'{PRINCIPAL_PLACEHOLDER} namespaces="{NS_PRD}" {sk_key_line(point, application)}'


def client_data_prefix(challenge: bytes, origin: str) -> bytes:
    """The start of a `clientDataJSON` that OpenSSH accepts: type, challenge (b64u) and origin, in this order."""
    return f'{{"type":"webauthn.get","challenge":"{b64u_encode(challenge)}","origin":"{origin}"'.encode()


def _mpint(value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return _string(b"\x00" + raw if raw[0] & 0x80 else raw)


def _scalar(raw: bytes) -> int:
    """A positive mpint below 2^256 (at most 32 bytes after an optional leading zero)."""
    if not raw or raw[0] & 0x80 or len(raw) > 33 or (len(raw) == 33 and raw[0] != 0):
        fail("header_invalid")
    return int.from_bytes(raw, "big")


def _check_assertion(flags: int, client_data: bytes, challenge: bytes, origin: str, code: str) -> None:
    """User presence and verification, no attested data or extensions, the clientDataJSON prefix and no crossOrigin."""
    if not flags & FLAG_UP or not flags & FLAG_UV or flags & (FLAG_AT | FLAG_ED):
        fail(code)
    if not origin.isascii() or '"' in origin:
        fail(code)
    if not client_data.startswith(client_data_prefix(challenge, origin)):
        fail(code)
    parsed: object = None
    try:
        parsed = json.loads(client_data)
    except (ValueError, RecursionError):
        parsed = None
    if not isinstance(parsed, dict) or parsed.get("crossOrigin") is True:
        fail(code)


def wrap_assertion(
    *,
    message: bytes,
    point: bytes,
    application: str,
    origin: str,
    authenticator_data: bytes,
    client_data_json: bytes,
    der_signature: bytes,
    namespace: str = NS_PRD,
) -> str:
    """The armored SSHSIG of one WebAuthn assertion over `signed_data(message, namespace)`, unchanged in every byte.

    A deploy approval is production only (ADR-849 Q5): `dfx-deploy-prd`, the default; a release approval is
    `dfx-release` (ADR-1684). Any other namespace is `header_invalid`.
    """
    if namespace not in PASSKEY_NAMESPACES:
        fail("header_invalid")
    key_blob = sk_key_blob(point, application)
    rp_id_hash = authenticator_data[:RP_ID_HASH_BYTES]
    if len(authenticator_data) != AUTH_DATA_BYTES or rp_id_hash != _sha256(application.encode("ascii")):
        fail("header_invalid")
    flags = authenticator_data[RP_ID_HASH_BYTES]
    _check_assertion(flags, client_data_json, signed_data(message, namespace), origin, "header_invalid")
    rs: tuple[int, int] | None
    try:
        rs = decode_dss_signature(der_signature)
    except ValueError:
        rs = None
    if rs is None or not all(1 <= value < P256_ORDER for value in rs):
        fail("header_invalid")
    inner = [
        _string(WEBAUTHN_SK),
        _string(_mpint(rs[0]) + _mpint(rs[1])),
        bytes([flags]),
        authenticator_data[RP_ID_HASH_BYTES + 1 : AUTH_DATA_BYTES],
        _string(origin.encode("ascii")),
        _string(client_data_json),
        _string(b""),
    ]
    head = [MAGIC, struct.pack(">I", VERSION), _string(key_blob), _string(namespace.encode("ascii")), _string(b"")]
    return armor(b"".join([*head, _string(b"sha512"), _string(b"".join(inner))]))


def parse_webauthn(signature: bytes) -> Webauthn:
    """The fields of a webauthn-sk inner signature; another type or trailing bytes are `header_invalid`."""
    sig_type, pos = _read(signature, 0)
    rs, pos = _read(signature, pos)
    if sig_type != WEBAUTHN_SK or pos + 5 > len(signature):
        fail("header_invalid")
    flags = signature[pos]
    counter = signature[pos + 1 : pos + 5]
    origin, pos = _read(signature, pos + 5)
    client_data, pos = _read(signature, pos)
    extensions, pos = _read(signature, pos)
    r_raw, rs_pos = _read(rs, 0)
    s_raw, rs_pos = _read(rs, rs_pos)
    if pos != len(signature) or rs_pos != len(rs):
        fail("header_invalid")
    return Webauthn(_scalar(r_raw), _scalar(s_raw), flags, counter, origin, client_data, extensions)


def verify_webauthn(
    blob: bytes, message: bytes, *, point: bytes, application: str, origin: str, namespace: str = NS_PRD
) -> None:
    """Verify a wrapped passkey approval over `message` as OpenSSH does, plus user verification and the origin.

    The signed bytes are `SHA-256(application) || flags || counter || SHA-256(clientDataJSON)` under the passkey's
    P-256 key; the gate reads the same fields (T2). The signature's namespace must be exactly `namespace`: by default
    `dfx-deploy-prd` (production only), or `dfx-release` for a release approval (ADR-1684); any other expected namespace
    is `signature_invalid`.
    """
    if namespace not in PASSKEY_NAMESPACES:
        fail("signature_invalid")
    sig = parse(blob)
    if sig.public_key != sk_key_blob(point, application) or sig.namespace != namespace or sig.hash_alg not in HASHES:
        fail("signature_invalid")
    inner = parse_webauthn(sig.signature)
    challenge = signed_data(message, namespace, sig.hash_alg)
    _check_assertion(inner.flags, inner.client_data, challenge, origin, "signature_invalid")
    if inner.origin != origin.encode("ascii") or inner.extensions:
        fail("signature_invalid")
    auth_data = _sha256(application.encode("ascii")) + bytes([inner.flags]) + inner.counter
    raw = inner.r.to_bytes(32, "big") + inner.s.to_bytes(32, "big")
    p256_verify_raw(point, raw, auth_data + _sha256(inner.client_data))
