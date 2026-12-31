"""Which agent program a new task runs when nobody named one (ADR-1027 section 5): the hub chooses across both programs.

The subscriptions and the API keys of the first and of the second agent program take part in one choice, by the rules
of the access decision (`agent_hub.models.access`, ADR-818): the creator's access preference and crossing rules decide
which accesses count, the selection figure of the subscriptions decides among them, and the task takes the program of
the access that wins. What a task keeps is the program, the family and the access kind (`agent_hub.agents.pinning`);
which subscription a session runs on is the access decision's, made anew for every session.

- **Who asks**: `agent_hub.agents.defaults` for a new task that names no combination in a workgroup without an
  admin-set default (`decide`), also one a session captures (`agent_hub.tasks.requests`), and the registration of a
  `subagent.request` that names no model, of a task whose program the hub chose (`for_child`). A program that a person
  or an admin named is never asked about here. A Review 1 takes no part in the choice: it runs the implementer's
  program (`agent_hub.agents.implementer`), and only its access is chosen here (`on_program`).
- **The access kind** (`_kind`), by the preference (`hub.user_settings.model_access`, default `auto`; a subagent: the
  kind of its task): `platform` is DFX access, which only the first program runs; `subscription` and `api_key`
  themselves; `auto` a subscription when a device opens an own one of either program, else an API key when a device
  opens one of either. An own access no device opens serves nothing, but its owner still has it, as in the walk of the
  access decision (`access.walk`): without the crossing (`fallback_own_to_dfx`) the task takes its kind and waits for
  it, never the organization's subscriptions or DFX access in its place (`_own_kind`). Else a subscription when one of
  the organization serves its sessions, else DFX access when the organization holds a live DFX key, else the kind of
  what the creator holds, else a subscription. A used-up own subscription never turns into an API key or DFX access
  here: a task keeps its kind.
- **The subscriptions** (`_subscription`): the owner's own ones - the marked one of each program and every further
  record of either program whose use names the own sessions (`shared.own_used`, ADR-1882), those as `access.further_own`
  reads them - and those of the organization - the further ones the one rule releases for it (`candidate_rows`,
  `subscriptions.shared.released_in`; those of the operator's pool while the platform log grants it, for either program
  on a platform device alone, as in the walk) and the organization's logins of the second program whose use names it
  (`shared.org_held`) and those a person released for it, by name or through the operator's pool (`shared.lent`, while a
  device opens those), each also of the organizations an admin's private organization is served for (ADR-1907): the
  records the walk of the access decision reads, no other one. A token file of a device is no subscription (ADR-538),
  and a record its owner logged out of takes no part, an own one as little as one of the organization
  (`records.LOGGED_IN`): it never decides the program. It still keeps the access kind as it would with a login, so the
  task waits for a login of either program: an own one as every own subscription that needs a login does (`Facts.ended`,
  `_held_kind`), with DFX access only by the crossing and an own API key not in its place; one of the organization
  (`Access.login`, `defaults._pooled`) whatever the crossing says. A hosted orchestrator goes on to an own API key
  beside an own one, of either program (`Asked.hosted`).
  One counts only on the devices for whose kind the hub's verdict verifies its record, for either program, as in the
  walk: with the verified platform state on a platform device, without it on every other one (`_where`,
  `verdict.where`).
  Each is judged by the limits the hub keeps, its newest reading and its need of a login (`_judged`), like the access
  decision judges it. The free one that has the most left for one more session wins (its selection figure shared with
  the sessions its reading does not show yet, `access.rank_of`), then the fewest placements, then the ID
  (`access.choose`); one without a reading comes after every measured one, one close to its limit after all of them,
  whatever its program. An own free one yields to one of the organization only when that goes before it
  (`access.outranks`) and the owner allows the crossing
  (`fallback_own_to_dfx`, `access.barred`): without it the organization's subscriptions do not serve an owner who has an
  own subscription, opened by a device or not; one its provider refused or that needs a login is none they have, also
  where no device opens it. A further record of the own sessions is an own one only on a device that takes such records
  (`shared.TAKES_OWN`), as the walk has it, and bars the organization's there alone. A used-up one is passed over for a
  free one of either program; when none is free, the one released first decides, one with an unknown release after every
  known one, then an own one that cannot serve now.
- **The model** (`_models`): a subscription that refuses the model the session would run on it (`limits.REFUSED_MODEL`)
  is not free until that refusal ends, a used-up week of that model's family uses it up as well - the marked one only
  for a model somebody requires (`Asked.required`) -, and its figure is the one for that model, all as in the access
  decision (`access.own_step`, `access.candidates`): the role model of the task's handling where the program allows it,
  else the creator's default model where it does, else the program's default - for each program its own. A session of
  the second program never runs the creator's default, and without a named model it runs its family's default by name
  (`programs.session_model`), so a refusal of that one counts. A used-up subscription is free again at its own release,
  whatever model it refuses.
- **Choices that wait** (`_pending`): a task the hub chose a program for keeps the key of the access that won
  (`hub.task_combination.access_key`). Until its first session is placed no order names that access, so the choice
  counts it there as one placement; from its first order on the placements count it, so neither its retries nor a
  placement that ended counts twice. A captured task without a session waits for nobody and does not count. The
  choices of tasks that start now are made one after the other (`CHOICE_LOCK`), each until its task is stored, so
  simultaneous creations see each other. A subagent only reads them: its registration holds the audit lock, which a
  creation takes after this one. The choice made again after a start without an access (`agent_hub.sessions.rechoice`)
  only reads them for the same reason: it is made under its task's lock, which holds the audit lock and so makes those
  choices one after the other. It misses only a creation that chose and did not store its task yet, so at worst equal
  accesses get their tasks unevenly.
- **The API keys** (`_api_key`): an own key of either program counts alike; of two the one with fewer live sessions.
- **A tie favours no program**: equal ranks, release times or numbers of sessions go to the fewest placements, then to
  the smallest ID of the record, which names no program.
- **A program counts only where it can run**: an access of the second program takes part only while a device of the
  workgroup runs that program and opens the record (`_devices`, `credentials.eligibility.owners_by_device`): an online
  one, or - while no device of the workgroup is online - any. The same holds for an access of the first program, whose
  runtime every device has. An own access no such device opens is never free, and its crossing rule holds all the same.
  One and the same device has to do all of it (`Seen.on`): run the program, open the record, not have refused it, for a
  record of the operator's pool be a platform device, and for a record an admin's private organization is served through
  another organization also admit that organization's accesses (ADR-1907, `shared.admin_orgs_by_device`), as the access
  decision asks its session's device. A subagent that
  leaves its task's program goes only to such a device of the access that won (`Combination.devices`), and so does
  every attempt after a start of it that failed: the same choice is made again among the accesses of its program alone
  (`again`).
  A window of the agent tool runs on the second program only on a device that has its terminal as well
  (`PROGRAM_SESSIONS`, `agent_hub.agents.session_types`), so for a window only such a device runs that program.
  While the workgroup has no device at all, nobody can say what one would open, and the own accesses of both programs
  count as opened, each judged by its own limits and its reading. Without any access that takes part the task gets the
  first program; a login of either program continues it, and its next attempt chooses again
  (`agent_hub.sessions.rechoice`).
- **A model named with the task** decides the program through its family (`programs_for`): a model of the second
  program's family is run by that program, every other model by the first one. The person's default model in the
  settings is a preference within the first program and decides no program.

The choice only reads (`candidate_rows` with `store` false): `POST /v1/tasks` asks before it takes the audit lock. Every
read covers all subscriptions in one statement, and the first ones, which depend on nothing, are sent together
(`_ahead`); without an own access and a login of the second program nothing is left to choose (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from agent_hub import subscription_kinds
from agent_hub.agents import combinations, defaults, programs
from agent_hub.agents.combinations import Combination
from agent_hub.credentials import records
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.crypto.encoding import parse_time
from agent_hub.device import runner_version
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS, PROGRAM_SESSIONS
from agent_hub.features import TASK_HANDLING
from agent_hub.handling import settings as handling_settings
from agent_hub.log.platform import PlatformState
from agent_hub.models import access, candidate_rows, limits, quotas
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import load, settings
from agent_hub.subscriptions import opening, shared, verdict
from agent_hub.subscriptions.store import readings_for, readings_of
from agent_hub.subscriptions.verdict import ANYWHERE, VERIFIED, Where
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
FAMILY = {entry.program: entry.family for entry in subscription_kinds.SUBSCRIPTIONS}
SUBSCRIPTIONS = {entry.program: entry.kind for entry in subscription_kinds.SUBSCRIPTIONS}
API_KEYS = {entry.program: entry.api_key_kind for entry in subscription_kinds.SUBSCRIPTIONS}
"""The provider family and the kinds of the records of each program (`agent_hub.subscription_kinds`)."""
DEFAULT = next(item.program for item in combinations.ALLOWED if item.kind == combinations.PLATFORM)
"""The program with DFX access, which every device runs: a task without any access that takes part gets it."""
KEY_FAMILY = {
    item.program: item.family if item.further else None
    for item in combinations.ALLOWED
    if item.kind == combinations.SUBSCRIPTION and item.program in FAMILY
}
"""The family in the key an own access of the program keeps its limits under (`limits.own_key`)."""
LOGINS = [kind for program, kind in SUBSCRIPTIONS.items() if KEY_FAMILY[program] is not None]
"""The kinds of the subscriptions an organization holds as a login of a further program (`shared.ORG_HELD`)."""
OPENS = shared.OPENS
"""The device features for the logins of the second program besides an organization's primary one."""
NOBODY = UUID(int=0)
"""The session the placements are counted for: none yet, so no session is left out."""
UNUSABLE, REFUSED = "unusable", "refused"
"""Why an access is no candidate: no device opens it now; its provider refused it or it needs a login."""
WAITS = (limits.EXHAUSTED, limits.DEFERRED, limits.REFUSES_MODEL)
"""The reasons of an access that is free again at a time, known or not."""
FACTS = (
    "SELECT COALESCE(u.model_access, 'auto'), COALESCE(u.fallback_own_to_dfx, false), u.model_id,"
    f" COALESCE((SELECT jsonb_object_agg(c.kind, jsonb_build_array(c.id, {records.LOGGED_IN})) FROM hub.credential c"
    " WHERE c.owner_id = %(user)s AND c.kind = ANY(%(kinds)s::text[]) AND c.is_primary), '{}'::jsonb),"
    " EXISTS (SELECT 1 FROM hub.dfx_key k WHERE k.org_id = %(org)s AND k.revoked_at IS NULL)"
    " FROM (SELECT 1) one LEFT JOIN hub.user_settings u ON u.user_id = %(user)s"
)
"""The creator's preference, crossing rule and default model, their own records by kind, each with whether it holds a
login, and whether the organization holds a live DFX key."""
OWN_LIVE = (
    "SELECT "
    + limits.LIMIT_KEY.format(key="a.key", order="a")
    + ", count(*) FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " JOIN hub.device d ON d.id = s.device_id"
    + limits.PROGRAM_JOIN
    + " WHERE s.state NOT IN ('stopped', 'failed') AND s.owner_id = %(user)s AND a.applied AND a.key IS NULL GROUP BY 1"
)
"""The live sessions of an owner on each own access, by the key of its limits (`limits.LIMIT_KEY`): the order of an own
access names no key, so `access.placements` counts none of them (`_api_key`; the own subscriptions:
`access.OWN_PLACED`)."""
CHOICE_LOCK = 742180114
"""The advisory lock a creation that starts its task holds from its choice to its commit (module docstring). It is taken
before every lock of `append_events` and before the audit lock, and by nobody who holds one of them."""
PENDING = (
    "SELECT c.access_key, count(DISTINCT c.task_id) FROM hub.session s"
    " JOIN hub.task_combination c ON c.task_id = s.task_id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND s.device_id IS NULL AND s.depth = 0"
    " AND c.access_key = ANY(%s::text[]) AND NOT EXISTS (SELECT 1 FROM hub.session o"
    " JOIN hub.session_access a ON a.session_id = o.id WHERE o.task_id = s.task_id) GROUP BY c.access_key"
)
"""The tasks that wait for their first placement, by the access their program was chosen for (`_pending`): read from the
partial index `session_live`. A task any session of which ever had an order is none of them."""


