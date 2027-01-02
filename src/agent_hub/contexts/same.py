"""One pull request, one row (contracts/changes/PR-LINK-SAME.md; migration `20261222135500_pr_link_same`).

A link (`hub.pr_link`) is the opaque tag of a pull request under one key epoch of its workgroup (04-crypto.md section
4.11a). A rotation of the workgroup key never re-tags a link (ADR-1905), so after a rotation the same pull request has
another tag, and a session that registers it again - its `github.create_pull_request` that found it open (`POST
/v1/device/pr-links`), its `github.merge_base` (`involvement.LINKING`) - stores a second link under the new epoch.
Before this module the open list of a workgroup and its figures counted each of those links: the same pull request two
or three times, and the age of its newest link (seen on 2026-12-22: 37 rows older than 24 hours of one person held 11
repeats).

The hub cannot see from two tags that they name one pull request. A device or client that holds the keys computes the
tag of the pull request under every epoch it holds, as `pr who` (ADR-930) and the repository overview (ADR-1035) do, and
names the other tags as `aliases` of the one it sends: a device with a link or an involvement row (`POST
/v1/device/pr-links`, `POST /v1/device/pr-involvement`), a member for links stored before (`POST
/v1/workgroups/{wg}/pr-links/same`, `agent-platform pr same`). `record` then marks every link of the workgroup among
those tags - and every link marked with one of them before - with the oldest of them (`same_epoch`, `same_tag`): its
`created_at`, then epoch and tag, decide. A tag the workgroup has no link of is left out; fewer than two links change
nothing. Each changed link is audited `pr.same {epoch, same_epoch, same_tag}` (target its tag).

Counting (the rule, stated in the same words in contracts/changes/PR-LINK-SAME.md and docs/platform/spec/03-api.md):
only a merged link ends a pull request. A pull request is open while none of its links is merged and at least one of
them has not ended (no outcome, no kept watch state `merged` or `closed`); it is one row and counts once. Its age is
that of its oldest link that has not ended; its facts (watch, untold, auto-merge, obligation) and its person are those
of its link the conflict watch watches now, else of its newest link that has not ended. Whether such a pull request is
listed as open or as unknown, contracts/changes/PULLS-LINK-STATES.md says: open is only one the hub holds as open, and
one whose links are all closed is open again once the hub read it as open after them.

So a closed link never hides an open one of the same pull request, in either direction, and a pull request whose
links are all closed, or one of which is merged, is not counted. The job `contexts.link_states` applies this rule and
stores it with each link (`agent_hub.contexts.linkstates`, `hub.pr_link_state.counted`): what the hub itself holds of
the pull request decides its state, a link reported closed beside one that goes on stays ended for its own task, and
GitHub's opening is the age where the hub holds it. The lists and the figures of a workgroup read these rows, so the
row, the figures and the persons agree. Nothing is deleted or moved:
every link keeps its task, session, body, facts and involvement, a task's own list (`?task=`) and the single read still
show each link with its own facts and time, and the task row's counts (`pr_links`, `pr_open`) stay the task's.

Nothing here reads a repository or a number: the hub learns only that tags of one workgroup name one pull request.
The job finds the links of a pull request by a probe of the index `pr_link_root` per link (`members`, ADR-1191).

Invariant of the marks, at every commit, for the links of a workgroup the hub was told name one pull request (linked
by marks); the marks only group the links, whatever their state, and the rule above reads the group:

- one of them is marked with no other link (the root), and every other one is marked with it;
- the root is the oldest of them by `created_at`, then epoch and tag (`_age`), with the times as committed;
- no mark points to a link that does not exist or to a link that is marked itself.

Links of one pull request the hub was never told about (a registration without `aliases`, a person's link) stay
unmarked, each counted, until a device names them or `agent-platform pr same` does.
`tests/platform/hub/contexts/test_pr_link_same.py` checks the invariant after every sequence of up to three writes.

The tags themselves are kept as well, whether a link stands under them or not (`hub.pr_same_tag`, migration
`20270102100010_pr_same_part`, `_name`): `marked` writes each tag it is given with the one tag that stands for all of
them, and at the commit the triggers put the tasks that took part under any of them together, with their order and
number (`agent_hub.contexts.took_part`). Nothing else reads these rows, so they decide nothing about a link, and a wrong
naming shows no reader a task or a number of a tag they did not name themselves.

Lock order of the writers of a pull request's links (stated here alone):

1. The workgroup's lock of this module (`serialize`, a transaction-level advisory lock keyed by the workgroup). Every
   writer that marks, re-roots or removes a link, or changes the time of a link that may be counted, takes it before
   it reads the links of the pull request: a device's link (`marked` with `aliases`, else `group`;
   `agent_hub.contexts.store.link_pr`, whose replacement of a person's link gives it a new time, then `settle`), an
   involvement row with `aliases` (`marked`, `record`; `agent_hub.contexts.involvement.register`) or of a role that
   links (`group`; the creator's takes over the link of an adoption or a `github.merge_base`, `store.take_adopted`),
   `POST .../pr-links/same` (`record`) and a person's unlink (`hold`, `agent_hub.contexts.store.unlink`). So the set a
   writer reads cannot change before it commits: a link marked or re-rooted by another writer is committed before the
   read, never between the read and the delete or the mark.
2. The link rows, `FOR UPDATE` in one statement, in `wg_id, epoch, tag COLLATE "C"` order (`_MEMBERS`, `_HOLD`). A
   writer of an outcome locks them here as well, `FOR NO KEY UPDATE` in the same order (`hold_rows`): `POST
   /v1/device/pr-outcomes` its page, the watch's and the hub's own bookings their one link
   (`agent_hub.tasks.completion`, `agent_hub.tasks.hub_booking`).
3. The lock of the workgroup's stored states and figures (`agent_hub.contexts.linkstates.hold`), by a member's request
   that makes, removes, assigns or marks links, right before the audit lock; an unlink takes it before the delete.
   Every other writer takes it as the first lock of a transaction of its own, so nobody waits for it under the audit
   lock: the job, and after their commit a naming, an auto-merge setting and the outcome report.
4. The audit lock (`agent_hub.audit.chain`), after the rows, and after it the rows of the tasks
   (`agent_hub.sessions.taskstate`). So nobody waits for a stored link's row while holding the audit lock:
   `agent_hub.contexts.watch._reread` takes only rows nobody holds.

Any other writer that changes no mark takes no workgroup lock: an involvement row of another role without `aliases`, a
person's new link and the outcome report add nothing, an unmarked link or a fact of a link, and never remove a link,
change a mark or change the time of a stored link, so they cannot break the invariant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audits

Connection = psycopg.Connection[Any]
SAME = "pr.same"
"""The audit action of a link marked with another link of its pull request (or unmarked as the oldest)."""
ALIASES_MAX = 64
"""Tags one request names besides its own at most (a workgroup with more key epochs names its newest ones)."""
PLACES_MAX = 200
"""Tags one member request names at most (`POST /v1/workgroups/{wg}/pr-links/same`)."""
NAMED_MAX = 1000
"""Tags kept as one pull request at most: as many as one request reads (`agent_hub.contexts.who.PLACES_POSTED`), and a
bound for what one commit puts together again."""


_ROOT = "(coalesce({link}.same_epoch, {link}.epoch), coalesce({link}.same_tag, {link}.tag))"
"""The root of the link `{link}` - the link it is marked with, else itself -, the two expressions of the index
`pr_link_root`."""


def members(member: str, link: str) -> str:
    """SQL that holds when the link `member` is a link of the pull request of the link `link` (both aliases of
    `hub.pr_link`): both have the same root. A probe of the index `pr_link_root` (migration
    `20261224232700_pr_link_root`): one whole key, so the planner reads the few links of the pull request by it,
    whatever it expects of the table. As the root's own key or the key of a mark, joined with OR, it read every open
    link of the workgroup for each open link while it expected one of them (a table without statistics yet): 700 ms at
    850 links without an outcome (ADR-1191)."""
    return f"{member}.wg_id = {link}.wg_id AND {_ROOT.format(link=member)} = {_ROOT.format(link=link)}"


def worked(link: str) -> str:
    """SQL that holds when the conflict watch watches the link `link` now (`agent_hub.contexts.watch._WATCHER`), for a
    link known not to have ended: its task is open, or its task is closed and an open task adopted it -
    that task's involvement row in a working role names the link, and no auto-merge outcome of the link is pending.
    `OFFSET 0` keeps the second look a probe of `pr_involvement_pull` per link: without it the planner may hash the
    involvement rows of every open task of every workgroup for the few links of closed tasks (ADR-1191: 132,400 rows,
    about 75 ms in each of two statements of a workgroup's open list)."""
    from agent_hub.automerge.store import OUTCOME_PENDING  # noqa: PLC0415 - the contexts area imports this module
    from agent_hub.contexts.watch import WORKING_ROLES  # noqa: PLC0415 - the watch imports the readers of this area

    roles = ", ".join(f"'{role}'" for role in WORKING_ROLES)
    return (
        f"(EXISTS (SELECT 1 FROM hub.task same_task WHERE same_task.id = {link}.task_id"
        " AND same_task.state <> 'closed') OR (NOT "
        + OUTCOME_PENDING.format(link=link)
        + " AND EXISTS (SELECT 1 FROM hub.pr_involvement same_i JOIN hub.task same_it ON same_it.id = same_i.task_id"
        f" WHERE same_i.wg_id = {link}.wg_id AND same_i.epoch = {link}.epoch AND same_i.tag = {link}.tag"
        f" AND same_it.state <> 'closed' AND same_i.role IN ({roles}) OFFSET 0)))"
    )


_SERIALIZE = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s, 0))"


