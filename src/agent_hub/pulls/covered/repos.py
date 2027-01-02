"""Which repositories are covered beside the core repositories (`hub.covered_repo`, ADR-4518).

The job `pulls.covered_repos` runs every minute (`run_job`). Per organization with an answer of GitHub on what its
installations reach (`hub.installation_reach`):

1. **Owners** (`owners_of`): the owners of the active owner webhooks (`hub.github_hook`, kind `owner`) of which the
   organization's installations reach a repository. A webhook names no organization, so an owner no installation reaches
   belongs to the organization of the hub's own scope (`agent_hub.github_access.scope_of`).
2. **Names of deliveries** (`note`): the repositories the stored deliveries of these webhooks name, read by a cursor
   (`hub.covered_cursor`) in batches of `BATCH`. One no installation reaches gets a row `not_installed`; one GitHub says
   was deleted is retired, and one the hub had no row of gets a retired row that keeps the deletion (`SEEN_NEW`).
   The delivery also names GitHub's ID of the repository: a name whose ID is reached, listed or
   delivered later under another name is an old name of that repository, and is retired (`_take_names`).
3. **The set** (`settle`): every reached repository of these owners that is no listed core repository is `covered`, or
   `archived` by GitHub's word. A core repository keeps its own reader and is `retired` here in the same pass.
   GitHub's word of the archive comes at once with its `repository` delivery (`delivery.repository_told`); this pass
   compares it with the list of the installations as the safety net and never lets an older list undo it (`_with`).

Only a complete answer of this process takes a repository away (`Reach.complete`): a failed ask, an answer that may lack
an installation and an empty one take nothing. No row is ever deleted. A row that is `retired` or `not_installed` is
covered again only by an answer of GitHub newer than what took it out (`_state`).

A repository of any other owner is kept while an open pull request in it is one the platform created
(`Cover.created`, `agent_hub.pulls.covered.created`, ADR-4675): `only_created` where no owner webhook covers it.

4. **Outside the figures** (`shown.keep_outside`): for every organization with a pull requests page the pass stores how
   many repositories the hub cannot read and how many covered ones it has not read completely yet, and the first of each
   by name with the reason, on the organization's row of `hub.covered_cursor`. A request reads that one row and counts
   and lists no repository itself (ADR-1191).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.pulls import shown
from agent_hub.pulls.covered import created, store
from agent_hub.pulls.sync import new_id
from agent_hub.webhooks.deliveries import MAX_BIGINT

LOG = logging.getLogger("agent_hub.pulls")
PASS_SECONDS = 60.0
BATCH = 500
"""Stored deliveries one statement of `note` reads."""
BATCHES = 40
"""Batches of `note` per pass: 20,000 deliveries a minute, so the deliveries of weeks are taken over within the hour."""
WRITE = 500
"""Repositories one statement of `settle` writes."""
STALE_SECONDS = 600
"""A read older than this, or than twice the repository's own interval where that is longer, is not current."""
COVERED, ARCHIVED, NOT_INSTALLED, FORBIDDEN, RETIRED = "covered", "archived", "not_installed", "forbidden", "retired"
UNREADABLE = (ARCHIVED, NOT_INSTALLED, FORBIDDEN)
UNREACHED = (RETIRED, NOT_INSTALLED)
"""The states a delivery may give a repository no installation reaches (`_take_names`)."""

UNLISTED: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = c.org_id AND r.full_name = c.full_name"
    " AND r.unlisted_at IS NULL)"
)
"""That the covered repository `c` is no listed core repository: one that became a core repository is counted by its own
rows at once, also before the next pass retires it here."""
COUNTABLE: LiteralString = (
    "SELECT c.full_name, c.id, c.reconciled_at IS NOT NULL AND c.incomplete_since IS NULL AND c.read_error IS NULL"
    " AND c.read_failure IS NULL"
    " AND c.reconciled_at >= %(now)s - make_interval(secs => GREATEST(%(stale)s, 2 * c.interval_seconds))"
    " FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.state = 'covered' AND NOT c.only_created AND "
    + UNLISTED
    + " ORDER BY c.full_name"
)
"""Its age is that of the newest complete reconciliation (`reconciled_at`), never that of a read GitHub answered
(`read_at`): an answered list or one answered pull request says nothing of the pull requests still to read."""
UNREADABLE_MAX = 500
"""The repositories `unreadable` names at most: `maxItems` of `unreadable` in the contracts of `open-counts` and
`states`."""
NOT_READ: LiteralString = (
    "SELECT c.full_name, c.state FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.state = ANY(%(states)s)"
    " AND c.read_failure IS DISTINCT FROM 'not_configured' AND " + UNLISTED + " ORDER BY c.full_name LIMIT %(limit)s"
)
"""Without one that lacks no installation but a reader of this hub (`created.READERLESS`): `not_installed` would be
wrong, and the repository says so itself among those of `GET /v1/orgs/{org}/pulls/states`."""
NOT_READ_YET, READ_FAILING, BUDGET_PAUSE = "not_read_yet", "read_failing", "budget_pause"
PENDING_MAX = 1000
"""The repositories `pending` names at most: `maxItems` of `pending` in the same contracts."""
PENDING: LiteralString = (
    "SELECT c.full_name, CASE WHEN c.read_failure IS NULL THEN 'not_read_yet'"
    " WHEN c.read_failure = 'rate_limited' THEN 'budget_pause' ELSE 'read_failing' END"
    " FROM hub.covered_repo c WHERE c.org_id = %(org)s AND c.state = 'covered' AND c.reconciled_at IS NULL"
    " AND NOT c.only_created AND " + UNLISTED + " ORDER BY c.full_name LIMIT %(limit)s"
)
TOTALS: LiteralString = (
    "SELECT count(*) FILTER (WHERE c.state = ANY(%(states)s) AND c.read_failure IS DISTINCT FROM 'not_configured'),"
    " count(*) FILTER (WHERE c.state = 'covered' AND c.reconciled_at IS NULL AND NOT c.only_created)"
    " FROM hub.covered_repo c"
    " WHERE c.org_id = %(org)s AND c.state <> 'retired' AND " + UNLISTED
)
"""How many repositories `NOT_READ` and `PENDING` would name without their bounds."""