DEVICES = (
    "SELECT d.id::text, ARRAY(SELECT f FROM unnest(d.features) f WHERE f = ANY(%(features)s::text[])),"
    " p.disconnected_at IS NULL AND COALESCE(p.last_heartbeat_at > %(after)s, false)"
    " AND d.placement_paused_at IS NULL AND "
    + runner_version.meets_sql("d")
    + ", d.kind = 'platform', "
    + shared.TAKES_OWN.format(dv="d")
    + load.ASSIGNED
    + " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL" + load.structural_sql() + " ORDER BY d.id"
)
"""The devices of a workgroup the scheduler could place a session on (`load.ASSIGNED`, `load.structural_sql`), each with
what `Device` holds, the last one whether it takes the records of the own sessions (`shared.TAKES_OWN`)."""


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
    window: bool = False
    """The task is a window of the agent tool (module docstring)."""
    handling: str | None = None
    """How the task is handled, whose role model it gets (ADR-1012 section 4); None: it gets none."""
    models: Mapping[str, tuple[str | None, ...]] = field(default_factory=dict)
    """The models named for a session of a program, the first one first, in the place of the role model and the
    creator's default: those of a subagent on its task's program (`agent_hub.operations.register`)."""
    required: str | None = None
    """The program whose model of `models` is required, because its parent is bound to it (`access.DECIDED_MODEL`); a
    role model and the creator's default are preferences."""
    only: str | None = None
    """The one program whose accesses take part, None for both: a next attempt keeps its program (`again`)."""
    starts: bool = False
    """The task starts with its creation, so its choice is made under `CHOICE_LOCK`; never for a caller that holds the
    audit lock (module docstring)."""
    ended: bool = False
    """An organization that would serve the hosted orchestrator holds a subscription of the second program its owner
    logged out of (`hosted_choice.combination`): as one among the logins here (`Choice.ended`)."""
    hosted: bool = False
    """The task is a hosted orchestrator, which walks its owner's own accesses (`hosted_choice.combination`): an own API
    key serves it beside an own subscription they logged out of (`_held_kind`)."""


