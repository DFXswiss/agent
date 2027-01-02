"""The occasions on which the hub decides the model access of live sessions again, besides what their runners report
(KONZEPT E-73, ADR-818 section 6, step 4).

An observation, a reading and a refusal reach the hub as outbox items (`agent_hub.models.outbox`); everything else
that can change which access a session may use is a write of the hub itself. Neither decides in its own transaction:
the writer keeps its fact and one open row of `hub.access_pending`, and the notification worker decides the sessions
right after the answer, one session per short transaction (`agent_hub.models.pending`, ADR-1191 section 4). This
module names the sessions of each occasion:

- `owner_sessions(...)` - the owner's access settings changed (`user_settings.model_access`, `fallback_own_to_dfx`,
  `fallback_operator_to_platform`, the preferred model): the owner's live sessions;
- `task_sessions(...)` - the task's consent to DFX access was given, or the task's model changed: the task's live
  sessions;
- `credential_sessions(...)` - a record of an owner's model access was stored (a new record or a new version) or
  removed: the owner's live sessions (an own record serves nobody else) - for a further subscription without the
  subagents that rest on another access (`_RESTS`): every renewal of a login stores the record, and the review looks
  at them in its time -, and for a further subscription the sessions on that
  record and - because a record that works again or a new one may serve them - the sessions that wait or have no
  access in an organization the one rule releases it for (`released_in`; a session that waits elsewhere is left to
  `review`) - with the switch `admin_private_accesses` also in an admin's private organization served for such an
  organization (ADR-1907, `shared.admin_orgs_of` and `shared.admin_private_of`; the same for `unserved`).
  For a further subscription the record's write is also the change of its release
  (ADR-788 section 4: the use is sealed in the record and mirrored with it, trigger `release`): a session on a
  subscription that is no longer released for its organization is moved at once. A stored own subscription ends the
  block a `401`/`403` put on it (`agent_hub.models.limits.renewed`), and a session that kept its order through that
  block gets the audit row `session.model_switched` with the cause `renewed` (HOT-26: the task's quiet line; its
  runner continues it on the renewed record). Its `exhausted` marks ended already in the transaction of the record's
  write (`new_version`), so its waiting sessions are decided again after the answer and run on the new login. A
  stored own subscription of the second program ends the blocks of its family's key alone (`limits.own_key` with the
  family), never the first program's, and a session pinned to that family that kept its order through the block gets
  the same row `renewed`;
- `new_version(...)` - in the transaction of the write of an owner's own subscription (both credential routes): the
  `exhausted` marks of its key end (`limits.renewed_marks`) unless the route can tell the new version is a login of
  the same account (`same_account`: a device's renewal of the stored login, or an upload naming the account the
  current version was named with, `agent_hub.subscriptions.accounts.same`). In the write, not in
  `credential_sessions`: the end of a mark is part of the write's fact, so it never waits for the decision after the
  answer (`agent_hub.models.pending`) nor depends on whether that decision succeeds;
- `unserved(...)` - new readings of some accesses reached the hub, or an answered request ended the block of one: the
  live sessions without an access that such an access may serve. A reading can end what left such a session without
  one - the block of a record, a subscription used up without a known release -, and nothing else would tell: an order
  without an access is no placement and names no access key, so neither a limit nor a reading of an access leads to its
  session by that key;
- `review(context)` - the periodic job `models.access_review` (`agent_hub.models.jobs`): release times pass without
  any event, so every `REVIEW_SECONDS` the hub decides again for the sessions whose wait has ended, and for the live
  sessions on a subscription of the organization: a release also ends by a membership, by the platform log or by a
  device's key eligibility, which no single write announces. A subagent that rests on its access without a wait uses
  no subscription until it works again, and most live sessions are such subagents: a pass looks at one of each group
  whose access ends together, at all of a group when the order of that one would change, and at each of them within
  `RESTING_SECONDS` (`Resting`); once one works it is looked at in every pass again. The review looks at
  every live session without an access as
  well: what left it without one - a limit without a release time, a refusal of its runner, a record that does not
  open - ends without an event that names the session. It also asks for the sessions whose order names an
  access with a limit that is not older than the order (`limits.undecided`): the decision that follows a reported
  observation or refusal is made after its push (`agent_hub.models.pending`) and may have failed, and nothing else
  would decide
  again for a session on an own subscription, an own API key or DFX access - the pass makes that decision within
  `REVIEW_SECONDS`, with the trigger `timer`. Most of these sessions keep their order, so the pass
  first looks at each without any lock (`access.changes`: no task row, no lock of the audit chain, no
  `ACCESS_LOCK`) and decides again - under the locks, in a short transaction of its own - only for a session whose
  order would change; the platform log is verified once per pass (`access.platform_once`), and the looks of a pass
  read each organization's subscriptions once (`Looks`). A session that fails is
  logged and does not stop the others. Each pass then asks, once per organization with a waiting session and in a
  short transaction of its own, whether its subscriptions as a whole are out and tells the admins once per outage
  (`outage`): a waiting order that stays decides nothing again, so no decision would write that notice; an
  organization that fails is logged and does not stop the others. A step that finds a lock held longer than a moment is
  left for a pass that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7).

The worker and `review` bind the hub configuration the decision needs (`agent_hub.scheduler.settings.bind`: the
platform root key and the model catalog), so an occasion decides in a hub process that placed no session yet. Every
decision goes through `agent_hub.models.access.decide_again`: a session whose order stays the same gets no new one, a
new order is announced to its device with the hint `reconcile {}` on `effects`, and the notification rows of a switch
go to `notices`, which the caller publishes after its commit.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from secrets import randbits
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import HubConfig
from agent_hub.credentials import records
from agent_hub.features import ADMIN_PRIVATE_ACCESSES
from agent_hub.jobs import turns
from agent_hub.models import access, limits, moves
from agent_hub.notifications import rules
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings as bound
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from agent_hub.subscriptions.shared import KINDS as SUBSCRIPTION_KINDS
from agent_hub.subscriptions.shared import SERVES_OWNER, Release, admin_orgs_of, admin_private_of, released_in

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")

SUBSCRIPTION, API_KEY = "claude_subscription", "anthropic_api_key"
PROGRAM_KINDS = frozenset({"openai_api_key", "openai_subscription"})
"""The second agent program's own records under `CK` (the owner decision of 2026-12-14, ADR-1027): a model access of
the sessions pinned to its family exactly like the first program's (`agent_hub.models.access.own_step`)."""
PROGRAM_SUBSCRIPTIONS = {"openai_subscription": "openai"}
"""The second program's own subscription by its family: a stored one ends the blocks (`limits.renewed`) and the marks
(`limits.renewed_marks`) of its key."""
KINDS = frozenset({SUBSCRIPTION, API_KEY}) | PROGRAM_KINDS
"""The credential kinds that are a model access."""
REVIEW_SECONDS = 60.0
RESTING_SECONDS = 900.0
"""How often the review looks at a subagent that rests on its access without a wait (`Resting`)."""
REVIEWED: turns.Turns[UUID] = turns.Turns("models.access_review")
"""The sessions of the review another transaction's lock left over (`agent_hub.jobs.turns`)."""
TOLD: turns.Turns[UUID] = turns.Turns("models.access_review")
"""The organizations whose notice of an outage another transaction's lock left over."""

