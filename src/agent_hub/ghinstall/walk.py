"""The walk: the stored deliveries of an App's installations into the mirror, one at a time (ADR-2032 S5a).

The job `ghinstall.pass` (`agent_hub.ghinstall.jobs`) reads `hub.github_delivery_raw` in the order of `seq` after its
own position (`hub.gh_installation_position`), only the deliveries of `facts.EVENTS` by the partial index
`github_delivery_raw_installations`, outside GitHub's request and after the webhook route's commit, like the relay of
ADR-1937 and the projector of S3a; it has a position of its own, so its switch, its failures and the projector's
rebuild never touch each other. One delivery is one transaction:

1. `LOCK`: a try lock keeps a second hub process out without waiting (the projector's pattern);
2. `POSITION`, then `NEXT`: the next stored delivery of those events with the kind and App of the hook it came
   through (`hub.github_hook` by its primary key);
3. its facts (`facts.read`) are written in a savepoint (`apply`);
4. `ADVANCE` moves the position.

**Only GitHub's word.** A fact is taken only from a delivery of an `app` hook, whose secret is the App's own: an
`installation` event reaches only an App's webhook (cap 34 of the plan), so a delivery of these events through an
`owner` hook, or one naming another App than its hook's (`installation.app_id`) or an installation the mirror holds for
another App, is `refused` and writes nothing. S2's route stores an `app` hook's delivery only for an installation a
public organization bound (`webhooks.store.BOUND_LOCK`); the deliveries of an installation nobody bound are not stored,
and the comparison seeds such an installation from the read (`agent_hub.ghinstall.compare`).

**The order.** An installation's row follows GitHub's `installation.updated_at`, a tie the later delivery, so an
older delivery that arrives late changes nothing of it; `deleted` is final (a new installation has a new ID), and a
row the read wrote (`source` `read`) takes the next delivery's facts. An installation's repositories and an account's
login follow the order of arrival, since their payload carries no time of their own; a pair that arrives out of order
leaves the wrong state until the next read of the installation's repositories shows it (`compare`). A change of
`repository_selection` makes the set unknown (`repos_known` false, `selection`): GitHub then leaves an array empty (cap
19), so only the next read gives the set again.

**What fails.** A delivery whose payload lacks a field (`facts.Missing`) or fails otherwise inside the savepoint is
rolled back alone, counted `failed` and logged, and the position moves on; an error of the database itself
(`projector.DATABASE_ERRORS` of S3a) rolls the whole step back, so the next pass takes the delivery again.

Statements of a delivery: the lock, the position, the next delivery, the savepoint, the installation's row `FOR UPDATE`
and at most its write, the owner's write, one write per `BATCH` repositories, the savepoint's release and the position:
for a delivery of `n` repositories at most 9 + ceil(n / `BATCH`). Every statement reads by a primary key or the partial
index. The walked outcomes are counted in memory (`figures.FIGURES`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.ghinstall import facts
from agent_hub.ghinstall.figures import FIGURES
from agent_hub.ghmirror.projector import DATABASE_ERRORS

LOG = logging.getLogger("agent_hub.ghinstall")
PASS_LIMIT = 500
"""Deliveries one pass walks at most; the walk reads only the deliveries of `facts.EVENTS`, which are rare."""
BATCH = 200
"""Repositories one statement writes, as plan section 9 bounds the commit rows of a `push`."""

LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.gh_installation'))"
POSITION = "SELECT seq FROM hub.gh_installation_position WHERE id = 1"
NEXT = (
    "SELECT r.seq, r.event, r.body, r.received_at, h.kind, h.app_id FROM hub.github_delivery_raw r"
    " LEFT JOIN hub.github_hook h ON h.id = r.hook_id WHERE r.seq > %s"
    " AND r.event IN ('installation', 'installation_repositories', 'installation_target', 'repository')"
    " ORDER BY r.seq LIMIT 1"
)
"""The next delivery of `facts.EVENTS` by the partial index `github_delivery_raw_installations` (the same predicate)."""
ADVANCE = "UPDATE hub.gh_installation_position SET seq = %s, moved_at = %s WHERE id = 1 AND seq < %s"
READ = (
    "SELECT app_id, as_of, seq, repository_selection, repos_known, unknown_reason, deleted, source"
    " FROM hub.gh_installation WHERE id = %s FOR UPDATE"
)
WRITE = (
    "INSERT INTO hub.gh_installation (id, app_id, account_id, account_login, target_type, repository_selection,"
    " permissions, events, suspended, deleted, repos_known, unknown_reason, as_of, seq, written_at, source)"
    " VALUES (%(id)s, %(app_id)s, %(account_id)s, %(account_login)s, %(target_type)s, %(selection)s, %(permissions)s,"
    " %(events)s, %(suspended)s, %(deleted)s, %(known)s, %(reason)s, %(as_of)s, %(seq)s, %(at)s, 'delivery')"
    " ON CONFLICT (id) DO UPDATE SET app_id = EXCLUDED.app_id, account_id = EXCLUDED.account_id,"
    " account_login = EXCLUDED.account_login, target_type = EXCLUDED.target_type,"
    " repository_selection = EXCLUDED.repository_selection, permissions = EXCLUDED.permissions,"
    " events = EXCLUDED.events, suspended = EXCLUDED.suspended, deleted = EXCLUDED.deleted,"
    " repos_known = EXCLUDED.repos_known, unknown_reason = EXCLUDED.unknown_reason, as_of = EXCLUDED.as_of,"
    " seq = EXCLUDED.seq, written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
ACCOUNT = (
    "UPDATE hub.gh_installation SET account_id = %s, account_login = %s, seq = %s, written_at = %s, source = 'delivery'"
    " WHERE id = %s AND NOT deleted"
)
"""The account's new login of `installation_target` `renamed` on its installation's row."""
OWNER = (
    "INSERT INTO hub.gh_owner (id, login, kind, seq, written_at, source) VALUES (%s, %s, %s, %s, %s, 'delivery')"
    " ON CONFLICT (id) DO UPDATE SET login = EXCLUDED.login, kind = EXCLUDED.kind, seq = EXCLUDED.seq,"
    " written_at = EXCLUDED.written_at, source = EXCLUDED.source"
    " WHERE hub.gh_owner.seq IS NULL OR hub.gh_owner.seq < EXCLUDED.seq"
)
MEMBERS = (
    "INSERT INTO hub.gh_installation_repo (installation_id, repository_id, full_name, removed, seq, written_at, source)"
    " SELECT %s::bigint, t.id, t.name, t.removed, %s::bigint, %s::timestamptz, %s::text"
    " FROM unnest(%s::bigint[], %s::text[], %s::boolean[])"
    " AS t(id, name, removed) ON CONFLICT (installation_id, repository_id) DO UPDATE SET"
    " full_name = EXCLUDED.full_name, removed = EXCLUDED.removed, seq = EXCLUDED.seq,"
    " written_at = EXCLUDED.written_at, source = EXCLUDED.source"
)
"""Up to `BATCH` repositories of one installation as held or removed, by the delivery `seq` (`source` `delivery`) or
by the read (seq null, `source` `read`, `agent_hub.ghinstall.compare`)."""
REMOVE = (
    "UPDATE hub.gh_installation_repo SET removed = true, seq = %s, written_at = %s, source = 'delivery'"
    " WHERE installation_id = %s AND repository_id = %s AND NOT removed"
)
RENAME = (
    "UPDATE hub.gh_installation_repo SET full_name = %s, seq = %s, written_at = %s, source = 'delivery'"
    " WHERE installation_id = %s AND repository_id = %s"
)
STATEMENTS = (LOCK, POSITION, NEXT, ADVANCE, READ, WRITE, ACCOUNT, OWNER, MEMBERS, REMOVE, RENAME)


@dataclass(frozen=True)
class Stored:
    """The installation's row as `READ` gives it."""

    app_id: int
    as_of: datetime
    seq: int | None
    selection: str | None
    known: bool
    reason: str | None
    deleted: bool
    source: str


