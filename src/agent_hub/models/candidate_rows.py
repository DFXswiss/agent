"""The prepared candidate lists of the access decision (ADR-1963; ADR-1191 section 4: "a result prepared in the
background and stored, which the call only reads"; migration `20261222133005_access_candidate`).

The access decision (`agent_hub.models.access`) asks, for the organization whose subscriptions serve a session, which
further subscriptions the one rule releases for it (`agent_hub.subscriptions.shared.released_in`) and the hub's verdict
of each record (`agent_hub.subscriptions.verdict`, ADR-082 section 9.14). Neither depends on the session, and judging
them in the request crossed 100 ms at 1,000 released subscriptions: the release statement, and above all the verdict,
which checks every record's signature and, right after a restart, verifies the membership logs of every record owner's
organizations. `read` answers both from the rows of `hub.access_candidate` and `hub.access_candidate_list` instead:

- One statement (`READ`) reads the organization's rows of its mode together with everything that decides whether a row
  still holds: the record's and its use's current versions, the digest of the record's exact stored bytes
  (`DIGEST`), the owner's epochs and the basis of the author's key (`basis_of`), the list's current versions, and the
  newest reading and the need mark of every record, which the decision reads anyway (`store.further_reading`,
  `access.NEEDS_LOGIN`) - read live, so they are never stale.
- A row holds when its record and use are still the versions it was built from and its MAC verifies over the current
  digest, epochs and basis under the hub's key (`mac_of`, `agent_hub.models.verdict_key`): only then its verdict is
  taken without a signature check and without a log verification. A row that does not hold is judged through the
  current path in the request (`_judge`: the record read once, `verdict.judged`) and written again in the request's
  transaction; a row whose MAC does not verify is ignored the same way, so a database writer without the hub's key
  cannot mark a forged record as checked.
- When the list's versions moved (the organization's log, the platform log, a use that names the organization or the
  pool) or a row did not hold, the release set is read again by the rule itself (`released_in`), the rows of releases
  that no longer exist are removed and the list row is written again. Otherwise the rows are the release set.

The rows are rebuilt in the transaction of a write of a subscription record or of its use (`rebuild_record`) and by the
job `access.candidate_rows` right after the hub's start and every minute (`rebuild`, `agent_hub.models.jobs`); a write
that does not rebuild - a membership log entry, a platform log entry, an epoch - costs time in the next request, never
a wrong decision. Without the key (`agent_hub.scheduler.settings.access` not bound) nothing is read or written: every
candidate is judged in the request (`current`).

Rule E-66: the rows are derived, holding nothing the hub received; a rebuild overwrites them and removes the row of a
release that no longer exists (owner's decision of 2026-12-22). Nothing received is deleted or overwritten here.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.credentials.records import IDENTITY_COLUMNS, ORG, SUBSCRIPTION, identity_of
from agent_hub.db.pool import transaction
from agent_hub.log.platform import PlatformState
from agent_hub.models.verdict_key import VerdictKey
from agent_hub.notifications import signals as worker
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import Release, released_in
from agent_hub.subscriptions.store import further_reading, readings_of

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.models")
"""The log of the job's failures (`access.candidate_rows ...`)."""
JOB_SECONDS = 60.0
"""The period of the job `access.candidate_rows` (ADR-1963 section 2)."""

