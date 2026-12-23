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

This module imports nothing of the subscriptions area: `summary`, `usage`, `store` and `accounts` use it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs

LOG = logging.getLogger("agent_hub.subscriptions")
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
FURTHER = "{c}kind = 'claude_subscription' AND NOT {c}is_primary"
"""The records the rule releases (`RELEASED`): a further subscription of the first program, which a use
(`hub.subscription_use`) releases. `{c}`: the prefix of the credential's columns (`c.` or none). One of the two
conditions of `SHAREABLE`."""
RELEASED = (
    "SELECT c.id, c.owner_id, u.pool, ARRAY(SELECT o.value FROM jsonb_array_elements_text(u.orgs) o(value)"
    " WHERE o.value = ANY(%(orgs)s::text[]) AND "
    + OWNER_IN_ORG.format(owner="c.owner_id", org="o.value")
    + ") FROM hub.subscription_use u"
    " JOIN hub.credential c ON c.id = u.credential_id AND "
    + FURTHER.format(c="c.")
    + " WHERE u.orgs ?| %(orgs)s::text[] OR (u.pool AND %(pooled)s)"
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
ORG_HELD = (
    "{c}kind IN ("
    + ", ".join(f"'{kind}'" for kind in sorted(ORG_PROGRAM_FAMILIES))
    + ") AND {c}owner_kind = 'org' AND {c}is_primary"
)
"""The records `ORG_PROGRAM` names: an organization's primary subscription login of a further program's family
(`ORG_PROGRAM_FAMILIES`). `{c}`: the prefix of the credential's columns. The other condition of `SHAREABLE`."""
ORG_PROGRAM = (
    "SELECT id, owner_id, kind FROM hub.credential WHERE owner_id = ANY(%s::uuid[]) AND "
    + ORG_HELD.format(c="")
    + " ORDER BY owner_id, kind"
)
"""The organizations' subscription logins of a further program (`usable_by`): one probe of the unique index
`credential_owner_primary` per organization and kind, at most one record each."""
SHAREABLE = "(" + FURTHER.format(c="{c}") + " AND {used}) OR (" + ORG_HELD.format(c="{c}") + ")"
"""Whether `usable_by` can name a record as a subscription of another owner (a row with the source `shared` of the
summary, whose course reads every sample of the record, `agent_hub.subscriptions.courses.shared_series`): a further
subscription with a use (`{used}`: the SQL of whether it has one; `RELEASED` reads only records with a use), or an
organization's login of a further program (`ORG_PROGRAM`). Built of the same conditions as those two statements, so the
job that prepares the series of every sample (`agent_hub.subscriptions.prepared.OWNERS`) prepares it for every record
the summary can ask it of; a record it prepares that no caller is shown (a use naming no organization of its owner)
costs one series."""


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
            for record, org, kind in connection.execute(ORG_PROGRAM, (orgs,)).fetchall()
        ]
    if len(found) > SHARED_ANSWER:
        LOG.warning("subscriptions_shared_over_answer user=%s count=%d bound=%d", user, len(found), SHARED_ANSWER)
    return found


def without_device(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A reading as somebody who is not the owner sees it: without the measuring device."""
    return None if reading is None else {key: value for key, value in reading.items() if key != "device_id"}
