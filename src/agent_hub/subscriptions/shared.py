"""The subscriptions of other owners that the caller's sessions may use (ADR-703; 03-api.md section 4.8): the scope of
`shared` in `GET /v1/me/subscriptions` (`agent_hub.subscriptions.usage.shared_rows`) and of the rows with the source
`shared` the figures of `GET /v1/me/subscriptions/summary` count (`agent_hub.subscriptions.summary`).

- `usable_by(connection, user, platform)`: every further `claude_subscription` record of another owner whose use mirror
  (`hub.subscription_use`, ADR-090 section 3) names an organization the caller is an active member of
  (`agent_hub.orgs.logs.member_orgs`) and its owner is an active member of as well (2026-12-07: the mirror alone would
  let an outsider name any organization), or puts it into the operator's pool while the verified platform log grants the
  operator's subscriptions to one of those organizations (ADR-079) and its owner holds the platform role `operator`
  there. That is the rule the runner applies to the sealed use (ADR-090 section 3), narrowed by the owner's membership,
  which the runner does not check (see `USABLE`); the hub knows only the mirror, which the owner's client writes with
  the record, so the list follows the mirror. Newest change first, then ID descending (as the own records), at most
  `MAX_SHARED`, with `truncated` when the bound cut more. `via()`: whether the pool counts for the caller and the
  organizations the use names that the caller and the owner share, sorted - never another organization of the owner.
  `owner_shown()` (ADR-754): the owner's ID while one of those organizations makes it usable - the caller reads the
  owner's member name in that organization anyway -, none when only the pool does (the operator's pool stays without
  owner).
- `without_device(reading)`: a reading as somebody who is not the owner sees it, without the measuring device.

This module imports nothing of the subscriptions area: `summary` and `usage` both use it.
"""

from __future__ import annotations

from collections.abc import Mapping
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
USABLE = (
    "SELECT c.id, c.owner_id, u.pool, ARRAY(SELECT o.value FROM jsonb_array_elements_text(u.orgs) o(value)"
    " WHERE o.value = ANY(%(orgs)s::text[]) AND EXISTS (SELECT 1 FROM hub.org_member m WHERE m.principal_id ="
    " c.owner_id AND m.org_id::text = o.value AND m.removed_seq IS NULL)) FROM hub.subscription_use u"
    " JOIN hub.credential c ON c.id = u.credential_id AND c.kind = 'claude_subscription' AND NOT c.is_primary"
    " WHERE c.owner_id <> %(user)s AND (u.orgs ?| %(orgs)s::text[] OR (u.pool AND %(pooled)s))"
    " ORDER BY c.updated_at DESC, c.id DESC"
)
"""The candidates and, per record, the organizations its use names that both the caller and its owner are active
members of: the mirror is written by the owner's client, so an organization the owner does not belong to never counts.
That is narrower than what a device fetches (`store.shared_for`: the device is eligible for the owner through any
organization they share) and what the runner then allows (`Pool.allowed`, by the sealed use): on a device that serves
several organizations a session may use a record this list leaves out (ADR-703 section 1)."""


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
    granted = platform is not None and any(platform.operator_subscribed(org) for org in orgs)
    rows = connection.execute(USABLE, {"user": user, "orgs": orgs, "pooled": granted}).fetchall()
    found = []
    for record, owner, pool, named in rows:
        # only organizations of the caller its owner is a member of as well (`USABLE`)
        mine = tuple(sorted(named))
        # the pool counts only for a granted organization and when its owner holds the platform role `operator`
        # (ADR-090 section 3); a row named by an organization of the caller may carry the pool flag as well
        pooled = bool(pool) and granted and platform is not None and platform.has_role(str(owner), OPERATOR)
        if mine or pooled:
            found.append(Shared(record, owner, pooled, mine))
    # the pool flag of a non-operator is filtered here, after the query: the cut comes after it (`MAX_SHARED`)
    return Usable(found[:MAX_SHARED], len(found) > MAX_SHARED)


def without_device(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A reading as somebody who is not the owner sees it: without the measuring device."""
    return None if reading is None else {key: value for key, value in reading.items() if key != "device_id"}