@dataclass(frozen=True)
class Facts:
    """What `FACTS` reads."""

    preference: str
    crossing: bool
    model: str | None
    records: Mapping[str, str]
    """The creator's own records that take part, by kind."""
    dfx_key: bool
    ended: Mapping[str, UUID] = field(default_factory=dict)
    """The creator's own subscriptions they logged out of, by program: none is a candidate, but each still bars paid
    access (`_held_kind`)."""
    mine: tuple[Access, ...] = ()
    """The creator's verified records of the own sessions besides the marked ones, those they logged out of included
    (`_with_mine`)."""

    def own(self, kinds: Mapping[str, str]) -> dict[str, UUID]:
        """The creator's own records of `kinds` (`SUBSCRIPTIONS`, `API_KEYS`), by program."""
        return {program: UUID(self.records[kind]) for program, kind in kinds.items() if kind in self.records}

    def subscribed(self) -> set[str]:
        """The programs of the creator's own subscriptions with a login, the marked ones and the others."""
        return {*self.own(SUBSCRIPTIONS), *(item.program for item in self.mine if item.login)}

    def logged_out(self) -> set[str]:
        """The programs of those they logged out of."""
        return {*self.ended, *(item.program for item in self.mine if not item.login)}


@dataclass(frozen=True)
class Device:
    """A device of the workgroup a session can run on."""

    id: str
    programs: frozenset[str]
    """The programs it runs (`combinations.RUNTIME_FEATURES`; for a window with their terminal, `PROGRAM_SESSIONS`)."""
    opens: frozenset[str]
    """Those of `OPENS` it announced: which logins of the second program it opens besides an organization's primary one
    (ADR-1882); and `OWN_RECORDS` while a session on it can run on a record of its owner's own sessions
    (`shared.TAKES_OWN`)."""
    online: bool
    platform: bool
    """It is a platform device: the operator's pool reaches it alone, and it judges a record with the verified platform
    state (`verdict.where`)."""


@dataclass(frozen=True)
class Access:
    """One subscription that takes part: the record `record` of `owner`, its limits under `key` and `marks`."""

    program: str
    key: str
    owner: UUID
    record: UUID
    reading: Mapping[str, Any] | None
    marks: tuple[str, ...] = ()
    """The other keys the hub keeps limits of it under: the family key of an organization's primary login."""
    needs: str | None = None
    """The feature of `Device.opens` a device needs to run a session on it (`shared.Release.needs`)."""
    own: bool = False
    """It is one of the owner's own ones: the marked one, or with `needs` another one of the own sessions."""
    named: frozenset[str] = frozenset()
    """The organizations it is released for by name or that hold it themselves: the task's own one, or those an admin's
    private one is served for (ADR-1907)."""
    pooled: frozenset[str] = frozenset()
    """Those that have it through the operator's pool (`shared.Release.pooled`): it serves a platform device alone."""
    yields: frozenset[str] = frozenset()
    """The devices on which an own login gives way to another record of its account (`opening.yields_on`), and those
    that do not take the records of the own sessions or on whose kind its record does not verify, where such a one is no
    own access."""
    where: Where = ANYWHERE
    """The kinds of devices its record verifies on (`_where`)."""
    login: bool = True
    """Its owner did not log out of it (`_where`): without a login it is no candidate and only keeps the access kind."""

    def runs_on(self, device: Device) -> bool:
        """The device runs the program, takes this record's kind, by its own verdict too, and does not pass it over;
        whether it opens it is `Seen.opened`'s."""
        takes = (self.needs is None or self.needs in device.opens) and device.id not in self.yields
        return self.program in device.programs and takes and self.where.on(device.platform)


@dataclass(frozen=True)
class Seen:
    """The devices of the workgroup and the owners whose records each of them opens, by device ID."""

    devices: Sequence[Device]
    opened: Mapping[str, set[str]]
    org: str
    """The task's organization."""
    admin: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """The organizations an admin's private one is served for on each device (`shared.admin_orgs_by_device`)."""

    def admits(self, item: Access, device: Device) -> bool:
        """An access of the creator's own serves on every device; any other one where an organization that has it serves
        the task's sessions on the device: its own one everywhere, those of an admin's private one where they are
        admitted, and through the operator's pool on a platform device alone."""
        if item.own:
            return True
        orgs = item.named | item.pooled if device.platform else item.named
        return not orgs.isdisjoint({self.org, *self.admin.get(device.id, ())})

    def on(self, item: Access) -> set[UUID]:
        """The devices a session on `item` could run on: each meets every condition itself (module docstring)."""
        return {
            UUID(device.id)
            for device in self.devices
            if item.runs_on(device) and str(item.owner) in self.opened.get(device.id, ()) and self.admits(item, device)
        }

    def running(self, program: str, owner: UUID) -> frozenset[str]:
        """The devices that run `program` and open the records of `owner`."""
        return frozenset(
            device.id
            for device in self.devices
            if program in device.programs and str(owner) in self.opened.get(device.id, ())
        )

    def opening(self, held: Mapping[str, UUID], owner: UUID) -> dict[str, UUID]:
        """The records `held` of `owner`, by program, that a device which runs the program opens; all of them while the
        workgroup has no device (module docstring)."""
        if not self.devices:
            return dict(held)
        return {program: record for program, record in held.items() if self.running(program, owner)}


@dataclass(frozen=True)
class Draft:
    """One subscription as the hub knows it, before its placements are counted."""

    program: str
    key: str
    """The key its limits and placements are kept under."""
    name: str
    """What a tie goes by: the ID of the record; it names no program."""
    source: str
    reason: str | None
    until: datetime | None
    windows: Sequence[dict[str, Any]] | None
    read_at: datetime | None
    devices: frozenset[str]
    """The devices a session on it can run on now: those of `Seen.on` whose runner did not refuse it."""


class Judged(NamedTuple):
    """One subscription as the access decision ranks it, with its program and the devices of its `Draft`."""

    program: str
    item: access.Candidate
    devices: frozenset[str]


