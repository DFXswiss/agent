"""The program of a hosted orchestrator nobody chose one for (ADR-320 section 1, ADR-1027 section 13).

The hosted orchestrator runs on the subscriptions of an organization of its owner. When neither its request nor its
workgroup's default says which program that is, the hub compares the subscriptions of both programs by the rule of a new
task, the same for both:

- Of each program the subscriptions of the first organization by ID take part whose records some device of the workgroup
  that acts in that organization can run a session on, as the walk serves them (`agent_hub.models.access.pool_org`,
  `acting_orgs`), and only those the hub verified
  (`agent_hub.subscriptions.verdict`) for the kind of that device, a platform device with the verified platform state
  and every other one without it (`verdict.where`): the walk places no session on another one, of either program. While
  no device can run one of either program, the first organization that holds any counts, so the task waits for a device
  with the program it has a subscription for. One the operator's pool alone releases counts, for either program, only
  with a platform device, as the walk takes it. A record its owner logged out of takes no part (`records.LOGGED_IN`).
- Among the free ones [KONZEPT E-73](docs/platform/KONZEPT.md#e-73) decides (`access.choose`, with the sessions
  `agent_hub.models.assigned` counts). One that is used up, deferred, refused by its provider or in need of a login does
  not take part.
- While none is free, the one released first wins; an unknown release comes after every known one, and one that waits
  for no release (refused, in need of a login) last.
- A tie favours no program (`access.order_key`), as for a new task.
- Simultaneous creations and placements see each other as those of new tasks do: a creation that starts its task holds
  the locks of the access decision from the comparison on (`choice._in_turn`), and the pinned program keeps the key of
  the subscription it was chosen for (`Combination.access`, `assigned.WAITING`). The first program is not pinned, so its
  orchestrator counts from its first order on.

The owner's own subscriptions, the marked ones and those used for the own sessions (ADR-1882), take no part while an
organization serves the orchestrator. While no organization has one, it walks its owner's own accesses like every
session, so those decide by the rule of a new task (`agent_hub.agents.choice`), for both programs alike; without any it
gets the first program. Beside an own subscription they logged out of, of either program, it goes on to an own API key,
of either program (`choice.Asked.hosted`), but to DFX access only with the owner's crossing, which the walk judges at
every decision (`access.Reader.ended`).
While every subscription the organizations have is one its owner logged out of, only the own subscriptions decide, and
without any it waits for a login of either program: never on an own API key or DFX access. Beside such a one of the
second program the first one is pinned (`Combination.gated`), because its walk takes no session onto that record.

`combination` is asked at the creation (`agent_hub.agents.pinning`) and again before the next attempt of an orchestrator
that failed for want of an access and never worked, unless a person, an admin or a named model decided its program
(`agent_hub.sessions.rechoice`). It only reads: the decision about the session's access stays the walk's."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import choice, combinations
from agent_hub.agents.combinations import Combination
from agent_hub.credentials import records
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.crypto.encoding import parse_time
from agent_hub.device import runner_version
from agent_hub.device.features import AGENT_CODEX, PROGRAM_PERSONAL, PROGRAM_RECORDS, PROGRAM_SESSIONS
from agent_hub.log.platform import PlatformState
from agent_hub.models import access, assigned, candidate_rows, limits, quotas
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import load
from agent_hub.subscription_kinds import BY_PROGRAM
from agent_hub.subscriptions import shared, verdict
from agent_hub.subscriptions.store import readings_of
from agent_hub.subscriptions.verdict import ANYWHERE, VERIFIED, Where
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
FIRST, SECOND = combinations.CLAUDE_CODE, combinations.CODEX
NOBODY = UUID(int=0)
"""The session the placements are counted for: none yet, so no session is left out. Also the organization left out of
`access.acting_orgs`: none."""
UNUSABLE, REFUSED = "unusable", "refused"
"""Why a subscription is no candidate: every device that opens it refused it; its provider did or it needs a login."""
OWNER_ORGS = (
    "SELECT m.org_id FROM hub.org_member m JOIN hub.org o ON o.id = m.org_id AND NOT o.private"
    " WHERE m.principal_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL ORDER BY m.org_id"
)
"""The organizations whose subscriptions may serve the user's hosted orchestrator, each on the devices that act in it
(`access.acting_orgs`)."""
DEVICES = (
    "SELECT d.id, %(second)s::text[] <@ d.features,"
    " ARRAY(SELECT f FROM unnest(d.features) f WHERE f = ANY(%(opens)s::text[])),"
    " p.disconnected_at IS NULL AND COALESCE(p.last_heartbeat_at > %(after)s, false)"
    " AND d.placement_paused_at IS NULL AND "
    + runner_version.meets_sql("d")
    + ", d.kind = 'platform'"
    + load.ASSIGNED
    + " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL" + load.structural_sql() + " ORDER BY d.id"
)
"""The devices of a workgroup the scheduler could place a session on, each with what `Device` holds and whether it takes
new sessions now."""


@dataclass(frozen=True)
class Device:
    """A device of the workgroup."""

    id: UUID
    second: bool
    """It runs a hosted orchestrator of the second program."""
    opens: frozenset[str]
    """What it announced of the features for logins of the second program besides an organization's primary one
    (`shared.Release.needs`, ADR-1882)."""
    platform: bool
    """It is a platform device: the operator's pool reaches it alone, and it judges a record with the verified platform
    state (`verdict.where`)."""


@dataclass(frozen=True)
class Access:
    """One subscription that takes part: the record `record` of `owner`."""

    program: str
    owner: UUID
    record: UUID
    reading: Mapping[str, Any] | None
    marks: tuple[str, ...] = ()
    """The other keys the hub keeps limits of it under: the family key of an organization's primary login."""
    needs: str | None = None
    """The feature a device needs to run a session on it (`shared.Release.needs`)."""
    where: Where = ANYWHERE
    """The kinds of devices its record verifies on; one the operator's pool alone releases on platform devices only."""
    devices: frozenset[UUID] = frozenset()
    """The devices a session on it could run on."""
    login: bool = True
    """Its owner did not log out of it (`_where`): without a login it is no candidate (`Pool.ended`)."""

    @property
    def key(self) -> str:
        return str(self.record)

    def on(self, devices: Sequence[Device], opened: Mapping[str, set[str]]) -> Access:
        """The subscription with the devices that run its program and open its record."""
        return replace(
            self,
            devices=frozenset(
                device.id
                for device in devices
                if (self.program == FIRST or (device.second and (self.needs is None or self.needs in device.opens)))
                and self.where.on(device.platform)
                and str(self.owner) in opened.get(str(device.id), ())
            ),
        )