_ORDERED = (
    "SELECT s.id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND "
)
_OF_OWNER = _ORDERED + "s.owner_id = %s ORDER BY s.id"
_OF_TASK = _ORDERED + "s.task_id = %s ORDER BY s.id"
_UNSERVED = "(a.wait IS NOT NULL OR a.kind IS NULL)"
"""An order a new access can serve at once: it waits, or it names no access (`access.applies`: such an order is no
placement, so no access key and no limit leads to its session)."""
_WAITING_IN = _ORDERED + _UNSERVED + " AND s.org_id::text = ANY(%s) ORDER BY s.id"
_WAITING_ORGS = (
    "SELECT DISTINCT s.org_id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND " + _UNSERVED
)
"""The organizations with a live session that waits or has no access (bounded by the sessions the devices run)."""
_WITHOUT_IN = _ORDERED + "a.kind IS NULL AND s.org_id::text = ANY(%s) ORDER BY s.id"
_WITHOUT_OF = _ORDERED + "a.kind IS NULL AND s.owner_id::text = ANY(%s) ORDER BY s.id"
_OWN_USE_OF = (
    "SELECT DISTINCT c.owner_id::text FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND c.owner_kind = 'user' AND "
    + SERVES_OWNER.format(c="c")
)
"""The persons that use one of some records for their own sessions (`shared.own_used`), by the records' primary key."""
_WITHOUT_ORGS = (
    "SELECT DISTINCT s.org_id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND a.kind IS NULL"
)
"""The live sessions without an access in some organizations and of some owners, and the organizations that have
one."""
_RESTS = (
    "s.depth > 0 AND s.state IN ('idle', 'suspended') AND s.wait_until IS NULL AND s.retry_wait_until IS NULL"
    " AND a.wait IS NULL AND a.kind IS NOT NULL"
)
"""A subagent whose turn ended, that nothing continues by itself and whose order names an access without a wait. A main
session is none of them: the hold by urgency is judged for it in every pass (ADR-1148 section 4)."""
_OF_OWNER_BUT_RESTING = _ORDERED + "s.owner_id = %s AND NOT (" + _RESTS + ") ORDER BY s.id"
"""The owner's live sessions with an order but the resting subagents (`credential_sessions`)."""
_GROUP = "s.owner_id::text, s.org_id::text, s.device_id::text, s.bound_family, a.kind, a.source, a.key"
"""What decides whether an access ends without an event (module docstring, `review`): the release of the subscription
for the organization, the memberships of its owner and the session's, and the eligibility of the device's key."""
_DUE = (
    "SELECT s.id, " + _RESTS + ", " + _GROUP + " FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND ((a.wait IS NOT NULL AND (a.wait->>'until')::timestamptz <= %s)"
    " OR (a.applied AND a.source IN ('shared', 'file')) OR a.kind IS NULL) ORDER BY s.id"
)
"""The live sessions whose wait has ended, those on a subscription of the organization and those without an access
(only live sessions: the answer is bounded by the sessions the devices run), each with whether it rests (`_RESTS`)
and its group (`_GROUP`)."""
_RENEWED = (
    "SELECT s.id, s.task_id, s.device_id, s.model_id FROM hub.session s JOIN hub.session_access a"
    " ON a.session_id = s.id WHERE s.id = ANY(%s) AND s.owner_id = %s AND s.state NOT IN ('stopped', 'failed')"
    " AND a.applied AND a.kind = 'subscription' AND a.source = 'own' ORDER BY s.id"
)
"""The owner's live sessions among some that still run on the own subscription by an order a runner carried out."""


