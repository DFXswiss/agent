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
- **What it may run on** (`subscriptions`): the records organizations release for it and the owner's own subscription
  of the walk's family. A released record counts only when it verifies by the hub's verdict
  (`agent_hub.subscriptions.verdict`), judged for a platform device with the verified platform state and for every
  other device without it, as the decision judges it there (`_judged`). A model somebody chose for the session is
  required: an access kind its catalog does not allow it for serves no session (`Walk.allowed`, the rule of
  `agent_hub.models.access.Reader.serves`), while an own access of that kind bars the organizations' records as every
  own access does; the catalog names no model of the second program, so it bars none of its accesses.
  One path serves both agent programs; what differs is data, the records of the family
  (`_records`): for the first program the further subscriptions the one rule releases for the organization
  (`agent_hub.subscriptions.shared.released_in`: named by the organization, or on a platform device through the
  operator's pool while the verified platform log grants it), for the second program the
  organization's own records of the pinned kind while their use names it (`agent_hub.subscriptions.shared.org_held`)
  - the primary one on every device, each further one only on a device whose runner opens further records
  (`model.program_records`, ADR-1882) - and the ones persons released, by the same rule and the same pool
  (`agent_hub.subscriptions.shared.lent`), on a device whose runner opens those (`model.program_personal`), as the
  access decision there.
  The crossing rules of the decision hold (`agent_hub.models.access.walk`): while the owner has an own access of the
  walk, the organizations' records count only where the owner's setting `fallback_own_to_dfx` or the task's consent
  lets the session cross (`_crosses`), so a device that opens only those lacks one. An own subscription its provider
  refused, or one that needs a login, serves no session and bars nothing (`_own_yields`); a used-up one bars, as the
  session waits for it. One whose account is an organization's subscription for the owner as well gives way on the
  devices that open that record, and only there (`Subscriptions.given_up`, `agent_hub.subscriptions.opening`). The
  order in which the decision takes them plays no part otherwise.
  The records the owner uses for the own sessions besides the marked one (`agent_hub.subscriptions.shared.own_used`)
  are own accesses as well, on a device that takes them (`shared.takes_own`): those that may serve
  (`agent_hub.models.access.own_serving`) are judged by their IDs like a released one and bar the organizations'
  records there like the marked one, also where that one gives way (`_with_own`).
  For `auto` the owner's own API key is such an own access as well (the primary `anthropic_api_key` record; `auto`
  exists only without a pin of the second program), alone and beside an own subscription that serves no session: a
  device that opens it serves the session, and one whose runner refused it lacks one, whatever it opens of the
  organizations' records, until the session may cross.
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
  `wrap_unauthorized` thousands of times before any order, without any order). A runner reads an organization's primary
  record under its owner and kind and names its refusal so (`<organization>:<kind>`,
  `agent_runner.credentials.cache.fetch`), so for such a record both targets count (`Subscriptions.fetched`).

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
records of those organizations (`shared.admin_records`, `shared.admin_further`), each read holding the volume bound
again and failing closed to the private organization's own records.

When the rule serves no organization on any candidate - an owner who is no admin, a lost admin role, no candidate that
acts in an admin organization - or the switch is off, the session is judged as one of any organization.

The served records are read once over the private organization and the union of the organizations served on any
candidate, which hold the volume bound over that union: when each device's set is under `shared.ADMIN_PRIVATE_LIMIT` but
the union is over it, the placement falls back to the private organization's own records (fail closed), while the
decision on a device whose own set is under the bound would serve them.

**The hosted orchestrator** (ADR-320, `Walk.hosted`). Its decision takes the subscriptions of one other organization of
its owner and never an own access (`agent_hub.models.access.pool_org`, `pooled`), so the placement asks the same per
candidate, for both agent programs (`_hosted`): of the organizations its owner is a user of and the device acts in
(`access.orchestrator_orgs`), the first by ID with a subscription that holds a login, the hub verifies and the device
may open serves it there, only while none has one the first with a logged-out one, whatever access its owner prefers and
holds; a device whose runner refused that organization's records lacks one, and so does one that opens only logged-out
ones while another candidate opens a login.
Only on a device where no organization serves is it judged as every other session (`_ordinary`), as its decision there
walks.