@dataclass(frozen=True)
class Pool:
    """The subscriptions of one program an organization serves its hosted orchestrators with."""

    items: list[Access] = field(default_factory=list)
    usable: bool = False
    """Some device of the workgroup can run a session on what the pool holds."""
    ended: bool = False
    """One its owner logged out of was left out of it, or of one asked before it (`_pool`)."""

    def __bool__(self) -> bool:
        return bool(self.items)


def combination(connection: Connection, asked: choice.Asked) -> Combination:
    """The combination the hub chooses for the hosted orchestrator `asked` names (module docstring), always `by_hub`: a
    subscription of the program `program` finds, else what the owner's own accesses give a new task - only their
    subscriptions while an organization has one that waits for a new login."""
    found, key, ended = program(connection, asked)
    if found is None:
        asked = replace(asked, hosted=True)
        if ended:
            asked = replace(asked, kind=combinations.SUBSCRIPTION, ended=any(_of(name).further for name in ended))
        return choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    return replace(_of(found), by_hub=True, access=key, gated=any(_of(name).further for name in ended))


def _of(name: str) -> Combination:
    """The program `name` on a subscription; the walk of a session without a pin reads no record of a `further` one."""
    found = combinations.find(name, BY_PROGRAM[name].family, combinations.SUBSCRIPTION)
    assert found is not None  # both programs run on a subscription
    return found


