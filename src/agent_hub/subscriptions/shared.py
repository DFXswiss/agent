"""The one rule which further subscriptions sessions may use (ADR-788, amends ADR-754 and ADR-703 section 1; 03-api.md
sections 4.8 and 6.1), and the subscriptions of other owners that the caller's sessions may use (ADR-703): the scope of
`shared` in `GET /v1/me/subscriptions` (`agent_hub.subscriptions.usage.shared_rows`) and of the rows with the source
`shared` the figures of `GET /v1/me/subscriptions/summary` count (`agent_hub.subscriptions.summary`).

- `released_in(connection, orgs, platform, kinds=...)`: **the rule** (ADR-788 section 1), one for the subscriptions of
  both programs (`KINDS`, owner order of 2026-12-27). Every record but a person's primary one whose use mirror
  (`hub.subscription_use`, ADR-090 section 3) names one of the organizations `orgs` that its owner is an active member
  of or is (`named`), or puts it into the operator's pool while its owner holds the platform role `operator` and the
  verified platform log grants the operator's subscriptions to one of `orgs` (ADR-079; `pooled`: those organizations).
  Newest change first, then ID descending. The list asks it with the caller's organizations (`usable_by`), the device
  state with the device's (`store.shared_for`, `GET /v1/device/state` `subscriptions.shared`, the placement input of the
  runner), the model picker with the one organization of a task (`agent_hub.models.choice.shared_with`); `OWNER_IN_ORG`
  is its membership condition for the set queries of `agent_hub.subscriptions.accounts`. No caller adds or drops a
  condition of its own, so the subscriptions a session of an organization is placed on are exactly those the list shows
  its members through that organization. The runner still checks the sealed use on top (ADR-090 section 3): the hub can
  only narrow it. Each `Release` names its `kind`, and every caller names the `kinds` it takes: a list shows both
  programs (`KINDS`), a reader that gives a record to a session asks for the kind of that session's program alone, so no
  release ever reaches a session of the other one. A subscription of the second program an organization owns serves
  that organization from the moment it is the organization's: the database writes its mirror (the triggers
  `credential_org_use_insert` and `credential_org_use_move`). One of the first program does so by the use the client or
  the login seals into it, which the hub mirrors: a runner from before 2026-12-27 refuses one that names none. An
  admin's `use` replaces either.
- `usable_by(connection, user, platform)`: the rule over the organizations the caller is an active member of
  (`agent_hub.orgs.logs.member_orgs`), without the caller's own records (they are listed as such), newest change
  first, then ID descending - every one, never cut (ADR-788 section 2 l: what a session may be placed on is shown;
  the page windows the list, ADR-086 section 2 as amended). The set is complete by design like the membership of an
  organization: it grows only with releases, each an explicit act of an owner who is an active member, and with the
  subscriptions those organizations own (ADR-1892), and no count
  bounds it. `SHARED_ANSWER` is the most one answer of the list and of the summary holds within the 8 MiB the signed
  clients accept (the contracts' bound); a caller above it is logged (`subscriptions_shared_over_answer`), never cut -
  the list must then be paged (ADR-788 consequences). `via()`: whether the pool counts for the caller
  and, for a person's subscription, the organizations the use names that the caller and the owner are both active
  members of, sorted - never another organization of the owner -, for one an organization owns that organization;
  `workspace()` (ADR-896): the caller's organizations whose sessions may use it, named or through the pool.
  `owner_shown()` (ADR-754, ADR-1892): the owner's ID while one of those organizations makes it usable - a person's
  user ID, whose member name the caller reads in that organization anyway, or, for a subscription an organization
  owns, that organization's ID, which no member has -, none when only the pool does (the operator's pool stays
  without owner). `Shared.kind` names the program of each.
- `own_used(connection, owner, kind)`: **the own sessions as a use** (ADR-1882, "Built: the own sessions as a use"): the
  records of a person besides the marked one whose use names the person itself (`SERVES_OWNER`), exactly as the use of
  an organization's record names that organization. They serve every session of that person, in whatever organization,
  and nobody else's: no reading of the rule asks for a person's ID, and `own_used` reads the person's records alone. A
  session gets one only on a device `takes_own` holds for (`agent_hub.models.access`).
- `without_device(reading)`: a reading as somebody who is not the owner sees it, without the measuring device.
- `admin_orgs(connection, org, owner, on=...)` (ADR-1907, amends ADR-788 section 1): **the organizations an admin's
  private organization is served for besides itself**. While the switch `admin_private_accesses` is on (`on`, read
  by the caller from its own configuration - the request's, the job's, or the one the decision was bound with), for a
  private organization `org` whose only active user member is `owner`: every other organization `owner` is an active
  admin of now, sorted - read from the membership rows at every call, never cached, so a lost admin role ends it for
  the next selection. Three readings, by what the caller needs: with `device` (the decision of a session,
  `agent_hub.models.access.admin_served`) only the organizations that device acts in with an assigned workgroup while
  its runner - and for a device of the central relay every executor of it - announced `model.admin_private`
  (`ON_DEVICE`, `ASSIGNED`, `RELAY_ADMITS`); without a device (the views of `org`: the model picker
  `agent_hub.models.choice`, the quotas `agent_hub.models.quotas`, and through `serving` the default access kind and
  the explanation) only those at least one device assigned to a workgroup of `org` meets that for (`ON_ORG_DEVICE`,
  `IN_PRIVATE`), so no view promises an organization no decision could place a session on; with `devices` false (the
  accounting of a use the hub already ordered, `agent_hub.subscriptions.outbox` and `tokens`) the rule alone, whatever
  the devices are now (ADR-1907 section 5). Empty for every other organization, for an owner who is no admin anywhere,
  and while the switch is off. `serving(connection, org, owner, on=...)` is `org` and the organizations of the reading
  without a device: whose releases (`released_in`) and whose operator's pool a view of `org` counts - the default
  access kind (`agent_hub.agents.defaults`) and the explanation of a decision (`agent_hub.models.explain`) ask it.
  `admin_orgs_by_device` is the reading with a device for many devices at once, in one statement
  (`ADMIN_ORGS_BY_DEVICE`, the same `ON_DEVICE`): the placement of a new session asks it for every candidate device
  (`agent_hub.scheduler.reach.subscriptions`), with the volume bound counted once over the union of the devices'
  sets (`withheld_sets`), so it prefers a device on which the decision finds an access by the same rule (#2397).
  `admin_orgs_of` reads the same as the reading without a device for several private organizations at once (the figure
  of `agent_hub.subscriptions.summary`, the job `urgency.sweep`, the occasions). The list
  (`usable_by`) needs no change: the owner is an active member of each of them, so the
  owner's list shows their releases already (what a session may be placed on is shown, ADR-788 section 2 l).
  `admin_private_of(connection, orgs, on=...)` is the reading without a device the other way: the private
  organizations served for one of `orgs` (the sessions a new reading or release of an organization's subscription may
  serve, `agent_hub.models.occasions`).
- **The volume bound** (ADR-1907 section 7): a private organization whose candidates - the subscriptions of both
  programs the rule releases for it and the organizations of its pairs - exceed
  `ADMIN_PRIVATE_LIMIT`, the largest volume at which the calls that run the decision were measured serving one, is
  withheld (`withheld`, the one verdict; `CANDIDATES`, counted up to the bound and no further, over exactly the
  organizations the reading retained). Every reading above that serves drops its organizations, so it gets only its
  own accesses, as while the switch is off; the count is read at every call like the membership (in a pass of
  `decide_again` once per private organization and organization set) and only when the rule names an organization,
  and a change of the verdict of the organization's observation - the readings without a device - is logged once. The
  read of the records a reading serves - the releases (`released_in` with `private`) and the records of the second
  program (`admin_records`) - judges the aggregate bound again in the same statement and fails closed, so the verdict
  and the records it governs come from one snapshot, whatever is committed between the count and that read. The
  accounting of a use already ordered (`admin_orgs` without `devices`) counts nothing and keeps that use. The runner
  reads no count: it admits only what the hub orders, and the hub orders nothing of a withheld organization's admin
  organizations.

This module imports nothing of the subscriptions area but `addresses` and `outcomes`, which import nothing of it:
`summary`, `usage`, `store` and `accounts` use it.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.device import runner_version
from agent_hub.device.features import ADMIN_PRIVATE, OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscriptions import addresses, outcomes

LOG = logging.getLogger("agent_hub.subscriptions")
RELAY_RUNNER = "model.relay"
"""The runner's capability of the central model relay (`agent_hub.central.relay.RUNNER_FEATURE`)."""
RELAY_EXECUTOR = "central.relay"
"""A central executor's capability of the relay (`agent_hub.central.relay.FEATURE`)."""
Connection = psycopg.Connection[Any]
OPERATOR = "operator"
SHARED_ANSWER = 5000
"""The most subscriptions of other owners one answer of `GET /v1/me/subscriptions` and of its summary holds within the
8 MiB the signed clients accept (about 0.6 KB a row of the list and 1.1 KB of the summary; the summary also holds 200
own records). Reported when exceeded, never a cut (module docstring)."""
OWNER_IN_ORG = (
    "({owner}::text = {org} OR EXISTS (SELECT 1 FROM hub.org_member m WHERE m.principal_id = {owner}"
    " AND m.org_id::text = {org} AND m.removed_seq IS NULL))"
)
"""The membership condition of the rule: the owner `{owner}` is an active member of the organization `{org}` (a text
ID) the use names, or is that organization itself (a subscription the organization owns, ADR-1892). The mirror is
written by the owner's client, so an organization the owner does not belong to - never did or left - never counts
(ADR-788 section 1)."""
FIRST_PROGRAM = ("claude_subscription",)
"""The subscription kind of the first program: what a session of it asks the rule for (`released_in`)."""
ORG_PROGRAM_FAMILIES = {"openai_subscription": "openai"}
"""The subscription kind of a further program's family (`agent_hub.credentials.records.ORG_PRIMARY_KINDS`) -> the family
(`agent_hub.subscriptions.store.FAMILY_KINDS`; a test keeps them equal; this module imports nothing of the subscriptions
area)."""
KINDS = (*FIRST_PROGRAM, *sorted(ORG_PROGRAM_FAMILIES))
"""The subscription kinds of both programs."""
OPENS = (PROGRAM_RECORDS, PROGRAM_PERSONAL)
"""The device features for the logins of a further program besides an organization's primary one: its further ones, and
those a person released (`Release.needs`)."""


