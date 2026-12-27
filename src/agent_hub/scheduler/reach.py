"""Whether a device can open a subscription a new session may run on (task 01a29cae, the incident of 2026-12-22).

From 01:23 to about 07:45 UTC on 2026-12-22 the hub placed every new session of the DFX workgroup on one device whose
runner refused every subscription record of the organization (`wrap_unauthorized`). It was the emptiest device, so
the order of ADR-1452 chose it again and again, and every session there failed at once without a model access
(`model_access_unavailable`, `combination_unavailable`): the access decision (`agent_hub.models.access`) is made after
the placement, on the device the placement chose, and nothing brought its answer back into the placement.

The placement now asks the same facts the access decision reads, per candidate device, before it chooses
(`agent_hub.scheduler.load.with_reach`, point 2a of `agent_hub.scheduler.core`):

- **Whether the session may run on a subscription** (`preference`): its access preference walks one - `auto` or
  `subscription`, also as the access kind of a task's pinned combination of the first program's family
  (`agent_hub.models.access.plan`); a session on an API key or DFX access needs none, and neither does a task pinned to
  another family - except a session of an admin's private organization pinned to the second program's subscription
  (section "An admin's private organization" below).
- **What it may run on** (`subscriptions`): the organization's subscriptions the one rule releases for it
  (`agent_hub.subscriptions.shared.released_in`, named by the organization), the owner's own subscriptions (those that
  serve the owner's own sessions, `agent_hub.subscriptions.ownuse`; a runner that does not announce `model.own_records`
  opens the first of the rule alone) and, for `auto`, the owner's own API key (the `anthropic_api_key` record): the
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
  times before any order, without any order). A platform device that reports token files of the operator
  (`hub.operator_quota`) counts as one that opens a subscription: the access decision may serve it from them, and from
  the operator's pool, which this check does not judge.

**An admin's private organization** (ADR-1907, #2397; `admin_subscriptions`). The access decision of a session of an
admin's private organization takes the subscriptions of the organizations its owner is an admin of only on a device
that acts in such an organization with an assigned workgroup and announced `model.admin_private`
(`agent_hub.subscriptions.shared.ON_DEVICE`, read per device by `admin_served`). The placement judged the organization
alone, so for an owner without an own subscription it found nothing to open, ruled no device out, and could place the
session on a device of the private organization only, where the decision then found no access (the production
incident on main 1d4513e: `combination_unavailable`, detail `credential`). Now, while the switch
`admin_private_accesses` of the configuration the hub bound is on (`agent_hub.scheduler.settings.access`, as the
decision reads it) and the workgroup's organization is private (`agent_hub.scheduler.load`, read with the workgroup's
organization in one statement), the placement asks the same one
rule for every candidate at once (`shared.admin_orgs_by_device`, `ON_DEVICE` in one statement; the volume bound counted
once over the union of the devices' sets, `shared.withheld_sets`, fail closed: a union above it leaves every device with
the private organization's own accesses). Each device then opens what the decision there may take:

- for a walk of the first program, the further subscriptions the rule releases for the private organization and for
  the organizations served on that device (one `released_in` with `private` over all of them, which holds the volume
  bound again and fails closed to the private organization's own releases), and the owner's own records as above;
- for a task pinned to the second program's subscription (`Walk.further`) - which the placement does not judge for any
  other organization -, the private organization's own records of the pinned kind, those of each organization
  served on that device (`shared.admin_records`, bound and fail closed) and the owner's own records
  (`agent_hub.models.access._program_order`), without the operator's token files; a device whose runner does not open
  such records by ID (`model.program_records`, ADR-1882) opens the first of each organization alone, as the decision
  walks them there.

Whether the device opens one is judged by the same rule (`lacking`). When the rule serves no organization on any
candidate - an owner who is no admin, a lost admin role, no candidate that acts in an admin organization - the session
is judged as one of any organization (the first program as above, the second program not at all); with the union of the
sets withheld it is judged with the private organization's own accesses on every device. Only while the switch is off
are the statements the ones before (`load.ORG_OF`). While it is on, a session of any organization with an owner and two
or more candidates whose walk reaches a subscription reads its workgroup's organization with whether it is private
(`load.PRIVATE_ORG_OF`, a join with `hub.org`) instead of `ORG_OF` (V6); a session pinned to the second program's
subscription in an organization that is not private makes one statement more than before (`PRIVATE_ORG_OF`, where
before `preference` stopped after `_PREFERENCE`);
and a session of a private organization on whose candidates the rule serves no organization also reads
`ADMIN_ORGS_BY_DEVICE` (and the one count of `shared.withheld_sets` when it finds a set) before it is judged as before.

The served records are read once over the private organization and the union of the organizations served on any
candidate (`released_in` with `private`, `shared.admin_records`), which hold the volume bound over that union: when each
device's set is under `shared.ADMIN_PRIVATE_LIMIT` but the union is over it, the placement falls back to the private
organization's own releases (fail closed, the former placement), while the decision on a device whose own set is under
the bound would serve them.

A device that opens none is not taken while another candidate that the scheduler could choose (online, with the keys,
at the minimum runner version, paid, running the task's model) opens one; when none does, every candidate stays as it
is. So a session may now wait for room on the devices that open a subscription where it would have been placed on one
that opens none - and failed there at its start. Other work - work VMs, test runs, CI checks - needs no subscription and
is never judged by it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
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
CLAUDE = "claude"
"""The provider family of the first program, the family of every subscription the hub orders
(`agent_hub.models.families.FAMILIES`)."""
OWN_SUBSCRIPTION = "claude_subscription"
OWN_API_KEY = "anthropic_api_key"
"""The credential kinds of the owner's own subscription and API key (`agent_hub.models.access.CREDENTIAL`)."""