DIGEST = "{c}.record_digest"
"""The SHA-256 of a record's exact stored bytes - header, ciphertext and signature, each prefixed with its length -
kept in its row by the database itself (`hub.credential_digest()`, migration `20261222152713_credential_digest`): a
trigger computes it from the bytes of every insert and update, whatever a writer sends for the column, so a writer
without the table's ownership cannot set it (ADR-1963 section 3). Reading it costs the same at any record size."""
NEEDS = (
    "EXISTS (SELECT 1 FROM hub.subscription_need n WHERE n.credential_id = {c}.id"
    " AND n.cause IN ('token_expired', 'token_refused') AND n.fetched_at >= {c}.updated_at)"
)
"""`access.NEEDS_LOGIN` of the record `{c}`: its measuring device reported its token expired or refused since its
newest version."""
PLATFORM_TEXT = "(SELECT p.seq || ':' || p.entry_hash FROM hub.platform_entry p ORDER BY p.seq DESC LIMIT 1)"
"""The platform log's head as `seq:hash`, None while the log is empty."""
BASIS = (
    "SELECT o.owner_id, sha256(convert_to(coalesce(encode(i.sig_pub, 'hex'), '') || '|' || array_to_string(ARRAY("
    "SELECT g.id::text || ':' || g.log_head_seq || ':' || g.log_head_hash FROM hub.org_member m"
    " JOIN hub.org g ON g.id = m.org_id WHERE m.principal_id = o.owner_id AND m.removed_seq IS NULL ORDER BY g.id),"
    " ',') || '|' || coalesce((SELECT g.id::text || ':' || g.log_head_seq || ':' || g.log_head_hash FROM hub.org g"
    " WHERE g.id = o.owner_id), '') || '|' || array_to_string(ARRAY(SELECT e.epoch FROM hub.scope_epoch e"
    " WHERE e.scope = 'cred'"
    " AND e.scope_id = o.owner_id ORDER BY e.epoch), ',') || '|' || coalesce(CASE WHEN %(platform)s THEN "
    + PLATFORM_TEXT
    + " END, ''), 'UTF8')), ARRAY(SELECT e.epoch FROM hub.scope_epoch e WHERE e.scope = 'cred'"
    " AND e.scope_id = o.owner_id ORDER BY e.epoch)"
    " FROM ({owners}) o(owner_id) LEFT JOIN hub.user_identity i ON i.user_id = o.owner_id"
)
"""Per owner of `{owners}`: the basis of its records' verdicts (ADR-1963 section 3) - the SHA-256 of its registered
identity key (hex), the heads `org:seq:hash` of the organizations it is an active member of (`orgs.logs.member_orgs`,
sorted), the head of the owner's own log when the owner is an organization (ADR-1892: the readers of its own `cred`
scope write its records), the epochs of its `CK` (sorted) and the platform log's head, separated by `|` and `,`, none
of which their texts hold: the author's key is derived from exactly these, every log is fixed by its hash chain up to
its head, and the epochs decide step 4 of the verdict - and those epochs."""
HEAD = (
    "SELECT (SELECT o.log_head_seq FROM hub.org o WHERE o.id = %(org)s),"
    " CASE WHEN %(platform)s THEN (SELECT p.seq FROM hub.platform_entry p ORDER BY p.seq DESC LIMIT 1) END,"
    " (SELECT count(*) FROM hub.subscription_use u WHERE u.orgs ? %(org_text)s OR u.pool),"
    " (SELECT max(u.set_at) FROM hub.subscription_use u WHERE u.orgs ? %(org_text)s OR u.pool),"
    " l.log_seq, l.platform_seq, l.uses, l.uses_set_at"
    " FROM (SELECT 1) one LEFT JOIN hub.access_candidate_list l ON l.org_id = %(org)s AND l.platform = %(platform)s"
)
"""The list's current versions (the organization's log head, the platform log's head in the mode with the verified
platform state - without it neither the rule nor a verdict depends on that log -, the number and newest `set_at`
of the uses that name the organization or the pool) and the stored ones (`HEAD_COLUMNS`)."""
HEAD_COLUMNS = 8
ROWS = (
    "SELECT a.credential_id, a.owner_id, a.named, a.pooled, a.verdict, a.author_key, a.mac,"
    " coalesce(c.kind = 'claude_subscription' AND NOT c.is_primary AND c.version = a.record_version"
    " AND c.updated_at = a.record_updated_at AND c.owner_id = a.owner_id AND u.set_at = a.use_set_at"
    " AND a.key_id = %(key_id)s, false), "
    + DIGEST.format(c="c")
    + ", b.basis, q.windows, q.unreadable, q.fetched_at, q.device_id, "
    + NEEDS.format(c="c")
    + ", c.updated_at"
    " FROM hub.access_candidate a LEFT JOIN hub.credential c ON c.id = a.credential_id"
    " LEFT JOIN hub.subscription_use u ON u.credential_id = a.credential_id"
    " LEFT JOIN basis b ON b.owner_id = a.owner_id"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = a.credential_id"
    " WHERE a.org_id = %(org)s AND a.platform = %(platform)s"
)
"""Each row with whether its record and use are still the versions it was built from under the current key ID, the
digest of the record's bytes, its owner's basis, the record's newest reading and need mark."""
READ = (
    "WITH head AS ("
    + HEAD
    + "), basis(owner_id, basis, epochs) AS ("
    + BASIS.format(
        owners="SELECT DISTINCT a.owner_id FROM hub.access_candidate a WHERE a.org_id = %(org)s"
        " AND a.platform = %(platform)s"
    )
    + "), found AS ("
    + ROWS
    + ") SELECT * FROM head LEFT JOIN found ON true ORDER BY found.updated_at DESC, found.credential_id DESC"
)
"""The one statement of `read`: the list's versions (`HEAD`) on every row of the organization's rows of its mode
(`ROWS`), newest change first as the rule orders its releases, one row of the versions alone without any."""
JUDGE = (
    "WITH asked(id) AS (SELECT unnest(%(ids)s::uuid[])), basis(owner_id, basis, epochs) AS ("
    + BASIS.format(owners="SELECT DISTINCT c.owner_id FROM hub.credential c JOIN asked USING (id)")
    + ") SELECT "
    + ", ".join(f"c.{name.strip()}" for name in IDENTITY_COLUMNS.split(","))
    + ", u.set_at, "
    + DIGEST.format(c="c")
    + ", b.basis, b.epochs, q.windows, q.unreadable, q.fetched_at, q.device_id, "
    + NEEDS.format(c="c")
    + " FROM hub.credential c JOIN asked USING (id) LEFT JOIN hub.subscription_use u ON u.credential_id = c.id"
    " LEFT JOIN basis b ON b.owner_id = c.owner_id LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.kind = %(kind)s"
)
"""The records `_judge` judges, each with what its row binds and what the decision reads of it, in one read."""
OWNERS_BASIS = BASIS.format(owners="SELECT unnest(%(owners)s::uuid[])")
"""The basis of some owners again, after their verdicts (`_judge`)."""
UPSERT = (
    "INSERT INTO hub.access_candidate AS a (org_id, platform, credential_id, owner_id, named, pooled, record_version,"
    " record_updated_at, use_set_at, verdict, author_key, mac, key_id, built_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id, platform, credential_id) DO UPDATE SET owner_id = EXCLUDED.owner_id,"
    " named = EXCLUDED.named, pooled = EXCLUDED.pooled, record_version = EXCLUDED.record_version,"
    " record_updated_at = EXCLUDED.record_updated_at, use_set_at = EXCLUDED.use_set_at, verdict = EXCLUDED.verdict,"
    " author_key = EXCLUDED.author_key, mac = EXCLUDED.mac, key_id = EXCLUDED.key_id, built_at = EXCLUDED.built_at"
)
GONE = "DELETE FROM hub.access_candidate WHERE org_id = %s AND platform = %s AND NOT (credential_id = ANY(%s::uuid[]))"
"""The rows of releases the rule no longer gives (derived rows, owner's decision of 2026-12-22)."""
LIST = (
    "INSERT INTO hub.access_candidate_list AS l (org_id, platform, log_seq, platform_seq, uses, uses_set_at, built_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, platform) DO UPDATE SET log_seq = EXCLUDED.log_seq,"
    " platform_seq = EXCLUDED.platform_seq, uses = EXCLUDED.uses, uses_set_at = EXCLUDED.uses_set_at,"
    " built_at = EXCLUDED.built_at"
)
OF_RECORD = (
    "SELECT a.org_id, a.platform FROM hub.access_candidate a WHERE a.credential_id = %(record)s"
    " UNION SELECT l.org_id, l.platform FROM hub.access_candidate_list l"
    " JOIN hub.subscription_use u ON u.credential_id = %(record)s AND (u.orgs ? l.org_id::text OR u.pool)"
    " ORDER BY 1, 2"
)
"""The organizations and modes whose rows a write of the record or its use can change: those with a row of it and
those its use names (or reaches through the pool) that have a list."""
KNOWN = (
    "SELECT l.org_id, l.platform FROM hub.access_candidate_list l"
    " UNION SELECT g.id, m.platform FROM hub.subscription_use u"
    " CROSS JOIN LATERAL jsonb_array_elements_text(u.orgs) o(value) JOIN hub.org g ON g.id::text = o.value"
    " CROSS JOIN (VALUES (false), (true)) m(platform) ORDER BY 1, 2"
)
"""What the job rebuilds: every list there is, and both modes of every organization a use names."""