def countable(connection: Any, org_id: UUID, now: datetime) -> list[tuple[str, UUID, bool]]:
    """The covered repositories of the organization whose pull requests count, by name: the name, the row's ID and
    whether its count is current - read without an error, no pull request of GitHub's list still to store
    (`store.write_incomplete`), and its newest complete reconciliation not older than `STALE_SECONDS` or twice its
    interval."""
    rows = connection.execute(COUNTABLE, {"org": org_id, "now": now, "stale": STALE_SECONDS}).fetchall()
    return [(str(name), cast(UUID, repo), bool(current)) for name, repo, current in rows]


def unreadable(connection: Any, org_id: UUID) -> list[tuple[str, str]]:
    """The first `UNREADABLE_MAX` repositories of the covered owners the hub does not read, by name, each with its
    reason (`UNREADABLE`); `totals` says how many there are."""
    asked = {"org": org_id, "states": list(UNREADABLE), "limit": UNREADABLE_MAX}
    return [(str(name), str(reason)) for name, reason in connection.execute(NOT_READ, asked).fetchall()]


def pending(connection: Any, org_id: UUID) -> list[tuple[str, str]]:
    """The first `PENDING_MAX` covered repositories of which the hub never read every open pull request yet, by name,
    each with its reason: `READ_FAILING` while the newest read failed, `BUDGET_PAUSE` while the budget of its
    installation holds the reader (`store.write_paused`), else `NOT_READ_YET`; `totals` says how many there are."""
    rows = connection.execute(PENDING, {"org": org_id, "limit": PENDING_MAX}).fetchall()
    return [(str(name), str(reason)) for name, reason in rows]


def totals(connection: Any, org_id: UUID) -> tuple[int, int]:
    """How many repositories of the covered owners the hub does not read, and how many covered ones it never read
    completely yet: the numbers of all of them, whatever `unreadable` and `pending` name."""
    unread, waiting = connection.execute(TOTALS, {"org": org_id, "states": list(UNREADABLE)}).fetchone()
    return int(unread), int(waiting)


@dataclass(frozen=True)
class Reach:
    """What the installations of an organization reach, by GitHub's last answer."""

    org_id: UUID
    repos: frozenset[str]
    read_at: datetime
    complete: bool = False
    """Whether that answer names every repository, so one it does not name is not reached."""


OWNERS: LiteralString = (
    "SELECT DISTINCT owner FROM hub.github_hook WHERE kind = 'owner' AND (retired_at IS NULL OR retired_at > %s)"
)
REACHES: LiteralString = "SELECT org_id, repos, read_at FROM hub.installation_reach WHERE read_at IS NOT NULL"
LISTED: LiteralString = (
    "SELECT full_name, github_id FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND full_name IS NOT NULL"
)


def owner_of(name: str) -> str:
    return name.partition("/")[0]


def owners_of(active: Iterable[str], reaches: Collection[Reach], org_id: UUID, home: str | None) -> frozenset[str]:
    """The covered owners of the organization (module docstring); `home` is the organization of the hub's scope."""
    by_org = {reach.org_id: {owner_of(name) for name in reach.repos} for reach in reaches}
    reached = set().union(*by_org.values())
    own = by_org.get(org_id, set())
    return frozenset(owner for owner in active if owner in own or (owner not in reached and str(org_id) == home))


@dataclass(frozen=True)
class Cover:
    """What one pass knows of an organization."""

    reach: Reach
    active: frozenset[str]
    """The owners of every active owner webhook."""
    owners: frozenset[str]
    """Those of them this organization covers (`owners_of`)."""
    listed: frozenset[str]
    """Its listed core repositories."""
    listed_ids: frozenset[int] = frozenset()
    """GitHub's IDs of them, as far as the hub knows them."""
    created: frozenset[str] = frozenset()
    """The repositories with an open pull request the platform created (`created.names`): kept without a webhook and
    without an installation as well (ADR-4675)."""
    read: bool = True
    """Whether the reader reads for this organization, the one of the hub's scope. In any other one a repository of
    `created` is `not_installed`: nothing would ever read it (`created.READERLESS` says why)."""


# ------------------------------------------------------------------------------------------- the names of deliveries