def _sessions(connection: Connection, query: str, *values: object) -> list[UUID]:
    return [UUID(str(row[0])) for row in connection.execute(query, values).fetchall()]


def owner_sessions(connection: Connection, owner: UUID) -> list[UUID]:
    """The owner's live sessions with an order (`settings`, module docstring), by ID."""
    return _sessions(connection, _OF_OWNER, owner)


def task_sessions(connection: Connection, task_id: UUID) -> list[UUID]:
    """The task's live sessions with an order (`task`, module docstring), by ID."""
    return _sessions(connection, _OF_TASK, task_id)


_STORED_VERSION = "SELECT version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"
"""The stored version, read after the owner's principal is locked (`new_version`): the judgement of a late `429` reads
the record's write time under a share lock of that row (`limits._RENEWED`), so it either commits before the marks end
(and its mark ends with them) or waits and reads the new write time - also on a first store or one after a removal,
when no record row exists to lock."""


def new_version(
    connection: Connection, owner: UUID, kind: str, now: datetime, *, expected_version: int, same_account: bool
) -> None:
    """A new version of the owner's own record of `kind` is about to be written in this transaction (module
    docstring): for an own subscription of either program that is not a login of the same account, the `exhausted`
    marks of its key end (`limits.renewed_marks`); nothing for any other kind. Only while the stored version (0 without
    a record) is the write's `expected_version`: a repeat of the bytes stored already is an idempotent retry that
    writes no version (`agent_hub.credentials.records.put_record`), and any other version is refused. Called before
    the write appends its audit rows; a write refused later rolls the end back. An outbox push takes the lock of the
    audit chain and the same rows in either order (`agent_hub.outbox.process`, rule 2), so the credential routes run a
    write PostgreSQL aborts as a deadlock victim once more, as the outbox route does
    (`agent_hub.credentials.routes._in_transaction`)."""
    if same_account or (kind != SUBSCRIPTION and kind not in PROGRAM_SUBSCRIPTIONS):
        return
    records.lock_owner(connection, owner)  # the write takes it next as well (`records.put_record`)
    # the record before the marks, as a reading's push takes them (`agent_hub.subscriptions.accounts.NAME`)
    row = connection.execute(_STORED_VERSION + " FOR UPDATE", (owner, kind)).fetchone()
    if (0 if row is None else int(row[0])) != expected_version:
        return
    limits.renewed_marks(connection, owner, now, PROGRAM_SUBSCRIPTIONS.get(kind))