def serialize(connection: Connection, wg_id: UUID) -> None:
    """The workgroup's lock of the writers of marks (module docstring, "Lock order", step 1), held to the commit."""
    connection.execute(_SERIALIZE, (f"pr_link_same:{wg_id}",))


_HOLD_ROWS = (
    "SELECT l.task_id, l.session_id, l.wg_id, l.epoch, l.tag FROM hub.pr_link l"
    " JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag"
    ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR NO KEY UPDATE OF l'
)


def hold_rows(connection: Connection, links: Iterable[tuple[UUID, int, str]]) -> psycopg.Cursor[Any]:
    """Lock the rows of `links` for a writer of their outcome, before the audit lock (module docstring, "Lock order",
    step 2): the lock its update takes, which leaves the key share of a watch report free
    (`agent_hub.contexts.watch._lock`). The cursor names of each `(task, session, wg, epoch, tag)` as it is under the
    lock, so the caller sees a link that became another session's since it looked; read in a pipeline with what is sent
    after it, it costs no wait of its own."""
    keys = list(dict.fromkeys(links))
    columns = ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys])
    return connection.execute(_HOLD_ROWS, columns)


_SET_MARKS = (
    "UPDATE hub.pr_link l SET same_epoch = u.same_epoch, same_tag = u.same_tag"
    " FROM unnest(%s::int[], %s::text[], %s::int[], %s::text[]) AS u(epoch, tag, same_epoch, same_tag)"
    " WHERE l.wg_id = %s AND l.epoch = u.epoch AND l.tag = u.tag"
)
"""The marks of several links the transaction holds, in one statement (ADR-1191: a group of 65 links is one update, not
65, so a writer holds the workgroup's lock for a short time)."""