NAMED: LiteralString = (
    "WITH part AS MATERIALIZED (SELECT r.seq, r.hook_id, r.event, r.action, r.repository, r.received_at"
    " FROM hub.github_delivery_raw r WHERE r.seq > %(after)s ORDER BY r.seq LIMIT %(limit)s),"
    " newest AS (SELECT p.repository, max(p.seq) AS seq, max(p.received_at) AS received_at,"
    " (array_agg(p.action ORDER BY p.seq DESC) FILTER (WHERE p.event = 'repository'))[1]"
    " IS NOT DISTINCT FROM 'deleted' AS deleted"
    " FROM part p JOIN hub.github_hook h ON h.id = p.hook_id AND h.kind = 'owner'"
    " WHERE p.repository IS NOT NULL GROUP BY p.repository)"
    " SELECT (SELECT max(seq) FROM part), (SELECT count(*) FROM part),"
    " (SELECT coalesce(jsonb_agg(jsonb_build_array(n.repository, n.seq, n.received_at, n.deleted)), '[]')"
    " FROM newest n)"
)
"""One batch of the stored deliveries after the cursor: its last `seq`, its size, and each repository an owner webhook
named with the `seq` and time of its newest delivery and whether GitHub deleted it: its newest `repository` event says
so, whatever deliveries of a check or a push came after it."""
READ = 8
BODY_MAX = 256 * 1024
"""The stored bodies one statement reads at most, and the longest one it reads: 2 MiB together. A repository whose
newest delivery is longer gets its ID from a later one, and until then the hub does not know it (`_named`)."""
BODIES: LiteralString = (
    "SELECT seq, body FROM hub.github_delivery_raw WHERE seq = ANY(%(seqs)s::bigint[]) AND size <= %(most)s"
)
CURSOR: LiteralString = (
    "INSERT INTO hub.covered_cursor AS k (org_id, seq) VALUES (%(org)s, %(last)s)"
    " ON CONFLICT (org_id) DO UPDATE SET seq = EXCLUDED.seq WHERE k.seq = %(after)s RETURNING k.seq"
)
"""Move the cursor of the organization from `after`, the place the batch was read after, to `last`, the last delivery
of the batch; a row where it moved, none where the cursor is no longer at `after`.

A batch is read without a lock, so another hub can take the same deliveries, or later ones, and commit before this
one writes. What this batch decided is then older than the rows: it read a name as delivered and not deleted where the
other hub retired it for a deletion that came later, and would bring the name back with the cursor already past the
deletion. So the batch moves the cursor first, under the locks of the rows it holds (`note`, `_hold`), and only from
the place it read after: where the cursor stands elsewhere the batch is stale and writes nothing. The statement holds
the organization's row until the batch commits, so of two hubs with the same batch the second one waits here and then
finds the cursor moved."""
SEEN_NEW: LiteralString = (
    "INSERT INTO hub.covered_repo AS c (id, org_id, full_name, github_id, state, due_at, first_seen_at, read_at,"
    " delivery_seq) SELECT v.id, %(org)s, v.name, v.github_id, v.state, %(now)s, %(now)s, v.at, v.seq"
    " FROM jsonb_to_recordset(%(rows)s) AS v(id uuid, name text, github_id bigint, state text, at timestamptz,"
    ' seq bigint) ORDER BY v.name COLLATE "C" ON CONFLICT ON CONSTRAINT covered_repo_name DO NOTHING'
)
"""Add the rows of the names of a batch the hub has no row of, in the order of the names. It takes no lock of a row
that exists, and its transaction does nothing else (`add_seen`, as `ADDED` for the set). The row of a name no
installation reaches says the delivery its ID was read from (`delivery_seq`, `_take_names`).

A name GitHub deleted gets its row here too, `retired` and with the time of the deletion as the time GitHub was last
heard of it (`at`, `_deleted`): the row is what keeps the deletion. Another hub that read an older batch, in which the
name was new and not deleted yet, may add its row of that name late, after this batch moved the cursor past the
deletion. It then finds this row and adds nothing, where it would otherwise leave a row `not_installed` that no later
batch retires."""
SEEN: LiteralString = (
    "UPDATE hub.covered_repo c SET state = v.state,"
    " github_id = CASE WHEN v.github_id IS NULL AND c.github_id = v.was THEN NULL"
    " ELSE coalesce(v.github_id, c.github_id) END, delivery_seq = coalesce(v.seq, c.delivery_seq)"
    " FROM jsonb_to_recordset(%(rows)s) AS v(id uuid, github_id bigint, state text, seq bigint, was bigint)"
    " WHERE c.id = v.id AND c.state IN ('retired', 'not_installed')"
)
"""What a batch says of names the hub has a row of, in the rows the batch holds already, by their IDs (`note`,
`_hold`): it adds no row, so no writer of a new name waits for the batch, and it takes no row the batch does not
hold. With the ID it writes the delivery the batch read it from (`seq`; a row the batch read no body for keeps its
own).

An ID the batch does not know leaves the row's, with one exception: `was` names the ID the batch found the row with
and can no longer say of the name (`_take_names`). The row loses that ID, unless another writer gave it a different
one since the batch read it."""
DELETED: LiteralString = (
    "UPDATE hub.covered_repo u SET state = 'retired', read_at = GREATEST(u.read_at, v.at)"
    " FROM jsonb_to_recordset(%(rows)s) AS v(id uuid, at timestamptz) WHERE u.id = v.id AND u.state <> 'retired'"
)
"""The repositories GitHub deleted are retired, in the rows the batch holds already, by their IDs (`note`, `_hold`).

By the ID and never by the name: a row of a deleted name that another writer adds after the batch took its rows
(`created.KEEP_NEW_REPO`, or another hub's `add_seen` of an older batch) is none the batch holds. A statement that went
by the names would find it and take it while the batch holds rows of later names, out of the order of the names, and
wait for a writer that holds it and waits for one of those. The batch writes nothing then and leaves its cursor where
it is (`note`): the next pass reads the same deliveries, holds that row with the others and retires it."""
KNOWN_NAMES: LiteralString = "SELECT c.full_name FROM hub.covered_repo c WHERE c.org_id = %s AND c.full_name = ANY(%s)"
"""Those of some names the hub has a row of (`_deleted`)."""


def _delivered(connection: Any, cover: Cover) -> tuple[int, Any, int, list[tuple[str, int, Any, bool]]]:
    """The batch of stored deliveries after the cursor: the `seq` it was read after, its last `seq`, its size, and
    what it names of the covered owners (`NAMED`)."""
    org_id = cover.reach.org_id
    row = connection.execute("SELECT seq FROM hub.covered_cursor WHERE org_id = %s", (org_id,)).fetchone()
    after = 0 if row is None else int(row[0])
    last, size, names = connection.execute(NAMED, {"after": after, "limit": BATCH}).fetchone()
    found = [(name, int(seq), at, bool(gone)) for name, seq, at, gone in names if owner_of(name) in cover.owners]
    return after, last, int(size), found


def _unreached(cover: Cover, found: Iterable[tuple[str, int, Any, bool]]) -> dict[str, int]:
    """The names of a batch no installation reaches that GitHub did not delete, each with its newest `seq`."""
    reach = cover.reach
    return {
        name: seq for name, seq, _at, gone in found if not gone and name not in reach.repos and name not in cover.listed
    }


def _gone(found: Iterable[tuple[str, int, Any, bool]]) -> dict[str, Any]:
    """The names of a batch GitHub deleted, each with the time the hub received its newest delivery."""
    return {name: at for name, _seq, at, gone in found if gone}


def _deleted(connection: Any, org_id: UUID, gone: Mapping[str, Any], now: datetime) -> list[dict[str, Any]]:
    """The rows to add of the deleted names `gone` the hub has no row of (`SEEN_NEW`): `retired`, each with the time
    of its deletion. No statement where the batch names no deletion."""
    if not gone:
        return []
    known = {str(row[0]) for row in connection.execute(KNOWN_NAMES, (org_id, sorted(gone))).fetchall()}
    return [
        {"id": new_id(now), "name": name, "github_id": None, "state": RETIRED, "at": at}
        for name, at in gone.items()
        if name not in known
    ]


