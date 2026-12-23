"""The one rule which further subscriptions sessions may use (ADR-788, amends ADR-754 and ADR-703 section 1; 03-api.md
sections 4.8 and 6.1), and the subscriptions of other owners that the caller's sessions may use (ADR-703): the scope of
`shared` in `GET /v1/me/subscriptions` (`agent_hub.subscriptions.usage.shared_rows`) and of the rows with the source
`shared` the figures of `GET /v1/me/subscriptions/summary` count (`agent_hub.subscriptions.summary`).

- `released_in(connection, orgs, platform)`: **the rule** (ADR-788 section 1). Every further `claude_subscription`
  record whose use mirror (`hub.subscription_use`, ADR-090 section 3) names one of the organizations `orgs` that its
  owner is an active member of (`named`), or puts it into the operator's pool while its owner holds the platform role
  `operator` and the verified platform log grants the operator's subscriptions to one of `orgs` (ADR-079; `pooled`:
  those organizations). Newest change first, then ID descending. The list asks it with the caller's organizations
  (`usable_by`), the device state with the device's (`store.shared_for`, `GET /v1/device/state`
  `subscriptions.shared`, the placement input of the runner), the model picker with the one organization of a task
  (`agent_hub.models.choice.shared_with`); `OWNER_IN_ORG` is its membership condition for the set queries of
  `agent_hub.subscriptions.accounts`. No caller adds or drops a condition of its own, so the subscriptions a session
  of an organization is placed on are exactly those the list shows its members through that organization. The runner
  still checks the sealed use on top (ADR-090 section 3): the hub can only narrow it.
- `usable_by(connection, user, platform)`: the rule over the organizations the caller is an active member of
  (`agent_hub.orgs.logs.member_orgs`), without the caller's own records (they are listed as such), newest change
  first, then ID descending - every one, never cut (ADR-788 section 2 l: what a session may be placed on is shown;
  the page windows the list, ADR-086 section 2 as amended). The set is complete by design like the membership of an
  organization: it grows only with releases, each an explicit act of an owner who is an active member, and no count
  bounds it. `SHARED_ANSWER` is the most one answer of the list and of the summary holds within the 8 MiB the signed
  clients accept (the contracts' bound); a caller above it is logged (`subscriptions_shared_over_answer`), never cut -
  the list must then be paged (ADR-788 consequences). `via()`: whether the pool counts for the caller
  and the organizations the use names that the caller and the owner share, sorted - never another organization of the
  owner; `workspace()` (ADR-896): the caller's organizations whose sessions may use it, named or through the pool.
  `owner_shown()` (ADR-754): the owner's ID while one of those organizations makes it usable - the caller reads the
  owner's member name in that organization anyway -, none when only the pool does (the operator's pool stays without
  owner). Beside them the list names the subscription login of a further program's family each of the caller's
  organizations holds (`ORG_PROGRAM`, ADR-1882 as amended on 2026-12-23: held like the organization's first-program
  subscriptions, `Shared.family`), after the further subscriptions.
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
  `admin_orgs_of` reads the same as the reading without a device for several private organizations at once (the figure
  of `agent_hub.subscriptions.summary`, the job `urgency.sweep`, the occasions). The list
  (`usable_by`) needs no change: the owner is an active member of each of them, so the
  owner's list shows their releases already (what a session may be placed on is shown, ADR-788 section 2 l).
  `admin_private_of(connection, orgs, on=...)` is the reading without a device the other way: the private
  organizations served for one of `orgs` (the sessions a new reading or release of an organization's subscription may
  serve, `agent_hub.models.occasions`).
- **The volume bound** (ADR-1907 section 7): a private organization whose candidates - the further subscriptions the
  rule releases for it and the organizations of its pairs, and their own records of the second program - exceed
  `ADMIN_PRIVATE_LIMIT`, the only volume the calls that run the decision were measured at, is withheld (`withheld`, the
  one verdict; `CANDIDATES`, counted up to the bound and no further). Every reading above that serves drops its
  organizations, so it gets only its own accesses, as while the switch is off; the count is read at every call like
  the membership (in a pass of `decide_again` once per private organization) and only when the rule names an
  organization, and a change of an organization's verdict is logged once. The accounting of a use already ordered
  (`admin_orgs` without `devices`) counts nothing and keeps that use. The runner reads no count: it admits only what
  the hub orders, and the hub orders nothing of a withheld organization's admin organizations.

This module imports nothing of the subscriptions area: `summary`, `usage`, `store` and `accounts` use it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.device import runner_version
from agent_hub.device.features import ADMIN_PRIVATE
from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs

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
own records and 1000 token files). Reported when exceeded, never a cut (module docstring)."""
OWNER_IN_ORG = (
    "({owner}::text = {org} OR EXISTS (SELECT 1 FROM hub.org_member m WHERE m.principal_id = {owner}"
    " AND m.org_id::text = {org} AND m.removed_seq IS NULL))"
)
"""The membership condition of the rule: the owner `{owner}` is an active member of the organization `{org}` (a text
ID) the use names, or is that organization itself (a subscription the organization owns, ADR-1892). The mirror is
written by the owner's client, so an organization the owner does not belong to - never did or left - never counts
(ADR-788 section 1)."""
RELEASED = (
    "SELECT c.id, c.owner_id, u.pool, ARRAY(SELECT o.value FROM jsonb_array_elements_text(u.orgs) o(value)"
    " WHERE o.value = ANY(%(orgs)s::text[]) AND "
    + OWNER_IN_ORG.format(owner="c.owner_id", org="o.value")
    + ") FROM hub.subscription_use u"
    " JOIN hub.credential c ON c.id = u.credential_id AND c.kind = 'claude_subscription' AND NOT c.is_primary"
    " WHERE u.orgs ?| %(orgs)s::text[] OR (u.pool AND %(pooled)s)"
    " ORDER BY c.updated_at DESC, c.id DESC"
)
"""The candidates and, per record, the organizations of `orgs` its use names that its owner is an active member of."""