def _set_marks(
    connection: Connection, wg_id: UUID, marks: Sequence[tuple[tuple[int, str], tuple[int, str] | None]]
) -> None:
    """Set the mark of each link `key` to `target` (None: unmarked) in one statement; nothing for no marks. Every link
    is one the transaction holds locked already, so the order of the rows the statement updates takes no new lock."""
    if not marks:
        return
    connection.execute(
        _SET_MARKS,
        (
            [key[0] for key, _target in marks],
            [key[1] for key, _target in marks],
            [None if target is None else target[0] for _key, target in marks],
            [None if target is None else target[1] for _key, target in marks],
            wg_id,
        ),
    )


@dataclass(frozen=True)
class Change:
    """A link `record` marked: its epoch, tag and task, and the oldest link it is marked with now (None: it is the
    oldest and was marked with another link before)."""

    epoch: int
    tag: str
    task_id: UUID
    same: tuple[int, str] | None


_MEMBERS = (
    "WITH named AS MATERIALIZED (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]) AS n(epoch, tag)),"
    " keys AS MATERIALIZED (SELECT epoch, tag FROM named UNION SELECT m.epoch, m.tag FROM named n"
    " CROSS JOIN LATERAL (SELECT s.epoch, s.tag FROM hub.pr_link s WHERE s.wg_id = %(wg)s AND s.same_epoch = n.epoch"
    " AND s.same_tag = n.tag AND s.same_tag IS NOT NULL OFFSET 0) m)"
    " SELECT l.epoch, l.tag, l.task_id, l.created_at, l.same_epoch, l.same_tag FROM hub.pr_link l"
    " WHERE l.wg_id = %(wg)s AND (l.epoch, l.tag) IN (SELECT epoch, tag FROM keys)"
    ' ORDER BY l.epoch, l.tag COLLATE "C" FOR UPDATE OF l'
)
"""The links named by the tags and those marked with one of them, locked in one order (two requests for the same pull
request wait for each other instead of deadlocking): the marked ones are looked up per tag by the partial index
`pr_link_same`, then every link by the primary key. As one condition with OR it read the whole table for each request
while it held the workgroup's lock (3.5 ms at 35,000 links, 0.15 ms by key; ADR-1191). The marks it reads first cannot
change before the rows are locked: every writer of a mark holds that lock (`serialize`)."""