def program(connection: Connection, asked: choice.Asked) -> tuple[str | None, str | None, frozenset[str]]:
    """The program whose subscription serves the new hosted orchestrator `asked` names (module docstring), None while no
    organization of its owner has one of either program; the key of that subscription, None when nothing was compared;
    and the programs of those left out because their owner logged out of them (`Pool.ended`)."""
    user, wg, root_key, now = asked.user, asked.wg, asked.root_key, asked.now
    orgs = [UUID(str(row[0])) for row in connection.execute(OWNER_ORGS, (user,)).fetchall()]
    devices, platform = _devices(connection, wg, now), platform_state(connection, root_key)
    acting = access.acting_orgs(connection, NOBODY, user, [device.id for device in devices])
    on = [(org, [device for device in devices if org in acting.get(str(device.id), ())]) for org in orgs]
    pools = {
        FIRST: _pool(connection, ((there, _first(connection, org, there, platform)) for org, there in on)),
        SECOND: _pool(connection, ((there, _second(connection, org, there, platform)) for org, there in on)),
    }
    ended = frozenset(name for name, pool in pools.items() if pool.ended)
    usable = any(pool.usable for pool in pools.values())
    pools = {name: pool for name, pool in pools.items() if pool and (pool.usable or not usable)}
    if len(pools) < 2:
        return next(iter(pools), None), None, ended
    choice._in_turn(connection, asked)
    found, key = _best(_judged(connection, now, [item for pool in pools.values() for item in pool.items]), now)
    return found, key, ended


def _best(judged: Sequence[tuple[str, access.Candidate]], now: datetime) -> tuple[str, str]:
    """The program and the key of the free candidate the access decision's order puts first, else of the one released
    first; equal ones go by the rest of that order (`access.order_key`), which names no program. `judged` holds one of
    each."""
    of = {item.key: name for name, item in judged}
    chosen = access.choose(item for _name, item in judged)
    if chosen is not None:
        return of[chosen.key], chosen.key
    never = datetime.max.replace(tzinfo=now.tzinfo)
    waiting = [
        (item.reason not in (limits.EXHAUSTED, limits.DEFERRED), item.until or never, item.placements, item.key, name)
        for name, item in judged
    ]
    *_order, key, name = min(waiting)
    return name, key


def _devices(connection: Connection, wg: UUID, now: datetime) -> list[Device]:
    """The devices of `DEVICES` that take new sessions now, or all of them while there is none: the task waits then
    for whichever comes back first."""
    values = {
        "wg": wg,
        "second": [AGENT_CODEX, PROGRAM_SESSIONS],
        "opens": [PROGRAM_RECORDS, PROGRAM_PERSONAL],
        "after": load.online_after(now, binding.online_window()),
    }
    rows = connection.execute(DEVICES, values).fetchall()
    found = [(bool(row[3]), Device(UUID(str(row[0])), bool(row[1]), frozenset(row[2]), bool(row[4]))) for row in rows]
    return [device for online, device in found if online] or [device for _online, device in found]


def _pool(connection: Connection, pools: Iterable[tuple[Sequence[Device], Pool]]) -> Pool:
    """The first of `pools`, each with the devices that act in its organization, one of those can run a session on, with
    only what it can run; without one the first that holds any. One its owner logged out of is left out (`ended`)."""
    held, ended = Pool(), False
    for devices, given in pools:
        pool = Pool([item for item in given.items if item.login])
        ended = ended or len(pool.items) < len(given.items)
        if not pool:
            continue
        opened = owners_by_device(connection, [device.id for device in devices], {item.owner for item in pool.items})
        items = [item for item in (item.on(devices, opened) for item in pool.items) if item.devices]
        if items:
            return Pool(items, usable=True, ended=ended)
        held = held or pool
    return replace(held, ended=ended)


def _where(
    connection: Connection,
    verified: Callable[[PlatformState | None], list[Access]],
    devices: Sequence[Device],
    platform: PlatformState | None,
) -> list[Access]:
    """The subscriptions `verified` finds for the kinds of `devices` (`verdict.where`), each with where it verifies and
    whether it holds a login (`records.with_login`). Without a device they are judged as for one that is no platform
    device: what the operator's pool alone releases takes no part then, for either program."""
    kinds = {device.platform for device in devices} or {False}
    found = verdict.where(lambda state: {item.record: item for item in verified(state)}, platform, kinds)
    held = records.with_login(connection, found)
    return [replace(item, where=on, login=record in held) for record, (item, on) in found.items()]


def _first(connection: Connection, org: UUID, devices: Sequence[Device], platform: PlatformState | None) -> Pool:
    """The first program's: the releases for the organization the hub verified, the operator's pool included while the
    verified platform log grants it. A token file of a device is no subscription (ADR-538)."""

    def verified(state: PlatformState | None) -> list[Access]:
        found = candidate_rows.current(connection, org, state)
        return [
            Access(FIRST, release.owner, release.id, found.readings.get(release.id))
            for release, judged in zip(found.releases, found.verdicts, strict=True)
            if judged == VERIFIED
        ]

    return Pool(_where(connection, verified, devices, platform))