_PREFERENCE = (
    "SELECT COALESCE(u.model_access, 'auto'), c.agent_program, c.provider_family, c.access_kind FROM hub.task t"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id WHERE t.id = %s"
)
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
    "SELECT DISTINCT a.actor_id::text, a.target_id FROM hub.audit a"
    " JOIN hub.credential c ON c.id::text = a.target_id"
    " JOIN hub.device_presence p ON p.device_id = a.actor_id"
    " WHERE a.actor_id = ANY(%(devices)s::uuid[]) AND a.org_id IS NULL AND a.at >= %(since)s"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = ANY(%(records)s) AND a.at >= c.updated_at AND a.at >= p.connected_at"
)
"""`(device, record)` for every released record whose current version the device's runner refused when it fetched it
within `REJECTED_SECONDS` and since the device's current connection (the runner's `runner.inbound_rejected` with the
source `credential`, written by `agent_runner.credentials.subscriptions.fetch`, e.g. `wrap_unauthorized` of a record
whose author its reader rule does not accept). A row of a device without an organization is read through the index
`audit_actor_at`."""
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
    def family(self) -> str | None:
        """The provider family of the pinned combination, None without one (the first program's)."""
        return None if self.pinned is None else self.pinned.family

    def first(self) -> str | None:
        """The access preference when the walk reaches a subscription of the first program's family
        (`SUBSCRIPTION_KINDS`), else None (`preference`)."""
        return self.kind if self.kind in SUBSCRIPTION_KINDS and self.family in (None, CLAUDE) else None

    def further(self) -> Combination | None:
        """The pinned combination when it is the subscription of the second program's family that the decision walks
        (`agent_hub.models.access._program_order`: a further family that is not relayed), else None. Judged only for a
        session of an admin's private organization (`admin_subscriptions`, module docstring)."""
        pinned = self.pinned
        if pinned is None or not pinned.further or pinned.relayed or pinned.kind != SUBSCRIPTION:
            return None
        return pinned


def walked(connection: Connection, task: UUID | str | None, owner: UUID | str) -> Walk:
    """The access a session of `task` (or, before the task is stored, of `owner`) walks (`Walk`). The task's pinned
    combination holds as the access decision holds it (`agent_hub.models.access.facts_of`: `pinning.effective` under
    the hub's switches - its access kind and family replace the owner's setting only while the pin is in effect). One
    statement, two for a task the hub does not know (yet)."""
    from agent_hub.agents import combinations, pinning  # noqa: PLC0415 - the agents area reaches the scheduler
    from agent_hub.features import OFF  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings module imports this area's core

    if task is not None:
        row = connection.execute(_PREFERENCE, (task,)).fetchone()
        if row is not None:
            known = settings.access()
            pinned = pinning.effective(
                combinations.find(row[1], row[2], row[3]), OFF if known is None else known.features
            ).combination
            return Walk(str(row[0])) if pinned is None else Walk(pinned.kind, pinned)
    found = connection.execute(_OWNER_PREFERENCE, (owner,)).fetchone()
    return Walk("" if found is None else str(found[0]))