def walk_kinds() -> tuple[str, ...]:
    """The kinds whose releases every device opens: what the walk of the access decision reads for a session of the
    first program, and the list of a device that named no others. For a session of a further program the readers ask for
    its kind (`lent`), and only a device that announced `Release.needs` gets it."""
    return FIRST_PROGRAM


RELEASABLE = "NOT ({c}.is_primary AND {c}.owner_kind = 'user')"
"""SQL over a subscription record `{c}`: every one but a person's primary one, which serves that person's sessions
alone."""
SERVES_OWNER = (
    "EXISTS (SELECT 1 FROM hub.subscription_use su WHERE su.credential_id = {c}.id AND su.orgs ? {c}.owner_id::text)"
)
"""SQL over a record `{c}`: its use names its owner - for one an organization owns that organization, as the rule
releases it, for a person's the own sessions (`own_used`); one probe of the primary key of `hub.subscription_use`."""
NAMED = (
    "ARRAY(SELECT o.value FROM jsonb_array_elements_text(u.orgs) o(value)"
    " WHERE o.value = ANY(%(orgs)s::text[]) AND " + OWNER_IN_ORG.format(owner="c.owner_id", org="o.value") + ")"
)
"""Over a use `u` and its record `c` (`RELEASED`, `RELEASED_BOUNDED`): the organizations of `orgs` the use names that
the record's owner is an active member of."""
RELEASED_FROM = (
    " FROM hub.subscription_use u"
    " JOIN hub.credential c ON c.id = u.credential_id AND c.kind = ANY(%(kinds)s::text[]) AND "
    + RELEASABLE.format(c="c")
    + " WHERE (u.orgs ?| %(orgs)s::text[] OR (u.pool AND %(pooled)s))"
)
"""The uses and records the rule reads (`RELEASED`, `RELEASED_BOUNDED`)."""
RELEASED = (
    "SELECT c.id, c.owner_id, u.pool, "
    + NAMED
    + ", c.kind, c.is_primary"
    + RELEASED_FROM
    + " ORDER BY c.updated_at DESC, c.id DESC"
)
"""The candidates and, per record, the organizations of `orgs` its use names that its owner is an active member of."""


@dataclass(frozen=True)
class Release:
    """A subscription the rule releases for some of the asked organizations (module docstring): `named` the ones its use
    names that its owner is an active member of, `pooled` the ones the operator's pool reaches through it; both
    sorted."""

    id: UUID
    owner: UUID
    kind: str
    """The subscription kind of the record (`KINDS`), named by whoever builds one: only a session of its program may be
    served by it."""
    named: tuple[str, ...]
    pooled: tuple[str, ...]
    primary: bool = False
    """The record is its organization's primary one, which every device opens (`Shared.opened`)."""

    def family(self) -> str | None:
        """The family of the further program the record is a login of, None for the first program."""
        return ORG_PROGRAM_FAMILIES.get(self.kind)

    def orgs(self) -> list[str]:
        """Every asked organization whose sessions may use it, sorted."""
        return sorted({*self.named, *self.pooled})

    def lent(self) -> bool:
        """A person's record of a further program: none of the organizations it is released for holds it itself."""
        return self.family() is not None and str(self.owner) not in self.named

    def needs(self) -> str | None:
        """The device feature a session on it needs (ADR-1882): none for the first program and for an organization's
        primary login, `model.program_personal` for a person's, `model.program_records` for any other."""
        if self.lent():
            return PROGRAM_PERSONAL
        return None if self.family() is None or self.primary else PROGRAM_RECORDS

    def only_pooled(self) -> bool:
        """The operator's pool alone releases it for the asked organizations: whichever program it is of, a session gets
        it on a platform device alone, since the decision reads the pool for no other one
        (`agent_hub.models.access.Facts.platform`)."""
        return not self.named


def released_read(orgs: Sequence[str], platform: PlatformState | None, kinds: Sequence[str]) -> kept.Read:
    """The read of `released_in` for `orgs` and `kinds` in a transaction without JIT compilation."""
    pooled = platform is not None and any(platform.operator_subscribed(org) for org in orgs)
    return kept.Read(RELEASED, {"orgs": sorted(set(orgs)), "pooled": pooled, "kinds": sorted(kinds)})


def released_in(
    connection: Connection,
    orgs: Sequence[str],
    platform: PlatformState | None,
    *,
    kinds: Sequence[str],
    private: str | None = None,
    jit_off: bool = False,
) -> list[Release]:
    """The rule (module docstring): the subscriptions of the programs `kinds` (of `KINDS`; every caller names them)
    sessions of `orgs` may use; the pool counts only with a verified platform state. `RELEASED` runs without JIT
    compilation (`SET LOCAL jit = off`, in a transaction of its own, or a savepoint of the caller's, whose rest then
    runs without it as well): at 1,000 released records the planner's estimate passes the JIT thresholds, and with JIT
    every call compiled and took 82-165 ms; without it a call takes 5 to 27 ms for 5 to 5,000 asked organizations
    (`test_release_statement_timing.py`; `docs/platform/hub-call-inventory.md`, A11). `jit_off`: the caller's
    transaction runs without it already (the device state's, `agent_hub.device.routes.STATE_SNAPSHOT`), so the read
    needs no savepoint and no setting.

    `private`: the private organization whose sessions `orgs` - it and the organizations of its admin reading - serve
    (ADR-1907 section 7a). The volume bound was judged on an earlier statement; this read is the one whose records are
    served, so it judges the bound again in the same statement (`RELEASED_BOUNDED`: the aggregate count of
    `CANDIDATES` over `orgs`, both programs, and the releases from one snapshot) and fails closed (`_own_only`): above
    `ADMIN_PRIVATE_LIMIT` it returns only those released for `private` itself, as while the switch is off. Without
    `private`, or when `orgs` names no organization besides it, exactly the former statement runs."""
    asked = sorted(set(orgs))
    granted = [] if platform is None else [org for org in asked if platform.operator_subscribed(org)]
    if private is not None and any(org != private for org in asked):
        return _released_bounded(connection, asked, granted, platform, private, kinds)
    if jit_off:
        return _releases(kept.rows(connection, released_read(asked, platform, kinds)), granted, platform)
    params = {"orgs": asked, "pooled": bool(granted), "kinds": sorted(kinds)}
    with connection.transaction():
        # no JIT: compiling costs more than this read takes, as `agent_hub.monitoring.capacity._no_jit` does it;
        # importing that module here closes an import cycle (its imports reach `agent_hub.notifications.rules`, whose
        # imports reach `agent_hub.agents.defaults` and this module)
        connection.execute("SET LOCAL jit = off")
        rows = connection.execute(RELEASED, params).fetchall()
    return _releases(rows, granted, platform)


def lent(
    connection: Connection,
    orgs: Sequence[UUID | str],
    platform: PlatformState | None,
    kind: str,
    *,
    private: UUID | str | None = None,
    jit_off: bool = False,
) -> list[Release]:
    """The records of the further program's `kind` persons released for `orgs`, by name or through the operator's pool:
    the one rule (`released_in`) without the records an organization holds itself, which their readers find by their
    owner. Only a device that announced `model.program_personal` opens one (`Release.needs`), so a caller asks for them
    only for such a device. `private` as in `released_in`, given only with the organizations of its admin reading;
    `jit_off` as there."""
    asked = [str(org) for org in orgs]
    bounded = str(private) if private is not None and len(asked) > 1 else None
    found = released_in(connection, asked, platform, kinds=(kind,), private=bounded, jit_off=jit_off)
    return [item for item in found if item.lent()]


OWN_USED = (
    "SELECT c.id, c.owner_id, c.kind FROM hub.credential c"
    " WHERE c.owner_id = ANY(%s::uuid[]) AND c.kind = ANY(%s::text[]) AND c.owner_kind = 'user' AND NOT c.is_primary"
    " AND " + SERVES_OWNER.format(c="c") + " ORDER BY c.owner_id, c.id"
)
"""The records of some persons whose use names their own sessions (`own_used`), by the index `credential_owner_kinds` of
those persons' records and one probe of the use's primary key for each."""


def own_used(connection: Connection, owners: Iterable[UUID | str], kinds: Sequence[str]) -> list[Release]:
    """The records of `kinds` the persons `owners` use for their own sessions besides the marked one (module docstring),
    by owner and ID; each a release for its owner alone. One statement, none without an owner."""
    asked = sorted({str(owner) for owner in owners})
    if not asked:
        return []
    rows = connection.execute(OWN_USED, (asked, sorted(kinds))).fetchall()
    return [Release(record, owner, str(kind), (str(owner),), ()) for record, owner, kind in rows]


