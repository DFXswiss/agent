"""The limits of the model accesses, kept centrally (KONZEPT E-73, ADR-818 section 6; `hub.access_limit`,
`hub.access_observation`).

A runner reports what the gateway of a session observed (`access_observation`, `agent_hub.models.outbox`); it marks
nothing. The hub keeps the limits with the rules the runner had (`agent_runner.model.exhaustion`, `model.limits`,
`model.operator.Pool.observe`), unchanged in value:

An **access key** names one access that can run out: the record ID of a further subscription, `operator:<label>` of a
token file, `own:<owner>` of an owner's own subscription and `dfxkey:<device>` of the per-device DFX key of an org
device (`ACCESS_KEY`: the key an access order stands for; an API key and the platform key of a platform device have
none).

`observe(connection, seen, now)` judges one observation and keeps it (`hub.access_observation`, with what the hub made
of it as `effect`):

- an order that was never carried out, or an access without a key: nothing (`none`);
- within `GRACE` after the order was made: nothing (`grace`) - the request may still have carried the access before;
- `402` of a DFX key: `exhausted` until `at + DFX_KEY`, again at each further one;
- `model_not_in_plan` of a subscription: `refused_model` for that model until `at + REFUSED_MODEL`, and for a record
  only while its version is the refused one;
- `429` of an own subscription counts towards its streak; a `401`/`403` of it blocks it (`blocked`, ADR-081 section
  4 point 7) until its record changes (`renewed`: a new version or the removal of the record ends the block) -
  unless the record was written within `GRACE` before the refusal or after it: that request may still have carried
  the token the renewal revoked. Only the owner's own sessions run on it, so the limit of the untrusted guest does
  not apply;
- a subscription of the organization (a further subscription or a token file) follows the limit of the untrusted
  guest: one session acts against at most one of them within `ONE_ACT` (a forged observation cannot take the whole pool
  away). A `429` defers it for new placements until `at + DEFER` (`deferred`) and counts towards its streak; further
  `429` of the session that deferred it count as well (`counted`), any other observation of a session that acted
  within `ONE_ACT` is ignored (`limited`). A `401`/`403` blocks it (`blocked`): a record until its version changes (a
  new login), a token file until a reading of it taken after the block (`read`) - the hub knows no identity of a
  file's content, and only a working content is read.
  A `401`/`403` of a record is judged by the record version it names (`record_version`, the version the session's
  gateway was provisioned from, `_replaced`): one that names another version than the record's current one is
  nothing (`none`) - an older one is the refusal of a token a later write of the record replaced (a renewal revokes
  the former token at once), a newer one the refusal of a version the hub does not hold yet -, makes no limit and is
  no act of the session. One that names the current version is nothing as well while the record was written within
  `REACH` before the refusal or after it: the runner names the version its gateway held when the guest journaled the
  answer, so a request sent with the former token just before the gateway got the new one names the new one (two
  clocks, the guest's and the host's). Later, one that names the current version blocks that version, and the block
  carries the version the observation names, never a newer one: a refusal that reaches the hub before the write of
  the renewal blocks the old version only, and the write ends the block.
  An observation without the version (a runner before it) is judged by the time of the hub's write instead: a
  `401`/`403` of a record written within `GRACE` before the refusal or after it is nothing (`none`), as for an own
  subscription; a request that still carried the former token later than `GRACE` after the write blocks the record;
- a **streak** of `STREAK` counted `429` within `STREAK_WINDOW` without a success in between marks the access
  `exhausted` until `at + PROBE`, unless it is marked already;
- a counted `429` (`deferred` or `counted`) whose provider asks for a wait longer than `STREAK_WINDOW` (`retry_after`,
  FIX-02 amendment 2026-12-11) marks the access `exhausted` until `at + retry_after` at once - at most `LONGEST_WAIT`
  (8 days, the longest limit of a subscription: the runner's `model.retry.LIMIT_WAIT_S`) - unless it is marked
  already; the mark carries the reason `retry_after`. The continuations of the runner follow that wait, so no streak
  would come together within the window, and the session would leave the access only after the next quota reading.
  A shorter wait counts towards the streak as before. The wait is the untrusted guest's word: besides the cap, a
  later reading that shows the access free ends such a mark (`read`), so a forged wait cannot keep a subscription
  away beyond its next reading. A success is an answered request of a session on the
  access (`success`, from its `usage` item; kept as a row only while a streak is open).

`at` is the device's time, never later than the hub's (`agent_hub.models.outbox` bounds it).

A limit ends by its `until`, by a new version of its record, or by a newer fact (`read`: a reading that shows the
access used up carries the provider's own release, so it replaces a streak mark; a streak mark that a reading does not
confirm keeps its probe time, because the figures may lag; a mark from a provider's `retry_after` ends at a reading
that shows the access free). Nothing is deleted (E-66).

**The runner's own check** (ADR-818 section 5): a runner that refuses an access order provisions nothing and reports
`access_refused`. `refuse` keeps that as a limit of kind `runner_refused` on the access the order named, with the
runner's reason: for `RUNNER_REFUSED_TIME`, on that device only, and for a record only while its version is the
refused one. It is the state of nobody else: another device may open the same record. An own API key and the platform
key of a platform device cannot run out and have no access key; their refusal is kept under `apikey:<owner>` and
`platform:<device>`. `refused` answers until when an access is refused on a device.

Readers: `active`, `states` and `of` give the limits that hold now; `state` is the one state of a subscription for
"My subscriptions", the model picker and the decision alike (`blocked` before `exhausted` before `deferred`:
`agent_hub.models.quotas.further_usage`, `own_release`, `operator_files`); `marks` the reasons that hold for one
session only (`refuses_model` for its model, `runner_refused` on its device); `sessions_on` the live sessions on an
access and `undecided` those whose order is older than a limit of its access that holds; `unserved` whether a live
session has an order without an access, which neither of them finds.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7

Connection = psycopg.Connection[Any]

OWN, OPERATOR, DFX_KEY = "own:", "operator:", "dfxkey:"
API_KEY, PLATFORM = "apikey:", "platform:"
"""The prefixes of the accesses that cannot run out; only a refusal of the runner is kept under them (`refuse`)."""
EXHAUSTED, BLOCKED, DEFERRED = "exhausted", "blocked", "deferred"
REFUSED_MODEL, RUNNER_REFUSED = "refused_model", "runner_refused"
STATE_KINDS = (BLOCKED, EXHAUSTED, DEFERRED)
"""The kinds that make the state of a subscription for everybody, the strongest first."""
REFUSES_MODEL = "refuses_model"
"""The reason a candidate is excluded for while a `refused_model` limit holds for the session's model."""
COUNTED, GRACED, IGNORED, NONE, SUCCESS = "counted", "grace", "limited", "none", "success"
"""What the hub made of an observation besides a limit's kind (`effect`)."""
MODEL_NOT_IN_PLAN = "model_not_in_plan"
STREAK = 3
STREAK_WINDOW = timedelta(seconds=300)
PROBE = timedelta(seconds=900)
DEFER = timedelta(seconds=300)
LONGEST_WAIT = timedelta(days=8)
"""The longest mark a provider's `retry_after` makes: the longest limit of a subscription, a week and a day of margin
(the same time as the runner's `agent_runner.model.retry.LIMIT_WAIT_S`)."""
RETRY_AFTER = "retry_after"
"""The reason of an `exhausted` mark made from a provider's `retry_after` (a free reading ends it, `read`)."""
GRACE = timedelta(seconds=60)
REACH = timedelta(seconds=180)
"""How long after the hub's write of a renewed record a refusal that names its new version is still taken for a
request that carried the former token: a runner names the version its gateway held when the guest journaled the
answer, and a request sent just before the gateway got the new version is answered after it. The latest refusal of the
former token on a device other than the renewing one was measured 138 s after the write (production, 2026-12-11 to
2026-12-14); 180 s is a margin over that, not a bound. The cost: a freshly written record whose token is really dead
is not blocked by its refusals for up to this long."""
ONE_ACT = timedelta(seconds=600)
DFX_KEY_TIME = timedelta(seconds=120)
REFUSED_MODEL_TIME = timedelta(hours=6)
RUNNER_REFUSED_TIME = timedelta(seconds=300)
"""An access the runner of a device refused is no access on that device for this time (the time after which the
runner tried an own record that did not open again, `agent_hub.models.access.RECHECK`)."""
RECORD_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
"""An access key that is the ID of a subscription record."""