@dataclass(frozen=True)
class Choice:
    """The program that won, and whether its access is free now."""

    program: str
    free: bool
    needs: str | None = None
    """The feature of `Device.opens` the access that won needs of its device (`Access.needs`)."""
    key: str | None = None
    """The key the limits of the access that won are kept under (`_pending`); None when nothing was compared."""
    devices: frozenset[str] = frozenset()
    """The devices a session on the access that won can run on, also while it is not free."""
    ended: bool = False
    """A login of the second program that serves the task's sessions is one its owner logged out of: the access walk of
    the first program takes no session onto it, so a pin keeps that one from paid access (`Combination.gated`)."""


def programs_for(model: str | None, allowed: frozenset[str] | None) -> frozenset[str]:
    """The programs the hub chooses among for a task that may run `allowed` (None: every program; the third one is
    never chosen, only named) and whose request names `model`: the model's family decides the program (module
    docstring). A model of the second family for a task that may not run that program leaves the first one, whose check
    of the model refuses it."""
    both = combinations.FULL_PROGRAMS if allowed is None else combinations.FULL_PROGRAMS & allowed
    if model is None:
        return both
    named = frozenset(program for program in both if programs.allows(FAMILY[program], model))
    return named or frozenset({DEFAULT})


def decide(connection: Connection, asked: Asked, among: frozenset[str]) -> Combination:
    """The combination a new task takes (module docstring), chosen among the programs `among` (`programs_for`);
    `by_hub` only when there was more than one to choose from."""
    ahead = _ahead(connection, asked)
    if among == combinations.FULL_PROGRAMS:
        kind, choice = _chosen(connection, asked, ahead, asked.kind or ahead.facts.preference)
        gated = kind == combinations.SUBSCRIPTION and choice.ended
        return replace(_of(choice.program, kind), by_hub=True, access=choice.key, gated=gated)
    facts = _with_mine(ahead.facts, _verified(connection, asked, ahead.taken(), ahead.devices))
    preference = asked.kind or facts.preference
    program = next(iter(among), DEFAULT)
    if program == DEFAULT:
        return _of(program, _first_kind(connection, asked, facts, preference))
    # the model named the program: it has no DFX access, so that preference asks for whatever the creator holds
    own, keys, ended = facts.subscribed(), facts.own(API_KEYS), facts.logged_out()
    held = _held_kind(program in own, program in keys, program in ended, crossing=facts.crossing)
    named = preference in (combinations.SUBSCRIPTION, combinations.API_KEY)
    return _of(program, preference if named else held or combinations.SUBSCRIPTION)


def for_child(connection: Connection, asked: Asked, pinned: Combination) -> Combination | None:
    """The own combination of a subagent of a task pinned to `pinned` whose program the hub chose (module docstring):
    None when it runs the task's program - that one won, nothing of the other one is free now, or the task runs on DFX
    access, which only the first program has. Its `needs` names the device feature its access asks for besides the
    program's runtime (`Choice.needs`), its `devices` those the access that won can be used on."""
    if not pinned.by_hub or pinned.kind == combinations.PLATFORM:
        return None
    asked = replace(asked, kind=pinned.kind)
    # a task of the first program needs no look at it: that program without a rival is the one the child runs anyway
    alone = pinned.program == DEFAULT
    kind, choice = _chosen(connection, asked, _ahead(connection, asked), pinned.kind, alone=alone)
    if choice.program == pinned.program or not choice.free:
        return None
    return replace(_of(choice.program, kind), needs=choice.needs, devices=choice.devices)


def again(connection: Connection, asked: Asked, program: str, among: Collection[str]) -> frozenset[str]:
    """The devices of `among` that can use the access which wins now for the next attempt of a subagent the hub chose
    `program` for: the choice of its first placement (`for_child`) among that program's accesses of the kind
    `asked.kind`, as those devices open them, online or not. While none of them is free, the devices of the one that is
    first to be: the attempt waits for it there. Empty while none of the devices opens an access."""
    asked = replace(asked, only=program)
    ahead = _ahead(connection, asked, among=lambda device: device.id in among)
    held = API_KEYS[program] in ahead.facts.records
    if not ahead.devices or (asked.kind == combinations.API_KEY and not held):
        return frozenset()
    _access_kind, choice = _chosen(connection, asked, ahead, asked.kind or ahead.facts.preference, alone=False)
    return choice.devices


def on_program(connection: Connection, asked: Asked, program: str, kind: str) -> Combination | None:
    """The own combination of a Review 1 on the implementer's `program` with the access kind `kind` of its task
    (`agent_hub.agents.implementer`): the access that wins among those of that program alone, with what a device needs
    to run it, also while it is not free or its devices are offline - the reviewer waits for it. None while no device of
    the workgroup opens one."""
    asked = replace(asked, only=program, kind=kind)
    ahead = _ahead(connection, asked, among=lambda _device: True)
    if kind == combinations.API_KEY and API_KEYS[program] not in ahead.facts.records:
        return None
    _access_kind, choice = _chosen(connection, asked, ahead, kind, alone=False)
    if choice.program != program or not choice.devices:
        return None
    return replace(_of(program, kind), needs=choice.needs, devices=choice.devices)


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
    """The logins of the second program the organization holds and whose use names it (`shared.org_held`)."""
    devices: list[Device]
    further: list[Access]
    """The records the creator uses for the own sessions besides the marked ones (`shared.own_used`)."""

    def taken(self) -> list[Access]:
        """Those of `further` a session could be ordered on some of the devices; all of them while the workgroup has no
        device (module docstring)."""
        on = self.devices
        return [item for item in self.further if not on or any(item.runs_on(device) for device in on)]


def _with_mine(facts: Facts, verified: Iterable[Access]) -> Facts:
    """`facts` with the own ones among the `verified` records (`Facts.mine`)."""
    return replace(facts, mine=tuple(item for item in verified if item.own))


def _logins(asked: Asked) -> list[str]:
    """The kinds of `LOGINS` that take part (`Asked.only`)."""
    return [kind for kind in LOGINS if asked.only in (None, subscription_kinds.BY_KIND[kind].program)]


def _ahead(connection: Connection, asked: Asked, *, among: Callable[[Device], bool] | None = None) -> Ahead:
    """The reads no other one decides, sent together (ADR-1191), so the request waits once for them: in a
    pipeline of their own, or in the one the caller's registration opened. `among`: the devices that count, online or
    not (`again`); None: the ones a new session could start on now (`_devices`)."""
    values = {
        "wg": asked.wg,
        "features": [*combinations.RUNTIME_FEATURES.values(), PROGRAM_SESSIONS, *OPENS],
        "after": load.online_after(asked.now, binding.online_window()),
    }
    with nullcontext() if connection.pgconn.pipeline_status else connection.pipeline():
        facts = connection.execute(FACTS, _asking(asked))
        logins = {kind: connection.execute(shared.ORG_HELD, (asked.org, kind)) for kind in _logins(asked)}
        devices = connection.execute(DEVICES, values)
        used = connection.execute(shared.OWN_USED, ([asked.user], list(SUBSCRIPTIONS.values())))
    held = [
        _login(UUID(str(record)), asked.org, kind, bool(primary))
        for kind, rows in logins.items()
        for record, primary in rows.fetchall()
    ]
    known, on = _facts(facts), _devices(devices.fetchall(), window=asked.window, among=among)
    mine = [
        Access(subscription_kinds.BY_KIND[kind].program, str(record), owner, record, None, needs=OWN_RECORDS, own=True)
        for record, owner, kind in used.fetchall()
    ]
    if asked.only is not None:
        mine = [item for item in mine if item.program == asked.only]
        kinds = (SUBSCRIPTIONS[asked.only], API_KEYS[asked.only])
        known = replace(known, records={kind: record for kind, record in known.records.items() if kind in kinds})
    return Ahead(known, held, on, mine)


