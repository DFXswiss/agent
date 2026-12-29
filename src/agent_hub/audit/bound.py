"""The upper bound of a search of a member's many workgroups (`agent_hub.audit.walk`, "Many workgroups").

The search takes several pages, each with a snapshot of its own. A row written meanwhile would be found or not by
whether its workgroup is searched already, and the list would show a row and leave out an older one. So every page of a
search reads down from the same place, the newest row of the whole audit when the search began.

Only a `seq` draws that line. The rows are chained in the order of their `seq` under one lock, so whoever sees a row
sees every one below it. A time does not: a row that waited for its place (`agent_hub.audit.readwait`) comes later with
its old `at`.

That row may be one the reader may not read, so its `seq` is no part of an answer. The cursor holds it sealed with
AES-256-GCM under a key derived from the hub's signing seed `AGENT_HUB_SIGNING_KEY` with HKDF-SHA256 and the label
`agent.dfx.swiss/v1/audit-list-bound` (`LABEL`), as `agent_hub.models.verdict_key` derives its own: every process of the
hub has it, nobody else. The random nonce makes two bounds of the same place differ, so a cursor does not even tell
whether anybody wrote between two searches. It is bound to the organization and the member, not to what the member may
read: a list whose reader got or lost a right meanwhile keeps it. One that does not open (`opened`) begins the search
anew, also after the seed was rotated."""

from __future__ import annotations

from functools import lru_cache
from uuid import UUID

from agent_hub.crypto import aead
from agent_hub.crypto.encoding import P
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.kdf import hkdf

LABEL = P + b"audit-list-bound"
_PLACE = 8
"""The bytes of a `seq`, a bigint, so every bound is equally long."""
SEALED = aead.NONCE_BYTES + _PLACE + aead.TAG_BYTES
"""The bytes of a sealed bound."""


@lru_cache(maxsize=4)
def derive(seed_hex: str) -> bytes:
    """The key of the seed `seed_hex` (`HubConfig.signing_key`), derived once per process."""
    return hkdf(bytes.fromhex(seed_hex), LABEL)


def sealed(key: bytes, org: UUID, member: UUID, seq: int) -> bytes:
    """The place `seq` as only the hub reads it, for a cursor of this member's list of the organization."""
    return aead.seal_blob(key, seq.to_bytes(_PLACE), org.bytes + member.bytes)


def opened(key: bytes, org: UUID, member: UUID, blob: bytes) -> int | None:
    """The place of `sealed`, None for anything it did not write for this member and organization."""
    try:
        return int.from_bytes(aead.open_blob(key, blob, org.bytes + member.bytes))
    except CryptoError:
        return None