@dataclass(frozen=True)
class Release:
    """A further subscription the rule releases for some of the asked organizations (module docstring): `named` the
    ones its use names that its owner is an active member of, `pooled` the ones the operator's pool reaches through
    it; both sorted."""

    id: UUID
    owner: UUID
    named: tuple[str, ...]
    pooled: tuple[str, ...]

    def orgs(self) -> list[str]:
        """Every asked organization whose sessions may use it, sorted."""
        return sorted({*self.named, *self.pooled})


def released_in(connection: Connection, orgs: Sequence[str], platform: PlatformState | None) -> list[Release]:
    """The rule (module docstring): the further subscriptions sessions of `orgs` may use; the pool counts only with a
    verified platform state. `RELEASED` runs without JIT compilation (`SET LOCAL jit = off`, in a transaction of its
    own, or a savepoint of the caller's, whose rest then runs without it as well): at 1,000 released records the
    planner's estimate passes the JIT thresholds, and with JIT every call compiled and took 82-165 ms; without it a call
    takes 5 to 27 ms for 5 to 5,000 asked organizations (`test_release_statement_timing.py`;
    `docs/platform/hub-call-inventory.md`, A11)."""
    asked = sorted(set(orgs))
    granted = [] if platform is None else [org for org in asked if platform.operator_subscribed(org)]
    with connection.transaction():
        # no JIT: compiling costs more than this read takes, as `agent_hub.monitoring.capacity._no_jit` does it;
        # importing that module here closes an import cycle (its imports reach `agent_hub.notifications.rules`, whose
        # imports reach `agent_hub.agents.defaults` and this module)
        connection.execute("SET LOCAL jit = off")
        rows = connection.execute(RELEASED, {"orgs": asked, "pooled": bool(granted)}).fetchall()
    found = []
    for record, owner, pool, named in rows:
        # the pool counts only for a granted organization and when its owner holds the platform role `operator`
        # (ADR-090 section 3); a row named by an organization may carry the pool flag as well
        operator = bool(pool) and platform is not None and platform.has_role(str(owner), OPERATOR)
        pooled = tuple(granted) if operator else ()
        if named or pooled:
            found.append(Release(record, owner, tuple(sorted(named)), pooled))
    return found