def _asking(asked: Asked) -> dict[str, Any]:
    """The values of `FACTS`."""
    return {"user": asked.user, "org": asked.org, "kinds": [*SUBSCRIPTIONS.values(), *API_KEYS.values()]}


def _facts(found: psycopg.Cursor[Any]) -> Facts:
    row = found.fetchone()
    assert row is not None  # the one row of `(SELECT 1) one`
    held = {kind: str(record) for kind, (record, login) in row[3].items() if login}
    ended = {program: UUID(row[3][kind][0]) for program, kind in SUBSCRIPTIONS.items() if kind in row[3].keys() - held}
    return Facts(str(row[0]), bool(row[1]), row[2], held, bool(row[4]), ended)


def _first_kind(connection: Connection, asked: Asked, facts: Facts, preference: str) -> str:
    """The access kind of the first program alone (`_kind`). An own access of the second program serves no task of the
    first one, but it bars DFX access without the crossing like one of the first program does, also a subscription its
    owner logged out of."""
    own, keys, ended = facts.subscribed(), facts.own(API_KEYS), facts.logged_out()
    held = _held_kind(DEFAULT in own, DEFAULT in keys, DEFAULT in ended, crossing=facts.crossing)
    barred = bool(own or keys or ended) and not facts.crossing
    return _kind(connection, asked, preference, own=held, logins=False, dfx=facts.dfx_key and not barred)


def _held_kind(own: object, keys: object, ended: object, *, crossing: bool, hosted: bool = False) -> str | None:
    """The access kind of the owner's own accesses: `own` subscriptions first, then API keys; None without any. A
    subscription they logged out of (`ended`) keeps the kind as every own one that needs a login: the task waits for a
    login and never takes the paid API key in its place, nor DFX access, unless the owner allows that `crossing`. A
    `hosted` orchestrator takes the API key in its place, which needs no consent (`Asked.hosted`)."""
    if own or (ended and (not hosted if keys else not crossing)):
        return combinations.SUBSCRIPTION
    return combinations.API_KEY if keys else None


def _own_kind(facts: Facts, seen: Seen, asked: Asked) -> str | None:
    """The access kind the creator's own accesses set for `auto` (module docstring): of those a device opens, else -
    while the crossing is not allowed - of those they hold; None when the task may go on to the organization's."""
    keys, crossing = facts.own(API_KEYS), facts.crossing
    beside = [item.login for item in facts.mine if not seen.devices or seen.on(item)]
    own = bool(seen.opening(facts.own(SUBSCRIPTIONS), asked.user)) or True in beside
    ended = bool(seen.opening(facts.ended, asked.user)) or False in beside
    opened = _held_kind(own, seen.opening(keys, asked.user), ended, crossing=crossing, hosted=asked.hosted)
    if opened is not None or crossing:
        return opened
    return _held_kind(facts.subscribed(), keys, facts.logged_out(), crossing=crossing, hosted=asked.hosted)


def bars_api_key(connection: Connection, asked: Asked) -> bool:
    """Whether an own subscription the creator logged out of keeps a task of `auto` from an own API key: the choice
    would take the kind of that subscription (`_own_kind`)."""
    ahead = _ahead(connection, asked)
    facts = _with_mine(ahead.facts, _verified(connection, asked, ahead.taken(), ahead.devices))
    if not facts.logged_out():
        return False
    opened = owners_by_device(connection, [device.id for device in ahead.devices], {asked.user})
    return _own_kind(facts, Seen(ahead.devices, opened, str(asked.org)), asked) != combinations.API_KEY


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
    login of the second program, also one its owner logged out of, `dfx` a live DFX key of the organization the creator
    may use, `last` the kind of what the creator holds when nothing of the organization serves (a subscription without
    any)."""
    if preference != "auto":
        return preference
    if own is not None:
        return own
    rest = combinations.PLATFORM if dfx else last or combinations.SUBSCRIPTION
    if logins or rest == combinations.SUBSCRIPTION:
        return combinations.SUBSCRIPTION
    pooled = defaults._pooled(connection, asked.org, asked.user, asked.root_key, admin_on=asked.admin_on, wg=asked.wg)
    return combinations.SUBSCRIPTION if pooled else rest


def _chosen(
    connection: Connection, asked: Asked, ahead: Ahead, preference: str, *, alone: bool = True
) -> tuple[str, Choice]:
    """The access kind and the program chosen among both (module docstring). `alone`: with no access of the second
    program left the first one is the answer without a look at what is free there; False for a subagent of a task of the
    second program, which leaves its task's program only for one that has something free (`for_child`)."""
    first, facts = Choice(DEFAULT, True, ended=asked.ended), ahead.facts
    if preference == combinations.PLATFORM:
        return preference, first
    own, keys = facts.own(SUBSCRIPTIONS), facts.own(API_KEYS)
    logins: list[Access] = []
    admin: dict[str, tuple[str, ...]] = {}
    if preference != combinations.API_KEY:
        ids = [device.id for device in ahead.devices]
        admin = shared.admin_orgs_by_device(connection, asked.org, asked.user, ids, on=asked.admin_on)
        orgs = _orgs(admin)
        held = [*ahead.logins, *_admin_logins(connection, asked, orgs)]
        lent = _lent(connection, asked, [str(asked.org), *orgs], ahead.devices)
        verified = _verified(connection, asked, [*ahead.taken(), *held, *lent], ahead.devices)
        facts, logins = _with_mine(facts, verified), [item for item in verified if not item.own]
    if alone and not (logins or keys or facts.subscribed()):
        return _first_kind(connection, asked, facts, preference), first
    devices = ahead.devices
    owners = {asked.user, *(item.owner for item in logins)}
    opened_by = owners_by_device(connection, [device.id for device in devices], owners)
    seen = Seen(devices, opened_by, str(asked.org), admin)
    logins = [item for item in logins if seen.on(item)]
    mine = _own_kind(facts, seen, asked)
    last = _held_kind(facts.subscribed(), keys, facts.logged_out(), crossing=facts.crossing, hosted=asked.hosted)
    kind = _kind(connection, asked, preference, own=mine, logins=bool(logins), dfx=facts.dfx_key, last=last)
    # one its owner logged out of has kept the kind and takes no further part
    first = replace(first, ended=first.ended or not all(item.login for item in logins))
    logins = [item for item in logins if item.login]
    if kind == combinations.API_KEY:
        opened = seen.opening(keys, asked.user)
        program = _api_key(connection, asked, opened or keys)
        key = limits.own_api_key(asked.user, KEY_FAMILY[program]) if program in keys else None
        return kind, Choice(program, bool(opened), key=key, devices=seen.running(program, asked.user))
    if kind == combinations.PLATFORM or (alone and not logins and facts.subscribed() <= {DEFAULT}):
        return kind, first
    return kind, replace(_subscription(connection, asked, facts, own, Shared(logins, seen)), ended=first.ended)


