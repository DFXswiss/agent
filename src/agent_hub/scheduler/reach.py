"""Whether a device can open a subscription a new session may run on (task 01a29cae, the incident of 2026-12-22).

From 01:23 to about 07:45 UTC on 2026-12-22 the hub placed every new session of the DFX workgroup on one device whose
runner refused every subscription record of the organization (`wrap_unauthorized`). It was the emptiest device, so
the order of ADR-1452 chose it again and again, and every session there failed at once without a model access
(`model_access_unavailable`, `combination_unavailable`): the access decision (`agent_hub.models.access`) is made after
the placement, on the device the placement chose, and nothing brought its answer back into the placement.

The placement now asks the same facts the access decision reads, per candidate device, before it chooses
(`agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`):

- **Whether the session may run on a subscription** (`Walk.reaches`): its access preference walks one - `auto` or
  `subscription`, also as the access kind of the pinned combination of the session or its task, of the first and of the
  second agent program alike (`agent_hub.models.access`). A session on an API key or DFX access
  needs none, and neither does one of a relayed family, which reaches no record a runner opens. A session with a
  combination of its own (`hub.session_combination`, a review subagent of ADR-1882) is judged by that one, not by its
  task's, as the decision judges it (`agent_hub.models.access.SESSION`).
- **What it may run on** (`subscriptions`): the records organizations release for it and the owner's own subscriptions
  of the walk's family - those that serve the owner's own sessions (`agent_hub.subscriptions.ownuse`); a runner that
  does not announce `model.own_records` opens the first of the rule alone. One path serves both agent programs; what
  differs is data, the records of the family (`_records`): for the first program the subscriptions the one rule
  releases for the organization (`agent_hub.subscriptions.shared.released_in`, named by the organization), for the
  second program the organization's own records of the pinned kind - the first of the rule on every device, each other
  one only on a device whose runner opens such records by their ID (`model.program_records`, ADR-1882), as the access
  decision there. The crossing rules of the decision hold (`agent_hub.models.access.walk`): while an own subscription
  may serve, the organization's and the operator's count only where the owner's setting `fallback_own_to_dfx` or the
  task's consent lets the session cross (`_judged`), so a device that opens only those lacks one. An own subscription
  its provider refused, or one that needs a login, serves no session and bars nothing; one that is used up bars, as the
  session waits for it. The order in which the decision takes them plays no part otherwise. For `auto` the owner's own
  API key counts as well (the `anthropic_api_key` record; `auto` exists only without a pin of the second program): the
  walk of `auto` takes the own API key before the organization's subscriptions, so a device that opens it serves the
  session whatever it opens of the rest.
- **Which device opens one** (`lacking`): the device holds the key of the record's owner - the rule the access
  decision applies (`agent_hub.credentials.eligibility.eligible_owners`: a user's `CK` by the eligibility rule, an
  organization's credential key by a wrap of its current epoch) - and its runner has not refused it there. An own
  record (one of the owner's own subscriptions or the API key) counts as refused since the device's current connection
  and since the record was stored: an order of it refused for a reason of the device (`runner_refused` under the own key
  with a reason of `agent_hub.scheduler.health.DEVICE_REFUSALS`, no time ends it) or a fetch of it within
  `REJECTED_SECONDS` (`runner.inbound_rejected` with the target `<owner>:<kind>` or the record's ID; `_OWN_REFUSED`,
  Review 1 of #1992 at b07cbe5d). A released record counts as refused since the device's current connection
  (`hub.device_presence.connected_at`: an updated runner connects anew and is judged anew) and while its current version
  is the one refused: the device's runner refused an order of it for a reason of the device (`runner_refused` with that
  version as its `identity` and a reason of `DEVICE_REFUSALS`, `_ORDERED`; an expired token or a model the record does
  not serve fails on every device) - with no time that ends it, since a device taken out gets no order again and a
  refusal that expired would bring the next session back to it (Review 1 of #1992) -, or refused the record itself when
  it fetched it within `REJECTED_SECONDS` (`runner.inbound_rejected` with the source `credential`, `_REJECTED`; on
  2026-12-22 the device's runner refused every subscription of the organization with `wrap_unauthorized` thousands of
  times before any order, without any order). A runner may read the first of an organization's records under its owner
  and kind and names its refusal so (`<organization>:<kind>`, `agent_runner.credentials.cache.fetch`), so for such a
  record both targets count (`Subscriptions.fetched`). For a session of the first program a platform device that reports
  token files of the operator (`hub.operator_quota`) counts as one that opens a subscription: the access decision may
  serve it from them, and from the operator's pool, which this check does not judge. The token files are logins of the
  first program and serve no session of the second.

**An admin's private organization** (ADR-1907, #2397). The access decision of a session of an admin's private
organization takes the subscriptions of the organizations its owner is an admin of only on a device that acts in such an
organization with an assigned workgroup and announced `model.admin_private`
(`agent_hub.subscriptions.shared.ON_DEVICE`, read per device by `admin_served`). While the switch
`admin_private_accesses` of the configuration the hub bound is on (`agent_hub.scheduler.settings.access`, as the
decision reads it) and the workgroup's organization is private (`agent_hub.scheduler.load`, read with the workgroup's
organization in one statement), the placement asks the same one rule for every candidate at once
(`shared.admin_orgs_by_device`, `ON_DEVICE` in one statement; the volume bound counted once over the union of the
devices' sets, `shared.withheld_sets`, fail closed: a union above it leaves every device with the private
organization's own accesses). Each device then also opens the records of the organizations served there, for both agent
programs: the first program's releases (one `released_in` with `private` over all of them) or the second program's
records of those organizations (`shared.admin_records`), each read holding the volume bound again and failing closed to
the private organization's own records.

When the rule serves no organization on any candidate - an owner who is no admin, a lost admin role, no candidate that
acts in an admin organization - or the switch is off, the session is judged as one of any organization.

The served records are read once over the private organization and the union of the organizations served on any
candidate, which hold the volume bound over that union: when each device's set is under `shared.ADMIN_PRIVATE_LIMIT` but
the union is over it, the placement falls back to the private organization's own records (fail closed), while the
decision on a device whose own set is under the bound would serve them.

A device that opens none is not taken while another candidate that the scheduler could choose (online, with the keys,
at the minimum runner version, paid, running the task's model) opens one; when none does, every candidate stays as it
is. So a session may now wait for room on the devices that open a subscription where it would have been placed on one
that opens none - and failed there at its start. Other work - work VMs, test runs, CI checks - needs no subscription and
is never judged by it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.scheduler.health import DEVICE_REFUSALS

if TYPE_CHECKING:
    from agent_hub.agents.combinations import Combination

Connection = psycopg.Connection[Any]

AUTO = "auto"
SUBSCRIPTION = "subscription"
SUBSCRIPTION_KINDS = (AUTO, SUBSCRIPTION)
"""The access preferences whose walk reaches a subscription (`agent_hub.models.access.plan`)."""
OWN_SUBSCRIPTION = "claude_subscription"
OWN_API_KEY = "anthropic_api_key"
"""The credential kinds of the owner's own subscriptions and API key of the first program
(`agent_hub.models.access.CREDENTIAL`); the second program's are those of its combination
(`Combination.credential_kind`)."""

_PREFERENCE = (
    "SELECT COALESCE(u.model_access, 'auto'), COALESCE(sc.agent_program, c.agent_program),"
    " COALESCE(sc.provider_family, c.provider_family), COALESCE(sc.access_kind, c.access_kind) FROM hub.task t"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = %s::uuid"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id WHERE t.id = %s"
)
"""The owner's access preference and the combination in effect: the session's own one before its task's, as the access
decision reads them (`agent_hub.models.access.PINNED_JOIN`); four probes of primary keys."""
_OWNER_PREFERENCE = "SELECT COALESCE((SELECT model_access FROM hub.user_settings WHERE user_id = %s), 'auto')"
_OWN = (
    "SELECT x.owner_id::text, x.id::text, x.kind FROM (SELECT o.owner_id, o.credential_id AS id, o.kind, o.since"
    " FROM hub.subscription_own_use o WHERE o.owner_id = ANY(%(owners)s::uuid[]) AND o.kind = %(kind)s"
    " UNION ALL SELECT c.owner_id, c.id, c.kind, NULL FROM hub.credential c"
    " WHERE c.owner_id = ANY(%(owners)s::uuid[]) AND c.kind = %(key)s AND c.is_primary) x ORDER BY x.since, x.id"
)
"""The subscriptions of one kind that serve the own sessions of their owners, each owner's in the order of the rule
(`agent_hub.subscriptions.ownuse`), and with `key` the API key record: probes of the indexes
`subscription_own_use_owner` and `credential_owner_primary`."""
_CROSSING = (
    "SELECT COALESCE(u.fallback_own_to_dfx, false) OR COALESCE(t.model_consent, false)"
    " OR COALESCE(t.agent_profile->>'name' = %(orchestrator)s, false) OR COALESCE(a.crossed, false)"
    " FROM (SELECT %(owner)s::uuid AS owner, %(task)s::uuid AS task, %(session)s::uuid AS session) x"
    " LEFT JOIN hub.user_settings u ON u.user_id = x.owner LEFT JOIN hub.task t ON t.id = x.task"
    " LEFT JOIN hub.session_access a ON a.session_id = x.session"
)
"""Whether a session of the owner may run on an organization's subscription beside an own one that may serve, as the
access decision lets it: by the owner's setting or the task's consent (`agent_hub.models.access.Settings.crossing`), as
a hosted orchestrator, which runs on an organization's subscriptions alone (`agent_hub.models.access.pool_org`), or as
a session that keeps such a subscription (`hub.session_access.crossed`). Before the task or the session is stored its
part is no: three probes of primary keys."""
_ORDERED = (
    "SELECT DISTINCT l.device_id::text, l.access_key FROM hub.access_limit l"
    " JOIN hub.credential c ON c.id::text = l.access_key"
    " JOIN hub.device_presence p ON p.device_id = l.device_id"
    " WHERE l.kind = 'runner_refused' AND l.access_key = ANY(%(records)s) AND l.device_id = ANY(%(devices)s::uuid[])"
    " AND l.reason = ANY(%(refusals)s) AND l.identity = c.version::text AND l.at >= c.updated_at"
    " AND l.at >= p.connected_at"
)
"""`(device, record)` for every released record whose current version the device's runner refused in an order since
the device's current connection, for a reason of the device (`agent_hub.scheduler.health.DEVICE_REFUSALS`; a refusal
any device would make - an expired token, a model the record does not serve - says nothing of the device, Review 2 of
#1992 at 65f84c2b; `agent_hub.models.limits.refuse` keeps the refused version as `identity` and the runner's reason as
`reason`); read through the index `access_limit_key` from the time the current version was stored (`updated_at`: an
order of that version comes after it), so a record's older refusals are not read."""
REJECTED_SECONDS = 900
"""How far back the refusal of a record a runner fetched counts (`_REJECTED`). The runner fetches a record it refuses
again and again without any order - the incident's device logged 8,538 refusals of five records in about twelve hours,
one per record every 25 s or so -, so a runner that still refuses it has said so within this time. The refusal of an
order, which a device taken out never gets again, holds without a time (`_ORDERED`)."""
_REJECTED = (
    "SELECT DISTINCT a.actor_id::text, r.record FROM hub.audit a"
    " JOIN unnest(%(targets)s::text[], %(records)s::text[]) r(target, record) ON r.target = a.target_id"
    " JOIN hub.credential c ON c.id = r.record::uuid"
    " JOIN hub.device_presence p ON p.device_id = a.actor_id"
    " WHERE a.actor_id = ANY(%(devices)s::uuid[]) AND a.org_id IS NULL AND a.at >= %(since)s"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = ANY(%(targets)s) AND a.at >= c.updated_at AND a.at >= p.connected_at"
)
"""`(device, record)` for every released record whose current version the device's runner refused when it fetched it
within `REJECTED_SECONDS` and since the device's current connection (the runner's `runner.inbound_rejected` with the
source `credential`, e.g. `wrap_unauthorized` of a record whose author its reader rule does not accept). `targets` and
`records` are parallel (`Subscriptions.targets`): a record fetched by its ID is refused under that ID
(`agent_runner.credentials.subscriptions.fetch`), the first of an organization's records of the second program also
under `<organization>:<kind>` (`agent_runner.credentials.cache.fetch`). A row of a device without an organization is
read through the index `audit_actor_at`."""
_OWN_REFUSED = (
    "SELECT DISTINCT l.device_id::text, o.key"
    " FROM unnest(%(keys)s::text[], %(records)s::uuid[]) o(key, record)"
    " JOIN hub.credential c ON c.id = o.record"
    " JOIN hub.access_limit l ON l.access_key = o.key AND l.kind = 'runner_refused'"
    " AND l.device_id = ANY(%(devices)s::uuid[]) AND l.reason = ANY(%(refusals)s) AND l.at >= c.updated_at"
    " JOIN hub.device_presence p ON p.device_id = l.device_id AND l.at >= p.connected_at"
    " UNION SELECT p.device_id::text, o.key FROM hub.device_presence p"
    " CROSS JOIN unnest(%(keys)s::text[], %(records)s::uuid[], %(targets)s::text[]) o(key, record, target)"
    " JOIN hub.credential c ON c.id = o.record"
    " CROSS JOIN LATERAL (SELECT 1 FROM hub.audit a"
    " WHERE a.actor_id = p.device_id AND a.org_id IS NULL AND a.at >= greatest(%(since)s, p.connected_at, c.updated_at)"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id IN (o.record::text, o.target) LIMIT 1) x"
    " WHERE p.device_id = ANY(%(devices)s::uuid[])"
)
"""`(device, key)` for every own access of the session's owner (`key` its limit key, `record` its record) whose current
record the device's runner refused since the record was stored and since the device's current connection: an order of it
(`runner_refused` for a reason of the device, as `_ORDERED`, kept under the own key without a version, so compared with
the record's `updated_at`; no time ends it, Review 1 of #1992 at b07cbe5d) or a fetch of it within `REJECTED_SECONDS`
(`runner.inbound_rejected` with the source `credential` and the record's ID or, for the record a fetch by owner means,
the `target` `<owner>:<kind>`, written by `agent_runner.credentials.cache.fetch`). Read through `access_limit_key`, and
through `audit_actor_at` per device and key from the latest of `since`, its connection and the record's version: a
`LATERAL` read with `LIMIT 1`, which stops at the first refusal and which the planner cannot turn into a join over every
refusal (a join of the refusals with the devices took 36 ms at the volume of `test_placement_routes_timing.py`, an
`EXISTS` 115 ms at the volume of `test_reach_timing.py` as a merge semi-join over a scan of the audit rows)."""
_FILES = (
    "SELECT q.device_id::text FROM hub.operator_quota q"
    " WHERE q.device_id = ANY(%s::uuid[]) AND jsonb_array_length(q.snapshot) > 0"
)
"""The devices that report token files of the operator (`hub.operator_quota`, a snapshot that is always an array; only
a platform device reports one)."""