ORG_PROGRAM_FAMILIES = {"openai_subscription": "openai"}
"""The subscription kind of a further program's family that an organization holds one primary record of
(`agent_hub.credentials.records.ORG_PRIMARY_KINDS`) -> the family (`agent_hub.subscriptions.store.FAMILY_KINDS`; a test
keeps them equal; this module imports nothing of the subscriptions area)."""
ORG_PROGRAM = (
    "SELECT id, owner_id, kind FROM hub.credential WHERE owner_id = ANY(%s::uuid[]) AND kind = ANY(%s::text[])"
    " AND owner_kind = 'org' AND is_primary ORDER BY owner_id, kind"
)
"""The organizations' subscription logins of a further program (`usable_by`): one probe of the unique index
`credential_owner_primary` per organization and kind, at most one record each."""


@dataclass(frozen=True)
class Shared:
    """A subscription of another owner the caller's sessions may use, and how (module docstring)."""

    id: UUID
    owner: UUID
    pool: bool
    orgs: tuple[str, ...]
    pooled: tuple[str, ...] = ()
    """The caller's organizations the operator's pool reaches through it (`Release.pooled`)."""
    family: str | None = None
    """The family of a further program whose subscription login of an organization this is (`ORG_PROGRAM`); None for
    a further subscription of the first program."""

    def via(self) -> dict[str, Any]:
        return {"pool": self.pool, "orgs": list(self.orgs)}

    def workspace(self) -> list[str]:
        """The caller's workspace organizations of it (ADR-896 section 1): every organization of the caller whose
        sessions may use it, named or through the pool, sorted - the use of their sessions is the caller's to see."""
        return sorted({*self.orgs, *self.pooled})

    def owner_shown(self) -> str | None:
        """The owner as the caller may see it (ADR-754): the owner's ID when the subscription is usable through an
        organization the caller and the owner are both active members of (`orgs`), so the caller's client names the
        owner as that organization's member list does; None when only the operator's pool makes it usable."""
        return str(self.owner) if self.orgs else None


def usable_by(connection: Connection, user: UUID, platform: PlatformState | None) -> list[Shared]:
    """The subscriptions of other owners the caller's sessions may use, every one (module docstring)."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    found = [
        Shared(release.id, release.owner, bool(release.pooled), release.named, release.pooled)
        for release in released_in(connection, orgs, platform)
        if release.owner != user
    ]
    # the organization's subscription login of a further program's family (ADR-1882 as amended on 2026-12-23): held,
    # released and shown like its first-program subscriptions, so it is one of the organization's for every member
    if orgs:
        found += [
            Shared(UUID(str(record)), UUID(str(org)), False, (str(org),), family=ORG_PROGRAM_FAMILIES[str(kind)])
            for record, org, kind in connection.execute(ORG_PROGRAM, (orgs, sorted(ORG_PROGRAM_FAMILIES))).fetchall()
        ]
    if len(found) > SHARED_ANSWER:
        LOG.warning("subscriptions_shared_over_answer user=%s count=%d bound=%d", user, len(found), SHARED_ANSWER)
    return found


def without_device(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A reading as somebody who is not the owner sees it: without the measuring device."""
    return None if reading is None else {key: value for key, value in reading.items() if key != "device_id"}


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
ON_DEVICE = (
    " AND EXISTS (SELECT 1 FROM hub.org_member d JOIN hub.device dv ON dv.id = d.principal_id"
    " AND %(feature)s = ANY(dv.features) WHERE d.org_id = a.org_id AND d.principal_id = %(device)s"
    " AND d.removed_seq IS NULL" + ASSIGNED + RELAY_ADMITS + ")"
)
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