@dataclass(frozen=True)
class Recorded:
    """What `marked` did: the links it changed, the oldest link of the pull request it found (None: no link), the
    links it holds locked and their marks before it changed any (`net`)."""

    changes: list[Change]
    root: tuple[int, str] | None
    held: frozenset[tuple[int, str]]
    before: Mapping[tuple[int, str], tuple[int, str] | None] = field(default_factory=dict)

    def every(self, places: Sequence[tuple[int, str]]) -> list[tuple[int, str]]:
        """`places`, the tags a request names, and after them those of the pull request's other links held here: who
        created a pull request is read by its rows under all of them, whichever the request names."""
        return [*places, *sorted(self.held - set(places))]


def record(connection: Connection, wg_id: UUID, places: Sequence[tuple[int, str]]) -> list[Change]:
    """Mark the links of one pull request among `places` (`(epoch, tag)` of the workgroup) with their oldest link
    (module docstring); the links changed, nothing for a pull request with fewer than two links or marked so already.
    The caller audits each change (`pr.same`)."""
    return marked(connection, wg_id, places).changes


_ROOTS_OF = (
    "SELECT DISTINCT same_epoch, same_tag FROM hub.pr_link WHERE wg_id = %(wg)s AND same_tag IS NOT NULL"
    " AND (epoch, tag) IN (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]))"
)
"""The links the named links are marked with, read without a lock (`_locked`)."""


def _locked(connection: Connection, wg_id: UUID, named: list[tuple[int, str]]) -> list[tuple[Any, ...]]:
    """The links of the pull request locked by one `_MEMBERS` statement, in its one key order, so a lower key is never
    taken while a higher one is held (`hold` locks in the same order): the links the named ones are marked with are
    read first without a lock and named too; when the locked rows point at a link outside that set (a mark changed
    in between), the statement is undone to a savepoint, which releases its row locks, and run again on the wider
    set."""
    wanted = list(named)

    def params() -> dict[str, Any]:
        return {"wg": wg_id, "epochs": [p[0] for p in wanted], "tags": [p[1] for p in wanted]}

    for root in connection.execute(_ROOTS_OF, params()).fetchall():
        if (int(root[0]), str(root[1])) not in wanted:
            wanted.append((int(root[0]), str(root[1])))
    while True:
        with connection.transaction() as savepoint:
            rows = connection.execute(_MEMBERS, params()).fetchall()
            wider = [
                (int(row[4]), str(row[5]))
                for row in rows
                if row[5] is not None and (int(row[4]), str(row[5])) not in wanted
            ]
            if not wider:
                return rows
            wanted.extend(dict.fromkeys(wider))
            # leaves the block; the row locks of this statement go with the savepoint
            raise psycopg.Rollback(savepoint)