@dataclass(frozen=True)
class Walk:
    """The access a new session walks (`walked`): `kind` the owner's access preference or the access kind of the
    task's pinned combination, `pinned` that combination while the pin is in effect (None without one)."""

    kind: str
    pinned: Combination | None = None

    @property
    def program(self) -> Combination | None:
        """The pinned combination of a further program's family, None for the first program (without a pin as well)."""
        return self.pinned if self.pinned is not None and self.pinned.further else None

    @property
    def own_kind(self) -> str:
        """The credential kind of the subscriptions of the walk's family that a person or an organization holds."""
        return OWN_SUBSCRIPTION if self.program is None else self.program.credential_kind

    def reaches(self) -> bool:
        """The walk reaches a subscription a runner opens (module docstring): of either agent program, never of a
        relayed family."""
        return self.kind in SUBSCRIPTION_KINDS and not (self.program is not None and self.program.relayed)


def walked(
    connection: Connection, task: UUID | str | None, owner: UUID | str, session: UUID | str | None = None
) -> Walk:
    """The access a session of `task` (or, before the task is stored, of `owner`) walks (`Walk`); `session`: the
    stored session that is placed, whose own combination holds before its task's (`_PREFERENCE`). The combination
    holds as the access decision holds it (`agent_hub.models.access.facts_of`: `pinning.effective` under the hub's
    switches - its access kind and family replace the owner's setting only while the pin is in effect). One statement,
    two for a task the hub does not know (yet)."""
    from agent_hub.agents import combinations, pinning  # noqa: PLC0415 - the agents area reaches the scheduler
    from agent_hub.features import OFF  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings module imports this area's core

    if task is not None:
        row = connection.execute(_PREFERENCE, (session, task)).fetchone()
        if row is not None:
            known = settings.access()
            pinned = pinning.effective(
                combinations.find(row[1], row[2], row[3]), OFF if known is None else known.features
            ).combination
            return Walk(str(row[0])) if pinned is None else Walk(pinned.kind, pinned)
    found = connection.execute(_OWNER_PREFERENCE, (owner,)).fetchone()
    return Walk("" if found is None else str(found[0]))