@dataclass(frozen=True)
class Prepared:
    """What `read` gives the decision of an organization: the releases, newest change first, each with its record's
    verdict (`verdicts`, in the same order), the newest readings by record (`store.readings_of`) and the records whose
    token needs a login (`stale`, the keys as text)."""

    releases: list[Release]
    verdicts: list[str]
    readings: dict[UUID, dict[str, Any]]
    stale: set[str]


def _part(value: bytes) -> bytes:
    return len(value).to_bytes(8, "big") + value


def mac_of(  # noqa: PLR0917 - the parts the MAC binds, each named
    key: VerdictKey,
    platform: bool,
    record: UUID,
    owner: UUID,
    verdict: str,
    digest: bytes,
    author_key: bytes,
    basis: bytes,
) -> bytes:
    """The MAC of a stored verdict (ADR-1963 section 3): HMAC-SHA256 under the hub's key over the key ID, the mode, the
    record's ID and owner, the verdict, the digest of the record's stored bytes (`DIGEST`), the author's signing key and
    the owner's basis with its epochs (`BASIS`), each prefixed with its length (`_prefix` holds the first two)."""
    message = b"".join(
        (
            _prefix(key.key_id, platform),
            _ID_LENGTH,
            record.bytes,
            _ID_LENGTH,
            owner.bytes,
            _part(verdict.encode("ascii")),
            _part(bytes(digest)),
            _part(bytes(author_key)),
            _part(bytes(basis)),
        )
    )
    return hmac.digest(key.secret, message, "sha256")


