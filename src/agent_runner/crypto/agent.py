"""Copied from src/agent_hub/crypto/agent.py.

Delegated agent access (11-agent-access.md section 3, ADR-056).

- `fingerprint(kem_pub, sig_pub)`: `b64u(SHA-256(P || "agent-key\\0" || kem_pub || sig_pub)[:16])`, carried in the
  fragment of the pairing link so that the browser can check the keys the hub returns.
- `pop_text`/`sign_pop`/`verify_pop`: the agent's proof of possession of its Ed25519 key,
  `P || "agent-pair\\0" || canonical({"kem", "pairing_id", "sig"})`.
- The handover secret `r` (32 random bytes, drawn by the confirming browser, given to the agent only over the
  loopback) yields the bundle key `k = HKDF(r, P || "agent-bundle-key\\0" || canonical({"agent", "user"}))` and the
  claim `HKDF(r, P || "agent-claim\\0" || canonical({"agent", "user"}))`; the hub stores only
  `claim_hash = SHA-256(P || "agent-claim-hash\\0" || claim)`.
- `seal_identity`/`open_identity`: the user's identity bundle plaintext (04-crypto.md section 4.1), first encrypted
  under `k` (`nonce || AES-GCM(k, plaintext, AAD = info)`), then sealed with HPKE to the agent's X25519 key,
  `info = P || "agent-bundle\\0" || canonical({"agent", "user"})`. Opening needs the agent's private key **and** `r`:
  a hub that swapped the agent's key, or that put its own key into a link, still lacks `r`; and a hub cannot make the
  agent accept an identity of its own choosing.
- `seal_label`/`open_label`: the label `{"host", "name"}` (body JSON) sealed with HPKE to the user's identity X25519
  key, `info = P || "agent-label\\0" || canonical({"agent", "user"})`.
- `check_message`: the personal message of a request for access (rule E-28, KOR-64): 1-500 characters under the
  character rules of the label; it travels where the request's other texts travel (the pairing link, the sealed
  invitation package) and is shown only as plain text.

Pairing from another computer (ADR-067, 11-agent-access.md sections 3 and 5.4):

- `agent_code`: the code the agent shows and the user types on the page,
  `crockford32(SHA-256(P || "agent-code\\0" || canonical({"fp", "mode": "remote", "nonce", "origin",
  "pairing_id"})))[:10]` with the hub's 16-byte nonce of the pairing (b64u in the input). It binds the confirmed
  pairing to the one the user's own agent shows; it is not a secret.
- `seal_handover`/`open_handover`: `r` and the platform root key `k` of the web build, sealed by the confirming
  browser to the agent's X25519 key, `info = P || "agent-handover\\0" || canonical({"agent", "user"})`, plaintext
  `canonical({"k", "r"})`; the hub only relays it.
- `return_code`: `crockford32(HKDF(r, P || "agent-return\\0" || canonical({"agent", "user"})))[:8]`, shown by the
  page after the confirmation and given by the user to the agent, which accepts the handover only when it matches:
  HPKE base mode lets anyone seal to the agent, and only the browser knows `r`.
- `parse_code`: the typed form of either code (lower case, spaces and dashes allowed, `I`/`L` read as `1`, `O` as
  `0`); `format_code` shows it in two groups (`XXXXX-XXXXX`, `XXXX-XXXX`).

An account of an agent alone (rule E-27, KOR-62, 11-agent-access.md sections 3 and 5.5): the agent tool creates the
user's identity itself, with no passkey, and proves possession with signatures instead of WebAuthn. The proof names
its method (`method`, today only `PROOF_METHODS` = `agent-signature-v1`):

- `account_text`: `P || "agent-account\0" || canonical({"agent", "agent_pub": {kem, sig}, "invite_id", "method",
  "pub": {kem, sig}, "user"})`, signed by the invitation key `sk_inv` (the holder of the code), the new identity and
  the new agent key (`sign_text`, `verify_text`); the hub checks all three before it creates the account.
- `recover_text`: `P || "agent-recover\0" || canonical({"agent", "agent_pub": {kem, sig}, "challenge", "method",
  "user"})` with the 32-byte challenge of `recovery/begin`, signed by the identity opened with the recovery code and
  by the new agent key; it binds the new main orchestrator to that recovery.

The agent's own identity (ADR-082 sections 1, 2 and 9.1): the agent is a sub-principal of its user.

- `cert_text`/`sign_cert`/`verify_cert`/`cert_version`: the delegation certificate, the user's Ed25519 signature
  over `P || "agent-cert\0" || canonical({"agent", "gen", "pub": {kem, sig}, "user", "v"})` with the generation
  `gen` >= 1 the hub counts per user. Every verifier checks it under the user's signing key from its verified log.
  `v` is 2 (`CERT_VERSION`, ADR-432) for every certificate issued now: in a membership log it is valid only in an
  entry that adds its agent `alongside`. `v: 1` (`CERT_VERSION_REPLACING`) is the form of ADR-082, still valid in
  both forms of the entry so that existing logs verify unchanged; the hub accepts no `v: 1` for a new pairing.
- `cert_access`: a certificate of `v: 3` (`CERT_VERSION_ACCESS`) also names the kind of access its user gave the agent,
  `canonical({"access", "agent", "gen", "pub", "user", "v": 3})` with `access` one of `ACCESS` (`full`: the agent may
  do everything its user may; `session`: an agent made from a session keeps the limits of a session). An older
  certificate names no kind (None): it stays valid and proves none.
- `chained_access`: an agent with full access confirms another agent of its user without the user's identity (ADR-5003):
  it signs `canonical({"access", "agent", "gen", "pub", "user", "v": 4, "via"})` (`CERT_VERSION_CHAINED`) with its own
  key, `via` being itself. The certificate counts only with its chain, `[{"cert", "gen", "id", "pub"}]` from the agent
  the user confirmed to `via`, and ends with any agent of it.
- `seal_user`/`open_user`: the agent's anchor, the user's **public** identity keys and the certificate sealed like the
  identity (`k` from `r`, AES-GCM inner with AAD = info, HPKE outer), `info = P || "agent-user\0" ||
  canonical({"agent", "user"})`, plaintext exactly `canonical({"cert", "kem", "sig"})` (`header_invalid` otherwise).

The main orchestrator on platform hardware (ADR-082 sections 6 and 9.8, 11-agent-access.md section 11):

- `orchestrator_key_text`: `P || "orchestrator-key\0" || canonical({"fp", "pairing_id", "session"})`, signed by the
  executing device (`device_sig`): the keys the session drew in its VM belong to that session on that device.
- `orchestrator_handover_text`: `P || "orchestrator-handover\0" || canonical({"ct", "pairing", "session"})`, signed by
  the task owner's identity over the sealed handover `ct` (b64u); the runner checks it under the owner's key from its
  verified log before it passes the handover into the VM.

An act an agent proves with its own key (ADR-4880):

- `act_text`: `P || "agent-act\\0" || canonical({"act", "agent", "challenge", "content", "expires", "person", "target",
  "v"})`, signed by an agent with full access where its person makes a gesture. `challenge` is the hub's, for one use;
  `content` is the SHA-256 of what the act does exactly.
- `fresh_text`/`sign_fresh`/`require_fresh`: the renewal, `P || "agent-fresh\\0" || canonical({"access": "full",
  "agent", "fresh_until", "gen", "issued_at", "sig", "user", "v"})`, signed by the user's identity: this agent, with
  this generation and this signing key, still has full access until `fresh_until`, at most `FRESH_SECONDS` after
  `issued_at`. The user's client signs it again without a question while the agent is active. Whoever checks an act
  without trusting the hub asks for it, because only the hub would tell it that the agent was revoked.

The hub uses only `verify_pop`, `verify_text`, `verify_cert`, `claim_hash` and the format checks; sealing and opening
belong to the browser and the agent tool (this module is the reference for the vectors).
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import aead, fields, hpke
from agent_runner.crypto.bundle import bundle_plaintext, parse_bundle_plaintext
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    body_json,
    canonical,
    format_time,
    parse_json,
    parse_time,
    require_bytes,
    require_int,
    require_keys,
)
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.kdf import hkdf
from agent_runner.crypto.keys import RAW_KEY_BYTES, Identity, ed25519_sign, ed25519_verify_b64u

LABEL_AGENT_KEY = b"agent-key\x00"
LABEL_AGENT_PAIR = b"agent-pair\x00"
LABEL_AGENT_BUNDLE = b"agent-bundle\x00"
LABEL_AGENT_BUNDLE_KEY = b"agent-bundle-key\x00"
LABEL_AGENT_LABEL = b"agent-label\x00"
LABEL_AGENT_CLAIM = b"agent-claim\x00"
LABEL_AGENT_CLAIM_HASH = b"agent-claim-hash\x00"
LABEL_AGENT_CODE = b"agent-code\x00"
LABEL_AGENT_HANDOVER = b"agent-handover\x00"
LABEL_AGENT_RETURN = b"agent-return\x00"
LABEL_AGENT_ACCOUNT = b"agent-account\x00"
LABEL_AGENT_RECOVER = b"agent-recover\x00"
LABEL_AGENT_CERT = b"agent-cert\x00"
LABEL_AGENT_USER = b"agent-user\x00"
LABEL_AGENT_ACT = b"agent-act\x00"
LABEL_AGENT_FRESH = b"agent-fresh\x00"
LABEL_ORCHESTRATOR_KEY = b"orchestrator-key\x00"
LABEL_ORCHESTRATOR_HANDOVER = b"orchestrator-handover\x00"
CERT_VERSION = 2
CERT_VERSION_REPLACING = 1
CERT_VERSIONS = (CERT_VERSION, CERT_VERSION_REPLACING)
"""The forms of the certificate that name no kind of access."""
CERT_VERSION_ACCESS = 3
CERT_VERSION_CHAINED = 4
"""The form an agent with full access signs for an agent it confirms itself (ADR-5003): it names the kind of access like
`CERT_VERSION_ACCESS` and, as `via`, the agent that signs it. It counts only behind the chain of certificates that leads
from `via` back to the user's own signature (`chained_access`), and no longer than every agent of that chain."""
MAX_CHAIN = 8
"""The most agents between the user and a new agent (`check_chain`): it bounds what an entry of a log carries."""
ACCESS_FULL = "full"
ACCESS_SESSION = "session"
ACCESS = (ACCESS_FULL, ACCESS_SESSION)
"""The kinds of access a certificate of `CERT_VERSION_ACCESS` names."""
MAX_GEN = 2**31 - 1
ACT_VERSION = 1
"""The version inside the statement of an act an agent proves with its own key (`act_text`, ADR-4880)."""
FRESH_VERSION = 1
"""The version inside the renewal of an agent's full access (`fresh_text`, ADR-4880)."""
FRESH_SECONDS = 24 * 3600
"""The longest time one renewal may hold, from `issued_at` to `fresh_until`."""
FRESH_SKEW_SECONDS = 120
"""How far `issued_at` may lie ahead of the verifier's clock (the window of every signed request)."""
_FRESH_KEYS = frozenset({"fresh_until", "issued_at", "sig"})
CONTENT_BYTES = 32
_ACT_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACT_TARGET = re.compile(r"[!-~]{1,256}")
SIGNATURE_BYTES = 64
_PUB_KEYS = frozenset({"kem", "sig"})
_CHAIN_KEYS = frozenset({"cert", "gen", "id", "pub"})
_USER_KEYS = frozenset({"cert", "kem", "sig"})
METHOD_AGENT_SIGNATURE = "agent-signature-v1"
PROOF_METHODS = (METHOD_AGENT_SIGNATURE,)
CHALLENGE_BYTES = 32
MODE_REMOTE = "remote"
NONCE_BYTES = 16
AGENT_CODE_LENGTH = 10
RETURN_CODE_LENGTH = 8
CROCKFORD32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_ALIASES = str.maketrans({"I": "1", "L": "1", "O": "0"})
_HANDOVER_KEYS = frozenset({"k", "r"})
FINGERPRINT_BYTES = 16
SECRET_BYTES = 32
LABEL_TEXT_MAX = 64
MESSAGE_TEXT_MAX = 500
_LABEL_KEYS = frozenset({"host", "name"})
# Unicode categories a label must not contain: controls, format characters (bidi overrides, zero-width), line and
# paragraph separators, surrogates, private use and unassigned code points.
_LABEL_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})