def _releases(rows: Sequence[Any], granted: Sequence[str], platform: PlatformState | None) -> list[Release]:
    """The releases of the rows of `RELEASED` (record, owner, pool flag, named organizations, kind, primary
    mark), in their order."""
    found = []
    for record, owner, pool, named, kind, primary in rows:
        # the pool counts only for a granted organization and when its owner holds the platform role `operator`
        # (ADR-090 section 3); a row named by an organization may carry the pool flag as well
        operator = bool(pool) and platform is not None and platform.has_role(str(owner), OPERATOR)
        pooled = tuple(granted) if operator else ()
        if named or pooled:
            found.append(Release(record, owner, str(kind), tuple(sorted(named)), pooled, bool(primary)))
    return found


def _released_bounded(  # noqa: PLR0917 - the parts of the one read
    connection: Connection,
    asked: list[str],
    granted: list[str],
    platform: PlatformState | None,
    private: str,
    kinds: Sequence[str],
) -> list[Release]:
    """`released_in` with `private` (its docstring): the releases and the aggregate count over `asked` read by one
    statement (`RELEASED_BOUNDED`, run `pinned` like the count), so the verdict and the records it governs come from
    one snapshot; above the bound only the releases of `private` itself (`_own_only`)."""
    names = {**_bounded_names(private, asked), "orgs": asked, "pooled": bool(granted), "kinds": sorted(kinds)}
    rows = pinned(connection, RELEASED_BOUNDED, names)
    counted = int(rows[0][0])
    found = _releases([row[1:] for row in rows if row[1] is not None], granted, platform)
    if counted > ADMIN_PRIVATE_LIMIT:
        _closed(private, counted, "releases")
        return _own_only(found, private)
    return found


def _own_only(found: Sequence[Release], private: str) -> list[Release]:
    """The releases of `found` that serve `private` itself, each with only `private` as its organization: what the
    rule releases for it alone (`released_in` failing closed)."""
    own = []
    for release in found:
        named = (private,) if private in release.named else ()
        pooled = (private,) if private in release.pooled else ()
        if named or pooled:
            own.append(replace(release, named=named, pooled=pooled))
    return own


ORG_FURTHER = (
    "SELECT c.id FROM hub.credential c WHERE c.owner_id = %s AND c.kind = %s AND c.owner_kind = 'org'"
    " AND NOT c.is_primary AND " + SERVES_OWNER.format(c="c") + " ORDER BY c.id"
)
"""The further records of one kind an organization holds that serve it (`org_further`), by the index
`credential_owner_kinds`."""
ORG_HELD = (
    "SELECT c.id, c.is_primary FROM hub.credential c WHERE c.owner_id = %s AND c.kind = %s AND c.owner_kind = 'org'"
    " AND " + SERVES_OWNER.format(c="c") + " ORDER BY c.is_primary DESC, c.id"
)
"""The primary and the further records of one kind an organization holds that serve it (`org_held`), by the same
index."""


@dataclass(frozen=True)
class Shared:
    """A subscription of another owner the caller's sessions may use, and how (module docstring)."""

    id: UUID
    owner: UUID
    kind: str
    """The subscription kind of its record, named for every one: each reader derives the provider from it
    (`agent_hub.subscriptions.store.provider_of`) and none fills one in."""
    pool: bool
    orgs: tuple[str, ...]
    pooled: tuple[str, ...] = ()
    """The caller's organizations the operator's pool reaches through it (`Release.pooled`)."""
    opened: bool = True
    """False for a login of a further program (not an organization's primary one) while no device of the organizations
    it is released for runs sessions on it (`unopened`, ADR-1882): the lists show it, because it exists, as not usable
    (`agent_hub.models.quotas.unopened`)."""
    primary: bool = False
    """A login of a further program that is the organization's primary one: the hub keeps the marks of the family's key
    of the organization (`agent_hub.models.limits.own_key` with the family) for it as well."""

    @classmethod
    def of(cls, release: Release) -> Shared:
        """The released subscription (`released_in`) as every reader gets it."""
        return cls(release.id, release.owner, release.kind, bool(release.pooled), release.named, release.pooled)

    def via(self) -> dict[str, Any]:
        return {"pool": self.pool, "orgs": list(self.orgs)}

    def workspace(self) -> list[str]:
        """The caller's workspace organizations of it (ADR-896 section 1): every organization of the caller whose
        sessions may use it, named or through the pool, sorted - the use of their sessions is the caller's to see."""
        return sorted({*self.orgs, *self.pooled})

    def owner_shown(self) -> str | None:
        """The owner's ID as far as the caller may read it (ADR-754, ADR-1892), when `orgs` names an organization: for
        a person's subscription the owner's user ID (the caller and the owner are both active members of that
        organization), for one an organization owns that organization's ID, which `orgs` names and no member has; None
        when only the operator's pool makes it usable. The client does not show the owner: it shows the subscription's
        e-mail address and the organization that shares it."""
        return str(self.owner) if self.orgs else None


def usable_by(
    connection: Connection, user: UUID, platform: PlatformState | None, *, jit_off: bool = False
) -> list[Shared]:
    """The subscriptions of other owners the caller's sessions may use, every one (module docstring); `jit_off` as in
    `released_in`."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    releases = [
        release
        for release in released_in(connection, orgs, platform, kinds=KINDS, jit_off=jit_off)
        if release.owner != user
    ]
    found = listed(connection, shown(connection, releases))
    if len(found) > SHARED_ANSWER:
        LOG.warning("subscriptions_shared_over_answer user=%s count=%d bound=%d", user, len(found), SHARED_ANSWER)
    return found


def listed(connection: Connection, found: Sequence[Shared]) -> list[Shared]:
    """Those of `found` a list shows and a figure counts, in their order (`usable_by` and the figure of an organization,
    `agent_hub.subscriptions.summary.org_rows`): once the measurement has an outcome (ADR-1892 section 6d), and with the
    address stored for one of the organizations the subscription is seen through (section 6e)."""
    waiting = outcomes.pending(connection, [item.id for item in found])
    measured = [item for item in found if item.id not in waiting]
    wanted = [addresses.Wanted(item.id, item.workspace()) for item in measured]
    stored = addresses.shown(connection, wanted) if wanted else set()
    return [item for item in measured if str(item.id) in stored]


def shown(connection: Connection, releases: Sequence[Release]) -> list[Shared]:
    """The releases as the lists show them (`usable_by`, `agent_hub.subscriptions.summary.org_rows`), in their order:
    each with its kind and whether a device opens it."""
    without = unopened(connection, releases)
    return [
        replace(
            Shared.of(release),
            opened=release.id not in without,
            primary=release.primary and release.family() is not None,
        )
        for release in releases
    ]


def unopened(connection: Connection, releases: Sequence[Release]) -> set[UUID]:
    """The releases of a further program no device of their organizations runs sessions on (`Shared.opened`): a further
    one of an organization until a device keeps those by ID, a person's until one opens them under the sealed use
    (`taking_further`); never an organization's primary one. At most one statement per capability, none without such a
    release. A list shows what exists, so it asks for no platform device where the operator's pool alone releases a
    record, of neither program; what a session can start on does (`startable`)."""
    further = [release for release in releases if release.family() is not None and not release.primary]
    found: set[UUID] = set()
    for feature, asked in (
        (PROGRAM_RECORDS, [release for release in further if str(release.owner) in release.orgs()]),
        (PROGRAM_PERSONAL, [release for release in further if str(release.owner) not in release.orgs()]),
    ):
        opening = taking_further(connection, {org for release in asked for org in release.orgs()}, feature)
        found.update(release.id for release in asked if opening.isdisjoint(release.orgs()))
    return found


STILL_USABLE = (
    "SELECT count(*) FROM unnest(%(records)s::uuid[], %(orgs)s::text[]) s(id, org)"
    " JOIN hub.credential c ON c.id = s.id AND c.kind = ANY(%(kinds)s::text[]) AND "
    + RELEASABLE.format(c="c")
    + " WHERE c.owner_id <> %(user)s"
    " AND EXISTS (SELECT 1 FROM hub.org_member mine WHERE mine.principal_id = %(user)s AND mine.org_id::text = s.org"
    " AND mine.removed_seq IS NULL)"
    " AND EXISTS (SELECT 1 FROM hub.subscription_use u WHERE u.credential_id = c.id AND ((u.orgs ? s.org AND "
    + OWNER_IN_ORG.format(owner="c.owner_id", org="s.org")
    + ") OR (u.pool AND s.org = ANY(%(granted)s::text[]) AND c.owner_id = ANY(%(operators)s::uuid[]))))"
)
"""Of the named pairs of a subscription and an organization those the caller may still see: the rights `usable_by` asks
(`RELEASED`, `_releases`), one for both programs, for given pairs, each by its record's primary key and the membership's
index. A test holds both to the same pairs. That a listed record has a measured outcome and a stored address (ADR-1892
sections 6d and 6e) is no right: the pairs come from an answer that listed them, so it is not asked again."""


def usable_names(user: UUID, pairs: Collection[tuple[UUID, str]], platform: PlatformState | None) -> dict[str, Any]:
    """The values of `STILL_USABLE` for `pairs`, each a subscription and an organization whose sessions may use it
    (`Shared.workspace`): `usable_by` still lists all of them for the caller when it counts as many as there are."""
    orgs = [org for _record, org in pairs]
    return {
        "user": user,
        "records": [record for record, _org in pairs],
        "orgs": orgs,
        "granted": [] if platform is None else [org for org in set(orgs) if platform.operator_subscribed(org)],
        "operators": [] if platform is None else [holder for holder, role in platform.roles if role == OPERATOR],
        "kinds": sorted(KINDS),
    }


def without_device(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A reading as somebody who is not the owner sees it: without the measuring device."""
    return None if reading is None else {key: value for key, value in reading.items() if key != "device_id"}


def org_further(connection: Connection, org: UUID | str, kind: str) -> tuple[UUID, ...]:
    """The further records of `kind` the organization holds that serve it (`SERVES_OWNER`), by ID (ADR-1882: beside its
    primary one, `agent_hub.models.access.org_record`); one statement however many they are."""
    return tuple(UUID(str(row[0])) for row in connection.execute(ORG_FURTHER, (org, kind)).fetchall())