def _second(connection: Connection, org: UUID, devices: Sequence[Device], platform: PlatformState | None) -> Pool:
    """The second program's: the organization's primary login and its further ones, each while its use names the
    organization, as the walk reads them (`access.org_record`, `shared.org_further`), and those persons released for
    it, the operator's pool included as for the first program (`shared.lent`); of all those the hub verified."""
    entry = BY_PROGRAM[SECOND]
    primary = access.org_record(connection, org, entry.kind)
    held = [] if primary is None else [Access(SECOND, org, primary, None, (limits.own_key(org, entry.family),))]
    held += [
        Access(SECOND, org, record, None, needs=PROGRAM_RECORDS)
        for record in shared.org_further(connection, org, entry.kind)
    ]

    def verified(state: PlatformState | None) -> list[Access]:
        lent = shared.lent(connection, [org], state, entry.kind)
        asked = [*held, *(Access(SECOND, item.owner, item.id, None, needs=item.needs()) for item in lent)]
        judged = verdict.of_records(connection, ((i.record, i.owner) for i in asked), state, kinds=(entry.kind,))
        return [item for item in asked if judged[item.record] == VERIFIED]

    items = _where(connection, verified, devices, platform)
    readings = readings_of(connection, [item.record for item in items])
    return Pool([replace(item, reading=readings.get(item.record)) for item in items])


def _judged(connection: Connection, now: datetime, items: Sequence[Access]) -> list[tuple[str, access.Candidate]]:
    """Each subscription as the access decision judges it (`access.candidates`), with its program: refused, used up,
    deferred or on probation, else free; with its free quota and the sessions that count for it."""
    keys = [item.key for item in items]
    held = limits.active(connection, [key for item in items for key in (item.key, *item.marks)], now)
    stale = access.needing_login(connection, [item.record for item in items])
    unproven = limits.probation(connection, keys, now)
    used = assigned.sessions(connection, NOBODY, keys, unproven, now)
    judged = []
    for item in items:
        marks = [limit for key in (item.key, *item.marks) for limit in held.get(key, [])]
        reason, until = (REFUSED, None) if item.key in stale else _state(item, marks, now)
        tried = used[item.key].tried
        if item.key in unproven and used[item.key].waiting:
            tried = now  # a choice that waits for it is its next try, as for a new task
        if reason is None and tried is not None and tried + limits.PROBATION_SPACING > now:
            reason, until = limits.DEFERRED, tried + limits.PROBATION_SPACING
        windows, read_at = _measured(item.reading)
        free = None if reason is not None else access.product(windows, now)
        at = None if free is None else read_at
        found = access.Candidate(item.key, access.SHARED, reason, free, at, used[item.key].count, until)
        judged.append((item.program, found))
    return judged


def _state(item: Access, marks: Sequence[limits.Limit], now: datetime) -> tuple[str | None, datetime | None]:
    """Why the subscription is no candidate now and when it is one again (None: unknown), by the limits `marks` and its
    newest reading; `(None, None)` while it is free. One that is blocked or used up is that first, also while the runner
    of every device refused it, as for the access decision (`access.candidates`)."""
    if any(limit.kind == limits.BLOCKED for limit in marks):
        return REFUSED, None
    windows = [] if item.reading is None else list(item.reading["windows"])
    ends = [limit.until for limit in marks if limit.kind == limits.EXHAUSTED]
    release = quotas.subscription_state(windows, now, limited=bool(ends), until=_last(ends))
    if release is not None:
        return limits.EXHAUSTED, release if release > now else None
    if item.devices and all(limits.refused_by(marks, {device}, now) is not None for device in item.devices):
        return UNUSABLE, None
    ends = [limit.until for limit in marks if limit.kind == limits.DEFERRED]
    return (limits.DEFERRED, _last(ends)) if ends else (None, None)


def _last(ends: Sequence[datetime | None]) -> datetime | None:
    """The latest of some ends, None when one of them is unknown or there is none."""
    known = [end for end in ends if end is not None]
    return max(known) if known and len(known) == len(ends) else None


def _measured(reading: Mapping[str, Any] | None) -> tuple[Sequence[dict[str, Any]] | None, datetime | None]:
    """The windows of a readable reading and its time, none for a missing or unreadable one."""
    if reading is None or reading.get("unreadable") or reading.get("fetched_at") is None:
        return None, None
    return list(reading["windows"]), parse_time(reading["fetched_at"])
