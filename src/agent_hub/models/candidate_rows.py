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
  (`DIGEST`), the owner's basis with its epochs (`BASIS`), the list's current versions, and the newest reading of
  every record, which the decision reads anyway (`store.further_reading`) - read live, so it is never stale. The need
  marks are read by the decision's one rule (`access.NEEDS_LOGIN`) in one more statement.
- A row holds when its record and use are still the versions it was built from and its MAC verifies over the current
  digest and basis under the hub's key (`mac_of`, `agent_hub.models.verdict_key`): only then its verdict is taken
  without a signature check and without a log verification. A row that does not hold is judged through the current
  path in the request (`_judge`: the record read once, `verdict.judged`) and written again in the request's
  transaction; a row whose MAC does not verify is ignored the same way, so a database writer without the hub's key
  cannot mark a forged record as checked.
- When the list's versions moved (the organization's log, the platform log, a use that names the organization or the
  pool) or a row did not hold, the release set is read again by the rule itself (`released_in`) and the rows of
  releases that no longer exist are removed. The list row is written again only when every release of the set has a
  row that holds afterwards; else it is removed, so the next read judges the set again instead of taking the rows
  alone (a release whose row could not be written - its owner's basis moved meanwhile, a platform state no longer at
  the log's head, a record the hub does not hold as the owner's - never drops out of the list). Otherwise the rows are
  the release set.

The subscriptions of a further agent program's family that the organization holds (ADR-1882) are rows of the same list,
judged, checked and rebuilt in the same way (`Prepared.programs`): such a record is released to its organization by its
ownership, so its row is `named`, the version of its release (`use_set_at`) is the record's own `updated_at`, and the
list's `uses` and `uses_set_at` count these records with the uses. The state of the organization as a whole
(`agent_hub.models.access.org_outage`) reads them; the candidates of the first program's sessions stay `releases`.

An admin's private organization served for the organizations its owner is an admin of (ADR-1907) reads the union of
its own list and theirs (`admin_read`, ADR-1963 section 1a), with the volume bound held on the set served.

The rows are built by the notification worker right after the answer of every write that moves them (`moved`,
`after_answer`: a write of a subscription record or of its use, an entry of a membership log or of the platform log, a
new epoch of an owner's `CK`, a rotation of an owner's records; ADR-1963 section 2, option (b) of the coordinating
session on 2026-12-22) and by the job `access.candidate_rows` right after the hub's start and every minute (`rebuild`,
`agent_hub.models.jobs`); a decision before the worker is done judges the moved candidates in the request - time, never
a wrong decision. Without the key (`agent_hub.scheduler.settings.access` not bound) nothing is read or written: every
candidate is judged in the request (`current`).