def unseen(connection: Any, cover: Cover, now: datetime) -> list[dict[str, Any]]:
    """The rows of the names of the next batch of stored deliveries the hub has no row of yet, as `note` decides them
    (`add_seen`): the names no installation reaches, and the names GitHub deleted, whose rows keep the deletion
    (`SEEN_NEW`). It writes nothing and does not move the cursor. The row of a name no installation reaches says the
    `seq` of the delivery it was decided from (`_take_names`)."""
    _after, _last, _size, found = _delivered(connection, cover)
    unreached = _unreached(cover, found)
    new = _take_names(connection, cover, unreached, now)[1] if unreached else []
    return [*new, *_deleted(connection, cover.reach.org_id, _gone(found), now)]


def add_seen(pool: Any, org_id: UUID, rows: Sequence[Mapping[str, Any]], now: datetime) -> None:
    """Add the rows of new names of a batch (`unseen`) in a transaction that does nothing else (`SEEN_NEW`), as `add`
    does for the set: a row that is added and not committed is so for the time of one statement, which takes no lock
    of a row that exists. A batch is at most `BATCH` names, one statement."""
    if rows:
        with transaction(pool) as connection:
            connection.execute(SEEN_NEW, {"org": org_id, "now": now, "rows": Jsonb(list(rows))})


def note(connection: Any, cover: Cover, now: datetime) -> bool:
    """Take over the names of one batch of stored deliveries and move the cursor; whether more may wait.

    It writes rows that exist and adds none: the rows of new names were added before, in a transaction of their own
    (`unseen`, `add_seen`). A name that still has no row, because another hub moved the cursor meanwhile, keeps the
    batch for the next pass: the cursor stays.

    Before its first write it takes every row it goes on to write, in the order of the names (`_hold`): those GitHub
    deleted (`DELETED`) and those the batch says something new of (`SEEN`). Its statements would each take their own
    rows in that order, and the two together would not. Both write the rows that hold returned alone, by their IDs:
    a row of one of these names that is added afterwards is not written.

    The cursor never moves past a deletion the rows do not keep. A deleted name has a row by now, as every new name
    has (`unseen`, `SEEN_NEW`). Where the hold returned none of it, another hub moved the cursor between the two steps,
    and a row of that name could still be added late, by a hub that read the name in an older batch, and stay
    `not_installed` for ever. The batch then writes nothing and keeps its place, like one with a new name: the next
    pass adds the row, or finds the late one, and retires it.

    Nor does a batch write that another hub overtook. The batch is read without a lock, and a hub that took the same
    deliveries or later ones since may have retired a name this batch still read as delivered. Under the locks of its
    rows the batch moves the cursor first, from the place it read after (`CURSOR`): where the cursor is elsewhere by
    then it writes nothing, and the next pass reads the deliveries after the cursor as it stands."""
    reach = cover.reach
    after, last, size, found = _delivered(connection, cover)
    if not size:
        return False
    gone_at = _gone(found)
    unreached = _unreached(cover, found)
    changed: list[dict[str, Any]] = []
    new: list[dict[str, Any]] = []
    if unreached:
        changed, new = _take_names(connection, cover, unreached, now)
    if new:
        return False
    held = _hold(connection, reach.org_id, [*gone_at, *(row["name"] for row in changed)])
    if not held.keys() >= gone_at.keys():
        return False
    if connection.execute(CURSOR, {"org": reach.org_id, "after": after, "last": last}).fetchone() is None:
        return False  # another hub took a batch since this one was read: what it decided is older than the rows
    gone_rows = [{"id": str(held[name]), "at": at} for name, at in gone_at.items()]
    if gone_rows:
        connection.execute(DELETED, {"rows": Jsonb(gone_rows)})
    seen_rows = [{**row, "id": str(held[row["name"]])} for row in changed if row["name"] in held]
    if seen_rows:
        connection.execute(SEEN, {"rows": Jsonb(seen_rows)})
    return bool(size == BATCH)


def repository_id(body: bytes) -> int | None:
    """GitHub's ID of the repository a stored delivery is of; None where its body names none."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return None
    repository = payload.get("repository") if isinstance(payload, dict) else None
    found = repository.get("id") if isinstance(repository, dict) else None
    return found if type(found) is int and 0 < found <= MAX_BIGINT else None


def _ids(connection: Any, seqs: Collection[int]) -> dict[int, int | None]:
    """GitHub's IDs of the repositories the stored deliveries `seqs` are of, `READ` bodies per statement: each
    delivery whose body was read, with the ID it names or None where it names none. A delivery that is not among
    them has a body longer than `BODY_MAX`, which is not read."""
    asked = sorted(seqs)
    found: dict[int, int | None] = {}
    for start in range(0, len(asked), READ):
        values = {"seqs": asked[start : start + READ], "most": BODY_MAX}
        for seq, body in connection.execute(BODIES, values).fetchall():
            found[int(seq)] = repository_id(bytes(body))
    return found


def _named(before: Row | None, seq: int, read: Mapping[int, int | None]) -> int | None:
    """GitHub's ID of a name whose newest delivery `seq` was asked for its body (`_take_names`), by the row the hub
    has of the name and the bodies that were read.

    The body's ID where it names one. A body that was read and names none says nothing, and the row's ID stays. A
    body that is too long to read may be of another repository than the row says: a row `not_installed` then loses
    its ID, which is unknown until a delivery that can be read names it. Kept, it would be the ID of the repository
    that had the name before, and a later delivery of that one under another name would retire this name as its old
    one. A row that is `retired` keeps its ID: what cannot be read brings no name back."""
    kept = None if before is None else before.github_id
    if seq in read:
        return read[seq] or kept
    return None if before is not None and before.state == NOT_INSTALLED else kept


def _take_names(
    connection: Any, cover: Cover, unreached: Mapping[str, int], now: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What to keep of the names no installation reaches, each with the `seq` of its newest delivery: `not_installed`,
    and an old name of a repository (module docstring) `retired`. The rows to change of names the hub has a row of
    (`SEEN`), and the rows to add of names it has none of (`SEEN_NEW`); it writes neither. A row of another state is
    left to `settle`.

    A body is read for every name but one whose row is shown already with the ID of this very delivery: the row says
    the `seq` of the delivery its ID was read from (`delivery_seq`). So the batch that is read again after its new
    rows were added (`add_seen`, `note`) reads no body twice, by whichever hub and after a restart. And a name that
    another repository took, by a delivery that came after the one the row was decided from, gets the ID of that
    repository: between the add and the batch, or any time later. Each row to write says the delivery it was decided
    from, and, where the ID the hub's row kept is no longer known, that ID (`was`, `_named`, `SEEN`)."""
    stored = _rows(connection, cover.reach.org_id)
    shown = {name: row for name, row in stored.items() if row.state == NOT_INSTALLED}
    taken = {name: seq for name, seq in unreached.items() if name not in stored or stored[name].state in UNREACHED}
    known = {
        name
        for name, seq in taken.items()
        if name in shown and shown[name].github_id is not None and shown[name].delivery_seq == seq
    }
    read = _ids(connection, {seq for name, seq in taken.items() if name not in known})
    ids: dict[str, int | None] = {name: row.github_id for name, row in shown.items() if name not in taken}
    for name in sorted(taken, key=taken.__getitem__):
        before = stored.get(name)
        ids[name] = shown[name].github_id if name in known else _named(before, taken[name], read)
    newest = {ident: name for name, ident in ids.items() if ident is not None}
    current = _reached_ids(stored, cover)
    rows: list[dict[str, Any]] = []
    for name, ident in ids.items():
        old = ident is not None and (ident in current or newest[ident] != name)
        state = RETIRED if old else NOT_INSTALLED
        before = stored.get(name)
        if before is None or (before.state, before.github_id) != (state, ident):
            was = None if before is None or ident is not None else before.github_id
            decided = {"github_id": ident, "state": state, "seq": taken.get(name), "was": was}
            rows.append({"id": new_id(now), "name": name, **decided})
    return (
        [row for row in rows if row["name"] in stored],
        [row for row in rows if row["name"] not in stored],
    )


