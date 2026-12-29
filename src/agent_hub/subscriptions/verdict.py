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
3. the stored signature verifies under that key (`verify_stored`: the checks of
   `agent_hub.crypto.credential.verify_credential` on the stored raw bytes, with the same answers);
4. the record's epoch is an epoch of the owner's `CK` the hub holds (`hub.scope_epoch`, scope `cred`; for an
   organization the epochs of its credential key).

These are the checks a client makes before it opens the record (`openSubscription` and `authorKey` of the web:
`activeAgentKey`, `deviceKeys` and `credReaders`), as far as they need no secret key; whether the client holds the key
of the epoch is not asked: that is the client's display. The writers are looked up once per read (`verdicts`): the
readers of the owner's `CK` once (the verified logs are cached by their head, so they are always the database's),
every other author once. The result of the signature check of step 3 is kept by a digest of the exact stored bytes
and the key (`_signed_epoch`); the key and the epochs are read at every verdict.

`of_records` does not read those bytes again for a record whose check is kept (ADR-2721 point 11): it reads the
digest the database keeps of them in the record's row (`record_digest`, computed by the trigger of migration
`20261222135549_credential_digest` at every write whatever the writer sends, ADR-1963 section 3) and finds by it what
this process read itself from the same bytes - the author the header names (`_NAMED`) and the check (`_SIGNED`). A
record without both is read and judged whole.

The signature checks leave the request path where they can (ADR-1191, pull request #1942: 1,000 checks took about
40 ms of an access decision right after a restart): every write of a subscription record keeps the check it made itself
of the record it stores (`keep`, called by `agent_hub.credentials.records.verified_record`), and the job
`subscriptions.warm_signatures` makes the check of every stored record of both `KINDS` before the hub serves its first
request and every hour after (`warm`; a failure never stops the start, and a failure of one owner leaves the others to
it). A verdict that meets bytes not checked yet - a changed key, a record beyond `SIGNED_KEPT`, one a failed pass left
out - checks them itself, as before: no check is ever skipped, and no record counts as verified without one.

One reader never checks in its request: the organization's list (`GET /v1/orgs/{org}/subscriptions`), whose records can
be 401 with both agent programs full (ADR-1882, "Built: a limit per program" point 7). It asks with `check` off and gets
the third answer `unchecked` for a record without a kept check: neither verified nor refused, and never counted as
verified. The list names these records, and the hub makes their checks right after the answer (`check`, called by
`agent_hub.subscriptions.checks`), so the next read finds them kept. Nobody else asks with `check` off, so no decision
ever meets `unchecked`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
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
)
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import signed
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.errors import CryptoError, fail
from agent_hub.crypto.keys import ed25519_verify
from agent_hub.log.platform import PlatformState
from agent_hub.log.wraps import cred_readers
from agent_hub.orgs.logs import OrgRow, member_orgs, org_row, org_rows, platform_state, verified_log

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.subscriptions")
"""The log of the failures of `warm` (`subscriptions.warm_signatures ...`) and of `check` and its hand-over
(`agent_hub.subscriptions.checks`; `subscriptions.check_signatures ...`)."""
WARM_NAME, CHECK_NAME = "subscriptions.warm_signatures", "subscriptions.check_signatures"
VERIFIED, UNVERIFIABLE = "verified", "unverifiable"
UNCHECKED = "unchecked"
"""The answer for a record whose signature check is not made yet, only to a reader that asks with `check` off."""
_NOT_MADE: Any = object()
"""The answer of `_signed_epoch` with `check` off when it keeps no check of the bytes under the key."""
KINDS = frozenset({SUBSCRIPTION, "openai_subscription"})
"""The subscription kinds this rule judges, each sealed under the owner's `CK` (`agent_hub.crypto.credential.KINDS`):
the first program's records and the second agent program's own login (`agent_hub.subscriptions.store.FAMILY_KINDS`,
`summary.program_rows`). A record is judged against its own stored kind."""
SIGNED_KEPT = 8192
"""The most signature checks kept (`_signed_epoch`): each by a 32-byte digest with the epoch the check found, never the
record's bytes - about 2 MB at most per hub process, whatever size the stored records have. As many readings of a
header are kept (`_NAMED`), about 5 MB at most."""
_SIGNED: OrderedDict[bytes, Any] = OrderedDict()
_NAMED: OrderedDict[bytes, tuple[UUID, UUID, str, str | None]] = OrderedDict()
"""Per digest of a record's stored bytes (`_record_digest`) the ID, owner and kind of the row it was read from and
the author its header names for exactly them (`_author`; None: the header does not belong to that row)."""
_SIGNED_LOCK = threading.Lock()
WARM_PAGE = 200
"""The records one transaction of `warm` reads and checks."""
CHECK_PAGE = 20
"""The records one transaction of `check` reads and checks."""
CHECK_PAUSE_SECONDS = 0.02
"""The pause between two pages of `check`: it runs in the hub's process beside its requests (as
`agent_hub.subscriptions.jobs.FILL_PAUSE_SECONDS`)."""
_WARM = "SELECT id, owner_id FROM hub.credential WHERE kind = ANY(%s) AND id > %s ORDER BY id LIMIT %s"
"""The next page of the stored subscription records (`warm`), by the primary key."""
_WARM_UPLOADED = (
    "SELECT header_text, ct, sig, author_key, org_id, user_id, rotation_id, credential_id"
    " FROM hub.org_rotation_record WHERE kind = ANY(%s)"
    " AND (org_id, user_id, rotation_id, credential_id) > (%s, %s, %s, %s)"
    " ORDER BY org_id, user_id, rotation_id, credential_id LIMIT %s"
)
"""The next page of the uploaded records of the open rotations (`warm`), which the switch of the key makes stored ones,
by the primary key."""