Rule E-66: the rows are derived, holding nothing the hub received; a rebuild overwrites them and removes the row of a
release that no longer exists (owner's decision of 2026-12-22). Nothing received is deleted or overwritten here.
"""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.credentials.records import IDENTITY_COLUMNS, ORG, identity_of
from agent_hub.db.pool import transaction
from agent_hub.log.platform import PlatformState
from agent_hub.models.verdict_key import VerdictKey
from agent_hub.notifications import signals as worker
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import (
    ORG_PROGRAM,
    ORG_PROGRAM_FAMILIES,
    PROGRAM_KIND,
    PROGRAM_KINDS,
    Release,
    admin_within_bound,
    released_in,
)
from agent_hub.subscriptions.store import further_reading, readings_of

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.models")
"""The log of the job's failures (`access.candidate_rows ...`)."""
JOB_SECONDS = 60.0
"""The period of the job `access.candidate_rows` (ADR-1963 section 2)."""

DIGEST = "{c}.record_digest"
"""The SHA-256 of a record's exact stored bytes - header, ciphertext and signature, each prefixed with its length -
kept in its row by the database itself (`hub.credential_digest()`, migration `20261222135549_credential_digest`): a
trigger computes it from the bytes of every insert and update, whatever a writer sends for the column, so a writer
without the table's ownership cannot set it (ADR-1963 section 3). Reading it costs the same at any record size."""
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
ORG_HELD = f"c.owner_kind = 'org' AND {PROGRAM_KIND}"
"""SQL over a record `c`: a subscription of a further program's family an organization holds (`shared.ORG_PROGRAM`)."""
HEAD = (
    "SELECT 1::bigint AS n, (SELECT o.log_head_seq FROM hub.org o WHERE o.id = %(org)s) AS log_seq,"
    " CASE WHEN %(platform)s THEN (SELECT p.seq FROM hub.platform_entry p ORDER BY p.seq DESC LIMIT 1) END"
    " AS platform_seq,"
    " (SELECT count(*) FROM hub.subscription_use u WHERE u.orgs ? %(org_text)s OR u.pool)"
    " + (SELECT count(*) FROM hub.credential c WHERE c.owner_id = %(org)s AND " + ORG_HELD + ") AS uses,"
    " GREATEST((SELECT max(u.set_at) FROM hub.subscription_use u WHERE u.orgs ? %(org_text)s OR u.pool),"
    " (SELECT max(c.updated_at) FROM hub.credential c WHERE c.owner_id = %(org)s AND " + ORG_HELD + "))"
    " AS uses_set_at,"
    " l.log_seq AS stored_log_seq, l.platform_seq AS stored_platform_seq, l.uses AS stored_uses,"
    " l.uses_set_at AS stored_uses_set_at, l.releases AS stored_releases, l.mac AS stored_mac,"
    " l.key_id AS stored_key_id"
    " FROM (SELECT 1) one LEFT JOIN hub.access_candidate_list l ON l.org_id = %(org)s AND l.platform = %(platform)s"
)
"""The list's current versions (the organization's log head, the platform log's head in the mode with the verified
platform state - without it neither the rule nor a verdict depends on that log -, the number and newest `set_at`
of the uses that name the organization or the pool, with the number and newest `updated_at` of the further programs'
subscriptions the organization holds, whose ownership is their release) and the stored ones (`stored_...`, none without
a list row) with the number of rows the list was written with and its MAC (`list_mac_of`). `n`: the one row's place, by
which it joins the first candidate (`READ`)."""
UNNAMED = f"CASE WHEN {ORG_HELD} THEN c.id = hub.subscription_unnamed(c.owner_id, c.kind) ELSE false END"
"""SQL over a record `c`: whether it is the further program's subscription of the organization that a form without a
record ID means (`shared.Shared.unnamed`)."""
VERSIONS = ("log_seq", "platform_seq", "uses", "uses_set_at")
"""The list's versions by their names in `HEAD`; the stored ones are `stored_<name>`."""
ROWS = (
    "SELECT a.credential_id, a.owner_id, a.named, a.pooled, a.verdict, a.author_key, a.mac,"
    " coalesce(c.version = a.record_version AND c.updated_at = a.record_updated_at AND c.owner_id = a.owner_id"
    " AND ((c.kind = 'claude_subscription' AND u.set_at = a.use_set_at)"
    " OR (" + ORG_HELD + " AND c.owner_id = a.org_id AND c.updated_at = a.use_set_at))"
    " AND a.key_id = %(key_id)s, false) AS current, "
    + DIGEST.format(c="c")
    + " AS digest, b.basis, c.kind, "
    + UNNAMED
    + " AS unnamed, coalesce(q.windows, 'null')::text AS windows, q.unreadable,"
    " q.fetched_at, q.device_id, row_number() OVER (ORDER BY c.updated_at DESC, a.credential_id DESC) AS n"
    " FROM hub.access_candidate a LEFT JOIN hub.credential c ON c.id = a.credential_id"
    " LEFT JOIN hub.subscription_use u ON u.credential_id = a.credential_id"
    " LEFT JOIN basis b ON b.owner_id = a.owner_id"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = a.credential_id"
    " WHERE a.org_id = %(org)s AND a.platform = %(platform)s"
)
"""Each row with whether its record and use are still the versions it was built from under the current key ID
(`current`; a further program's subscription is still held by the organization, its release), the digest of the
record's bytes, its owner's basis, its kind, whether a form without an ID means it (`UNNAMED`), the record's newest
reading - its windows as the text of their JSON, which `read` parses for all rows at once - and its place in the rule's
order of its releases (`n`, newest change first)."""
COLUMNS = (
    "credential_id",
    "owner_id",
    "named",
    "pooled",
    "verdict",
    "author_key",
    "mac",
    "current",
    "digest",
    "basis",
    "kind",
    "unnamed",
    "windows",
    "unreadable",
    "fetched_at",
    "device_id",
)
"""The columns of `ROWS` that `read` takes, in the order it takes them apart; the last four are the reading's."""
HEAD_WIDTH = 2 * len(VERSIONS) + 3
"""The columns of the list in a row of `READ`, before those of the candidate (`COLUMNS`): each version with its stored
one, then the stored number of releases, MAC and key ID."""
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
    + ") SELECT "
    + ", ".join(f"head.{name}, head.stored_{name}" for name in VERSIONS)
    + ", head.stored_releases, head.stored_mac, head.stored_key_id, "
    + ", ".join(f"found.{name}" for name in COLUMNS)
    + " FROM head FULL JOIN found ON found.n = head.n ORDER BY found.n"
)
"""The one statement of `read`: the organization's rows of its mode (`ROWS`), newest change first as the rule orders its
releases, with the list's versions (`HEAD`) on the first row alone - on every row they were a third of what a list of
1,000 candidates transferred (ADR-1191) -, and one row of the versions alone without any candidate."""
JUDGE = (
    "WITH asked(id) AS (SELECT unnest(%(ids)s::uuid[])), basis(owner_id, basis, epochs) AS ("
    + BASIS.format(owners="SELECT DISTINCT c.owner_id FROM hub.credential c JOIN asked USING (id)")
    + ") SELECT "
    + ", ".join(f"c.{name.strip()}" for name in IDENTITY_COLUMNS.split(","))
    + ", u.set_at, "
    + DIGEST.format(c="c")
    + " AS digest, b.basis, b.epochs, q.windows, q.unreadable, q.fetched_at, q.device_id"
    " FROM hub.credential c JOIN asked USING (id) LEFT JOIN hub.subscription_use u ON u.credential_id = c.id"
    " LEFT JOIN basis b ON b.owner_id = c.owner_id LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.kind = ANY(%(kinds)s::text[])"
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
    "INSERT INTO hub.access_candidate_list AS l (org_id, platform, log_seq, platform_seq, uses, uses_set_at,"
    " releases, mac, key_id, built_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id, platform) DO UPDATE SET log_seq = EXCLUDED.log_seq, platform_seq = EXCLUDED.platform_seq,"
    " uses = EXCLUDED.uses, uses_set_at = EXCLUDED.uses_set_at, releases = EXCLUDED.releases, mac = EXCLUDED.mac,"
    " key_id = EXCLUDED.key_id, built_at = EXCLUDED.built_at"
)
"""The list row with the versions its release set was read at and the number of its releases, under its MAC
(`list_mac_of`): written only when every release has a row that holds (`read`)."""
INCOMPLETE = "DELETE FROM hub.access_candidate_list WHERE org_id = %s AND platform = %s"
"""The list row of a release set some release of which has no row that holds (derived, owner's decision of
2026-12-22): without it the next read judges the set again (`read`)."""
OF_RECORD = (
    "SELECT a.org_id, a.platform FROM hub.access_candidate a WHERE a.credential_id = %(record)s"
    " UNION SELECT l.org_id, l.platform FROM hub.access_candidate_list l"
    " JOIN hub.subscription_use u ON u.credential_id = %(record)s AND (u.orgs ? l.org_id::text OR u.pool)"
    " UNION SELECT l.org_id, l.platform FROM hub.credential c JOIN hub.access_candidate_list l ON l.org_id = c.owner_id"
    " WHERE c.id = %(record)s AND " + ORG_HELD + " ORDER BY 1, 2"
)
"""The organizations and modes whose rows a write of the record or its use can change: those with a row of it, those
its use names (or reaches through the pool) that have a list, and the list of the organization that holds it as a
further program's subscription."""
PAGE = 500
"""The rows one statement of the job's discovery (`known`) reads at most: each statement reads one page along a key, so
its time does not grow with the number of lists or uses (ADR-1191: every statement within 100 ms, also a job's). One
statement over all of them crossed 100 ms at 1,000 uses (110.1 ms, tr-338c969c3cfa)."""
LISTS_FIRST = "SELECT l.org_id, l.platform FROM hub.access_candidate_list l ORDER BY 1, 2 LIMIT %(n)s"
LISTS_NEXT = (
    "SELECT l.org_id, l.platform FROM hub.access_candidate_list l"
    " WHERE (l.org_id, l.platform) > (%(org)s, %(platform)s) ORDER BY 1, 2 LIMIT %(n)s"
)
"""The lists there are, one page along their key after the last one read."""
USES_NEXT = (
    "SELECT u.credential_id, u.orgs FROM hub.subscription_use u"
    " WHERE u.credential_id > %(after)s ORDER BY u.credential_id LIMIT %(n)s"
)
"""The uses, one page along their key after the last one read; the organizations they name are read from `orgs`."""
ORGS_IN = "SELECT g.id FROM hub.org g WHERE g.id = ANY(%(ids)s)"
"""Which of the organizations a page of uses names exist."""
NO_USE = UUID(int=0)
"""The key before every use (`USES_NEXT`) and every organization (`HOLDERS_NEXT`): neither ID is ever the nil UUID."""
HOLDERS_NEXT = (
    "SELECT g.id, EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = g.id AND " + ORG_HELD + ")"
    " FROM hub.org g WHERE g.id > %(after)s ORDER BY g.id LIMIT %(n)s"
)
"""The organizations, one page along their key after the last one read, each with whether it holds a further program's
subscription (a probe of the index `credential_owner_kinds`)."""