# ------------------------------------------------------------------------------------------------------------ the set


@dataclass(frozen=True)
class Row:
    """What the set decides of a repository, and when GitHub was last heard of it."""

    full_name: str
    github_id: int | None = None
    private: bool | None = None
    archived: bool = False
    default_branch: str | None = None
    state: str = NOT_INSTALLED
    read_at: datetime | None = field(default=None, compare=False)
    told_at: datetime | None = field(default=None, compare=False)
    """When the hub received the `repository` delivery that said `archived` (`delivery.repository_told`); None while
    none did."""
    only_created: bool = field(default=False, compare=False)
    """Whether the hub keeps only the pull requests the platform created of it, as the row says; the set decides
    nothing of it, and `created.settle` lets it follow the webhooks."""
    delivery_seq: int | None = field(default=None, compare=False)
    """The `seq` of the stored delivery a batch of deliveries last read the row's ID from (`_take_names`, migration
    `20270102144453_covered_delivery_seq`); None while no batch wrote one. The set decides nothing of it. It names a
    delivery of this hub's own store: no export carries the stored deliveries, and a restored hub counts them from 1
    again. A restored row could then say the `seq` of a new delivery, whose body would be passed over once; the
    next delivery of the name has another `seq` and is read."""


ROWS: LiteralString = (
    "SELECT full_name, github_id, private, archived, default_branch, state, read_at, archive_told_at, only_created,"
    " delivery_seq FROM hub.covered_repo WHERE org_id = %s"
)
TOLD_SECONDS = 60
"""How much later than a `repository` delivery GitHub must have been asked for the list of an installation before that
list says again whether the repository is archived: its answer is not built at the instant of the request."""
_SAME: LiteralString = (
    "(c.state = EXCLUDED.state"
    " AND (c.github_id IS NULL OR EXCLUDED.github_id IS NULL OR c.github_id = EXCLUDED.github_id))"
)
"""The stored row and the written one are of the same repository in the same state (`KEEP`)."""
_WRITTEN: LiteralString = (
    "INSERT INTO hub.covered_repo AS c (id, org_id, full_name, github_id, private, archived, default_branch, state,"
    " due_at, first_seen_at, archive_told_at, only_created) SELECT v.id, %(org)s, v.full_name, v.github_id, v.private,"
    " v.archived, v.default_branch, v.state, %(now)s, %(now)s, v.told_at,"
    " v.state <> 'retired' AND split_part(v.full_name, '/', 1) <> ALL(%(active)s::text[])"
    " FROM jsonb_to_recordset(%(rows)s) AS v(id uuid,"
    " full_name text, github_id bigint, private boolean, archived boolean, default_branch text, state text,"
    ' told_at timestamptz) ORDER BY v.full_name COLLATE "C"'
)
"""The rows of `_written` as new rows of the organization, in the order of their names: that of their bytes, in which
the program sorts the names of a chunk (`created.KEEP_REPO`).

A new row says at once whether the hub keeps only the pull requests the platform created of the repository
(`only_created`): it does where no owner webhook is active for its owner (`active`), as `created.FLAG` would set it.
The row is committed before the pass's own transaction lets the flag follow the webhooks (`add`, `settle`), and a
reader that came between the two would list every pull request of a repository no webhook covers."""
ADDED: LiteralString = _WRITTEN + " ON CONFLICT ON CONSTRAINT covered_repo_name DO NOTHING RETURNING c.full_name"
"""Add the rows of names the hub has no row of, as the pass decided them; the names it added. It takes no lock of a
row that exists, and its transaction does nothing after it (`add`)."""
HELD: LiteralString = (
    "SELECT c.full_name, c.id FROM hub.covered_repo c WHERE c.org_id = %s AND c.full_name = ANY(%s)"
    ' ORDER BY c.full_name COLLATE "C" FOR NO KEY UPDATE'
)
"""Take the rows of these names, in their order, each held until the pass's transaction ends, with the lock an update
of the row takes; the name and the ID of each row it took.

The lock holds against every other writer of the row, and not against the insert of a pull request, which only needs
the row to stay (`store.HOLD`), so no delivery and no registration of a pull request waits for this pass.

These are all the rows the pass goes on to write: the ones the set changes (`KEEP`) and the ones whose `only_created`
follows the webhooks (`created.FLAG`). A batch of the job `pulls.covered_created` takes the rows of its repositories
in the order of their names too (`created.KEEP_REPO`). So the pass and such a batch never wait for each other:
whichever comes to the first name they share second waits there, holding no row of a later name.

Every one of these rows exists: the pass adds the rows of new names before, each chunk in a transaction that does
nothing else (`add`), and a row of a repository is never removed. A row that is added and not committed makes every
other writer of that name wait for the end of the transaction, also the registration of a release pull request
(`created.KEEP_NEW_REPO`), which must wait for no pass. Were it added here, that request would wait for all this pass
writes, and for every row this pass waits for."""
KEEP: LiteralString = (
    _WRITTEN + " ON CONFLICT ON CONSTRAINT covered_repo_name DO UPDATE SET github_id = EXCLUDED.github_id,"
    " private = EXCLUDED.private, archived = EXCLUDED.archived, default_branch = EXCLUDED.default_branch,"
    " state = EXCLUDED.state,"
    " archive_told_at = CASE WHEN c.github_id <> EXCLUDED.github_id THEN NULL ELSE c.archive_told_at END,"
    " name_taken_at = CASE WHEN c.github_id <> EXCLUDED.github_id THEN %(now)s ELSE c.name_taken_at END,"
    " due_at = CASE WHEN " + _SAME + " THEN c.due_at ELSE EXCLUDED.due_at END,"
    " reconciled_at = CASE WHEN " + _SAME + " THEN c.reconciled_at END,"
    " incomplete_since = CASE WHEN " + _SAME + " THEN c.incomplete_since END,"
    " read_error = CASE WHEN " + _SAME + " THEN c.read_error END,"
    " read_failure = CASE WHEN " + _SAME + " THEN c.read_failure END"
    " WHERE c.archive_told_at IS NOT DISTINCT FROM EXCLUDED.archive_told_at RETURNING c.full_name"
)
"""Write the rows that changed; the names of those it wrote. One that enters another state starts anew: due at once, and
counted only after its next complete reconciliation. So does one whose name another repository took, by GitHub's ID
(`_SAME`): what was read of the repository before says nothing of this one, which is not read yet. A row a
`repository` delivery wrote since the pass read it
(`archive_told_at` is no longer what the pass saw, `v.told_at`) is left as that delivery wrote it and is not among the
names: the next pass decides with its word. Where GitHub's ID of the name changes, another repository took it, and
the word of a delivery of the one before is forgotten with it. The row keeps that time (`name_taken_at`): what other
tables said of a pull request by this name before it was said of the repository before (`store.SINCE`)."""
LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('covered_repo:' || %s::uuid, 0))"
)