@dataclass(frozen=True)
class Delivery:
    """The delivery being walked: its `seq`, the time the route stored it and the App of its `app` hook (None for a hook
    of another kind or one that no longer exists)."""

    seq: int
    received_at: datetime
    app_id: int | None


def _stored(connection: Any, installation_id: int) -> Stored | None:
    row = connection.execute(READ, (installation_id,)).fetchone()
    if row is None:
        return None
    seq = None if row[2] is None else int(row[2])
    return Stored(int(row[0]), row[1], seq, row[3], bool(row[4]), row[5], bool(row[6]), str(row[7]))


def members(
    connection: Any,
    installation_id: int,
    repos: Sequence[facts.Repo],
    *,
    removed: bool,
    seq: int | None,
    at: datetime,
) -> int:
    """Write `repos` of an installation as held or removed (`MEMBERS`), `BATCH` per statement; the rows written."""
    unique = list({item.id: item for item in repos}.values())  # one row per repository: a statement writes each once
    source = "delivery" if seq is not None else "read"
    for start in range(0, len(unique), BATCH):
        chunk = unique[start : start + BATCH]
        connection.execute(
            MEMBERS,
            (
                installation_id,
                seq,
                at,
                source,
                [item.id for item in chunk],
                [item.full_name for item in chunk],
                [removed] * len(chunk),
            ),
        )
    return len(unique)