_NAMED = (
    "WITH named AS MATERIALIZED (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]) AS n(epoch, tag)),"
    " root AS MATERIALIZED (SELECT DISTINCT s.same_epoch, s.same_tag FROM named n JOIN hub.pr_same_tag s"
    " ON s.wg_id = %(wg)s AND s.epoch = n.epoch AND s.tag = n.tag)"
    " SELECT s.epoch, s.tag, s.same_epoch, s.same_tag FROM root r JOIN hub.pr_same_tag s"
    " ON s.wg_id = %(wg)s AND s.same_epoch = r.same_epoch AND s.same_tag = r.same_tag"
)
"""Every tag named before as the same pull request as one of these tags, each with the tag that stands for all."""
_KEEP_NAMED = (
    "INSERT INTO hub.pr_same_tag AS k (wg_id, epoch, tag, same_epoch, same_tag)"
    " SELECT %s, n.epoch, n.tag, %s, %s FROM unnest(%s::int[], %s::text[]) AS n(epoch, tag)"
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET same_epoch = EXCLUDED.same_epoch, same_tag = EXCLUDED.same_tag"
)


def _name(connection: Connection, wg_id: UUID, named: Sequence[tuple[int, str]]) -> None:
    """Keep that the tags `named` are one pull request (module docstring), under the workgroup's lock. Nothing is
    written when they are known as one already, as on every further registration, or when they and the tags named with
    them before would be more than `NAMED_MAX`."""
    params = {"wg": wg_id, "epochs": [key[0] for key in named], "tags": [key[1] for key in named]}
    known = {
        (int(row[0]), str(row[1])): (int(row[2]), str(row[3])) for row in connection.execute(_NAMED, params).fetchall()
    }
    roots = set(known.values())
    every = known.keys() | set(named)
    if (len(roots) == 1 and len(every) == len(known)) or len(every) > NAMED_MAX:
        return
    root = min(roots) if roots else min(named)
    others = sorted(key for key in every if key != root and known.get(key) != root)
    # the tag that stands for all comes last and alone: its row fires the trigger that puts the tasks together
    for keys in (others, [root]):
        connection.execute(_KEEP_NAMED, (wg_id, *root, [key[0] for key in keys], [key[1] for key in keys]))


def marked(connection: Connection, wg_id: UUID, places: Sequence[tuple[int, str]]) -> Recorded:
    """`record` with the oldest link it found and the links it locked, so a caller that inserts a link of the pull
    request afterwards marks that one row alone (`join`) and locks no other link later."""
    named = list(dict.fromkeys((int(epoch), str(tag)) for epoch, tag in places))
    if len(named) < 2:
        return Recorded([], None, frozenset())
    serialize(connection, wg_id)
    _name(connection, wg_id, named)
    rows = _locked(connection, wg_id, named)
    held = frozenset((int(row[0]), str(row[1])) for row in rows)
    before = _marks(rows)
    if not rows:
        return Recorded([], None, held, before)
    oldest = min(rows, key=_age)
    root = (int(oldest[0]), str(oldest[1]))
    if len(rows) < 2:
        return Recorded([], root, held, before)
    changes: list[Change] = []
    for row in rows:
        key = (int(row[0]), str(row[1]))
        target = None if key == root else root
        current = None if row[5] is None else (int(row[4]), str(row[5]))
        if current == target:
            continue
        changes.append(Change(epoch=key[0], tag=key[1], task_id=row[2], same=target))
    _set_marks(connection, wg_id, [((change.epoch, change.tag), change.same) for change in changes])
    return Recorded(changes, root, held, before)


def group(connection: Connection, wg_id: UUID, key: tuple[int, str]) -> Recorded:
    """The links of the pull request of the link `key` - the link, the link it is marked with and the links marked with
    either - locked as `marked` locks them (workgroup lock, then one ordered statement), without a change: for a device
    that registers a tag without `aliases` (`agent_hub.contexts.store.link_pr`), whose replacement of a person's link
    gives that link a new time, so `settle` chooses the oldest link afterwards among the links held here."""
    serialize(connection, wg_id)
    rows = _locked(connection, wg_id, [key])
    held = frozenset((int(row[0]), str(row[1])) for row in rows)
    if not rows:
        return Recorded([], None, held)
    oldest = min(rows, key=_age)
    return Recorded([], (int(oldest[0]), str(oldest[1])), held, _marks(rows))