def _rows(connection: Any, org_id: UUID) -> dict[str, Row]:
    """The stored repositories of the organization by name."""
    return {row[0]: Row(*row) for row in connection.execute(ROWS, (org_id,)).fetchall()}


def _reached_ids(rows: Mapping[str, Row], cover: Cover) -> set[int]:
    """GitHub's IDs of the repositories that are reached or listed as core repositories under their present name."""
    reached = {row.github_id for name, row in rows.items() if name in cover.reach.repos and row.github_id is not None}
    return reached | cover.listed_ids


def _state(row: Row, cover: Cover, ids: Collection[int]) -> str:
    """The state of a known repository from now on (module docstring). `ids` are those of `_reached_ids`: a repository
    that is reached or listed under another name was renamed, and its old name is retired."""
    name, reach = row.full_name, cover.reach
    created = name in cover.created
    if name in cover.listed or (owner_of(name) not in cover.active and not created):
        return RETIRED
    if created and not cover.read:
        return NOT_INSTALLED
    if name in reach.repos:
        if row.state in (RETIRED, NOT_INSTALLED) and row.read_at is not None and row.read_at >= reach.read_at:
            return NOT_INSTALLED if created else row.state
        readable = FORBIDDEN if row.state == FORBIDDEN else COVERED
        return ARCHIVED if row.archived else readable
    if (row.state == RETIRED and not created) or not reach.complete:
        return row.state
    kept = row.github_id not in ids and (created or owner_of(name) in cover.owners)
    return NOT_INSTALLED if kept else RETIRED


def _moved(stored: Mapping[str, Row], cover: Cover, facts: Mapping[str, Any]) -> dict[str, str]:
    """The present name of each repository with a pull request the platform created that GitHub reaches under another
    name now, by the old one; a listed core repository keeps its own rows."""
    if not cover.reach.complete:
        return {}
    present = {fact.github_id: name for name, fact in facts.items() if name in cover.reach.repos}
    found: dict[str, str] = {}
    for name in cover.created - cover.reach.repos:
        ident = stored[name].github_id if name in stored else None
        if ident is not None and ident in present and present[ident] not in cover.listed:
            found[name] = present[ident]
    return found


def _with(row: Row, fact: Any) -> Row:
    """`row` with GitHub's facts of the repository (`dfx_app.provider.RepositoryFacts`); as it is without any.

    Whether it is archived a `repository` delivery may have said since (`Row.told_at`): the row then keeps that word
    against a list GitHub was asked for before the delivery came, or less than `TOLD_SECONDS` after it, or at a time
    nobody kept (`RepositoryFacts.asked_at`). So an older list of the installations never takes a newer delivery's word
    back, and a list that is newer corrects a delivery that never came.

    That word is of the repository the row kept, by GitHub's ID. Where the list names another ID under the name, a
    new repository took the name: the word of the old one says nothing of it, and the list's fact holds at once.

    Unless GitHub was heard of the repository since that list was asked for (`Row.read_at`, which the reader writes
    with the ID of its own answer, `store.write_listed`): the list is then the older word, of the repository that had
    the name before, and the row stays as it is. Nothing of that list is taken, so the reader's newer ID is never
    written back and the pull requests of the repository that has the name now are not ended for it. A list asked
    later than the row was read says it anew."""
    if fact is None:
        return row
    asked = getattr(fact, "asked_at", None)
    newer = row.told_at is None or (asked is not None and asked >= row.told_at + timedelta(seconds=TOLD_SECONDS))
    another = fact.github_id is not None and row.github_id is not None and row.github_id != fact.github_id
    if another and row.read_at is not None and (asked is None or asked <= row.read_at):
        return row
    newer = newer or another
    return replace(
        row,
        github_id=fact.github_id,
        private=fact.private,
        archived=fact.archived if newer else row.archived,
        default_branch=fact.default_branch or row.default_branch,
    )