ACCESS_KEY = (
    "CASE WHEN {key} IS NOT NULL THEN {key}"
    " WHEN {order}.kind = 'subscription' AND {order}.source = 'own' THEN 'own:' || s.owner_id::text"
    " WHEN {order}.kind = 'platform' AND d.kind <> 'platform' THEN 'dfxkey:' || s.device_id::text END"
)
"""The access key of an access order (`{order}`: `hub.session_access` or `hub.access_decision`, `{key}` its key
column) of the session `s` on the device `d`."""


def own_key(owner: UUID | str) -> str:
    return f"{OWN}{owner}"


def operator_key(label: str) -> str:
    return f"{OPERATOR}{label}"


def dfx_key(device: UUID | str) -> str:
    return f"{DFX_KEY}{device}"


def own_api_key(owner: UUID | str) -> str:
    """The key a refusal of the owner's own API key is kept under (it cannot run out: no other limit names it)."""
    return f"{API_KEY}{owner}"


def platform_key(device: UUID | str) -> str:
    """The key a refusal of the platform key of a platform device is kept under (as `own_api_key`)."""
    return f"{PLATFORM}{device}"


@dataclass(frozen=True)
class Refused:
    """The refusal of an access order by the runner's own check (`access_refused`, ADR-818 section 5)."""

    session: UUID
    seq: int
    org: UUID
    device: UUID
    reason: str