_ID_LENGTH = (16).to_bytes(8, "big")


@lru_cache(maxsize=8)
def _prefix(key_id: str, platform: bool) -> bytes:
    """The key ID and the mode of `mac_of`, each prefixed with its length, made once per key and mode."""
    return _part(key_id.encode("ascii")) + _part(b"1" if platform else b"0")


def current(connection: Connection, org: UUID, platform: PlatformState | None) -> Prepared:
    """The releases and verdicts judged in the request, as the decision judged them before ADR-1963: without the key."""
    releases = released_in(connection, [str(org)], platform)
    ids = [release.id for release in releases]
    verdicts = verdict_rule.of_records(connection, [(release.id, release.owner) for release in releases], platform)
    stale = _needs(connection, ids)
    return Prepared(releases, [verdicts[release.id] for release in releases], readings_of(connection, ids), stale)


NEEDS_OF = "SELECT c.id::text FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND " + NEEDS.format(c="c")


def _needs(connection: Connection, ids: list[UUID]) -> set[str]:
    """The records among `ids` whose token needs a login (`NEEDS`)."""
    if not ids:
        return set()
    return {row[0] for row in connection.execute(NEEDS_OF, (ids,)).fetchall()}


def platform_granted(platform: PlatformState | None, org: UUID) -> tuple[str, ...]:
    """The organization as `Release.pooled` names it when the verified platform log grants it the operator's
    subscriptions (`released_in`), else none."""
    return (str(org),) if platform is not None and platform.operator_subscribed(str(org)) else ()