def _written(row: Row, now: datetime) -> dict[str, Any]:
    return {
        "id": new_id(now),
        "full_name": row.full_name,
        "github_id": row.github_id,
        "private": row.private,
        "archived": row.archived,
        "default_branch": row.default_branch,
        "state": row.state,
        "told_at": None if row.told_at is None else row.told_at.isoformat(),
    }


CORRECTED = (
    "pulls.covered_repos github_id=%s archived=%s corrected from the list of the installations:"
    " no repository delivery said it (a defect of the event path)"
)
"""The log line of an archive state this job corrects (`_corrected`)."""


def _corrected(stored: Mapping[str, Row], found: Collection[Row]) -> int:
    """Log every archive state of a known repository that this pass took from the list of the installations, of the
    rows `found` it wrote (`KEEP`: a row a delivery wrote while the pass ran is none of them); how many.
    GitHub says it with a `repository` delivery (`delivery.repository_told`), and this comparison is only the
    safety net behind it: a state it has to correct is one no delivery told, a lost event, which is logged as a defect
    of the event path (CONTRIBUTING.md, the hard rule of events, point 6). A repository the hub sees for the first time
    is no correction: no delivery could have told its state before. By GitHub's ID, never by a name."""
    logged = 0
    for row in found:
        before = stored.get(row.full_name)
        if before is None or before.github_id is None or before.github_id != row.github_id:
            continue  # seen for the first time, also as another repository that took the name
        if before.archived != row.archived:
            LOG.warning(CORRECTED, row.github_id, row.archived)
            logged += 1
    return logged


def _others_read(stored: Mapping[str, Row], found: Collection[Row]) -> dict[str, tuple[int, int]]:
    """The names another repository took, as the pass read the rows, each with GitHub's ID the row kept and the one of
    the name now: the two differ."""
    names: dict[str, tuple[int, int]] = {}
    for row in found:
        before = stored.get(row.full_name)
        ids = (None if before is None else before.github_id, row.github_id)
        if ids[0] is not None and ids[1] is not None and ids[0] != ids[1]:
            names[row.full_name] = (ids[0], ids[1])
    return names


KEPT_IDS: LiteralString = (
    "SELECT c.full_name, c.github_id FROM hub.covered_repo c WHERE c.org_id = %s AND c.full_name = ANY(%s)"
    ' ORDER BY c.full_name COLLATE "C" FOR NO KEY UPDATE'
)
"""GitHub's IDs the rows of these names keep now. The pass holds each of them already (`HELD`, `_hold`), so this
statement waits for nothing and takes no row the pass did not have; it names the lock it reads under."""


def _hold(connection: Any, org_id: UUID, names: Collection[str]) -> dict[str, UUID]:
    """Take every row the pass goes on to write, in the order of the names, before it writes one of them (`HELD`),
    `WRITE` rows a statement; the ID of each row it took, by name. A name without a row then is not among them."""
    wanted, held = sorted(names), dict[str, UUID]()
    for start in range(0, len(wanted), WRITE):
        rows = connection.execute(HELD, (org_id, wanted[start : start + WRITE])).fetchall()
        held.update((str(name), cast(UUID, ident)) for name, ident in rows)
    return held


def _decided(stored: Mapping[str, Row], cover: Cover, facts: Mapping[str, Any]) -> tuple[dict[str, str], list[Row]]:
    """What a pass decides from the rows it read: the repositories GitHub renamed (`_moved`), and every known or
    wanted repository as its row is to be, by name."""
    moved = _moved(stored, cover, facts)
    cover = replace(cover, created=cover.created | frozenset(moved.values()))
    reach = cover.reach
    wanted = {name for name in reach.repos if owner_of(name) in cover.owners and name not in cover.listed}
    wanted |= {*moved.values()}
    known = {name: _with(stored.get(name, Row(name)), facts.get(name)) for name in {*stored, *wanted}}
    ids = _reached_ids(known, cover)
    return moved, [replace(row, state=_state(row, cover, ids)) for _name, row in sorted(known.items())]


def unknown(connection: Any, cover: Cover, facts: Mapping[str, Any], now: datetime) -> list[dict[str, Any]]:
    """The rows of the repositories the hub has no row of yet, as this pass decides them, in the order of their names
    (`add`). Another hub at work: none."""
    org_id = cover.reach.org_id
    if not connection.execute(LOCK, (org_id,)).fetchone()[0]:
        return []
    stored = _rows(connection, org_id)
    _moved_names, found = _decided(stored, cover, facts)
    return [_written(row, now) for row in found if row.full_name not in stored]


def add(pool: Any, cover: Cover, rows: Sequence[Mapping[str, Any]], now: datetime) -> int:
    """Add the rows of new names (`unknown`), `WRITE` rows a transaction that does nothing else (`ADDED`); how many it
    added. So a row that is added and not committed yet is so for the time of one statement, which takes no lock of a
    row that exists: whoever writes the same name meanwhile, a request too, waits for that statement and not for a
    pass (`HELD`). Each row is committed with its `only_created` as the active webhooks make it (`_WRITTEN`)."""
    added, org_id, active = 0, cover.reach.org_id, sorted(cover.active)
    for start in range(0, len(rows), WRITE):
        with transaction(pool) as connection:
            values = {"org": org_id, "now": now, "active": active, "rows": Jsonb(rows[start : start + WRITE])}
            added += len(connection.execute(ADDED, values).fetchall())
    return added


def _others(connection: Any, org_id: UUID, read: Mapping[str, tuple[int, int]]) -> tuple[set[str], set[str]]:
    """Of the names of `read` (`_others_read`), looked at again under the rows' lock before the pass writes: those
    whose row still keeps the ID the pass read, and those whose row keeps a third one. The pass holds these rows
    already, with every other row it goes on to write (`_hold`).

    The reader may have written an ID since the pass read the rows (`store.write_listed`) and ended the pull requests
    of the repository before with it. Where it wrote the pass's new ID, nothing is ended a second time: what the new
    repository's deliveries wrote since stays. Where it wrote a third ID, its answer is newer than this pass's
    decision, which was made from a row that is no more: the pass leaves that row as it is, and the next one decides.
    The pull requests held under a name of the first set are those of the repository before (`store.OTHER`).
    No statement where no ID changed."""
    if not read:
        return set(), set()
    rows = connection.execute(KEPT_IDS, (org_id, sorted(read))).fetchall()
    kept = {str(name): None if ident is None else int(ident) for name, ident in rows}
    same = {name for name, ident in kept.items() if ident == read[name][0]}
    third = {name for name, ident in kept.items() if ident not in read[name]}
    return same, third