_DIGESTS = (
    "SELECT id, owner_id, owner_kind, kind, record_digest FROM hub.credential"
    " WHERE id = ANY(%s::uuid[]) AND kind = ANY(%s)"
)
"""The records of `of_records`, each with the digest of its stored bytes instead of the bytes."""


def _identities(
    connection: Connection, records: list[UUID], kinds: Iterable[str] = (SUBSCRIPTION,)
) -> dict[UUID, Identity]:
    """The stored subscription records of `kinds` among `records`, by ID (`load_identity` of each, in one read)."""
    if not records:
        return {}
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE id = ANY(%s::uuid[]) AND kind = ANY(%s)",
        (records, sorted(kinds)),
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
    `org` the owner is an organization (ADR-1892), `row` its row when the caller read it already (`_rows_of`)."""

    connection: Connection
    owner: UUID
    platform: PlatformState | None
    keys: dict[str, bytes | None] = field(default_factory=dict)
    found: dict[str, str] | None = None
    org: bool = False
    row: OrgRow | None = None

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
                found = self.row or org_row(self.connection, self.owner)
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
    *,
    check: bool = True,
) -> str:
    """`verified` or `unverifiable` for one stored record of the owner (module docstring); `epochs`: `_epochs`;
    `writers`: the writers looked up in this read so far (a new lookup with `platform` without). With `check` off a
    signature without a kept check is not checked, and the answer is `unchecked`."""
    found = writers or Writers(connection, identity.owner.id, platform, org=identity.owner.kind == ORG)
    return judged(identity, epochs, found, check=check)[0]


def judged(identity: Identity, epochs: set[int], writers: Writers, *, check: bool = True) -> tuple[str, bytes]:
    """`verdict` with the signing key of the author it checked the signature under (empty when the header names no
    writer of the owner's records): the stored verdict of the access decision binds it
    (`agent_hub.models.candidate_rows`, ADR-1963 section 3), which never asks with `check` off."""
    author = _author(identity)
    key = None if author is None else writers.key(author)
    if key is None:
        return UNVERIFIABLE, b""
    epoch = _signed_epoch(identity.header_text, identity.ct, identity.sig, key, check=check)
    if epoch is _NOT_MADE:
        return UNCHECKED, key
    return (VERIFIED if epoch is not None and epoch in epochs else UNVERIFIABLE), key


def _record_digest(header_text: str, ct: bytes, sig: bytes) -> bytes:
    """The SHA-256 over the stored header, ciphertext and signature, each prefixed with its length, so no two different
    sets of parts give the same input: the value the database keeps in the record's row (`record_digest`)."""
    digest = hashlib.sha256()
    for part in (header_text.encode("utf-8"), ct, sig):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.digest()


def _under(digest: bytes, key: bytes) -> bytes:
    """The SHA-256 a check is kept by (`_SIGNED`): over the digest of the record's bytes, always 32 bytes, and the
    key."""
    return hashlib.sha256(digest + key).digest()


def _signed_digest(header_text: str, ct: bytes, sig: bytes, key: bytes) -> bytes:
    """What the check of a record's bytes under `key` is kept by (`_under` of `_record_digest`)."""
    return _under(_record_digest(header_text, ct, sig), key)


def verify_stored(header: object, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
    """`credential.verify_credential` of a stored record from its parsed header and its raw `ct` and `sig`: the checks
    of `agent_hub.crypto.signed.verify` in its order - the header (`check_header`), the size, the signature - with the
    same codes, without encoding `ct` and `sig` as base64url only for `verify` to decode them again (raw bytes always
    give strict base64url text that decodes to them, so that check of `verify` cannot fail here). On the cold verdict
    of an organization's 200 records, right after a restart before `warm`, the round trip was 11 % of the checks
    (`tests/platform/hub/subscriptions/test_org_owned_timing.py`); `test_verdict.py` holds both to the same answers.
    Kept here, not in the reference crypto, which `agent_runner.crypto` copies unchanged."""
    checked = credential_format.check_header(header)
    if len(ct) > credential_format.MAX_CT_BYTES:
        fail("size_exceeded")
    ed25519_verify(key, sig, signed.signature_text(credential_format.FORMAT, checked, ct))
    return checked


def _signed_epoch(header_text: str, ct: bytes, sig: bytes, key: bytes, *, check: bool = True) -> Any:
    """The epoch the header of a stored record names when its signature verifies under `key`, else None (step 3 of
    the module docstring). Kept by the digest of the exact stored bytes and the key (`_signed_digest`, the last
    `SIGNED_KEPT` checks): the check of the same bytes under the same key always gives the same answer, while the
    list, the figures and the hours of every page load ask it for every record again (owner rule 2026-12-12: the page
    loads within 100 ms). Which key is the author's and which epochs count are read from the database at every
    verdict, so a changed key or a removed epoch takes effect at once. With `check` off a missing check is not made:
    the answer is `_NOT_MADE`."""
    found = _signed_digest(header_text, ct, sig, key)
    kept = _kept(found)
    if kept is not _NOT_MADE:
        return kept
    if not check:
        return _NOT_MADE
    header = json.loads(header_text)
    try:
        epoch = verify_stored(header, ct, sig, key).get("epoch")
    except CryptoError:
        epoch = None
    _keep(found, epoch)
    return epoch


def _kept(found: bytes) -> Any:
    """The epoch of the check kept by `found` (`_signed_digest`), `_NOT_MADE` without one."""
    with _SIGNED_LOCK:
        if found not in _SIGNED:
            return _NOT_MADE
        _SIGNED.move_to_end(found)
        return _SIGNED[found]


def _keep(found: bytes, epoch: Any) -> None:
    """Keep the check of the digest `found` (`_signed_digest`), the oldest beyond `SIGNED_KEPT` dropped."""
    with _SIGNED_LOCK:
        _SIGNED[found] = epoch
        _SIGNED.move_to_end(found)
        while len(_SIGNED) > SIGNED_KEPT:
            _SIGNED.popitem(last=False)


def keep(header_text: str, ct: bytes, sig: bytes, key: bytes, epoch: object) -> None:
    """Keep the check a write made itself of the record it stores: its signature verified under `key` and its header
    names `epoch`. The caller checked exactly these bytes with `agent_hub.credentials.records._checked`, whose signature
    covers the canonical header (`header_text`) and `ct`, so `_signed_epoch` of the stored bytes gives the same answer
    (`tests/platform/hub/models/test_access_signatures.py`) and need not make the check a second time. Until #2675 a
    worker made it again for every written record; in the rotation of an organization's key, with every record in one
    request (`agent_hub.subscriptions.orgowned.rotate_org`), that second round ran beside the request's end."""
    _keep(_signed_digest(header_text, ct, sig, key), epoch)


def warm(connect: Callable[[], AbstractContextManager[Connection]], root_key: bytes) -> int:
    """The verdict of every stored subscription record of both `KINDS`, at most `SIGNED_KEPT` of them by ID,
    `WARM_PAGE` records per transaction of `connect` (module docstring): the signature checks are then made before a
    request asks for them. Nothing is written; the number of records judged. It only fills the kept checks, which every
    verdict makes itself when they are missing, so a failure never stops it: a page whose verified platform state cannot
    be read (`platform_state`) and an owner whose records cannot be judged (a log that does not verify, `verified_log`;
    a failed statement, in a savepoint of its own) are logged by the kind of the failure and left out, and the next page
    or owner goes on (`_owner`); a page that cannot be read at all is logged and ends the pass, so it never stops the
    start of the hub either. The checks of the uploaded records of an open rotation come last (`_WARM_UPLOADED`): a
    restart between its parts and its end leaves none of them to the requests after it."""
    judged = 0
    try:
        judged = _stored(connect, root_key)
        _uploaded(connect, SIGNED_KEPT - judged)
    except Exception as error:  # `warm` only fills a cache; the requests check themselves
        LOG.warning("%s page_failed error=%s", WARM_NAME, type(error).__name__)
    return judged


def check(
    connect: Callable[[], AbstractContextManager[Connection]],
    root_key: bytes,
    owner: UUID,
    records: Sequence[UUID],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Make the signature checks of these records of one owner, which a reader with `check` off answered `unchecked`:
    their verdicts, `CHECK_PAGE` records per transaction of `connect`, with a pause (`sleep`) between two pages. The
    records and the keys are read anew, so a record changed since is judged as it is stored now. Nothing is written;
    the number of records judged. A failure is logged like one of `warm` and leaves the checks unmade: their records
    stay `unchecked` for that reader, whose next read asks for them again."""
    judged = 0
    try:
        for start in range(0, len(records), CHECK_PAGE):
            if start:
                sleep(CHECK_PAUSE_SECONDS)
            pairs = [(record, owner) for record in records[start : start + CHECK_PAGE]]
            with connect() as connection:
                platform = _platform(connection, root_key, CHECK_NAME)
                if platform is not _UNREADABLE:
                    judged += _owner(connection, owner, pairs, platform, CHECK_NAME)
    except Exception as error:  # the records stay `unchecked`, never verified
        LOG.warning("%s page_failed error=%s", CHECK_NAME, type(error).__name__)
    return judged


def _stored(connect: Callable[[], AbstractContextManager[Connection]], root_key: bytes) -> int:
    """The pages of `warm` over the stored records; the number judged."""
    after, judged, kinds = UUID(int=0), 0, sorted(KINDS)
    while judged < SIGNED_KEPT:
        with connect() as connection:
            page = connection.execute(_WARM, (kinds, after, min(WARM_PAGE, SIGNED_KEPT - judged))).fetchall()
            if not page:
                break
            platform = _platform(connection, root_key, WARM_NAME)
            if platform is not _UNREADABLE:
                owners: dict[UUID, list[tuple[UUID, UUID]]] = {}
                for record, owner in page:
                    owners.setdefault(owner, []).append((record, owner))
                for owner, pairs in owners.items():
                    judged += _owner(connection, owner, pairs, platform, WARM_NAME)
        after = page[-1][0]
    return judged


def _uploaded(connect: Callable[[], AbstractContextManager[Connection]], left: int) -> None:
    """The pages of `warm` over the uploaded records, at most `left` of them."""
    after: tuple[UUID, ...] = (UUID(int=0),) * 4
    while left > 0:
        with connect() as connection:
            page = connection.execute(_WARM_UPLOADED, (sorted(KINDS), *after, min(WARM_PAGE, left))).fetchall()
        if not page:
            return
        for header_text, ct, sig, key, *_place in page:
            _signed_epoch(header_text, bytes(ct), bytes(sig), bytes(key))
        after = tuple(page[-1][4:])
        left -= len(page)


_UNREADABLE: Any = object()
"""The answer of `_platform` for a platform state that could not be read."""


def _platform(connection: Connection, root_key: bytes, name: str) -> Any:
    """The verified platform state for one page of `warm` or `check` (`name`), or `_UNREADABLE` (logged with the kind
    of the failure)."""
    try:
        with connection.transaction():
            return platform_state(connection, root_key)
    except Exception as error:  # it only fills a cache; no record counts as verified without its check
        LOG.warning("%s platform_unreadable error=%s", name, type(error).__name__)
        return _UNREADABLE


def _owner(
    connection: Connection,
    owner: UUID,
    pairs: list[tuple[UUID, UUID]],
    platform: PlatformState | None,
    name: str,
) -> int:
    """`of_records` for the records of one owner, of both `KINDS`, in a savepoint of its own; the number judged, 0 when
    it failed (logged under `name` with the owner and the kind of the failure, never its text)."""
    try:
        with connection.transaction():
            of_records(connection, pairs, platform, kinds=KINDS)
    except Exception as error:  # it only fills a cache; no record counts as verified without its check
        LOG.warning("%s owner_failed owner=%s error=%s", name, owner, type(error).__name__)
        return 0
    return len(pairs)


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


def _note(identity: Identity) -> None:
    """Keep what the header of a record read whole names (`_NAMED`), the oldest beyond `SIGNED_KEPT` dropped."""
    named = (identity.id, identity.owner.id, identity.kind, _author(identity))
    digest = _record_digest(identity.header_text, identity.ct, identity.sig)
    with _SIGNED_LOCK:
        _NAMED[digest] = named
        _NAMED.move_to_end(digest)
        while len(_NAMED) > SIGNED_KEPT:
            _NAMED.popitem(last=False)


def _signed_of(row: Sequence[Any], writers: Writers) -> Any:
    """`_signed_epoch` of a row of `_DIGESTS` by what this process keeps of the same bytes: None also for a header that
    names no writer of the owner's records, `_NOT_MADE` when it keeps no reading of the header for this row or no
    check under the author's key."""
    record, owner, _owner_kind, kind, digest = row
    with _SIGNED_LOCK:
        named = _NAMED.get(digest)
        if named is None or named[:3] != (record, owner, kind):
            return _NOT_MADE
        _NAMED.move_to_end(digest)
    author = named[3]
    key = None if author is None else writers.key(author)
    return None if key is None else _kept(_under(digest, key))


def verdicts(
    connection: Connection,
    owner: UUID,
    identities: list[Identity],
    platform: PlatformState | None,
    *,
    check: bool = True,
) -> dict[UUID, str]:
    """The verdict of every given record of the owner, by record ID; `platform` the verified platform state; with
    `check` off no signature is checked, and a record without a kept check is `unchecked` (module docstring)."""
    return _verdicts(connection, owner, identities, platform, _epochs(connection, owner), check=check)


def _verdicts(
    connection: Connection,
    owner: UUID,
    identities: list[Identity],
    platform: PlatformState | None,
    epochs: set[int],
    *,
    check: bool = True,
) -> dict[UUID, str]:
    """`verdicts` with the owner's epochs read already (`_epochs_of`)."""
    org = any(identity.owner == Owner(owner, ORG) for identity in identities)
    writers = Writers(connection, owner, platform, org=org)
    return {identity.id: verdict(connection, identity, epochs, writers, check=check) for identity in identities}


def _rows_of(connection: Connection, owners: dict[UUID, list[Any]]) -> dict[UUID, OrgRow]:
    """The rows of the organizations among the owners of these rows of `_DIGESTS`, in one statement when there are
    several: the access decision of an admin's private organization asks for the records of every organization it is
    served for (ADR-1907), and `Writers.readers` reads the row of a single one itself."""
    orgs = [owner for owner, held in owners.items() if any(row[2] == ORG for row in held)]
    return {row.id: row for row in org_rows(connection, orgs)} if len(orgs) > 1 else {}


def of_records(
    connection: Connection,
    records: Iterable[tuple[UUID, UUID]],
    platform: PlatformState | None,
    *,
    kinds: Iterable[str] = (SUBSCRIPTION,),
) -> dict[UUID, str]:
    """The verdict of every given record `(ID, owner)` of any owners, by record ID: the one verdict the owner's "My
    subscriptions" shows, also for the rows of other owners' subscriptions (`summary.shared_rows`) and for the access
    plan that places sessions on them (`agent_hub.models.access`, ADR-818 section 3). A record the hub does not hold
    as the owner's subscription is `unverifiable`. `kinds`: the stored kinds a record may have - the first program's
    subscriptions unless the reader names others: the access decision of the second program names that program's kind
    (`agent_hub.models.access._program_reads`), and `warm` both `KINDS`.

    A record whose check this process keeps is found by the digest of its bytes in its row and not read (module
    docstring); the others are read whole and judged with the writers and the epochs read after them, so a record
    written between the two reads is judged as it is stored now."""
    pairs = list(records)
    asked = [record for record, _owner in pairs]
    # every record in one read (owner rule 2026-12-12: the page loads within 100 ms, also with hundreds of them)
    rows = connection.execute(_DIGESTS, (asked, sorted(kinds))).fetchall() if asked else []
    stored = {row[0]: row for row in rows}
    owners: dict[UUID, list[Any]] = {}
    for record, owner in pairs:
        row = stored.get(record)
        if row is not None and row[1] == owner:
            owners.setdefault(owner, []).append(row)
    signed: dict[UUID, tuple[UUID, Any]] = {}
    unread: list[UUID] = []
    orgs = _rows_of(connection, owners)
    for owner, held in owners.items():
        org = any(row[2] == ORG for row in held)
        writers = Writers(connection, owner, platform, org=org, row=orgs.get(owner))
        for row in held:
            epoch = _signed_of(row, writers)
            if epoch is _NOT_MADE:
                unread.append(row[0])
            else:
                signed[row[0]] = (owner, epoch)
    whole: dict[UUID, list[Identity]] = {}
    for identity in _identities(connection, unread, kinds).values():
        if identity.owner.id == stored[identity.id][1]:
            whole.setdefault(identity.owner.id, []).append(identity)
    epochs = _epochs_of(connection, list(owners)) if owners else {}
    found = {
        record: VERIFIED if epoch is not None and epoch in epochs.get(owner, set()) else UNVERIFIABLE
        for record, (owner, epoch) in signed.items()
    }
    for owner, identities in whole.items():
        found.update(_verdicts(connection, owner, identities, platform, epochs.get(owner, set())))
        for identity in identities:
            _note(identity)
    return {record: found.get(record, UNVERIFIABLE) for record in asked}


@dataclass(frozen=True)
class Where:
    """On which kind of device a record verifies (`where`)."""

    there: bool = True
    """On a platform device."""
    elsewhere: bool = True
    """On every other device."""

    def on(self, platform: bool) -> bool:
        """On a device that is a platform device or, with False, none."""
        return self.there if platform else self.elsewhere


ANYWHERE = Where()


def where[R: Hashable, V](
    verified: Callable[[PlatformState | None], Mapping[R, V]], platform: PlatformState | None, kinds: Collection[bool]
) -> dict[R, tuple[V, Where]]:
    """The records that verify on some device of `kinds` - True for a platform device, False for every other one -, each
    as it was read and with where. The access decision judges a platform device with the verified platform state, whose
    excluded devices are no writers and which gives the operator's pool, and every other device without it
    (`agent_hub.models.access.Facts.platform`). So whoever judges for several devices asks per kind of device: the
    placement (`agent_hub.scheduler.reach`), the choice of a program (`agent_hub.agents.choice`) and that of a hosted
    orchestrator (`agent_hub.agents.hosted_choice`). `verified` reads what verifies with a state, without one only what
    is released by name; it is asked once per kind, and once for all while there is no platform state."""
    if platform is None:
        return {record: (item, ANYWHERE) for record, item in verified(None).items()} if kinds else {}
    there = verified(platform) if True in kinds else {}
    elsewhere = verified(None) if False in kinds else {}
    return {
        record: (item, Where(record in there, record in elsewhere)) for record, item in {**elsewhere, **there}.items()
    }