def fingerprint(kem_pub: bytes, sig_pub: bytes) -> str:
    """The 22-character fingerprint of an agent's public keys."""
    require_bytes(kem_pub, RAW_KEY_BYTES)
    require_bytes(sig_pub, RAW_KEY_BYTES)
    digest = hashlib.sha256(P + LABEL_AGENT_KEY + kem_pub + sig_pub).digest()
    return b64u_encode(digest[:FINGERPRINT_BYTES])


def pop_text(pairing_id: str, kem_pub: bytes, sig_pub: bytes) -> bytes:
    """The text of the proof of possession."""
    require_bytes(kem_pub, RAW_KEY_BYTES)
    require_bytes(sig_pub, RAW_KEY_BYTES)
    fields = {"kem": b64u_encode(kem_pub), "pairing_id": pairing_id, "sig": b64u_encode(sig_pub)}
    return P + LABEL_AGENT_PAIR + canonical(fields)


def sign_pop(agent: Identity, pairing_id: str) -> str:
    """The agent's b64u Ed25519 signature over `pop_text`."""
    return b64u_encode(ed25519_sign(agent.sig, pop_text(pairing_id, agent.kem_public(), agent.sig_public())))


def verify_pop(pairing_id: str, kem_pub: bytes, sig_pub: bytes, pop: object) -> None:
    """`signature_invalid` unless `pop` is the signature of `sig_pub` over `pop_text`."""
    ed25519_verify_b64u(sig_pub, pop, pop_text(pairing_id, kem_pub, sig_pub))


