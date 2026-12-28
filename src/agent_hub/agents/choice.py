"""Which agent program a new task runs when nobody named one (ADR-1027 section 5): the hub chooses across both programs.

The subscriptions and the API keys of the first and of the second agent program take part in one choice, by the rules
of the access decision (`agent_hub.models.access`, ADR-818): the creator's access preference and crossing rules decide
which accesses count, the selection figure of the subscriptions decides among them, and the task takes the program of
the access that wins. What a task keeps is the program, the family and the access kind (`agent_hub.agents.pinning`);
which subscription a session runs on is the access decision's, made anew for every session.

- **Who asks**: `agent_hub.agents.defaults` for a new task that names no combination in a workgroup without an
  admin-set default (`decide`), also one a session captures (`agent_hub.tasks.requests`), and the registration of a
  `subagent.request` that names no model, of a task whose program the hub chose (`for_child`). A program that a person
  or an admin named is never asked about here.
- **The access kind** (`_kind`), by the preference (`hub.user_settings.model_access`, default `auto`; a subagent: the
  kind of its task): `platform` is DFX access, which only the first program runs; `subscription` and `api_key`
  themselves; `auto` a subscription when a device opens an own one of either program, else an API key when a device
  opens one of either. An own access no device opens serves nothing, but its owner still has it, as in the walk of the
  access decision (`access.walk`): without the crossing (`fallback_own_to_dfx`) the task takes its kind and waits for
  it, never the organization's subscriptions or DFX access in its place (`_own_kind`). Else a subscription when one of
  the organization serves its sessions, else DFX access when the organization holds a live DFX key, else the kind of
  what the creator holds, else a subscription. A used-up own subscription never turns into an API key or DFX access
  here: a task keeps its kind.
- **The subscriptions** (`_subscription`): every one of either program that serves the owner's own sessions
  (`agent_hub.subscriptions.ownuse`) and those of the organization - the further ones the one rule releases for it
  (`candidate_rows`, `subscriptions.shared.released_in`), the operator's that the platform devices of the workgroup
  report while the platform log grants them (`_operator`), and the organization's logins of the second program, each
  also of the organizations an admin's private organization is served for (ADR-1907). All of them take part alike, and
  none is a preferred one. A record that serves its owner's own sessions and is released to the organization as well
  counts once, as the owner's own. Each is judged by the limits the hub keeps, its newest reading and its need of a
  login (`_judged`), like the access decision judges it. The free one with the highest selection figure wins, then the
  fewest placements, then the ID (`access.choose`); one without a reading comes after every measured one, whatever its
  program. An own free one yields to one of the organization only when that has the higher figure (`access.outranks`)
  and the owner allows the crossing (`fallback_own_to_dfx`, `access.barred`): without it the organization's
  subscriptions do not serve an owner who has an own subscription, opened by a device or not; one its provider refused
  or that needs a login is none they have. A used-up one is passed over for a free one of either program; when none is
  free, the one released first decides, one with an unknown release after every known one, then an own one that cannot
  serve now.
- **The API keys** (`_api_key`): an own key of either program counts alike; of two the one with fewer live sessions.
- **A tie favours no program**: equal figures, release times or numbers of sessions go to the fewest placements, then to
  the smallest ID of the record, which names no program.
- **The placements** of every subscription, own or not, are those of its record (`access.placements`,
  `access.counted`); a live order from before own orders named their record counts for the record it means (`_unnamed`).
- **A program counts only where it can run**: an access of the second program takes part only while a device of the
  workgroup runs that program and opens the record (`_devices`, `credentials.eligibility.owners_by_device`): an online
  one, or - while no device of the workgroup is online - any. The same holds for an access of the first program, whose
  runtime every device has. Of several own subscriptions of a program, and of several logins of an organization, every
  device opens the first of the rule; the others only one whose runner opens the record an order names (`Access.needs`).
  An own access no such device opens is never free, and its crossing rule holds all the same.
  While the workgroup has no device at all, nobody can say what one would open, and the own accesses of both programs
  count as opened. Without any access that takes part the task runs the first program.
- **A model named with the task** decides the program through its family (`programs_for`): a model of the second
  program's family is run by that program, every other model by the first one. The person's default model in the
  settings is a preference within the first program and decides no program.

The choice only reads (`candidate_rows` with `store` false): `POST /v1/tasks` asks before it takes the audit lock. Every
read covers all subscriptions in one statement, and the first ones, which depend on nothing, are sent together
(`_ahead`); without an own access and a login of the second program nothing is left to choose (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, defaults, programs
from agent_hub.agents.combinations import Combination
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.crypto.encoding import parse_time
from agent_hub.device import runner_version
from agent_hub.device.features import AGENT_CODEX, OWN_RECORDS, PROGRAM_RECORDS
from agent_hub.models import access, candidate_rows, limits, quotas
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import load, settings
from agent_hub.subscriptions import shared, summary
from agent_hub.subscriptions.accounts import duplicate_records
from agent_hub.subscriptions.store import readings_of
from agent_hub.subscriptions.verdict import VERIFIED
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
FIRST, SECOND = combinations.CLAUDE_CODE, combinations.CODEX
SUBSCRIPTIONS = {FIRST: "claude_subscription", SECOND: "openai_subscription"}
API_KEYS = {FIRST: "anthropic_api_key", SECOND: "openai_api_key"}
"""The kinds of the records of each program: its subscription and its API key."""
FAMILY = {FIRST: combinations.CLAUDE, SECOND: combinations.OPENAI}
KEY_FAMILY = {FIRST: None, SECOND: combinations.OPENAI}
"""The family in the key an own API key of the program keeps its refusal under (`limits.own_api_key`)."""
NOBODY = UUID(int=0)
"""The session the placements are counted for: none yet, so no session is left out."""
UNUSABLE, REFUSED = "unusable", "refused"
"""Why an access is no candidate: no device opens it now; its provider refused it or it needs a login."""
WAITS = (limits.EXHAUSTED, limits.DEFERRED)
"""The reasons of an access that is free again at a time, known or not."""
FACTS = (
    "SELECT COALESCE(u.model_access, 'auto'), COALESCE(u.fallback_own_to_dfx, false), u.model_id,"
    " COALESCE((SELECT jsonb_object_agg(r.kind, r.ids) FROM ("
    "SELECT c.kind, jsonb_build_array(c.id) AS ids FROM hub.credential c WHERE c.owner_id = %(user)s"
    " AND c.kind = ANY(%(keys)s::text[]) AND c.is_primary"
    " UNION ALL SELECT o.kind, jsonb_agg(o.credential_id ORDER BY o.since, o.credential_id)"
    " FROM hub.subscription_own_use o WHERE o.owner_id = %(user)s AND o.kind = ANY(%(subscriptions)s::text[])"
    " GROUP BY o.kind) r), '{}'::jsonb),"
    " EXISTS (SELECT 1 FROM hub.dfx_key k WHERE k.org_id = %(org)s AND k.revoked_at IS NULL)"
    " FROM (SELECT 1) one LEFT JOIN hub.user_settings u ON u.user_id = %(user)s"
)
"""The creator's preference, crossing rule and default model, their own records by kind - the API key, and every
subscription that serves their own sessions in the order of the rule (`agent_hub.subscriptions.ownuse`) -, and whether
the organization holds a live DFX key."""
UNNAMED = (
    "SELECT "
    + limits.LIMIT_KEY.format(key="a.key", order="a")
    + ", array_agg(COALESCE(a.placed_at, a.decided_at)) FROM hub.session s"
    " JOIN hub.session_access a ON a.session_id = s.id"
    " JOIN hub.device d ON d.id = s.device_id"
    + limits.PROGRAM_JOIN
    + " WHERE s.state NOT IN ('stopped', 'failed') AND s.owner_id = %(user)s AND a.applied AND a.key IS NULL GROUP BY 1"
)
"""The live sessions of an owner whose order of an own access names no record, by the key of its limits
(`limits.LIMIT_KEY`), each with the time it was placed: those on an API key, which an order never names, and those on a
subscription ordered before own orders named their record, which means the first of the rule. `access.placements` and
`access.counted` count neither."""


DEVICES = (
    "SELECT d.id::text, d.kind = 'platform', %(second)s = ANY(d.features), %(records)s = ANY(d.features),"
    " %(own)s = ANY(d.features),"
    " p.disconnected_at IS NULL AND COALESCE(p.last_heartbeat_at > %(after)s, false)"
    " AND d.placement_paused_at IS NULL AND "
    + runner_version.meets_sql("d")
    + load.ASSIGNED
    + " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL" + load.structural_sql() + " ORDER BY d.id"
)
"""The devices of a workgroup the scheduler could place a session on (`load.ASSIGNED`, `load.structural_sql`), each with
what `Device` holds."""


OPERATOR_FILES = "SELECT snapshot FROM hub.operator_quota WHERE device_id = ANY(%s::uuid[]) ORDER BY device_id"
"""The token files of the operator's subscriptions some platform devices report."""