@dataclass(frozen=True)
class Limit:
    """One limit that holds: the access, its kind, since when and until when (None: no known end), the model of a
    `refused_model` and the device it was observed on."""

    key: str
    kind: str
    at: datetime
    until: datetime | None
    model: str | None
    device: UUID


_ACTIVE = (
    "SELECT l.access_key, l.kind, l.at, l.until, l.model, l.device_id FROM hub.access_limit l"
    " LEFT JOIN hub.credential c ON c.id = CASE WHEN l.access_key ~ %(record)s THEN l.access_key::uuid END"
    " WHERE l.access_key = ANY(%(keys)s) AND l.ended_at IS NULL AND l.at <= %(now)s"
    " AND (l.until IS NULL OR l.until > %(now)s)"
    " AND (l.identity IS NULL OR c.id IS NULL OR l.identity = c.version::text) ORDER BY l.access_key, l.at, l.id"
)


def active(connection: Connection, keys: Iterable[str], now: datetime) -> dict[str, list[Limit]]:
    """The limits of `keys` that hold at `now` (module docstring), oldest first per key."""
    wanted = sorted(set(keys))
    found: dict[str, list[Limit]] = {}
    if not wanted:
        return found
    values = {"keys": wanted, "now": now, "record": RECORD_RE.pattern}
    for key, kind, at, until, model, device in connection.execute(_ACTIVE, values).fetchall():
        found.setdefault(key, []).append(Limit(key, kind, at, until, model, device))
    return found


def state(found: Sequence[Limit]) -> Limit | None:
    """The one limit that makes the state of a subscription for everybody (`STATE_KINDS`), None while none holds: the
    strongest kind, of several of it the one that ends last."""
    for kind in STATE_KINDS:
        held = [limit for limit in found if limit.kind == kind]
        if held:
            return max(held, key=lambda limit: (limit.until is None, limit.until or limit.at))
    return None