def _org_ids(orgs: Any) -> set[UUID]:
    """The organization IDs of a use's `orgs` (a JSON array of texts); an entry that is no UUID names none."""
    found: set[UUID] = set()
    for value in orgs if isinstance(orgs, list) else []:
        try:
            found.add(UUID(str(value)))
        except ValueError:
            continue
    return found


def known(connection: Connection) -> list[tuple[UUID, bool]]:
    """What the job rebuilds, in order: every list there is, and both modes of every existing organization a use
    names or that holds a further program's subscription - read page by page (`PAGE`), so no statement reads more than
    one page."""
    found: set[tuple[UUID, bool]] = set()
    rows = connection.execute(LISTS_FIRST, {"n": PAGE}).fetchall()
    while rows:
        found.update((org, mode) for org, mode in rows)
        if len(rows) < PAGE:
            break
        org, mode = rows[-1]
        rows = connection.execute(LISTS_NEXT, {"org": org, "platform": mode, "n": PAGE}).fetchall()
    after = NO_USE
    while True:
        uses = connection.execute(USES_NEXT, {"after": after, "n": PAGE}).fetchall()
        named: set[UUID] = set()
        for _credential, orgs in uses:
            named |= _org_ids(orgs)
        if named:
            for (org,) in connection.execute(ORGS_IN, {"ids": sorted(named)}).fetchall():
                found.update(((org, False), (org, True)))
        if len(uses) < PAGE:
            break
        after = uses[-1][0]
    after = NO_USE
    while True:
        orgs = connection.execute(HOLDERS_NEXT, {"after": after, "n": PAGE}).fetchall()
        found.update((org, mode) for org, holds in orgs if holds for mode in (False, True))
        if len(orgs) < PAGE:
            break
        after = orgs[-1][0]
    return sorted(found)