def _newer(found: facts.Installation, stored: Stored | None, as_of: datetime, seq: int) -> bool:
    """Whether the delivery's installation object replaces the row (module docstring: GitHub's time, a tie the later
    delivery; a row the read wrote takes it)."""
    if stored is None or stored.source != "delivery":
        return True
    if as_of != stored.as_of:
        return as_of > stored.as_of
    return stored.seq is None or seq > stored.seq


def _known(result: facts.Facts, stored: Stored | None, selection: str | None) -> tuple[bool, str | None]:
    """Whether the installation's set of repositories stays known after this delivery, with the reason when not."""
    if result.action == "created":
        return (True, None) if result.listed is not None else (False, "listing")
    known, reason = (stored.known, stored.reason) if stored is not None else (False, "listing")
    if stored is not None and stored.selection is not None and selection is not None and selection != stored.selection:
        return False, "selection"
    return known, reason


def _installation(connection: Any, result: facts.Facts, delivery: Delivery, stored: Stored | None) -> bool:
    """An `installation` or `installation_repositories` delivery (module docstring); whether it wrote a row."""
    found = result.installation
    assert found is not None and delivery.app_id is not None
    seq, at = delivery.seq, delivery.received_at
    as_of = found.as_of or at
    wrote = False
    if _newer(found, stored, as_of, seq):
        selection = result.selection or found.selection
        known, reason = _known(result, stored, selection)
        deleted = result.action == "deleted"
        suspended = result.action == "suspend" or (found.suspended and result.action != "unsuspend")
        connection.execute(
            WRITE,
            {
                "id": found.id,
                "app_id": delivery.app_id,
                "account_id": found.account.id,
                "account_login": found.account.login,
                "target_type": found.target_type,
                "selection": selection,
                "permissions": list(found.permissions),
                "events": list(found.events),
                "suspended": suspended,
                "deleted": deleted,
                "known": known,
                "reason": reason,
                "as_of": as_of,
                "seq": seq,
                "at": at,
            },
        )
        wrote = True
    connection.execute(OWNER, (found.account.id, found.account.login, found.account.kind, seq, at))
    if result.action == "deleted":
        return True
    if result.listed:
        wrote = members(connection, found.id, result.listed, removed=False, seq=seq, at=at) > 0 or wrote
    if result.added:
        wrote = members(connection, found.id, result.added, removed=False, seq=seq, at=at) > 0 or wrote
    if result.removed:
        wrote = members(connection, found.id, result.removed, removed=True, seq=seq, at=at) > 0 or wrote
    return True if result.action == "created" else wrote