def org_held(connection: Connection, org: UUID | str, kind: str) -> tuple[tuple[UUID, bool], ...]:
    """The records of `kind` the organization holds that serve it (`SERVES_OWNER`), each with whether it is the primary
    one, that one first, then by ID (the placement, `agent_hub.scheduler.reach`); one statement."""
    rows = connection.execute(ORG_HELD, (org, kind)).fetchall()
    return tuple((UUID(str(record)), bool(primary)) for record, primary in rows)


# --- an admin's private organization (ADR-1907) --------------------------------------------------------------------

PAIRS = (
    " FROM hub.org o JOIN hub.org_member p ON p.org_id = o.id AND p.kind = 'user' AND p.removed_seq IS NULL"
    " JOIN hub.org_member a ON a.principal_id = p.principal_id AND a.kind = 'user' AND a.role = 'admin'"
    " AND a.removed_seq IS NULL AND a.org_id <> o.id"
    " WHERE o.private AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = o.id AND m.kind = 'user'"
    " AND m.removed_seq IS NULL AND m.principal_id <> p.principal_id)"
)
"""**The rule, once** (module docstring): the pairs of a private organization `o` whose only active user member is
`p.principal_id` and another organization `a.org_id` that member is an active admin of now - the condition of the
hosted orchestrator's private organization (`agent_hub.models.access.ORCHESTRATOR_ORG`) with the admin role. Every
reading below filters these pairs and adds no condition of its own; each is read by the primary key of
`hub.org_member` and its index `org_member_principal`."""
ADMIN_ORGS = "SELECT a.org_id::text" + PAIRS + " AND o.id = %(org)s AND p.principal_id = %(owner)s"
"""`admin_orgs`: the organizations of the pairs of one private organization and its owner."""
EXECUTOR_OUTSIDE = (
    " OR NOT EXISTS (SELECT 1 FROM hub.org_member em WHERE em.org_id = {org} AND em.principal_id = e.id"
    " AND em.kind = 'device' AND em.removed_seq IS NULL)"
)
"""Over a central executor `e` (`RELAY_ADMITS`): it is no active device member of the organization `{org}`, so its own
verified logs do not name it - the relay then refuses such an order (`agent_runner.orgs.book.private_refusal` answers
`org_not_acting` for the private organization, `agent_runner.model.hosted.admin_orgs` walks only the organizations the
executor acts in)."""
RELAY_ADMITS = (
    " AND (dv.kind <> 'platform' OR NOT (%(relay_runner)s = ANY(dv.features)) OR NOT EXISTS (SELECT 1 FROM hub.device e"
    " WHERE e.kind = 'platform' AND e.state = 'active' AND e.certified_seq <= (SELECT max(cc.seq)"
    " FROM hub.central_certificate cc WHERE cc.device_id = e.id)"
    " AND %(relay)s = ANY(e.features) AND "
    + runner_version.meets_sql("e")
    + " AND (NOT (%(feature)s = ANY(e.features))"
    + EXECUTOR_OUTSIDE.format(org="o.id")
    + EXECUTOR_OUTSIDE.format(org="a.org_id")
    + ")))"
)
"""Over a device `dv`: the central model relay admits such an order for its sessions as well. A platform device whose
runner announced `model.relay` has its sessions' model traffic served by the central executors of the relay - any of
them, a session goes to another one when its executor fails (ADR-538 section 1, `agent_hub.central.relay`) -, and an
older executor checks the sealed use against the session's own organization only (`sealed_use`, kept as a
`runner_refused` limit of the record). So such a device counts only while no central executor that announces
`central.relay` and meets the minimum runner version (`agent_hub.central.store.serving`) would refuse it: one that lacks
`model.admin_private`, or that is no active device member of the private organization `o.id` or of the organization
`a.org_id` (`EXECUTOR_OUTSIDE`) - the relay admits such an order only through its own verified logs, which name only the
organizations the executor acts in (a newly certified executor before its join, one unassigned from an organization);
an executor that is offline counts as well, since it takes sessions again once it is back. Only an executor that can
still serve counts: an active platform device certified at or before its newest central certificate - the condition of
`agent_hub.central.store.EXECUTORS` and `executors`, read from the projection (`hub.device.state`,
`hub.device.certified_seq`, `hub.central_certificate`); what differs is that `executors` verifies the certificate and
the certification against the platform log under the root key, which no statement can, so a stored certificate that no
longer verifies would still count here (it holds the feature back, it never gives an order). A decertified or removed
executor no longer counts. Every other device needs nothing of the relay."""
TAKES_OWN = (
    f"('{OWN_RECORDS}' = ANY({{dv}}.features)"
    f" AND NOT ({{dv}}.kind = 'platform' AND '{RELAY_RUNNER}' = ANY({{dv}}.features)"
    " AND EXISTS (SELECT 1 FROM hub.device oe WHERE oe.kind = 'platform' AND oe.state = 'active'"
    " AND oe.certified_seq <= (SELECT max(oc.seq) FROM hub.central_certificate oc WHERE oc.device_id = oe.id)"
    f" AND '{RELAY_EXECUTOR}' = ANY(oe.features) AND {runner_version.meets_sql('oe')}"
    f" AND NOT ('{OWN_RECORDS}' = ANY(oe.features)))))"
)
"""SQL over a device `{dv}`: a session on it can run on a record its owner uses for the own sessions (`own_used`). Its
runner announced `subscriptions.own`, and so did every central executor that may serve the model traffic of its sessions
instead (as `RELAY_ADMITS` judges them, whose docstring names what counts as one): an older one refuses the order as
released for no organization of the session."""
ASSIGNED_IN = (
    " AND EXISTS (SELECT 1 FROM hub.wg_device {w} JOIN hub.wg {g} ON {g}.id = {w}.wg_id AND {g}.org_id = {org}"
    " WHERE {w}.device_id = dv.id AND {w}.unassigned_seq IS NULL)"
)
"""Over a device `dv`: it is assigned to at least one workgroup of the organization `{org}` (`ASSIGNED`,
`IN_PRIVATE`)."""
ASSIGNED = ASSIGNED_IN.format(w="w", g="g", org="a.org_id")
"""Over a device `dv` and the organization `a.org_id`: the device is assigned to at least one workgroup of it
(`hub.wg_device`, the effective assignments - explicit and through the whole organization - of the projection, by the
index `wg_device_device`). The device state lists a device's shared rows only for those organizations
(`agent_hub.subscriptions.device_state.provide`, `view.assigned()`), and the runner admits a shared order only when its
row names the organization (`Pool.lists`), so a device that is a member of the organization without a workgroup there
would refuse such an order (`not_released`)."""
IN_PRIVATE = ASSIGNED_IN.format(w="pw", g="pg", org="o.id")
"""Over a device `dv` and the private organization `o.id`: the device is assigned to a workgroup of it, so a session of
it can run there (`ON_ORG_DEVICE`; the device of a session of it is, so `ON_DEVICE` needs no such condition)."""


def on_device(device: str) -> str:
    """`ON_DEVICE` over the device `device`, an SQL expression: the parameter `%(device)s` of the decision, or a column
    of the placement's batched reading (`ADMIN_ORGS_BY_DEVICE`). The one condition, written once."""
    return (
        " AND EXISTS (SELECT 1 FROM hub.org_member d JOIN hub.device dv ON dv.id = d.principal_id"
        " AND %(feature)s = ANY(dv.features) WHERE d.org_id = a.org_id AND d.principal_id = "
        + device
        + " AND d.removed_seq IS NULL"
        + ASSIGNED
        + RELAY_ADMITS
        + ")"
    )