def states(connection: Connection, keys: Iterable[str], now: datetime) -> dict[str, Limit]:
    """`state` of each of `keys` that has one."""
    found = {key: state(limits) for key, limits in active(connection, keys, now).items()}
    return {key: limit for key, limit in found.items() if limit is not None}


def of(connection: Connection, key: str, now: datetime) -> Limit | None:
    """`state` of one access key."""
    return states(connection, [key], now).get(key)


def marks(
    connection: Connection, keys: Iterable[str], now: datetime, *, model: str | None, device: UUID
) -> dict[str, str]:
    """The reasons that exclude `keys` for one session only: `runner_refused` on its device, else `refuses_model` for
    its model."""
    found: dict[str, str] = {}
    for key, limits in active(connection, keys, now).items():
        if any(limit.kind == RUNNER_REFUSED and limit.device == device for limit in limits):
            found[key] = RUNNER_REFUSED
        elif any(limit.kind == REFUSED_MODEL and limit.model == model for limit in limits):
            found[key] = REFUSES_MODEL
    return found


def refusals(connection: Connection, keys: Iterable[str], now: datetime, *, model: str | None) -> dict[str, datetime]:
    """Until when each of `keys` refuses `model` (the latest end of its `refused_model` limits that hold; such a
    limit always has one): the time a session that has no other access waits for (ADR-081 section 4 point 8)."""
    found: dict[str, datetime] = {}
    for key, limits in active(connection, keys, now).items():
        ends = [
            limit.until
            for limit in limits
            if limit.kind == REFUSED_MODEL and limit.model == model and limit.until is not None
        ]
        if ends:
            found[key] = max(ends)
    return found


def renewed(connection: Connection, owner: UUID | str, at: datetime) -> list[UUID]:
    """The owner's own subscription record changed (a new version, a new record or its removal): the blocks of it
    end (module docstring; nothing is deleted, E-66). The sessions whose refusals made them, by ID."""
    rows = connection.execute(
        "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"
        " RETURNING session_id",
        (at, own_key(owner)),
    ).fetchall()
    return sorted({UUID(str(row[0])) for row in rows})


# --- observations ---


@dataclass(frozen=True)
class Observed:
    """One observation of a session's gateway (module docstring): the access key of the order it was made under
    (None: none, or the order was never carried out) and the time that order was made."""

    session: UUID
    seq: int
    org: UUID
    device: UUID
    key: str | None
    status: str
    model: str | None
    at: datetime
    provisioned: datetime
    retry_after: int | None = None
    """The provider's `Retry-After` of a `429` in seconds, else None."""
    record_version: int | None = None
    """The version of the subscription record the session's gateway was provisioned from (a refusal of a further
    subscription, reported by a runner that knows it), else None."""


_ORDERED = (
    "SELECT CASE WHEN o.applied THEN "
    + ACCESS_KEY.format(key="o.chosen", order="o")
    + " END, o.decided_at FROM hub.access_decision o JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.device d ON d.id = s.device_id WHERE o.session_id = %s AND o.seq = %s"
)


def ordered(connection: Connection, session: UUID, seq: int) -> tuple[str | None, datetime] | None:
    """The access key of the session's order `seq` (None for an order no runner carried out, or an access without a
    key) and the time it was made; None for an order the hub never made."""
    row = connection.execute(_ORDERED, (session, seq)).fetchone()
    return None if row is None else (row[0], row[1])


_ACTED = (
    "SELECT access_key FROM hub.access_observation WHERE session_id = %s AND effect IN ('deferred', 'blocked')"
    " AND at > %s ORDER BY at DESC, received_at DESC, id DESC LIMIT 1"
)


_VERSION = "SELECT version FROM hub.credential WHERE id = %s"