@dataclass(frozen=True)
class Program:
    """A subscription of a further program's family the organization holds (`shared.ORG_PROGRAM`), with the hub's
    verdict of its record; `unnamed` as `shared.Shared.unnamed`."""

    id: UUID
    family: str
    unnamed: bool
    verdict: str


@dataclass(frozen=True)
class Prepared:
    """What `read` gives the decision of an organization: the releases, newest change first, each with its record's
    verdict (`verdicts`, in the same order), the newest readings by record (`store.readings_of`), the records whose
    token needs a login (`stale`, the keys as text) and the further programs' subscriptions the organization holds
    (`programs`, their readings in `readings`; none in the union of `admin_read`, which nothing asks for them).
    `stands`: every row and the list itself held, so the releases and readings are the ones of `READ` alone, and what
    was asked right after it (`read` with `ahead`) goes with them; no part of what the list says, so two results are
    equal without it."""

    releases: list[Release]
    verdicts: list[str]
    readings: dict[UUID, dict[str, Any]]
    stale: set[str]
    programs: list[Program] = field(default_factory=list)
    stands: bool = field(default=False, compare=False)


def _held_programs(connection: Connection, org: UUID) -> dict[UUID, tuple[str, bool]]:
    """The further programs' subscriptions the organization holds, by ID: the kind and whether a form without an ID
    means it, the first of the kind in the order of the rule (`ORG_PROGRAM`)."""
    rows = connection.execute(ORG_PROGRAM, ([str(org)], PROGRAM_KINDS)).fetchall()
    first: dict[str, UUID] = {}
    for record, _owner, kind in rows:
        first.setdefault(str(kind), record)
    return {record: (str(kind), first[str(kind)] == record) for record, _owner, kind in rows}


def _programs(held: Mapping[UUID, tuple[str, bool]], verdicts: Mapping[UUID, str]) -> list[Program]:
    """`Prepared.programs` of the records `held` (`_held_programs`) with their verdicts, by ID."""
    return [
        Program(record, ORG_PROGRAM_FAMILIES[kind], unnamed, verdicts[record])
        for record, (kind, unnamed) in sorted(held.items())
    ]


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