@dataclass(frozen=True)
class Asked:
    """For whom the hub chooses: the creator, the organization and workgroup of the task, and the hub's time."""

    user: UUID
    org: UUID
    wg: UUID
    root_key: bytes
    now: datetime
    admin_on: bool = False
    """The switch `admin_private_accesses` of the caller's configuration (ADR-1907)."""
    kind: str | None = None
    """The access kind that takes the place of the creator's preference: that of the task of a subagent."""


@dataclass(frozen=True)
class Facts:
    """What `FACTS` reads."""

    preference: str
    crossing: bool
    model: str | None
    records: Mapping[str, Sequence[str]]
    dfx_key: bool

    def own(self, kinds: Mapping[str, str]) -> dict[str, tuple[UUID, ...]]:
        """The creator's own records of `kinds` (`SUBSCRIPTIONS`, `API_KEYS`), by program, each program's in the order
        of the rule; a program without one is missing."""
        held = {program: self.records[kind] for program, kind in kinds.items() if kind in self.records}
        return {program: tuple(UUID(record) for record in records) for program, records in held.items()}


@dataclass(frozen=True)
class Device:
    """A device of the workgroup a session can run on."""

    id: str
    platform: bool
    second: bool
    """It runs the second program (`AGENT_CODEX`)."""
    opens: frozenset[str]
    """What its runner opens besides the first record of an owner: `PROGRAM_RECORDS`, `OWN_RECORDS` (`Access.needs`)."""
    online: bool