def _orgs(admin: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Every organization an admin's private one is served for on some device, sorted."""
    return sorted({org for orgs in admin.values() for org in orgs})


def _api_key(connection: Connection, asked: Asked, keys: Mapping[str, UUID]) -> str:
    """The program of the own API key a task takes: of two the one with fewer live sessions and waiting choices, on a
    tie the one with the smaller ID (module docstring); without any the first program."""
    if len(keys) < len(API_KEYS):
        return next(iter(keys), DEFAULT)
    _in_turn(connection, asked)
    names = {program: limits.own_api_key(asked.user, KEY_FAMILY[program]) for program in keys}
    live = _own_live(connection, asked.user)
    pending = _pending(connection, list(names.values()))

    def order(program: str) -> tuple[int, str]:
        return live.get(names[program], 0) + pending.get(names[program], 0), str(keys[program])

    return min(keys, key=order)


def _in_turn(connection: Connection, asked: Asked) -> None:
    """The choice of a task that starts now waits for those before it and sees their tasks (`CHOICE_LOCK`)."""
    if asked.starts:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (CHOICE_LOCK,))


def _pending(connection: Connection, keys: Sequence[str]) -> dict[str, int]:
    """How many tasks wait for their first placement whose program the hub chose for each of the accesses `keys`
    (module docstring). Read after every read of the placements (`access.placements`, `access.counted`,
    `access.own_placed`, `_own_live`): a task placed between the two is in neither, never in both."""
    return {row[0]: int(row[1]) for row in connection.execute(PENDING, (list(keys),)).fetchall()}


def _models(connection: Connection, asked: Asked, facts: Facts) -> dict[str, str | None]:
    """The model a session of the task would run on a subscription of each program (module docstring), as
    `access.Reader.model` finds it; None: the default of a first-program subscription, which no refusal names."""
    known = settings.access()
    catalog, role = None if known is None else known.catalog, None
    if asked.handling is not None and known is not None and known.features.enabled(TASK_HANDLING):
        # a captured task is handled by one session once it starts (`handling.task.on_first_start`)
        handling = handling_settings.SESSION if asked.handling == handling_settings.TODO else asked.handling
        role = handling_settings.role_model(connection, asked.org, handling)
    found: dict[str, str | None] = {}
    for program in SUBSCRIPTIONS:
        combination = _of(program, combinations.SUBSCRIPTION)
        if combination.further:
            # the model the hub sends to the device (`access.PROGRAM_MODELS`): always a named one, never the default of
            # the creator; a model the subscription's provider refuses is passed over as `access.facts_of` passes it
            found[program] = programs.session_model(
                combination.family, *asked.models.get(program, (role,)), kind=combination.kind
            )
            continue
        named = (
            handling_settings.fits(catalog, combination, model)
            for model in asked.models.get(program, (role, facts.model))
        )
        found[program] = next((model for model in named if model is not None), None)
    return found


def _own_live(connection: Connection, user: UUID) -> dict[str, int]:
    return {row[0]: int(row[1]) for row in connection.execute(OWN_LIVE, {"user": user}).fetchall()}


def _admin_logins(connection: Connection, asked: Asked, admin: list[str]) -> list[Access]:
    """The logins of the second program held by the organizations `admin` an admin's private organization is served for
    (their records within the volume bound of ADR-1907 section 7a), without their readings."""
    if not admin:
        return []
    found: list[Access] = []
    for kind in _logins(asked):
        held = shared.admin_records(connection, asked.org, admin, kind)
        more = shared.admin_further(connection, asked.org, admin, kind)
        found += [_login(record, UUID(org), kind, True) for org, record in held.items()]
        found += [_login(record, UUID(org), kind, False) for org, records in more.items() for record in records]
    return found


def _opening(devices: Iterable[Device]) -> frozenset[str]:
    """Those of `OPENS` some device of `devices` announced."""
    return frozenset(feature for device in devices for feature in device.opens)


def _lent(connection: Connection, asked: Asked, served: Sequence[str], devices: Sequence[Device]) -> list[Access]:
    """The logins of the second program persons released for the organizations `served`, by name or through the
    operator's pool (`shared.lent`), without their readings; no statement while no device opens one."""
    if PROGRAM_PERSONAL not in _opening(devices):
        return []
    platform = platform_state(connection, asked.root_key)
    return [
        _released(item)
        for kind in _logins(asked)
        for item in shared.lent(connection, served, platform, kind, private=asked.org)
    ]


def _released(item: shared.Release, reading: Mapping[str, Any] | None = None) -> Access:
    """A subscription of either program the one rule releases for the organization, with its `reading`."""
    program = subscription_kinds.BY_KIND[item.kind].program
    named, pooled = frozenset(item.named), frozenset(item.pooled)
    return Access(program, str(item.id), item.owner, item.id, reading, needs=item.needs(), named=named, pooled=pooled)


def _where(
    connection: Connection,
    verified: Callable[[PlatformState | None], list[Access]],
    devices: Sequence[Device],
    platform: PlatformState | None,
) -> list[Access]:
    """The subscriptions `verified` finds for the kinds of `devices` (`verdict.where`), each with where it verifies and
    whether it holds a login (`records.with_login`); without a device as for one that is no platform device."""
    kinds = {device.platform for device in devices} or {False}
    found = verdict.where(lambda state: {(item.own, item.key): item for item in verified(state)}, platform, kinds)
    held = records.with_login(connection, [item.record for item, _on in found.values()])
    return [replace(item, where=on, login=item.record in held) for item, on in found.values()]


def _verified(connection: Connection, asked: Asked, logins: list[Access], devices: Sequence[Device]) -> list[Access]:
    """Those of `logins` - logins of the second program and records of the own sessions - whose record the hub's one
    verdict verifies (`verdict.of_records`) for a kind of `devices` (`_where`), asked for all at once: the access
    decision places no session on another one, as `_organization` counts no other released subscription. Without one no
    statement runs."""
    if not logins:
        return []

    def verified(state: PlatformState | None) -> list[Access]:
        given = [item for item in logins if item.own or item.named or state is not None]
        asks = [(item.record, item.owner) for item in given]
        judged = verdict.of_records(connection, asks, state, kinds=list(SUBSCRIPTIONS.values()))
        return [item for item in given if judged[item.record] == VERIFIED]

    return _where(connection, verified, devices, platform_state(connection, asked.root_key))


