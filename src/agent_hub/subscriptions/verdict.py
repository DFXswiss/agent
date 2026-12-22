"""Whether a stored subscription record verifies, decided by the hub from the database (ADR-082 section 9.14).

Owner rule (2026-12-10): "Das Frontend zeigt an, was in der Datenbank steht. Punkt. Nichts anderes." The figures of
"My subscriptions" (`agent_hub.subscriptions.summary`) depend only on what the database holds: the hub decides which
records verify itself, from the stored record and the stored keys, and never from what a client could open. A record
a client cannot decrypt is a matter of its display only.

A record is `verified` when every check below passes, else `unverifiable`:

1. the stored header names the record's ID, its owner and its stored kind, which is `claude_subscription` or - the
   second agent program's own login - `openai_subscription` (`KINDS`);
2. its author is a writer of the owner's records: the owner (its registered identity, `hub.user_identity`), or a
   reader of the owner's `CK` by the verified membership logs of the owner's organizations - the `cred` reader rule W2
   the clients apply (`agent_hub.log.wraps.cred_readers`): an active agent of the owner no log revokes (ADR-082
   section 9.5, ADR-432), or a device of a membership the owner entered by its own consent and that is anchored,
   assigned to a workgroup the owner has explicit access to, without the platform devices the verified platform log
   excludes (`PlatformState.excluded`, ADR-471) - with the signing key that log names for it. An owner without an
   organization has no such reader. A record an **organization** owns (`owner_kind = org`, ADR-1892) has no identity
   of its own as a writer: its writers are the readers of the organization's own `cred` scope by the organization's
   verified log, the same rule (`cred_readers` of that log, `agent_hub.wraps.rules.org_cred_readers` with `admins`) -
   its active admins, their agents that log does not revoke, and its active devices assigned to one of its workgroups
   without the excluded platform devices (KM-35 as amended by ADR-1892) - each with the signing key that log names for
   it. A member that is no admin, a former admin, a revoked agent, a device outside its workgroups and anybody of
   another organization is none. Like that rule and the stored wraps of admins (`store_wraps`), this does not read
   the switch `org_subscriptions`: the switch governs who creates and manages such records, not whether a stored one
   verifies;
3. the stored signature verifies under that key (`agent_hub.crypto.credential.verify_credential`);
4. the record's epoch is an epoch of the owner's `CK` the hub holds (`hub.scope_epoch`, scope `cred`; for an
   organization the epochs of its credential key).

These are the checks a client makes before it opens the record (`openSubscription` and `authorKey` of the web:
`activeAgentKey`, `deviceKeys` and `credReaders`), as far as they need no secret key; whether the client holds the key
of the epoch is not asked: that is the client's display. The writers are looked up once per read (`verdicts`): the
readers of the owner's `CK` once (the verified logs are cached by their head, so they are always the database's),
every other author once. The result of the signature check of step 3 is kept by a digest of the exact stored bytes
and the key (`_signed_epoch`); the key and the epochs are read at every verdict.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    ORG,
    SUBSCRIPTION,
    Identity,
    Owner,
    identity_key,
    identity_of,
    record_json,
)
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.errors import CryptoError
from agent_hub.log.platform import PlatformState
from agent_hub.log.wraps import cred_readers
from agent_hub.orgs.logs import member_orgs, org_row, verified_log

Connection = psycopg.Connection[Any]
VERIFIED, UNVERIFIABLE = "verified", "unverifiable"
KINDS = frozenset({SUBSCRIPTION, "openai_subscription"})
"""The subscription kinds this rule judges, each sealed under the owner's `CK` (`agent_hub.crypto.credential.KINDS`):
the first program's records and the second agent program's own login (`agent_hub.subscriptions.store.FAMILY_KINDS`,
`summary.program_rows`). A record is judged against its own stored kind."""
SIGNED_KEPT = 8192
"""The most signature checks kept (`_signed_epoch`): each by a 32-byte digest with the epoch the check found, never the
record's bytes - about 2 MB at most per hub process, whatever size the stored records have."""
_SIGNED: OrderedDict[bytes, Any] = OrderedDict()
_SIGNED_LOCK = threading.Lock()