@dataclass(frozen=True)
class Access:
    """One subscription that takes part: the record `record` of `owner`, its limits and placements under `key`."""

    program: str
    key: str
    owner: UUID
    record: UUID
    reading: Mapping[str, Any] | None
    needs: str | None = None
    """The device feature without which a runner opens only the first record of the owner (ADR-1882): `OWN_RECORDS` for
    another own subscription, `PROGRAM_RECORDS` for another login of an organization; None for the first ones and for a
    released subscription, which every device opens by its ID."""
    own: bool = False

    def runs_on(self, device: Device) -> bool:
        """The device runs the program and takes this record's kind; whether it opens it is `Seen.opened`'s."""
        return (self.program == FIRST or device.second) and (self.needs is None or self.needs in device.opens)


@dataclass(frozen=True)
class Seen:
    """The devices of the workgroup and the owners whose records each of them opens, by device ID."""

    devices: Sequence[Device]
    opened: Mapping[str, set[str]]

    def on(self, item: Access) -> set[UUID]:
        """The devices a session on `item` could run on."""
        return {
            UUID(device.id)
            for device in self.devices
            if item.runs_on(device) and str(item.owner) in self.opened.get(device.id, ())
        }

    def opening(self, held: Mapping[str, Sequence[UUID]], owner: UUID) -> dict[str, Sequence[UUID]]:
        """The programs of `held`, the records of `owner` by program, of which a device that runs the program opens one:
        every such device opens the first of the rule, so its other records decide nothing here (`Access.needs`); all
        programs while the workgroup has no device (module docstring)."""
        if not self.devices:
            return dict(held)
        on = [device for device in self.devices if str(owner) in self.opened.get(device.id, ())]
        opens = {FIRST: bool(on), SECOND: any(device.second for device in on)}
        return {program: records for program, records in held.items() if opens[program]}


@dataclass(frozen=True)
class Draft:
    """One subscription as the hub knows it, before its placements are counted."""

    program: str
    key: str
    """The key its limits and placements are kept under."""
    name: str
    """What a tie goes by: the ID of the record, the label of a token file; it names no program."""
    source: str
    reason: str | None
    until: datetime | None
    windows: Sequence[dict[str, Any]] | None
    read_at: datetime | None


@dataclass(frozen=True)
class Choice:
    """The program that won, and whether its access is free now."""

    program: str
    free: bool
    needs: str | None = None
    """The device feature a session needs besides the program's runtime while only records that ask for one are free for
    it (`Access.needs`), that of the one that won."""