def _renewed(
    connection: Connection, owner: UUID, now: datetime, family: str | None = None, stored: datetime | None = None
) -> None:
    """The owner's own subscription was stored again at `stored` - the first program's, or with `family` that further
    program's record: the blocks of its key the hub kept by then end (`limits.renewed`; a block made after the store
    holds, also when the decision is made again later), and each live session that kept its order through the
    block gets the row `renewed` (module docstring; `access._holds` keeps such a session of either program). The
    caller holds the lock of the audit chain and the task rows of these sessions already (`end_blocks`): `lock_task`
    reads a row this transaction holds, but for a block that was committed in between, whose task row it locks."""
    blocked = limits.renewed(connection, owner, now, family, stored=stored)
    for session, task_id, device, model in connection.execute(_RENEWED, (blocked, owner)).fetchall():
        row = lock_task(connection, task_id)
        assert row is not None  # a session names its task
        shown = moves.Session(UUID(str(session)), device, model, model)
        moves.stayed(connection, row, shown, "subscription", moves.RENEWED, now=now)


def credential_sessions(
    connection: Connection,
    owner: UUID,
    kind: str,
    now: datetime,
    *,
    config: HubConfig,
    record: UUID | None = None,
    removed: bool = False,
    stored: datetime,
) -> list[UUID]:
    """A record of the owner's model access was stored at `stored` (the time of the request), or
    `removed` (module docstring): `record` names a further
    subscription, None the owner's own (primary) record of `kind`. The sessions to decide again (with the trigger
    `access.STORED`, for a further subscription `access.RELEASE`, `agent_hub.models.pending`); `kind` is one of
    `KINDS` - `pending.credential` leaves no row for any other kind. A stored own subscription ends the blocks of its
    key here, in the caller's transaction, before any of the sessions is decided."""
    bound.bind(config)
    # an own record serves its owner's sessions only - the waiting ones among them are asked with the others
    found = set(_sessions(connection, _OF_OWNER if record is None else _OF_OWNER_BUT_RESTING, owner))
    if record is not None:
        found.update(limits.sessions_on(connection, [str(record)]))
        found.update(_waiting_for(connection, record, config))
    if record is None and not removed:
        end_blocks(connection, owner, kind, now, stored)
    return sorted(found)


def end_blocks(connection: Connection, owner: UUID, kind: str, now: datetime, stored: datetime) -> None:
    """The owner's own record of `kind` was stored at `stored`: for a subscription, the blocks of its key end and the
    sessions that ran on through them get their row (`_renewed`). Which blocks are there to end is looked up without a
    lock first: most logins end none, and such a one takes neither the lock of the audit chain nor a task row, however
    many live sessions its owner has (#4724). Only the tasks of the sessions that made the blocks are locked, so the row
    of another task holds nobody up at the lock of the audit chain. Only the worker of `hub.access_pending` calls this:
    for a request the blocks are over from the commit of the login on (`limits._RENEWING`)."""
    family = SUBSCRIPTION if kind == SUBSCRIPTION else PROGRAM_SUBSCRIPTIONS.get(kind)
    if family is None:
        return
    # the second program's own record ends the blocks of its family's key alone (`limits.own_key`), and a pinned
    # session that kept its order through such a block (`access._holds`) gets the row `renewed`, as the first program's
    further = None if family == SUBSCRIPTION else family
    blocking = limits.renews(connection, owner, further, stored=stored)
    if not blocking:
        return
    # the lock of the audit chain and then the task rows, in one order, before the first row `renewed` is written
    access.lock_tasks(connection, blocking)
    _renewed(connection, owner, now, further, stored)


