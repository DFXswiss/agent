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
- **What it may run on** (`subscriptions`): the organization's further subscriptions the one rule releases for it
  (`agent_hub.subscriptions.shared.released_in`, named by the organization), the owner's own subscription (the primary
  `claude_subscription` record) and, for `auto`, the owner's own API key (the primary `anthropic_api_key` record): the
  walk of `auto` takes the own API key before the organization's subscriptions, so a device that opens it serves the
  session whatever it opens of the rest.
- **Which device opens one** (`lacking`): the device holds the key of the record's owner - the rule the access
  decision applies (`agent_hub.credentials.eligibility.eligible_owners`: a user's `CK` by the eligibility rule, an
  organization's credential key by a wrap of its current epoch) - and its runner has not refused it there. An own
  record (the owner's primary subscription or API key) counts as refused since the device's current connection and
  since the record was stored: an order of it refused for a reason of the device (`runner_refused` under the own key
  with a reason of `agent_hub.scheduler.health.DEVICE_REFUSALS`, no time ends it) or a fetch of it
  within `REJECTED_SECONDS` (`runner.inbound_rejected` with the target `<owner>:<kind>`; `_OWN_REFUSED`, Review 1 of
  #1992 at b07cbe5d). A released record counts as refused since the device's current connection
  (`hub.device_presence.connected_at`: an updated runner connects anew and is judged anew) and while its current
  version is the one refused: the device's runner refused an order of it for a reason of the device (`runner_refused`
  with that version as its `identity` and a reason of `DEVICE_REFUSALS`, `_ORDERED`; an expired token or a model the
  record does not serve fails on every device) - with no time that ends it, since a device taken out gets no order
  again and a refusal that expired would bring the next session back to it (Review 1 of #1992) -, or refused the
  record itself when it fetched it within `REJECTED_SECONDS` (`runner.inbound_rejected` with the source `credential`,
  `_REJECTED`; on 2026-12-22 the device's runner refused every subscription of the organization with
  `wrap_unauthorized` thousands of times before any order, without any order). A platform device that reports token
  files of the operator (`hub.operator_quota`) counts as one that opens a subscription: the access decision may serve
  it from them, and from the operator's pool, which this check does not judge.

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
  other organization -, the private organization's own record of the pinned kind, the record of each organization
  served on that device (`shared.admin_records`, bound and fail closed) and the owner's own record
  (`agent_hub.models.access._program_order`), without the operator's token files; on a device whose runner opens
  further records (`model.program_records`, ADR-1882) also the further records of the private organization and of each
  organization served there (`shared.org_further`, `shared.admin_further`), as the decision walks them there.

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
_OWN = "SELECT kind FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s) AND is_primary"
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
    "SELECT DISTINCT l.device_id::text, o.key FROM unnest(%(keys)s::text[], %(kinds)s::text[]) o(key, kind)"
    " JOIN hub.credential c ON c.owner_id = %(owner)s::uuid AND c.kind = o.kind AND c.is_primary"
    " JOIN hub.access_limit l ON l.access_key = o.key AND l.kind = 'runner_refused'"
    " AND l.device_id = ANY(%(devices)s::uuid[]) AND l.reason = ANY(%(refusals)s) AND l.at >= c.updated_at"
    " JOIN hub.device_presence p ON p.device_id = l.device_id AND l.at >= p.connected_at"
    " UNION SELECT p.device_id::text, o.key FROM hub.device_presence p"
    " CROSS JOIN unnest(%(keys)s::text[], %(kinds)s::text[]) o(key, kind)"
    " JOIN hub.credential c ON c.owner_id = %(owner)s::uuid AND c.kind = o.kind AND c.is_primary"
    " CROSS JOIN LATERAL (SELECT 1 FROM hub.audit a"
    " WHERE a.actor_id = p.device_id AND a.org_id IS NULL AND a.at >= greatest(%(since)s, p.connected_at, c.updated_at)"
    " AND a.action = 'runner.inbound_rejected' AND a.detail->>'source' = 'credential'"
    " AND a.target_id = %(owner)s || ':' || o.kind LIMIT 1) x"
    " WHERE p.device_id = ANY(%(devices)s::uuid[])"
)
"""`(device, key)` for every own access of the session's owner (`key` its limit key, `kinds` its credential kind) whose
current primary record the device's runner refused since the record was stored and since the device's current
connection: an order of it (`runner_refused` for a reason of the device, as `_ORDERED`, kept under the own key without
a version, so compared with the record's `updated_at`; no time ends it, Review 1 of #1992 at b07cbe5d) or a fetch of
it within `REJECTED_SECONDS` (`runner.inbound_rejected` with the source `credential` and the target
`<owner>:<kind>`, written by `agent_runner.credentials.cache.fetch`). Read through `access_limit_key`, and through
`audit_actor_at` per device and key from the latest of `since`, its connection and the record's version: a `LATERAL`
read with `LIMIT 1`, which stops at the first refusal and which the planner cannot turn into a join over every refusal
(a join of the refusals with the devices took 36 ms at the volume of `test_placement_routes_timing.py`, an `EXISTS`
115 ms at the volume of `test_reach_timing.py` as a merge semi-join over a scan of the audit rows)."""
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
class Subscriptions:
    """What a session of an organization's owner may run on (module docstring): the released records with their
    owners, the owner's own subscription and the owner's own API key (None without such a record, the API key also
    for a session that does not walk `auto`)."""

    released: tuple[tuple[str, str], ...]
    """`(record ID, owner ID)` of each further subscription the rule releases for the organization."""
    own: str | None
    """The session owner's ID when the owner holds an own subscription."""
    api_key: str | None = None
    """The session owner's ID when the owner holds an own API key and the session walks `auto`."""
    served: Mapping[str, frozenset[str]] | None = None
    """For a session of an admin's private organization (`admin_subscriptions`): by device, the records of `released`
    the session may run on there - those of the private organization itself and of the organizations the one rule
    serves on that device (`agent_hub.subscriptions.shared.admin_orgs_by_device`); a device it does not name takes
    `alone`. None for every other session: every released record counts on every device."""
    alone: frozenset[str] = frozenset()
    """With `served`: the records of `released` of the private organization itself, the ones of a device that serves
    no organization of its admin reading."""
    family: str | None = None
    """The family of the owner's own record (`own`): None for the first program's, the pinned further family for a
    session of the second program (`admin_subscriptions`), whose own record's limits are kept under the family's key
    (`agent_hub.models.limits.own_key`)."""
    own_kind: str = OWN_SUBSCRIPTION
    """The credential kind of the owner's own record (`own`)."""
    files: bool = True
    """The operator's token files serve the session (`_FILES`): only the first program's; False for a session of the
    second program."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found | {owner for owner in (self.own, self.api_key) if owner is not None}

    def counts(self, device: str, record: str) -> bool:
        """The released record `record` may serve the session on `device` (`served`)."""
        return self.served is None or record in self.served.get(device, self.alone)

    def own_keys(self) -> list[tuple[str, str, str]]:
        """`(key, owner, kind)` of the owner's own accesses: the key their limits are kept under
        (`agent_hub.models.limits.own_key`, `own_api_key`) and the credential kind of the record."""
        from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

        found = [] if self.own is None else [(limits.own_key(self.own, self.family), self.own, self.own_kind)]
        if self.api_key is not None:
            found.append((limits.own_api_key(self.api_key), self.api_key, OWN_API_KEY))
        return found


def subscriptions(connection: Connection, org: UUID | str, owner: UUID | str, *, auto: bool) -> Subscriptions:
    """What a session of `owner` in `org` may run on (module docstring); `auto`: the session walks `auto`, so the
    owner's own API key counts."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    releases = shared.released_in(connection, [str(org)], None, kinds=shared.FIRST_PROGRAM)
    released = tuple((str(release.id), str(release.owner)) for release in releases)
    kinds = {str(row[0]) for row in connection.execute(_OWN, (owner, [OWN_SUBSCRIPTION, OWN_API_KEY])).fetchall()}
    return Subscriptions(
        released,
        str(owner) if OWN_SUBSCRIPTION in kinds else None,
        str(owner) if auto and OWN_API_KEY in kinds else None,
    )


_PRIMARY = (
    "SELECT c.id::text, c.owner_id::text FROM hub.credential c WHERE c.owner_id = ANY(%s::uuid[]) AND c.kind = %s"
    " AND c.is_primary AND (c.owner_kind = 'user' OR EXISTS (SELECT 1 FROM hub.subscription_use su"
    " WHERE su.credential_id = c.id AND su.orgs ? c.owner_id::text))"
)
"""The primary records of one kind of the private organization and of the session's owner (`_further_admin`): two
probes of the unique index `credential_owner_primary`, at most one record each - the organization's own record of the
second program while its use names it (`agent_hub.models.access.ORG_RECORD`) and the owner's own one
(`agent_hub.models.access.has_record`)."""
_TAKES_FURTHER = "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)"
"""The devices among the candidates whose runner announced that it opens further records of the second program
(`agent_hub.device.features.PROGRAM_RECORDS`): the condition of the decision's `Facts.takes_further`
(`agent_hub.models.access.SESSION`), read by the primary key of `hub.device` (`_further_admin`)."""


def _taking_further(connection: Connection, devices: Sequence[str]) -> set[str]:
    """The devices of `devices` that open further records of the second program (`_TAKES_FURTHER`)."""
    from agent_hub.device.features import PROGRAM_RECORDS  # noqa: PLC0415 - kept beside the other lazy imports

    return {str(row[0]) for row in connection.execute(_TAKES_FURTHER, (list(devices), PROGRAM_RECORDS)).fetchall()}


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
    releases = shared.released_in(connection, [private, *union], None, kinds=shared.FIRST_PROGRAM, private=private)
    # each release's organizations once, and each distinct set of the devices once: the candidates share few sets
    released_for = [(str(release.id), frozenset(release.orgs())) for release in releases]
    alone = frozenset(record for record, orgs in released_for if private in orgs)
    by_set = {
        orgs: frozenset(record for record, released in released_for if not released.isdisjoint((private, *orgs)))
        for orgs in set(served.values())
    }
    by_device = {device: by_set[orgs] for device, orgs in served.items()}
    kinds = {str(row[0]) for row in connection.execute(_OWN, (owner, [OWN_SUBSCRIPTION, OWN_API_KEY])).fetchall()}
    return Subscriptions(
        tuple((str(release.id), str(release.owner)) for release in releases),
        str(owner) if OWN_SUBSCRIPTION in kinds else None,
        str(owner) if walk.first() == AUTO and OWN_API_KEY in kinds else None,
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
    the decision walks (`agent_hub.models.access._program_order`) - the private organization's own record on every
    device, the record of each organization served on a device there (`shared.admin_records`, which holds the volume
    bound again in its own statement and fails closed), and the owner's own record - each released by the rule of
    `lacking` (the device holds its owner's key: an organization's credential key, the owner's `CK`). The operator's
    token files serve no such session (`Subscriptions.files`).

    On a device whose runner opens further records of the second program (`model.program_records`, ADR-1882; the
    decision's `Facts.takes_further`), the decision also walks the further records of the private organization and of
    each organization served there (`access._further_steps`: `shared.org_further`, `shared.admin_further`, bound and
    fail closed like the primary ones), so they count on such a device as well, and an organization that holds only
    further records is judged there too (Review 2 of #2397 at 008f614). The devices that open them are read only when
    there is a further record (`_TAKES_FURTHER`)."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    kind = program.credential_kind
    records = {admin: str(record) for admin, record in shared.admin_records(connection, private, union, kind).items()}
    mine = {str(holder): str(record) for record, holder in connection.execute(_PRIMARY, ([private, str(owner)], kind))}
    own_further = [str(record) for record in shared.org_further(connection, private, kind)]
    further = {
        admin: [str(record) for record in held]
        for admin, held in (shared.admin_further(connection, private, union, kind) if union else {}).items()
    }
    alone = frozenset([mine[private]] if private in mine else [])
    released = [(mine[private], private)] if private in mine else []
    released += [(record, private) for record in own_further]
    released += [(records[admin], admin) for admin in sorted(records)]
    released += [(record, admin) for admin in sorted(further) for record in further[admin]]
    wanted = sorted({str(device) for device in devices})
    taking = _taking_further(connection, wanted) if own_further or further else set()

    def opens(device: str, orgs: Sequence[str]) -> frozenset[str]:
        found = alone | {records[admin] for admin in orgs if admin in records}
        if device in taking:
            found |= {*own_further, *(record for admin in orgs for record in further.get(admin, ()))}
        return found

    by_device = {device: opens(device, served.get(device, ())) for device in {*wanted, *served}}
    return Subscriptions(
        tuple(released),
        str(owner) if str(owner) in mine else None,
        served=by_device,
        alone=alone,
        family=program.family,
        own_kind=kind,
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

    wanted = sorted(set(devices))
    own = found.own_keys()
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
            "owner": own[0][1],
            "keys": [key for key, _owner, _kind in own],
            "kinds": [kind for _key, _owner, kind in own],
        }
        refused |= refusals(connection, _OWN_REFUSED, mine)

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
        return any(opened(device, owner) and (device, key) not in refused for key, owner, _kind in own)

    return {device for device in wanted if not reaches(device)}