def _login(record: UUID, org: UUID, kind: str, primary: bool) -> Access:
    entry = subscription_kinds.BY_KIND[kind]
    marks = (limits.own_key(org, entry.family),) if primary else ()
    needs = None if primary else PROGRAM_RECORDS
    return Access(entry.program, str(record), org, record, None, marks, needs, named=frozenset({str(org)}))


def _runs(features: Sequence[str], *, window: bool) -> frozenset[str]:
    """The programs a device with `features` runs a session of, or with `window` a window of the agent tool."""
    announced = features if not window or PROGRAM_SESSIONS in features else ()
    needed = {program: combinations.RUNTIME_FEATURES.get(program) for program in FAMILY}
    return frozenset(program for program, feature in needed.items() if feature is None or feature in announced)


def _opened(features: Sequence[str], *, own: bool) -> frozenset[str]:
    """`Device.opens` of a device with `features`; `own`: it takes the records of the own sessions."""
    return frozenset(OPENS).intersection(features) | (frozenset({OWN_RECORDS}) if own else frozenset())


def _devices(
    rows: Iterable[Sequence[Any]], *, window: bool, among: Callable[[Device], bool] | None = None
) -> list[Device]:
    """The devices of `DEVICES` a session could run on: the online ones that take new sessions, or all of them while
    there is none - the task waits then for whichever comes back first. `among`: those it takes instead (`again`)."""
    found = [
        Device(row[0], _runs(row[1], window=window), _opened(row[1], own=bool(row[4])), bool(row[2]), bool(row[3]))
        for row in rows
    ]
    if among is not None:
        return [device for device in found if among(device)]
    return [device for device in found if device.online] or found


@dataclass(frozen=True)
class Shared:
    """What the organization's subscriptions are read by."""

    logins: Sequence[Access]
    """The verified logins of the second program some device opens, none its owner logged out of."""
    seen: Seen


def _subscription(connection: Connection, asked: Asked, facts: Facts, own: Mapping[str, UUID], given: Shared) -> Choice:
    """The program of the subscription a task takes (module docstring): the own ones are judged first, and the
    organization's are read only when the crossing rules let them serve the owner - while an own one bars them, on the
    devices alone where every own one gives way (`_given_up`) and only once no own one is free, as the reviewer's
    request (`review_child._access`) and the placement (`reach.Subscriptions.given_up`) judge them."""
    _in_turn(connection, asked)
    models = _models(connection, asked, facts)
    held = _own(connection, asked, own, [item for item in facts.mine if item.login], given.seen)
    # the key the limits of an own candidate are kept under; an organization's record keeps them under its ID, its name
    keys = {str(item.record): item.key for item in held}
    drafts = _judged(connection, asked, held, given.seen, models)
    mine = _ranked(connection, asked, drafts, models)
    # an own subscription that is refused or needs a login is none the owner has (`access.walk`)
    rules = access.Settings(own_to_dfx=facts.crossing)
    barred = access.barred(rules, own=any(found.item.reason != REFUSED for found in mine), pool_used_up=False)
    theirs: list[Judged] = []
    best = _best(mine)
    if access.OPERATOR not in barred:
        theirs = _organization(connection, asked, given, models)
    elif best is None and (free := _given_up(held, mine)):
        there = replace(given.seen, devices=[device for device in given.seen.devices if device.id in free])
        logins = [item for item in given.logins if there.on(item)]
        theirs = _organization(connection, asked, Shared(logins, there), models)
    other = _best(theirs)
    keeps = best is not None and (other is None or not access.outranks(other.item, best.item))
    won = best if keeps else other
    if won is not None:
        needs = {str(item.record): item.needs for item in (held if keeps else given.logins)}.get(won.item.key)
        return Choice(won.program, True, needs, keys.get(won.item.key, won.item.key), won.devices)
    # nothing is free: the one released first, an unknown release last, a tie by the order of `access.order_key`; then
    # an own one that cannot serve now - never a program the creator holds nothing for
    never = datetime.max.replace(tzinfo=asked.now.tzinfo)
    waiting = [
        (item.reason not in WAITS, item.until or never, item.placements, item.key, program, sorted(on))
        for program, item, on in (*mine, *theirs)
        if item.reason in WAITS or item.source == access.OWN
    ]
    if not waiting:
        return Choice(DEFAULT, False)
    *_order, name, program, on = min(waiting)
    return Choice(program, False, key=keys.get(name, name), devices=frozenset(on))


def _given_up(held: Iterable[Access], judged: Iterable[Judged]) -> frozenset[str]:
    """The devices on which every own subscription that bars the organization's (`judged`: not refused, no login needed)
    gives way to another record of its account or is no own access (`Access.yields`); a candidate is known by its
    record's ID (`Draft.name`)."""
    barring = {found.item.key for found in judged if found.item.reason != REFUSED}
    yields = [item.yields for item in held if str(item.record) in barring]
    return frozenset.intersection(*yields) if yields else frozenset()


def _best(judged: Iterable[Judged]) -> Judged | None:
    """The free candidate the access decision's order puts first (`access.choose`)."""
    of = {found.item.key: found for found in judged}
    chosen = access.choose(found.item for found in of.values())
    return None if chosen is None else of[chosen.key]


def _own(
    connection: Connection, asked: Asked, own: Mapping[str, UUID], mine: Sequence[Access], seen: Seen
) -> list[Access]:
    """The creator's own subscriptions with their readings: the marked ones `own` and the others `mine`, whose limits
    are kept under their IDs. A marked one whose account is a subscription of an organization of theirs gives way on
    the devices that open that one, of either program, as in the walk of the access decision (`opening.yields_on`); it
    is left out only when no other device runs it."""
    held = []
    for program, record in own.items():
        family = KEY_FAMILY[program]
        runs = [device.id for device in seen.devices if program in device.programs]
        yields = opening.yields_on(
            connection,
            asked.user,
            family,
            runs,
            lambda: platform_state(connection, asked.root_key),
            org=asked.org,
            private=asked.admin_on,
        )
        item = Access(program, limits.own_key(asked.user, family), asked.user, record, None, own=True, yields=yields)
        if not yields or seen.on(item):
            held.append(item)
    untaken = {device.id for device in seen.devices if OWN_RECORDS not in device.opens}
    for item in mine:
        unverified = {device.id for device in seen.devices if not item.where.on(device.platform)}
        held.append(replace(item, yields=frozenset(untaken | unverified)))
    asks = [(item.record, asked.user, SUBSCRIPTIONS[item.program], item.needs is None) for item in held]
    readings = readings_for(connection, asks)
    return [replace(item, reading=readings.get(item.record)) for item in held]