ON_DEVICE = on_device("%(device)s")
"""With a device (the decision of a session's access): only the organizations the device acts in with an assigned
workgroup (`ASSIGNED`), and only while its
runner announced that it admits such an order (`agent_hub.device.features.ADMIN_PRIVATE`), and for a device of the
relay while every central executor of the relay did (`RELAY_ADMITS`) - the runner's check admits no other organization
(`agent_runner.model.hosted.admin_orgs`: the organizations of its verified logs, ADR-788 section 2 h), and an older
runner or executor would refuse the order (ADR-1907 section 4)."""
RUNS_SESSIONS = " AND NOT EXISTS (SELECT 1 FROM hub.central_certificate cc0 WHERE cc0.device_id = dv.id)"
"""Over a device `dv`: a central certificate names no such device - a central executor runs no session VM, so the
placement puts no session on it (`agent_hub.scheduler.load`, ADR-538 section 1) and it carries no session of the
private organization (`ON_ORG_DEVICE`, with its `dv.state = 'active'`, the placement's other device condition)."""
TAKES_FURTHER = (
    "SELECT o.id::text FROM unnest(%(orgs)s::uuid[]) o(id) WHERE EXISTS (SELECT 1 FROM hub.org_member fd"
    " JOIN hub.device dv ON dv.id = fd.principal_id AND dv.state = 'active'"
    " AND (%(records)s::text IS NULL OR %(records)s::text = ANY(dv.features))"
    " AND (NOT %(platform)s OR dv.kind = 'platform') AND (NOT %(elsewhere)s OR dv.kind <> 'platform')"
    " WHERE fd.org_id = o.id AND fd.kind = 'device' AND fd.removed_seq IS NULL"
    + RUNS_SESSIONS
    + " AND EXISTS (SELECT 1 FROM hub.wg_device fw JOIN hub.wg fg ON fg.id = fw.wg_id AND fg.org_id = o.id"
    " WHERE fw.device_id = dv.id AND fw.unassigned_seq IS NULL AND (%(wg)s::uuid IS NULL OR fw.wg_id = %(wg)s::uuid))"
    ")"
)
"""The organizations of `orgs` with an active device that runs sessions, is assigned to a workgroup of the organization
(`ASSIGNED_IN`, with `wg` to that one), announced the capability `records` (null: any device does) and, with `platform`,
is a platform device, with `elsewhere` none (`taking_further`). It starts from the organization's devices
(`hub.org_member`, as `ON_ORG_DEVICE`), so each device is read once however many workgroups it is assigned to, and its
certificate and its assignments are probed only once it announced the feature (ADR-1191)."""
SESSION_DEVICES = (
    "SELECT dv.id::text FROM hub.org_member fd JOIN hub.device dv ON dv.id = fd.principal_id AND dv.state = 'active'"
    " WHERE fd.org_id = %(org)s AND fd.kind = 'device' AND fd.removed_seq IS NULL"
    + RUNS_SESSIONS
    + ASSIGNED_IN.format(w="fw", g="fg", org="fd.org_id")
    + " ORDER BY 1"
)
"""The devices sessions of one organization can run on (`session_devices`): the device condition of `TAKES_FURTHER`,
without the capability."""
ON_ORG_DEVICE = (
    " AND EXISTS (SELECT 1 FROM hub.org_member pd JOIN hub.org_member xd ON xd.principal_id = pd.principal_id"
    " AND xd.org_id = a.org_id AND xd.kind = 'device' AND xd.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = pd.principal_id AND %(feature)s = ANY(dv.features) AND dv.state = 'active'"
    " WHERE pd.org_id = o.id AND pd.kind = 'device' AND pd.removed_seq IS NULL"
    + RUNS_SESSIONS
    + IN_PRIVATE
    + ASSIGNED
    + RELAY_ADMITS
    + ")"
)
"""Without a device (the views of the private organization, its figure and the occasions): only the organizations at
least one device that is assigned to a workgroup of the private organization (`IN_PRIVATE`) acts in with an assigned
workgroup while its runner (and the relay,
`RELAY_ADMITS`) admits such an order - `ON_DEVICE` for some
device of it, so no view counts an organization no decision of a session of it could place it on (ADR-1907 section
2). Only a device the placement could put a session of it on counts: an active one (`dv.state = 'active'`) that no
central certificate names (`RUNS_SESSIONS`), as `agent_hub.scheduler.load` places sessions."""
FEATURE_NAMES = {"feature": ADMIN_PRIVATE, "relay_runner": RELAY_RUNNER, "relay": RELAY_EXECUTOR}
"""The capabilities the readings above ask for (`ON_DEVICE`, `ON_ORG_DEVICE`, `RELAY_ADMITS`)."""
ADMIN_PRIVATE_OF = (
    "SELECT DISTINCT o.id::text" + PAIRS + " AND a.org_id = ANY(%(orgs)s::uuid[])" + ON_ORG_DEVICE + " ORDER BY 1"
)
"""`admin_private_of`: the private organizations of the pairs whose other organization is one of `orgs`."""
ADMIN_PAIRS_OF = (
    "SELECT DISTINCT o.id::text, a.org_id::text"
    + PAIRS
    + " AND o.id = ANY(%(orgs)s::uuid[])"
    + ON_ORG_DEVICE
    + " ORDER BY 1, 2"
)
"""`admin_orgs_of`: the pairs of any of the private organizations `orgs`, each with its private organization, so the
volume bound can drop those of a withheld one (`withheld`)."""
ADMIN_ORGS_BY_DEVICE = (
    "SELECT v.id::text, s.org_id FROM unnest(%(devices)s::uuid[]) v(id) CROSS JOIN LATERAL (SELECT a.org_id::text"
    " AS org_id" + PAIRS + " AND o.id = %(org)s AND p.principal_id = %(owner)s" + on_device("v.id") + ") s"
    " ORDER BY 1, 2"
)
"""`admin_orgs_by_device`: `ADMIN_ORGS` with `ON_DEVICE` for each device of `devices` at once - per device the
organizations the decision of a session on that device would find (`admin_orgs` with `device`), in one statement."""


ADMIN_PRIVATE_LIMIT = 180
"""**The volume bound** (ADR-1907 section 7): the most candidates a private organization may reach through the
organizations it is served for - the subscriptions of both programs the rule releases for it and its admin
organizations together (`CANDIDATES`). 180 is the largest volume at which
the calls that run the decision were measured serving it (`test_admin_private_access_timing.py`); above it the private
organization is withheld (`withheld`): it gets only its own accesses, as while the switch is off. It protects the time
of one request (the decision's cost grows with its candidates) and bounds nothing a person creates: releases stay as
many as their owners make, and every one keeps serving the organization it names."""
_KINDS_SQL = ", ".join(repr(kind) for kind in KINDS)
SERVING_KIND = f"c.kind IN ({_KINDS_SQL})"
"""SQL over a record `c`: a subscription of a program that serves sessions - the records whose use
`hub.subscription_usage` keeps (`agent_hub.subscriptions.outbox`)."""
OWN_RECORD = (
    f"(c.owner_id = {{owner}} AND {SERVING_KIND} AND (c.is_primary OR EXISTS (SELECT 1 FROM hub.subscription_use su"
    " WHERE su.credential_id = c.id AND su.orgs ? c.owner_id::text)))"
)
"""SQL over a record `c` of either program: it serves the sessions of its owner `{owner}` as that person's own
subscription, the marked one or one whose use names the own sessions (`own_used`)."""
_KEPT = (
    " AS MATERIALIZED (SELECT h.changed_at, h.old_values FROM hub.row_history h WHERE h.table_name = '{table}'"
    " AND h.changed_at > %(since)s AND h.row_key ->> '{key}' = %(record)s::text"
)


def _then(field: str, rows: str, now: str) -> str:
    """SQL for the `field` of a row as it was at `t.at`: the old value that the first of its kept `rows` after then
    naming the field holds (an update keeps only what it changed, a removal the whole row), else the present one
    in `now`."""
    return (
        f"COALESCE((SELECT k.old_values ->> '{field}' FROM {rows} k WHERE k.changed_at > t.at"
        f" AND k.old_values ? '{field}' ORDER BY k.changed_at LIMIT 1), (SELECT n.{field}::text FROM {now}))"
    )


_RECORD_NOW = "hub.credential n WHERE n.id = %(record)s"
_USE_NOW = "hub.subscription_use n WHERE n.credential_id = %(record)s"
_WAS_OWN = (
    f"WITH record{_KEPT.format(table='credential', key='id')} AND h.old_values ?| ARRAY['owner_id', 'is_primary']),"
    f" mirror{_KEPT.format(table='subscription_use', key='credential_id')})"
    " SELECT t.at FROM unnest(%(ats)s::timestamptz[]) AS t(at)"
    f" WHERE {_then('owner_id', 'record', _RECORD_NOW)}::uuid = %(owner)s"
    f" AND {_then('kind', 'record', _RECORD_NOW)} IN ({_KINDS_SQL})"
    f" AND ({_then('is_primary', 'record', _RECORD_NOW)}::boolean"
    f" OR ({_then('set_at', 'mirror', _USE_NOW)}::timestamptz <= t.at"
    f" AND {_then('orgs', 'mirror', _USE_NOW)}::jsonb ? %(owner)s::text))"
)
"""Those of the times `ats` at which the record served the sessions of `owner` as that person's own subscription
(`OWN_RECORD`), not whether it does now: a report may arrive after its owner chose another use, removed the record or
moved it to an organization, which may have removed it since. The hub keeps what it replaces or removes of a record and
of its use (E-66, `agent_hub.storage.history`), so each field is read as it was then (`_then`): the owner, the kind and
the mark, and the use, which counts only when it was set by then (`set_at`). The kept rows are read once for all times,
by time (`row_history_table`), from `since` on, the earliest of them."""


def own_times(connection: Connection, record: UUID | str, owner: UUID, ats: Collection[datetime]) -> set[datetime]:
    """Those of `ats` (at least one) at which the record served the sessions of `owner` as that person's own
    subscription (`_WAS_OWN`); one statement."""
    values = {"record": UUID(str(record)), "owner": owner, "ats": sorted(set(ats)), "since": min(ats)}
    return {row[0] for row in connection.execute(_WAS_OWN, values).fetchall()}