def _ids(agent_id: str, user_id: str) -> bytes:
    return canonical({"agent": agent_id, "user": user_id})


def identity_info(agent_id: str, user_id: str) -> bytes:
    """The HPKE `info` (and inner AAD) of the identity sealed to the agent."""
    return P + LABEL_AGENT_BUNDLE + _ids(agent_id, user_id)


def label_info(agent_id: str, user_id: str) -> bytes:
    """The HPKE `info` of the label sealed to the user."""
    return P + LABEL_AGENT_LABEL + _ids(agent_id, user_id)


def bundle_key(secret: bytes, agent_id: str, user_id: str) -> bytes:
    """`k = HKDF(r, P || "agent-bundle-key\\0" || canonical({"agent", "user"}))`."""
    require_bytes(secret, SECRET_BYTES)
    return hkdf(secret, P + LABEL_AGENT_BUNDLE_KEY + _ids(agent_id, user_id))


def claim(secret: bytes, agent_id: str, user_id: str) -> bytes:
    """The claim the agent sends: `HKDF(r, P || "agent-claim\\0" || canonical({"agent", "user"}))`."""
    require_bytes(secret, SECRET_BYTES)
    return hkdf(secret, P + LABEL_AGENT_CLAIM + _ids(agent_id, user_id))


def claim_hash(claim_raw: bytes) -> bytes:
    """`SHA-256(P || "agent-claim-hash\\0" || claim)` of a 32-byte claim (what the hub stores)."""
    require_bytes(claim_raw, SECRET_BYTES)
    return hashlib.sha256(P + LABEL_AGENT_CLAIM_HASH + claim_raw).digest()