def programs_for(model: str | None, allowed: frozenset[str] | None) -> frozenset[str]:
    """The programs the hub chooses among for a task that may run `allowed` (None: every program; the third one is
    never chosen, only named) and whose request names `model`: the model's family decides the program (module
    docstring). A model of the second family for a task that may not run that program leaves the first one, whose check
    of the model refuses it."""
    both = combinations.FULL_PROGRAMS if allowed is None else combinations.FULL_PROGRAMS & allowed
    if model is None:
        return both
    second = programs.allows(combinations.OPENAI, model)
    return frozenset({SECOND}) if second and SECOND in both else frozenset({FIRST})


def decide(connection: Connection, asked: Asked, among: frozenset[str]) -> Combination:
    """The combination a new task takes (module docstring), chosen among the programs `among` (`programs_for`);
    `by_hub` only when there was more than one to choose from."""
    if among == combinations.FULL_PROGRAMS:
        ahead = _ahead(connection, asked)
        kind, choice = _chosen(connection, asked, ahead, asked.kind or ahead.facts.preference)
        return replace(_of(choice.program, kind), by_hub=True)
    facts = _facts(connection.execute(FACTS, _asking(asked)))
    preference = asked.kind or facts.preference
    if among == {SECOND}:
        # the model named the program: it has no DFX access, so that preference asks for whatever the creator holds
        held = combinations.API_KEY if facts.own(API_KEYS).get(SECOND) else combinations.SUBSCRIPTION
        auto = combinations.SUBSCRIPTION if facts.own(SUBSCRIPTIONS).get(SECOND) else held
        return _of(SECOND, preference if preference in (combinations.SUBSCRIPTION, combinations.API_KEY) else auto)
    return _of(FIRST, _first_kind(connection, asked, facts, preference))


def for_child(connection: Connection, asked: Asked, pinned: Combination) -> Combination | None:
    """The own combination of a subagent of a task pinned to `pinned` whose program the hub chose (module docstring):
    None when it runs the task's program - that one won, nothing of the other one is free now, or the task runs on DFX
    access, which only the first program has. Its `needs` names the device feature its access asks for besides the
    program's runtime (`Choice.needs`)."""
    if not pinned.by_hub or pinned.kind == combinations.PLATFORM:
        return None
    asked = replace(asked, kind=pinned.kind)
    # a task of the first program needs no look at it: that program without a rival is the one the child runs anyway
    alone = pinned.program == FIRST
    kind, choice = _chosen(connection, asked, _ahead(connection, asked), pinned.kind, alone=alone)
    if choice.program == pinned.program or not choice.free:
        return None
    return replace(_of(choice.program, kind), needs=choice.needs)


def _of(program: str, kind: str) -> Combination:
    family = combinations.OPENROUTER if kind == combinations.PLATFORM else FAMILY[program]
    found = combinations.find(program, family, kind)
    assert found is not None  # DFX access is only ever asked for the first program
    return found


@dataclass(frozen=True)
class Ahead:
    """What `_ahead` read."""

    facts: Facts
    logins: list[Access]
    """The logins of the second program the organization holds."""
    devices: list[Device]


def _ahead(connection: Connection, asked: Asked) -> Ahead:
    """The three reads no other one decides, sent together (ADR-1191), so the request waits once for them: in a
    pipeline of their own, or in the one the caller's registration opened."""
    values = {
        "wg": asked.wg,
        "second": AGENT_CODEX,
        "records": PROGRAM_RECORDS,
        "own": OWN_RECORDS,
        "after": load.online_after(asked.now, binding.online_window()),
    }
    with nullcontext() if connection.pgconn.pipeline_status else connection.pipeline():
        facts = connection.execute(FACTS, _asking(asked))
        logins = connection.execute(shared.ORG_PROGRAM, ([asked.org], [SUBSCRIPTIONS[SECOND]]))
        devices = connection.execute(DEVICES, values)
    held = _logins(asked.org, [UUID(str(row[0])) for row in logins.fetchall()])
    return Ahead(_facts(facts), held, _devices(devices.fetchall()))


def _asking(asked: Asked) -> dict[str, Any]:
    """The values of `FACTS`."""
    subscriptions, keys = list(SUBSCRIPTIONS.values()), list(API_KEYS.values())
    return {"user": asked.user, "org": asked.org, "subscriptions": subscriptions, "keys": keys}