FURTHER = (
    f"(SELECT f.owner_id FROM hub.credential f WHERE f.id = u.credential_id AND f.kind IN ({_KINDS_SQL}) AND "
    + RELEASABLE.format(c="f")
    + " LIMIT 1)"
)
"""Over a use `u` (`CANDIDATES`): its record when the rule may release it, with its owner - one probe of
the primary key of `hub.credential` per use read, so no record is read beyond the uses a branch reads (a join the
planner could build as a hash over every record would read them all)."""
CANDIDATES = (
    "SELECT q.org, LEAST((SELECT count(*) FROM ("
    "(SELECT u.credential_id FROM hub.subscription_use u CROSS JOIN LATERAL " + FURTHER + " c"
    " WHERE u.orgs ?| s.served AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(u.orgs) n(value)"
    " WHERE n.value = ANY(s.served) AND " + OWNER_IN_ORG.format(owner="c.owner_id", org="n.value") + ")"
    " LIMIT %(over)s)"
    " UNION (SELECT u.credential_id FROM hub.subscription_use u CROSS JOIN LATERAL " + FURTHER + " c"
    " WHERE u.pool LIMIT %(over)s)"
    ") found), %(over)s)"
    " FROM jsonb_each(%(served)s::jsonb) q(org, orgs)"
    " CROSS JOIN LATERAL (SELECT ARRAY(SELECT jsonb_array_elements_text(q.orgs)) AS served) s"
)
"""The candidates of each private organization `q.org` over exactly the organizations `served` names for it - itself
and the organizations the asking reader retained for it (`withheld`) -, counted up to `over` and no further: every
subscription of either program (`FURTHER`) whose use names one of those organizations its owner is an active member of
(or is, so also those organizations' own records that `ADMIN_RECORDS` and `ADMIN_FURTHER` read), and every one whose use
puts it into the operator's pool (counted whether or not the pool is granted, so at least as many as any reading of the
same organizations serves), each record once. The counting statement of ADR-1907 (Consequences) is the
same over the organizations of the rule alone.

What one count reads: each of the two branches returns at most `over` records (its own `LIMIT`), so the rows the
`UNION` removes duplicates from stay at most twice `over` and the count is capped at `over` (`LEAST`). It is
exact up to `over`: if a branch is cut at `over`, it alone reaches the cap; otherwise every branch returned all its
records, so the complete union is counted, a record found by two branches once. It runs with its plan held to the
indexes (`pinned`, `PINNED`), and a branch's `LIMIT` counts the records that pass its conditions, not the rows it reads:
the named releases are found through the GIN index `subscription_use_orgs`, whose bitmap collects every entry naming a
served organization, and their rows are read until `over` of them pass the membership condition - a use whose owner is
no active member of the organization it names (a stale release) is read, its record probed by its key (`FURTHER`) and
its membership checked, and counts nothing, so stale releases are read without a bound; the pool's records are read
through the partial index `subscription_use_pool`, which holds only the uses in the pool, until `over` of them are
further records - no other use is read, however many there are."""
COUNTED = (
    "WITH k(org, counted) AS MATERIALIZED (" + CANDIDATES + ") SELECT k.counted, {columns} FROM k"
    " LEFT JOIN LATERAL ({rows}) r ON true"
)
"""A read of served records together with the aggregate count of its one private organization (`CANDIDATES` over the
organizations it asks), in one statement and so from one snapshot: the count in every row, and one row with the count
alone when no record is found (`RELEASED_BOUNDED`, `ADMIN_RECORDS`). The count is a `MATERIALIZED` common table
expression, so it runs once: as a subquery the planner may place it inside the join and count again for every record
read."""
RELEASED_BOUNDED = (
    COUNTED.format(
        columns="r.id, r.owner_id, r.pool, r.named, r.kind, r.is_primary",
        rows="SELECT c.id, c.owner_id, u.pool, "
        + NAMED
        + " AS named, c.kind, c.is_primary, c.updated_at"
        + RELEASED_FROM,
    )
    + " ORDER BY r.updated_at DESC, r.id DESC"
)
"""`RELEASED` of a private organization and the organizations of its reading (`released_in` with `private`), with the
aggregate count of both programs over exactly those organizations, in `RELEASED`'s order."""
ADMIN_RECORDS = COUNTED.format(
    columns="r.owner_id::text, r.id",
    rows="SELECT c.owner_id, c.id FROM hub.credential c WHERE c.owner_id = ANY(%(admin)s::uuid[])"
    " AND c.kind = %(kind)s AND c.owner_kind = 'org' AND c.is_primary AND " + SERVES_OWNER.format(c="c"),
)
"""The primary records of one kind of the organizations a private organization is served for (`admin_records`: probes
of the unique index `credential_owner_primary`), with the aggregate count of both programs over the private
organization and those organizations."""
ADMIN_FURTHER = (
    COUNTED.format(
        columns="r.owner_id::text, r.id",
        rows="SELECT c.owner_id, c.id FROM hub.credential c WHERE c.owner_id = ANY(%(admin)s::uuid[])"
        " AND c.kind = %(kind)s AND c.owner_kind = 'org' AND NOT c.is_primary AND " + SERVES_OWNER.format(c="c"),
    )
    + " ORDER BY r.owner_id, r.id"
)
"""The further records of one kind of the same organizations (`admin_further`: by the index `credential_owner_kinds`),
with the same aggregate count."""
_NOTED: dict[str, tuple[int, bool]] = {}
"""The newest observation of `withheld` this process logged per private organization (`_note`): its stamp and its
verdict; only a change is logged, never one per request. Only the readings without a device are observed (`withheld`,
`note`), so every entry follows one organization-level reading. It decides nothing: every reading counts again, and no
reading of it serves anything (module docstring)."""
_NOTED_LOCK = threading.Lock()
"""Guards only the compare-and-set of `_NOTED` (`_note`), never a statement: the threads of one hub process observe
the verdicts concurrently."""
_STAMPS = itertools.count(1)
"""The stamp of an observation (`withheld`), taken in the process when its count is asked, before the statement
starts: stamps order observations by when their counts were asked, not by the snapshots the statements read, so two
counts that overlap can log one transient change. The log decides nothing."""


def _served_key(org: str, orgs: Sequence[str]) -> tuple[str, ...]:
    """The exact organizations a count of `org` is over: `org` and `orgs`, sorted, each once."""
    return tuple(sorted({org, *orgs}))


PINNED = "SELECT pg_catalog.set_config('jit', 'off', true), pg_catalog.set_config('enable_seqscan', 'off', true)"
"""The settings the count runs with (`pinned`), as `SET LOCAL` sets them but in one command: the registration of a
`subagent.request` runs in pipeline mode (`agent_hub.operations.register`), where PostgreSQL refuses a statement of
two commands. No JIT compilation - with tens of thousands of uses the planner's
estimate passes the JIT thresholds and compiling took 108 to 116 ms of a count that executes in about 1 ms - and the
plan held to the indexes: the named releases by the GIN index `subscription_use_orgs`, the pool's records by the partial
index `subscription_use_pool`. The planner otherwise
scans the whole table for a branch whose `LIMIT` it expects to reach early, and it misjudges how few uses are in the
pool (REVIEW.md E-87: every read of a call by an index)."""


def pinned(connection: Connection, statement: str, names: Mapping[str, Any]) -> list[Any]:
    """The rows of `statement` run with `PINNED`, in a transaction of its own or a savepoint of the caller's: the
    sequential scans are allowed again before it ends (a rolled back savepoint drops the settings anyway), so the
    caller's later statements keep their plans; JIT stays off for the rest of the caller's transaction, as after
    `released_in`."""
    with connection.transaction():
        connection.execute(PINNED)
        rows = connection.execute(statement, names).fetchall()
        connection.execute("SET LOCAL enable_seqscan TO DEFAULT")
    return rows


def candidates_of(
    connection: Connection, served: Mapping[str, Sequence[str]], kept: dict[Any, Any] | None = None
) -> dict[str, int]:
    """The candidates of each private organization of `served` over exactly the organizations it names for it (and
    the private organization itself, `CANDIDATES`), up to `ADMIN_PRIVATE_LIMIT` + 1 - one statement for all of them,
    read at every call like the membership, never across calls; `kept`: the reads of a pass of `decide_again`
    (`agent_hub.models.access.Pass.shared`), kept by the private organization and the exact organization set, so a
    reading that retained other organizations counts again."""
    keys = {org: _served_key(org, orgs) for org, orgs in served.items()}
    found: dict[str, int] = {}
    missing = {org: key for org, key in keys.items() if kept is None or ("admin_candidates", org, key) not in kept}
    if missing:
        names = {
            "served": json.dumps({org: list(key) for org, key in missing.items()}),
            "over": ADMIN_PRIVATE_LIMIT + 1,
        }
        for org, count in pinned(connection, CANDIDATES, names):
            found[str(org)] = int(count)
            if kept is not None:
                kept[("admin_candidates", str(org), missing[str(org)])] = int(count)
    if kept is not None:
        found.update({org: kept[("admin_candidates", org, key)] for org, key in keys.items() if org not in found})
    return found


def _bounded_names(private: str, orgs: Sequence[str]) -> dict[str, Any]:
    """The parameters of `CANDIDATES` for the one private organization `private` over `orgs` (`COUNTED`)."""
    return {
        "served": json.dumps({private: list(_served_key(private, orgs))}),
        "over": ADMIN_PRIVATE_LIMIT + 1,
    }


def _closed(private: str, counted: int, read: str) -> None:
    """Log a read of served records that failed closed (`released_in` with `private`, `admin_records`): the private
    organization's ID, the count up to the bound and what was read, nothing of its subscriptions."""
    LOG.warning(
        "admin_private_closed org=%s candidates=%d bound=%d read=%s", private, counted, ADMIN_PRIVATE_LIMIT, read
    )


def admin_within_bound(connection: Connection, private: str, orgs: Sequence[str], *, served: int) -> bool:
    """Whether a set of `served` releases, read already from the prepared lists of the private organization `private`
    and of the organizations `orgs` it is served for (`agent_hub.models.candidate_rows.admin_read`, ADR-1963), may be
    served under the volume bound (ADR-1907 section 7a): the set itself holds at most `ADMIN_PRIVATE_LIMIT` releases,
    and the candidates over `private` and `orgs` counted after it was read (`CANDIDATES`, both programs) are within the
    bound. A release committed between the reading of the rule's organizations and this count is either in the set and
    counted, or not served. False is logged as a read that failed closed (`_closed`); the caller then serves only the
    private organization's own releases. One statement, none when the set alone exceeds the bound."""
    if served > ADMIN_PRIVATE_LIMIT:
        _closed(private, served, "prepared")
        return False
    rows = pinned(connection, CANDIDATES, _bounded_names(private, sorted(set(orgs))))
    counted = int(rows[0][1]) if rows else 0
    if counted > ADMIN_PRIVATE_LIMIT:
        _closed(private, counted, "prepared")
        return False
    return True