def _waiting_for(connection: Connection, record: UUID, config: HubConfig) -> list[UUID]:
    """The sessions that wait, or have no access, in an organization the one rule releases the further subscription
    `record` for (`released_in`, ADR-788): only they can be served by it. A session that waits anywhere else is not
    asked - the periodic job decides again for it when its wait ends, and for one without an access in every pass
    (`review`)."""
    orgs = [str(row[0]) for row in connection.execute(_WAITING_ORGS).fetchall()]
    platform = platform_state(connection, config.platform_root_key)
    released = released_in(connection, _asked(connection, orgs, config), platform, kinds=SUBSCRIPTION_KINDS)
    served = {org for release in released if release.id == record for org in release.orgs()}
    return _sessions(connection, _WAITING_IN, _with_private(connection, served, config))


def _asked(connection: Connection, orgs: Sequence[str], config: HubConfig) -> list[str]:
    """`orgs` (organizations with a session to look at) and the organizations an admin's private organization among
    them is served for (ADR-1907, `shared.admin_orgs_of`, the reading without a device): a release for one of those may
    serve such a session."""
    on = config.features.enabled(ADMIN_PRIVATE_ACCESSES)
    return sorted({*orgs, *admin_orgs_of(connection, orgs, on=on)})


def _with_private(connection: Connection, served: Iterable[str], config: HubConfig) -> list[str]:
    """The organizations `served` and the admins' private organizations served for one of them (ADR-1907,
    `shared.admin_private_of`), sorted."""
    found = set(served)
    on = config.features.enabled(ADMIN_PRIVATE_ACCESSES)
    return sorted(found | set(admin_private_of(connection, sorted(found), on=on)))


class Seen:
    """What a drain of `agent_hub.models.pending` knows already within one read of open rows. Every one of these rows
    was committed with its fact before the read, so whatever was read after it holds for all of them."""

    def __init__(self) -> None:
        self.looked: dict[UUID, datetime] = {}
        """The sessions looked at or decided since the read, with the time they were judged at."""
        self.released: dict[tuple[str, ...], list[Release]] = {}
        """The subscriptions released for some organizations (`released_in`), read once per read of rows."""

    def covers(self, session: UUID, fact: datetime) -> bool:
        """The session was judged at a time that is not before `fact`: looking at it for `fact` finds nothing new."""
        at = self.looked.get(session)
        return at is not None and at >= fact


def unserved(
    connection: Connection,
    keys: Sequence[str],
    config: HubConfig,
    verified: access.Verified | None = None,
    seen: Seen | None = None,
) -> list[UUID]:
    """The live sessions without an access that a new reading of the accesses `keys` (`limits.ACCESS_KEY`) may serve,
    by ID: for an owner's own subscription (`own:<owner>`, or `own:<family>:<owner>` of a further program's family)
    the owner's sessions; for a further subscription the sessions of the organizations the one rule releases it for
    (`released_in`, as `_waiting_for`), and those of its owner while its use names the own sessions (`_OWN_USE_OF`). An
    order without an access is no placement and names no access key (`access.applies`), so no reading of an access leads
    to its session by that key. The platform log is verified only when a session without an access exists and a key
    needs it. `verified` and `seen`: the platform state and the releases the caller's drain read already."""
    orgs = [str(row[0]) for row in connection.execute(_WITHOUT_ORGS).fetchall()]
    if not orgs:
        return []
    # `own:<owner>` and a further program's `own:<family>:<owner>` alike: the owner (`limits.owned`)
    owners = sorted({limits.owned(key)[1] for key in keys if key.startswith(limits.OWN)})
    records = {key for key in keys if limits.RECORD_RE.fullmatch(key)}
    if records:
        owners += [str(row[0]) for row in connection.execute(_OWN_USE_OF, (sorted(records),)).fetchall()]
    found = set(_sessions(connection, _WITHOUT_OF, owners))
    if records:
        kept = Seen() if seen is None else seen
        asked = tuple(_asked(connection, orgs, config))
        if asked not in kept.released:
            platform = (verified or access.platform_once(config.platform_root_key))(connection)
            kept.released[asked] = released_in(connection, asked, platform, kinds=SUBSCRIPTION_KINDS)
        released = kept.released[asked]
        served = {org for release in released if str(release.id) in records for org in release.orgs()}
        found.update(_sessions(connection, _WITHOUT_IN, _with_private(connection, served, config)))
    return sorted(found)


