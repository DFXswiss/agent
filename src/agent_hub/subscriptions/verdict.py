"""Whether a stored subscription record verifies, decided by the hub from the database (ADR-082 section 9.14).

Owner rule (2026-12-10): "Das Frontend zeigt an, was in der Datenbank steht. Punkt. Nichts anderes." The figures of
"My subscriptions" (`agent_hub.subscriptions.summary`) depend only on what the database holds: the hub decides which
records verify itself, from the stored record and the stored keys, and never from what a client could open. A record
a client cannot decrypt is a matter of its display only.

A record is `verified` when every check below passes, else `unverifiable`:

1. the stored header names the record's ID, its owner and the kind `claude_subscription`;
2. its author is a writer of the owner's records, with the signing key the database holds now: the owner (registered
   identity, `hub.user_identity`), an active own-identity agent of the owner whose certificate verifies under that
   identity (`agent_hub.agents.store.agent_author_key`, ADR-082 section 9.5) or a device eligible for the owner's `CK`
   (`agent_hub.credentials.eligibility.eligible_device_ids`, the `cred` reader rule W2 of the verified membership
   logs);
3. the stored signature verifies under that key (`agent_hub.crypto.credential.verify_credential`);
4. the record's epoch is an epoch of the owner's `CK` the hub holds (`hub.scope_epoch`, scope `cred`).

These are the checks a client makes before it opens the record (`openSubscription` of the web), as far as they need
no secret key; whether the client holds the key of the epoch is not asked: that is the client's display. One narrow
difference stays: a platform device that joined an organization by itself stays eligible at the hub
(`eligible_device_ids`, the projections) after that organization lost platform access, until its assignment ends,
while the web client already leaves it out by the verified platform log (`PlatformState.excluded`, ADR-471); its
records count here until then. The writers are looked up once per read (`verdicts`): the eligible devices of the
owner in one query, every other author once.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.store import agent_author_key
from agent_hub.credentials.eligibility import eligible_device_ids
from agent_hub.credentials.records import SUBSCRIPTION, Identity, identity_key, record_json
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
VERIFIED, UNVERIFIABLE = "verified", "unverifiable"


def _epochs(connection: Connection, owner: UUID) -> set[int]:
    """The epochs of the owner's `CK` the hub holds."""
    rows = connection.execute(
        "SELECT epoch FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", (owner,)
    ).fetchall()
    return {int(row[0]) for row in rows}


def _author_key(connection: Connection, owner: UUID, author: str, writers: Writers) -> bytes | None:
    """The signing key of a writer of the owner's records (module docstring, step 2), None for anyone else."""
    try:
        author_id = UUID(author)
    except ValueError:
        return None
    if author_id == owner:
        return identity_key(connection, owner)
    device = connection.execute("SELECT sig_pub FROM hub.device WHERE id = %s", (author_id,)).fetchone()
    if device is not None:
        return bytes(device[0]) if author_id in writers.eligible() else None
    try:
        return agent_author_key(connection, owner, author_id)
    except HubError:
        return None


@dataclass
class Writers:
    """The writers of one owner's records as one read looks them up (module docstring): every author once, the
    eligible devices in one query when the first device author comes."""

    connection: Connection
    owner: UUID
    keys: dict[str, bytes | None] = field(default_factory=dict)
    devices: set[UUID] | None = None

    def key(self, author: str) -> bytes | None:
        """The signing key of `author` when it is a writer of the owner's records, else None (`_author_key`)."""
        if author not in self.keys:
            self.keys[author] = _author_key(self.connection, self.owner, author, self)
        return self.keys[author]

    def eligible(self) -> set[UUID]:
        """The devices eligible for the owner's `CK`, read once."""
        if self.devices is None:
            self.devices = eligible_device_ids(self.connection, self.owner)
        return self.devices


def verdict(connection: Connection, identity: Identity, epochs: set[int], writers: Writers | None = None) -> str:
    """`verified` or `unverifiable` for one stored record of the owner (module docstring); `epochs`: `_epochs`;
    `writers`: the writers looked up in this read so far (a new lookup without)."""
    author = _author(identity)
    if author is None:
        return UNVERIFIABLE
    key = (writers or Writers(connection, identity.owner.id)).key(author)
    if key is None:
        return UNVERIFIABLE
    try:
        checked = credential_format.verify_credential(record_json(identity.header_text, identity.ct, identity.sig), key)
    except CryptoError:
        return UNVERIFIABLE
    return VERIFIED if checked.get("epoch") in epochs else UNVERIFIABLE


def _author(identity: Identity) -> str | None:
    """The author the stored header names, when the header names the record's ID, owner and kind (module docstring,
    step 1); else None."""
    try:
        header = json.loads(identity.header_text)
    except ValueError:
        return None
    if not isinstance(header, dict):
        return None
    named = (header.get("id"), header.get("owner"), header.get("kind"))
    if named != (str(identity.id), str(identity.owner.id), SUBSCRIPTION):
        return None
    author = header.get("author")
    return author if isinstance(author, str) else None


def verdicts(connection: Connection, owner: UUID, identities: list[Identity]) -> dict[UUID, str]:
    """The verdict of every given record of the owner, by record ID."""
    epochs = _epochs(connection, owner)
    writers = Writers(connection, owner)
    return {identity.id: verdict(connection, identity, epochs, writers) for identity in identities}