def list_mac_of(key: VerdictKey, platform: bool, org: UUID, versions: tuple[Any, ...], releases: int) -> bytes:
    """The MAC of a list row (ADR-1963 section 2): HMAC-SHA256 under the hub's key over the key ID, the mode, the
    organization, its versions (`VERSIONS`, each as text, none as empty) and the number of its releases, each prefixed
    with its length - a database writer cannot change the list's versions or remove one of its rows unseen."""
    texts = [
        "" if value is None else value.isoformat() if isinstance(value, datetime) else str(value) for value in versions
    ]
    parts = [org.bytes, *(text.encode("ascii") for text in texts), str(releases).encode("ascii")]
    message = _prefix(key.key_id, platform) + b"".join(_part(part) for part in parts)
    return hmac.digest(key.secret, b"list" + message, "sha256")


@lru_cache(maxsize=8)
def _prefix(key_id: str, platform: bool) -> bytes:
    """The key ID and the mode of `mac_of`, each prefixed with its length, made once per key and mode."""
    return _part(key_id.encode("ascii")) + _part(b"1" if platform else b"0")


def current(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    *,
    admin: Sequence[UUID] = (),
) -> Prepared:
    """The releases and verdicts judged in the request, as the decision judged them before ADR-1963: without the key,
    and for an admin's private organization `org` served for the organizations `admin` as well (ADR-1907), whose
    candidates have no prepared list yet; `released_in` with `private` then holds the volume bound itself."""
    orgs = [str(org), *(str(other) for other in admin)]
    releases = released_in(connection, orgs, platform, private=str(org) if admin else None)
    ids = [release.id for release in releases]
    held = {} if admin else _held_programs(connection, org)
    pairs = [*((release.id, release.owner) for release in releases), *((record, org) for record in held)]
    verdicts = verdict_rule.of_records(connection, pairs, platform, kinds=verdict_rule.KINDS)
    stale = _needs(connection, ids)
    readings = readings_of(connection, [*ids, *held])
    return Prepared(releases, [verdicts[record] for record in ids], readings, stale, _programs(held, verdicts))


def _needs(connection: Connection, ids: list[UUID]) -> set[str]:
    """The records among `ids` whose token needs a login, by the decision's one rule (`access.NEEDS_LOGIN`)."""
    return _needs_sent(connection, ids)()


def _needs_sent(connection: Connection, ids: list[UUID]) -> Callable[[], set[str]]:
    """`_needs` in two steps (as `limits.rate_limited_sent`): sent now, read by the call of the result."""
    from agent_hub.models import access  # noqa: PLC0415 - access imports this module

    if not ids:
        return set
    answer = connection.execute(access.NEEDS_LOGIN, (ids,))
    return lambda: {row[0] for row in answer.fetchall()}


def platform_granted(platform: PlatformState | None, org: UUID) -> tuple[str, ...]:
    """The organization as `Release.pooled` names it when the verified platform log grants it the operator's
    subscriptions (`released_in`), else none."""
    return (str(org),) if platform is not None and platform.operator_subscribed(str(org)) else ()


Held = tuple[Release, str, "dict[str, Any] | None"]
"""A release whose row holds or was just judged: its verdict and its newest reading."""


def _stored_list(head: Sequence[Any], key: VerdictKey, *, mode: bool, org: UUID) -> tuple[Any, ...] | None:
    """The versions and the count of the organization's list row from the first columns of `READ`, None without a row
    whose MAC holds."""
    found = tuple(head[1 : 2 * len(VERSIONS) : 2])
    releases, mac, key_id = head[2 * len(VERSIONS) :]
    if found[VERSIONS.index("uses")] is None or key_id != key.key_id:
        return None
    if not hmac.compare_digest(list_mac_of(key, mode, org, found, releases), bytes(mac)):
        return None
    return (*found, releases)


def _held_rows(
    found: list[Any], key: VerdictKey, *, mode: bool, named: tuple[str, ...], pooled: tuple[str, ...]
) -> dict[UUID, Held]:
    """The rows of `READ` that hold by record: release, verdict and reading, in the rule's order. A row that does not
    hold, or whose MAC does not, is left out."""
    held: dict[UUID, Held] = {}
    # one JSON text of all windows: parsing each row's own text took twice the time
    texts = json.loads("[" + ",".join([row[-4] for row in found]) + "]")
    for row, windows in zip(found, texts, strict=True):
        record, owner, is_named, is_pooled, verdict, author_key, row_mac, holds, digest, basis = row[HEAD_WIDTH:-6]
        if not holds or basis is None:
            continue
        mac = mac_of(key, mode, record, owner, verdict, digest, author_key, basis)
        if not hmac.compare_digest(mac, bytes(row_mac)):
            continue
        release = Release(record, owner, row[-6], named if is_named else (), pooled if is_pooled else ())
        _text, unreadable, fetched_at, device = row[-4:]
        reading = None if fetched_at is None else further_reading(windows, unreadable, fetched_at, device)
        held[record] = (release, verdict, reading)
    return held