def _facts(found: psycopg.Cursor[Any]) -> Facts:
    row = found.fetchone()
    assert row is not None  # the one row of `(SELECT 1) one`
    return Facts(str(row[0]), bool(row[1]), row[2], row[3], bool(row[4]))


def _first_kind(connection: Connection, asked: Asked, facts: Facts, preference: str) -> str:
    """The access kind of the first program alone (`_kind`). An own access of the second program serves no task of the
    first one, but it bars DFX access without the crossing like one of the first program does."""
    own, keys = facts.own(SUBSCRIPTIONS), facts.own(API_KEYS)
    held = _held_kind(FIRST in own, FIRST in keys)
    barred = bool(own or keys) and not facts.crossing
    return _kind(connection, asked, preference, own=held, logins=False, dfx=facts.dfx_key and not barred)


def _held_kind(own: object, keys: object) -> str | None:
    """The access kind of the owner's own accesses: `own` subscriptions first, then API keys; None without any."""
    return combinations.SUBSCRIPTION if own else combinations.API_KEY if keys else None


def _own_kind(facts: Facts, seen: Seen, user: UUID) -> str | None:
    """The access kind the creator's own accesses set for `auto` (module docstring): of those a device opens, else -
    while the crossing is not allowed - of those they hold; None when the task may go on to the organization's."""
    own, keys = facts.own(SUBSCRIPTIONS), facts.own(API_KEYS)
    opened = _held_kind(seen.opening(own, user), seen.opening(keys, user))
    return opened if opened is not None or facts.crossing else _held_kind(own, keys)


def _kind(
    connection: Connection,
    asked: Asked,
    preference: str,
    *,
    own: str | None,
    logins: bool,
    dfx: bool,
    last: str | None = None,
) -> str:
    """The access kind (module docstring): `own` the one the creator's own accesses set, `logins` an organization's
    login of the second program, `dfx` a live DFX key of the organization the creator may use, `last` the kind of what
    the creator holds when nothing of the organization serves (a subscription without any)."""
    if preference != "auto":
        return preference
    if own is not None:
        return own
    rest = combinations.PLATFORM if dfx else last or combinations.SUBSCRIPTION
    if logins or rest == combinations.SUBSCRIPTION:
        return combinations.SUBSCRIPTION
    pooled = defaults._pooled(connection, asked.org, asked.user, asked.root_key, admin_on=asked.admin_on)
    return combinations.SUBSCRIPTION if pooled else rest


def _chosen(
    connection: Connection, asked: Asked, ahead: Ahead, preference: str, *, alone: bool = True
) -> tuple[str, Choice]:
    """The access kind and the program chosen among both (module docstring). `alone`: with no access of the second
    program left the first one is the answer without a look at what is free there; False for a subagent of a task of the
    second program, which leaves its task's program only for one that has something free (`for_child`)."""
    first, facts = Choice(FIRST, True), ahead.facts
    if preference == combinations.PLATFORM:
        return preference, first
    own, keys = facts.own(SUBSCRIPTIONS), facts.own(API_KEYS)
    logins, served = [], [str(asked.org)]
    if preference != combinations.API_KEY:
        served = shared.serving(connection, asked.org, asked.user, on=asked.admin_on)
        logins = [*ahead.logins, *_admin_logins(connection, asked, served[1:])]
    if alone and not (logins or own or keys):
        return _first_kind(connection, asked, facts, preference), first
    devices = ahead.devices
    owners = {asked.user, *(item.owner for item in logins)}
    seen = Seen(devices, owners_by_device(connection, [device.id for device in devices], owners))
    logins = [item for item in logins if seen.on(item)]
    mine, last = _own_kind(facts, seen, asked.user), _held_kind(own, keys)
    kind = _kind(connection, asked, preference, own=mine, logins=bool(logins), dfx=facts.dfx_key, last=last)
    if kind == combinations.API_KEY:
        opened = seen.opening(keys, asked.user)
        return kind, Choice(_api_key(connection, asked.user, opened or keys), bool(opened))
    if kind == combinations.PLATFORM or (alone and not logins and SECOND not in own):
        return kind, first
    return kind, _subscription(connection, asked, facts, own, Shared(served, logins, seen))