@dataclass(frozen=True)
class Own:
    """One own access of a session's owner (`Subscriptions.own`): `key` its limits are kept under
    (`agent_hub.models.limits`: a subscription's record ID, `own_api_key` for the API key), its `record`, and the
    `target` the refusal of its fetch names besides the record's ID (`_OWN_REFUSED`): `<owner>:<kind>` for the one
    record a fetch by owner means, else the record's ID. `first`: a runner that does not open the record an order names
    opens it (`agent_hub.device.features.OWN_RECORDS`)."""

    key: str
    record: str
    target: str
    first: bool = True


@dataclass(frozen=True)
class Subscriptions:
    """What a session of an organization's owner may run on (module docstring): the released records with their
    owners and the owner's own accesses."""

    released: tuple[tuple[str, str], ...]
    """`(record ID, owner ID)` of each record of an organization or released for one that the session may run on."""
    own: tuple[Own, ...] = ()
    """The session owner's own subscriptions of the walk's family in the order of the rule, then the own API key (only
    for a session that walks `auto`)."""
    owner: str | None = None
    """The session owner's ID when `own` names an access."""
    served: Mapping[str, frozenset[str]] | None = None
    """By device, the records of `released` the session may run on there, where the devices differ: by the
    organizations the one rule serves on a device for an admin's private organization
    (`agent_hub.subscriptions.shared.admin_orgs_by_device`), and by whether its runner opens the records of the second
    program by their ID. None when every released record counts on every device."""
    files: bool = True
    """The operator's token files serve the session (`_FILES`): they are logins of the first program, so False for a
    session of the second, and for one whose owner's own subscription bars them (`_judged`)."""
    fetched: Mapping[str, str] = field(default_factory=dict)
    """By record of `released` that a runner also fetches by its owner and kind, that target (`<owner>:<kind>`)."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found if self.owner is None else found | {self.owner}

    def counts(self, device: str, record: str) -> bool:
        """The released record `record` may serve the session on `device` (`served`)."""
        return self.served is None or record in self.served.get(device, frozenset())

    def targets(self) -> list[tuple[str, str]]:
        """`(target, record)` of every name a runner refuses a fetch of a released record under (`_REJECTED`)."""
        return [(record, record) for record, _owner in self.released] + [
            (target, record) for record, target in self.fetched.items()
        ]


def _own_accesses(connection: Connection, owner: UUID | str, walk: Walk) -> tuple[Own, ...]:
    """The own accesses of `owner` a session walks (`_OWN`): the subscriptions of the walk's family, for `auto` the API
    key as well."""
    from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

    holder = str(owner)
    params = {"owners": [holder], "kind": walk.own_kind, "key": OWN_API_KEY if walk.kind == AUTO else None}
    found: list[Own] = []
    kinds: set[str] = set()
    for _holder, record, kind in connection.execute(_OWN, params).fetchall():
        first = kind not in kinds
        kinds.add(kind)
        key = limits.own_api_key(holder) if kind == OWN_API_KEY else record
        found.append(Own(key, record, f"{holder}:{kind}" if first else record, first))
    return tuple(found)


def _judged(
    connection: Connection,
    owner: UUID | str,
    walk: Walk,
    own: tuple[Own, ...],
    *,
    now: datetime,
    task: UUID | str | None,
    session: UUID | str | None,
) -> tuple[tuple[Own, ...], bool]:
    """The own accesses that may serve a session, and whether one of the own subscriptions among them bars the
    organization's from it - the rules of the access decision (`agent_hub.models.access`), the same for both agent
    programs: one its provider refused or that needs a login serves no session (`refused_own`), one of the first
    program whose account already is a subscription of the owner's organization serves from there alone
    (`duplicate_records`; the hub compares no accounts of the second one's), and any other bars the organization's
    unless the session may cross (`_CROSSING`). Nothing is read without an own subscription."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler
    from agent_hub.profiles.model import ORCHESTRATOR  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.subscriptions.accounts import duplicate_records  # noqa: PLC0415 - its imports reach the scheduler

    held = {item.record for item in own if item.key == item.record}  # an API key's limits stand under another key
    if not held:
        return own, False
    out = access.refused_own(connection, sorted(map(UUID, held)), now)
    if walk.program is None:
        out |= set(map(str, duplicate_records(connection, [UUID(str(owner))])))
    serving = tuple(item for item in own if item.record not in out)
    if held <= out:
        return serving, False
    names = {"owner": owner, "task": task, "session": session, "orchestrator": ORCHESTRATOR}
    row = connection.execute(_CROSSING, names).fetchone()
    return serving, not (row is not None and row[0])


@dataclass(frozen=True)
class _Record:
    """A record sessions of the organizations `orgs` may run on (`_records`)."""

    id: str
    owner: str
    orgs: frozenset[str]
    further: bool = False
    """Only a runner that opens the records of the second program by their ID opens it: every record of an organization
    but the first of the rule (`agent_hub.device.features.PROGRAM_RECORDS`)."""
    fetched: str | None = None
    """The target a runner refuses a fetch of it under besides its ID (`Subscriptions.fetched`)."""


def _records(connection: Connection, org: str, admin: Sequence[str], walk: Walk) -> list[_Record]:
    """The records of the walk's family that organizations offer a session of `org` (module docstring), those of the
    organizations `admin` its private organization is served for included: for the first program one statement, for the
    second one for the organization's own records and, only with `admin`, a bounded one."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    if walk.program is None:
        releases = shared.released_in(connection, [org, *admin], None, private=org)
        return [_Record(str(item.id), str(item.owner), frozenset(item.orgs())) for item in releases]
    kind = walk.own_kind
    own = [str(row[0]) for row in connection.execute(shared.ORG_PROGRAM, ([org], [kind])).fetchall()]
    held = [(org, own)]
    held += sorted(
        (holder, list(map(str, of))) for holder, of in shared.admin_records(connection, org, admin, kind).items()
    )
    return [
        _Record(record, holder, frozenset((holder,)), further=index > 0, fetched=None if index else f"{holder}:{kind}")
        for holder, records in held
        for index, record in enumerate(records)
    ]


_ANNOUNCED = "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)"
"""The devices among the candidates whose runner announced a feature (`_announced`), read by the primary key of
`hub.device`: the condition of the decision's `Facts.takes_further` and `Facts.opens_own`
(`agent_hub.models.access.SESSION`)."""


def _announced(connection: Connection, devices: Sequence[str], feature: str) -> set[str]:
    """The devices of `devices` whose runner announced `feature` (`_ANNOUNCED`)."""
    return {str(row[0]) for row in connection.execute(_ANNOUNCED, (list(devices), feature)).fetchall()}


def _by_device(
    connection: Connection,
    org: str,
    records: Sequence[_Record],
    devices: Sequence[str],
    served: Mapping[str, tuple[str, ...]],
) -> dict[str, frozenset[str]] | None:
    """`Subscriptions.served`: by device of `devices`, the records the session may run on there - those of `org` and
    of the organizations `served` there, a further one only where the runner opens it. None when the devices do not
    differ. The devices that open further records are read only when there is one, and each distinct set is built once:
    the candidates share few."""
    from agent_hub.device.features import PROGRAM_RECORDS  # noqa: PLC0415 - kept beside the other lazy imports

    further = any(record.further for record in records)
    if not served and not further:
        return None
    taking = _announced(connection, devices, PROGRAM_RECORDS) if further else set()
    sets: dict[tuple[tuple[str, ...], bool], frozenset[str]] = {}
    found: dict[str, frozenset[str]] = {}
    for device in devices:
        key = (served.get(device, ()), device in taking)
        if key not in sets:
            orgs = {org, *key[0]}
            sets[key] = frozenset(
                record.id for record in records if (key[1] or not record.further) and not orgs.isdisjoint(record.orgs)
            )
        found[device] = sets[key]
    return found


def subscriptions(
    connection: Connection,
    org: UUID | str,
    owner: UUID | str,
    walk: Walk,
    devices: Sequence[str] | None = None,
    *,
    now: datetime,
    private: bool = False,
    task: UUID | str | None = None,
    session: UUID | str | None = None,
) -> Subscriptions:
    """What a session of `owner` in `org` that walks `walk` may run on (module docstring), by device of `devices`
    where they differ (`_by_device`): one path for both agent programs. `private`: `org` is private and the switch
    `admin_private_accesses` of the configuration the hub bound is on (`agent_hub.scheduler.settings.access`, as the
    decision reads it, never the configuration of the route or job that places), so the organizations the one rule
    serves on each device count as well (`agent_hub.subscriptions.shared.admin_orgs_by_device`).

    While an own subscription that may serve at `now` bars the organization's (`_judged`, by the setting of `owner`, the
    consent of `task` and the order of `session`, each None before it is stored), the own accesses are all it may run
    on. An own access that serves no session counts only for a placement that has nothing else to judge a device by.

    Without `devices` (None, a view that knows no device: `agent_hub.release.canary.access`) a record counts when some
    device could open it: a further one of the second program while a device of its organization opens those
    (`shared.taking_further`). `private` is then the switch of the view's configuration alone: the rule itself reads
    whether `org` is private, and serves the organizations some device of it acts in (`shared.serving`)."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    own = _own_accesses(connection, owner, walk)
    serving, barred = _judged(connection, owner, walk, own, now=now, task=task, session=session)
    if barred:
        return Subscriptions((), serving, str(owner), files=False)
    asked = str(org)
    wanted = [str(device) for device in devices or ()]
    served: dict[str, tuple[str, ...]] = {}
    if devices is None:
        union = shared.serving(connection, asked, owner, on=private)[1:]
    else:
        served = shared.admin_orgs_by_device(connection, asked, owner, wanted, on=True) if private else {}
        union = sorted({admin for orgs in served.values() for admin in orgs})
    records = _records(connection, asked, union, walk)
    if devices is None:
        opening = shared.taking_further(connection, {record.owner for record in records if record.further})
        records = [record for record in records if not record.further or record.owner in opening]
    if devices is None or records or serving:
        own = serving
    return Subscriptions(
        tuple((record.id, record.owner) for record in records),
        own,
        str(owner) if own else None,
        served=None if devices is None else _by_device(connection, asked, records, wanted, served),
        files=walk.program is None,
        fetched={record.id: record.fetched for record in records if record.fetched is not None},
    )