A device that opens none is not taken while another candidate that the scheduler could choose (online, with the keys,
at the minimum runner version, paid, running the task's model) opens one; when none does, every candidate stays as it
is. So a session may now wait for room on the devices that open a subscription where it would have been placed on one
that opens none - and failed there at its start. Other work - work VMs, test runs, CI checks - needs no subscription and
is never judged by it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.scheduler.health import DEVICE_REFUSALS

if TYPE_CHECKING:
    from agent_hub.agents.combinations import Combination
    from agent_hub.config import ModelCatalog
    from agent_hub.log.platform import PlatformState

Connection = psycopg.Connection[Any]

AUTO = "auto"
SUBSCRIPTION = "subscription"
SUBSCRIPTION_KINDS = (AUTO, SUBSCRIPTION)
"""The access preferences whose walk reaches a subscription (`agent_hub.models.access.plan`)."""
OWN_SUBSCRIPTION = "claude_subscription"
OWN_API_KEY = "anthropic_api_key"
"""The credential kinds of the owner's own subscription and API key of the first program
(`agent_hub.models.access.CREDENTIAL`); the second program's are those of its combination
(`Combination.credential_kind`)."""

API_KEY = "api_key"
PLATFORM = "platform"
SERVED = frozenset({SUBSCRIPTION, API_KEY})
"""The access kinds of the records a runner opens."""

_PREFERENCE = (
    "SELECT COALESCE(u.model_access, 'auto'), COALESCE(sc.agent_program, c.agent_program),"
    " COALESCE(sc.provider_family, c.provider_family), COALESCE(sc.access_kind, c.access_kind),"
    " COALESCE(COALESCE(s.agent_profile, t.agent_profile)->>'name' = %(orchestrator)s, false)"
    " AND t.handling IS DISTINCT FROM 'orchestrator' AND COALESCE(s.depth, 0) = 0, {bound}, {decided}, {named}"
    " FROM hub.task t"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.session s ON s.id = %(session)s::uuid"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = %(session)s::uuid"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id{joins} WHERE t.id = %(task)s"
)
"""The owner's access preference and the combination in effect: the session's own one before its task's, as the access
decision reads them (`agent_hub.models.access.PINNED_JOIN`); and whether the session is a main session whose effective
rights profile is the built-in `orchestrator` (`agent_hub.models.access.pool_org`: the innermost snapshot names it,
`agent_hub.profiles.store.effective`; a session that is not stored yet is the task's main session); then the provider
family the session is bound to, the model it is decided for, whether that one is required and the models named for it,
by the statements of the decision (`agent_hub.models.access.BOUND_FAMILY`, `DECIDED_MODEL`, `PROGRAM_MODELS`,
`BINDING_JOINS`; `_preference` puts them in).
Probes of primary keys alone."""
_OWNER_PREFERENCE = "SELECT COALESCE((SELECT model_access FROM hub.user_settings WHERE user_id = %s), 'auto')"
_OWN = "SELECT kind FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s) AND is_primary"
_CROSSING = (
    "SELECT COALESCE(u.fallback_own_to_dfx, false) OR COALESCE(t.model_consent, false)"
    " OR COALESCE(a.crossed, false)"
    " FROM (SELECT %(owner)s::uuid AS owner, %(task)s::uuid AS task, %(session)s::uuid AS session) x"
    " LEFT JOIN hub.user_settings u ON u.user_id = x.owner LEFT JOIN hub.task t ON t.id = x.task"
    " LEFT JOIN hub.session_access a ON a.session_id = x.session"
)
"""Whether a session of the owner may run on an organization's subscription beside an own one that may serve, as the
access decision lets it: by the owner's setting or the task's consent (`agent_hub.models.access.Settings.crossing`), or
as a session that keeps such a subscription (`hub.session_access.crossed`). Before the task or the session is stored
its part is no: three probes of primary keys."""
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
(`agent_runner.credentials.subscriptions.fetch`), an organization's primary record of the second program under
`<organization>:<kind>` (`agent_runner.credentials.cache.fetch`). A row of a device without an organization is read
through the index `audit_actor_at`."""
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


@dataclass(frozen=True)
class Walk:
    """The access a new session walks (`walked`): `kind` the owner's access preference or the access kind of the
    task's pinned combination, `pinned` that combination while the pin is in effect (None without one)."""

    kind: str
    pinned: Combination | None = None
    hosted: bool = False
    """The session is the main session of a hosted orchestrator (`_PREFERENCE`): in its owner's private organization
    the subscriptions of the owner's other organizations serve it (`_hosted`)."""
    allowed: frozenset[str] = SERVED
    """The access kinds of a runner's records that may serve the session: those its catalog allows a required model for,
    of the family the session is bound to (`_allowed`)."""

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
        relayed family. A hosted orchestrator's does whatever kind is preferred or pinned (`access.pooled`)."""
        wanted = self.hosted or (self.kind == SUBSCRIPTION and SUBSCRIPTION in self.allowed)
        wanted = wanted or (self.kind == AUTO and bool(self.allowed))
        return wanted and not (self.program is not None and self.program.relayed)

    def serving(self) -> Walk:
        """The walk of the subscriptions of its program that serve a hosted orchestrator, whatever kind is pinned."""
        pinned = None if self.pinned is None else replace(self.pinned, kind=SUBSCRIPTION)
        return Walk(SUBSCRIPTION, pinned, self.hosted, self.allowed)


@cache
def _preference() -> str:
    """`_PREFERENCE` with the decision's own statements of the session's family and model."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler

    return _PREFERENCE.format(
        bound=access.BOUND_FAMILY,
        decided=access.DECIDED_MODEL,
        named=access.PROGRAM_MODELS,
        joins=access.BINDING_JOINS,
    )


def _bound_kind(kind: str, family: str | None) -> str:
    """The access preference `kind` within the provider family a session is bound to, by the steps the decision walks
    then (`agent_hub.models.access.plan`)."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler

    steps = access.plan(kind, family)
    if family is None or kind in steps or not steps:
        return kind
    return AUTO if SUBSCRIPTION in steps else PLATFORM


def _allowed(catalog: ModelCatalog | None, family: str | None, model: str | None, *, required: bool) -> frozenset[str]:
    """`Walk.allowed` of a session of the first program, by the conditions of the decision
    (`agent_hub.models.access.Reader.serves`): the kinds of the provider family it is bound to whose catalog allows its
    required model."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler

    kinds = {kind for kind in SERVED if family is None or access.family_of(kind, family) == family}
    if required and catalog is not None:
        kinds = {kind for kind in kinds if model in catalog.allowed[kind]}
    return frozenset(kinds)


def walked(
    connection: Connection, task: UUID | str | None, owner: UUID | str, session: UUID | str | None = None
) -> Walk:
    """The access a session of `task` (or, before the task is stored, of `owner`) walks (`Walk`); `session`: the
    stored session that is placed, whose own combination holds before its task's (`_PREFERENCE`). The combination
    holds as the access decision holds it (`agent_hub.models.access.facts_of`: `pinning.effective` under the hub's
    switches - its access kind and family replace the owner's setting only while the pin is in effect), and so do the
    family a session is bound to and a model somebody chose (`_bound_kind`, `_allowed`), one its provider retired passed
    over as there (`access.running`): it bars no access. One statement, two for a task
    the hub does not know (yet)."""
    from agent_hub.agents import combinations, pinning  # noqa: PLC0415 - the agents area reaches the scheduler
    from agent_hub.features import OFF  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler
    from agent_hub.profiles.model import ORCHESTRATOR  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the settings module imports this area's core

    if task is not None:
        names = {"session": session, "task": task, "orchestrator": ORCHESTRATOR}
        row = connection.execute(_preference(), names).fetchone()
        if row is not None:
            known = settings.access()
            pinned = pinning.effective(
                combinations.find(row[1], row[2], row[3]), OFF if known is None else known.features
            ).combination
            if pinned is not None and pinned.further:
                return Walk(pinned.kind, pinned, bool(row[4]))  # the catalog names no model of it (`Reader.serves`)
            family = row[5] if pinned is None else pinned.family
            kind = _bound_kind(str(row[0]), family) if pinned is None else pinned.kind
            catalog = None if known is None else known.catalog
            model, required = access.running(catalog, (row[6], bool(row[7])), row[8], row[5])
            return Walk(kind, pinned, bool(row[4]), _allowed(catalog, family, model, required=required))
    found = connection.execute(_OWNER_PREFERENCE, (owner,)).fetchone()
    return Walk("" if found is None else str(found[0]))


@dataclass(frozen=True)
class Subscriptions:
    """What a session of an organization's owner may run on (module docstring): the released records with their
    owners, the owner's own subscription and the owner's own API key (None without such a record, the API key also
    for a session that does not walk `auto`)."""

    released: tuple[tuple[str, str], ...]
    """`(record ID, owner ID)` of each record of an organization or released for one that the session may run on."""
    own: str | None
    """The session owner's ID when the owner holds an own subscription of the walk's family."""
    api_key: str | None = None
    """The session owner's ID when the owner holds an own API key and the session walks `auto`."""
    served: Mapping[str, frozenset[str]] | None = None
    """By device, the records of `released` the session may run on there, where the devices differ: by the
    organizations the one rule serves on a device for an admin's private organization
    (`agent_hub.subscriptions.shared.admin_orgs_by_device`), by whether its runner opens further records of the
    second program, and by whether it is a platform device, which the operator's pool reaches alone. None when every
    released record counts on every device."""
    family: str | None = None
    """The family of the owner's own record (`own`): None for the first program's, else the pinned further family,
    under whose key the record's limits are kept (`agent_hub.models.limits.own_key`)."""
    own_kind: str = OWN_SUBSCRIPTION
    """The credential kind of the owner's own record (`own`)."""
    fetched: Mapping[str, str] = field(default_factory=dict)
    """By record of `released` that a runner also fetches by its owner and kind, that target (`<owner>:<kind>`)."""
    hosted: frozenset[str] = frozenset()
    """The devices on which an organization's subscriptions serve a hosted orchestrator (`_hosted`): its owner's own
    accesses never serve it there."""
    unneeded: frozenset[str] = frozenset()
    """The devices on which the session needs no subscription: a hosted orchestrator whose owner prefers, or whose task
    is pinned to, another access, where no organization serves it."""
    given_up: frozenset[str] = frozenset()
    """The devices on which the owner's own subscription (`own`) gives way to an organization's of the same account
    (`_own_yields`): it serves no session there."""

    def owners(self) -> set[str]:
        found = {owner for _record, owner in self.released}
        return found | {owner for owner in (self.own, self.api_key) if owner is not None}

    def counts(self, device: str, record: str) -> bool:
        """The released record `record` may serve the session on `device` (`served`)."""
        return self.served is None or record in self.served.get(device, frozenset())

    def targets(self) -> list[tuple[str, str]]:
        """`(target, record)` of every name a runner refuses a fetch of a released record under (`_REJECTED`)."""
        return [(record, record) for record, _owner in self.released] + [
            (target, record) for record, target in self.fetched.items()
        ]

    def own_keys(self) -> list[tuple[str, str, str]]:
        """`(key, owner, kind)` of the owner's own accesses: the key their limits are kept under
        (`agent_hub.models.limits.own_key`, `own_api_key`) and the credential kind of the record."""
        from agent_hub.models import limits  # noqa: PLC0415 - the models area imports the scheduler

        found = [] if self.own is None else [(limits.own_key(self.own, self.family), self.own, self.own_kind)]
        if self.api_key is not None:
            found.append((limits.own_api_key(self.api_key), self.api_key, OWN_API_KEY))
        return found


def _own_yields(
    connection: Connection, asked: _Session, walk: Walk, devices: Sequence[str] | None, now: datetime
) -> frozenset[str] | None:
    """Those of `devices` on which the own subscription the session's owner holds serves no session, though it serves
    on the others; None when it serves on none. By the rules of the access decision (`agent_hub.models.access`), the
    same for both agent programs: one its provider refused or that needs a login serves nowhere (`own_refusal`), and
    one whose account already is a subscription of an organization of the owner gives way on the devices that open that
    record (`agent_hub.subscriptions.opening`). Without `devices` (None) it serves nowhere when it gives way on every
    device of the organization that opens it."""
    from agent_hub.models import access, limits  # noqa: PLC0415 - the models area imports the scheduler
    from agent_hub.subscriptions import opening  # noqa: PLC0415 - its imports reach the scheduler

    person = UUID(str(asked.owner))
    family = _family(walk)
    key = limits.own_key(str(person), family)
    held = limits.active(connection, [key], now).get(key, [])
    if access.own_refusal(connection, person, held, walk.own_kind) is not None:
        return None
    if devices is None:
        found = opening.yields_in(connection, person, family, asked.org, lambda: asked.platform, private=asked.private)
        return None if found.everywhere else frozenset()
    yields = opening.yields_on(
        connection, person, family, devices, lambda: asked.platform, org=asked.org, private=asked.private
    )
    return None if yields and yields.issuperset(devices) else yields


def paid_barred(
    connection: Connection,
    owner: UUID | str,
    walk: Walk,
    org: UUID | str,
    platform: Callable[[], PlatformState | None],
    *,
    private: bool,
) -> bool:
    """Whether an own subscription bars the paid DFX access for a session of `owner` that is not stored yet, by the
    rule of the access walk (`agent_hub.models.access.barred`): without the owner's setting to cross, also one its
    provider refused or that needs a login, which bars nothing else. One that gives way to an organization's
    subscription of its account wherever a session of `org` could run on it is none the owner has
    (`agent_hub.subscriptions.opening.yields_in`, asked with the verified state `platform` reads and
    the switch `admin_private_accesses`, `private`). The owner's other records of the own sessions (`shared.own_used`)
    bar like the marked one, while a device of `org` takes them. One the owner logged out of bars it whatever its agent
    program (`agent_hub.models.access.logged_out`)."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler
    from agent_hub.subscriptions import opening, shared  # noqa: PLC0415 - their imports reach the scheduler

    if _crosses(connection, owner, task=None, session=None):
        return False
    person = UUID(str(owner))
    marked = connection.execute(_OWN, (owner, [walk.own_kind])).fetchone() is not None
    if marked and not opening.yields_in(connection, person, _family(walk), org, platform, private=private).everywhere:
        return True
    if access.logged_out(connection, person):
        return True
    return access.own_held(connection, person, walk.own_kind, platform) and shared.own_startable(connection, org)


def _crosses(connection: Connection, owner: UUID | str, *, task: UUID | str | None, session: UUID | str | None) -> bool:
    """Whether a session of `owner` may run on an organization's subscription beside an own access (`_CROSSING`)."""
    row = connection.execute(_CROSSING, {"owner": owner, "task": task, "session": session}).fetchone()
    return row is not None and bool(row[0])


@dataclass(frozen=True)
class _Record:
    """A record sessions of the organizations `orgs` may run on (`_records`)."""

    id: str
    owner: str
    orgs: frozenset[str]
    pooled: frozenset[str] = frozenset()
    """The organizations the operator's pool reaches it for besides `orgs`: on a platform device alone."""
    needs: str | None = None
    """The device feature a runner needs to open it (`shared.Release.needs`), None for a record every one opens."""
    fetched: str | None = None
    """The target a runner refuses a fetch of it under besides its ID (`Subscriptions.fetched`)."""
    login: bool = True
    """Its owner did not log out of it (`_hosted`)."""


def _records(
    connection: Connection,
    orgs: Sequence[str],
    walk: Walk,
    platform: PlatformState | None,
    admin: Sequence[str] = (),
) -> list[_Record]:
    """The records of the walk's family that the organizations `orgs` offer a session (module docstring): the session's
    own one, or those that may serve a hosted orchestrator. `admin`: the organizations a private organization, then the
    only one of `orgs`, is served for; their records are included. For the first program one statement, for the second
    one per organization for its own records, one for those persons released and, only with `admin`, two bounded ones.
    `platform`: the verified platform state, without which the operator's pool releases nothing."""
    from agent_hub.device.features import PROGRAM_RECORDS  # noqa: PLC0415 - kept beside the other lazy imports
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    def released(item: shared.Release) -> _Record:
        pooled = frozenset(item.pooled)
        return _Record(str(item.id), str(item.owner), frozenset(item.named), pooled=pooled, needs=item.needs())

    everyone, private = [*orgs, *admin], orgs[0] if admin else None
    if walk.program is None:
        releases = shared.released_in(connection, everyone, platform, kinds=shared.walk_kinds(), private=private)
        return [released(item) for item in releases]
    kind = walk.own_kind

    def held(record: object, holder: str, primary: bool) -> _Record:
        target, needs = (f"{holder}:{kind}", None) if primary else (None, PROGRAM_RECORDS)
        return _Record(str(record), holder, frozenset((holder,)), needs=needs, fetched=target)

    found = [held(record, org, primary) for org in orgs for record, primary in shared.org_held(connection, org, kind)]
    if admin:
        primaries = shared.admin_records(connection, orgs[0], admin, kind)
        found += [held(record, holder, True) for holder, record in sorted(primaries.items())]
        further = shared.admin_further(connection, orgs[0], admin, kind)
        found += [held(record, holder, False) for holder in sorted(further) for record in further[holder]]
    return found + [released(item) for item in shared.lent(connection, everyone, platform, kind, private=private)]


_TAKES = (
    "SELECT id::text, ARRAY(SELECT f FROM unnest(features) f WHERE f = ANY(%s::text[]))"
    " FROM hub.device WHERE id = ANY(%s::uuid[])"
)
"""Which of some features each candidate's runner announced: the condition of the decision's `Facts.takes_further` and
`Facts.takes_lent` (`agent_hub.models.access.SESSION`), read by the primary key of `hub.device`."""


def _taking(connection: Connection, devices: Sequence[str], features: Collection[str]) -> dict[str, frozenset[str]]:
    """By device of `devices`, those of `features` its runner announced (`_TAKES`)."""
    rows = connection.execute(_TAKES, (sorted(features), list(devices))).fetchall()
    return {str(device): frozenset(found) for device, found in rows}


_PLATFORM_DEVICES = "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'platform'"
"""The platform devices among the candidates: the operator's pool reaches a session there alone, as the decision reads
the platform state only for one (`agent_hub.models.access.Facts.platform`)."""


def _on_platform(connection: Connection, devices: Iterable[str]) -> set[str]:
    """The platform devices among `devices` (`_PLATFORM_DEVICES`)."""
    return {str(row[0]) for row in connection.execute(_PLATFORM_DEVICES, (list(devices),)).fetchall()}


@dataclass(frozen=True)
class _Judged:
    """Released records with where each verifies by the hub's verdict (`_judged`)."""

    records: list[_Record]
    """Those that verify on some device asked for."""
    platform: frozenset[str] = frozenset()
    """The platform devices among the devices asked for."""
    there: frozenset[str] = frozenset()
    """The IDs of the records that verify with the platform state: they serve on `platform`."""
    elsewhere: frozenset[str] = frozenset()
    """The IDs of the records that verify without it: they serve on every other device."""
    differ: bool = False
    """The devices are of both kinds and the verdicts differ."""


def _judged(
    connection: Connection,
    records: Sequence[_Record],
    walk: Walk,
    platform: PlatformState | None,
    devices: Sequence[str] | None,
) -> _Judged:
    """Those of `records` the decision would take on a device of `devices` by the hub's verdict: on a platform device by
    the verified platform state, whose excluded devices are no writers, on every other device without it
    (`agent_hub.models.access.Facts.platform`) - so a record only the operator's pool releases is asked for the platform
    devices alone (`agent_hub.subscriptions.verdict.where`). Without `devices` (a view) a record of either verdict
    counts."""
    from agent_hub.subscriptions import verdict  # noqa: PLC0415 - its imports reach the scheduler

    if not records:
        return _Judged([])
    on: frozenset[str] = frozenset()
    if platform is not None and devices is not None:
        on = frozenset(_on_platform(connection, devices))

    def verified(state: PlatformState | None) -> dict[str, _Record]:
        asked = [record for record in records if record.orgs or state is not None]
        return {record.id: record for record in _verified(connection, asked, walk, state)}

    kinds = {True, False} if devices is None else {device in on for device in devices}
    found = verdict.where(verified, platform, kinds)
    there, elsewhere = (
        frozenset(name for name, (_record, at) in found.items() if at.on(kind)) for kind in (True, False)
    )
    kept = [record for record in records if record.id in found]
    return _Judged(kept, on, there, elsewhere, differ=len(kinds) > 1 and there != elsewhere)


def _by_device(
    connection: Connection,
    org: str,
    judged: _Judged,
    devices: Sequence[str],
    served: Mapping[str, tuple[str, ...]],
) -> dict[str, frozenset[str]] | None:
    """`Subscriptions.served`: by device of `devices`, the records the session may run on there - those of `org` and
    of the organizations `served` there, one that needs a feature only where the runner announced it, one of the
    operator's pool only on a platform device, each only where it verifies (`_Judged`). None when the devices do not
    differ. The features are read only when there is such a record, and each distinct set is built once: the candidates
    share few."""
    records, platform = judged.records, judged.platform
    needed = {record.needs for record in records if record.needs is not None}
    pooled = any(record.pooled for record in records)
    if not served and not needed and not pooled and not judged.differ:
        return None
    taking = _taking(connection, devices, needed) if needed else {}
    sets: dict[tuple[tuple[str, ...], frozenset[str], bool], frozenset[str]] = {}
    found: dict[str, frozenset[str]] = {}
    for device in devices:
        key = (served.get(device, ()), taking.get(device, frozenset()), device in platform)
        if key not in sets:
            orgs = {org, *key[0]}
            sets[key] = frozenset(
                record.id
                for record in records
                if (record.needs is None or record.needs in key[1])
                and record.id in (judged.there if key[2] else judged.elsewhere)
                and not orgs.isdisjoint(record.orgs | record.pooled if key[2] else record.orgs)
            )
        found[device] = sets[key]
    return found


def _hosted(
    connection: Connection,
    org: str,
    owner: UUID | str,
    walk: Walk,
    devices: Sequence[str],
    *,
    platform: PlatformState | None,
) -> tuple[list[_Record], dict[str, frozenset[str]]]:
    """What serves a hosted orchestrator of `owner` in `org` (module docstring): the records, and by device of `devices`
    those of the one organization that serves it there (`access.pool_org`); a device where none serves is left out. The
    platform devices are judged with the verified platform state and the others without it, as the decision reads it
    (`agent_hub.models.access.Facts.platform`): the operator's pool and the verdict of a record follow from it. One
    statement tells which of all records hold a login (`agent_hub.credentials.records.with_login`)."""
    from agent_hub.credentials.records import with_login  # noqa: PLC0415 - its imports reach the scheduler
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler

    orgs = access.orchestrator_orgs(connection, org, owner, devices)
    on = _on_platform(connection, orgs) if orgs and platform is not None else set()
    judged: list[tuple[dict[str, list[str]], list[_Record]]] = []
    for state, group in ((platform, sorted(on)), (None, sorted(orgs.keys() - on))):
        if not group:
            continue
        asked = {device: [str(serving) for serving in orgs[device]] for device in group}
        names = sorted({name for serving in asked.values() for name in serving})
        judged.append((asked, _verified(connection, _records(connection, names, walk, state), walk, state)))
    logins = with_login(connection, {UUID(record.id) for _asked, found in judged for record in found})
    records: dict[str, _Record] = {}
    served: dict[str, frozenset[str]] = {}
    for asked, found in judged:
        told = [replace(record, login=UUID(record.id) in logins) for record in found]
        for device, ids in _serving(connection, asked, told).items():
            served[device] = ids
            records |= {record.id: record for record in told if record.id in ids}
    return list(records.values()), served


def hosted_records(
    connection: Connection,
    org: UUID | str,
    owner: UUID | str,
    walk: Walk,
    devices: Sequence[str],
    *,
    platform: PlatformState | None,
) -> dict[str, frozenset[str]]:
    """By device of `devices`, the records of the walk's program a hosted orchestrator of `owner` in `org` may run on
    there: those of the one organization that serves it on that device (`_hosted`), only the ones the device opens
    itself. A device where no organization serves is left out. Each device is judged alone, by its own organizations,
    features and platform state, so nothing one device has counts for another; the number of statements does not grow
    with the devices (`agent_hub.sessions.model_kinds.pooled`)."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler

    records, served = _hosted(connection, str(org), owner, walk.serving(), devices, platform=platform)
    if not served:
        return {}
    opens = owners_by_device(connection, served, {record.owner for record in records})
    return {
        device: frozenset(
            record.id for record in records if record.id in ids and record.owner in opens.get(device, set())
        )
        for device, ids in served.items()
    }


def _verified(
    connection: Connection, records: Sequence[_Record], walk: Walk, platform: PlatformState | None
) -> list[_Record]:
    """Those of `records` that verify by the hub's verdict, as the decision's reads judge them
    (`agent_hub.models.access._shared`)."""
    from agent_hub.subscriptions import summary, verdict  # noqa: PLC0415 - their imports reach the scheduler

    pairs = [(UUID(record.id), UUID(record.owner)) for record in records]
    judged = verdict.of_records(connection, pairs, platform, kinds=(walk.own_kind,))
    return [record for record in records if judged.get(UUID(record.id)) == summary.VERIFIED]


def _serving(
    connection: Connection, asked: Mapping[str, Sequence[str]], records: Sequence[_Record]
) -> dict[str, frozenset[str]]:
    """By device of `asked`, the records of the first of its organizations with one that holds a login and the device
    may open, only while none has one those of the first with a logged-out one (`access.pool_org`); a device without
    such an organization is left out. A record that needs a feature counts only where the runner announced it
    (`_TAKES`)."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler

    opens = owners_by_device(connection, asked, {record.owner for record in records})
    needed = {record.needs for record in records if record.needs is not None}
    taking = _taking(connection, list(asked), needed) if needed else {}
    found: dict[str, frozenset[str]] = {}
    for device, orgs in asked.items():
        takes = taking.get(device, frozenset())
        usable = [record for record in records if record.needs is None or record.needs in takes]
        for org in orgs:
            held = [record for record in usable if org in record.orgs | record.pooled]
            opened = [record.login for record in held if record.owner in opens.get(device, set())]
            if any(opened) or (opened and device not in found):
                found[device] = frozenset(record.id for record in held)
            if any(opened):
                break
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
    platform: PlatformState | None = None,
) -> Subscriptions:
    """What a session of `owner` in `org` that walks `walk` may run on (module docstring), by device of `devices`
    where they differ (`_by_device`): one path for both agent programs. `private`: `org` is private and the switch
    `admin_private_accesses` of the configuration the hub bound is on (`agent_hub.scheduler.settings.access`, as the
    decision reads it, never the configuration of the route or job that places), so the organizations the one rule
    serves on each device count as well (`agent_hub.subscriptions.shared.admin_orgs_by_device`). `platform`: the
    verified platform state, by which the operator's pool counts for either program (None: it does not) and the
    released records are judged for the platform devices (`_judged`).

    While `owner` has an own access of the walk - a subscription that may serve at `now` (`_own_yields`), for `auto`
    also an API key - and the session may not cross (`_crosses`, by the setting of `owner`, the consent of `task` and
    the order of `session`, each None before it is stored), the own accesses are all the session may run on, except on
    the devices where an own subscription gives way (`Subscriptions.given_up`) and no API key is held. An own
    subscription that serves no session counts only for a placement that has nothing else to judge a device by.

    A hosted orchestrator (`Walk.hosted`) is judged by the organization that serves it on each device (`_hosted`), and
    as every other session on the devices where none does.

    Without `devices` (None, a view that knows no device: `agent_hub.release.canary.access`) a record counts when one
    device of `org` could open it: the same device serves the organization that offers it, announced the feature it
    needs, is a platform device where the operator's pool alone releases it, is of the kind the record verifies for and
    opens its owner's credentials (`_opened`); for a pinned walk only while it holds a login, as the decision leaves out
    one its owner logged out of (`agent_hub.credentials.records.with_login`). `private` is then the switch
    of the view's configuration alone: the rule itself reads whether `org` is private, and serves the organizations some
    device of it acts in (`shared.serving`)."""
    wanted = None if devices is None else [str(device) for device in devices]
    session_of = _Session(str(org), owner, private, task, session, platform)
    if wanted is None or not walk.hosted:
        return _ordinary(connection, session_of, walk, wanted, now)
    records, served = _hosted(connection, session_of.org, owner, walk.serving(), wanted, platform=platform)
    if SUBSCRIPTION not in walk.allowed:  # an organization serves it there, whose subscriptions run not its model
        records, served = [], dict.fromkeys(served, frozenset())
    if logins := frozenset(record.id for record in records if record.login):
        # a device that opens only logged-out ones lacks one while a login serves the session on another
        served = {device: ids & logins for device, ids in served.items()}
    rest = [device for device in wanted if device not in served]
    judged = walk.kind in SUBSCRIPTION_KINDS
    if not served:
        return _ordinary(connection, session_of, walk, wanted, now) if judged else Subscriptions((), None)
    other = Subscriptions((), None)
    if rest and judged:
        other = _ordinary(connection, session_of, walk, rest, now, alone=False)
    everywhere = frozenset(record for record, _owner in other.released)
    beside = {device: everywhere if other.served is None else other.served[device] for device in rest}
    return replace(
        other,
        released=tuple(dict.fromkeys([*((record.id, record.owner) for record in records), *other.released])),
        served={**served, **beside},
        fetched={**other.fetched, **_fetched(records)},
        hosted=frozenset(served),
        unneeded=frozenset() if judged else frozenset(rest),
    )


@dataclass(frozen=True)
class _Session:
    """The session `subscriptions` is asked for: the parameters of that function."""

    org: str
    owner: UUID | str
    private: bool
    task: UUID | str | None
    session: UUID | str | None
    platform: PlatformState | None


def _fetched(records: Iterable[_Record]) -> dict[str, str]:
    """`Subscriptions.fetched` of `records`."""
    return {record.id: record.fetched for record in records if record.fetched is not None}


def _opened(connection: Connection, asked: _Session, judged: _Judged, admin: Sequence[str]) -> list[_Record]:
    """The records of `judged` one device could open for a view that knows no device (`subscriptions`). One that the
    session's organization offers, that needs no feature and that verifies on both kinds of devices counts without a
    device. For every other one the devices where sessions of the organization run (`shared.session_devices`) are judged
    one by one, as the placement judges its candidates (`_by_device`, `lacking`): the same device serves the
    organization that offers the record (`admin`: those besides the session's own one that some device serves),
    announced the feature the record needs, is a platform device where only the operator's pool releases it, is of the
    kind the record verifies for, and opens the credentials of its owner. A fixed number of statements however many
    records and devices there are, none when every record counts without a device."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    everywhere = judged.there & judged.elsewhere
    counted = {
        record.id
        for record in judged.records
        if record.needs is None and asked.org in record.orgs and record.id in everywhere
    }
    if len(counted) < len(judged.records):
        devices = shared.session_devices(connection, asked.org)
        served = shared.admin_orgs_by_device(connection, asked.org, asked.owner, devices, on=True) if admin else {}
        on = frozenset(_on_platform(connection, devices)) if asked.platform is not None else frozenset[str]()
        each = _by_device(connection, asked.org, replace(judged, platform=on, differ=True), devices, served) or {}
        opens = owners_by_device(connection, devices, {record.owner for record in judged.records})
        counted.update(
            record.id
            for device, ids in each.items()
            for record in judged.records
            if record.id in ids and record.owner in opens.get(device, set())
        )
    return [record for record in judged.records if record.id in counted]


def _ordinary(
    connection: Connection,
    asked: _Session,
    walk: Walk,
    devices: Sequence[str] | None,
    now: datetime,
    *,
    alone: bool = True,
) -> Subscriptions:
    """`subscriptions` by the walk of every session, for `devices` (None: a view that knows no device). `alone`: there
    are no other candidates to judge these by; beside devices where an organization serves a hosted orchestrator, an own
    subscription that serves no session counts for nothing."""
    kinds = {str(row[0]) for row in connection.execute(_OWN, (asked.owner, [walk.own_kind, OWN_API_KEY])).fetchall()}
    own = str(asked.owner) if walk.own_kind in kinds else None
    held = walk.kind == AUTO and OWN_API_KEY in kinds
    api_key = str(asked.owner) if held and API_KEY in walk.allowed else None
    found = Subscriptions((), None, api_key, family=_family(walk), own_kind=walk.own_kind)
    if SUBSCRIPTION not in walk.allowed:
        return found
    yields = None if own is None else _own_yields(connection, asked, walk, devices, now)
    serves, given_up = yields is not None, yields or frozenset()
    found = replace(found, own=own if serves else None, given_up=given_up)
    # an own access bars the organizations' records whatever model it serves (`access.walk`)
    barred = (serves or held) and not _crosses(connection, asked.owner, task=asked.task, session=asked.session)
    if not barred or (given_up and not held):
        found = _released(connection, asked, walk, devices, found, own=own, alone=alone, held=held, barred=barred)
    return _with_own(connection, asked, walk, devices, found, serves=serves, now=now)


def _family(walk: Walk) -> str | None:
    """`Subscriptions.family` of a walk."""
    return None if walk.program is None else walk.program.family


def _released(
    connection: Connection,
    asked: _Session,
    walk: Walk,
    devices: Sequence[str] | None,
    found: Subscriptions,
    *,
    own: str | None,
    alone: bool,
    held: bool,
    barred: bool,
) -> Subscriptions:
    """`found`, what the owner's own accesses alone give, with the organizations' records beside them. `own`: the owner
    while there is a marked record, also one that serves no session (`_ordinary`); `held`: there is an own API key;
    `barred`: the marked record bars the organizations' where it serves, so they count only where it gives way."""
    from agent_hub.credentials.records import with_login  # noqa: PLC0415 - its imports reach the scheduler
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach the scheduler

    served: dict[str, tuple[str, ...]] = {}
    if devices is None:
        union = shared.serving(connection, asked.org, asked.owner, on=asked.private)[1:]
    else:
        if asked.private:
            served = shared.admin_orgs_by_device(connection, asked.org, asked.owner, devices, on=True)
        union = sorted({admin for orgs in served.values() for admin in orgs})
    offered = _records(connection, [asked.org], walk, asked.platform, union)
    judged = _judged(connection, offered, walk, asked.platform, devices)
    records = judged.records
    if devices is None:
        records = _opened(connection, asked, judged, union)
        if walk.pinned is not None:  # it has no paid access behind them (`agent_hub.models.access.Scope.unpaid`)
            logins = with_login(connection, {UUID(record.id) for record in records})
            records = [record for record in records if UUID(record.id) in logins]
    if found.own is None and (not alone or devices is None or records or held):
        own = None
    by_device = None if devices is None else _by_device(connection, asked.org, judged, devices, served)
    if barred and devices is not None:
        ids = frozenset(record.id for record in records)
        on = dict.fromkeys(devices, ids) if by_device is None else by_device
        by_device = {device: on[device] if device in found.given_up else frozenset() for device in devices}
    return replace(
        found,
        released=tuple((record.id, record.owner) for record in records),
        own=own,
        served=by_device,
        fetched=_fetched(records),
    )


def _with_own(
    connection: Connection,
    asked: _Session,
    walk: Walk,
    devices: Sequence[str] | None,
    found: Subscriptions,
    *,
    serves: bool,
    now: datetime,
) -> Subscriptions:
    """`found` with the records the owner uses for the own sessions besides the marked one (module docstring), on the
    devices that take them and on whose kind each verifies (`verdict.where`, as `_judged`); there the organizations'
    records count only for a session that may cross. A marked record that serves no session (not `serves`) counts for
    nothing beside them. A view (no `devices`) judges the devices the organization's sessions run on. One statement
    without such a record."""
    from agent_hub.models import access  # noqa: PLC0415 - the models area imports the scheduler
    from agent_hub.subscriptions import shared, verdict  # noqa: PLC0415 - its imports reach the scheduler

    person = UUID(str(asked.owner))
    if not shared.own_used(connection, [person], (walk.own_kind,)):
        return found
    judged = shared.session_devices(connection, asked.org) if devices is None else devices
    takers = shared.takes_own(connection, judged) if judged else set()
    if not takers:
        return found
    on = _on_platform(connection, takers) if asked.platform is not None else set[str]()

    def serving(state: PlatformState | None) -> dict[str, str]:
        given = access.own_serving(connection, person, walk.own_kind, platform=state, now=now)
        return {str(release.id): str(release.owner) for release in given}

    held = verdict.where(serving, asked.platform, {device in on for device in takers})
    if not held:
        return found
    mine = tuple((name, owner) for name, (owner, _at) in held.items())
    crosses = _crosses(connection, asked.owner, task=asked.task, session=asked.session)
    own = found.own if serves else None
    if devices is None:
        beside = found.released if crosses else ()
        return replace(found, released=tuple(dict.fromkeys([*mine, *beside])), own=own)
    by_kind = {kind: frozenset(name for name, (_owner, at) in held.items() if at.on(kind)) for kind in (True, False)}
    everywhere = frozenset(record for record, _ in found.released)
    served: dict[str, frozenset[str]] = {}
    for device in devices:
        others = everywhere if found.served is None else found.served.get(device, frozenset())
        ids = by_kind[device in on] if device in takers else frozenset[str]()
        served[device] = ids if ids and not crosses else ids | others
    return replace(found, released=tuple(dict.fromkeys([*mine, *found.released])), own=own, served=served)


def refusals(connection: Connection, statement: str, params: dict[str, Any]) -> set[tuple[str, str]]:
    """`(device, key)` of one of the refusal reads (`_ORDERED`, `_REJECTED`, `_OWN_REFUSED`). Never prepared
    (`prepare=False`, as `agent_hub.prflow.view.read`): psycopg sends the statement unnamed, which PostgreSQL always
    plans with the values of the call. A prepared `_REJECTED` took a generic plan from its sixth call: 2 ms with the
    values, 34 ms generic, at the volume of `tests/platform/hub/scheduler/test_reach_timing.py` (Review 1 of #1992 at
    7b2fefb2)."""
    return {(str(row[0]), str(row[1])) for row in connection.execute(statement, params, prepare=False).fetchall()}


def lacking(connection: Connection, devices: Collection[str], found: Subscriptions, now: datetime) -> set[str]:
    """The devices among `devices` that open none of `found` (module docstring); empty when there is nothing to
    open and no device where the session needs none."""
    from agent_hub.credentials.eligibility import owners_by_device  # noqa: PLC0415 - eligibility reaches the scheduler

    wanted = sorted(set(devices))
    own = found.own_keys()
    if not wanted or (not found.released and not own and not found.unneeded):
        return set()
    opens = owners_by_device(connection, wanted, found.owners())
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
            "owner": own[0][1],
            "keys": [key for key, _owner, _kind in own],
            "kinds": [kind for _key, _owner, kind in own],
        }
        refused |= refusals(connection, _OWN_REFUSED, mine)

    def opened(device: str, owner: str) -> bool:
        return owner in opens.get(device, set())

    def reaches(device: str) -> bool:
        if device in found.unneeded or any(
            found.counts(device, record) and opened(device, owner) and (device, record) not in refused
            for record, owner in found.released
        ):
            return True
        if device in found.hosted:
            return False  # its owner's own accesses never serve a hosted orchestrator there
        return any(
            opened(device, owner)
            and (device, key) not in refused
            and not (kind == found.own_kind and device in found.given_up)
            for key, owner, kind in own
        )

    return {device for device in wanted if not reaches(device)}