def _organization(
    connection: Connection, asked: Asked, given: Shared, models: Mapping[str, str | None]
) -> list[Judged]:
    """The organization's subscriptions of both programs, judged: the released ones and the logins. What the operator's
    pool alone releases takes no part without a platform device, as it is read with the platform state alone."""
    platform = platform_state(connection, asked.root_key)
    logins, devices = given.logins, given.seen.devices
    known = settings.access()
    key = None if known is None else known.verdict_key
    admin = [UUID(org) for org in _orgs(given.seen.admin)]

    def verified(state: PlatformState | None) -> list[Access]:
        if admin:
            prepared = candidate_rows.admin_read(connection, asked.org, state, asked.now, key, admin=admin, store=False)
        else:
            prepared = candidate_rows.read(connection, asked.org, state, asked.now, key, needs=False, store=False)
        return [
            _released(release, prepared.readings.get(release.id))
            for release, judged in zip(prepared.releases, prepared.verdicts, strict=True)
            if judged == VERIFIED and asked.only in (None, subscription_kinds.BY_KIND[release.kind].program)
        ]

    released = [item for item in _where(connection, verified, devices, platform) if item.login]
    readings = readings_of(connection, [item.record for item in logins])
    items = [*released, *(replace(item, reading=readings.get(item.record)) for item in logins)]
    opened = owners_by_device(connection, [device.id for device in devices], {item.owner for item in items})
    drafts = _judged(connection, asked, items, replace(given.seen, opened=opened), models)
    return _ranked(connection, asked, drafts, models)


def _judged(
    connection: Connection,
    asked: Asked,
    items: Sequence[Access],
    seen: Seen,
    models: Mapping[str, str | None],
) -> list[Draft]:
    """Each subscription as the access decision judges it (`access.candidates`): refused by its provider or in need of a
    login, not to be opened by any device, used up by a limit or its newest reading, refusing the model of `models` its
    session would run, or deferred - else free."""
    if not items:
        return []
    held = limits.active(connection, [key for item in items for key in (item.key, *item.marks)], asked.now)
    stale = access.needing_login(connection, [item.record for item in items])
    found = []
    for item in items:
        marks = [limit for key in (item.key, *item.marks) for limit in held.get(key, [])]
        # a device whose runner refused it could not start a session on it
        on = {device for device in seen.on(item) if limits.refused_by(marks, {device}, asked.now) is None}
        # without any device nobody can say who opens an own one: only its limits and its reading judge it
        usable = bool(on) or (item.own and not seen.devices)
        reason, until = _state(connection, asked, item, marks, usable=usable, model=models[item.program])
        if str(item.record) in stale:  # as dead as a refused one, asked before the device too (`_state`)
            reason, until = REFUSED, None
        source = access.OWN if item.own else access.SHARED
        windows, read_at = _measured(item.reading)
        able = frozenset(str(device) for device in on)
        found.append(Draft(item.program, item.key, str(item.record), source, reason, until, windows, read_at, able))
    return found


def _ranked(
    connection: Connection, asked: Asked, drafts: Sequence[Draft], models: Mapping[str, str | None]
) -> list[Judged]:
    """The candidates of the choice with their programs (`access._ranked_steps`): a free one on probation waits for the
    next try, every other free one has its selection figure for the model of `models`, whether it is close to its limit,
    and its placements with the choices that wait for one (`_pending`), which count like those no reading shows yet."""
    if not drafts:
        return []
    now, keys = asked.now, [draft.key for draft in drafts]
    fable = {program for program, model in models.items() if model and quotas.model_family(model) == quotas.FABLE}
    unproven = limits.probation(connection, keys, now)
    live = access.placements(connection, NOBODY, keys, unproven)
    # the order of a marked record names no key (`access.OWN_PLACED`), every other one names its record's ID
    marked = {
        draft.key: None if access.product(draft.windows, now, fable=draft.program in fable) is None else draft.read_at
        for draft in drafts
        if draft.key != draft.name
    }
    mine = access.own_placed(connection, NOBODY, asked.user, marked)
    # for each draft both times its placements may count from: which one is known only after the waiting tasks are read
    wanted = [(draft.key, at) for draft in drafts for at in (None, draft.read_at)]
    counts = access.counted(connection, NOBODY, live, wanted)
    pending = _pending(connection, keys)
    judged = []
    for draft in drafts:
        reason, until, tried = draft.reason, draft.until, live[draft.key].tried
        if draft.key in unproven and draft.key in pending:
            tried = now  # a choice that waits for it is its next try
        if reason is None and tried is not None and tried + limits.PROBATION_SPACING > now:
            reason, until = limits.DEFERRED, tried + limits.PROBATION_SPACING
        # a reading without a week of Fable has the same figure either way
        free = access.product(None if reason is not None else draft.windows, now, fable=draft.program in fable)
        judged.append((draft, reason, until, free, None if free is None else draft.read_at))
    return [
        Judged(
            draft.program,
            access.Candidate(
                draft.name,
                draft.source,
                reason,
                free,
                at,
                (counts[(draft.key, at)] if draft.key == draft.name else mine[draft.key]) + pending.get(draft.key, 0),
                until,
                reason is None and access.close_to_limit(draft.windows, now, fable=draft.program in fable),
            ),
            draft.devices,
        )
        for draft, reason, until, free, at in judged
    ]


def _state(
    connection: Connection,
    asked: Asked,
    item: Access,
    marks: Sequence[limits.Limit],
    *,
    usable: bool,
    model: str | None,
) -> tuple[str | None, datetime | None]:
    """Why the subscription is no candidate now and when it is one again (None: unknown), by the limits `marks`, its
    newest reading and its refusals of `model`; `(None, None)` while it is free. `usable`: some device could start a
    session on it."""
    now = asked.now
    # a dead record is no access on whatever device: asked before the device is, as `access.own_step` does (ADR-818), so
    # it bars nothing where no device opens it either
    if any(limit.kind == limits.BLOCKED for limit in marks):
        return REFUSED, None
    # no device opens it, or every one that does had its runner refuse it: such an own one bars the crossing
    if not usable:
        return UNUSABLE, None
    windows = [] if item.reading is None else list(item.reading["windows"])
    refused = limits.refusals_in({item.key: list(marks)}, model=model).get(item.key)
    week = None if model is None else quotas.model_family(model)
    if item.own and item.needs is None:  # the marked one; another one is judged like the organization's, by its ID
        # by the rule of the access decision (`access.own_step`), with what a measuring device reported besides
        week = week if asked.required == item.program else None
        family = KEY_FAMILY[item.program]
        release = quotas.own_release(
            connection, asked.user, windows, now, family=week, blocked=False, held=marks, program=family
        )
    else:
        ends = [limit.until for limit in marks if limit.kind == limits.EXHAUSTED]
        release = quotas.subscription_state(windows, now, limited=bool(ends), until=_last(ends), family=week)
    # used up first, by its own release alone: a refusal of the model neither moves that nor makes an unknown one known
    if release is not None:
        return limits.EXHAUSTED, release if release > now else None
    if refused is not None:
        return limits.REFUSES_MODEL, refused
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
