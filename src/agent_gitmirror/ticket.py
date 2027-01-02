"""The tickets of the Git mirror: what the hub signs and the mirror verifies.

A ticket is `<payload>.<signature>`, each part base64url without padding, at most `LENGTH` characters in all, sent as
`Authorization: Bearer <ticket>`.

- **Payload**: compact JSON (`json.dumps(payload, sort_keys=True, separators=(",", ":"))`, ASCII), encoded as UTF-8.
  A read has exactly the keys `v` (1), `use` (`git.fetch`), `repo` (`owner/name` in lower case), `device` and `op`
  (lower-case UUIDs) and `exp` (Unix seconds, an integer). The hub's signal that a repository changed has exactly
  `v` (1), `use` (`git.sync`), `repo` and `exp`. A ticket for the git data of one session (`session.write` or
  `session.read`, ADR-5951) has the keys of a read and `org`, `wg`, `task` and `session` (lower-case UUIDs).
- **Signature**: Ed25519 (64 bytes) with the hub's signing key over `LABEL`, a zero byte and the bytes of the JSON (the
  decoded first segment, not its base64url text). It is verified before anything of the payload is read.
- **Life**: `exp` lies at most `LIFE_SECONDS` ahead and not in the past; both ends allow `SKEW_SECONDS` of difference
  between the clocks of the hub and the mirror.

`verify` accepts one text per payload only: another order of keys, blanks, a key twice or padding is
`ticket_invalid`. It answers in this order: `ticket_invalid` (form, signature, content, a longer life than allowed),
`ticket_expired`, `ticket_repo` (a valid ticket of another use or another repository).
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

LABEL = b"agent-git-mirror-ticket-v1"
LENGTH = 2048
LIFE_SECONDS = 15 * 60
SKEW_SECONDS = 30
FETCH = "git.fetch"
SYNC = "git.sync"
SESSION_WRITE = "session.write"
SESSION_READ = "session.read"
SESSION_KEYS = frozenset({"v", "use", "repo", "org", "wg", "task", "session", "device", "op", "exp"})
KEYS = {
    FETCH: frozenset({"v", "use", "repo", "device", "op", "exp"}),
    SYNC: frozenset({"v", "use", "repo", "exp"}),
    SESSION_WRITE: SESSION_KEYS,
    SESSION_READ: SESSION_KEYS,
}
PLAIN = frozenset({"v", "use", "repo", "exp"})
"""The keys of a payload that are no UUID."""
TICKET_RE = re.compile(r"([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REPO_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")

Signer = Callable[[bytes], str]


class TicketError(Exception):
    """The ticket is refused; `code` is `ticket_invalid`, `ticket_expired` or `ticket_repo`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def sign(key: bytes | Signer, payload: Mapping[str, Any]) -> str:
    """The ticket of `payload`; `key` is the raw private key (32 bytes) or a function that signs the bytes it gets and
    returns the signature as base64url without padding, like the hub's signer."""
    raw = _canonical(payload)
    message = _message(raw)
    signature = (
        _encoded(Ed25519PrivateKey.from_private_bytes(key).sign(message)) if isinstance(key, bytes) else key(message)
    )
    return f"{_encoded(raw)}.{signature}"


def verify(key: bytes, text: str, *, use: str, repo: str | None, now: float) -> dict[str, Any]:
    """The payload of the ticket `text`, valid for `use` and `repo` at the time `now` (module docstring), or
    `TicketError`. `key` is the hub's raw public key. Without `repo` the caller compares the repository itself."""
    match = TICKET_RE.fullmatch(text)
    if match is None or len(text) > LENGTH:
        raise TicketError("ticket_invalid")
    segment, signature = match.groups()
    try:
        raw = _decoded(segment)
        Ed25519PublicKey.from_public_bytes(key).verify(_decoded(signature), _message(raw))
        payload = json.loads(raw)
        canonical = _canonical(payload) == raw
    except (InvalidSignature, ValueError, RecursionError):
        raise TicketError("ticket_invalid") from None
    if not canonical or not _well_formed(payload) or payload["exp"] > now + LIFE_SECONDS + SKEW_SECONDS:
        raise TicketError("ticket_invalid")
    if payload["exp"] < now - SKEW_SECONDS:
        raise TicketError("ticket_expired")
    if payload["use"] != use or (repo is not None and payload["repo"] != repo):
        raise TicketError("ticket_repo")
    return dict(payload)


def _message(raw: bytes) -> bytes:
    """The bytes the hub signs for the payload `raw`."""
    return LABEL + b"\x00" + raw


def _canonical(payload: object) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _well_formed(payload: object) -> bool:
    """Whether `payload` has exactly the keys of its use, each of its type and form."""
    if not isinstance(payload, dict) or not isinstance(payload.get("use"), str):
        return False
    if payload.keys() != KEYS.get(payload["use"], frozenset()):
        return False
    uuids = [value for name, value in payload.items() if name not in PLAIN]
    if not all(isinstance(text, str) for text in [payload["repo"], *uuids]):
        return False
    return (
        type(payload["v"]) is int
        and payload["v"] == 1
        and type(payload["exp"]) is int
        and REPO_RE.fullmatch(payload["repo"]) is not None
        and all(UUID_RE.fullmatch(value) for value in uuids)
    )


def _encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decoded(segment: str) -> bytes:
    """The bytes of `segment`; `ValueError` for a text that is not the one encoding of its bytes."""
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if _encoded(raw) != segment:
        raise ValueError("not canonical")
    return raw