def _marks(rows: Sequence[tuple[Any, ...]]) -> dict[tuple[int, str], tuple[int, str] | None]:
    """The mark of each locked link, as it was before the request changed any (`Recorded.before`)."""
    return {(int(row[0]), str(row[1])): None if row[5] is None else (int(row[4]), str(row[5])) for row in rows}


def net(connection: Connection, wg_id: UUID, found: Recorded, keys: frozenset[tuple[int, str]]) -> list[Change]:
    """The changes a request made to the marks of `keys` - the links `marked` or `group` locked and the request's own
    link - as they stand now against the marks before it (`found.before`; a link the request inserted had none): one
    change per link whose mark differs, none for a link marked and marked back. The request audits these alone, so a
    mark that a later step of the same request replaced (`settle` after `marked`) is never audited."""
    rows = connection.execute(
        _HELD, {"wg": wg_id, "epochs": [key[0] for key in keys], "tags": [key[1] for key in keys]}
    ).fetchall()
    changes: list[Change] = []
    for row in sorted(rows, key=lambda row: (int(row[0]), str(row[1]).encode())):
        key = (int(row[0]), str(row[1]))
        now = None if row[5] is None else (int(row[4]), str(row[5]))
        if now != found.before.get(key):
            changes.append(Change(epoch=key[0], tag=key[1], task_id=row[2], same=now))
    return changes


_HELD = (
    "SELECT epoch, tag, task_id, created_at, same_epoch, same_tag FROM hub.pr_link WHERE wg_id = %(wg)s"
    " AND (epoch, tag) IN (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]))"
)
"""The links of `keys` as they are now, read without a lock: the transaction holds them already (`settle`)."""


def settle(connection: Connection, wg_id: UUID, keys: frozenset[tuple[int, str]]) -> list[Change]:
    """After a change of a link's time inside the transaction (a device's replacement of a person's link,
    `agent_hub.contexts.store.link_pr`), the oldest of `keys` - the links `marked` or `group` locked and the request's
    own link - becomes the root and the others are marked with it, so the invariant (module docstring) holds at
    the commit; no other link is locked. The links changed, nothing when the marks name the oldest already."""
    found = connection.execute(
        _HELD, {"wg": wg_id, "epochs": [key[0] for key in keys], "tags": [key[1] for key in keys]}
    ).fetchall()
    if len(found) < 2 or all(row[5] is None for row in found):
        return []
    oldest = min(found, key=_age)
    root = (int(oldest[0]), str(oldest[1]))
    changes: list[Change] = []
    for row in found:
        key = (int(row[0]), str(row[1]))
        target = None if key == root else root
        if (None if row[5] is None else (int(row[4]), str(row[5]))) == target:
            continue
        changes.append(Change(epoch=key[0], tag=key[1], task_id=row[2], same=target))
    _set_marks(connection, wg_id, [((change.epoch, change.tag), change.same) for change in changes])
    return changes


def join(connection: Connection, wg_id: UUID, key: tuple[int, str], found: Recorded) -> list[Change]:
    """After `marked` found the pull request's links, the link `key` this transaction inserted (and so holds) is marked
    with their oldest link: this one row only, so nothing else is locked once the audit lock is held. Nothing when
    `marked` held `key` already (it marked it), found no other link, or `key` is the oldest."""
    if found.root is None or key in found.held or key == found.root:
        return []
    row = connection.execute(
        "UPDATE hub.pr_link SET same_epoch = %s, same_tag = %s WHERE wg_id = %s AND epoch = %s AND tag = %s"
        " AND same_tag IS NULL RETURNING task_id",
        (*found.root, wg_id, *key),
    ).fetchone()
    return [] if row is None else [Change(epoch=key[0], tag=key[1], task_id=row[0], same=found.root)]