def _replaced(connection: Connection, seen: Observed, key: str) -> bool | None:
    """A refusal that names the version of its record (`record_version`): True when the record holds another version
    now (module docstring: the refusal is no fact about the record of now), False when it holds that version; None
    when the observation names none or the record is removed: the refusal is judged as before."""
    if seen.record_version is None or not RECORD_RE.fullmatch(key):
        return None
    row = connection.execute(_VERSION, (key,)).fetchone()
    return None if row is None else int(row[0]) != seen.record_version


def _pool(connection: Connection, seen: Observed, key: str) -> tuple[str, datetime | None]:
    """A `401`, `403` or `429` of a subscription of the organization: the effect and the end of the limit it makes
    (module docstring: the limit of the untrusted guest). A refusal that names another version than the record's
    current one, a refusal of the current version of a record written within `REACH` before it or after it, and a
    refusal without a version of a record written within `GRACE` before it or after it, make nothing and are no act
    of the session."""
    if seen.status != "429":
        replaced = _replaced(connection, seen, key)
        guard = GRACE if replaced is None else REACH
        if replaced or _renewed_since(connection, key, seen.at - guard):
            return NONE, None
    acted = connection.execute(_ACTED, (seen.session, seen.at - ONE_ACT)).fetchone()
    if seen.status == "429":
        if acted is None:
            return DEFERRED, seen.at + DEFER
        return (COUNTED if acted[0] == seen.key else IGNORED), None
    return (BLOCKED if acted is None else IGNORED), None


def _judge(seen: Observed, connection: Connection) -> tuple[str, datetime | None]:
    """The effect of an observation (module docstring) and, for an effect that is a limit's kind, its end."""
    key = seen.key
    if key is None:
        return NONE, None
    if seen.at - seen.provisioned < GRACE:
        return GRACED, None
    if key.startswith(DFX_KEY):
        return (EXHAUSTED, seen.at + DFX_KEY_TIME) if seen.status == "402" else (NONE, None)
    return _subscription(connection, seen, key)


def _subscription(connection: Connection, seen: Observed, key: str) -> tuple[str, datetime | None]:
    """`_judge` for an observation of a subscription that counts."""
    if seen.status == MODEL_NOT_IN_PLAN:
        return REFUSED_MODEL, seen.at + REFUSED_MODEL_TIME
    if seen.status == "402":
        return NONE, None
    if key.startswith(OWN):
        if seen.status == "429":
            return COUNTED, None
        return (NONE if _renewed_since(connection, key, seen.at - GRACE) else BLOCKED), None
    return _pool(connection, seen, key)


_RENEWED = (
    "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription' AND is_primary"
    " AND updated_at > %s"
)
_WRITTEN = "SELECT 1 FROM hub.credential WHERE id = %s AND updated_at > %s"


def _renewed_since(connection: Connection, key: str, since: datetime) -> bool:
    """The subscription record of the access `key` was written after `since` (the owner's own record, or the record
    of the organization the key names): the refused request may still have carried the token its renewal revoked, so
    the refusal is no fact about the record of now. A token file has no record, and a removed record no write."""
    if key.startswith(OWN):
        query, value = _RENEWED, key[len(OWN) :]
    elif RECORD_RE.fullmatch(key):
        query, value = _WRITTEN, key
    else:
        return False
    return connection.execute(query, (value, since)).fetchone() is not None


