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
  (`agent_hub.orgs.logs.member_orgs`), without the caller's own records (they are listed as such), at most
  `MAX_SHARED`, with `truncated` when the bound cut more. `via()`: whether the pool counts for the caller and the
  organizations the use names that the caller and the owner share, sorted - never another organization of the owner.
  `owner_shown()` (ADR-754): the owner's ID while one of those organizations makes it usable - the caller reads the
  owner's member name in that organization anyway -, none when only the pool does (the operator's pool stays without
  owner).
- `without_device(reading)`: a reading as somebody who is not the owner sees it, without the measuring device.

This module imports nothing of the subscriptions area: `summary`, `usage`, `store` and `accounts` use it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs

Connection = psycopg.Connection[Any]
OPERATOR = "operator"
MAX_SHARED = 100
"""The most subscriptions of other owners one answer lists (ADR-086 section 2): the newest changes first. The operator's
pool and the shares of a user's organizations hold a few dozen; the bound keeps the answer and the page's plain list
(no `WindowedList`, ADR-086 section 1) bounded whatever they grow to."""
OWNER_IN_ORG = (
    "EXISTS (SELECT 1 FROM hub.org_member m WHERE m.principal_id = {owner} AND m.org_id::text = {org}"
    " AND m.removed_seq IS NULL)"
)
"""The membership condition of the rule: the owner `{owner}` is an active member of the organization `{org}` (a text
ID) the use names. The mirror is written by the owner's client, so an organization the owner does not belong to - never
did or left - never counts (ADR-788 section 1)."""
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
    verified platform state."""
    asked = sorted(set(orgs))
    granted = [] if platform is None else [org for org in asked if platform.operator_subscribed(org)]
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


@dataclass(frozen=True)
class Shared:
    """A subscription of another owner the caller's sessions may use, and how (module docstring)."""

    id: UUID
    owner: UUID
    pool: bool
    orgs: tuple[str, ...]

    def via(self) -> dict[str, Any]:
        return {"pool": self.pool, "orgs": list(self.orgs)}

    def owner_shown(self) -> str | None:
        """The owner as the caller may see it (ADR-754): the owner's ID when the subscription is usable through an
        organization the caller and the owner are both active members of (`orgs`), so the caller's client names the
        owner as that organization's member list does; None when only the operator's pool makes it usable."""
        return str(self.owner) if self.orgs else None


@dataclass(frozen=True)
class Usable:
    """The subscriptions of other owners the caller's sessions may use, at most `MAX_SHARED`, and whether the bound cut
    more of them (`truncated`, ADR-086 section 2)."""

    found: list[Shared]
    truncated: bool


def usable_by(connection: Connection, user: UUID, platform: PlatformState | None) -> Usable:
    """The subscriptions of other owners the caller's sessions may use (module docstring)."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    found = [
        Shared(release.id, release.owner, bool(release.pooled), release.named)
        for release in released_in(connection, orgs, platform)
        if release.owner != user
    ]
    # the own records are left out before the cut (`MAX_SHARED`)
    return Usable(found[:MAX_SHARED], len(found) > MAX_SHARED)


def without_device(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A reading as somebody who is not the owner sees it: without the measuring device."""
    return None if reading is None else {key: value for key, value in reading.items() if key != "device_id"}