Group = tuple[str | None, ...]
"""What the resting subagents (`_RESTS`) share whose access ends together (`_GROUP`)."""


class Resting:
    """Which resting subagents (`_RESTS`) a pass looks at. An access that ends without an event ends for a whole `Group`
    at once, so a pass looks at one of each group at least, and at the others of it when the order of that one would
    change (`review`): such an end is found as soon as if every one was looked at. Of a large group it takes the share
    that covers all of it within `RESTING_SECONDS`, the longest not looked at first. One whose look failed or was not
    reached is looked at in every pass until it succeeds, besides that share, so it takes the place of no other. Kept
    in the process only: after a restart each group is looked at in the first pass as in any other, and the order
    within it begins at random."""

    def __init__(self) -> None:
        self._looked: dict[UUID, tuple[datetime, int]] = {}
        """When each was looked at, or first seen here, and its place among those of the same time."""
        self._owed: set[UUID] = set()

    def due(self, groups: Mapping[Group, Sequence[UUID]], now: datetime) -> list[UUID]:
        """The ones this pass looks at of `groups` (every resting subagent now)."""
        resting = [session for members in groups.values() for session in members]
        self._looked = {session: self._looked.get(session) or (now, randbits(32)) for session in resting}
        self._owed.intersection_update(resting)
        found = sorted(self._owed)
        for members in groups.values():
            others = sorted((session for session in members if session not in self._owed), key=self._looked.__getitem__)
            found.extend(others[: math.ceil(len(others) * REVIEW_SECONDS / RESTING_SECONDS)])
        self.owe(found)
        return found

    def owe(self, sessions: Iterable[UUID]) -> None:
        """The pass is about to look at the sessions: each stays due until it did (`looked`)."""
        self._owed.update(sessions)

    def looked(self, session: UUID, now: datetime) -> None:
        """The pass found at `now` looked at the session."""
        self._owed.discard(session)
        self._looked[session] = (now, randbits(32))


RESTING = Resting()


def _due(connection: Connection, now: datetime) -> tuple[list[UUID], dict[UUID, Sequence[UUID]]]:
    """The sessions a pass looks at, by ID, and each resting subagent with its whole group."""
    every, groups = set(limits.undecided(connection, now)), dict[Group, list[UUID]]()
    for session, rests, *shared in connection.execute(_DUE, (now,)).fetchall():
        if rests:
            groups.setdefault(tuple(shared), []).append(UUID(str(session)))
        else:
            every.add(UUID(str(session)))
    every.update(RESTING.due(groups, now))
    return sorted(every), {session: members for members in groups.values() for session in members}