def preference(connection: Connection, task: UUID | str | None, owner: UUID | str) -> str | None:
    """The access preference of a session of `task` (or, before the task is stored, of `owner`) when its walk reaches
    a subscription of the first program's family (`SUBSCRIPTION_KINDS`), else None (module docstring, `walked`)."""
    return walked(connection, task, owner).first()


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
    """`(record ID, owner ID)` of each subscription the rule releases for the organization."""
    own: tuple[Own, ...] = ()
    """The session owner's own subscriptions in the order of the rule, then the own API key (only for a session that
    walks `auto`)."""
    owner: str | None = None
    """The session owner's ID when `own` names an access."""
    served: Mapping[str, frozenset[str]] | None = None
    """For a session of an admin's private organization (`admin_subscriptions`): by device, the records of `released`
    the session may run on there - those of the private organization itself and of the organizations the one rule
    serves on that device (`agent_hub.subscriptions.shared.admin_orgs_by_device`); a device it does not name takes
    `alone`. None for every other session: every released record counts on every device."""
    alone: frozenset[str] = frozenset()
    """With `served`: the records of `released` of the private organization itself, the ones of a device that serves
    no organization of its admin reading."""
    files: bool = True
    """The operator's token files serve the session (`_FILES`): only the first program's; False for a session of the
    second program."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found if self.owner is None else found | {self.owner}

    def counts(self, device: str, record: str) -> bool:
        """The released record `record` may serve the session on `device` (`served`)."""
        return self.served is None or record in self.served.get(device, self.alone)


def _own_accesses(connection: Connection, owner: UUID | str, *, auto: bool) -> tuple[Own, ...]:
    """The own accesses of `owner` a session of the first program walks (`_OWN`)."""
    params = {"owners": [str(owner)], "kind": OWN_SUBSCRIPTION, "key": OWN_API_KEY if auto else None}
    return _own_of(str(owner), connection.execute(_OWN, params).fetchall())


def _own_of(owner: str, rows: Sequence[Sequence[Any]]) -> tuple[Own, ...]:
    """The accesses of `rows` of `_OWN` that are the own ones of `owner`."""
    from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

    found: list[Own] = []
    kinds: set[str] = set()
    for holder, record, kind in rows:
        if holder != owner:
            continue
        first = kind not in kinds
        kinds.add(kind)
        key = limits.own_api_key(owner) if kind == OWN_API_KEY else record
        found.append(Own(key, record, f"{owner}:{kind}" if first else record, first))
    return tuple(found)


def subscriptions(connection: Connection, org: UUID | str, owner: UUID | str, *, auto: bool) -> Subscriptions:
    """What a session of `owner` in `org` may run on (module docstring); `auto`: the session walks `auto`, so the
    owner's own API key counts."""
    from agent_hub.subscriptions.shared import released_in  # noqa: PLC0415 - its imports reach the scheduler

    released = tuple((str(release.id), str(release.owner)) for release in released_in(connection, [str(org)], None))
    own = _own_accesses(connection, owner, auto=auto)
    return Subscriptions(released, own, str(owner) if own else None)


_ANNOUNCED = "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)"
"""The devices among the candidates whose runner announced a feature (`_announced`), read by the primary key of
`hub.device`: the condition of the decision's `Facts.takes_further` and `Facts.opens_own`
(`agent_hub.models.access.SESSION`)."""


def _announced(connection: Connection, devices: Sequence[str], feature: str) -> set[str]:
    """The devices of `devices` whose runner announced `feature` (`_ANNOUNCED`)."""
    return {str(row[0]) for row in connection.execute(_ANNOUNCED, (list(devices), feature)).fetchall()}