ADMIN_PRIVATE_LIMIT = 180
"""**The volume bound** (ADR-1907 section 7): the most candidates a private organization may reach through the
organizations it is served for - the further subscriptions the rule releases for it and its admin organizations
together, and the organizations' own records of the second program (`CANDIDATES`). 180 is the only volume the calls
that run the decision were measured at (`test_admin_private_access_timing.py`); above it the private organization is
withheld (`withheld`): it gets only its own accesses, as while the switch is off. It protects the time of one request
(the decision's cost grows with its candidates) and bounds nothing a person creates: releases stay as many as their
owners make, and every one keeps serving the organization it names."""
PROGRAM_KINDS = sorted(ORG_PROGRAM_FAMILIES)
FURTHER = (
    "(SELECT f.owner_id FROM hub.credential f WHERE f.id = u.credential_id AND f.kind = 'claude_subscription'"
    " AND NOT f.is_primary LIMIT 1)"
)
"""Over a use `u` (`CANDIDATES`): its record when it is a further `claude_subscription`, with its owner - one probe of
the primary key of `hub.credential` per use read, so no record is read beyond the uses a branch reads (a join the
planner could build as a hash over every record would read them all)."""
SERVED = "ARRAY(SELECT q.org::text UNION SELECT a.org_id::text" + PAIRS + " AND o.id = q.org)"
"""Over a private organization `q.org`: it and every organization of its pairs by the rule alone (`PAIRS`, no device
condition) - the organizations whose releases and records its candidates are counted over (`CANDIDATES`)."""
CANDIDATES = (
    "SELECT q.org::text, LEAST((SELECT count(*) FROM ("
    "(SELECT u.credential_id FROM hub.subscription_use u CROSS JOIN LATERAL " + FURTHER + " c"
    " WHERE u.orgs ?| s.served AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(u.orgs) n(value)"
    " WHERE n.value = ANY(s.served) AND " + OWNER_IN_ORG.format(owner="c.owner_id", org="n.value") + ")"
    " LIMIT %(over)s)"
    " UNION (SELECT u.credential_id FROM hub.subscription_use u CROSS JOIN LATERAL " + FURTHER + " c"
    " WHERE u.pool LIMIT %(over)s)"
    " UNION (SELECT c.id FROM hub.credential c WHERE c.owner_id = ANY(s.served::uuid[])"
    " AND c.kind = ANY(%(kinds)s::text[]) AND c.owner_kind = 'org' AND c.is_primary LIMIT %(over)s)"
    ") found), %(over)s)"
    " FROM unnest(%(orgs)s::uuid[]) q(org) CROSS JOIN LATERAL (SELECT " + SERVED + " AS served) s"
)
"""The candidates of each private organization `q.org`, counted up to `over` and no further: the counting statement
of ADR-1907 (Consequences) per organization - every further `claude_subscription` record whose use names one of the
served organizations its owner is an active member of (or is), every record whose use puts it into the operator's
pool (counted whether or not the pool is granted, so at least as many as any decision sees), and the served
organizations' own records of the second program (`access.ORG_RECORDS`, at most one each), each record once.

What one count reads: each of the three branches returns at most `over` records (its own `LIMIT`), so the rows the
`UNION` removes duplicates from stay at most three times `over` and the count is capped at `over` (`LEAST`). It is
exact up to `over`: the records of one branch are distinct, so a branch cut at `over` already reaches the cap, and with
no branch cut the union is the whole set, a record found by two branches counted once. A branch's `LIMIT` counts the
records that pass its conditions, not the rows it reads, so three reads stay unbounded whatever the plan: the named
releases read every use that names a served organization until `over` of them pass the membership condition - a use
whose owner is no active member of the organization it names (a stale release) is read, its record probed by its key
(`FURTHER`) and its membership checked, and counts nothing; where the index `subscription_use_orgs` is used, its bitmap
collects every matching entry first; and the pool's records read every use until `over` of them are in the pool (with
fewer, the whole table). The records of the second program are at most one per served organization."""
_NOTED: dict[str, bool] = {}
"""The verdict of `withheld` this process logged last per private organization (`_note`): only a change is logged,
never one per request. It decides nothing: every reading counts again (module docstring)."""