def settle(connection: Any, cover: Cover, facts: Mapping[str, Any], now: datetime) -> int:
    """Bring the organization's rows to what GitHub reaches now; how many changed. Another hub at work: none.

    Every row of a repository is written before any row of a pull request (`store`, "The order of the rows"): the
    rows of the set (`KEEP`) and what follows the webhooks (`created.settle`), then the pull requests of a name
    another repository took (`store.OTHER`) and those of a renamed one (`created.settle_moved`).

    Before the first of these writes the pass takes every row of a repository it goes on to write, in the order of the
    names (`_hold`): the rows the set changes and the rows whose `only_created` is to follow the webhooks
    (`created.flagged`). No later statement of the pass writes a row of a repository outside them. A row whose
    `only_created` another writer changed since the pass read it is none of them and follows the webhooks with the next
    pass.

    It writes rows that exist and adds none: the rows of new names were added before, in transactions of their own
    (`unknown`, `add`, `HELD`). A name that still has no row, because another hub was at work then, is left to the next
    pass."""
    reach = cover.reach
    if not connection.execute(LOCK, (reach.org_id,)).fetchone()[0]:
        return 0
    stored = _rows(connection, reach.org_id)
    moved, decided_rows = _decided(stored, cover, facts)
    found = [row for row in decided_rows if row.full_name in stored]
    differing = {row.full_name for row in found if stored[row.full_name] != row}
    taken = [
        row.full_name
        for row in found
        if row.full_name in differing
        or (row.state != RETIRED and created.flagged(row.only_created, row.full_name, cover.active))
    ]
    _hold(connection, reach.org_id, taken)
    others, left = _others(connection, reach.org_id, _others_read(stored, found))
    decided = [row for row in found if row.full_name in differing and row.full_name not in left]
    changed = [_written(row, now) for row in decided]  # by name, as `found` is
    kept = set[str]()
    for start in range(0, len(changed), WRITE):
        rows = Jsonb(changed[start : start + WRITE])
        asked = {"org": reach.org_id, "now": now, "active": sorted(cover.active), "rows": rows}
        wrote = connection.execute(KEEP, asked).fetchall()
        kept.update(str(row[0]) for row in wrote)
    # after the write: a row a delivery wrote meanwhile was left to it, so its event was not lost
    _corrected(stored, [row for row in found if row.full_name in kept])
    created.settle(connection, reach.org_id, cover.active, taken, now)
    store.write_other(connection, reach.org_id, sorted(others & kept), now)
    created.settle_moved(connection, reach.org_id, moved, now)
    return len(decided)


# ------------------------------------------------------------------------------------------------------------ the job


def facts_of() -> Mapping[str, Any]:
    """GitHub's facts of the reached repositories by name, from the scope this process reads with
    (`github_access.Scope.facts`): the facts of the very answer whose names the scope accepted, for the one App of DFX
    Agent (`DfxAppProvider.reach_answer`) and for the reader App (`InstalledRepositories.answer`) alike. An ask that
    began earlier and ended later is dropped with its facts, so it never takes a newer archive state back. The archive
    flag is among them, so an archived repository is named `archived` and never read. Empty before the first answer."""
    scope = github_access.process_scope()
    return {} if scope is None else scope.facts()


def _complete(scope: github_access.Scope | None, org_id: UUID, repos: Collection[str]) -> bool:
    """Whether the kept answer is the complete one this process holds."""
    if scope is None or scope.org_id != str(org_id):
        return False
    seen = scope.seen()
    return bool(seen.installed) and not seen.partial and seen.installed == frozenset(repos)


def run_job(context: Any) -> int:
    """One pass (module docstring); how many repositories changed."""
    now = context.clock()
    scope = github_access.scope_of(context)
    home = None if scope is None else scope.org_id
    with transaction(context.pool) as connection:
        active = [str(row[0]) for row in connection.execute(OWNERS, (now,)).fetchall()]
        reaches = [
            Reach(org, frozenset(repos), read_at, _complete(scope, org, repos))
            for org, repos, read_at in connection.execute(REACHES).fetchall()
        ]
    facts = facts_of()
    changed = 0
    for reach in reaches:
        owners = owners_of(active, reaches, reach.org_id, home)
        with transaction(context.pool) as connection:
            core = connection.execute(LISTED, (reach.org_id,)).fetchall()
            listed = frozenset(str(name) for name, _ident in core)
            core_ids = frozenset(int(ident) for _name, ident in core if ident is not None)
            platform, read = created.names(connection, reach.org_id), home in (None, str(reach.org_id))
            cover = Cover(reach, frozenset(active), owners, listed, core_ids, platform, read)
            new = unknown(connection, cover, facts, now)
        # the rows of new names first, in transactions of their own: the pass that holds rows adds none (`HELD`)
        changed += add(context.pool, cover, new, now)
        with transaction(context.pool) as connection:
            changed += settle(connection, cover, facts, now)
        for _batch in range(BATCHES):
            with transaction(context.pool) as connection:
                seen = unseen(connection, cover, now)
            # as above: the batch that holds rows adds none (`note`)
            add_seen(context.pool, reach.org_id, seen, now)
            with transaction(context.pool) as connection:
                if not note(connection, cover, now):
                    break
        store.refresh(context, reach.org_id)
    if changed:
        created.wake()  # where the hub no longer reads a repository, an end a device reported counts from now on
    with transaction(context.pool) as connection:
        counted = [cast(UUID, row[0]) for row in connection.execute(shown.COUNTED_ORGS).fetchall()]
    for org_id in sorted({*counted, *(reach.org_id for reach in reaches)}):
        with transaction(context.pool) as connection:
            shown.keep_outside(connection, org_id)
    return changed