def refusals(connection: Connection, statement: str, params: dict[str, Any]) -> set[tuple[str, str]]:
    """`(device, key)` of one of the refusal reads (`_ORDERED`, `_REJECTED`, `_OWN_REFUSED`). Never prepared
    (`prepare=False`, as `agent_hub.prflow.view.read`): psycopg sends the statement unnamed, which PostgreSQL always
    plans with the values of the call. A prepared `_REJECTED` took a generic plan from its sixth call: 2 ms with the
    values, 34 ms generic, at the volume of `tests/platform/hub/scheduler/test_reach_timing.py` (Review 1 of #1992 at
    7b2fefb2)."""
    return {(str(row[0]), str(row[1])) for row in connection.execute(statement, params, prepare=False).fetchall()}


def lacking(connection: Connection, devices: Collection[str], found: Subscriptions, now: datetime) -> set[str]:
    """The devices among `devices` that open none of `found` (module docstring); empty when there is nothing to
    open."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler
    from agent_hub.device.features import OWN_RECORDS  # noqa: PLC0415 - kept beside the other lazy imports

    wanted = sorted(set(devices))
    own = found.own
    if not wanted or (not found.released and not own):
        return set()
    opens = owners_by_device(connection, wanted, found.owners())
    files = {str(row[0]) for row in connection.execute(_FILES, (wanted,)).fetchall()} if found.files else set()
    targets = found.targets()
    since = now - timedelta(seconds=REJECTED_SECONDS)
    refused: set[tuple[str, str]] = set()
    if targets:
        params = {
            "devices": wanted,
            "targets": [target for target, _record in targets],
            "records": [record for _target, record in targets],
            "since": since,
            "refusals": list(DEVICE_REFUSALS),
        }
        for statement in (_ORDERED, _REJECTED):
            refused |= refusals(connection, statement, params)
    if own:
        mine = {
            "devices": wanted,
            "since": since,
            "refusals": list(DEVICE_REFUSALS),
            "keys": [access.key for access in own],
            "records": [access.record for access in own],
            "targets": [access.target for access in own],
        }
        refused |= refusals(connection, _OWN_REFUSED, mine)
    # a runner that opens the record an order names opens every own one, any other the first of the rule alone
    naming = _announced(connection, wanted, OWN_RECORDS) if any(not access.first for access in own) else set()

    def opened(device: str, owner: str) -> bool:
        return owner in opens.get(device, set())

    def reaches(device: str) -> bool:
        if device in files:
            return True
        if any(
            found.counts(device, record) and opened(device, owner) and (device, record) not in refused
            for record, owner in found.released
        ):
            return True
        return (
            found.owner is not None
            and opened(device, found.owner)
            and any((access.first or device in naming) and (device, access.key) not in refused for access in own)
        )

    return {device for device in wanted if not reaches(device)}