def _repository(connection: Any, result: facts.Facts, delivery: Delivery, stored: Stored | None) -> bool:
    """A `repository` delivery of an installation (module docstring); whether it wrote a row."""
    found = result.repository
    assert found is not None and result.installation_id is not None
    if stored is None or stored.deleted:
        return False
    seq, at, installation_id = delivery.seq, delivery.received_at, result.installation_id
    if result.change == "added":
        if stored.selection != "all":
            return False  # a selected installation's new repository comes as `installation_repositories`
        return members(connection, installation_id, [found], removed=False, seq=seq, at=at) > 0
    statement, params = (
        (REMOVE, (seq, at, installation_id, found.id))
        if result.change == "removed"
        else (RENAME, (found.full_name, seq, at, installation_id, found.id))
    )
    return connection.execute(statement, params).rowcount > 0


def apply(connection: Any, result: facts.Facts, delivery: Delivery) -> str:
    """Write the facts of one delivery in the caller's savepoint (module docstring); the outcome it is counted by."""
    if result.skipped is not None:
        return "skipped"
    if delivery.app_id is None or result.installation_id is None:
        return "refused"  # not an App's webhook: nothing of an installation is taken from it
    named = result.installation.app_id if result.installation is not None else None
    if named is not None and named != delivery.app_id:
        return "refused"
    stored = _stored(connection, result.installation_id)
    if stored is not None and stored.app_id != delivery.app_id:
        return "refused"
    if stored is not None and stored.deleted:
        return "unchanged"
    if result.installation is not None:
        wrote = _installation(connection, result, delivery, stored)
    elif result.owner is not None:
        owner = result.owner
        connection.execute(OWNER, (owner.id, owner.login, owner.kind, delivery.seq, delivery.received_at))
        connection.execute(ACCOUNT, (owner.id, owner.login, delivery.seq, delivery.received_at, result.installation_id))
        wrote = True
    else:
        wrote = _repository(connection, result, delivery, stored)
    return "projected" if wrote else "unchanged"


@dataclass(frozen=True)
class Step:
    """One walked delivery: its `seq`, event and outcome."""

    seq: int
    event: str
    outcome: str


def _payload(body: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


BUSY = Step(0, "", "busy")
"""What `walk_one` answers while another walk holds the lock: this pass walks nothing and has not caught up."""


def walk_one(connection: Any, now: datetime) -> Step | None:
    """Walk the next stored delivery of `facts.EVENTS` in the caller's transaction; None when none waits, `BUSY` when
    another walk runs."""
    if not connection.execute(LOCK).fetchone()[0]:
        return BUSY
    position = int(connection.execute(POSITION).fetchone()[0])  # seeded by the migration
    row = connection.execute(NEXT, (position,)).fetchone()
    if row is None:
        return None
    seq, event = int(row[0]), str(row[1])
    app_id = int(row[5]) if row[4] == "app" and row[5] is not None else None
    delivery = Delivery(seq, row[3], app_id)
    payload = _payload(bytes(row[2]))
    if payload is None:
        outcome = "failed"
        FIGURES.failed("apply")
    else:
        try:
            with connection.transaction():
                outcome = apply(connection, facts.read(event, payload), delivery)
        except DATABASE_ERRORS:
            raise
        except Exception as exc:  # the delivery's own: its savepoint is rolled back alone, the position moves on
            LOG.warning("ghinstall.walk seq=%d event=%s failed (%s)", seq, event, type(exc).__name__)
            FIGURES.failed("apply")
            outcome = "failed"
    connection.execute(ADVANCE, (seq, now, seq))
    return Step(seq, event, outcome)


def drain(context: Any, limit: int = PASS_LIMIT, clock: Callable[[], datetime] | None = None) -> bool:
    """One pass of the walk: whether it reached the newest stored delivery of `facts.EVENTS` (it took fewer than
    `limit` and no other walk held the lock); the outcomes are counted after each step's commit."""
    now_of = clock or context.clock
    for _ in range(limit):
        with transaction(context.pool) as connection:
            step = walk_one(connection, now_of())
        if step is None:
            return True
        if step is BUSY:
            return False
        FIGURES.walked(step.event, step.outcome)
    return False