_OBSERVED = (
    "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect,"
    " at, received_at, retry_after, record_version) VALUES (%(id)s, %(session)s, %(seq)s, %(org)s, %(device)s, %(key)s,"
    " %(status)s, %(model)s, %(effect)s, %(at)s, %(now)s, %(retry_after)s, %(record_version)s)"
)
_LIMITED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, model, identity, at, until, org_id, session_id, device_id,"
    " created_at, reason) VALUES (%(id)s, %(key)s, %(kind)s, %(model)s,"
    " (SELECT COALESCE(%(identity)s::text, version::text) FROM hub.credential WHERE id = %(record)s), %(at)s,"
    " %(until)s, %(org)s, %(session)s, %(device)s, %(now)s, %(reason)s)"
)
"""A limit of a record carries the version the observation names (`record_version`), else the record's version now;
a limit of a removed record or of another access carries none."""
_OPEN = (
    " AND o.at > COALESCE((SELECT max(x.at) FROM hub.access_observation x WHERE x.access_key = %(key)s"
    " AND x.status = 'success'), '-infinity')"
)
"""Only the observations after the last success of the access count."""
_STREAK = (
    "SELECT count(*) FROM hub.access_observation o WHERE o.access_key = %(key)s AND o.status = '429'"
    " AND o.effect IN ('deferred', 'counted') AND o.at > %(since)s" + _OPEN + " AND o.at > COALESCE((SELECT max(l.at)"
    " FROM hub.access_limit l WHERE l.access_key = %(key)s AND l.kind = 'exhausted'), '-infinity')"
)


def _limit(
    connection: Connection,
    seen: Observed,
    kind: str,
    until: datetime | None,
    now: datetime,
    *,
    reason: str | None = None,
) -> None:
    key = seen.key
    assert key is not None  # only an access with a key is limited
    record = key if RECORD_RE.fullmatch(key) else None
    # a version only stamps a record that exists (the statement reads it from the record's row)
    named = None if seen.record_version is None else str(seen.record_version)
    values = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "key": key,
        "kind": kind,
        "model": seen.model if kind == REFUSED_MODEL else None,
        "record": record,
        "identity": named,
        "at": seen.at,
        "until": until,
        "org": seen.org,
        "session": seen.session,
        "device": seen.device,
        "now": now,
        "reason": reason,
    }
    connection.execute(_LIMITED, values)


def _marked(connection: Connection, key: str, at: datetime) -> bool:
    """The access is marked used up already at `at`."""
    return any(limit.kind == EXHAUSTED for limit in active(connection, [key], at).get(key, []))


def _streak(connection: Connection, seen: Observed) -> bool:
    """The counted `429` of the access make a streak (module docstring) and it is not marked used up already."""
    key = seen.key
    assert key is not None  # only an access with a key counts
    row = connection.execute(_STREAK, {"key": key, "since": seen.at - STREAK_WINDOW}).fetchone()
    assert row is not None  # an aggregate
    return int(row[0]) >= STREAK and not _marked(connection, key, seen.at)


def _long_wait(connection: Connection, seen: Observed) -> datetime | None:
    """The end of the provider's wait of a counted `429` when it is longer than the streak window and the access is
    not marked used up already (module docstring), else None."""
    key = seen.key
    assert key is not None  # only an access with a key counts
    wait = None if seen.retry_after is None else timedelta(seconds=seen.retry_after)
    if wait is None or wait <= STREAK_WINDOW or _marked(connection, key, seen.at):
        return None
    return seen.at + min(wait, LONGEST_WAIT)


def observe(connection: Connection, seen: Observed, now: datetime) -> list[str]:
    """Keep one observation and the limits it makes (module docstring); the kinds of those limits."""
    effect, until = _judge(seen, connection)
    values = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "session": seen.session,
        "seq": seen.seq,
        "org": seen.org,
        "device": seen.device,
        "key": seen.key,
        "status": seen.status,
        "model": seen.model,
        "effect": effect,
        "at": seen.at,
        "now": now,
        "retry_after": seen.retry_after,
        "record_version": seen.record_version,
    }
    connection.execute(_OBSERVED, values)
    made = [effect] if effect in (EXHAUSTED, BLOCKED, DEFERRED, REFUSED_MODEL) else []
    for kind in made:
        _limit(connection, seen, kind, until, now)
    if effect not in (DEFERRED, COUNTED):
        return made
    ends = _long_wait(connection, seen)
    if ends is not None:
        _limit(connection, seen, EXHAUSTED, ends, now, reason=RETRY_AFTER)
        made.append(EXHAUSTED)
    elif _streak(connection, seen):
        _limit(connection, seen, EXHAUSTED, seen.at + PROBE, now)
        made.append(EXHAUSTED)
    return made