def seal_identity(
    agent_kem_pub: bytes,
    secret: bytes,
    agent_id: str,
    user_id: str,
    identity: Identity,
    *,
    nonce: bytes | None = None,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """The user's identity under `k` and sealed to the agent (`nonce`, `ephemeral` only for test vectors)."""
    info = identity_info(agent_id, user_id)
    inner = aead.seal_blob(bundle_key(secret, agent_id, user_id), bundle_plaintext(identity), info, nonce)
    return b64u_encode(hpke.seal(agent_kem_pub, info, inner, ephemeral))


def open_identity(agent_kem: X25519PrivateKey, secret: bytes, agent_id: str, user_id: str, sealed: str) -> Identity:
    """The inverse of `seal_identity` (`hpke_short`, `decrypt_failed`, `header_invalid`)."""
    info = identity_info(agent_id, user_id)
    inner = hpke.open_(agent_kem, info, b64u_decode(sealed))
    return parse_bundle_plaintext(aead.open_blob(bundle_key(secret, agent_id, user_id), inner, info))


def _label_text_valid(text: object, maximum: int = LABEL_TEXT_MAX) -> bool:
    return (
        isinstance(text, str)
        and 1 <= len(text) <= maximum
        and text == text.strip()
        and not any(unicodedata.category(char) in _LABEL_REFUSED_CATEGORIES for char in text)
    )


def check_label(value: object) -> dict[str, str]:
    """Exactly `{"host", "name"}`, each 1-64 characters, no leading or trailing space, no control, format, separator,
    private-use or unassigned characters (`header_invalid`)."""
    label = require_keys(value, _LABEL_KEYS)
    if not all(_label_text_valid(label[key]) for key in _LABEL_KEYS):
        fail("header_invalid")
    return {"host": str(label["host"]), "name": str(label["name"])}


def check_message(value: object) -> str:
    """The personal message of a request: 1-500 characters under the label rules (`header_invalid`)."""
    if not _label_text_valid(value, MESSAGE_TEXT_MAX):
        fail("header_invalid")
    return str(value)


def seal_label(
    user_kem_pub: bytes,
    agent_id: str,
    user_id: str,
    label: object,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """The label sealed to the user's identity (`ephemeral` only for test vectors)."""
    info = label_info(agent_id, user_id)
    return b64u_encode(hpke.seal(user_kem_pub, info, body_json(check_label(label)), ephemeral))


def open_label(user_kem: X25519PrivateKey, agent_id: str, user_id: str, sealed: str) -> dict[str, str]:
    """The inverse of `seal_label`."""
    plaintext = hpke.open_(user_kem, label_info(agent_id, user_id), b64u_decode(sealed))
    label = check_label(parse_json(plaintext))
    if body_json(label) != plaintext:
        fail("header_invalid")
    return label


def crockford32(raw: bytes) -> str:
    """Crockford base32 of `raw` (big-endian bit string, 5 bits per character, the last one padded with zeros)."""
    bits = "".join(f"{byte:08b}" for byte in raw)
    return "".join(CROCKFORD32[int(bits[at : at + 5].ljust(5, "0"), 2)] for at in range(0, len(bits), 5))


def code_input(pairing_id: str, fp: str, nonce: bytes, origin: str) -> bytes:
    """The SHA-256 input of the agent code."""
    require_bytes(nonce, NONCE_BYTES)
    fields = {"fp": fp, "mode": MODE_REMOTE, "nonce": b64u_encode(nonce), "origin": origin, "pairing_id": pairing_id}
    return P + LABEL_AGENT_CODE + canonical(fields)


def agent_code(pairing_id: str, fp: str, nonce: bytes, origin: str) -> str:
    """The 10-character agent code of a remote pairing (the user types it on the page)."""
    return crockford32(hashlib.sha256(code_input(pairing_id, fp, nonce, origin)).digest())[:AGENT_CODE_LENGTH]


def return_info(agent_id: str, user_id: str) -> bytes:
    """The HKDF `info` of the return code."""
    return P + LABEL_AGENT_RETURN + _ids(agent_id, user_id)


def return_code(secret: bytes, agent_id: str, user_id: str) -> str:
    """The 8-character return code the page shows after the confirmation (the user gives it to the agent)."""
    require_bytes(secret, SECRET_BYTES)
    return crockford32(hkdf(secret, return_info(agent_id, user_id)))[:RETURN_CODE_LENGTH]


def parse_code(text: object, length: int) -> str:
    """The canonical code of a typed text: upper case, spaces and dashes removed, `I`/`L` → `1`, `O` → `0`; exactly
    `length` characters of the Crockford alphabet, else `header_invalid`."""
    if not isinstance(text, str):
        fail("header_invalid")
    code = text.upper().replace(" ", "").replace("-", "").translate(_CODE_ALIASES)
    if len(code) != length or any(char not in CROCKFORD32 for char in code):
        fail("header_invalid")
    return code


def format_code(code: str) -> str:
    """Two groups separated by a dash (`XXXXX-XXXXX`, `XXXX-XXXX`)."""
    half = len(code) // 2
    return f"{code[:half]}-{code[half:]}"


def return_code_matches(secret: bytes, agent_id: str, user_id: str, typed: object) -> bool:
    """Whether the code the user typed is the return code of `r` (constant-time comparison)."""
    try:
        code = parse_code(typed, RETURN_CODE_LENGTH)
    except CryptoError:
        return False
    return hmac.compare_digest(code.encode(), return_code(secret, agent_id, user_id).encode())


def handover_info(agent_id: str, user_id: str) -> bytes:
    """The HPKE `info` of the handover sealed to the agent."""
    return P + LABEL_AGENT_HANDOVER + _ids(agent_id, user_id)


def handover_plaintext(secret: bytes, root_key: str) -> bytes:
    """`canonical({"k", "r"})`: the plaintext of `handover_ct`."""
    require_bytes(secret, SECRET_BYTES)
    return canonical({"k": b64u_encode(b64u_decode(root_key, RAW_KEY_BYTES)), "r": b64u_encode(secret)})


def seal_handover(
    agent_kem_pub: bytes,
    agent_id: str,
    user_id: str,
    secret: bytes,
    root_key: str,
    *,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """`handover_ct`: `r` and the platform root key sealed to the agent (`ephemeral` only for test vectors)."""
    plaintext = handover_plaintext(secret, root_key)
    return b64u_encode(hpke.seal(agent_kem_pub, handover_info(agent_id, user_id), plaintext, ephemeral))


def open_handover(agent_kem: X25519PrivateKey, agent_id: str, user_id: str, sealed: str) -> tuple[bytes, str]:
    """The inverse of `seal_handover`: `(r, platform root key)`; the plaintext must be exactly canonical."""
    plaintext = hpke.open_(agent_kem, handover_info(agent_id, user_id), b64u_decode(sealed))
    value = require_keys(parse_json(plaintext), _HANDOVER_KEYS)
    secret = b64u_decode(value["r"], SECRET_BYTES)
    root_key = str(value["k"])
    if handover_plaintext(secret, root_key) != plaintext:
        fail("header_invalid")
    return secret, root_key


def new_agent() -> Identity:
    """Fresh agent key pairs (X25519 and Ed25519)."""
    return Identity(X25519PrivateKey.generate(), Ed25519PrivateKey.generate())


def _public(kem_pub: bytes, sig_pub: bytes) -> dict[str, str]:
    require_bytes(kem_pub, RAW_KEY_BYTES)
    require_bytes(sig_pub, RAW_KEY_BYTES)
    return {"kem": b64u_encode(kem_pub), "sig": b64u_encode(sig_pub)}


def check_method(method: object) -> str:
    """A proof method of `PROOF_METHODS` (`header_invalid` otherwise)."""
    if method not in PROOF_METHODS:
        fail("header_invalid")
    return str(method)


def account_text(
    *,
    agent_id: str,
    agent_kem: bytes,
    agent_sig: bytes,
    invite_id: str,
    method: str,
    user_id: str,
    user_kem: bytes,
    user_sig: bytes,
) -> bytes:
    """The text the invitation key, the new identity and the new agent key sign for an account of an agent alone."""
    fields = {
        "agent": agent_id,
        "agent_pub": _public(agent_kem, agent_sig),
        "invite_id": invite_id,
        "method": check_method(method),
        "pub": _public(user_kem, user_sig),
        "user": user_id,
    }
    return P + LABEL_AGENT_ACCOUNT + canonical(fields)


def recover_text(
    *, agent_id: str, agent_kem: bytes, agent_sig: bytes, challenge: bytes, method: str, user_id: str
) -> bytes:
    """The text the recovered identity and the new agent key sign to make the new agent the main orchestrator."""
    require_bytes(challenge, CHALLENGE_BYTES)
    fields = {
        "agent": agent_id,
        "agent_pub": _public(agent_kem, agent_sig),
        "challenge": b64u_encode(challenge),
        "method": check_method(method),
        "user": user_id,
    }
    return P + LABEL_AGENT_RECOVER + canonical(fields)


def sign_text(key: Ed25519PrivateKey, text: bytes) -> str:
    """The b64u Ed25519 signature of `key` over `text`."""
    return b64u_encode(ed25519_sign(key, text))


def verify_text(sig_pub: bytes, signature: object, text: bytes) -> None:
    """`signature_invalid` unless `signature` is the signature of `sig_pub` over `text`."""
    ed25519_verify_b64u(sig_pub, signature, text)


def public_keys(pub: object) -> dict[str, str]:
    """Exactly `{"kem", "sig"}`, each the b64u text of a 32-byte key (`header_invalid` otherwise)."""
    value = require_keys(pub, _PUB_KEYS)
    return _public(b64u_decode(value["kem"], RAW_KEY_BYTES), b64u_decode(value["sig"], RAW_KEY_BYTES))


def cert_text(  # noqa: PLR0917 - the fields of one certificate
    agent_id: str,
    pub: object,
    user_id: str,
    gen: object,
    version: int = CERT_VERSION,
    access: object = None,
    via: object = None,
) -> bytes:
    """The text of the delegation certificate of `version` (`header_invalid` for malformed IDs, keys or generation
    or an unknown version). `access` is the kind `CERT_VERSION_ACCESS` and `CERT_VERSION_CHAINED` name: required there,
    refused in every other version (`header_invalid`); so is `via`, the agent that signs `CERT_VERSION_CHAINED`."""
    if version in (CERT_VERSION_ACCESS, CERT_VERSION_CHAINED):
        if access not in ACCESS:
            fail("header_invalid")
    elif version not in CERT_VERSIONS or access is not None:
        fail("header_invalid")
    if (via is None) is (version == CERT_VERSION_CHAINED):
        fail("header_invalid")
    certified = {
        **({} if access is None else {"access": access}),
        "agent": fields.uuid(agent_id),
        "gen": require_int(gen, 1, MAX_GEN),
        "pub": public_keys(pub),
        "user": fields.uuid(user_id),
        "v": version,
        **({} if via is None else {"via": fields.uuid(via)}),
    }
    return P + LABEL_AGENT_CERT + canonical(certified)


def sign_cert(
    user_sig: Ed25519PrivateKey,
    agent_id: str,
    pub: object,
    user_id: str,
    gen: object,
    *,
    version: int = CERT_VERSION,
    access: object = None,
    via: object = None,
) -> str:
    """The user's b64u signature over `cert_text` (made by the user's client at the confirmation), or with `via` that of
    the agent that confirms (`CERT_VERSION_CHAINED`, `user_sig` its key)."""
    return b64u_encode(ed25519_sign(user_sig, cert_text(agent_id, pub, user_id, gen, version, access, via)))


def cert_access(
    user_sig_pub: bytes, cert: object, *, agent_id: str, pub: object, user_id: str, gen: object
) -> str | None:
    """The kind of access `cert` proves: one of `ACCESS` for the user's signature over that kind, None for the user's
    signature over an older form, which names none (`signature_invalid` for neither, `header_invalid` for malformed
    fields or a malformed signature). The kind is read from what the user signed, never from a statement beside it."""
    texts = [(access, cert_text(agent_id, pub, user_id, gen, CERT_VERSION_ACCESS, access)) for access in ACCESS]
    for access, text in texts:
        try:
            ed25519_verify_b64u(user_sig_pub, cert, text)
        except CryptoError:
            continue
        return access
    verify_cert(user_sig_pub, cert, agent_id=agent_id, pub=pub, user_id=user_id, gen=gen)
    return None


def check_chain(chain: object) -> list[dict[str, Any]]:
    """The chain of a certificate of `CERT_VERSION_CHAINED`: 1 to `MAX_CHAIN` agents `{cert, gen, id, pub}`, the one the
    user confirmed first, the one that signed the certificate last, each once (`header_invalid` otherwise)."""
    if not isinstance(chain, list) or not 1 <= len(chain) <= MAX_CHAIN:
        fail("header_invalid")
    for link in chain:
        require_keys(link, _CHAIN_KEYS)
        fields.uuid(link["id"])
        public_keys(link["pub"])
        require_int(link["gen"], 1, MAX_GEN)
        b64u_decode(link["cert"], 64)
    if len({link["id"] for link in chain}) != len(chain):
        fail("header_invalid")
    return cast(list[dict[str, Any]], chain)


def chained_access(  # noqa: PLR0917 - a certificate and what it is checked against
    user_sig_pub: bytes,
    cert: object,
    chain: object,
    *,
    agent_id: str,
    pub: object,
    user_id: str,
    gen: object,
    stated: bool = False,
) -> str | None:
    """`cert_access` of an agent another agent confirmed (`chain`, `check_chain`; None: the user signed `cert` itself).
    Every agent of the chain must hold full access: the first by the user's certificate of that kind - or, `stated`, by
    what the caller knows from the user's own `agent_access` beside an older certificate -, each further one by the
    signature of the one before it. `signature_invalid` for everything else, `header_invalid` for a malformed chain.

    The chain says who gave the access, not that they still may: the caller refuses an agent once one of its chain is
    revoked (`agent_hub.log.wraps.revoked_agents`, `agent_hub.agents.store.revoke`)."""
    named = {"user_id": user_id}
    if chain is None:
        return cert_access(user_sig_pub, cert, agent_id=agent_id, pub=pub, gen=gen, **named)
    links = check_chain(chain)
    if agent_id in {link["id"] for link in links}:
        fail("header_invalid")
    first = links[0]
    root = cert_access(user_sig_pub, first["cert"], agent_id=first["id"], pub=first["pub"], gen=first["gen"], **named)
    if root != ACCESS_FULL and not (root is None and stated):
        fail("signature_invalid")
    for before, link in itertools.pairwise(links):
        text = cert_text(link["id"], link["pub"], user_id, link["gen"], CERT_VERSION_CHAINED, ACCESS_FULL, before["id"])
        ed25519_verify_b64u(b64u_decode(before["pub"]["sig"], RAW_KEY_BYTES), link["cert"], text)
    last = links[-1]
    signer = b64u_decode(last["pub"]["sig"], RAW_KEY_BYTES)
    for access in ACCESS:
        text = cert_text(agent_id, pub, user_id, gen, CERT_VERSION_CHAINED, access, last["id"])
        try:
            ed25519_verify_b64u(signer, cert, text)
        except CryptoError:
            continue
        return access
    fail("signature_invalid")


def cert_version(
    user_sig_pub: bytes,
    cert: object,
    *,
    agent_id: str,
    pub: object,
    user_id: str,
    gen: object,
    versions: tuple[int, ...] = CERT_VERSIONS,
) -> int:
    """The first of `versions` under whose `cert_text` `cert` is the user's signature (`signature_invalid` for none,
    `header_invalid` for malformed fields or a malformed signature)."""
    texts = [(version, cert_text(agent_id, pub, user_id, gen, version)) for version in versions]
    code = "signature_invalid"
    for version, text in texts:
        try:
            ed25519_verify_b64u(user_sig_pub, cert, text)
        except CryptoError as error:
            code = error.code
            continue
        return version
    fail(code)


def verify_cert(
    user_sig_pub: bytes,
    cert: object,
    *,
    agent_id: str,
    pub: object,
    user_id: str,
    gen: object,
    versions: tuple[int, ...] = CERT_VERSIONS,
) -> None:
    """`signature_invalid` unless `cert` is the user's signature over `cert_text` of one of `versions` (by default
    every version: a certificate of either form names the same agent, keys and generation)."""
    cert_version(user_sig_pub, cert, agent_id=agent_id, pub=pub, user_id=user_id, gen=gen, versions=versions)


def user_info(agent_id: str, user_id: str) -> bytes:
    """The HPKE `info` (and inner AAD) of the user's anchor sealed to the agent."""
    return P + LABEL_AGENT_USER + _ids(agent_id, user_id)


def user_plaintext(user_pub: object, cert: object) -> bytes:
    """`canonical({"cert", "kem", "sig"})`: the plaintext of `user_ct`."""
    return canonical({"cert": b64u_encode(b64u_decode(cert, SIGNATURE_BYTES)), **public_keys(user_pub)})


def seal_user(
    agent_kem_pub: bytes,
    secret: bytes,
    agent_id: str,
    user_id: str,
    *,
    user_pub: object,
    cert: object,
    nonce: bytes | None = None,
    ephemeral: X25519PrivateKey | None = None,
) -> str:
    """`user_ct`: the user's public keys and the certificate under `k` and sealed to the agent (`nonce`, `ephemeral`
    only for test vectors)."""
    info = user_info(agent_id, user_id)
    inner = aead.seal_blob(bundle_key(secret, agent_id, user_id), user_plaintext(user_pub, cert), info, nonce)
    return b64u_encode(hpke.seal(agent_kem_pub, info, inner, ephemeral))


def open_user(agent_kem: X25519PrivateKey, secret: bytes, agent_id: str, user_id: str, sealed: str) -> dict[str, str]:
    """The inverse of `seal_user`: `{"cert", "kem", "sig"}` (`hpke_short`, `decrypt_failed`, `header_invalid`)."""
    info = user_info(agent_id, user_id)
    inner = hpke.open_(agent_kem, info, b64u_decode(sealed))
    plaintext = aead.open_blob(bundle_key(secret, agent_id, user_id), inner, info)
    value = require_keys(parse_json(plaintext), _USER_KEYS)
    if user_plaintext({"kem": value["kem"], "sig": value["sig"]}, value["cert"]) != plaintext:
        fail("header_invalid")
    return {"cert": str(value["cert"]), "kem": str(value["kem"]), "sig": str(value["sig"])}


def orchestrator_key_text(fp: object, pairing_id: object, session_id: object) -> bytes:
    """The text the executing device signs over the fingerprint of the keys an orchestrator session drew
    (`header_invalid` for a malformed fingerprint or ID)."""
    signed = {
        "fp": b64u_encode(b64u_decode(fp, FINGERPRINT_BYTES)),
        "pairing_id": fields.uuid(pairing_id),
        "session": fields.uuid(session_id),
    }
    return P + LABEL_ORCHESTRATOR_KEY + canonical(signed)


def orchestrator_handover_text(ct: object, pairing_id: object, session_id: object) -> bytes:
    """The text the task owner signs over the handover sealed to an orchestrator session (`header_invalid` for a
    malformed ciphertext or ID)."""
    signed = {
        "ct": b64u_encode(b64u_decode(ct)),
        "pairing": fields.uuid(pairing_id),
        "session": fields.uuid(session_id),
    }
    return P + LABEL_ORCHESTRATOR_HANDOVER + canonical(signed)


def act_text(
    *, act: object, agent_id: object, challenge: bytes, content: bytes, expires: object, person: object, target: object
) -> bytes:
    """The statement an agent with full access signs with its own key where a person makes a gesture (ADR-4880): the
    act, its target, the SHA-256 of what it does exactly, the person, the agent, the hub's challenge and its end
    (`header_invalid` for a malformed field)."""
    if not isinstance(act, str) or _ACT_NAME.fullmatch(act) is None:
        fail("header_invalid")
    if not isinstance(target, str) or _ACT_TARGET.fullmatch(target) is None:
        fail("header_invalid")
    signed = {
        "act": act,
        "agent": fields.uuid(agent_id),
        "challenge": b64u_encode(require_bytes(challenge, CHALLENGE_BYTES)),
        "content": b64u_encode(require_bytes(content, CONTENT_BYTES)),
        "expires": fields.time(expires),
        "person": fields.uuid(person),
        "target": target,
        "v": ACT_VERSION,
    }
    return P + LABEL_AGENT_ACT + canonical(signed)


def fresh_text(
    *, agent_id: object, agent_sig: bytes, fresh_until: object, gen: object, issued_at: object, user_id: object
) -> bytes:
    """The renewal the user's identity signs for its agent with full access (ADR-4880; `header_invalid` for a malformed
    field). It names the signing key, so it holds for no other key of the same agent."""
    signed = {
        "access": ACCESS_FULL,
        "agent": fields.uuid(agent_id),
        "fresh_until": fields.time(fresh_until),
        "gen": require_int(gen, 1, MAX_GEN),
        "issued_at": fields.time(issued_at),
        "sig": b64u_encode(require_bytes(agent_sig, RAW_KEY_BYTES)),
        "user": fields.uuid(user_id),
        "v": FRESH_VERSION,
    }
    return P + LABEL_AGENT_FRESH + canonical(signed)


def sign_fresh(
    user_sig: Ed25519PrivateKey, *, agent_id: str, agent_sig: bytes, gen: int, issued_at: datetime, user_id: str
) -> dict[str, str]:
    """A renewal from `issued_at` for the longest time: `{"fresh_until", "issued_at", "sig"}` (made by the user's
    client)."""
    times = {
        "fresh_until": format_time(issued_at + timedelta(seconds=FRESH_SECONDS)),
        "issued_at": format_time(issued_at),
    }
    text = fresh_text(agent_id=agent_id, agent_sig=agent_sig, gen=gen, user_id=user_id, **times)
    return {**times, "sig": sign_text(user_sig, text)}


def require_fresh(
    user_sig_pub: bytes,
    renewal: object,
    *,
    agent_id: object,
    agent_sig: bytes,
    gen: object,
    now: datetime,
    user_id: object,
) -> datetime:
    """The end of `renewal`, when the user's identity (`user_sig_pub`) still gives this agent full access at `now`, the
    verifier's own clock. None of the fields beside the renewal may come from the hub's word alone: the keys are those
    of the verifier's log or pin. `access_not_fresh` for no renewal, one that ended, one that holds longer than
    `FRESH_SECONDS` or one from the future; `signature_invalid` for one of another identity, for another agent or
    altered; `header_invalid` for a malformed one."""
    if renewal is None:
        fail("access_not_fresh")
    value = require_keys(renewal, _FRESH_KEYS)
    text = fresh_text(
        agent_id=agent_id,
        agent_sig=agent_sig,
        fresh_until=value["fresh_until"],
        gen=gen,
        issued_at=value["issued_at"],
        user_id=user_id,
    )
    ed25519_verify_b64u(user_sig_pub, value["sig"], text)
    issued, until = parse_time(value["issued_at"]), parse_time(value["fresh_until"])
    if issued > now + timedelta(seconds=FRESH_SKEW_SECONDS) or until - issued > timedelta(seconds=FRESH_SECONDS):
        fail("access_not_fresh")
    if until <= now:
        fail("access_not_fresh")
    return until