def admin_records(
    connection: Connection, private: UUID | str, admin: Sequence[UUID | str], kind: str
) -> dict[str, UUID]:
    """The primary records of `kind` the organizations `admin` hold - the organizations the private organization
    `private` is served for (ADR-1907, "The organization's own subscription of the second program") -, by organization;
    nothing is read without `admin`. The records served of the second program: the decision's walk
    (`agent_hub.models.access._program_reads`), the model picker (`agent_hub.models.choice._family_pool`) and the
    Review 2 reviewer (`agent_hub.agents.review_child._access`) read them here. Like `released_in` with `private` the
    read judges the volume bound again in its own statement (`ADMIN_RECORDS`: the aggregate count of `CANDIDATES` over
    `private` and `admin`, both programs, and the records from one snapshot) and fails closed: above
    `ADMIN_PRIVATE_LIMIT` no record of `admin` is served (the private organization's own record is read on its own,
    `access.org_record`)."""
    return dict(_admin_held(connection, private, admin, kind, ADMIN_RECORDS))


def admin_further(
    connection: Connection, private: UUID | str, admin: Sequence[UUID | str], kind: str
) -> dict[str, tuple[UUID, ...]]:
    """The further records of `kind` the organizations `admin` hold (ADR-1882), by organization, each organization's by
    ID: read and bounded exactly as their primary ones (`admin_records`, `ADMIN_FURTHER`)."""
    found: dict[str, list[UUID]] = {}
    for owner, record in _admin_held(connection, private, admin, kind, ADMIN_FURTHER):
        found.setdefault(owner, []).append(record)
    return {owner: tuple(records) for owner, records in found.items()}


def _admin_held(
    connection: Connection, private: UUID | str, admin: Sequence[UUID | str], kind: str, statement: str
) -> list[tuple[str, UUID]]:
    """The organizations and records `statement` reads (`admin_records`, `admin_further`), none above the volume bound
    its own count judges."""
    if not admin:
        return []
    orgs = sorted({str(org) for org in admin})
    names = {**_bounded_names(str(private), orgs), "admin": orgs, "kind": kind}
    rows = pinned(connection, statement, names)
    counted = int(rows[0][0])
    if counted > ADMIN_PRIVATE_LIMIT:
        _closed(str(private), counted, "records")
        return []
    return [(str(owner), UUID(str(record))) for _counted, owner, record in rows if owner is not None]


def taking_further(
    connection: Connection,
    orgs: Iterable[UUID | str],
    feature: str | None = PROGRAM_RECORDS,
    *,
    platform: bool = False,
    elsewhere: bool = False,
    wg: UUID | None = None,
) -> set[str]:
    """The organizations of `orgs` one of whose devices can run a session on a further record of the second program
    (ADR-1882): an active one assigned to a workgroup of the organization whose runner announced `feature` - by default
    that it keeps the organization's records by ID, `model.program_personal` for a person's released one
    (`TAKES_FURTHER`, one statement for all of them, none without an organization). Without such a device no decision
    could order the record (`access._program_reads`), so nothing that says what can start counts it - the reviewer,
    the live read of a task that cannot start the preferred model, the model picker -, and a list of the
    organization's subscriptions shows it as not usable (`Shared.opened`). Every caller asks only for an organization
    it already found a further record of. `platform`: only a platform device counts, for a record the operator's pool
    alone releases (`Release.only_pooled`), of either program: `feature` None for one that needs none. `elsewhere`:
    only a device that is no platform device counts, for a record judged without the platform state (`access.Facts
    .platform`). `wg`: only the devices of that workgroup."""
    wanted = sorted({str(org) for org in orgs})
    if not wanted:
        return set()
    asked = {"orgs": wanted, "records": feature, "platform": platform, "elsewhere": elsewhere, "wg": wg}
    return {str(row[0]) for row in connection.execute(TAKES_FURTHER, asked)}


def session_devices(connection: Connection, org: UUID | str) -> list[str]:
    """The devices sessions of `org` can run on, by ID (`SESSION_DEVICES`): what a view that knows no device judges one
    by one where a single device has to meet several conditions (`agent_hub.scheduler.reach`), since the answers of
    `taking_further` and `serving` may each come from another device."""
    return [str(row[0]) for row in connection.execute(SESSION_DEVICES, {"org": org})]


def startable(
    connection: Connection,
    org: UUID | str,
    releases: Iterable[Release],
    *,
    wg: UUID | None = None,
    platform: bool | None = None,
) -> list[Release]:
    """Those of `releases` - read for `org` and the organizations it is served for - that some device of `org`, with
    `wg` of that workgroup, can run a session of it on, in their order: one that needs a feature only while a device
    announced it (`Release.needs`), one of the operator's pool alone only while a platform device is there
    (`only_pooled`), as the decision on one device takes them. `platform`: only the platform devices count, with False
    only the others, for releases judged for that kind of device (`verdict.where`); then even one every device opens
    needs a device. At most one statement for each such condition, none for the releases every device opens."""

    def taking(feature: str | None, pooled: bool) -> set[str]:
        there = pooled or platform is True
        return taking_further(connection, [org], feature, platform=there, elsewhere=platform is False, wg=wg)

    asked = [(release, (release.needs(), release.only_pooled())) for release in releases]
    held = {
        need: (platform is None and need == (None, False)) or bool(taking(*need))
        for need in dict.fromkeys(need for _release, need in asked)
    }
    return [release for release, need in asked if held[need]]


OWN_DEVICES = "SELECT dv.id FROM hub.device dv WHERE dv.id = ANY(%s::uuid[]) AND " + TAKES_OWN.format(dv="dv")
"""Those of some devices a session can run on a record of the own sessions on (`takes_own`)."""
OWN_DEVICE_IN = (
    "SELECT o.id FROM unnest(%(orgs)s::uuid[]) o(id) CROSS JOIN LATERAL (SELECT 1 FROM hub.org_member fd"
    " JOIN hub.device dv ON dv.id = fd.principal_id AND dv.state = 'active'"
    " AND "
    + TAKES_OWN.format(dv="dv")
    + " WHERE fd.org_id = o.id AND fd.kind = 'device' AND fd.removed_seq IS NULL"
    + RUNS_SESSIONS
    + ASSIGNED_IN.format(w="ow", g="og", org="fd.org_id")
    + " LIMIT 1) x"
)
"""Those of some organizations with such a device that runs their sessions (as `TAKES_FURTHER`): for each its device
members, each by the primary key of `hub.device`, until the first one. The lateral join with its `LIMIT` keeps it so: as
a plain `EXISTS` the planner read every device of the hub once for all of them."""


def takes_own(connection: Connection, devices: Iterable[UUID | str]) -> set[str]:
    """Those of `devices` a session can run on a record of its owner's own sessions on (`TAKES_OWN`)."""
    rows = connection.execute(OWN_DEVICES, (sorted({str(device) for device in devices}),)).fetchall()
    return {str(row[0]) for row in rows}


def taking_own(connection: Connection, orgs: Iterable[UUID | str]) -> set[str]:
    """Those of `orgs` a device of which that runs their sessions takes the records of the own sessions
    (`OWN_DEVICE_IN`): what the views that know no device count them by, as `taking_further` does for the others. One
    statement, none without an organization."""
    wanted = sorted({str(org) for org in orgs})
    if not wanted:
        return set()
    return {str(row[0]) for row in connection.execute(OWN_DEVICE_IN, {"orgs": wanted}).fetchall()}


def own_startable(connection: Connection, org: UUID | str) -> bool:
    """`taking_own` of the one organization `org`."""
    return bool(taking_own(connection, [org]))


RECORDS_DEVICES = (
    "SELECT id FROM hub.device WHERE id = ANY(%(devices)s::uuid[])"
    " AND (%(feature)s::text IS NULL OR %(feature)s::text = ANY(features)) AND (NOT %(platform)s OR kind = 'platform')"
)
"""Those of some devices whose runner announced a feature (null: all) and, with `platform`, that are platform devices
(`records_devices`)."""


def records_devices(
    connection: Connection,
    devices: Iterable[UUID | str],
    feature: str | None = PROGRAM_RECORDS,
    *,
    platform: bool = False,
) -> list[UUID]:
    """Those of `devices` whose runner opens the further records of the second program that need `feature` (ADR-1882,
    `Release.needs`), with `platform` only platform devices (`Release.only_pooled`): the condition of the decision on
    one device (`access.Facts.takes_further`, `takes_lent`, `platform`) for several."""
    asked = {"devices": sorted({str(device) for device in devices}), "feature": feature, "platform": platform}
    return [UUID(str(row[0])) for row in connection.execute(RECORDS_DEVICES, asked).fetchall()]


def takes_further(connection: Connection, org: UUID | str, feature: str = PROGRAM_RECORDS) -> bool:
    """`taking_further` of the one organization `org`."""
    return bool(taking_further(connection, [org], feature))


def withheld(
    connection: Connection,
    served: Mapping[str, Sequence[str]],
    kept: dict[Any, Any] | None = None,
    *,
    note: bool = True,
) -> set[str]:
    """**The one verdict of the volume bound** (`ADMIN_PRIVATE_LIMIT`): the private organizations of `served` whose
    candidates over exactly the organizations the asking reader retained for them exceed it. Every reading of the rule
    that serves (`admin_orgs` with or without a device, `admin_orgs_of`, `admin_private_of`) counts the set it returns
    and drops it when withheld, so the decision, the second program's walk, the reviewer, the views, the hold by
    urgency and the occasions all see such an organization with its own accesses only; the read of the records served
    holds the bound again itself, in the same statement (`released_in` with `private`, `admin_records`).

    `note`: whether this reading is the organization's observation whose changes are logged (`_note`): only the
    readings without a device are (`admin_orgs` without a device, `admin_orgs_of`, `admin_private_of`), which count one
    set per private organization whatever device asks (`ON_ORG_DEVICE`); the decision's reading with a device counts
    the organizations of that device, which differ between devices, and is never noted, so two devices of one private
    organization never make its log alternate (ADR-1907 section 7a). A change is logged only for the counts this call
    read: a count kept in the pass (`kept`) was noted when it was read, under the stamp of that read, and is never noted
    again under a newer one."""
    read = {
        org
        for org, orgs in served.items()
        if note and (kept is None or ("admin_candidates", org, _served_key(org, orgs)) not in kept)
    }
    stamp = next(_STAMPS)
    counts = candidates_of(connection, served, kept)
    over = {org for org, count in counts.items() if count > ADMIN_PRIVATE_LIMIT}
    for org, count in counts.items():
        if org in read:
            _note(org, org in over, count, stamp)
    return over