def _api_key(connection: Connection, user: UUID, keys: Mapping[str, Sequence[UUID]]) -> str:
    """The program of the own API key a task takes: of two the one with fewer live sessions, on a tie the one with the
    smaller ID (module docstring); without any the first program."""
    if len(keys) < len(API_KEYS):
        return next(iter(keys), FIRST)
    live = _unnamed(connection, user)

    def order(program: str) -> tuple[int, str]:
        return len(live.get(limits.own_api_key(user, KEY_FAMILY[program]), ())), str(keys[program][0])

    return min(keys, key=order)


def _unnamed(connection: Connection, user: UUID) -> dict[str, list[datetime]]:
    return {row[0]: list(row[1]) for row in connection.execute(UNNAMED, {"user": user}).fetchall()}


def _admin_logins(connection: Connection, asked: Asked, admin: list[str]) -> list[Access]:
    """The logins of the second program held by the organizations `admin` an admin's private organization is served for
    (`shared.serving`; their records within the volume bound of ADR-1907 section 7a), without their readings."""
    if not admin:
        return []
    kind = SUBSCRIPTIONS[SECOND]
    held = shared.admin_records(connection, asked.org, admin, kind)
    return [login for org, records in held.items() for login in _logins(UUID(org), records)]


def _logins(org: UUID, records: Sequence[UUID]) -> list[Access]:
    """The logins of the second program `org` holds, in the order of the rule (`agent_hub.subscriptions.ownuse`)."""
    return [
        Access(SECOND, str(record), org, record, None, None if place == 0 else PROGRAM_RECORDS)
        for place, record in enumerate(records)
    ]


def _devices(rows: Iterable[Sequence[Any]]) -> list[Device]:
    """The devices of `DEVICES` a session could run on: the online ones that take new sessions, or all of them while
    there is none - the task waits then for whichever comes back first."""
    found = [
        Device(
            row[0],
            platform=bool(row[1]),
            second=bool(row[2]),
            opens=frozenset(name for name, has in zip((PROGRAM_RECORDS, OWN_RECORDS), row[3:5], strict=True) if has),
            online=bool(row[5]),
        )
        for row in rows
    ]
    return [device for device in found if device.online] or found


@dataclass(frozen=True)
class Shared:
    """What the organization's subscriptions are read by."""

    served: Sequence[str]
    """The organization and those an admin's private one is served for (`shared.serving`)."""
    logins: Sequence[Access]
    """The logins of the second program some device opens."""
    seen: Seen


def _subscription(
    connection: Connection, asked: Asked, facts: Facts, own: Mapping[str, Sequence[UUID]], given: Shared
) -> Choice:
    """The program of the subscription a task takes (module docstring): the own ones are judged first, and the
    organization's are read only when the crossing rules let them serve the owner. A record that is own and released to
    the organization as well counts as the own one, unless no device opens it as that (`Access.needs`)."""
    fable = facts.model is not None and quotas.model_family(facts.model) == quotas.FABLE
    held = _own(connection, asked, own)
    mine = _ranked(connection, asked, _judged(connection, asked, held, given.seen), fable=fable)
    # an own subscription that is refused or needs a login is none the owner has (`access.walk`)
    rules = access.Settings(own_to_dfx=facts.crossing)
    barred = access.barred(rules, own=any(item.reason != REFUSED for _program, item in mine), pool_used_up=False)
    theirs: list[tuple[str, access.Candidate]] = []
    if access.OPERATOR not in barred:
        counted = {item.key for _program, item in mine if item.reason != UNUSABLE}
        released = _organization(connection, asked, given, fable=fable)
        theirs = [(program, item) for program, item in released if item.key not in counted]
    best, other = _best(mine), _best(theirs)
    won = best if best is not None and (other is None or not access.outranks(other[1].rank, best[1].rank)) else other
    if won is not None:
        sources = {True: access.OWN, False: access.SHARED}
        asks = {(sources[item.own], item.key): item.needs for item in (*held, *given.logins)}
        free = {
            asks.get((item.source, item.key))
            for program, item in (*mine, *theirs)
            if program == won[0] and item.reason is None
        }
        return Choice(won[0], True, None if None in free else asks[won[1].source, won[1].key])
    # nothing is free: the one released first, an unknown release last, a tie by the order of `access.order_key`; then
    # an own one that cannot serve now - never a program the creator holds nothing for
    never = datetime.max.replace(tzinfo=asked.now.tzinfo)
    waiting = [
        (item.reason not in WAITS, item.until or never, item.placements, item.key, program)
        for program, item in (*mine, *theirs)
        if item.reason in WAITS or item.source == access.OWN
    ]
    return Choice(min(waiting)[4] if waiting else FIRST, False)