def admin_subscriptions(
    connection: Connection, org: UUID | str, owner: UUID | str, devices: Sequence[str], walk: Walk
) -> Subscriptions | None:
    """What a session of `owner` in the admin's private organization `org` may run on, by device (module docstring,
    "An admin's private organization"), for a walk of the first program (`Walk.first`) or of the second program's
    subscription (`Walk.further`); None when the one rule serves no organization on any of `devices`
    (`agent_hub.subscriptions.shared.admin_orgs_by_device`: an owner who is no admin, a lost admin role, or no
    candidate that acts in an admin organization) - the session is then judged as one of any organization; with the
    union of the devices' sets withheld by the volume bound every device serves no organization, so the session is
    judged with the private organization's own accesses. The caller asks it only while the switch
    `admin_private_accesses` of the configuration the hub bound is on (`agent_hub.scheduler.settings.access`, as the
    decision reads it), never by the configuration of the route or job that places, and only for a private
    organization."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    private = str(org)
    served = shared.admin_orgs_by_device(connection, private, owner, devices, on=True)
    if not served:
        return None
    union = sorted({admin for orgs in served.values() for admin in orgs})
    program = walk.further()
    if program is not None:
        return _further_admin(connection, private, owner, served, devices=devices, union=union, program=program)
    releases = shared.released_in(connection, [private, *union], None, private=private)
    # each release's organizations once, and each distinct set of the devices once: the candidates share few sets
    released_for = [(str(release.id), frozenset(release.orgs())) for release in releases]
    alone = frozenset(record for record, orgs in released_for if private in orgs)
    by_set = {
        orgs: frozenset(record for record, released in released_for if not released.isdisjoint((private, *orgs)))
        for orgs in set(served.values())
    }
    by_device = {device: by_set[orgs] for device, orgs in served.items()}
    own = _own_accesses(connection, owner, auto=walk.first() == AUTO)
    return Subscriptions(
        tuple((str(release.id), str(release.owner)) for release in releases),
        own,
        str(owner) if own else None,
        served=by_device,
        alone=alone,
    )


def _further_admin(
    connection: Connection,
    private: str,
    owner: UUID | str,
    served: Mapping[str, tuple[str, ...]],
    *,
    devices: Sequence[str],
    union: Sequence[str],
    program: Combination,
) -> Subscriptions:
    """`admin_subscriptions` of a session pinned to the second program's subscription: the records of the pinned kind
    the decision walks (`agent_hub.models.access._program_order`) - the private organization's own ones on every
    device, those of each organization served on a device there (`shared.admin_records`, which holds the volume bound
    again in its own statement and fails closed), and the owner's own ones - each released by the rule of `lacking` (the
    device holds its owner's key: an organization's credential key, the owner's `CK`). The operator's token files serve
    no such session (`Subscriptions.files`).

    Of an organization that holds several, a device whose runner does not open them by ID (`model.program_records`,
    ADR-1882; the decision's `Facts.takes_further`) opens the first of the rule alone, so only that one counts there.
    The devices that open them all are read only when an organization holds several (`_ANNOUNCED`)."""
    from agent_hub.device.features import PROGRAM_RECORDS  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    kind = program.credential_kind
    held = {
        admin: [str(record) for record in records]
        for admin, records in shared.admin_records(connection, private, union, kind).items()
    }
    rows = connection.execute(_OWN, {"owners": [private, str(owner)], "kind": kind, "key": None}).fetchall()
    mine = [record for holder, record, _kind in rows if holder == private]
    if mine:
        held[private] = mine
    own = _own_of(str(owner), rows)
    released = [(record, org) for org in sorted(held, key=lambda org: (org != private, org)) for record in held[org]]
    wanted = sorted({str(device) for device in devices})
    several = any(len(records) > 1 for records in held.values())
    taking = _announced(connection, wanted, PROGRAM_RECORDS) if several else set()

    def opens(device: str, orgs: Sequence[str]) -> frozenset[str]:
        most = None if device in taking else 1
        return frozenset(record for org in (private, *orgs) for record in held.get(org, [])[:most])

    by_device = {device: opens(device, served.get(device, ())) for device in {*wanted, *served}}
    return Subscriptions(
        tuple(released),
        own,
        str(owner) if own else None,
        served=by_device,
        alone=frozenset(mine[:1]),
        files=False,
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
    records = [record for record, _owner in found.released]
    since = now - timedelta(seconds=REJECTED_SECONDS)
    refused: set[tuple[str, str]] = set()
    if records:
        params = {"devices": wanted, "records": records, "since": since, "refusals": list(DEVICE_REFUSALS)}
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