def candidates_of(connection: Connection, orgs: Sequence[str], kept: dict[Any, Any] | None = None) -> dict[str, int]:
    """The candidates of each private organization of `orgs` (`CANDIDATES`), up to `ADMIN_PRIVATE_LIMIT` + 1 - one
    statement for all of them, read at every call like the membership, never across calls; `kept`: the reads of a pass
    of `decide_again` (`agent_hub.models.access.Pass.shared`), where each organization is counted once per pass."""
    asked = sorted(set(orgs))
    found: dict[str, int] = {}
    missing = [org for org in asked if kept is None or ("admin_candidates", org) not in kept]
    if missing:
        names = {"orgs": missing, "kinds": PROGRAM_KINDS, "over": ADMIN_PRIVATE_LIMIT + 1}
        for org, count in connection.execute(CANDIDATES, names).fetchall():
            found[str(org)] = int(count)
            if kept is not None:
                kept[("admin_candidates", str(org))] = int(count)
    if kept is not None:
        found.update({org: kept[("admin_candidates", org)] for org in asked if org not in found})
    return found


def withheld(connection: Connection, orgs: Sequence[str], kept: dict[Any, Any] | None = None) -> set[str]:
    """**The one verdict of the volume bound** (`ADMIN_PRIVATE_LIMIT`): the private organizations of `orgs` whose
    candidates exceed it. Every reading of the rule that serves (`admin_orgs` with or without a device,
    `admin_orgs_of`, `admin_private_of`) drops their organizations, so the decision, the second program's walk, the
    reviewer, the views, the hold by urgency and the occasions all see them with their own accesses only. A change of
    an organization's verdict is logged once (`_note`)."""
    counts = candidates_of(connection, orgs, kept)
    over = {org for org, count in counts.items() if count > ADMIN_PRIVATE_LIMIT}
    for org, count in counts.items():
        _note(org, org in over, count)
    return over


def _note(org: str, over: bool, count: int) -> None:
    """Log a change of the verdict of `org` once (`_NOTED`): withheld, or served again; the organization's ID and the
    count up to the bound only, nothing of its subscriptions."""
    if _NOTED.get(org, False) == over:
        _NOTED[org] = over
        return
    _NOTED[org] = over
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
    if withheld(connection, [str(org)], kept):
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


def serving(connection: Connection, org: UUID | str, owner: UUID | str, *, on: bool) -> list[str]:
    """`org` and the organizations of `admin_orgs`: whose releases and operator's pool serve a session of `org` whose
    owner is `owner` (module docstring)."""
    return [str(org), *admin_orgs(connection, org, owner, on=on)]


def admin_private_of(connection: Connection, orgs: Sequence[str], *, on: bool) -> list[str]:
    """The private organizations served for one of `orgs` by `admin_orgs` (module docstring), sorted, without those the
    volume bound withholds (`withheld`, one statement more only when there are any); empty while `on` is false or
    without `orgs`."""
    if not on or not orgs:
        return []
    names = {"orgs": sorted(set(orgs)), **FEATURE_NAMES}
    found = [str(row[0]) for row in connection.execute(ADMIN_PRIVATE_OF, names)]
    over = withheld(connection, found) if found else set()
    return [org for org in found if org not in over]


def admin_orgs_of(connection: Connection, orgs: Sequence[str], *, on: bool) -> list[str]:
    """Every organization one of the private organizations among `orgs` is served for by `admin_orgs` (module
    docstring), sorted, without those of a private organization the volume bound withholds (`withheld`, one statement
    more only when there are any); empty while `on` is false or without `orgs`."""
    if not on or not orgs:
        return []
    names = {"orgs": sorted(set(orgs)), **FEATURE_NAMES}
    pairs = [(str(private), str(org)) for private, org in connection.execute(ADMIN_PAIRS_OF, names)]
    over = withheld(connection, sorted({private for private, _org in pairs})) if pairs else set()
    return sorted({org for private, org in pairs if private not in over})