def read(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    key: VerdictKey | None,
) -> Prepared:
    """The organization's releases with their verdicts, readings and need marks from its prepared rows of the mode of
    `platform` (with the verified platform state or without), every row that does not hold judged again and written
    (module docstring); without `key` judged in the request (`current`)."""
    if key is None:
        return current(connection, org, platform)
    mode = platform is not None
    params = {"org": org, "org_text": str(org), "platform": mode, "key_id": key.key_id}
    found = connection.execute(READ, params).fetchall()
    first = found[0]
    stored = None if first[6] is None else tuple(first[4:HEAD_COLUMNS])
    versions = tuple(first[:4])
    named, pooled = (str(org),), platform_granted(platform, org)
    # every row that holds: (release, verdict, reading, needs) in the rule's order; the others by record
    held: dict[UUID, tuple[Release, str, dict[str, Any] | None, bool]] = {}
    order: list[UUID] = []
    broken = False
    if first[HEAD_COLUMNS] is not None:
        for row in found:
            record, owner, row_named, row_pooled, verdict, author_key, mac, current_versions, digest, basis = row[
                HEAD_COLUMNS : HEAD_COLUMNS + 10
            ]
            windows, unreadable, fetched_at, device, needs = row[HEAD_COLUMNS + 10 : HEAD_COLUMNS + 15]
            order.append(record)
            if (
                not current_versions
                or basis is None
                or not hmac.compare_digest(
                    mac_of(key, mode, record, owner, verdict, digest, author_key, basis), bytes(mac)
                )
            ):
                broken = True
                continue
            release = Release(record, owner, named if row_named else (), pooled if row_pooled else ())
            reading = None if fetched_at is None else further_reading(windows, unreadable, fetched_at, device)
            held[record] = (release, verdict, reading, bool(needs))
    moved = broken or stored != versions
    releases = released_in(connection, [str(org)], platform) if moved else [held[record][0] for record in order]
    asked = [
        release
        for release in releases
        if (kept := held.get(release.id)) is None
        or (kept[0].owner, bool(kept[0].named), bool(kept[0].pooled))
        != (release.owner, bool(release.named), bool(release.pooled))
    ]
    judged = _judge(connection, org, asked, platform=platform, key=key, now=now) if asked else {}
    verdicts, readings, stale = [], {}, set()
    for release in releases:
        _release, verdict, reading, needs = judged.get(release.id) or held[release.id]
        verdicts.append(verdict)
        if reading is not None:
            readings[release.id] = reading
        if needs:
            stale.add(str(release.id))
    if moved:
        connection.execute(GONE, (org, mode, [release.id for release in releases]))
        connection.execute(LIST, (org, mode, *versions, now))
    return Prepared(releases, verdicts, readings, stale)


Judged = tuple[Release, str, "dict[str, Any] | None", bool]


def _judge(
    connection: Connection,
    org: UUID,
    releases: list[Release],
    *,
    platform: PlatformState | None,
    key: VerdictKey,
    now: datetime,
) -> dict[UUID, Judged]:
    """The verdicts of `releases` through the current path (`verdict.judged`, the record read once with what its row
    binds, `JUDGE`), each with its reading and need mark and written as its row under the hub's key. A record the hub
    does not hold as the release's owner's subscription is `unverifiable` and gets no row. A row is written only when
    the basis of its owner did not move while its verdict was made (`OWNERS_BASIS` read again): a log entry appended
    meanwhile leaves it to the next read."""
    asked = {"ids": [release.id for release in releases], "kind": SUBSCRIPTION, "platform": platform is not None}
    rows = connection.execute(JUDGE, asked).fetchall()
    by_id = {row[0]: row for row in rows}
    width = len(IDENTITY_COLUMNS.split(","))
    found: dict[UUID, Judged] = {}
    writers: dict[UUID, verdict_rule.Writers] = {}
    written = []
    for release in releases:
        row = by_id.get(release.id)
        identity = None if row is None else identity_of(row[:width])
        if row is None or identity is None or identity.owner.id != release.owner:
            found[release.id] = (release, verdict_rule.UNVERIFIABLE, None, False)
            continue
        use_set, digest, basis, epochs, windows, unreadable, fetched_at, device, needs = row[width:]
        owner = identity.owner.id
        if owner not in writers:
            writers[owner] = verdict_rule.Writers(connection, owner, platform, org=identity.owner.kind == ORG)
        verdict, author_key = verdict_rule.judged(identity, set(epochs or []), writers[owner])
        reading = None if fetched_at is None else further_reading(windows, unreadable, fetched_at, device)
        found[release.id] = (release, verdict, reading, bool(needs))
        if use_set is not None and basis is not None and (release.named or release.pooled):
            written.append((release, identity, use_set, digest, bytes(basis), verdict, author_key))
    if written:
        _write(connection, org, platform, key=key, now=now, written=written)
    return found