def read(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    key: VerdictKey | None,
    *,
    needs: bool = True,
    store: bool = True,
    ahead: Callable[[list[UUID], list[UUID]], None] | None = None,
) -> Prepared:
    """The organization's releases with their verdicts, readings and need marks from its prepared rows of the mode of
    `platform` (with the verified platform state or without), every row that does not hold judged again and written
    (module docstring); without `key` judged in the request (`current`). The list row is written only when every
    release of the set has a row that holds afterwards; else it is removed, so the next read judges the set again.
    `needs` false leaves the need marks to the caller (`admin_read` reads them once for every list it merges). `store`
    false writes no row: for a caller whose transaction takes the audit lock only later (the choice of a new task's
    program, `agent_hub.agents.choice`) - a decision writes these rows while it holds that lock, so a row written
    before it would let the two wait for each other.
    `ahead` gets the records of the releases among the rows (none of a further program's subscriptions) and their
    owners before a row is checked: what the caller asks the database for them it sends then, and the statement of
    the need marks is sent as well, so within a pipeline (`agent_hub.operations.register`) the database answers while
    the MACs are checked here (ADR-1191). These answers count only when every row and the list hold
    (`Prepared.stands`). Else the releases, and the readings of the ones judged anew, are read after them: a report
    of a quota that commits in between moves a reading and its need mark together, and the new reading with the old
    mark would let an expired subscription serve. So the need marks are read again then, and the caller asks again as
    well."""
    if key is None:
        return current(connection, org, platform)
    mode = platform is not None
    params = {"org": org, "org_text": str(org), "platform": mode, "key_id": key.key_id}
    # plain rows, taken apart by place: a dict per candidate is a measurable part of the decision (ADR-1191), and so
    # is the text of its IDs, digests and times: they come in the binary format
    rows = connection.execute(READ, params, binary=True).fetchall()
    head = rows[0][:HEAD_WIDTH]
    versions = tuple(head[: 2 * len(VERSIONS) : 2])
    stored = _stored_list(head, key, mode=mode, org=org)
    # the first column of a candidate is its record: a single row of the versions alone has none
    found = rows if rows[0][HEAD_WIDTH] is not None else []
    # the rows of a further program's subscriptions, by the kind and `unnamed` before the four of the reading
    programs = {row[HEAD_WIDTH]: (row[-6], row[-5]) for row in found if row[-6] in ORG_PROGRAM_FAMILIES}
    first = [row for row in found if row[-6] not in ORG_PROGRAM_FAMILIES] if programs else found
    order = [row[HEAD_WIDTH] for row in first]
    marks = _needs_sent(connection, order) if needs else set
    if ahead is not None and first:
        ahead(order, [row[HEAD_WIDTH + 1] for row in first])
    named = (str(org),)
    held = _held_rows(found, key, mode=mode, named=named, pooled=platform_granted(platform, org))
    moved = len(held) < len(found) or stored != (*versions, len(found))
    releases = released_in(connection, [str(org)], platform) if moved else [held[record][0] for record in order]
    if moved:
        programs = _held_programs(connection, org)
    # every subscription of the list: a further program's one is released to the organization by its ownership
    listed = [*releases, *(Release(record, org, kind, named, ()) for record, (kind, _unnamed) in programs.items())]
    asked = [
        release
        for release in listed
        if (kept := held.get(release.id)) is None
        or (kept[0].owner, bool(kept[0].named), bool(kept[0].pooled))
        != (release.owner, bool(release.named), bool(release.pooled))
    ]
    judged, written = (
        _judge(connection, org, asked, platform=platform, key=key, now=now, store=store) if asked else ({}, set())
    )
    verdicts, readings = {}, {}
    for release in listed:
        _release, verdict, reading = judged.get(release.id) or held[release.id]
        verdicts[release.id] = verdict
        if reading is not None:
            readings[release.id] = reading
    if moved and store:
        connection.execute(GONE, (org, mode, [release.id for release in listed]))
        if all(release.id in written or release.id not in judged for release in listed):
            mac = list_mac_of(key, mode, org, versions, len(listed))
            connection.execute(LIST, (org, mode, *versions, len(listed), mac, key.key_id, now))
        else:
            connection.execute(INCOMPLETE, (org, mode))
    ids = [release.id for release in releases]
    stale = marks() if not moved else _needs(connection, ids) if needs else set()
    ordered = [verdicts[record] for record in ids]
    return Prepared(releases, ordered, readings, stale, _programs(programs, verdicts), stands=not moved)