def _best(judged: Iterable[tuple[str, access.Candidate]]) -> tuple[str, access.Candidate] | None:
    """The free candidate the access decision's order puts first (`access.choose`), with its program."""
    of = {item.key: (program, item) for program, item in judged}
    chosen = access.choose(item for _program, item in of.values())
    return None if chosen is None else of[chosen.key]


def _own(connection: Connection, asked: Asked, own: Mapping[str, Sequence[UUID]]) -> list[Access]:
    """The creator's own subscriptions of both programs; one whose account is a subscription of an organization of
    theirs serves from there (`accounts.duplicate_records`, which compares the accounts of the first program: the hub
    learns no account of the second one)."""
    duplicates = duplicate_records(connection, [asked.user]) if FIRST in own else set()
    held = [
        (program, record, None if place == 0 else OWN_RECORDS)
        for program, records in own.items()
        for place, record in enumerate(records)
        if record not in duplicates
    ]
    readings = readings_of(connection, [record for _program, record, _needs in held])
    return [
        Access(program, str(record), asked.user, record, readings.get(record), needs, own=True)
        for program, record, needs in held
    ]


def _organization(
    connection: Connection, asked: Asked, given: Shared, *, fable: bool
) -> list[tuple[str, access.Candidate]]:
    """The organization's subscriptions of both programs, judged: the released ones, the logins and the operator's
    (`_operator`)."""
    platform = platform_state(connection, asked.root_key)
    served, logins, devices = given.served, given.logins, given.seen.devices
    known = settings.access()
    key = None if known is None else known.verdict_key
    if len(served) > 1:
        admin = [UUID(org) for org in served[1:]]
        prepared = candidate_rows.admin_read(connection, asked.org, platform, asked.now, key, admin=admin, store=False)
    else:
        prepared = candidate_rows.read(connection, asked.org, platform, asked.now, key, needs=False, store=False)
    released = [
        Access(FIRST, str(release.id), release.owner, release.id, prepared.readings.get(release.id))
        for release, verdict in zip(prepared.releases, prepared.verdicts, strict=True)
        if verdict == VERIFIED
    ]
    readings = readings_of(connection, [item.record for item in logins])
    items = [*released, *(replace(item, reading=readings.get(item.record)) for item in logins)]
    opened = owners_by_device(connection, [device.id for device in devices], {item.owner for item in items})
    drafts = _judged(connection, asked, items, Seen(devices, opened))
    granted = [] if platform is None else [org for org in served if platform.operator_subscribed(org)]
    if granted:
        drafts += _operator(connection, asked, UUID(granted[0]), [device.id for device in devices if device.platform])
    return _ranked(connection, asked, drafts, fable=fable)


def _operator(connection: Connection, asked: Asked, org: UUID, devices: Sequence[str]) -> list[Draft]:
    """The operator's subscriptions the platform devices `devices` of the workgroup report, judged like the access
    decision judges them (`access._files`): each label once, with its newest reading on a platform device of the granted
    organization `org` and the limits the hub keeps; free when it is free on one of the devices."""
    rows = connection.execute(OPERATOR_FILES, (list(devices),)).fetchall() if devices else []
    entries = [entry for (snapshot,) in rows for entry in snapshot]
    if not entries:
        return []
    now = asked.now
    reported = quotas.limited_files(connection, entries, now)
    listed = (reported, quotas.operator_files(connection, org, now))
    newest = {read["label"]: read for read in summary.newest_files([access._readings(files, now) for files in listed])}
    found: dict[str, Draft] = {}
    for entry in reported:
        draft = _file(entry, newest[entry["name"]], now)
        if draft.key not in found or draft.reason is None:
            found[draft.key] = draft
    return list(found.values())