PLATFORM_HEAD = "SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1"


def _write(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    *,
    key: VerdictKey,
    now: datetime,
    written: list[Any],
) -> None:
    """The rows of `_judge`'s verdicts whose owner's basis did not move while they were made; with the verified
    platform state only while it is the state at the platform log's head (the verdicts of that mode depend on it)."""
    mode = platform is not None
    if platform is not None:
        head = connection.execute(PLATFORM_HEAD).fetchone()
        if head is None or (int(head[0]), str(head[1])) != (platform.seq, platform.head):
            return
    owners = sorted({identity.owner.id for _release, identity, *_rest in written})
    again = {row[0]: bytes(row[1]) for row in connection.execute(OWNERS_BASIS, {"owners": owners, "platform": mode})}
    values = [
        (
            org,
            mode,
            release.id,
            identity.owner.id,
            bool(release.named),
            bool(release.pooled),
            identity.version,
            identity.updated_at,
            use_set,
            verdict,
            author_key,
            mac_of(key, mode, release.id, identity.owner.id, verdict, digest, author_key, basis),
            key.key_id,
            now,
        )
        for release, identity, use_set, digest, basis, verdict, author_key in written
        if again.get(identity.owner.id) == basis
    ]
    if values:
        with connection.cursor() as cursor:
            cursor.executemany(UPSERT, values)


OF_OWNERS = (
    "SELECT DISTINCT a.org_id, a.platform FROM hub.access_candidate a WHERE a.owner_id = ANY(%(owners)s::uuid[])"
    " ORDER BY 1, 2"
)
"""The lists with a row of a record of the owners: a new epoch of an owner's `CK` and a rotation of its records move
their basis and versions."""
OF_ORG_LOG = (
    "SELECT l.org_id, l.platform FROM hub.access_candidate_list l WHERE l.org_id = %(org)s"
    " UNION SELECT a.org_id, a.platform FROM hub.access_candidate a"
    " JOIN hub.org_member m ON m.principal_id = a.owner_id AND m.org_id = %(org)s"
    " UNION SELECT a.org_id, a.platform FROM hub.access_candidate a WHERE a.owner_id = %(org)s ORDER BY 1, 2"
)
"""The lists an entry of the organization's membership log moves: the organization's own (its log head is a version
of its list), every list with a row of a record whose owner is or was a member of it, and every list with a record
the organization owns (the head is in the owner's basis)."""
OF_PLATFORM = "SELECT l.org_id, l.platform FROM hub.access_candidate_list l WHERE l.platform ORDER BY 1, 2"
"""The lists a platform log entry moves: those of the mode with the verified platform state; without it neither the
rule nor a verdict depends on that log."""


def _rebuild(
    connection: Connection, query: str, params: dict[str, Any], now: datetime, platform: PlatformState | None = None
) -> int:
    """Build again, in the caller's transaction, the lists `query` names (ADR-1963 section 2): `read` for each, which
    judges and writes only the rows that do not hold. The mode with the verified platform state reads `platform`, else
    the state at the platform log's head, and only while there is one. The number of lists read; none before the hub
    bound its settings (`agent_hub.scheduler.settings.access`): the job builds them then."""
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings import the key module of this package

    bound = settings.access()
    if bound is None or bound.verdict_key is None:
        return 0
    targets = connection.execute(query, params).fetchall()
    if platform is None and any(mode for _org, mode in targets):
        platform = platform_state(connection, bound.root_key)
    done = [(org, mode) for org, mode in targets if platform is not None or not mode]
    for org, mode in done:
        read(connection, org, platform if mode else None, now, bound.verdict_key)
    return len(done)


