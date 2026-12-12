"""The sealed parts of a monitor and the hit digests (ADR-940 sections 2 and 5; 04-crypto.md section 4.11c).

The hub stores a monitor's check versions, the results and the states of its runs and never opens them (rule §5
Punkt 2). The device that executes the operation or the run seals them under the task's workgroup key, the newest
epoch it holds, and opens them with the key of the epoch they name:

- key `k = HKDF(WK_e, info = P || "monitor")`;
- sealed bytes `MAGIC || epoch (4 bytes, big endian) || nonce (12) || AES-256-GCM(k, canonical JSON, aad)` with
  `aad = P || "monitor\\0" || kind || "\\0" || wg_id || "\\0" || task_id || "\\0" || epoch || "\\0" || ref`: `kind`
  `check` (`ref` empty: the version is the hub's number), `result` or `state` (`ref` the run ID). So a sealed part opens
  only for its kind, workgroup, task and run.
- the check's plaintext `{"interpreter", "salt", "script"}` (salt and script b64u), the result's `{"hits", "note"}`
  (the hits as the check wrote them), the state's `{"state"}`.

The **key salt** (32 random bytes) is drawn with the first version of a check and carried into every later one; it
lives only in the sealed check. `digest(salt, key)` and `fingerprint(salt, key, severity, text)` are the HMACs of §5
(b64u), the same as the guest's (`agent_guest.monitor`): the hub decides on them and cannot test a guessed key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import struct
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts.checkpoint import current_key
from agent_runner.crypto import aead
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import hkdf
from agent_runner.orgs.keys import load_scope_key

MAGIC = b"mon1"
INFO = P + b"monitor"
LABEL = P + b"monitor\x00"
KINDS = frozenset({"check", "result", "state"})
SALT_BYTES = 32
INTERPRETERS = ("python3", "node", "bash")
_HEAD = len(MAGIC) + 4


class SealError(Exception):
    """A part that cannot be sealed or opened: no workgroup key of the epoch here, or bytes that do not open."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def key_of(workgroup_key: bytes) -> bytes:
    """`k = HKDF(WK_e, info = P || "monitor")`."""
    return hkdf(workgroup_key, INFO)


def _aad(kind: str, wg_id: str, task_id: str, epoch: int, ref: str) -> bytes:
    if kind not in KINDS:
        raise SealError("kind_invalid")
    return LABEL + b"\x00".join(part.encode("ascii") for part in (kind, wg_id, task_id, str(epoch), ref))


def canonical(value: Any) -> bytes:
    """Sorted keys, no whitespace, UTF-8 (the plaintext of a sealed part)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def seal(workgroup_key: bytes, epoch: int, value: Any, *, kind: str, wg_id: str, task_id: str, ref: str = "") -> bytes:
    """The sealed bytes of `value` (module docstring)."""
    aad = _aad(kind, wg_id, task_id, epoch, ref)
    return MAGIC + struct.pack(">I", epoch) + aead.seal_blob(key_of(workgroup_key), canonical(value), aad)


def epoch_of(sealed: bytes) -> int:
    """The epoch a sealed part names (`SealError` `sealed_invalid` for bytes of no such part)."""
    if len(sealed) < _HEAD or sealed[: len(MAGIC)] != MAGIC:
        raise SealError("sealed_invalid")
    return int(struct.unpack(">I", sealed[len(MAGIC) : _HEAD])[0])


def open_(workgroup_key: bytes, sealed: bytes, *, kind: str, wg_id: str, task_id: str, ref: str = "") -> Any:
    """The value of a sealed part under the key of its epoch (`SealError` `sealed_invalid` when it does not open)."""
    epoch = epoch_of(sealed)
    aad = _aad(kind, wg_id, task_id, epoch, ref)
    plain: bytes | None
    try:
        plain = aead.open_blob(key_of(workgroup_key), sealed[_HEAD:], aad)
    except CryptoError:
        plain = None
    if plain is None:
        raise SealError("sealed_invalid")
    # the plaintext is the device's own canonical JSON: it parses, the tag proved it unchanged
    return json.loads(plain.decode("utf-8"))


async def sealing_key(conn: AsyncConnection[Any], storage_key: bytes, wg_id: str) -> tuple[int, bytes]:
    """The newest epoch of the workgroup's key this device holds, with the key (`SealError` `key_missing`)."""
    found = await current_key(conn, storage_key, wg_id)
    if found is None:
        raise SealError("key_missing")
    return found


async def opening_key(conn: AsyncConnection[Any], storage_key: bytes, wg_id: str, sealed: bytes) -> bytes:
    """The workgroup key of the epoch `sealed` names (`SealError` `key_missing` when the device holds none)."""
    key = await load_scope_key(conn, storage_key, "wg", wg_id, epoch_of(sealed))
    if key is None:
        raise SealError("key_missing")
    return key


def digest(salt: bytes, key: str) -> str:
    """`b64u(HMAC-SHA-256(salt, "monitor-key\\0" || key))`."""
    return b64u_encode(hmac.new(salt, b"monitor-key\x00" + key.encode("utf-8"), hashlib.sha256).digest())


def fingerprint(salt: bytes, key: str, severity: str, text: str) -> str:
    """`b64u(HMAC-SHA-256(salt, "monitor-hit\\0" || key || "\\0" || severity || "\\0" || text))`."""
    message = b"monitor-hit\x00" + b"\x00".join(part.encode("utf-8") for part in (key, severity, text))
    return b64u_encode(hmac.new(salt, message, hashlib.sha256).digest())


def check_plain(interpreter: str, salt: bytes, script: bytes) -> dict[str, str]:
    """The plaintext of a check version."""
    return {"interpreter": interpreter, "salt": b64u_encode(salt), "script": b64u_encode(script)}


def check_parts(value: Any) -> tuple[str, bytes, bytes]:
    """`(interpreter, salt, script)` of an opened check (`SealError` `sealed_invalid` for any other shape)."""
    if not isinstance(value, dict) or set(value) != {"interpreter", "salt", "script"}:
        raise SealError("sealed_invalid")
    interpreter = value["interpreter"]
    parts: tuple[bytes, bytes] | None
    try:
        parts = b64u_decode(value["salt"], SALT_BYTES), b64u_decode(value["script"])
    except CryptoError:
        parts = None
    if parts is None or interpreter not in INTERPRETERS:
        raise SealError("sealed_invalid")
    return str(interpreter), parts[0], parts[1]