_HOLD = (
    "SELECT epoch, tag, task_id, created_at, same_epoch, same_tag FROM hub.pr_link WHERE wg_id = %s"
    " AND ((epoch = %s AND tag = %s) OR (same_epoch = %s AND same_tag = %s))"
    ' ORDER BY epoch, tag COLLATE "C" FOR UPDATE'
)
"""A link and the links marked with it, locked in the one order of `_MEMBERS` (primary key and `pr_link_same`)."""


def hold(connection: Connection, wg_id: UUID, root: tuple[int, str]) -> list[tuple[Any, ...]]:
    """Lock the link `root` and every link marked with it in one statement, in the key order `record` locks in, before
    anything of them changes (`agent_hub.contexts.store.unlink`): the links marked with `root`. The workgroup's lock is
    taken first (`serialize`), so a link marked with `root` by a writer that held `root` is committed and read here."""
    serialize(connection, wg_id)
    rows = connection.execute(_HOLD, (wg_id, *root, *root)).fetchall()
    return [row for row in rows if (int(row[0]), str(row[1])) != root]


def detach(connection: Connection, wg_id: UUID, rows: Sequence[tuple[Any, ...]]) -> list[Change]:
    """Before a person's link is removed (`agent_hub.contexts.store.unlink`): the links marked with it (`hold`) take
    the oldest of them as their root - it loses its mark, the others are marked with it -, so the pull request
    stays in the open list; the links changed, nothing when no link is marked with it."""
    if not rows:
        return []
    oldest = min(rows, key=_age)
    heir = (int(oldest[0]), str(oldest[1]))
    changes: list[Change] = []
    for row in rows:
        key = (int(row[0]), str(row[1]))
        target = None if key == heir else heir
        changes.append(Change(epoch=key[0], tag=key[1], task_id=row[2], same=target))
    _set_marks(connection, wg_id, [((change.epoch, change.tag), change.same) for change in changes])
    return changes


def _age(row: tuple[Any, ...]) -> tuple[datetime, int, bytes]:
    """The order of the oldest link: its creation, then the epoch, then the tag byte by byte (`COLLATE "C"`)."""
    return row[3], int(row[0]), str(row[1]).encode()


@dataclass(frozen=True)
class Actor:
    """Who named the tags: a device for a session (`kind` `device`, with the session's IDs) or a member (`user`)."""

    kind: str
    id: UUID
    org_id: UUID
    session_id: UUID | None = None
    device_id: UUID | None = None


def audit(connection: Connection, wg_id: UUID, actor: Actor, changes: Sequence[Change], *, now: datetime) -> None:
    """One audit row `pr.same {epoch, same_epoch, same_tag}` per changed link, its task and its tag the target
    (contracts/audit/pr.same.json), appended in one statement (`append_audits`); nothing, and no audit lock, without a
    change."""
    if not changes:
        return
    append_audits(
        connection,
        [
            AuditRow(
                at=now,
                actor_kind=actor.kind,
                actor_id=actor.id,
                action=SAME,
                result="ok",
                org_id=actor.org_id,
                wg_id=wg_id,
                task_id=change.task_id,
                session_id=actor.session_id,
                device_id=actor.device_id,
                target_kind="pr_link",
                target_id=change.tag,
                detail={
                    "epoch": change.epoch,
                    "same_epoch": None if change.same is None else change.same[0],
                    "same_tag": None if change.same is None else change.same[1],
                },
            )
            for change in changes
        ],
    )


def mark(
    connection: Connection,
    wg_id: UUID,
    actor: Actor,
    places: Sequence[tuple[int, str]],
    *,
    now: datetime,
    online_seconds: int = 0,
) -> int:
    """`record` and `audit` in one: the number of links changed. The links marked are one pull request in the lists and
    figures from now on, so their stored states and the figures change in this transaction
    (`agent_hub.contexts.linkstates.renew`), between the locks of the links and the audit lock."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this module

    changes = record(connection, wg_id, places)
    if changes:
        linkstates.hold(connection, wg_id)
        linkstates.renew(connection, wg_id, [(changes[0].epoch, changes[0].tag)], now=now, online=online_seconds)
    audit(connection, wg_id, actor, changes, now=now)
    return len(changes)