def _note(org: str, over: bool, count: int, stamp: int) -> None:
    """Log a change of the verdict of `org` (`_NOTED`): withheld, or served again; the organization's ID and the count
    up to the bound only, nothing of its subscriptions. The compare-and-set is atomic in the process (`_NOTED_LOCK`), so
    concurrent first observations of one verdict log it once, and an observation whose count was asked before the
    newest one kept (`stamp`, `_STAMPS`) changes nothing. Stamps follow when the counts were asked, not the snapshots
    their statements read, so two overlapping counts can still log one transient change; the log decides nothing."""
    with _NOTED_LOCK:
        newest = _NOTED.get(org)
        if newest is not None and newest[0] > stamp:
            return
        changed = (False if newest is None else newest[1]) != over
        _NOTED[org] = (stamp, over)
    if not changed:
        return
    if over:
        LOG.warning("admin_private_withheld org=%s candidates_over=%d bound=%d", org, count - 1, ADMIN_PRIVATE_LIMIT)
    else:
        LOG.info("admin_private_served_again org=%s candidates=%d bound=%d", org, count, ADMIN_PRIVATE_LIMIT)


@dataclass(frozen=True)
class AdminReading:
    """What `admin_reading` found for a private organization: `orgs` the organizations it is served for, `withheld`
    whether the volume bound withholds them (then `orgs` is empty), `paired` whether the rule names any for it."""

    orgs: tuple[str, ...]
    withheld: bool = False
    paired: bool = False


def admin_reading(
    connection: Connection,
    org: UUID | str,
    owner: UUID | str,
    *,
    on: bool,
    device: UUID | str | None = None,
    devices: bool = True,
    kept: dict[Any, Any] | None = None,
) -> AdminReading:
    """`admin_orgs` with its verdict (`AdminReading`). The volume bound is counted only when the rule names an
    organization (`withheld`, one statement more), so a session of any other organization reads what it read before;
    the accounting of a use already ordered (`devices` false) counts nothing: it keeps the use the hub ordered and a
    runner admitted, whatever the volume is now (ADR-1907 section 5)."""
    if not on:
        return AdminReading(())
    condition = "" if not devices else ON_DEVICE if device is not None else ON_ORG_DEVICE
    query = ADMIN_ORGS + condition + " ORDER BY 1"
    names = {"org": str(org), "owner": str(owner), "device": None if device is None else str(device)}
    found = tuple(str(row[0]) for row in connection.execute(query, {**names, **FEATURE_NAMES}))
    if not found or not devices:
        return AdminReading(found, paired=bool(found))
    # the count is over exactly the organizations retained here, so the verdict and the set it serves are one; only
    # the reading without a device is the organization's observation the log follows (`withheld`)
    if withheld(connection, {str(org): found}, kept, note=device is None):
        return AdminReading((), withheld=True, paired=True)
    return AdminReading(found, paired=True)


def admin_orgs(
    connection: Connection,
    org: UUID | str,
    owner: UUID | str,
    *,
    on: bool,
    device: UUID | str | None = None,
    devices: bool = True,
    kept: dict[Any, Any] | None = None,
) -> list[str]:
    """The organizations the private organization `org` of `owner` is served for besides itself (module docstring):
    with `device` those the device acts in while its runner admits such an order (`ON_DEVICE`, the decision), without
    those some device of `org` does (`ON_ORG_DEVICE`, the views); without `devices` the rule alone (`PAIRS`), for the
    accounting of a use the hub already ordered and a runner admitted (`agent_hub.subscriptions.outbox`), whatever
    the devices are now; empty while `on` - the caller's configuration's switch `admin_private_accesses` - is false:
    then no statement is made. Empty as well while the volume bound withholds `org` (`withheld`, `admin_reading`)."""
    return list(admin_reading(connection, org, owner, on=on, device=device, devices=devices, kept=kept).orgs)


def admin_orgs_by_device(
    connection: Connection, org: UUID | str, owner: UUID | str, devices: Sequence[UUID | str], *, on: bool
) -> dict[str, tuple[str, ...]]:
    """`admin_orgs` with `device` for every device of `devices` at once (the placement of a new session,
    `agent_hub.scheduler.reach.subscriptions`): by device, the organizations the decision of a session of `org`
    of `owner` on that device would find (`ADMIN_ORGS_BY_DEVICE`, the one rule with `ON_DEVICE`, one statement); a
    device that serves none is left out. The volume bound is counted once, over the union of the devices' sets
    (`withheld_sets` with that one set, only when the rule names an organization on some device, never noted): the
    count grows with the organizations it is over, so a union within the bound holds every device's set within it,
    and the verdict is the one the decision makes over each device's set. A union above the bound keeps every device
    with the private organization's own accesses only (each with no organization): the reads of the served records
    over the union fail closed then anyway (`released_in` with `private`, `admin_records`, `admin_further`), so one
    count of a constant cost decides what a count per distinct set - one more per set, up to one per candidate -
    decided (Review 2 of #2397 at 008f614). Empty while `on` is false (no statement) or without `devices`."""
    if not on or not devices:
        return {}
    names = {
        "org": str(org),
        "owner": str(owner),
        "devices": sorted({str(device) for device in devices}),
        **FEATURE_NAMES,
    }
    found: dict[str, list[str]] = {}
    for device, admin in connection.execute(ADMIN_ORGS_BY_DEVICE, names):
        found.setdefault(str(device), []).append(str(admin))
    if not found:
        return {}
    union = tuple(sorted({admin for orgs in found.values() for admin in orgs}))
    if withheld_sets(connection, str(org), [union]):
        return dict.fromkeys(found, ())
    return {device: tuple(orgs) for device, orgs in found.items()}


def withheld_sets(connection: Connection, private: str, sets: Sequence[tuple[str, ...]]) -> set[tuple[str, ...]]:
    """The sets of `sets` - organizations served for the private organization `private` - whose candidates exceed
    `ADMIN_PRIVATE_LIMIT` (`CANDIDATES` over `private` and each set, the verdict of `withheld`), counted in one
    statement for all distinct sets (each labelled by its position, `CANDIDATES` names only the label). Never noted:
    like the decision's reading with a device, the sets differ between devices (`withheld`, `note`)."""
    distinct = sorted(set(sets))
    if not distinct:
        return set()
    names = {
        "served": json.dumps({str(index): list(_served_key(private, orgs)) for index, orgs in enumerate(distinct)}),
        "over": ADMIN_PRIVATE_LIMIT + 1,
    }
    counts = pinned(connection, CANDIDATES, names)
    return {distinct[int(label)] for label, count in counts if int(count) > ADMIN_PRIVATE_LIMIT}


def serving(connection: Connection, org: UUID | str, owner: UUID | str, *, on: bool) -> list[str]:
    """`org` and the organizations of `admin_orgs`: whose releases and operator's pool serve a session of `org` whose
    owner is `owner` (module docstring)."""
    return [str(org), *admin_orgs(connection, org, owner, on=on)]


def admin_private_of(connection: Connection, orgs: Sequence[str], *, on: bool) -> list[str]:
    """The private organizations served for one of `orgs` by `admin_orgs` (module docstring), sorted, without those the
    volume bound withholds (`withheld` over each one's organizations of the reading without a device, `ADMIN_PAIRS_OF`:
    two statements more only when there are any); empty while `on` is false or without `orgs`."""
    if not on or not orgs:
        return []
    names = {"orgs": sorted(set(orgs)), **FEATURE_NAMES}
    found = [str(row[0]) for row in connection.execute(ADMIN_PRIVATE_OF, names)]
    over = withheld(connection, _pairs_of(connection, found)) if found else set()
    return [org for org in found if org not in over]


def _pairs_of(connection: Connection, privates: Sequence[str]) -> dict[str, list[str]]:
    """The organizations of the reading without a device of each private organization of `privates`
    (`ADMIN_PAIRS_OF`), by private organization."""
    served: dict[str, list[str]] = {}
    names = {"orgs": sorted(set(privates)), **FEATURE_NAMES}
    for private, org in connection.execute(ADMIN_PAIRS_OF, names):
        served.setdefault(str(private), []).append(str(org))
    return served


def admin_orgs_of(connection: Connection, orgs: Sequence[str], *, on: bool) -> list[str]:
    """Every organization one of the private organizations among `orgs` is served for by `admin_orgs` (module
    docstring), sorted, without those of a private organization the volume bound withholds (`withheld` over exactly
    its organizations read here, one statement more only when there are any); empty while `on` is false or without
    `orgs`."""
    return sorted({org for found in admin_orgs_by(connection, orgs, on=on).values() for org in found})


def admin_orgs_by(connection: Connection, orgs: Sequence[str], *, on: bool) -> dict[str, list[str]]:
    """`admin_orgs_of` by private organization: each one among `orgs` that is served for others, with those."""
    if not on or not orgs:
        return {}
    served = _pairs_of(connection, orgs)
    over = withheld(connection, served) if served else set()
    return {private: found for private, found in served.items() if private not in over}