def review(context: Any) -> int:
    """One pass of the periodic job (module docstring); the sessions looked at."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    with context.pool.connection() as connection:
        with connection.transaction():
            now = context.clock()
            due, groups = _due(connection, now)
        # the looks read the open holds of all of them in one statement, only when the rule asks (ADR-1148 section 4)
        verified.holds.expect(due)
        looks = Looks(verified, now)
        with REVIEWED.round() as pass_:
            _review_all(context, connection, pass_.turns(due), pass_, looks)
            # the access of one resting subagent ended: the others of its group are looked at in this pass
            ended = sorted({member for session in looks.changed for member in groups.get(session, ())}.difference(due))
            RESTING.owe(ended)
            verified.holds.expect(ended)
            _review_all(context, connection, pass_.turns(ended, whole=False), pass_, looks)
        with connection.transaction():
            orgs = waiting_orgs(connection)
        with TOLD.round() as pass_:
            for org in pass_.turns(orgs):
                with pass_.step(org) as wait_ms:
                    _review_outage(context, connection, org, verified, wait_ms)
    return len(due) + len(ended)


class Looks:
    """What the looks of one pass share (`access.changes`): the prepared subscriptions of an organization are read once
    per pass, not once per session (ADR-1191). `now` is the time the pass found its sessions at, which those reads are
    kept under. A decision never uses them: it reads everything again under its locks. What commits during the pass is
    decided by its own occasion, and the next pass looks again."""

    def __init__(self, verified: access.Pass, now: datetime) -> None:
        self.verified = verified
        self.now = now
        self.changed: set[UUID] = set()
        """The sessions whose order would change."""
        self._reads: dict[Any, Any] = {}
        """As `access.Pass.shared` holds them for a decision."""

    def change(self, connection: Connection, session: UUID) -> bool:
        """`access.changes` of one session."""
        self.verified.shared = self._reads
        try:
            changed = access.changes(connection, session, self.now, self.verified)
        finally:
            self.verified.shared = None
        if changed:
            self.changed.add(session)
        return changed


def _review_all(
    context: Any, connection: Connection, sessions: Iterable[UUID], pass_: turns.Round[UUID], looks: Looks
) -> None:
    """Look at `sessions` in the steps of the pass; one that failed or was not reached stays due (`Resting`)."""
    for session in sessions:
        with pass_.step(session) as wait_ms:
            if _review_session(context, connection, session, looks, wait_ms):
                RESTING.looked(session, looks.now)


def _review_session(context: Any, connection: Connection, session: UUID, looks: Looks, wait_ms: int) -> bool:
    """Decide one session of the review again when its order would change (`looks`). False when that failed: a failure
    is logged and stops no other session, a lock held longer than `wait_ms` is raised (`REVIEWED`)."""
    effects, notices = Effects(), list[Notification]()
    try:
        with connection.transaction():
            # a look without locks first: a session whose order stays holds up no placement
            if not looks.change(connection, session):
                return True
        with connection.transaction():
            turns.bound(connection, wait_ms)
            access.decide_again(
                connection,
                [session],
                context.clock(),
                trigger=access.TIMER,
                effects=effects,
                notices=notices,
                verified=looks.verified,
                # no request waits for the review: the hold by urgency begins and ends here (ADR-1148)
                after_answer=True,
            )
    except turns.REFUSED:
        raise
    except Exception as error:
        LOG.warning("access.review_failed session=%s error=%s", session, type(error).__name__)
        return False
    effects.flush()
    publish_rows(notices, context.pool)
    return True


def _review_outage(context: Any, connection: Connection, org: UUID, verified: access.Pass, wait_ms: int) -> None:
    """Tell the admins of one organization of an outage (`outage`) in one short transaction, as per session: a failure
    stops no other organization, and the locks of a notice are held only while that organization's admins are told; a
    lock held longer than `wait_ms` is raised (`TOLD`)."""
    try:
        with connection.transaction():
            turns.bound(connection, wait_ms)
            told = outage(connection, org, context.clock(), verified)
    except turns.REFUSED:
        raise
    except Exception as error:
        LOG.warning("access.review_outage_failed org=%s error=%s", org, type(error).__name__)
        return
    publish_rows(told, context.pool)


_WAITS_ORGS = (
    "SELECT DISTINCT s.org_id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND a.wait IS NOT NULL ORDER BY s.org_id"
)
"""The organizations with a live session that waits (bounded by the sessions the devices run)."""


def waiting_orgs(connection: Connection) -> list[UUID]:
    """The organizations with a live session that waits (`_WAITS_ORGS`)."""
    return _sessions(connection, _WAITS_ORGS)


def outage(connection: Connection, org: UUID, now: datetime, verified: access.Verified) -> list[Notification]:
    """The notice of an outage of one organization with a waiting session whose subscriptions of every agent program as
    a whole are out (`access.org_outage`, `agent_hub.notifications.rules.no_access_rule`, once per outage): asked for
    each such organization in each pass of the periodic job, whatever the decisions of its sessions - a waiting order
    that stays as it is decides nothing again, and the subscriptions of the organization may run out only after it was
    made (a device that reports its reading later), so the admins are told within `REVIEW_SECONDS`. The rule takes its
    locks only when an admin is not told yet. The rows are published after the caller's commit."""
    found = access.org_outage(connection, org, now, verified(connection))
    return [] if found is None else rules.no_access_rule(connection, org, found.until, now)
