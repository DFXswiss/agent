"""Session grants of the central model relay (ADR-538 section 3a; 04-crypto.md section 4.15c).

The central executor issues one grant per session and boot key: a token of 32 random bytes, sealed in the grant
document to the guest's boot key, so the runner that carries it cannot open it. The executor keeps only the token's
SHA-256 (`runner.relay_grant`) and finds the grant of a request by it.

- `document(...)` - the grant document (body JSON, 04-crypto.md section 1);
- `seal(boot_key, session_id, plaintext)` - the HPKE seal to the boot key under `info = P‖"relay-grant\0"‖session_id`;
- `issue(...) -> Issued` - a new grant: its ID, token, digest and the sealed document;
- `digest(token)` - the SHA-256 the executor keeps; `bearer(header)` - the token of an `Authorization` header;
- `store(conn, issued)`, `ended(conn, ...)`, `load(conn)` - the rows of `runner.relay_grant`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.ids import uuid7

P = b"agent.dfx.swiss/v1/"
INFO = P + b"relay-grant\0"
TOKEN_BYTES = 32
VERSION = 1
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
"""The b64u text of 32 bytes (the last character carries 4 bits and 2 zero bits)."""


def info(session_id: str) -> bytes:
    """The HPKE `info` of a grant of `session_id`."""
    return INFO + session_id.encode("ascii")


def time_text(moment: datetime) -> str:
    """A time of 04-crypto.md section 1."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def document(
    *,
    grant_id: str,
    session_id: str,
    device_id: str,
    executor: str,
    family: str,
    wire: str,
    relay: str,
    token: bytes,
    issued_at: datetime,
) -> bytes:
    """The grant document as body JSON (sorted keys, no whitespace)."""
    body = {
        "device_id": device_id,
        "executor": executor,
        "family": family,
        "grant_id": grant_id,
        "issued_at": time_text(issued_at),
        "relay": relay,
        "session_id": session_id,
        "token": b64u_encode(token),
        "v": VERSION,
        "wire": wire,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def seal(boot_key: str, session_id: str, plaintext: bytes, ephemeral: X25519PrivateKey | None = None) -> str:
    """The sealed grant as b64u (`ephemeral` only for the vectors)."""
    return b64u_encode(hpke.seal(b64u_decode(boot_key, 32), info(session_id), plaintext, ephemeral))


def digest(token: bytes) -> bytes:
    """What the executor keeps of a token."""
    return hashlib.sha256(token).digest()


def bearer(header: str | None) -> bytes | None:
    """The token of an `Authorization: Bearer <b64u>` header; None for any other form."""
    if header is None:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not TOKEN_RE.fullmatch(value):
        return None
    return base64.urlsafe_b64decode(value + "=")


@dataclass(frozen=True, repr=False)
class Issued:
    """A grant just issued; `token` only in memory, until the item is posted."""

    grant_id: str
    session_id: str
    boot_key: str
    token_digest: bytes
    sealed: str

    def __repr__(self) -> str:
        return f"Issued(grant_id={self.grant_id!r}, session_id={self.session_id!r})"

    def item(self) -> dict[str, Any]:
        """The item of `POST /v1/device/relay-grants`."""
        return {
            "session_id": self.session_id,
            "grant_id": self.grant_id,
            "boot_key": self.boot_key,
            "sealed": self.sealed,
        }


def issue(
    *,
    session_id: str,
    device_id: str,
    executor: str,
    boot_key: str,
    family: str,
    wire: str,
    relay: str,
    now: datetime,
    token: bytes | None = None,
    grant_id: str | None = None,
) -> Issued:
    """A new grant of `session_id` for `boot_key` (`token` and `grant_id` only for tests)."""
    drawn = secrets.token_bytes(TOKEN_BYTES) if token is None else token
    found_id = uuid7() if grant_id is None else grant_id
    plaintext = document(
        grant_id=found_id,
        session_id=session_id,
        device_id=device_id,
        executor=executor,
        family=family,
        wire=wire,
        relay=relay,
        token=drawn,
        issued_at=now,
    )
    return Issued(found_id, session_id, boot_key, digest(drawn), seal(boot_key, session_id, plaintext))


INSERT = (
    "INSERT INTO runner.relay_grant (grant_id, session_id, boot_key, token_digest, issued_at) "
    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (grant_id) DO NOTHING"
)
END = "UPDATE runner.relay_grant SET ended_at = %s WHERE grant_id = %s AND ended_at IS NULL"
LOAD = (
    "SELECT grant_id::text, session_id::text, boot_key, token_digest FROM runner.relay_grant "
    "WHERE ended_at IS NULL ORDER BY issued_at"
)


async def store(conn: Any, issued: Issued, now: datetime) -> None:
    """Keep the digest of an issued grant."""
    await conn.execute(INSERT, (issued.grant_id, issued.session_id, issued.boot_key, issued.token_digest, now))


async def end(conn: Any, grant_id: str, now: datetime) -> None:
    """End a grant: its token is refused from now on."""
    await conn.execute(END, (now, grant_id))


async def load(conn: Any) -> list[tuple[str, str, str, bytes]]:
    """Every grant that has not ended: `(grant_id, session_id, boot_key, token_digest)`."""
    cursor = await conn.execute(LOAD)
    return [(str(a), str(b), str(c), bytes(d)) for a, b, c, d in await cursor.fetchall()]