def admin_read(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    now: datetime,
    key: VerdictKey | None,
    *,
    admin: Sequence[UUID],
    store: bool = True,
) -> Prepared:
    """The candidates of an admin's private organization `org` served for the organizations `admin` (ADR-1907; ADR-1963
    section 1a), from the prepared lists of `org` and of each of `admin` (`read`): the rule over several organizations
    gives each release the organizations of them it names and the ones the pool reaches through it (`released_in`),
    so the release set over all of them is the union of their lists, each release once with the organizations of
    every list that holds it. A row's verdict is bound to its record, owner and mode, not to an organization (`mac_of`),
    so the same record holds the same verdict in every list. The union is ordered by record ID, newest first: the
    decision orders its candidates by key (`agent_hub.models.access.candidates`), so this order decides nothing.

    The volume bound of ADR-1907 section 7a is held on the set served: the lists are read first, then the candidates
    over `org` and `admin` are counted (`shared.admin_within_bound`), so a release committed after the reading of the
    rule's organizations that pushes the count over the bound is either in the lists read and counted, or not served;
    above the bound - or when the union alone holds more releases than the bound - only `org`'s own list is served
    (fail closed, logged `admin_private_closed`), as `released_in` with `private` does. The need marks are read once for
    the set served (`_needs`). Without `key` everything is judged in the request (`current` with `admin`). `store` as
    `read` takes it."""
    if key is None:
        return current(connection, org, platform, admin=admin)
    others = sorted(set(admin) - {org}, key=str)
    own = read(connection, org, platform, now, key, needs=False, store=store)
    lists = [own, *(read(connection, other, platform, now, key, needs=False, store=store) for other in others)]
    named: dict[UUID, set[str]] = {}
    pooled: dict[UUID, set[str]] = {}
    owners: dict[UUID, UUID] = {}
    kinds: dict[UUID, str] = {}
    verdicts: dict[UUID, str] = {}
    readings: dict[UUID, dict[str, Any]] = {}
    for prepared in lists:
        for release, verdict in zip(prepared.releases, prepared.verdicts, strict=True):
            owners.setdefault(release.id, release.owner)
            kinds.setdefault(release.id, release.kind)
            verdicts.setdefault(release.id, verdict)
            named.setdefault(release.id, set()).update(release.named)
            pooled.setdefault(release.id, set()).update(release.pooled)
        readings.update(prepared.readings)
    ids = sorted(owners, key=lambda record: record.bytes, reverse=True)
    orgs = [str(org), *(str(other) for other in others)]
    if not admin_within_bound(connection, str(org), orgs, served=len(ids)):
        mine = [release.id for release in own.releases]
        return Prepared(own.releases, own.verdicts, own.readings, _needs(connection, mine))
    releases = [
        Release(record, owners[record], kinds[record], tuple(sorted(named[record])), tuple(sorted(pooled[record])))
        for record in ids
    ]
    return Prepared(
        releases,
        [verdicts[record] for record in ids],
        {record: readings[record] for record in ids if record in readings},
        _needs(connection, ids),
    )