_PLACED = (
    "SELECT a.seq, s.org_id, s.device_id, "
    + ACCESS_KEY.format(key="a.key", order="a")
    + " FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id JOIN hub.device d ON d.id = s.device_id"
    " WHERE a.session_id = %s AND a.applied"
)
_OPEN_STREAK = (
    "SELECT 1 FROM hub.access_observation o WHERE o.access_key = %(key)s AND o.status = '429'"
    " AND o.effect IN ('deferred', 'counted') AND o.at > %(since)s" + _OPEN + " LIMIT 1"
)


def success(connection: Connection, session: UUID, now: datetime) -> bool:
    """An answered request of a session: it ends the open streak of the access the session runs on (module
    docstring); True when there was one."""
    row = connection.execute(_PLACED, (session,)).fetchone()
    if row is None or row[3] is None:
        return False
    seq, org, device, key = row
    if connection.execute(_OPEN_STREAK, {"key": key, "since": now - STREAK_WINDOW}).fetchone() is None:
        return False
    values = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "session": session,
        "seq": seq,
        "org": org,
        "device": device,
        "key": key,
        "status": SUCCESS,
        "model": None,
        "effect": SUCCESS,
        "at": now,
        "now": now,
        "retry_after": None,
        "record_version": None,
    }
    connection.execute(_OBSERVED, values)
    return True


def read(connection: Connection, key: str, fetched: datetime, *, full: bool) -> int:
    """A readable reading of the access `key` taken at `fetched` (module docstring): it ends the block of a token
    file made before it, when it shows the access used up (`full`) a streak mark made before it, and when it shows the
    access free a mark from a provider's `retry_after` made before it. The number of limits it ended."""
    kinds = [*([BLOCKED] if key.startswith(OPERATOR) else []), *([EXHAUSTED] if full else [])]
    ended = 0
    if kinds:
        ended += connection.execute(
            "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND kind = ANY(%s) AND ended_at IS NULL"
            " AND at < %s",
            (fetched, key, kinds, fetched),
        ).rowcount
    if not full:
        ended += connection.execute(
            "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND kind = %s AND reason = %s"
            " AND ended_at IS NULL AND at < %s",
            (fetched, key, EXHAUSTED, RETRY_AFTER, fetched),
        ).rowcount
    return ended


_SESSIONS = (
    "SELECT a.session_id FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " JOIN hub.device d ON d.id = s.device_id WHERE a.applied AND s.state NOT IN ('stopped', 'failed')"
    " AND (NOT %(waiting)s OR a.wait IS NOT NULL) AND "
    + ACCESS_KEY.format(key="a.key", order="a")
    + " = ANY(%(keys)s) ORDER BY a.session_id"
)


LIMIT_KEY = (
    "COALESCE(" + ACCESS_KEY + ", CASE {order}.kind WHEN 'api_key' THEN 'apikey:' || s.owner_id::text"
    " WHEN 'platform' THEN 'platform:' || s.device_id::text END)"
)
"""The key the limits of an access order are kept under (`ACCESS_KEY`, its placeholders): its access key, and for
an access that cannot run out the key of its refusals (`own_api_key`, `platform_key`)."""
_REFUSED_ORDER = (
    "SELECT "
    + LIMIT_KEY.format(key="o.chosen", order="o")
    + " FROM hub.access_decision o JOIN hub.session s ON s.id = o.session_id JOIN hub.device d ON d.id = s.device_id"
    " WHERE o.session_id = %s AND o.seq = %s"
)
_REFUSED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id, device_id,"
    " created_at) VALUES (%(id)s, %(key)s, 'runner_refused', %(reason)s,"
    " (SELECT version::text FROM hub.credential WHERE id = %(record)s), %(now)s, %(until)s, %(org)s, %(session)s,"
    " %(device)s, %(now)s)"
)


