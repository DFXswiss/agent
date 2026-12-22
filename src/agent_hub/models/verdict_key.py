"""The key of the stored record verdicts of the access decision (ADR-1963 section 4).

The MAC of a stored verdict (`agent_hub.models.candidate_rows`) is HMAC-SHA256 under a key derived from the hub's
signing seed `AGENT_HUB_SIGNING_KEY` with HKDF-SHA256 and the label `agent.dfx.swiss/v1/access-verdict-mac` (`LABEL`).
The seed is a secret only the hub process holds (a hub environment secret, never in the database, an export, a backup
or the repository), so a database writer without it cannot make a MAC. The derived key is computed once per process
and seed (`derive`) and lives in its memory only; the label separates it from every signature the seed makes. Each
stored verdict names the key ID it was made under, `AGENT_HUB_HUB_KEY_ID`, which is rotated with the seed: after a
rotation no stored MAC verifies and the rows are built again (`candidate_rows`).

This module imports nothing of the hub but the key derivation, so `agent_hub.scheduler.settings` can derive the key
when it binds the configuration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from agent_hub.crypto.encoding import P
from agent_hub.crypto.kdf import hkdf

LABEL = P + b"access-verdict-mac"
"""The HKDF info of the key: `agent.dfx.swiss/v1/access-verdict-mac` (ADR-1963 section 4)."""


@dataclass(frozen=True)
class VerdictKey:
    """The MAC key of the stored verdicts and the hub key ID it belongs to."""

    secret: bytes = field(repr=False)
    key_id: str


@lru_cache(maxsize=4)
def derive(seed_hex: str, key_id: str) -> VerdictKey:
    """The key of the seed `seed_hex` (the 64 hex characters of `AGENT_HUB_SIGNING_KEY`) under `key_id`, derived once
    per process and seed (module docstring)."""
    return VerdictKey(hkdf(bytes.fromhex(seed_hex), LABEL), key_id)