def _judge(
    connection: Connection,
    org: UUID,
    releases: list[Release],
    *,
    platform: PlatformState | None,
    key: VerdictKey,
    now: datetime,
    store: bool = True,
) -> tuple[dict[UUID, Held], set[UUID]]:
    """The verdicts of `releases` through the current path (`verdict.judged`, the record read once with what its row
    binds, `JUDGE`), each with its reading and written as its row under the hub's key; and the releases whose row was
    written. A record the hub does not hold as the release's owner's subscription is `unverifiable` and gets no row. A
    row is written only when the basis of its owner did not move while its verdict was made (`OWNERS_BASIS` read
    again) and, in the mode with the verified platform state, while that state is the one at the log's head (`_write`):
    a release without a row leaves its list incomplete (`read`). `store` false writes none."""
    asked = {
        "ids": [release.id for release in releases],
        "kinds": sorted(verdict_rule.KINDS),
        "platform": platform is not None,
    }
    rows = connection.execute(JUDGE, asked).fetchall()
    by_id = {row[0]: row for row in rows}
    width = len(IDENTITY_COLUMNS.split(","))
    found: dict[UUID, Held] = {}
    writers: dict[UUID, verdict_rule.Writers] = {}
    written = []
    for release in releases:
        row = by_id.get(release.id)
        identity = None if row is None else identity_of(row[:width])
        if row is None or identity is None or identity.owner.id != release.owner:
            found[release.id] = (release, verdict_rule.UNVERIFIABLE, None)
            continue
        use_set, digest, basis, epochs, windows, unreadable, fetched_at, device = row[width:]
        if identity.kind in ORG_PROGRAM_FAMILIES:
            # its ownership is its release: the version of the release is the record's own (`ROWS`)
            use_set = identity.updated_at
        owner = identity.owner.id
        if owner not in writers:
            writers[owner] = verdict_rule.Writers(connection, owner, platform, org=identity.owner.kind == ORG)
        verdict, author_key = verdict_rule.judged(identity, set(epochs or []), writers[owner])
        reading = None if fetched_at is None else further_reading(windows, unreadable, fetched_at, device)
        found[release.id] = (release, verdict, reading)
        if use_set is not None and basis is not None and (release.named or release.pooled):
            written.append((release, identity, use_set, digest, bytes(basis), verdict, author_key))
    stored = _write(connection, org, platform, key=key, now=now, written=written) if written and store else set()
    return found, stored


PLATFORM_HEAD = "SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1"


def _write(
    connection: Connection,
    org: UUID,
    platform: PlatformState | None,
    *,
    key: VerdictKey,
    now: datetime,
    written: list[Any],
) -> set[UUID]:
    """The rows of `_judge`'s verdicts whose owner's basis did not move while they were made; with the verified
    platform state only while it is the state at the platform log's head (the verdicts of that mode depend on it). The
    releases whose row was written."""
    mode = platform is not None
    if platform is not None:
        head = connection.execute(PLATFORM_HEAD).fetchone()
        if head is None or (int(head[0]), str(head[1])) != (platform.seq, platform.head):
            return set()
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
    return {value[2] for value in values}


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
    """The lists a write of `record` or of its use can change (`OF_RECORD`), built again in the caller's transaction:
    the notification worker's after the write's answer (`after_answer`)."""
    return _rebuild(connection, OF_RECORD, {"record": record}, now)


def rebuild_owners(connection: Connection, owners: list[UUID], now: datetime) -> int:
    """The lists a new epoch of the owners' `CK` or a rotation of their records moves (`OF_OWNERS`), built again in the
    caller's transaction: the notification worker's after the write's answer (`after_answer`)."""
    return _rebuild(connection, OF_OWNERS, {"owners": owners}, now)


def rebuild_org_log(connection: Connection, org: UUID, now: datetime) -> int:
    """The lists an entry of the organization's membership log moves (`OF_ORG_LOG`), built again in the caller's
    transaction: the notification worker's after the append's answer (`after_answer`)."""
    return _rebuild(connection, OF_ORG_LOG, {"org": org}, now)


def rebuild_platform(connection: Connection, state: PlatformState, now: datetime) -> int:
    """The lists a platform log entry moves (`OF_PLATFORM`), built again in the caller's transaction with the verified
    state at the log's head: the notification worker's after the append's answer (`after_answer`)."""
    return _rebuild(connection, OF_PLATFORM, {}, now, state)


SIGNAL = "access.candidate_rows"
"""The internal signal of a committed write that moved prepared lists (ADR-1963 section 2, decided by the coordinator
on 2026-12-22): `record` a write of that subscription record or of its use, `org` an entry of that organization's
membership log, `owner` a new epoch of that owner's `CK` or a rotation of its records, `platform` a platform log
entry."""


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
            if "record" in ids:
                return rebuild_record(connection, UUID(str(ids["record"])), now)
            state = platform_state(connection, context.config.platform_root_key)
            return 0 if state is None else rebuild_platform(connection, state, now)
    except Exception as error:  # the job rebuilds what the worker could not
        LOG.warning("access.candidate_rows signal_failed ids=%s error=%s", sorted(ids), type(error).__name__)
        return 0


def rebuild(
    connect: Callable[[], AbstractContextManager[Connection]], root_key: bytes, key: VerdictKey, now: datetime
) -> int:
    """The job `access.candidate_rows` (module docstring): `read` for every list and for both modes of every
    organization a use names or that holds a further program's subscription (`known`), each in a transaction of its own,
    which builds what does not hold. A failure of one organization is logged by its kind and leaves the others to it;
    the mode with the verified platform state only while there is one. The number of lists read."""
    with connect() as connection:
        targets = known(connection)
    done = 0
    for org, mode in targets:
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
