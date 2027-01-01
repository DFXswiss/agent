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
  removed: the
  owner's live sessions (an own record serves nobody else), and for a further subscription the sessions on that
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
  device's key eligibility, which no single write announces. It looks at every live session without an access as
  well: what left it without one - a limit without a release time, a refusal of its runner, a record that does not
  open - ends without an event that names the session. It also asks for the sessions whose order names an
  access with a limit that is not older than the order (`limits.undecided`): the decision that follows a reported
  observation or refusal is made after its push (`agent_hub.models.pending`) and may have failed, and nothing else
  would decide
  again for a session on an own subscription, an own API key or DFX access - the pass makes that decision within
  `REVIEW_SECONDS`, with the trigger `timer`. Most of these sessions keep their order, so the pass
  first looks at each without any lock (`access.changes`: no task row, no lock of the audit chain, no
  `ACCESS_LOCK`) and decides again - under the locks, in a short transaction of its own - only for a session whose
  order would change; the platform log is verified once per pass (`access.platform_once`). A session that fails is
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
from collections.abc import Iterable, Sequence
from datetime import datetime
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
_DUE = (
    _ORDERED + "((a.wait IS NOT NULL AND (a.wait->>'until')::timestamptz <= %s)"
    " OR (a.applied AND a.source IN ('shared', 'file')) OR a.kind IS NULL) ORDER BY s.id"
)
"""The live sessions whose wait has ended, those on a subscription of the organization and those without an access
(only live sessions: the answer is bounded by the sessions the devices run)."""
_RENEWED = (
    "SELECT s.id, s.task_id, s.device_id, s.model_id FROM hub.session s JOIN hub.session_access a"
    " ON a.session_id = s.id WHERE s.id = ANY(%s) AND s.owner_id = %s AND s.state NOT IN ('stopped', 'failed')"
    " AND a.applied AND a.kind = 'subscription' AND a.source = 'own' ORDER BY s.id"
)
"""The owner's live sessions among some that still run on the own subscription by an order a runner carried out:
all of them are sessions of `_OF_OWNER`, whose task rows `end_blocks` locks before it writes for any of them."""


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
    caller holds the task rows of all the owner's live sessions already (`end_blocks`): the first row written
    here takes the lock of the audit chain, and no task row may be locked after it - `lock_task` only reads a row
    this transaction holds."""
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
    found = set(_sessions(connection, _OF_OWNER, owner))
    if record is not None:
        found.update(limits.sessions_on(connection, [str(record)]))
        found.update(_waiting_for(connection, record, config))
    if record is None and not removed:
        end_blocks(connection, owner, kind, now, stored)
    return sorted(found)


def end_blocks(connection: Connection, owner: UUID, kind: str, now: datetime, stored: datetime) -> None:
    """The owner's own record of `kind` was stored at `stored`: for a subscription, the blocks of its key end and the
    sessions that ran on through them get their row (`_renewed`). Whether a block is there to end is looked up without a
    lock first: most logins end none, and such a one takes neither the lock of the audit chain nor a task row, however
    many live sessions its owner has (#4724)."""
    family = SUBSCRIPTION if kind == SUBSCRIPTION else PROGRAM_SUBSCRIPTIONS.get(kind)
    if family is None:
        return
    # the second program's own record ends the blocks of its family's key alone (`limits.own_key`), and a pinned
    # session that kept its order through such a block (`access._holds`) gets the row `renewed`, as the first program's
    further = None if family == SUBSCRIPTION else family
    if not limits.renews(connection, owner, further, stored=stored):
        return
    # the lock of the audit chain and then every task row, in one order, before the first row `renewed` is written
    access.lock_tasks(connection, _sessions(connection, _OF_OWNER, owner))
    _renewed(connection, owner, now, further, stored)


_STORED = (
    "SELECT kind, requested_at FROM hub.access_pending WHERE user_id = %s AND decided_at IS NULL"
    " AND occasion = 'credential' AND NOT removed AND record_id IS NULL ORDER BY pos"
)
"""The open rows of a person's own stored logins, by `access_pending_user_open` (`end_stored`)."""
STORED_TRIES = 2
"""How often `end_stored` looks at one stored login before the child is decided without it."""


def end_stored(connection: Connection, owner: UUID, now: datetime) -> None:
    """End the blocks that the own logins `owner` stored end while their rows of `hub.access_pending` are still open,
    for the first decision of a child in the caller's transaction, which holds the lock of the audit chain: a child
    never starts without an access only because the queue has not come to the login stored before it (#4724). Nearly
    always one read of an index that finds nothing. The rows stay open for the live sessions, and the end of a block is
    written once, whoever comes first. None of them ends at a time before its store: a login stored after `now` but
    committed before this read ends its blocks at its own time. A login that cannot be looked at is tried once more, so
    a passing failure does not decide the child by a block that is over; a lasting one is logged and holds no start. A
    lock that is not free is the caller's (`turns.REFUSED`)."""
    for kind, stored in connection.execute(_STORED, (owner,)).fetchall():
        for _ in range(STORED_TRIES):
            try:
                with connection.transaction():  # a savepoint: a failure leaves the caller's transaction as it was
                    end_blocks(connection, owner, str(kind), max(now, stored), stored)
                break
            except turns.REFUSED:
                raise
            except Exception as error:
                LOG.warning("access.stored_login_failed kind=%s error=%s", kind, type(error).__name__)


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


def review(context: Any) -> int:
    """One pass of the periodic job (module docstring); the sessions looked at."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    with context.pool.connection() as connection:
        with connection.transaction():
            now = context.clock()
            due = sorted({*_sessions(connection, _DUE, now), *limits.undecided(connection, now)})
        # the looks read the open holds of all of them in one statement, only when the rule asks (ADR-1148 section 4)
        verified.holds.expect(due)
        with REVIEWED.round() as pass_:
            for session in pass_.turns(due):
                with pass_.step(session) as wait_ms:
                    _review_session(context, connection, session, verified, wait_ms)
        with connection.transaction():
            orgs = waiting_orgs(connection)
        with TOLD.round() as pass_:
            for org in pass_.turns(orgs):
                with pass_.step(org) as wait_ms:
                    _review_outage(context, connection, org, verified, wait_ms)
    return len(due)


def _review_session(context: Any, connection: Connection, session: UUID, verified: access.Pass, wait_ms: int) -> None:
    """Decide one session of the review again when its order would change; a failure is logged and stops no other
    session, a lock held longer than `wait_ms` is raised (`REVIEWED`)."""
    effects, notices = Effects(), list[Notification]()
    try:
        with connection.transaction():
            # a look without locks first: a session whose order stays holds up no placement
            if not access.changes(connection, session, context.clock(), verified):
                return
        with connection.transaction():
            turns.bound(connection, wait_ms)
            access.decide_again(
                connection,
                [session],
                context.clock(),
                trigger=access.TIMER,
                effects=effects,
                notices=notices,
                verified=verified,
                # no request waits for the review: the hold by urgency begins and ends here (ADR-1148)
                after_answer=True,
            )
    except turns.REFUSED:
        raise
    except Exception as error:
        LOG.warning("access.review_failed session=%s error=%s", session, type(error).__name__)
        return
    effects.flush()
    publish_rows(notices, context.pool)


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