def _file(entry: Mapping[str, Any], read: Mapping[str, Any], now: datetime) -> Draft:
    """A token file as its device reports it (`entry`), with the newest reading of its label (`read`)."""
    limit = None if read["until"] is None else parse_time(read["until"])
    release = quotas.subscription_state(read["windows"], now, limited=read["state"] == limits.EXHAUSTED, until=limit)
    reason: str | None = None
    until: datetime | None = None
    if entry["state"] in access.FILE_STATES:
        reason = UNUSABLE
    elif release is not None:
        reason, until = limits.EXHAUSTED, release if release > now else None
    elif entry["state"] == limits.DEFERRED:
        reason, until = limits.DEFERRED, access.deferral(dict(entry), now)
    windows, read_at = _measured({**read, "unreadable": not read["readable"]})
    key = limits.operator_key(entry["name"])
    return Draft(FIRST, key, key, access.FILE, reason, until, windows, read_at)


def _judged(connection: Connection, asked: Asked, items: Sequence[Access], seen: Seen) -> list[Draft]:
    """Each subscription as the access decision judges it (`access.candidates`): refused by its provider or in need of a
    login, not to be opened by any device, used up by a limit or its newest reading, or deferred - else free."""
    if not items:
        return []
    held = limits.active(connection, [item.key for item in items], asked.now)
    observed = quotas.observed_limits(connection, [item.record for item in items if _measured_here(item)])
    stale = access.needing_login(connection, [item.record for item in items])
    found = []
    for item in items:
        known = quotas.Known(item.record, item.reading, held.get(item.key, []), observed)
        reason, until = _state(asked.now, item, known, seen)
        if str(item.record) in stale and reason != UNUSABLE:
            reason, until = REFUSED, None
        source = access.OWN if item.own else access.SHARED
        found.append(Draft(item.program, item.key, str(item.record), source, reason, until, *_measured(item.reading)))
    return found


def _ranked(
    connection: Connection, asked: Asked, drafts: Sequence[Draft], *, fable: bool
) -> list[tuple[str, access.Candidate]]:
    """The candidates of the choice with their programs (`access._ranked_steps`): a free one on probation waits for the
    next try, every other free one has its selection figure and its placements; each under what a tie goes by."""
    if not drafts:
        return []
    now, keys = asked.now, [draft.key for draft in drafts]
    unproven = limits.probation(connection, keys, now)
    live = access.placements(connection, NOBODY, keys, unproven)
    unnamed = _unnamed(connection, asked.user) if any(draft.source == access.OWN for draft in drafts) else {}
    judged = []
    for draft in drafts:
        reason, until, tried = draft.reason, draft.until, live[draft.key].tried
        if reason is None and tried is not None and tried + limits.PROBATION_SPACING > now:
            reason, until = limits.DEFERRED, tried + limits.PROBATION_SPACING
        # a week of Fable is a window of the first program alone
        measured = None if reason is not None else draft.windows
        free = access.product(measured, now, fable=fable and draft.program == FIRST)
        judged.append((draft, reason, until, free, None if free is None else draft.read_at))
    counts = access.counted(connection, NOBODY, live, [(draft.key, at) for draft, _reason, _until, _free, at in judged])
    return [
        (
            draft.program,
            access.Candidate(
                draft.name,
                draft.source,
                reason,
                free,
                at,
                counts[(draft.key, at)] + sum(at is None or placed > at for placed in unnamed.get(draft.key, ())),
                until,
            ),
        )
        for draft, reason, until, free, at in judged
    ]


def _measured_here(item: Access) -> bool:
    """The access decision counts the limit the measuring device observed last (`quotas.own_release`): for an own
    subscription of the first program alone."""
    return item.own and item.program == FIRST


def _state(now: datetime, item: Access, known: quotas.Known, seen: Seen) -> tuple[str | None, datetime | None]:
    """Why the subscription is no candidate now and when it is one again (None: unknown), by the limits and the newest
    reading `known` of it; `(None, None)` while it is free."""
    marks = known.held
    # no device opens it, or every one that does had its runner refuse it: none could start a session on it. Asked
    # first, as the walk does (`access.own_step`): such an own one bars the crossing, a refused one does not
    if all(limits.refused_by(marks, {device}, now) is not None for device in seen.on(item)):
        return UNUSABLE, None
    if any(limit.kind == limits.BLOCKED for limit in marks):
        return REFUSED, None
    if _measured_here(item):
        release = quotas.own_release(known, now, blocked=False)
    else:
        ends = [limit.until for limit in marks if limit.kind == limits.EXHAUSTED]
        release = quotas.subscription_state(known.windows, now, limited=bool(ends), until=_last(ends))
    if release is not None:
        return limits.EXHAUSTED, release if release > now else None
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