def rebuild_record(connection: Connection, record: UUID, now: datetime) -> int:
    """The lists a write of `record` or of its use can change (`OF_RECORD`), built again in the writing transaction."""
    return _rebuild(connection, OF_RECORD, {"record": record}, now)


def rebuild_owners(connection: Connection, owners: list[UUID], now: datetime) -> int:
    """The lists a new epoch of the owners' `CK` or a rotation of their records moves (`OF_OWNERS`), built again in the
    writing transaction."""
    return _rebuild(connection, OF_OWNERS, {"owners": owners}, now)


def rebuild_org_log(connection: Connection, org: UUID, now: datetime) -> int:
    """The lists an entry of the organization's membership log moves (`OF_ORG_LOG`), built again in the transaction of
    the append, after its head is stored."""
    return _rebuild(connection, OF_ORG_LOG, {"org": org}, now)


def rebuild_platform(connection: Connection, state: PlatformState, now: datetime) -> int:
    """The lists a platform log entry moves (`OF_PLATFORM`), built again in the transaction of the append with its new
    verified state."""
    return _rebuild(connection, OF_PLATFORM, {}, now, state)


SIGNAL = "access.candidate_rows"
"""The internal signal of a committed write that moved prepared lists (ADR-1963 section 2, decided by the coordinator
on 2026-12-22): `org` an entry of that organization's membership log, `owner` a new epoch of that owner's `CK` or a
rotation of its records, `platform` a platform log entry."""


def moved(**ids: UUID | int) -> None:
    """Announce, after the commit of the write, which prepared lists it moved (`SIGNAL`): the notification worker
    builds them right after the answer (`on_moved`), and the job `access.candidate_rows` stays the backstop. Called
    only after the write's transaction committed - a write that rolled back announces nothing."""
    signals.emit(SIGNAL, **ids)


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    """`SIGNAL` (`agent_hub.models.signals`): the rebuild of the lists the write moved, queued on the notification
    worker (`after_answer`)."""
    moved_ids = dict(ids)

    def work(context: Any) -> None:
        after_answer(moved_ids, context)

    worker.queue(work)


def after_answer(ids: Mapping[str, Any], context: Any) -> int:
    """The worker's rebuild of the lists `ids` name (`SIGNAL`), in a transaction of its own after the write's answer;
    the number of lists read. A failure is logged by its kind and left to the job, never raised."""
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings import the key module of this package

    settings.bind(context.config)
    now = context.clock()
    try:
        with transaction(context.pool) as connection:
            if "org" in ids:
                return rebuild_org_log(connection, UUID(str(ids["org"])), now)
            if "owner" in ids:
                return rebuild_owners(connection, [UUID(str(ids["owner"]))], now)
            state = platform_state(connection, context.config.platform_root_key)
            return 0 if state is None else rebuild_platform(connection, state, now)
    except Exception as error:  # the job rebuilds what the worker could not
        LOG.warning("access.candidate_rows signal_failed ids=%s error=%s", sorted(ids), type(error).__name__)
        return 0


def rebuild(
    connect: Callable[[], AbstractContextManager[Connection]], root_key: bytes, key: VerdictKey, now: datetime
) -> int:
    """The job `access.candidate_rows` (module docstring): `read` for every list and for both modes of every
    organization a use names (`KNOWN`), each in a transaction of its own, which builds what does not hold. A failure of
    one organization is logged by its kind and leaves the others to it; the mode with the verified platform state only
    while there is one. The number of lists read."""
    with connect() as connection:
        known = connection.execute(KNOWN).fetchall()
    done = 0
    for org, mode in known:
        try:
            with connect() as connection:
                platform = platform_state(connection, root_key) if mode else None
                if mode and platform is None:
                    continue
                read(connection, org, platform, now, key)
        except Exception as error:  # the requests judge what the job could not build
            LOG.warning("access.candidate_rows org_failed org=%s error=%s", org, type(error).__name__)
            continue
        done += 1
    return done