def refuse(connection: Connection, refused: Refused, now: datetime) -> bool:
    """Keep that the runner of a device refused the order `seq` of a session (module docstring: the runner's own
    check): the access the order names is no access on that device until `now + RUNNER_REFUSED_TIME`, for a record
    only while its version is the refused one. False for an order the hub never made; an order without an access
    (it named none) makes no limit."""
    row = connection.execute(_REFUSED_ORDER, (refused.session, refused.seq)).fetchone()
    if row is None:
        return False
    key = row[0]
    if key is not None:
        values = {
            "id": uuid7(int(now.timestamp() * 1000)),
            "key": key,
            "reason": refused.reason,
            "record": key if RECORD_RE.fullmatch(key) else None,
            "now": now,
            "until": now + RUNNER_REFUSED_TIME,
            "org": refused.org,
            "session": refused.session,
            "device": refused.device,
        }
        connection.execute(_REFUSED, values)
    return True


def refused(connection: Connection, key: str, device: UUID, now: datetime) -> datetime | None:
    """Until when the runner of `device` refused the access `key` (the latest end; a refusal always has one), None
    while it did not."""
    ends = [
        limit.until or now + RUNNER_REFUSED_TIME
        for limit in active(connection, [key], now).get(key, [])
        if limit.kind == RUNNER_REFUSED and limit.device == device
    ]
    return max(ends, default=None)


_UNSERVED = (
    "SELECT 1 FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " WHERE a.kind IS NULL AND s.state NOT IN ('stopped', 'failed') LIMIT 1"
)


def unserved(connection: Connection) -> bool:
    """A live session has an order without an access. Such an order is no placement and names no access key
    (`ACCESS_KEY`), so `sessions_on` and `undecided` never find its session: the periodic job and the occasions of a
    record and of a reading ask for it by its organization (`agent_hub.models.occasions`)."""
    return connection.execute(_UNSERVED).fetchone() is not None


def sessions_on(connection: Connection, keys: Iterable[str], *, waiting: bool = False) -> list[UUID]:
    """The live sessions whose order a runner carried out names one of the accesses `keys`, by ID; with `waiting`
    only those that wait on it."""
    wanted = sorted(set(keys))
    if not wanted:
        return []
    rows = connection.execute(_SESSIONS, {"keys": wanted, "waiting": waiting}).fetchall()
    return [UUID(str(row[0])) for row in rows]


_UNDECIDED = (
    "SELECT a.session_id FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " JOIN hub.device d ON d.id = s.device_id WHERE a.applied AND s.state NOT IN ('stopped', 'failed')"
    " AND EXISTS (SELECT 1 FROM hub.access_limit l WHERE l.access_key = "
    + LIMIT_KEY.format(key="a.key", order="a")
    + " AND l.kind <> 'deferred' AND (l.kind <> 'runner_refused' OR l.device_id = s.device_id)"
    " AND l.created_at >= a.decided_at AND l.ended_at IS NULL AND l.at <= %(now)s"
    " AND (l.until IS NULL OR l.until > %(now)s)) ORDER BY a.session_id"
)


def undecided(connection: Connection, now: datetime) -> list[UUID]:
    """The live sessions whose order a runner carried out names an access with a limit that holds at `now` and is
    not older than that order: the limit of an observation (not a deferral, which moves no session) or the refusal
    of the runner of the session's device, kept since the hub last made an order for the session. The decision that
    follows such a fact is made after the push that stored it (`agent_hub.models.outbox`) and may have failed; the
    periodic job asks for these sessions (`agent_hub.models.occasions.review`). A session whose decision was made
    and kept its order is found as well while the limit holds: it is looked at again, which changes nothing."""
    return [UUID(str(row[0])) for row in connection.execute(_UNDECIDED, {"now": now}).fetchall()]