def _identities(connection: Connection, records: list[UUID]) -> dict[UUID, Identity]:
    """The stored subscription records among `records`, by ID (`load_identity` of each, in one read)."""
    if not records:
        return {}
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE id = ANY(%s::uuid[]) AND kind = %s",
        (records, SUBSCRIPTION),
    ).fetchall()
    return {identity.id: identity for identity in map(identity_of, rows)}


def _epochs(connection: Connection, owner: UUID) -> set[int]:
    """The epochs of the owner's `CK` the hub holds."""
    return _epochs_of(connection, [owner]).get(owner, set())


def _epochs_of(connection: Connection, owners: list[UUID]) -> dict[UUID, set[int]]:
    """The epochs of the `CK` of every owner of `owners` the hub holds, in one read."""
    rows = connection.execute(
        "SELECT scope_id, epoch FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = ANY(%s::uuid[])", (owners,)
    ).fetchall()
    found: dict[UUID, set[int]] = {}
    for owner, epoch in rows:
        found.setdefault(owner, set()).add(int(epoch))
    return found


def _author_key(connection: Connection, owner: UUID, author: str, writers: Writers) -> bytes | None:
    """The signing key of a writer of the owner's records (module docstring, step 2), None for anyone else."""
    try:
        author_id = UUID(author)
    except ValueError:
        return None
    if author_id == owner and not writers.org:
        return identity_key(connection, owner)
    found = writers.readers().get(str(author_id))
    return None if found is None else b64u_decode(found)


@dataclass
class Writers:
    """The writers of one owner's records as one read looks them up (module docstring): every author once, the
    readers of the owner's `CK` once, when the first device author comes; `platform` the verified platform state;
    `org` the owner is an organization (ADR-1892)."""

    connection: Connection
    owner: UUID
    platform: PlatformState | None
    keys: dict[str, bytes | None] = field(default_factory=dict)
    found: dict[str, str] | None = None
    org: bool = False

    def key(self, author: str) -> bytes | None:
        """The signing key of `author` when it is a writer of the owner's records, else None (`_author_key`)."""
        if author not in self.keys:
            self.keys[author] = _author_key(self.connection, self.owner, author, self)
        return self.keys[author]

    def readers(self) -> dict[str, str]:
        """The readers of the owner's `CK` besides the owner by the verified logs of the owner's organizations - its
        active, not revoked agents and the devices of the reader rule - each with the signing key (b64u) the log names
        for it; for an organization the readers of its own `cred` scope by its own verified log (module docstring)."""
        if self.found is None:
            if self.org:
                found = org_row(self.connection, self.owner)
                orgs = [] if found is None else [found]
            else:
                orgs = member_orgs(self.connection, self.owner)
            states = [verified_log(self.connection, org, self.platform).state for org in orgs]
            platform = self.platform
            excluded: frozenset[str] = frozenset()
            if platform is not None:
                excluded = excluded.union(*(platform.excluded(state) for state in states))
            readers = cred_readers(states, str(self.owner), excluded) - {str(self.owner)}
            self.found = {}
            for state in states:
                for reader in readers:
                    principal = state.member(reader)
                    if principal is not None:
                        self.found.setdefault(reader, principal.sig)
        return self.found


def verdict(
    connection: Connection,
    identity: Identity,
    epochs: set[int],
    writers: Writers | None = None,
    platform: PlatformState | None = None,
) -> str:
    """`verified` or `unverifiable` for one stored record of the owner (module docstring); `epochs`: `_epochs`;
    `writers`: the writers looked up in this read so far (a new lookup with `platform` without)."""
    found = writers or Writers(connection, identity.owner.id, platform, org=identity.owner.kind == ORG)
    return judged(identity, epochs, found)[0]


def judged(identity: Identity, epochs: set[int], writers: Writers) -> tuple[str, bytes]:
    """`verdict` with the signing key of the author it checked the signature under (empty when the header names no
    writer of the owner's records): the stored verdict of the access decision binds it
    (`agent_hub.models.candidate_rows`, ADR-1963 section 3)."""
    author = _author(identity)
    key = None if author is None else writers.key(author)
    if key is None:
        return UNVERIFIABLE, b""
    epoch = _signed_epoch(identity.header_text, identity.ct, identity.sig, key)
    return (VERIFIED if epoch is not None and epoch in epochs else UNVERIFIABLE), key


def _signed_digest(header_text: str, ct: bytes, sig: bytes, key: bytes) -> bytes:
    """The SHA-256 over the stored header, ciphertext and signature and the key, each prefixed with its length, so no
    two different sets of parts give the same input (`_signed_epoch`)."""
    digest = hashlib.sha256()
    for part in (header_text.encode("utf-8"), ct, sig, key):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.digest()


def _signed_epoch(header_text: str, ct: bytes, sig: bytes, key: bytes) -> Any:
    """The epoch the header of a stored record names when its signature verifies under `key`, else None (step 3 of
    the module docstring). Kept by the digest of the exact stored bytes and the key (`_signed_digest`, the last
    `SIGNED_KEPT` checks): the check of the same bytes under the same key always gives the same answer, while the
    list, the figures and the hours of every page load ask it for every record again (owner rule 2026-12-12: the page
    loads within 100 ms). Which key is the author's and which epochs count are read from the database at every
    verdict, so a changed key or a removed epoch takes effect at once."""
    found = _signed_digest(header_text, ct, sig, key)
    with _SIGNED_LOCK:
        if found in _SIGNED:
            _SIGNED.move_to_end(found)
            return _SIGNED[found]
    try:
        epoch = credential_format.verify_credential(record_json(header_text, ct, sig), key).get("epoch")
    except CryptoError:
        epoch = None
    with _SIGNED_LOCK:
        _SIGNED[found] = epoch
        _SIGNED.move_to_end(found)
        while len(_SIGNED) > SIGNED_KEPT:
            _SIGNED.popitem(last=False)
    return epoch


def _author(identity: Identity) -> str | None:
    """The author the stored header names, when the header names the record's ID, owner and its own stored kind, one
    of `KINDS` (module docstring, step 1); else None."""
    try:
        header = json.loads(identity.header_text)
    except ValueError:
        return None
    if not isinstance(header, dict):
        return None
    named = (header.get("id"), header.get("owner"), header.get("kind"))
    if identity.kind not in KINDS or named != (str(identity.id), str(identity.owner.id), identity.kind):
        return None
    author = header.get("author")
    return author if isinstance(author, str) else None


def verdicts(
    connection: Connection, owner: UUID, identities: list[Identity], platform: PlatformState | None
) -> dict[UUID, str]:
    """The verdict of every given record of the owner, by record ID; `platform` the verified platform state."""
    return _verdicts(connection, owner, identities, platform, _epochs(connection, owner))


def _verdicts(
    connection: Connection, owner: UUID, identities: list[Identity], platform: PlatformState | None, epochs: set[int]
) -> dict[UUID, str]:
    """`verdicts` with the owner's epochs read already (`_epochs_of`)."""
    org = any(identity.owner == Owner(owner, ORG) for identity in identities)
    writers = Writers(connection, owner, platform, org=org)
    return {identity.id: verdict(connection, identity, epochs, writers) for identity in identities}


def of_records(
    connection: Connection, records: Iterable[tuple[UUID, UUID]], platform: PlatformState | None
) -> dict[UUID, str]:
    """The verdict of every given record `(ID, owner)` of any owners, by record ID: the one verdict the owner's "My
    subscriptions" shows, also for the rows of other owners' subscriptions (`summary.shared_rows`) and for the access
    plan that places sessions on them (`agent_hub.models.access`, ADR-818 section 3). A record the hub does not hold
    as the owner's subscription is `unverifiable`."""
    owners: dict[UUID, list[Identity]] = {}
    pairs = list(records)
    asked = [record for record, _owner in pairs]
    # every record in one read (owner rule 2026-12-12: the page loads within 100 ms, also with hundreds of them)
    stored = _identities(connection, asked)
    for record, owner in pairs:
        identity = stored.get(record)
        if identity is not None and identity.owner.id == owner:
            owners.setdefault(owner, []).append(identity)
    epochs = _epochs_of(connection, list(owners)) if owners else {}
    found: dict[UUID, str] = {}
    for owner, identities in owners.items():
        found.update(_verdicts(connection, owner, identities, platform, epochs.get(owner, set())))
    return {record: found.get(record, UNVERIFIABLE) for record in asked}
